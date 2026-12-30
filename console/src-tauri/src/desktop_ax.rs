//! Map an Accessibility window to its CoreGraphics window number.

use accessibility::{AXAttribute, AXUIElement};
use accessibility_sys::{AXError, AXUIElementCopyElementAtPosition, AXUIElementRef};
use core_foundation::{base::TCFType, boolean::CFBoolean, string::CFString};
use core_graphics::geometry::CGPoint;
use accessibility_sys::kAXRaiseAction;
use objc2_app_kit::{NSApplicationActivationOptions, NSRunningApplication};

// The mapping uses the private API already used by Computer Use.
#[link(name = "ApplicationServices", kind = "framework")]
extern "C" {
    fn _AXUIElementGetWindow(element: AXUIElementRef, out: *mut u32) -> AXError;
}

pub(crate) fn ax_window_number(element: &AXUIElement) -> Option<u32> {
    let mut id = 0;
    let result = unsafe { _AXUIElementGetWindow(element.as_concrete_TypeRef(), &mut id) };
    (result == 0 && id != 0).then_some(id)
}

pub(crate) fn interactive_element_at_point(point: CGPoint) -> Option<AXUIElement> {
    let system = AXUIElement::system_wide();
    let mut hit: AXUIElementRef = std::ptr::null_mut();
    let status = unsafe {
        AXUIElementCopyElementAtPosition(
            system.as_concrete_TypeRef(),
            point.x as f32,
            point.y as f32,
            &mut hit,
        )
    };
    (status == 0 && !hit.is_null()).then(|| unsafe { AXUIElement::wrap_under_create_rule(hit) })
}

pub(crate) fn find_ax_window(app: &AXUIElement, target: u32) -> Option<AXUIElement> {
    find_ax_window_in(app, target, 0)
}

/// Sheets are nested below their owning window in many macOS applications,
/// while ordinary windows are immediate application children. Search both
/// shapes so a standard save/open sheet can be observed and acted on directly.
fn find_ax_window_in(element: &AXUIElement, target: u32, depth: usize) -> Option<AXUIElement> {
    if depth > 12 {
        return None;
    }
    if ax_window_number(element) == Some(target) {
        return Some(element.clone());
    }
    let children = element.attribute(&AXAttribute::children()).ok()?;
    children
        .iter()
        .find_map(|child| find_ax_window_in(&child, target, depth + 1))
}

/// Ask macOS to focus one exact window, not merely one of the application's
/// windows. Every request is best effort because applications decide which AX
/// attributes they expose; `window_holds_focus` remains the authority.
pub(crate) fn request_window_focus(
    app: &AXUIElement,
    window: &AXUIElement,
    running_app: &NSRunningApplication,
) {
    let _ = running_app.unhide();

    // AppKit activation brings the application's main window forward. Select
    // the observed window first so a multi-window application cannot choose a
    // different main window during activation.
    set_ax_boolean(window, AXAttribute::main());
    let _ = window.perform_action(&CFString::from_static_string(kAXRaiseAction));
    set_ax_boolean(app, AXAttribute::frontmost());
    let _ = running_app.activateWithOptions(NSApplicationActivationOptions::empty());

    // Some applications only accept window focus after their process is
    // active. Repeating the idempotent requests covers both AX behaviours and
    // also leaves sheets free to keep focus in their descendant editor.
    set_ax_boolean(window, AXAttribute::main());
    set_ax_boolean(window, AXAttribute::focused());
    let _ = window.perform_action(&CFString::from_static_string(kAXRaiseAction));
}

fn set_ax_boolean(element: &AXUIElement, attribute: AXAttribute<CFBoolean>) {
    if element.is_settable(&attribute).unwrap_or(false) {
        let _ = element.set_attribute(&attribute, CFBoolean::true_value());
    }
}
