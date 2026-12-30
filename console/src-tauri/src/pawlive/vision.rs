//! Snapshot-based grounding for the PawLive window. All writes still use Session.

use base64::{engine::general_purpose::STANDARD, Engine};
use core_foundation::base::TCFType;
use serde::Deserialize;
use serde_json::{json, Value};
use std::time::Duration;

use crate::desktop_media::{clock_us, still, FrameGrid, Source};

use super::{
    ax, input::Receipt, pointer::Button, target, ActionRequest, Frame, LiveResult, Session,
};

#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
pub(super) enum Action {
    Move {
        x: u32,
        y: u32,
    },
    TargetClick {
        x: u32,
        y: u32,
    },
    Click {
        x: u32,
        y: u32,
        #[serde(default)]
        button: Button,
        count: Option<u8>,
    },
    Drag {
        x: u32,
        y: u32,
        x2: u32,
        y2: u32,
    },
    DragPath {
        points: Vec<[u32; 2]>,
    },
    Hold {
        x: u32,
        y: u32,
    },
    DragTo {
        x: u32,
        y: u32,
    },
    Release,
    Scroll {
        x: u32,
        y: u32,
        dx: i32,
        dy: i32,
    },
    AxClick {
        r#ref: usize,
    },
    AxScroll {
        r#ref: usize,
    },
    Type {
        r#ref: usize,
        text: String,
    },
    SetValue {
        r#ref: usize,
        value: Value,
    },
    Select {
        r#ref: usize,
        option: Option<String>,
    },
    Confirm {
        r#ref: usize,
    },
    PressKey {
        key: String,
        #[serde(default)]
        cue_region: Option<[u32; 4]>,
    },
    TypeText {
        text: String,
    },
}

