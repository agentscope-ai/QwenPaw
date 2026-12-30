use accessibility::{AXAttribute, AXUIElement};
use accessibility_sys::{kAXValueTypeCFRange, AXValueGetTypeID, AXValueGetValue};
use core_foundation::{
    base::{CFRange, TCFType},
    boolean::CFBoolean,
    string::CFString,
};
use core_graphics::{
    event::{CGEvent, CGEventFlags},
    event_source::{CGEventSource, CGEventSourceStateID},
};
use foreign_types::ForeignType;
use serde::Serialize;
use std::{ffi::c_void, thread, time::Duration};

#[link(name = "CoreGraphics", kind = "framework")]
extern "C" {
    fn CGEventKeyboardSetUnicodeString(event: *mut c_void, length: usize, text: *const u16);
}

use crate::desktop_media::{clock_us, Source};

use super::{
    target::{attr, ax_string, is_text, settable, Target},
    LiveResult,
};

#[derive(Serialize)]
pub(super) struct Receipt {
    pub dispatch: &'static str,
    pub effect: &'static str,
    #[serde(skip)]
    pub event_time: Option<u64>,
    pub via: Option<&'static str>,
    pub error: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub evidence: Option<serde_json::Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub sent_parts: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub total_parts: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub verified_format: Option<serde_json::Value>,
}

impl Receipt {
    pub fn selected() -> Self {
        let mut receipt = Self::idle(None);
        receipt.effect = "verified";
        receipt.via = Some("target");
        receipt
    }

    pub fn idle(error: Option<&'static str>) -> Self {
        Self {
            event_time: None,
            dispatch: "none",
            effect: "not_applicable",
            via: None,
            error,
            verified_format: None,
            evidence: None,
            sent_parts: None,
            total_parts: None,
        }
    }

    pub fn sent(via: &'static str, verified: bool, error: Option<&'static str>) -> Self {
        Self {
            event_time: None,
            dispatch: "sent",
            effect: if verified { "verified" } else { "unverified" },
            via: Some(via),
            error,
            verified_format: None,
            evidence: None,
            sent_parts: None,
            total_parts: None,
        }
    }

    pub fn unknown(via: &'static str) -> Self {
        Self {
            event_time: None,
            dispatch: "unknown",
            effect: "unverified",
            via: Some(via),
            error: Some("effect_unknown"),
            verified_format: None,
            evidence: None,
            sent_parts: None,
            total_parts: None,
        }
    }
}

#[derive(Clone, Copy, PartialEq)]
pub(super) struct EditState {
    text: u64,
    range: Option<(isize, isize)>,
}

impl EditState {
    fn new(text: &str, range: Option<CFRange>) -> Self {
        use std::hash::{DefaultHasher, Hash, Hasher};
        let mut hasher = DefaultHasher::new();
        text.hash(&mut hasher);
        Self { text: hasher.finish(), range: range.map(|r| (r.location, r.length)) }
    }

    pub fn read(node: &AXUIElement) -> Option<Self> {
        let text = ax_string(node, "AXValue")?;
        Some(Self::new(&text, selection(node)))
    }
}

pub(super) fn selection(ax: &AXUIElement) -> Option<CFRange> {
    let value = ax.attribute(&attr("AXSelectedTextRange")).ok()?;
    let mut range = CFRange {
        location: 0,
        length: 0,
    };
    unsafe {
        (value.type_of() == AXValueGetTypeID()
            && AXValueGetValue(
                value.as_concrete_TypeRef().cast_mut().cast(),
                kAXValueTypeCFRange,
                (&mut range as *mut CFRange).cast::<c_void>(),
            ))
        .then_some(range)
    }
}

fn replacement(before: &str, range: CFRange, text: &str) -> Option<String> {
    let offset = usize::try_from(range.location).ok()?;
    let limit = offset.checked_add(usize::try_from(range.length).ok()?)?;
    let utf16: Vec<_> = before.encode_utf16().collect();
    let prefix = String::from_utf16(utf16.get(..offset)?).ok()?;
    let suffix = String::from_utf16(utf16.get(limit..)?).ok()?;
    Some(format!("{prefix}{text}{suffix}"))
}

