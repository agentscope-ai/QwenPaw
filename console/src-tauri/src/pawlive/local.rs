//! Narrow action protocol for the standalone PawLive window.

use core_graphics::event::CGEventFlags;
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
};
use uuid::Uuid;

use super::{
    apps,
    apps::{OpenKind, OpenRequest},
    input::Receipt,
    pointer::{Gesture, Pointer},
    server,
    target::{self, Candidate, Target},
    Command, LiveResult, Session,
};

#[derive(Clone)]
pub(super) struct Ticket(Arc<AtomicU64>, u64);

impl Ticket {
    pub fn new(version: Arc<AtomicU64>, expected: u64) -> Self {
        Self(version, expected)
    }

    pub fn check(&self) -> LiveResult<()> {
        if server::stopped() || self.0.load(Ordering::Acquire) != self.1 {
            return Err("stale_action");
        }
        Ok(())
    }
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
pub(super) enum TabDirection {
    Previous,
    Next,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
pub(super) enum Direction {
    Up,
    Down,
    Left,
    Right,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
pub(super) enum Unit {
    Step,
    Page,
}

#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
pub(super) enum Action {
    Check { #[serde(default)] defer_focus: bool },
    FitWidth { width: i32 },
    SwitchTab { direction: TabDirection },
    Scroll { direction: Direction, unit: Unit, count: u8 },
}

#[derive(Clone, Copy, Default, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub(super) enum Scope {
    #[default]
    Local,
    Visual,
}

impl Scope {
    fn allows(self, requested: Self) -> bool {
        self == Self::Visual || self == requested
    }
}

struct Grant {
    target: Target,
    scope: Scope,
}

#[derive(Default)]
struct Candidates {
    version: u64,
    windows: HashMap<String, Candidate>,
    scope: Scope,
}

impl Candidates {
    fn take(&mut self, version: u64, token: &str) -> LiveResult<Candidate> {
        if self.version != version || !self.windows.contains_key(token) {
            return Err("invalid_candidate");
        }
        std::mem::take(&mut self.windows)
            .remove(token)
            .ok_or("invalid_candidate")
    }
}

pub(super) struct LocalRuntime {
    foreground: bool,
    version: Arc<AtomicU64>,
    candidates: Candidates,
    pending_open: Option<(u64, OpenRequest)>,
    grants: HashMap<String, Grant>,
    vision: Option<Session>,
    resize: Option<target::WindowResize>,
    last_action: u64,
    pointer: Pointer,
}

impl LocalRuntime {
    pub fn new(version: Arc<AtomicU64>, foreground: bool) -> Self {
        Self {
            foreground,
            version,
            candidates: Candidates::default(),
            pending_open: None,
            grants: HashMap::new(),
            vision: None,
            resize: None,
            last_action: 0,
            pointer: Pointer::default(),
        }
    }

    pub fn execute(&mut self, command: Command) -> LiveResult<Value> {
        match command {
            Command::ResolveLocal { version, app, title, scope } => {
                self.ticket(version)?;
                self.resolve(version, app.as_deref(), title.as_deref(), scope)
            }
            Command::FindLocalApp { version, app } => {
                let ticket = self.ticket(version)?;
                self.pending_open = None;
                let request = OpenRequest::prepare(&app, OpenKind::Launch)?;
                ticket.check()?;
                let result = json!({"app": request.app.app});
                self.pending_open = Some((version, request));
                Ok(result)
            }
            Command::ListLocalApps { version } => {
                let ticket = self.ticket(version)?;
                let apps = apps::catalog();
                ticket.check()?;
                Ok(json!({"apps": apps}))
            }
            Command::LaunchLocal { version, scope } => self.launch(version, scope),
            Command::BindLocal { version, candidate, scope } => {
                let ticket = self.ticket(version)?;
                if scope != self.candidates.scope {
                    return Err("invalid_candidate");
                }
                let candidate = self.candidates.take(version, &candidate)?.recheck()?;
                ticket.check()?;
                let mut target = Target::bind(candidate)?;
                target.foreground = self.foreground;
                ticket.check()?;
                let window = target.candidate();
                let grant = self.grants.iter().find_map(|(id, old)| {
                    old.target.candidate().same_window(window).then(|| id.clone())
                }).unwrap_or_else(|| Uuid::new_v4().to_string());
                let retained = self.grants.get(&grant).map_or(scope, |old| {
                    if old.scope.allows(scope) { old.scope } else { scope }
                });
                let result = json!({"grant": grant, "app": window.app, "title": window.title});
                self.grants.insert(grant, Grant { target, scope: retained });
                Ok(result)
            }
            Command::UseLocal { version, grant, action, action_id, frame } => {
                let ticket = self.ticket(version)?;
                if let Some(id) = frame {
                    self.accept_action(action_id.ok_or("invalid_action")?)?;
                    let vision = self.visual(&grant, ticket.clone())?;
                    vision.refresh_view_target()?;
                    vision.check_frame(&id)?;
                }
                if !matches!(action, Action::Check { .. })
                    || self.vision.as_ref().is_some_and(|v| v.grant != grant)
                {
                    self.vision = None;
                }
                self.use_target(grant, action, ticket)
            }
            Command::ObserveLocal { version, grant, pixels_only } => {
                let ticket = self.ticket(version)?;
                self.visual(&grant, ticket)?.observe_still(pixels_only)
            }
            Command::ActLocal { version, action_id, grant, frame, action, background_fields } => {
                let ticket = self.ticket(version)?;
                self.accept_action(action_id)?;
                self.visual(&grant, ticket)?.act_still(frame, action, background_fields)
            }
            _ => Err("invalid_local_mode"),
        }
    }

