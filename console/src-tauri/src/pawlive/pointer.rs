use core_graphics::{
    event::{
        CGEvent, CGEventFlags, CGEventTapLocation, CGEventType, CGMouseButton, EventField,
        ScrollEventUnit,
    },
    event_source::{CGEventSource, CGEventSourceStateID},
    geometry::CGPoint,
};
use foreign_types::ForeignType;
use serde::Deserialize;
use std::{
    ffi::c_void,
    thread,
    time::{Duration, Instant},
};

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
    fn CGEventSourceButtonState(state: CGEventSourceStateID, button: CGMouseButton) -> bool;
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
    Drag(Button, Vec<CGPoint>),
    Hold,
    DragTo,
    Scroll(i32, i32),
}

impl Gesture {
    fn uses_foreground_pointer(&self, foreground: bool) -> bool {
        foreground && matches!(self, Self::Drag(..))
    }
}

fn post(event: &CGEvent, pid: i32, system: bool) {
    if system {
        event.post(CGEventTapLocation::HID);
    } else {
        event.post_to_pid(pid);
    }
}

#[derive(Default)]
pub(super) struct Pointer {
    source: Option<CGEventSource>,
    point: Option<CGPoint>,
    sequence: u16,
    held: Option<Held>,
}

const HOLD_LEASE: Duration = Duration::from_secs(5);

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
    system: bool,
}

impl Drop for Release<'_> {
    fn drop(&mut self) {
        if let Some(up) = self.up.take() {
            if self.system {
                // Clear the held button even if focus changed during the drag.
                post(&up, self.source.pid, true);
            } else {
                release_at(self.target, self.source, self.point, up);
            }
        }
    }
}

fn release_at(target: &Target, original: Source, point: CGPoint, up: CGEvent) -> bool {
    let source = target.current_source().and_then(|root| {
        if root.window_id == original.window_id {
            Ok(root)
        } else {
            target.retained_surface(original)
        }
    });
    if source.is_ok_and(|source| source.pid == original.pid && target.routes_to(source, point)) {
        up.post_to_pid(original.pid);
        true
    } else {
        false
    }
}

struct Held {
    target: Target,
    source: Source,
    up: Option<CGEvent>,
    point: CGPoint,
    expires: Instant,
}

impl Held {
    fn release(&mut self) -> bool {
        self.up.take().is_some_and(|up| {
            release_at(&self.target, self.source, self.point, up)
        })
    }
}

impl Drop for Held {
    fn drop(&mut self) {
        self.release();
    }
}

fn at(event: &CGEvent, point: CGPoint) {
    unsafe { CGEventSetLocation(event.as_ptr().cast(), point) };
}

impl Pointer {
    pub fn release(&mut self) -> bool {
        self.held.take().is_some_and(|mut held| held.release())
    }

    pub fn poll_hold(&mut self) -> bool {
        if self.held.as_ref().is_some_and(|held| {
            held.expires <= Instant::now()
                || held.target.check_dispatch().is_err()
                || !target::desktop_ready()
        }) {
            self.release();
        }
        self.held.is_some()
    }