pub(super) fn enabled(ax: &AXUIElement) -> bool {
    ax.attribute(&attr("AXEnabled"))
        .ok()
        .and_then(|value| value.downcast::<CFBoolean>())
        .is_none_or(bool::from)
}

impl Target {
    pub(super) fn safe_focus(&self) -> Option<AXUIElement> {
        let focus = self.app.attribute(&attr("AXFocusedUIElement"))
            .ok()?.downcast::<AXUIElement>()?;
        let window = crate::desktop_ax::ax_window_number(&focus);
        ((self.owns(&focus) || (self.active_surface().is_none()
            && window == Some(self.candidate().id))) && ax_string(&focus, "AXSubrole").as_deref()
            != Some("AXSecureTextField")).then_some(focus)
    }

    pub(super) fn window_navigation(&self) -> bool {
        use accessibility_sys::{kAXErrorAttributeUnsupported, kAXErrorNoValue};
        self.active_surface().is_none() && matches!(
            self.app.attribute(&attr("AXFocusedUIElement")),
            Err(accessibility::Error::Ax(error)) if [kAXErrorNoValue, kAXErrorAttributeUnsupported].contains(&error)
        ) && self.keyboard_target(None).is_ok()
    }
    pub fn keyboard_target(&self, element: Option<&AXUIElement>) -> LiveResult<Source> {
        let source = self.writable()?;
        if let Some(node) = element {
            let focused = self.safe_focus().ok_or("keyboard_target_unknown")?;
            if focused.as_CFType() != node.as_CFType() {
                return Err("keyboard_target_unknown");
            }
        } else {
            let focused = self
                .app
                .attribute(&AXAttribute::focused_window())
                .ok()
                .and_then(|window| crate::desktop_ax::ax_window_number(&window))
                .ok_or("keyboard_target_unknown")?;
            if focused != source.window_id
                && !self.active_surface().is_some_and(|s| {
                    self.surface_current(s) && s.source.is_some_and(|s| s.window_id == focused)
                })
            {
                return Err("keyboard_target_unknown");
            }
        }
        Ok(source)
    }

    pub fn press_key(&self, node: Option<&AXUIElement>, key: &str) -> LiveResult<Receipt> {
        let (code, flags) = crate::desktop_keys::parse_key(key).ok_or("invalid_action")?;
        self.send_keys(node, code, flags, &[Vec::new()], "pid_key")
    }

    pub fn type_text(&self, node: Option<&AXUIElement>, text: &str) -> LiveResult<Receipt> {
        if text.is_empty() || text.len() > 4096 || text.chars().any(char::is_control) {
            return Err("invalid_action");
        }
        let mut text_chunks = vec![Vec::new()];
        for c in text.chars() {
            let mut buf = [0; 2];
            let utf16 = c.encode_utf16(&mut buf);
            if text_chunks.last().unwrap().len() + utf16.len() > 16 {
                text_chunks.push(Vec::new());
            }
            text_chunks.last_mut().unwrap().extend_from_slice(utf16);
        }
        self.send_keys(node, 0, CGEventFlags::empty(), &text_chunks, "pid_text")
    }