    pub fn poll_hold(&mut self) -> bool {
        self.vision
            .as_mut()
            .is_some_and(|session| session.pointer.poll_hold())
    }

    fn ticket(&self, version: u64) -> LiveResult<Ticket> {
        let ticket = Ticket::new(self.version.clone(), version);
        ticket.check()?;
        Ok(ticket)
    }

    fn accept_action(&mut self, id: u64) -> LiveResult<()> {
        if id <= self.last_action {
            return Err("duplicate_action");
        }
        self.last_action = id;
        Ok(())
    }

    fn visual(&mut self, id: &str, ticket: Ticket) -> LiveResult<&mut Session> {
        let grant = self.grants.get(id).ok_or("target_changed")?;
        if !grant.scope.allows(Scope::Visual) {
            return Err("visual_approval_required");
        }
        if self.vision.as_ref().is_none_or(|current| current.grant != id) {
            let source = grant.target.source()?;
            self.vision = Some(Session::new(
                id.to_owned(), grant.target.clone(), source, None, 0, Default::default(),
            ));
        }
        let session = self.vision.as_mut().unwrap();
        if session.target.ticket.as_ref().is_some_and(|old| old.1 != ticket.1) {
            session.pointer.release();
            session.frame = None;
            session.controls.clear();
            session.observed_focus = None;
            session.observed_navigation = false;
            session.observed_edits.clear();
            session.progress = Default::default();
        }
        session.target.ticket = Some(ticket);
        Ok(session)
    }

    fn resolve(&mut self, version: u64, app: Option<&str>, title: Option<&str>, scope: Scope) -> LiveResult<Value> {
        if app.is_some_and(|value| value.starts_with("app:"))
            || app.is_none() && (scope == Scope::Local || title.is_some())
        {
            return Err("invalid_action");
        }
        target::permissions()?;
        Ok(json!({"candidates": self.register_windows(version, scope, target::resolve_open(app, title))}))
    }

    fn launch(&mut self, version: u64, scope: Scope) -> LiveResult<Value> {
        let ticket = self.ticket(version)?;
        let (_, request) = self.pending_open.take().filter(|(prepared, _)| *prepared == version)
            .ok_or("app_not_found")?;
        let mut windows = target::resolve(&request.app.id, None);
        let receipt = if windows.is_empty() {
            match request.open(|| ticket.check()) {
                Ok(opened) => {
                    windows = opened;
                    Receipt::sent("launch", true, None)
                }
                Err((error, dispatched)) => {
                    let mut receipt = if dispatched { Receipt::unknown("launch") } else { Receipt::idle(None) };
                    receipt.error = Some(error);
                    receipt
                }
            }
        } else {
            Receipt::selected()
        };
        Ok(json!({
            "receipt": receipt,
            "candidates": self.register_windows(version, scope, windows),
        }))
    }

    fn register_windows(&mut self, version: u64, scope: Scope, candidates: Vec<Candidate>) -> Vec<Value> {
        self.grants.retain(|_, grant| grant.target.current_source().is_ok());
        self.candidates = Candidates { version, windows: HashMap::new(), scope };
        candidates.into_iter().map(|window| {
            let token = Uuid::new_v4().to_string();
            let grant = self.grants.iter().find_map(|(id, grant)| {
                (grant.scope.allows(scope) && grant.target.candidate().same_window(&window)).then_some(id)
            });
            let info = json!({
                "candidate": token, "app": window.app, "title": window.title, "bundle": window.bundle,
                "grant": grant,
            });
            self.candidates.windows.insert(token, window);
            info
        }).collect()
    }

