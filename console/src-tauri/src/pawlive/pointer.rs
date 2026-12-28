use core_graphics::{
    event::{CGEvent, CGEventFlags, CGEventType, CGMouseButton, EventField, ScrollEventUnit},
    event_source::{CGEventSource, CGEventSourceStateID},
    geometry::CGPoint,
};
use foreign_types::ForeignType;
use serde::Deserialize;
use std::{ffi::c_void, thread, time::Duration};

use super::{
    input::Receipt,
    server,
    target::{self, Target},
    LiveResult,
};
use crate::desktop_media::Source;

#[link(name = "CoreGraphics", kind = "framework")]
extern "C" {
    fn CGEventSetLocation(event: *mut c_void, location: CGPoint);
}

#[link(name = "pawlive_video", kind = "static")]
extern "C" {
    fn qp_set_event_window_location(event: *mut c_void, position: CGPoint) -> bool;
}

#[derive(Clone, Copy, Default, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(super) enum Button {
    #[default]
    Left,
    Right,
    Middle,
}

impl Button {
    fn types(self) -> (CGMouseButton, CGEventType, CGEventType, CGEventType) {
        use CGEventType::*;
        match self {
            Self::Left => (
                CGMouseButton::Left,
                LeftMouseDown,
                LeftMouseDragged,
                LeftMouseUp,
            ),
            Self::Right => (
                CGMouseButton::Right,
                RightMouseDown,
                RightMouseDragged,
                RightMouseUp,
            ),
            Self::Middle => (
                CGMouseButton::Center,
                OtherMouseDown,
                OtherMouseDragged,
                OtherMouseUp,
            ),
        }
    }
}

pub(super) enum Gesture {
    Move(u64),
    Click(Button, u8),
    Drag(Button, CGPoint),
    Scroll(i32, i32),
}

#[derive(Default)]
pub(super) struct Pointer {
    source: Option<CGEventSource>,
    point: Option<CGPoint>,
    sequence: u16,
}

// AppKit's NSEvent mouse constructor carries this window-number field.
const EVENT_WINDOW_NUMBER: u32 = 51;

fn window_location(source: Source, point: CGPoint) -> CGPoint {
    let [left, top, _, _] = source.bounds.map(f64::from);
    CGPoint::new(point.x - left, point.y - top)
}

fn stamp(event: &CGEvent, source: Source, point: CGPoint, flags: CGEventFlags) -> LiveResult<()> {
    // CoreGraphics keeps global and window-local positions separately.
    // Recording the target window number without the local position lands
    // outside AppKit controls even though the process receives the event.
    at(event, point);
    if !unsafe {
        qp_set_event_window_location(event.as_ptr().cast(), window_location(source, point))
    } {
        return Err("window_local_event_unsupported");
    }
    let id = i64::from(source.window_id);
    event.set_integer_value_field(EVENT_WINDOW_NUMBER, id);
    event.set_integer_value_field(EventField::MOUSE_EVENT_WINDOW_UNDER_MOUSE_POINTER, id);
    event.set_integer_value_field(
        EventField::MOUSE_EVENT_WINDOW_UNDER_MOUSE_POINTER_THAT_CAN_HANDLE_THIS_EVENT,
        id,
    );
    event.set_flags(flags);
    Ok(())
}

fn mouse(
    source: &CGEventSource,
    kind: CGEventType,
    point: CGPoint,
    button: CGMouseButton,
) -> LiveResult<CGEvent> {
    CGEvent::new_mouse_event(source.clone(), kind, point, button)
        .map_err(|_| "event_creation_failed")
}

struct Release<'a> {
    target: &'a Target,
    source: Source,
    up: Option<CGEvent>,
    point: CGPoint,
}

impl Drop for Release<'_> {
    fn drop(&mut self) {
        if let Some(up) = self.up.take() {
            let source = self.target.current_source().and_then(|root| {
                if root.window_id == self.source.window_id {
                    Ok(root)
                } else {
                    self.target.retained_surface(self.source)
                }
            });
            if source.is_ok_and(|source| {
                source.pid == self.source.pid && self.target.routes_to(source, self.point)
            }) {
                up.post_to_pid(self.source.pid);
            }
        }
    }
}

fn at(event: &CGEvent, point: CGPoint) {
    unsafe { CGEventSetLocation(event.as_ptr().cast(), point) };
}

impl Pointer {
    pub fn perform(
        &mut self,
        target: &Target,
        expected: Source,
        point: CGPoint,
        gesture: Gesture,
        flags: CGEventFlags,
    ) -> LiveResult<Receipt> {
        target::post_permission()?;
        target.route(expected, point)?;
        let via = match &gesture {
            Gesture::Move(_) => "pid_move",
            Gesture::Click(..) => "pid_click",
            Gesture::Drag(_, end) => {
                target.route(expected, *end)?;
                "pid_drag"
            }
            Gesture::Scroll(..) => "pid_scroll",
        };
        let total_parts = match &gesture {
            Gesture::Scroll(dx, dy) => Some(dx.unsigned_abs().max(dy.unsigned_abs()).div_ceil(120).max(1)),
            _ => None,
        };
        let mut sent = (None, 0);
        let outcome = self.send(target, expected, point, gesture, flags, &mut sent);
        let (event_time, sent_parts) = sent;
        if outcome.is_err() && event_time.is_none() {
            return Err(outcome.unwrap_err());
        }
        let mut receipt = Receipt::sent(via, false, outcome.err());
        receipt.event_time = event_time;
        if target.ticket.is_some() {
            receipt.total_parts = total_parts;
            receipt.sent_parts = total_parts.map(|_| sent_parts);
        }
        Ok(receipt)
    }