    fn send_keys(
        &self,
        node: Option<&AXUIElement>,
        code: u16,
        flags: CGEventFlags,
        chunks: &[Vec<u16>],
        via: &'static str,
    ) -> LiveResult<Receipt> {
        super::target::post_permission()?;
        let events = CGEventSource::new(CGEventSourceStateID::Private)
            .map_err(|_| "event_creation_failed")?;
        let mut last = None;
        let mut sent = 0;
        let result = chunks.iter().try_for_each(|units| {
            let pair =
                [true, false].map(|down| CGEvent::new_keyboard_event(events.clone(), code, down));
            let [Ok(down), Ok(up)] = pair else {
                return Err("event_creation_failed");
            };
            for event in [&down, &up] {
                event.set_flags(flags);
                if !units.is_empty() {
                    unsafe {
                        CGEventKeyboardSetUnicodeString(
                            event.as_ptr().cast(),
                            units.len(),
                            units.as_ptr(),
                        )
                    };
                }
            }
            let target = self.keyboard_target(node)?;
            self.check_dispatch()?;
            last = Some(clock_us());
            down.post_to_pid(target.pid);
            up.post_to_pid(target.pid);
            sent += 1;
            Ok(())
        });
        if last.is_none() {
            result?;
        }
        let mut receipt = Receipt::sent(via, false, result.err());
        receipt.event_time = last;
        if chunks.len() > 1 {
            receipt.sent_parts = Some(sent);
            receipt.total_parts = Some(chunks.len() as u32);
        }
        Ok(receipt)
    }

    pub fn insert(&self, ax: &AXUIElement, text: &str, expected: Option<EditState>) -> LiveResult<Receipt> {
        if !self.owns(ax) || !is_text(ax) || !enabled(ax) {
            return Err("stale_control");
        }
        let before = ax_string(ax, "AXValue").ok_or("background_unsupported")?;
        let range = selection(ax);
        if expected.is_some_and(|old| old != EditState::new(&before, range)) {
            return Err("stale_control");
        }
        let (attribute, via, expected) = if let Some(expected) = range
            .filter(|_| settable(ax, "AXSelectedText"))
            .and_then(|range| replacement(&before, range, text))
        {
            ("AXSelectedText", "ax_selected_text", expected)
        } else if before.is_empty() && settable(ax, "AXValue") {
            ("AXValue", "ax_value", text.to_owned())
        } else {
            return Err("background_unsupported");
        };
        self.writable()?;
        if ax_string(ax, "AXValue").as_deref() != Some(before.as_str())
            || (attribute == "AXSelectedText"
                && selection(ax)
                    .and_then(|range| replacement(&before, range, text))
                    .as_deref()
                    != Some(expected.as_str()))
        {
            return Err("stale_control");
        }
        if super::server::stopped() {
            return Err("pawlive_stopped");
        }
        self.check_dispatch()?;
        if ax
            .set_attribute(&attr(attribute), CFString::new(text).as_CFType())
            .is_err()
        {
            return Ok(Receipt::unknown(via));
        }
        for _ in 0..5 {
            if ax_string(ax, "AXValue").as_deref() == Some(expected.as_str()) {
                let mut receipt = Receipt::sent(via, true, None);
                if ax_string(ax, "AXRole").as_deref() == Some("AXTextArea") {
                    let start = if attribute == "AXSelectedText" {
                        range.map_or(0, |r| r.location)
                    } else {
                        0
                    };
                    receipt.verified_format =
                        text_format(ax, start, text.encode_utf16().count() as isize);
                }
                return Ok(receipt);
            }
            thread::sleep(Duration::from_millis(40));
        }
        Ok(Receipt::sent(via, false, Some("effect_unknown")))
    }
}

#[link(name = "pawlive_video", kind = "static")]
extern "C" {
    fn qp_ax_text_format(
        element: accessibility_sys::AXUIElementRef,
        start: isize,
        length: isize,
    ) -> core_foundation::string::CFStringRef;
}

pub(super) fn text_format(
    element: &AXUIElement,
    start: isize,
    length: isize,
) -> Option<serde_json::Value> {
    let result = unsafe { qp_ax_text_format(element.as_concrete_TypeRef(), start, length) };
    if result.is_null() {
        return None;
    }
    let json = unsafe { CFString::wrap_under_create_rule(result) };
    serde_json::from_str(&json.to_string()).ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn replaces_only_the_selected_utf16_range() {
        assert_eq!(
            replacement(
                "a🐾界",
                CFRange {
                    location: 1,
                    length: 2
                },
                "中"
            )
            .as_deref(),
            Some("a中界")
        );
        assert!(replacement(
            "🐾",
            CFRange {
                location: 1,
                length: 1
            },
            "中"
        )
        .is_none());
    }
}