    fn use_target(&mut self, grant: String, action: Action, ticket: Ticket) -> LiveResult<Value> {
        let mut target = self.grants.get(&grant).ok_or("target_changed")?.target.clone();
        target.ticket = Some(ticket);
        if target.had_ax_identity() {
            target.revalidate()?;
        }
        let source = target.source()?;
        let window = target.candidate();
        let title = target::resolve(&window.bundle, None).into_iter()
            .find(|now| now.same_window(window))
            .ok_or("target_changed")?.title;
        let app = window.app.clone();

        let receipt = match action {
            Action::Check { defer_focus } => {
                target.check_dispatch()?;
                if target.foreground && !defer_focus {
                    // The window server can publish a cold launch before AX
                    // exposes that window. Resolve the same window ID again.
                    target.refresh_ax();
                    target.refresh_surface();
                    target.focus()?;
                }
                Receipt::selected()
            }
            action => {
                target.writable()?;
                target.refresh_surface();
                if target.active_surface().is_some() {
                    return Err("target_has_popup");
                }
                match action {
                    Action::FitWidth { width } => {
                        if self.resize.is_some() || self.grants[&grant].scope != Scope::Visual {
                            return Err("invalid_action");
                        }
                        let old = source.bounds[2];
                        self.resize = target.fit_width(source, width)?;
                        let mut receipt = Receipt::selected();
                        if self.resize.is_some() {
                            let ready = target.poll_effect(|| {
                                target.source().is_ok_and(|s| s.bounds[2] >= width)
                            });
                            receipt = Receipt::sent("ax_size", ready, (!ready).then_some("resize_unconfirmed"));
                        }
                        receipt.evidence = Some(json!({"original_width": old, "requested_width": width}));
                        receipt
                    }
                    Action::SwitchTab { direction } => target.switch_tab(direction)?,
                    Action::Scroll { direction, unit, count } => {
                        let horizontal = matches!(direction, Direction::Left | Direction::Right);
                        let region = target.scroll_region(source, horizontal)?;
                        let dxdy = scroll_delta(direction, unit, count, region.extent)?;
                        let before = region.position();
                        let mut receipt = self.pointer.perform(
                            &target, source, region.point, Gesture::Scroll(dxdy.0, dxdy.1),
                            CGEventFlags::empty(),
                        )?;
                        if receipt.error.is_none() && before.is_some() && target.poll_effect(|| {
                            before.zip(region.position()).is_some_and(|(old, new)| {
                                (new - old) * f64::from(dxdy.0 + dxdy.1) > 0.0
                            })
                        }) {
                            receipt.effect = "verified";
                        }
                        receipt
                    }
                    Action::Check { .. } => unreachable!(),
                }
            }
        };
        Ok(json!({"app": app, "title": title, "receipt": receipt, "source": target.candidate().observation_identity()}))
    }
}

fn scroll_delta(direction: Direction, unit: Unit, count: u8, extent: f64) -> LiveResult<(i32, i32)> {
    if !(1..=10).contains(&count) {
        return Err("invalid_action");
    }
    let step = match unit {
        Unit::Step => 120,
        Unit::Page => (extent * 0.9).round().clamp(1.0, 32_768.0) as i32,
    };
    let distance = step * i32::from(count);
    Ok(match direction {
        Direction::Up => (0, -distance),
        Direction::Down => (0, distance),
        Direction::Left => (-distance, 0),
        Direction::Right => (distance, 0),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn local_candidate_is_single_use_and_version_bound() {
        let mut batch = Candidates::default();
        let token = Uuid::new_v4().to_string();
        batch.windows.insert(token.clone(), Candidate::test());
        assert!(batch.take(1, &token).is_err());
        assert!(batch.take(0, "unknown").is_err());
        assert!(batch.take(0, &token).is_ok());
        assert!(batch.take(0, &token).is_err());
    }

    #[test]
    fn rejects_unapproved_targets_and_repeated_writes() {
        let mut runtime = LocalRuntime::new(Default::default(), false);
        assert!(!Scope::Local.allows(Scope::Visual));
        assert!(Scope::Visual.allows(Scope::Local));
        let ticket = runtime.ticket(0).unwrap();
        assert_eq!(runtime.visual("unbound", ticket).err(), Some("target_changed"));
        assert_eq!(runtime.accept_action(1), Ok(()));
        assert_eq!(runtime.accept_action(1), Err("duplicate_action"));
        assert_eq!(runtime.accept_action(2), Ok(()));
    }

    #[test]
    fn scroll_scale_and_direction() {
        assert_eq!(scroll_delta(Direction::Down, Unit::Page, 2, 1000.0), Ok((0, 1800)));
        assert_eq!(scroll_delta(Direction::Up, Unit::Page, 10, 1000.0), Ok((0, -9000)));
        assert_eq!(scroll_delta(Direction::Right, Unit::Step, 1, 50.0), Ok((120, 0)));
        assert_eq!(scroll_delta(Direction::Left, Unit::Step, 1, 50.0), Ok((-120, 0)));
        assert!(scroll_delta(Direction::Up, Unit::Page, 11, 1000.0).is_err());
    }
}
