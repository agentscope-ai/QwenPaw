//! Map an Accessibility window to its CoreGraphics window number.

use accessibility::{AXAttribute, AXUIElement};
use accessibility_sys::{AXError, AXUIElementRef};
use core_foundation::base::TCFType;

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