impl Action {
    fn field_ref(&self) -> Option<usize> {
        match self {
            Self::AxClick { r#ref }
            | Self::SetValue { r#ref, .. }
            | Self::Select { r#ref, option: Some(_) } => r#ref.checked_sub(1),
            _ => None,
        }
    }

    fn edits_field(&self, role: &str) -> bool {
        match self {
            Self::AxClick { .. } => matches!(role, "AXCheckBox" | "AXRadioButton"),
            Self::SetValue { .. } => ax::date_role(role) || role == "AXTextField",
            Self::Select { option: Some(_), .. } => role == "AXPopUpButton",
            _ => false,
        }
    }

    fn request(self, session: &Session, id: String) -> LiveResult<ActionRequest> {
        let mut req = ActionRequest {
            frame: Some(id),
            ..Default::default()
        };
        let mut point = |x, y| {
            req.x = Some(x);
            req.y = Some(y);
        };
        let mut ax = None;
        req.action = match self {
            Self::Move { x, y } => {
                point(x, y);
                "move"
            }
            Self::TargetClick { x, y } => {
                let frame = session.frame.as_ref().ok_or("stale_frame")?;
                if !session.allows_target_click() {
                    return Err("background_unsupported");
                }
                let [_, _, w, h] = frame.source.bounds;
                let px = (f64::from(x) + 0.5) * f64::from(w) / f64::from(frame.width);
                let py = (f64::from(y) + 0.5) * f64::from(h) / f64::from(frame.height);
                if session.controls.iter().any(|control| {
                    <[f64; 4]>::deserialize(&control.info["window_rect"])
                        .is_ok_and(|[left, top, w, h]| {
                            (left..left + w).contains(&px) && (top..top + h).contains(&py)
                        })
                }) {
                    return Err("unsupported_action");
                }
                // An inactive web view can consume an ordinary click. Command
                // is observable by the page, so never add it to normal clicks.
                point(x, y);
                req.modifiers = Some(vec!["cmd".into()]);
                "click"
            }
            Self::Click {
                x,
                y,
                button,
                count,
            } => {
                point(x, y);
                req.button = button;
                req.count = count;
                "click"
            }
            Self::Drag { x, y, x2, y2 } => {
                point(x, y);
                req.waypoints.push([x2, y2]);
                "drag"
            }
            Self::DragPath { points }
                if (3..=16).contains(&points.len()) && session.target.active_surface().is_none() =>
            {
                let [x, y] = points[0];
                point(x, y);
                req.waypoints = points.into_iter().skip(1).collect();
                "drag"
            }
            Self::Hold { x, y } if session.target.active_surface().is_none() => {
                point(x, y);
                "hold"
            }
            Self::DragTo { x, y } if session.target.active_surface().is_none() => {
                point(x, y);
                "drag_to"
            }
            Self::Scroll { x, y, dx, dy } => {
                point(x, y);
                req.dx = dx;
                req.dy = dy;
                "scroll"
            }
            Self::AxClick { r#ref } => {
                ax = Some(r#ref);
                "click"
            }
            Self::AxScroll { r#ref } => {
                ax = Some(r#ref);
                "scroll"
            }
            Self::Type { r#ref, text } => {
                ax = Some(r#ref);
                req.text = Some(text);
                "type"
            }
            Self::SetValue { r#ref, value } => {
                ax = Some(r#ref);
                req.value = Some(value);
                "set_value"
            }
            Self::Select { r#ref, option } => {
                ax = Some(r#ref);
                req.option = option;
                "select"
            }
            Self::Confirm { r#ref } => {
                ax = Some(r#ref);
                "confirm"
            }
            Self::PressKey { key, .. }
                if plain_key(&key) || KEYS.split_whitespace().any(|k| k == key) =>
            {
                req.key = Some(key);
                "press_key"
            }
            Self::TypeText { text } => {
                req.text = Some(text);
                "type_text"
            }
            _ => return Err("invalid_action"),
        }
        .into();
        if let Some(r) = ax {
            let control = session
                .controls
                .get(r.checked_sub(1).ok_or("stale_control")?)
                .ok_or("stale_control")?;
            let frame = session.frame.as_ref().ok_or("stale_frame")?;
            if let Some(value) = &req.value {
                let role = control.info["role"].as_str().unwrap_or_default();
                let valid = if role == "AXTextField" {
                    control.info["replaceable"] == true
                        && value.as_str().is_some_and(|s| {
                            !s.trim().is_empty()
                                && s.chars().count() <= 300
                                && !s.chars().any(char::is_control)
                        })
                        && target::ax_string(&control.ax, "AXValue").as_deref()
                            == control.info["value"].as_str()
                } else if ax::date_role(role) {
                    value.is_string()
                } else {
                    value.is_number()
                };
                if !valid {
                    return Err("invalid_action");
                }
            }
            if !session.target.owns(&control.ax)
                || !super::input::enabled(&control.ax)
                || target::ax_string(&control.ax, "AXSubrole").as_deref()
                    == Some("AXSecureTextField")
                || target::ax_string(&control.ax, "AXRole").as_deref()
                    != control.info["role"].as_str()
                || ax::control_label(&control.ax, control.info["role"].as_str().unwrap_or(""))
                    != control.info["label"].as_str().unwrap_or("")
                || json!(ax::bounds(&control.ax, frame.source)) != control.info["window_rect"]
                || ax::value(&control.ax, "AXValue") != control.info["value"]
            {
                return Err("stale_control");
            }
            if req.action == "type" {
                req.expected_edit = Some(
                    *session
                        .observed_edits
                        .get(&control.id)
                        .ok_or("stale_control")?,
                );
            }
            req.element = Some(control.id.clone());
        }
        Ok(req)
    }
}

const KEYS: &str =
    "tab shift+tab escape return space left right up down home end pageup pagedown cmd+a cmd+f cmd+l cmd+n cmd+t";

fn plain_key(key: &str) -> bool {
    matches!(key.as_bytes(), [b'a'..=b'z' | b'0'..=b'9'])
}

impl Session {
    fn allows_target_click(&self) -> bool {
        !self.target.foreground && self.target.active_surface().is_none()
            && self.observed_focus.is_none() && !self.controls.is_empty()
    }

    fn start_view_capture(
        &self,
        source: Source,
    ) -> impl FnOnce() -> LiveResult<(still::RgbImage, u64)> {
        let target = if source != self.source
            && self
                .target
                .active_surface()
                .is_some_and(|s| matches!(s.kind, "popover" | "sheet"))
        {
            still::Target::Panel {
                parent: self.source.window_id,
                child: source.window_id,
            }
        } else {
            still::Target::Window(source.window_id)
        };
        let (w, h) = still::bounded_dimensions(source.bounds[2], source.bounds[3]);
        let capture = still::start_capture(target, w, h, Duration::from_millis(700));
        move || {
            let image = capture().map_err(|_| "capture_failed")?;
            let rgb = image.rgb().map_err(|_| "capture_failed")?;
            Ok((rgb, image.captured_us))
        }
    }

    pub(super) fn refresh_view_target(&mut self) -> LiveResult<(Source, Option<String>)> {
        if self.target.had_ax_identity() {
            self.target.revalidate()?;
        } else {
            self.target.refresh_ax();
        }
        self.source = self.target.source()?;
        self.target.refresh_surface();
        let app_surface = self.target.active_surface();
        Ok((
            app_surface.and_then(|s| s.source).unwrap_or(self.source),
            app_surface.map(|s| s.id.clone()),
        ))
    }

    pub(super) fn observe_still(&mut self, pixels_only: bool) -> LiveResult<Value> {
        let (source, surface) = self.refresh_view_target()?;
        let before = self.frame.take();
        let root = self.source;
        // AX stays on the session thread while ScreenCaptureKit captures the same source.
        let capture = self.start_view_capture(source);
        let (controls, reason) = if pixels_only {
            (Vec::new(), None)
        } else {
            self.target.controls(self.generation + 1, source)
        };
        let (rgb, captured_us) = capture()?;
        let grid = FrameGrid::from_rgb(&rgb);
        let jpeg = rgb
            .jpeg(still::JPEG_QUALITY)
            .map_err(|_| "capture_failed")?;
        if jpeg.len() > 2 * 1024 * 1024 {
            return Err("frame_too_large");
        }
        self.generation += 1;
        if self.refresh_view_target()? != (source, surface.clone()) || self.source != root {
            return Err("stale_frame");
        }
        self.target.check_dispatch()?;
        let id = uuid::Uuid::new_v4().simple().to_string();
        let (width, height) = (rgb.width as u32, rgb.height as u32);
        let change = before.as_ref().and_then(|f| {
            f.pixels
                .as_ref()
                .map(|g| f.source != source || f.surface != surface || g.layout_changed(&grid))
        });
        if change == Some(true) {
            self.progress.misses = 0;
            self.progress.blocked = 0;
        }
        let list: Vec<_> = controls
            .iter()
            .enumerate()
            .map(|(index, control)| {
                let mut info = control.info.clone();
                let entry = info.as_object_mut().unwrap();
                entry.remove("id");
                entry.remove("parent");
                entry.remove("identifier");
                if let Some(rect) = entry.remove("window_rect") {
                    let [_, _, w, h] = source.bounds;
                    if let Some(rect) = rect.as_array().filter(|rect| rect.len() == 4) {
                        let image_rect: Vec<_> = rect
                            .iter()
                            .enumerate()
                            .map(|(i, value)| {
                                let scale = if i % 2 == 0 {
                                    f64::from(width) / f64::from(w)
                                } else {
                                    f64::from(height) / f64::from(h)
                                };
                                (value.as_f64().unwrap_or_default() * scale).round() as i32
                            })
                            .collect();
                        entry.insert("image_rect".into(), json!(image_rect));
                    }
                }
                entry.insert("ref".into(), json!(index + 1));
                info
            })
            .collect();
        let active = self.target.active_surface();
        let coordinate_available = active.is_none_or(|s| s.inline || s.source.is_some());
        self.observed_focus = self.target.safe_focus();
        let focus_ref = self.observed_focus.as_ref().and_then(|focus| {
            controls
                .iter()
                .position(|c| c.ax.as_CFType() == focus.as_CFType())
                .map(|i| i + 1)
        });
        self.observed_navigation = self.observed_focus.is_none() && self.target.window_navigation();
        self.observed_edits = controls
            .iter()
            .filter_map(|control| {
                control.info["actions"]
                    .as_array()?
                    .iter()
                    .any(|a| a == "type")
                    .then(|| super::input::EditState::read(&control.ax))
                    .flatten()
                    .map(|edit| (control.id.clone(), edit))
            })
            .collect();
        self.controls = controls;
        self.observed_surface.clone_from(&surface);
        self.frame = Some(Frame {
            id: id.clone(),
            source,
            surface,
            width,
            height,
            source_time: captured_us,
            pixels: Some(grid),
        });
        Ok(json!({
            "frame": id, "width": width, "height": height,
            "captured_us": captured_us, "jpeg": STANDARD.encode(jpeg),
            "focus_role": self.observed_focus.as_ref().and_then(|node| target::ax_string(node, "AXRole")),
            "focus_ref": focus_ref,
            "controls": list, "truncated": reason.is_some_and(|e| e != "unavailable"),
            "surface": active.map(|s| s.kind), "coordinate_available": coordinate_available,
            "target_click": self.allows_target_click() && reason.is_none(),
            "pointer_hold": coordinate_available && active.is_none(),
            "pointer_held": self.pointer.poll_hold(),
            "change": change, "app": self.target.candidate().app, "title": self.target.window.as_ref().and_then(|w| target::ax_string(w, "AXTitle"))
                .unwrap_or_else(|| self.target.candidate().title.clone()),
        }))
    }

    pub(super) fn act_still(&mut self, id: String, action: Action, background_fields: bool) -> LiveResult<Value> {
        if matches!(action, Action::Release) {
            let receipt = if self.pointer.release() {
                Receipt::sent("pid_release", false, None)
            } else {
                Receipt::idle(None)
            };
            return Ok(json!({
                "receipt": receipt, "refresh": true, "pointer_held": false,
                "event_time": (receipt.dispatch == "sent").then(clock_us),
            }));
        }
        if !matches!(action, Action::Hold { .. } | Action::DragTo { .. }) {
            self.pointer.release();
        }
        self.refresh_view_target()?;
        // An explicitly enabled sheet edit can stay on the same grant after
        // deactivation. Buttons, pointer gestures and key events never qualify.
        let inactive = background_fields && self.target.foreground
            && self.target.active_surface().is_some_and(|s| s.kind == "sheet")
            && action.field_ref().and_then(|i| self.controls.get(i))
                .and_then(|c| c.info["role"].as_str()).is_some_and(|role| action.edits_field(role))
            && matches!(self.target.writable(), Err("focus_lost"));
        if !inactive {
            return self.dispatch_still(id, action);
        }
        self.target.foreground = false;
        let result = self.dispatch_still(id, action);
        self.target.foreground = true;
        let mut result = result?;
        result["receipt"]["background_field"] = json!(true);
        Ok(result)
    }

    fn dispatch_still(&mut self, id: String, action: Action) -> LiveResult<Value> {
        self.target.writable()?;
        self.check_frame(&id)?;
        let cue_region = match &action {
            Action::PressKey { cue_region, .. } => *cue_region,
            _ => None,
        };
        let request = action.request(self, id.clone())?;
        if request.element.is_none() {
            let frame = self.check_frame(&id)?;
            let capture = self.start_view_capture(frame.source);
            let grid = FrameGrid::from_rgb(&capture()?.0);
            if let Some((x, y)) = request.x.zip(request.y) {
                frame.check_point(&grid, x, y)?;
                for &[x, y] in &request.waypoints {
                    frame.check_point(&grid, x, y)?;
                }
            } else {
                frame.check_layout(&grid, cue_region)?;
            }
            self.refresh_view_target()?;
            self.check_frame(&id)?;
        }
        self.target.check_dispatch()?;
        let started = clock_us();
        let navigation = self.observed_navigation
            && (request.key.as_deref().is_some_and(plain_key) || matches!(
                request.key.as_deref(),
                Some(
                    "left"
                        | "right"
                        | "up"
                        | "down"
                        | "home"
                        | "end"
                        | "pageup"
                        | "pagedown"
                        | "cmd+l"
                        | "cmd+f"
                )
            ))
            && self.target.window_navigation();
        let focus = if !navigation && matches!(request.action.as_str(), "type_text" | "press_key") {
            Some(
                self.observed_focus
                    .clone()
                    .ok_or("keyboard_target_unknown")?,
            )
        } else {
            None
        };
        let mut intent = None;
        let receipt = self
            .dispatch_with_focus(request, &mut intent, &mut None, focus.as_ref())
            .unwrap_or_else(|e| Receipt::idle(Some(e)));
        if let Some(intent) = intent {
            self.progress.record(intent, &receipt, false);
        }
        let event_time =
            (receipt.dispatch != "none").then(|| receipt.event_time.unwrap_or(started));
        self.target.refresh_surface();
        let refresh = self.check_frame(&id).is_err();
        Ok(json!({
            "app": self.target.candidate().app, "title": self.target.candidate().title,
            "receipt": receipt, "refresh": refresh, "event_time": event_time,
            "pointer_held": self.pointer.poll_hold(),
        }))
    }
}

impl Frame {
    fn check_layout(&self, next: &FrameGrid, region: Option<[u32; 4]>) -> LiveResult<()> {
        let old = self.pixels.as_ref().ok_or("stale_frame")?;
        let changed = match region {
            Some(bounds @ [x, y, x2, y2])
                if x < x2 && y < y2 && x2 <= self.width && y2 <= self.height =>
            {
                old.region_changed(next, bounds, self.width, self.height)
            }
            Some(_) => return Err("point_outside_window"),
            None => old.layout_changed(next),
        };
        if changed {
            return Err("stale_frame");
        }
        Ok(())
    }
}

#[test]
fn timed_key_checks_the_cue_without_rejecting_unrelated_animation() {
    let grid = |cue, background| {
        FrameGrid::from_rgb(&still::RgbImage {
            width: 100,
            height: 100,
            pixels: (0..10_000)
                .flat_map(|i| {
                    let value = if i / 100 < 20 && i % 100 < 20 { cue } else { background };
                    [value; 3]
                })
                .collect(),
        })
    };
    let frame = Frame {
        id: String::new(),
        source: Source {
            window_id: 1,
            pid: 1,
            bounds: [0, 0, 100, 100],
        },
        surface: None,
        width: 100,
        height: 100,
        source_time: 0,
        pixels: Some(grid(255, 0)),
    };
    let cue = Some([0, 0, 20, 20]);
    assert_eq!(frame.check_layout(&grid(255, 128), None), Err("stale_frame"));
    assert_eq!(frame.check_layout(&grid(255, 128), cue), Ok(()));
    assert_eq!(frame.check_layout(&grid(0, 128), cue), Err("stale_frame"));
}

#[test]
fn only_semantic_sheet_edits_can_continue_in_background() {
    let click = Action::AxClick { r#ref: 1 };
    assert!(click.edits_field("AXCheckBox"));
    assert!(!click.edits_field("AXButton"));
    assert!(!Action::PressKey {
        key: "return".into(),
        cue_region: None,
    }.edits_field("AXTextField"));
    assert!(Action::SetValue { r#ref: 2, value: json!("16:11") }.edits_field("AXDateTimeArea"));
}
