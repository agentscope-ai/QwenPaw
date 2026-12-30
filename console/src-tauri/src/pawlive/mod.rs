use base64::{engine::general_purpose::STANDARD, Engine};
use core_graphics::geometry::CGPoint;
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    thread,
    time::{Duration, Instant},
};
use uuid::Uuid;

use crate::desktop_media::{clock_us, Clip, Source, WindowVideo};
use ax::{Action, Control};
use input::Receipt;
use pointer::{Button, Gesture, Pointer};
use target::{Candidate, Target};

mod apps;
mod ax;
mod input;
mod local;
mod observe;
mod pointer;
mod server;
mod surface;
mod target;
mod vision;

pub(crate) use server::serve;
type LiveResult<T> = Result<T, &'static str>;

#[derive(Deserialize)]
#[serde(tag = "method", content = "params", rename_all = "snake_case")]
enum Command {
    BeginInput {},
    ReadInput { seq: u64 },
    ReadWindowInput { source: observe::WindowSource },
    BeginLocal { #[serde(default)] foreground: bool },
    AdvanceLocal { version: u64 },
    ResolveLocal { version: u64, app: Option<String>, title: Option<String>, #[serde(default)] scope: local::Scope },
    FindLocalApp { version: u64, app: String },
    ListLocalApps { version: u64 },
    LaunchLocal { version: u64, #[serde(default)] scope: local::Scope },
    BindLocal { version: u64, candidate: String, #[serde(default)] scope: local::Scope },
    UseLocal { version: u64, grant: String, action: local::Action, action_id: Option<u64>, frame: Option<String> },
    ObserveLocal { version: u64, grant: String, #[serde(default)] pixels_only: bool },
    ActLocal {
        version: u64, action_id: u64, grant: String, frame: String, action: vision::Action,
        #[serde(default)] background_fields: bool,
    },
    ListApps {
        query: Option<String>,
        cursor: Option<String>,
    },
    ListWindows {
        app: String,
        cursor: Option<String>,
    },
    Switch {
        target: String,
    },
    Detach {
        target: String,
    },
    Resolve {
        app: String,
        title: Option<String>,
    },
    Bind {
        window: u32,
    },
    PrepareOpen {
        app: String,
        kind: apps::OpenKind,
    },
    OpenAndBind {},
    Act {
        #[serde(flatten)]
        request: ActionRequest,
    },
}

impl Command {
    fn is_local(&self) -> bool {
        matches!(self, Self::BeginLocal { .. } | Self::AdvanceLocal { .. } |
            Self::ResolveLocal { .. } | Self::FindLocalApp { .. } | Self::ListLocalApps { .. } | Self::LaunchLocal { .. } |
            Self::BindLocal { .. } | Self::UseLocal { .. } | Self::ObserveLocal { .. } | Self::ActLocal { .. })
    }
}

#[derive(Default, Deserialize)]
struct ActionRequest {
    action: String,
    element: Option<String>,
    frame: Option<String>,
    x: Option<u32>,
    y: Option<u32>,
    x2: Option<u32>,
    y2: Option<u32>,
    #[serde(skip)]
    waypoints: Vec<[u32; 2]>,
    #[serde(default)]
    button: Button,
    count: Option<u8>,
    ms: Option<u64>,
    #[serde(default)]
    dx: i32,
    #[serde(default)]
    dy: i32,
    text: Option<String>,
    option: Option<String>,
    key: Option<String>,
    value: Option<Value>,
    modifiers: Option<Vec<String>>,
    #[serde(skip)]
    expected_edit: Option<input::EditState>,
}

struct Frame {
    id: String,
    surface: Option<String>,
    width: u32,
    height: u32,
    source: Source,
    source_time: u64,
    pixels: Option<crate::desktop_media::FrameGrid>,
}

impl Frame {
    fn check_point(&self, grid: &crate::desktop_media::FrameGrid, x: u32, y: u32) -> LiveResult<()> {
        if x >= self.width || y >= self.height {
            return Err("point_outside_window");
        }
        if self.pixels.as_ref().is_some_and(|old| {
            old.layout_changed(grid) || old.point_changed(grid, x, y, self.width, self.height)
        }) {
            return Err("stale_frame");
        }
        Ok(())
    }
}

#[derive(Default)]
struct Runtime {
    candidates: Vec<Candidate>,
    pending_open: Option<apps::OpenRequest>,
    grants: HashMap<String, Grant>,
    next_grant: u64,
    generation: u64,
    session: Option<Session>,
}

struct Grant {
    target: Target,
    progress: Progress,
}

struct Session {
    grant: String,
    target: Target,
    source: Source,
    stream: Option<WindowVideo>,
    controls: Vec<Control>,
    observed_surface: Option<String>,
    observed_focus: Option<accessibility::AXUIElement>,
    observed_navigation: bool,
    observed_edits: HashMap<String, input::EditState>,
    generation: u64,
    frame: Option<Frame>,
    pointer: Pointer,
    surface_stream: Option<WindowVideo>,
    progress: Progress,
    summary: Vec<Value>,
    truncated: bool,
}

#[derive(Clone)]
struct Intent {
    action: String,
    semantic: Option<String>,
    point: Option<(u32, u32)>,
    variant: Value,
}

impl Intent {
    fn equivalent(&self, other: &Self) -> bool {
        let same_action = self.action == other.action;
        let overlapping = match (self.point, other.point) {
            (Some((x, y)), Some((xx, yy))) => x.abs_diff(xx) <= 24 && y.abs_diff(yy) <= 16,
            _ => false,
        };
        if self.semantic.is_some() && other.semantic.is_some() {
            same_action && self.semantic == other.semantic && self.variant == other.variant
        } else {
            same_action && overlapping && self.variant == other.variant
        }
    }
}

#[derive(Default, Clone)]
struct Progress {
    last: Option<Intent>,
    misses: u8,
    uncertain: bool,
    blocked: u8,
}

impl Progress {
    fn check(&mut self, intent: &Intent) -> LiveResult<()> {
        if self
            .last
            .as_ref()
            .is_some_and(|last| last.equivalent(intent))
        {
            if self.uncertain {
                return Err("effect_unknown");
            }
            if self.misses >= 2 {
                self.blocked += 1;
                return Err(if self.blocked >= 2 {
                    "no_progress_terminal"
                } else {
                    "no_progress"
                });
            }
        }
        Ok(())
    }

    fn record(&mut self, intent: Intent, receipt: &Receipt, changed: bool) {
        if receipt.dispatch == "none" {
            return;
        }
        let uncertain = receipt.dispatch == "unknown"
            || receipt.error.is_some_and(|e| {
                matches!(
                    e,
                    "effect_unknown"
                        | "pawlive_stopped"
                        | "ambiguous_route"
                        | "stale_frame"
                        | "target_in_use"
                        | "permissions_revoked"
                        | "desktop_locked"
                        | "window_not_found"
                        | "event_creation_failed"
                )
            });
        let same = self
            .last
            .as_ref()
            .is_some_and(|last| last.equivalent(&intent));
        self.misses = if changed || receipt.effect == "verified" {
            0
        } else if same {
            self.misses.saturating_add(1)
        } else {
            1
        };
        self.uncertain = uncertain;
        self.last = Some(intent);
        self.blocked = 0;
    }
}

impl Runtime {
    fn execute(&mut self, cmd: Command) -> LiveResult<Value> {
        let result = self.command(cmd);
        let mut reply = match result {
            Ok(reply) => reply,
            Err(error) => json!(Receipt::idle(Some(error))),
        };
        reply["active_target"] = json!(self.session.as_ref().map(|s| &s.grant));
        Ok(reply)
    }

    fn command(&mut self, cmd: Command) -> LiveResult<Value> {
        self.grants
            .retain(|_, grant| grant.target.current_source().is_ok());
        if self
            .session
            .as_ref()
            .is_some_and(|s| !self.grants.contains_key(&s.grant))
        {
            self.session = None;
        }
        match cmd {
            Command::BeginLocal { .. } | Command::AdvanceLocal { .. } | Command::ResolveLocal { .. }
            | Command::FindLocalApp { .. } | Command::ListLocalApps { .. } | Command::LaunchLocal { .. } | Command::BindLocal { .. }
            | Command::UseLocal { .. } | Command::ObserveLocal { .. } | Command::ActLocal { .. } => {
                Err("invalid_local_mode")
            }
            Command::BeginInput { .. } | Command::ReadInput { .. } | Command::ReadWindowInput { .. } => Err("invalid_input_mode"),
            Command::ListApps { query, cursor } => {
                apps::list_apps(query.as_deref(), cursor.as_deref())
            }
            Command::ListWindows { app, cursor } => {
                target::permissions()?;
                let windows = target::resolve(&app, None);
                apps::page("windows", &app, &windows, cursor.as_deref())
            }
            Command::Resolve { app, title } => {
                target::permissions()?;
                self.candidates = target::resolve(&app, title.as_deref());
                Ok(json!({"candidates": self.candidates}))
            }
            Command::PrepareOpen { app, kind } => {
                target::permissions()?;
                self.pending_open = None;
                let prepared = apps::OpenRequest::prepare(&app, kind)?;
                if !prepared.describes_document() {
                    let candidates = target::resolve(&prepared.app.id, None);
                    if !candidates.is_empty() {
                        return Ok(json!({"candidates": candidates}));
                    }
                }
                let reply = prepared.describe();
                self.pending_open = Some(prepared);
                Ok(reply)
            }
            Command::OpenAndBind {} => {
                let request = self.pending_open.take().ok_or("attach_required")?;
                let document = request.describes_document();
                let candidates = match request.open(|| Ok(())) {
                    Ok(candidates) => candidates,
                    Err((error, dispatched)) => {
                        let receipt = if dispatched {
                            Receipt::unknown("launch")
                        } else {
                            Receipt::idle(None)
                        };
                        let mut reply = json!(receipt);
                        reply["error"] = json!(error);
                        return Ok(reply);
                    }
                };
                if document && candidates.len() == 1 {
                    let Some(candidate) = candidates.into_iter().next() else {
                        unreachable!()
                    };
                    return self
                        .grant(candidate)
                        .or_else(|error| Ok(json!(Receipt::sent("launch", false, Some(error)))));
                }
                let mut reply = json!(Receipt::sent("launch", true, None));
                reply["launched"] = json!(true);
                reply["candidates"] = json!(candidates);
                Ok(reply)
            }
            Command::Bind { window } => {
                let candidate = self
                    .candidates
                    .drain(..)
                    .find(|c| c.id == window)
                    .ok_or("window_not_found")?;
                self.grant(candidate.recheck()?)
            }
            Command::Switch { target } => self.switch(&target),
            Command::Detach { target } => {
                let grant = self.session.as_ref().is_some_and(|s| s.grant == target);
                if grant {
                    self.session = None;
                }
                if self.grants.remove(&target).is_none() && !grant {
                    return Err("target_changed");
                }
                Ok(json!({"detached": target}))
            }
            Command::Act { request } => {
                let session = self.session.as_mut().ok_or("attach_required")?;
                self.generation += 1;
                session.generation = self.generation;
                let result = session.step(request);
                let error = match &result {
                    Ok(reply) => reply["error"].as_str(),
                    Err(error) => Some(*error),
                };
                if matches!(error, Some("target_changed" | "window_not_found")) {
                    self.grants.remove(&session.grant);
                    self.session = None;
                }
                result
            }
        }
    }

    fn grant(&mut self, candidate: Candidate) -> LiveResult<Value> {
        let target = Target::bind(candidate)?;
        self.next_grant += 1;
        let grant = format!("w{}", self.next_grant);
        let reply = self.bind(grant.clone(), target.clone(), Progress::default())?;
        self.grants.insert(
            grant,
            Grant {
                target,
                progress: Progress::default(),
            },
        );
        Ok(reply)
    }

    fn switch(&mut self, grant: &str) -> LiveResult<Value> {
        if let Some(active) = self.session.as_mut().filter(|s| s.grant == grant) {
            self.generation += 1;
            active.generation = self.generation;
            let mut reply = active.step(ActionRequest {
                action: "wait".into(),
                ms: Some(0),
                ..Default::default()
            })?;
            reply["window"] = json!(active.target.candidate());
            return Ok(reply);
        }
        let saved = self.grants.get(grant).ok_or("target_changed")?;
        let mut target = saved.target.clone();
        let progress = saved.progress.clone();
        if let Err(error) = target.revalidate() {
            self.grants.remove(grant);
            return Err(error);
        }
        self.bind(grant.into(), target, progress)
    }

    fn bind(&mut self, grant: String, target: Target, progress: Progress) -> LiveResult<Value> {
        let identity = json!(target.candidate());
        let source = target.source()?;
        if let Some(previous) = self.session.take() {
            if let Some(saved) = self.grants.get_mut(&previous.grant) {
                saved.progress = previous.progress;
            }
        }
        self.generation += 1;
        let started = Instant::now();
        let stream = capture(source);
        let mut session = Session::new(grant, target, source, stream, self.generation, progress);
        let mut clip = session.stream.as_ref().and_then(|s| {
            s.recent(Duration::from_secs(8).saturating_sub(started.elapsed()))
                .ok()
        });
        let current = session.target.source()?;
        if current != source {
            session.source = current;
            session.stream = capture(current);
            clip = session
                .stream
                .as_ref()
                .and_then(|s| s.recent(Duration::from_secs(5)).ok());
            if session.target.source()? != current {
                clip = None;
            }
        }
        let mut reply = session.feedback(
            Receipt::idle(None),
            clip.map(|clip| (clip, session.source)),
            None,
            None,
            None,
        );
        reply["window"] = identity;
        self.session = Some(session);
        Ok(reply)
    }
}

fn capture(source: Source) -> Option<WindowVideo> {
    let [_, _, w, h] = source.bounds;
    let scale = (1600.0 / f64::from(w.max(h))).min(1.0);
    let dim = |edge| ((f64::from(edge) * scale).round() as u32 & !1).max(2);
    WindowVideo::start_with_cursor(source, dim(w), dim(h), Duration::from_secs(3), false).ok()
}

impl Session {
    fn new(grant: String, target: Target, source: Source, stream: Option<WindowVideo>, generation: u64, progress: Progress) -> Self {
        Self {
            grant, target, source, stream, generation, progress, controls: vec![],
            observed_surface: None, observed_focus: None, observed_navigation: false,
            observed_edits: HashMap::new(), frame: None, pointer: Pointer::default(),
            surface_stream: None, summary: vec![], truncated: true,
        }
    }
    fn step(&mut self, action: ActionRequest) -> LiveResult<Value> {
        let source = self.target.source()?;
        if !self.target.has_ax_identity()
            && self
                .stream
                .as_ref()
                .is_none_or(|stream| !stream.has_recent_samples())
        {
            return Err("target_changed");
        }
        let needs_warmup = self.source != source;
        if needs_warmup || self.stream.is_none() {
            self.frame = None;
            self.source = source;
            self.stream = capture(source);
        }
        let started = Instant::now();
        let mut intent = None;
        let mut detail = None;
        let mode = action.action.clone();
        self.target.refresh_ax();
        self.target.refresh_surface();
        let dispatched_at = clock_us();
        let receipt = self
            .dispatch(action, &mut intent, &mut detail)
            .unwrap_or_else(|e| Receipt::idle(Some(e)));
        let after =
            (receipt.dispatch != "none").then_some(receipt.event_time.unwrap_or(dispatched_at));
        self.target.refresh_ax();
        self.target.refresh_surface();
        if self.target.active_surface().is_none()
            && self
                .target
                .menu_intent
                .as_ref()
                .is_some_and(|(t, _)| t.elapsed().as_millis() < 150)
        {
            thread::sleep(Duration::from_millis(45));
            self.target.refresh_surface();
        }
        let surface = self.target.active_surface().and_then(|s| s.source);
        if self.surface_stream.as_ref().map(|stream| stream.source) != surface {
            self.surface_stream = surface.and_then(capture);
        }
        let budget = if needs_warmup {
            Duration::from_secs(5)
        } else if after.is_some() {
            Duration::from_millis(1350)
        } else {
            Duration::from_millis(250)
        };
        let overlay = self.surface_stream.as_ref().and_then(|s| {
            s.recent(Duration::from_millis(700))
                .ok()
                .map(|clip| (clip, s.source))
        });
        let clip = overlay.or_else(|| {
            if surface.is_some() {
                return None;
            }
            self.stream.as_ref().and_then(|s| {
                after
                    .and_then(|time| s.recent_after(time, budget).ok())
                    .or_else(|| {
                        s.recent(if after.is_some() {
                            Duration::ZERO
                        } else {
                            budget
                        })
                        .ok()
                    })
                    .map(|clip| (clip, s.source))
            })
        });
        let previous_surface = self.target.active_surface().map(|s| s.id.clone());
        self.target.refresh_surface();
        let current_surface = self.target.active_surface().map(|s| s.id.clone());
        let clip = if previous_surface == current_surface {
            clip
        } else {
            None
        };
        match self.target.source() {
            Ok(current) if current == self.source => {
                let mut reply = self.feedback(receipt, clip, after, intent, detail);
                reply["timing"] = json!({"action":mode,"native_ms":started.elapsed().as_millis()});
                Ok(reply)
            }
            other => {
                self.frame = None;
                let mut reply = json!(receipt);
                if reply["error"].is_null() {
                    reply["error"] = json!(other.err().unwrap_or("stale_frame"));
                }
                reply["visual"] = json!({"available":false});
                Ok(reply)
            }
        }
    }

    fn dispatch(
        &mut self,
        a: ActionRequest,
        intent: &mut Option<Intent>,
        detail: &mut Option<Value>,
    ) -> LiveResult<Receipt> {
        self.dispatch_with_focus(a, intent, detail, None)
    }

    fn dispatch_with_focus(
        &mut self,
        a: ActionRequest,
        intent: &mut Option<Intent>,
        detail: &mut Option<Value>,
        focus: Option<&accessibility::AXUIElement>,
    ) -> LiveResult<Receipt> {
        let action = a.action.as_str();
        if action == "wait" {
            thread::sleep(Duration::from_millis(a.ms.unwrap_or(500).clamp(0, 1500)));
            return Ok(Receipt::idle(None));
        }
        if let Some(element) = a.element {
            if self.observed_surface.as_deref()
                != self.target.active_surface().map(|s| s.id.as_str())
            {
                return Err("stale_control");
            }
            if let Some(frame) = a.frame.as_deref() {
                self.check_frame(frame)?;
            }
            if !target::ax_available() {
                target::request_ax_access();
                return Err("accessibility_permission_required");
            }
            let control = self.controls.iter().find(|c| c.id == element).ok_or(
                if self.target.window.is_none() {
                    "ax_unavailable"
                } else {
                    "stale_control"
                },
            )?;
            *detail = Some(control.info.clone());
            let action = match action {
                "type" => Action::Type(
                    a.text
                        .filter(|s| !s.is_empty() && s.len() <= 4096)
                        .ok_or("invalid_action")?,
                    a.expected_edit,
                ),
                "click" => Action::Click,
                "select" => Action::Select(a.option),
                "set_value" => Action::SetValue(a.value.ok_or("invalid_action")?),
                "confirm" => Action::Confirm,
                "scroll" => Action::Scroll,
                "press_key" => Action::Key(a.key.ok_or("invalid_action")?),
                _ => return Err("invalid_action"),
            };
            if !control.info["actions"]
                .as_array()
                .is_some_and(|actions| actions.iter().any(|x| x == action.name()))
            {
                return Err("unsupported_action");
            }
            let signature = Intent {
                action: action.name().to_owned(),
                semantic: Some(control_key(&control.info)),
                point: None,
                variant: match &action {
                    Action::Select(s) => json!(s),
                    Action::SetValue(v) => v.clone(),
                    Action::Type(s, _) | Action::Key(s) => json!(s),
                    Action::Click => json!([0, 1]),
                    _ => Value::Null,
                },
            };
            self.progress.check(&signature)?;
            *intent = Some(signature);
            let node = control.ax.clone();
            let role = control.info["role"].as_str().unwrap_or_default();
            let menu_trigger = matches!(role, "AXPopUpButton" | "AXMenuButton" | "AXComboBox")
                && matches!(&action, Action::Click | Action::Select(Some(_)));
            let before_menu = self.target.shown_menu();
            if menu_trigger && self.target.active_surface().is_none_or(|s| s.kind != "menu") {
                self.target.menu_trigger = Some(node.clone());
            }
            let action_name = action.name();
            let receipt = self.target.perform_ax(&node, action)?;
            if receipt.dispatch == "sent"
                && (menu_trigger || matches!(action_name, "click" | "press_key"))
            {
                self.target.note_menu_action(before_menu);
            }
            Ok(receipt)
        } else {
            let id = a.frame.as_deref().ok_or("invalid_action")?;
            if matches!(action, "type_text" | "press_key" | "hotkey") {
                self.check_frame(id)?;
                let before_menu = self.target.shown_menu();
                let arg =
                    if action == "type_text" { a.text } else { a.key }.ok_or("invalid_action")?;
                let signature = Intent {
                    action: action.to_owned(),
                    semantic: Some(self.grant.clone()),
                    point: None,
                    variant: json!(arg),
                };
                self.progress.check(&signature)?;
                *intent = Some(signature);
                let receipt = if action == "type_text" {
                    self.target.type_text(focus, &arg)
                } else {
                    self.target.press_key(focus, &arg)
                }?;
                if action != "type_text" && receipt.dispatch == "sent" {
                    self.target.note_menu_action(before_menu);
                }
                return Ok(receipt);
            }
            let flags = crate::desktop_keys::modifier_flags(
                a.modifiers
                    .as_deref()
                    .unwrap_or_default()
                    .iter()
                    .map(String::as_str),
            )
            .ok_or("invalid_action")?;
            let (x, y) = a.x.zip(a.y).ok_or("invalid_action")?;
            let point = self.point(id, x, y)?;
            let (gesture, variant) = match action {
                "move" => (Gesture::Move(a.ms.unwrap_or(0)), Value::Null),
                "click" if matches!(a.count, None | Some(1 | 2)) => (
                    Gesture::Click(a.button, a.count.unwrap_or(1)),
                    json!([a.button as u8, a.count.unwrap_or(1)]),
                ),
                "drag" => {
                    let waypoints = if a.waypoints.is_empty() {
                        vec![[
                            a.x2.ok_or("invalid_action")?,
                            a.y2.ok_or("invalid_action")?,
                        ]]
                    } else {
                        a.waypoints
                    };
                    let points = waypoints.iter()
                        .map(|&[x, y]| self.point(id, x, y))
                        .collect::<LiveResult<Vec<_>>>()?;
                    (Gesture::Drag(a.button, points), json!(waypoints))
                }
                "hold" if self.target.ticket.is_some() => (Gesture::Hold, Value::Null),
                "drag_to" if self.target.ticket.is_some() => (Gesture::DragTo, Value::Null),
                "scroll"
                    if (a.dx != 0 || a.dy != 0)
                        && a.dx.unsigned_abs().max(a.dy.unsigned_abs()) <= 2400 =>
                {
                    (
                        Gesture::Scroll(a.dx, a.dy),
                        json!([a.dx.signum(), a.dy.signum()]),
                    )
                }
                _ => return Err("invalid_action"),
            };
            let semantic = if action == "click"
                && self.frame.as_ref().is_some_and(|f| f.source == self.source)
            {
                let wx = point.x - f64::from(self.source.bounds[0]);
                let wy = point.y - f64::from(self.source.bounds[1]);
                self.controls
                    .iter()
                    .filter_map(|control| {
                        if !control.info["actions"]
                            .as_array()?
                            .iter()
                            .any(|a| a == "click")
                        {
                            return None;
                        }
                        let rect = control.info["window_rect"].as_array()?;
                        let (left, top, w, h) = (
                            rect.first()?.as_f64()?,
                            rect.get(1)?.as_f64()?,
                            rect.get(2)?.as_f64()?,
                            rect.get(3)?.as_f64()?,
                        );
                        (wx >= left && wy >= top && wx < left + w && wy < top + h)
                            .then_some((w * h, control))
                    })
                    .min_by(|a, b| a.0.total_cmp(&b.0))
                    .map(|(_, c)| control_key(&c.info))
            } else {
                None
            };
            let signature = Intent {
                action: action.to_owned(),
                semantic,
                point: Some((x, y)),
                variant: if flags.is_empty() {
                    variant
                } else {
                    json!([variant, flags.bits()])
                },
            };
            if !matches!(action, "move" | "hold" | "drag_to") {
                self.progress.check(&signature)?;
                *intent = Some(signature);
            }
            *detail = Some(
                json!({"window":self.frame.as_ref().map(|f| f.source.window_id),"frame":id,"point":[x,y],
                "age_ms":self.frame.as_ref().map(|f| clock_us().saturating_sub(f.source_time) / 1000)}),
            );
            let before_menu = (action == "click")
                .then(|| self.target.shown_menu())
                .flatten();
            let result = self.pointer.perform(
                &self.target,
                self.frame.as_ref().unwrap().source,
                point,
                gesture,
                flags,
            )?;
            if action == "click"
                && result.dispatch == "sent"
                && self.target.active_surface().is_none()
            {
                self.target.note_menu_action(before_menu);
            }
            Ok(result)
        }
    }

    fn check_frame(&self, id: &str) -> LiveResult<&Frame> {
        let f = self
            .frame
            .as_ref()
            .filter(|f| f.id == id)
            .ok_or("stale_frame")?;
        let active = self.target.active_surface();
        if f.surface.as_deref() != active.map(|s| s.id.as_str())
            || self.target.action_source(f.source)? != f.source
        {
            return Err("stale_frame");
        }
        Ok(f)
    }

    fn point(&self, id: &str, x: u32, y: u32) -> LiveResult<CGPoint> {
        let f = self.check_frame(id)?;
        if self
            .target
            .active_surface()
            .is_some_and(|s| !s.inline && s.source.is_none())
        {
            return Err("surface_ax_only");
        }
        if x >= f.width || y >= f.height {
            return Err("point_outside_window");
        }
        let stream = if f.source == self.source {
            self.stream.as_ref()
        } else {
            self.surface_stream.as_ref()
        };
        if let Some(current) = stream.and_then(WindowVideo::latest_grid) {
            f.check_point(&current, x, y)?;
        }
        let [left, top, width, height] = f.source.bounds.map(f64::from);
        Ok(CGPoint::new(
            left + (f64::from(x) + 0.5) * width / f64::from(f.width),
            top + (f64::from(y) + 0.5) * height / f64::from(f.height),
        ))
    }

    fn feedback(
        &mut self,
        receipt: Receipt,
        clip: Option<(Clip, Source)>,
        after: Option<u64>,
        intent: Option<Intent>,
        detail: Option<Value>,
    ) -> Value {
        self.target.refresh_ax();
        let surface = self.target.active_surface();
        let (controls, reason) = self.target.controls(
            self.generation,
            surface.and_then(|s| s.source).unwrap_or(self.source),
        );
        let surface_id = surface.map(|s| s.id.clone());
        let surface_kind = surface
            .filter(|s| s.inline || s.source.is_some())
            .map_or("window", |s| s.kind);
        self.observed_surface.clone_from(&surface_id);
        let summary: Vec<_> = controls.iter().map(|c| c.info.clone()).collect();
        let state = summary
            .iter()
            .cloned()
            .map(|mut v| {
                let obj = v.as_object_mut().unwrap();
                for k in ["id", "parent", "window_rect", "intersects_window"] {
                    obj.remove(k);
                }
                v
            })
            .collect::<Vec<_>>();
        let controls_changed = reason.is_none().then_some(state != self.summary);
        let ax_changed = !self.truncated && controls_changed == Some(true);
        self.truncated = reason.is_some();
        self.controls = controls;
        self.summary = state;
        let fresh = clip
            .as_ref()
            .zip(after)
            .is_some_and(|((clip, _), t)| clip.source_time >= t);
        let visual_changed = self.frame.as_ref().and_then(|f| {
            f.pixels
                .as_ref()
                .zip(
                    clip.as_ref()
                        .filter(|c| c.1 == f.source)
                        .and_then(|c| c.0.grid.as_ref()),
                )
                .map(|(old, new)| {
                    if let Some((x, y)) = intent.as_ref().and_then(|i| i.point) {
                        old.point_changed(new, x, y, f.width, f.height) || old.layout_changed(new)
                    } else {
                        old.layout_changed(new)
                    }
                })
        });
        if let Some(intent) = intent {
            self.progress.record(
                intent,
                &receipt,
                ax_changed || fresh && visual_changed == Some(true),
            );
        }
        let mut reply = json!(receipt);
        reply["target"] = json!(detail);
        if receipt.error == Some("unsupported_action") {
            reply["allowed_actions"] = reply["target"]["actions"].clone();
        }
        if receipt.effect == "verified" {
            reply["verified_scope"] = json!(if receipt.via == Some("ax_selected_text") {
                "text"
            } else {
                "control_value"
            });
        }
        reply["changes"] =
            json!({"controls_changed":controls_changed,"visual_changed":visual_changed});
        reply["controls"] = json!(summary);
        reply["ax"] = json!({"status":if self.target.window.is_some() {"available"}else{"unavailable"},
            "truncated":reason.is_some() && reason != Some("unavailable"),"reason":reason});
        if let Some(surface) = surface {
            reply["surface"] = json!({"id": surface.id, "kind": surface.kind,
                "coordinate_available": (surface.inline || surface.source.is_some()) && clip.is_some()});
        }
        self.frame = clip.map(|(clip, source)| {
            let id = Uuid::new_v4().simple().to_string();
            reply["visual"] = json!({"available":true,"kind":"video","id":id,"width":clip.width,
                "height":clip.height,"duration_ms":clip.duration_ms,"fresh_after_action":fresh,
                "surface":surface_kind,
                "age_ms":clock_us().saturating_sub(clip.source_time) / 1000});
            reply["video_b64"] = json!(STANDARD.encode(clip.mp4));
            Frame {
                id,
                surface: surface_id,
                width: clip.width,
                height: clip.height,
                source,
                source_time: clip.source_time,
                pixels: clip.grid,
            }
        });
        if self.frame.is_none() {
            reply["visual"] = json!({"available":false,"error":"video_unavailable"});
        }
        reply
    }
}

fn control_key(info: &Value) -> String {
    if let Some(id) = info["identifier"].as_str().filter(|id| !id.is_empty()) {
        format!("{}/{}", info["role"], id)
    } else {
        format!("{}/{}/{}", info["role"], info["label"], info["window_rect"])
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn feedback_progress() {
        let mut progress = Progress::default();
        let intent = |x, y| Intent {
            action: "click".into(),
            semantic: None,
            point: Some((x, y)),
            variant: json!([0, 1]),
        };
        let receipt = Receipt::sent("pid_click", false, None);
        progress.record(intent(70, 141), &receipt, false);
        assert!(progress.check(&intent(90, 147)).is_ok());
        progress.record(intent(90, 147), &receipt, false);
        assert_eq!(progress.check(&intent(105, 140)), Err("no_progress"));
        assert!(progress.check(&intent(210, 140)).is_ok());
    }
}
