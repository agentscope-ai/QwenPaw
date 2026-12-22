//! Snapshot-based grounding for the PawLive window. All writes still use Session.

use base64::{engine::general_purpose::STANDARD, Engine};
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
        value: f64,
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
    },
    TypeText {
        text: String,
    },
}

impl Action {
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
                req.x2 = Some(x2);
                req.y2 = Some(y2);
                "drag"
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
            Self::SetValue { r#ref, value } if value.is_finite() => {
                ax = Some(r#ref);
                req.value = Some(json!(value));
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
            Self::PressKey { key } if KEYS.split_whitespace().any(|k| k == key) => {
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
    "tab shift+tab escape return space left right up down home end pageup pagedown cmd+a cmd+f";

fn capture(source: Source) -> LiveResult<still::CapturedImage> {
    let [_, _, w, h] = source.bounds;
    let (w, h) = still::bounded_dimensions(w, h);
    still::capture(
        still::Target::Window(source.window_id),
        w,
        h,
        Duration::from_millis(700),
    )
    .map_err(|_| "capture_failed")
}

impl Session {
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

    pub(super) fn observe_still(&mut self) -> LiveResult<Value> {
        let (source, surface) = self.refresh_view_target()?;
        let before = self.frame.take();
        let image = capture(source)?;
        let rgb = image.rgb().map_err(|_| "capture_failed")?;
        let grid = FrameGrid::from_rgb(&rgb);
        let jpeg = rgb
            .jpeg(still::JPEG_QUALITY)
            .map_err(|_| "capture_failed")?;
        if jpeg.len() > 2 * 1024 * 1024 {
            return Err("frame_too_large");
        }
        self.generation += 1;
        let (controls, reason) = self.target.controls(self.generation, source);
        if self.refresh_view_target()? != (source, surface.clone()) {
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
            source_time: image.captured_us,
            pixels: Some(grid),
        });
        Ok(json!({
            "frame": id, "width": width, "height": height,
            "captured_us": image.captured_us, "jpeg": STANDARD.encode(jpeg),
            "controls": list, "truncated": reason.is_some_and(|e| e != "unavailable"),
            "surface": active.map(|s| s.kind), "coordinate_available": coordinate_available,
            "change": change, "app": self.target.candidate().app, "title": self.target.candidate().title,
        }))
    }

    pub(super) fn act_still(&mut self, id: String, action: Action) -> LiveResult<Value> {
        self.refresh_view_target()?;
        self.target.writable()?;
        self.check_frame(&id)?;
        let request = action.request(self, id.clone())?;
        if request.element.is_none() {
            let frame = self.check_frame(&id)?;
            let grid =
                FrameGrid::from_rgb(&capture(frame.source)?.rgb().map_err(|_| "capture_failed")?);
            if let Some((x, y)) = request.x.zip(request.y) {
                frame.check_point(&grid, x, y)?;
                if let Some((x, y)) = request.x2.zip(request.y2) {
                    frame.check_point(&grid, x, y)?;
                }
            } else if frame
                .pixels
                .as_ref()
                .is_none_or(|old| old.layout_changed(&grid))
            {
                return Err("stale_frame");
            }
            self.refresh_view_target()?;
            self.check_frame(&id)?;
        }
        self.target.check_dispatch()?;
        let started = clock_us();
        let focus = if matches!(request.action.as_str(), "type_text" | "press_key") {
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
        }))
    }
}