    fn send(
        &mut self,
        target: &Target,
        expected: Source,
        point: CGPoint,
        gesture: Gesture,
        flags: CGEventFlags,
        sent: &mut (Option<u64>, u32),
    ) -> LiveResult<()> {
        use CGEventType::MouseMoved;
        let source = match &self.source {
            Some(source) => source,
            None => self.source.insert(
                CGEventSource::new(CGEventSourceStateID::Private)
                    .map_err(|_| "event_creation_failed")?,
            ),
        };
        let moved = mouse(source, MouseMoved, point, CGMouseButton::Left)?;
        stamp(&moved, expected, point, flags)?;
        let prior = self.point.unwrap_or(point);
        delta(&moved, prior, point);
        target.check_dispatch()?;
        moved.post_to_pid(expected.pid);
        self.point = Some(point);

        match gesture {
            Gesture::Move(ms) => {
                sent.0 = Some(crate::desktop_media::clock_us());
                thread::sleep(Duration::from_millis(ms.min(750)));
            }
            Gesture::Scroll(dx, dy) => {
                for (i, dy, dx) in scroll_parts(dx, dy) {
                    target.route(expected, point)?;

                    let event = CGEvent::new_scroll_event(
                        source.clone(),
                        ScrollEventUnit::PIXEL,
                        2,
                        dy,
                        dx,
                        0,
                    )
                    .map_err(|_| "event_creation_failed")?;
                    stamp(&event, expected, point, flags)?;
                    target.check_dispatch()?;
                    sent.0 = Some(crate::desktop_media::clock_us());
                    event.post_to_pid(expected.pid);
                    sent.1 += 1;
                    if i {
                        thread::sleep(Duration::from_millis(16));
                    }
                }
            }
            Gesture::Click(..) | Gesture::Drag(..) => {
                let (button, count, end) = match gesture {
                    Gesture::Click(button, count) => (button, count, None),
                    Gesture::Drag(button, end) => (button, 1, Some(end)),
                    _ => unreachable!(),
                };
                let (button, down, dragged, up) = button.types();
                let clicks = count;
                for count in 1..=clicks {
                    target.route(expected, point)?;
                    self.sequence = self.sequence.wrapping_add(1);
                    let pair_event = |kind, position| -> LiveResult<CGEvent> {
                        let event = mouse(source, kind, position, button)?;
                        stamp(&event, expected, position, flags)?;
                        event.set_integer_value_field(
                            EventField::MOUSE_EVENT_NUMBER,
                            self.sequence.into(),
                        );
                        event.set_integer_value_field(
                            EventField::MOUSE_EVENT_CLICK_STATE,
                            count.into(),
                        );
                        Ok(event)
                    };
                    let down = pair_event(down, point)?;
                    let up = pair_event(up, point)?;
                    target.check_dispatch()?;
                    let mut release = Release {
                        target,
                        source: expected,
                        up: Some(up),
                        point,
                    };
                    sent.0 = Some(crate::desktop_media::clock_us());
                    down.post_to_pid(expected.pid);
                    if end.is_none() {
                        thread::sleep(Duration::from_millis(16));
                    }
                    if let Some(end) = end {
                        thread::sleep(Duration::from_millis(50));
                        for i in 1..=12 {
                            let f = f64::from(i) / 12.0;
                            let p = CGPoint::new(
                                point.x + (end.x - point.x) * f,
                                point.y + (end.y - point.y) * f,
                            );
                            target.route(expected, p)?;
                            let event = pair_event(dragged, p)?;
                            delta(&event, release.point, p);
                            sent.0 = Some(crate::desktop_media::clock_us());
                            target.check_dispatch()?;
                            event.post_to_pid(expected.pid);
                            release.point = p;
                            stamp(release.up.as_ref().unwrap(), expected, p, flags)?;
                            self.point = Some(p);
                            thread::sleep(Duration::from_millis(16));
                        }
                    }
                    target.route(expected, release.point)?;
                    sent.0 = Some(crate::desktop_media::clock_us());
                    release.up.take().unwrap().post_to_pid(expected.pid);
                    if count < clicks {
                        thread::sleep(Duration::from_millis(50));
                    }
                }
            }
        }
        // Move is harmless on its own. A movement before an unsuccessful click
        // does not cause the click to be reported as dispatched.
        if server::stopped() && sent.0.is_none() {
            return Err("pawlive_stopped");
        }
        Ok(())
    }
}

fn scroll_parts(dx: i32, dy: i32) -> impl Iterator<Item = (bool, i32, i32)> {
    let parts = i64::from(dx.unsigned_abs().max(dy.unsigned_abs()).div_ceil(120).max(1));
    (0..parts).map(move |i| {
        let portion = |d: i32| {
            let d = i64::from(d);
            (d * i / parts - d * (i + 1) / parts) as i32
        };
        (i + 1 < parts, portion(dy), portion(dx))
    })
}

fn delta(event: &CGEvent, from: CGPoint, to: CGPoint) {
    event.set_integer_value_field(
        EventField::MOUSE_EVENT_DELTA_X,
        (to.x - from.x).round() as i64,
    );
    event.set_integer_value_field(
        EventField::MOUSE_EVENT_DELTA_Y,
        (to.y - from.y).round() as i64,
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn projects_into_window_local_coordinates() {
        let local = window_location(
            Source {
                window_id: 7,
                pid: 99,
                bounds: [-100, 200, 300, 250],
            },
            CGPoint::new(-65.0, 300.0),
        );
        assert_eq!((local.x, local.y), (35.0, 100.0));
    }
}