    pub fn perform(
        &mut self,
        target: &Target,
        expected: Source,
        point: CGPoint,
        gesture: Gesture,
        flags: CGEventFlags,
    ) -> LiveResult<Receipt> {
        self.poll_hold();
        target::post_permission()?;
        let system = gesture.uses_foreground_pointer(target.foreground);
        target.route_pointer(expected, point, system)?;
        let via = match &gesture {
            Gesture::Move(_) => "pid_move",
            Gesture::Click(..) => "pid_click",
            Gesture::Drag(button, points) => {
                for &point in points {
                    target.route_pointer(expected, point, system)?;
                }
                if system {
                    if unsafe {
                        CGEventSourceButtonState(CGEventSourceStateID::HIDSystemState, button.types().0)
                    } {
                        return Err("pointer_in_use");
                    }
                    "hid_drag"
                } else {
                    "pid_drag"
                }
            }
            Gesture::Hold => "pid_hold",
            Gesture::DragTo => "pid_drag_to",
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
        if matches!(gesture, Gesture::DragTo) {
            let held = self.held.as_mut().ok_or("pointer_not_held")?;
            if held.source != expected {
                return Err("stale_frame");
            }
            let (button, _, dragged, _) = Button::Left.types();
            let event = mouse(source, dragged, point, button)?;
            stamp(&event, expected, point, flags)?;
            event.set_integer_value_field(EventField::MOUSE_EVENT_NUMBER, self.sequence.into());
            event.set_integer_value_field(EventField::MOUSE_EVENT_CLICK_STATE, 1);
            delta(&event, held.point, point);
            target.check_dispatch()?;
            stamp(held.up.as_ref().ok_or("pointer_not_held")?, expected, point, flags)?;
            sent.0 = Some(crate::desktop_media::clock_us());
            event.post_to_pid(expected.pid);
            held.point = point;
            held.expires = Instant::now() + HOLD_LEASE;
            self.point = Some(point);
            return Ok(());
        }
        if matches!(gesture, Gesture::Hold) && self.held.is_some() {
            return Err("pointer_already_held");
        }
        let system = gesture.uses_foreground_pointer(target.foreground);
        let position = |event: &CGEvent, point| {
            if system {
                at(event, point);
                event.set_flags(flags);
                Ok(())
            } else {
                stamp(event, expected, point, flags)
            }
        };
        let moved = mouse(source, MouseMoved, point, CGMouseButton::Left)?;
        position(&moved, point)?;
        let prior = self.point.unwrap_or(point);
        delta(&moved, prior, point);
        target.check_dispatch()?;
        post(&moved, expected.pid, system);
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
            Gesture::Click(..) | Gesture::Drag(..) | Gesture::Hold => {
                let (button, count, points): (_, _, &[_]) = match &gesture {
                    Gesture::Click(button, count) => (*button, *count, &[]),
                    Gesture::Drag(button, points) => (*button, 1, points),
                    Gesture::Hold => (Button::Left, 1, &[]),
                    _ => unreachable!(),
                };
                let (button, down, dragged, up) = button.types();
                let clicks = count;
                for count in 1..=clicks {
                    target.route_pointer(expected, point, system)?;
                    self.sequence = self.sequence.wrapping_add(1);
                    let pair_event = |kind, point| -> LiveResult<CGEvent> {
                        let event = mouse(source, kind, point, button)?;
                        position(&event, point)?;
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
                    if matches!(gesture, Gesture::Hold) {
                        sent.0 = Some(crate::desktop_media::clock_us());
                        down.post_to_pid(expected.pid);
                        self.held = Some(Held {
                            target: target.clone(),
                            source: expected,
                            up: Some(up),
                            point,
                            expires: Instant::now() + HOLD_LEASE,
                        });
                        return Ok(());
                    }
                    let mut release = Release {
                        target,
                        source: expected,
                        up: Some(up),
                        point,
                        system,
                    };
                    sent.0 = Some(crate::desktop_media::clock_us());
                    post(&down, expected.pid, system);
                    if points.is_empty() {
                        thread::sleep(Duration::from_millis(16));
                    } else {
                        thread::sleep(Duration::from_millis(50));
                        for p in stroke_points(point, points) {
                            target.route_pointer(expected, p, system)?;
                            let event = pair_event(dragged, p)?;
                            delta(&event, release.point, p);
                            sent.0 = Some(crate::desktop_media::clock_us());
                            target.check_dispatch()?;
                            post(&event, expected.pid, system);
                            release.point = p;
                            position(release.up.as_ref().unwrap(), p)?;
                            self.point = Some(p);
                            thread::sleep(Duration::from_millis(16));
                        }
                    }
                    target.route_pointer(expected, release.point, system)?;
                    sent.0 = Some(crate::desktop_media::clock_us());
                    post(&release.up.take().unwrap(), expected.pid, system);
                    if count < clicks {
                        thread::sleep(Duration::from_millis(50));
                    }
                }
            }
            Gesture::DragTo => unreachable!(),
        }
        // Move is harmless on its own. A movement before an unsuccessful click
        // does not cause the click to be reported as dispatched.
        if server::stopped() && sent.0.is_none() {
            return Err("pawlive_stopped");
        }
        Ok(())
    }
}

fn stroke_points(start: CGPoint, waypoints: &[CGPoint]) -> impl Iterator<Item = CGPoint> + '_ {
    let steps = 12usize.div_ceil(waypoints.len().max(1));
    let ends = waypoints.iter().copied();
    std::iter::once(start)
        .chain(ends.clone())
        .zip(ends)
        .flat_map(move |(from, to)| {
            (1..=steps).map(move |i| {
                let t = i as f64 / steps as f64;
                CGPoint::new(from.x * (1.0 - t) + to.x * t, from.y * (1.0 - t) + to.y * t)
            })
        })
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
    fn system_pointer_is_used_only_for_explicit_foreground_drags() {
        let drag = Gesture::Drag(Button::Left, vec![CGPoint::new(20.0, 20.0)]);
        assert!(drag.uses_foreground_pointer(true));
        assert!(!drag.uses_foreground_pointer(false));
        assert!(!Gesture::Click(Button::Left, 1).uses_foreground_pointer(true));
        assert!(!Gesture::Hold.uses_foreground_pointer(true));
    }

    #[test]
    fn stroke_visits_each_waypoint_in_order_within_one_interpolated_path() {
        let start = CGPoint::new(10.0, 20.0);
        let waypoints = [CGPoint::new(28.0, 65.0), CGPoint::new(51.0, 20.0)];
        let points = stroke_points(start, &waypoints).collect::<Vec<_>>();
        assert_eq!(points.len(), 12);
        let xy = |p: CGPoint| (p.x, p.y);
        assert_eq!(xy(points[5]), xy(waypoints[0]));
        assert_eq!(xy(points[11]), xy(waypoints[1]));
    }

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
