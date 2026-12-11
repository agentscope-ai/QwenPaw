//! Element actions inside an observed macOS window.

use super::super::{input, other_window_centers};
use super::{
    accessibility_element, active_menu, ax_bool, ax_element, ax_string, ax_string_allow_empty,
    element_enabled, element_requires_frontmost, find_ax_window, is_descendant_of,
    set_element_value, AxElement, Observation, PendingAction, WindowInfo,
};
use accessibility::{AXAttribute, AXUIElement};
use core_foundation::base::{CFRange, CFType, TCFType};
use core_foundation::boolean::CFBoolean;
use core_foundation::number::CFNumber;
use core_foundation::string::CFString;
use serde_json::{json, Map, Value};
use std::time::Duration;

type StepError = (&'static str, String);

/// Window IDs catch popovers, including replacements at the same count. The AX
/// roots also catch menus and sheets implemented inside an existing CG window.
#[derive(PartialEq)]
pub(crate) struct Surfaces {
    windows: Vec<i64>,
    menu: Option<AXUIElement>,
    attachments: Vec<AXUIElement>,
}

pub(crate) fn related_surfaces(window: &WindowInfo) -> Option<Surfaces> {
    let app = AXUIElement::application(window.owner_pid);
    let _ = app.set_messaging_timeout(super::super::AX_MESSAGING_TIMEOUT_SECONDS);
    let root = find_ax_window(&app, u32::try_from(window.hwnd).ok()?)?;
    let mut windows: Vec<_> = other_window_centers(window.owner_pid, window.hwnd as i64)?
        .into_iter()
        .map(|(id, _)| id)
        .collect();
    windows.sort_unstable();
    let attachments = root
        .attribute(&AXAttribute::children())
        .ok()?
        .iter()
        .filter(|child| {
            matches!(
                ax_string(child, "AXRole").as_deref(),
                Some("AXSheet" | "AXPopover")
            )
        })
        .map(|child| child.clone())
        .collect();
    Some(Surfaces {
        windows,
        menu: active_menu(&app, window.owner_pid, window.hwnd as i64),
        attachments,
    })
}

fn toggle_role(role: &str) -> bool {
    matches!(role, "AXCheckBox" | "AXRadioButton" | "AXSwitch")
}

fn boolean_value(value: &CFType) -> Option<bool> {
    if let Some(boolean) = value.downcast::<CFBoolean>() {
        return Some(bool::from(boolean));
    }
    match value.downcast::<CFNumber>()?.to_i64()? {
        0 => Some(false),
        1 => Some(true),
        _ => None, // AX mixed/indeterminate is neither checked nor unchecked.
    }
}

pub(super) fn checked_value(element: &AXUIElement, role: &str) -> Option<bool> {
    if !toggle_role(role) {
        return None;
    }
    boolean_value(&element.attribute(&AXAttribute::value()).ok()?)
}

fn wait_for(mut condition: impl FnMut() -> bool) -> bool {
    for _ in 0..8 {
        if condition() {
            return true;
        }
        std::thread::sleep(Duration::from_millis(40));
    }
    condition()
}

fn step_element<'a>(
    observation: &'a Observation,
    step: &Map<String, Value>,
) -> Result<&'a AxElement, StepError> {
    let observed = accessibility_element(observation, step)?;
    let element = &observed.element;
    let name = || {
        ["AXTitle", "AXDescription", "AXIdentifier"]
            .iter()
            .find_map(|key| ax_string(element, key))
            .unwrap_or_default()
    };
    let mut pid = 0;
    if unsafe { accessibility_sys::AXUIElementGetPid(element.as_concrete_TypeRef(), &mut pid) } != 0
        || pid != observation.window.owner_pid
        || ax_string(element, "AXRole").as_deref() != Some(observed.role.as_str())
        || name() != observed.name
    {
        return Err((
            "element_changed",
            "The control no longer matches the observation.".into(),
        ));
    }
    if !visible_in_ancestors(element) {
        return Err(("element_unavailable", "The control is hidden.".into()));
    }
    Ok(observed)
}

fn visible_in_ancestors(element: &AXUIElement) -> bool {
    let mut current = element.clone();
    for _ in 0..64 {
        if ax_bool(&current, "AXHidden") == Some(true) {
            return false;
        }
        let Some(parent) = ax_element(&current, "AXParent") else {
            break;
        };
        match ax_string(&parent, "AXRole").as_deref() {
            Some("AXApplication") => break,
            Some("AXScrollArea" | "AXList" | "AXTable" | "AXOutline") => {
                if parent
                    .attribute(&AXAttribute::visible_children())
                    .is_ok_and(|children| !children.iter().any(|child| *child == current))
                {
                    return false;
                }
            }
            _ => {}
        }
        current = parent;
    }
    true
}

fn press_key(
    observation: &Observation,
    step: &Map<String, Value>,
) -> Result<&'static str, StepError> {
    let key = step["key"].as_str().unwrap_or_default();
    if key.eq_ignore_ascii_case("escape") || key.eq_ignore_ascii_case("esc") {
        let menu = observation
            .elements
            .values()
            .find_map(|element| match &element.scope {
                super::ElementScope::AppSurface {
                    root,
                    kind: super::AppSurfaceKind::Transient,
                } => Some(root),
                _ => None,
            });
        if let Some(menu) = menu {
            // Raising the underlying window can dismiss the menu before Esc
            // is delivered. Address the observed menu or its active process.
            let current =
                || super::current_app_surface_root(observation, super::AppSurfaceKind::Transient);
            if !super::target_is_frontmost(&observation.window) || current().as_ref() != Some(menu)
            {
                return Err((
                    "stale_observation",
                    "The observed menu is no longer active.".into(),
                ));
            }
            if super::action_names(menu)
                .iter()
                .any(|action| action == "AXCancel")
            {
                perform(menu, "AXCancel")?;
            } else {
                input::post_menu_escape(observation.window.owner_pid)?;
            }
            if !wait_for(|| current().as_ref() != Some(menu)) {
                return Err(("postcondition_failed", "The menu is still open.".into()));
            }
            return Ok("verified");
        }
    }
    input::press_key(observation, step)?;
    Ok("unverified")
}

pub(crate) fn run_step(
    observation: &Observation,
    step: &Map<String, Value>,
) -> Result<(Value, Option<PendingAction>), StepError> {
    let kind = step["do"].as_str().unwrap_or_default();
    if kind == "press_key" {
        return Ok((json!({"result": press_key(observation, step)?}), None));
    }
    if element_requires_frontmost(observation, step)? {
        input::set_focus(&observation.window)?;
    }
    let observed = step_element(observation, step)?;
    let result = match kind {
        "click" => {
            input::click(observation, step)?;
            "unverified"
        }
        "fill" => {
            return fill(
                observation,
                step,
                observed,
                step["text"].as_str().unwrap_or_default(),
            );
        }
        "check" | "uncheck" => {
            let want = kind == "check";
            let checked = || checked_value(&observed.element, &observed.role);
            let current = checked().ok_or((
                "unsupported_operation",
                "The control has no definite checked state.".into(),
            ))?;
            if current == want {
                "unchanged"
            } else {
                if !want && observed.role == "AXRadioButton" {
                    return Err((
                        "unsupported_operation",
                        "Select a different radio button to clear this one.".into(),
                    ));
                }
                input::click(observation, step)?;
                if !wait_for(|| checked() == Some(want)) {
                    return Err((
                        "postcondition_failed",
                        "The control did not reach the requested checked state.".into(),
                    ));
                }
                "verified"
            }
        }
        "choose" => choose(
            observation,
            step,
            observed,
            step["option"].as_str().unwrap_or_default(),
        )?,
        _ => return Err(("invalid_request", format!("Unknown step {kind}."))),
    };
    Ok((json!({"result":result}), None))
}

fn fill(
    observation: &Observation,
    step: &Map<String, Value>,
    observed: &AxElement,
    text: &str,
) -> Result<(Value, Option<PendingAction>), StepError> {
    let field = &observed.element;
    if super::ax_url(field).is_some() {
        return Err((
            "semantic_edit_required",
            "Use the application's edit command for a resource-backed label.".into(),
        ));
    }
    let selected_range = AXAttribute::new(&CFString::from_static_string("AXSelectedTextRange"));
    let selected_text = AXAttribute::new(&CFString::from_static_string("AXSelectedText"));
    // AppKit text fields often advertise AXConfirm (Return). Editing the
    // text through its selection leaves Save or Submit to its own step.
    if matches!(
        observed.role.as_str(),
        "AXTextField" | "AXSearchField" | "AXTextArea"
    ) && field.is_settable(&selected_range).unwrap_or(false)
        && field.is_settable(&selected_text).unwrap_or(false)
    {
        input::set_focus(&observation.window)?;
        if field.is_settable(&AXAttribute::focused()).unwrap_or(false) {
            field
                .set_attribute(&AXAttribute::focused(), CFBoolean::true_value())
                .map_err(|err| {
                    (
                        "focus_failed",
                        format!("Could not focus the text field: {err:?}"),
                    )
                })?;
        }
        step_element(observation, step)?;
        let before = ax_string_allow_empty(field, "AXValue").ok_or((
            "postcondition_unavailable",
            "The field has no readable text.".into(),
        ))?;
        if before == text {
            return Ok((json!({"result":"unchanged"}), None));
        }
        let range = CFRange::init(0, before.encode_utf16().count() as _);
        let raw = unsafe {
            accessibility_sys::AXValueCreate(
                accessibility_sys::kAXValueTypeCFRange,
                (&range as *const CFRange).cast(),
            )
        };
        if raw.is_null() {
            return Err((
                "action_failed",
                "Could not create the text selection range.".into(),
            ));
        }
        let range = unsafe { CFType::wrap_under_create_rule(raw.cast()) };
        if field.set_attribute(&selected_range, range).is_ok()
            && ax_string_allow_empty(field, "AXSelectedText").as_ref() == Some(&before)
        {
            field
                .set_attribute(&selected_text, CFString::new(text).as_CFType())
                .map_err(|error| {
                    (
                        "action_failed",
                        format!("Could not replace the selected text: {error:?}"),
                    )
                })?;
            if wait_for(|| ax_string_allow_empty(field, "AXValue").as_deref() == Some(text)) {
                return Ok((json!({"result":"verified"}), None));
            }
            if ax_string_allow_empty(field, "AXValue").as_ref() != Some(&before) {
                return Err((
                    "postcondition_failed",
                    "The field did not retain the requested text.".into(),
                ));
            }
            // A few controls accept selected-text writes without changing
            // their buffer. Retry through their verified value setter.
            step_element(observation, step)?;
        }
    }
    let (_, pending) = set_element_value(observation, observed, text)?;
    Ok((json!({"result":"verified"}), pending))
}

fn perform(element: &AXUIElement, action: &'static str) -> Result<(), StepError> {
    element
        .perform_action(&CFString::from_static_string(action))
        .map_err(|error| {
            (
                "action_failed",
                format!("Accessibility {action} failed: {error:?}"),
            )
        })
}

/// Descend only through option containers. In particular, submenu commands
/// and controls on the rest of the page are never options of this selector.
fn options(root: &AXUIElement) -> Result<Vec<(String, AXUIElement)>, StepError> {
    let mut pending = vec![root.clone()];
    let mut found = Vec::new();
    let mut visited = 0;
    while let Some(parent) = pending.pop() {
        let Ok(children) = parent.attribute(&AXAttribute::children()) else {
            continue;
        };
        for child in children.iter() {
            visited += 1;
            if visited > super::ACCESSIBILITY_MAX_ELEMENTS {
                return Err((
                    "unsupported_operation",
                    "The option list is too large to match uniquely.".into(),
                ));
            }
            match ax_string(&child, "AXRole").as_deref() {
                Some("AXMenuItem" | "AXRow" | "AXCell" | "AXRadioButton" | "AXStaticText") => {
                    if let Some(name) = ["AXTitle", "AXDescription", "AXValue"]
                        .iter()
                        .find_map(|attr| ax_string(&child, attr))
                    {
                        found.push((name, child.clone()));
                    }
                }
                Some("AXMenu" | "AXList" | "AXScrollArea" | "AXGroup" | "AXTable") => {
                    pending.push(child.clone())
                }
                _ => {}
            }
        }
    }
    Ok(found)
}

fn option_index<T>(options: &[(String, T)], wanted: &str) -> Result<usize, StepError> {
    let exact = options.iter().any(|(name, _)| name == wanted);
    let folded = wanted.trim().to_lowercase();
    let mut matches = options.iter().enumerate().filter(|(_, (name, _))| {
        if exact {
            name == wanted
        } else {
            name.trim().to_lowercase() == folded
        }
    });
    let (index, _) = matches.next().ok_or_else(|| {
        (
            "option_not_found",
            format!("No option is named {wanted:?}."),
        )
    })?;
    if matches.next().is_some() {
        return Err((
            "ambiguous_option",
            format!("Multiple options are named {wanted:?}."),
        ));
    }
    Ok(index)
}

fn choose(
    observation: &Observation,
    step: &Map<String, Value>,
    observed: &AxElement,
    wanted: &str,
) -> Result<&'static str, StepError> {
    let selector = &observed.element;
    let popup = matches!(observed.role.as_str(), "AXPopUpButton" | "AXComboBox");
    if !popup && !matches!(observed.role.as_str(), "AXList" | "AXTable" | "AXOutline") {
        return Err((
            "unsupported_operation",
            "Choose requires a popup, combo box or list.".into(),
        ));
    }
    let app = AXUIElement::application(observation.window.owner_pid);
    let shown_menu = || {
        ax_element(selector, "AXShownMenuUIElement").or_else(|| {
            active_menu(
                &app,
                observation.window.owner_pid,
                observation.window.hwnd as i64,
            )
            .filter(|menu| is_descendant_of(menu, selector))
        })
    };
    let mut opened = None;
    let mut choices = options(selector)?;
    if let Some(menu) = shown_menu() {
        choices = options(&menu)?;
    } else if popup {
        if choices.is_empty() && ax_string(selector, "AXValue").as_deref() == Some(wanted) {
            return Ok("unchanged");
        }
        if !choices.is_empty() {
            let (label, _) = &choices[option_index(&choices, wanted)?];
            if ax_string(selector, "AXValue").as_ref() == Some(label) {
                return Ok("unchanged");
            }
        }
        input::set_focus(&observation.window)?;
        step_element(observation, step)?;
        let action = if super::action_names(selector).iter().any(|a| a == "AXPress") {
            "AXPress"
        } else {
            "AXShowMenu"
        };
        let activation = perform(selector, action);
        wait_for(|| {
            opened = shown_menu();
            opened.is_some()
        });
        // Some applications enter a menu-tracking loop before acknowledging
        // AXPress. A visible menu owned by the selector confirms it opened.
        if opened.is_none() {
            activation?;
            choices = options(selector)?;
        }
    }
    let selection = (|| {
        if let Some(menu) = &opened {
            choices = options(menu)?;
        }
        let (label, item) = &choices[option_index(&choices, wanted)?];
        if !is_descendant_of(item, selector)
            && !shown_menu()
                .as_ref()
                .is_some_and(|menu| is_descendant_of(item, menu))
        {
            return Err(("element_changed", "The option left its selector.".into()));
        }
        if !element_enabled(item) {
            return Err(("element_unavailable", "The option is disabled.".into()));
        }
        let selected = || {
            ax_string_allow_empty(selector, "AXValue").as_ref() == Some(label)
                || selector
                    .attribute(&AXAttribute::selected_children())
                    .is_ok_and(|selected| selected.iter().any(|child| *child == *item))
                || (!popup && ax_bool(item, "AXSelected") == Some(true))
        };
        if selected() {
            return Ok("unchanged");
        }
        let select = AXAttribute::new(&CFString::from_static_string("AXSelected"));
        if !popup && item.is_settable(&select).unwrap_or(false) {
            item.set_attribute(&select, CFBoolean::true_value().as_CFType())
                .map_err(|err| {
                    (
                        "action_failed",
                        format!("Cannot select the option: {err:?}"),
                    )
                })?;
        } else {
            let action = if super::action_names(item).iter().any(|a| a == "AXPick") {
                "AXPick"
            } else {
                "AXPress"
            };
            perform(item, action)?;
        }
        if !wait_for(selected) {
            return Err((
                "postcondition_failed",
                "The selector did not retain the requested option.".into(),
            ));
        }
        Ok("verified")
    })();
    if let Some(menu) = opened {
        // Cancel only the menu opened by this step, if it is still showing.
        if shown_menu().as_ref() == Some(&menu) {
            let _ = perform(&menu, "AXCancel");
            if !wait_for(|| shown_menu().as_ref() != Some(&menu)) {
                return Err((
                    "postcondition_failed",
                    "The selector's menu is still open; inspect it before continuing.".into(),
                ));
            }
        }
    }
    selection
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn toggle_values_preserve_the_mixed_state() {
        assert_eq!(
            boolean_value(&CFBoolean::true_value().as_CFType()),
            Some(true)
        );
        assert_eq!(boolean_value(&CFNumber::from(0).as_CFType()), Some(false));
        assert_eq!(boolean_value(&CFNumber::from(1).as_CFType()), Some(true));
        assert_eq!(boolean_value(&CFNumber::from(2).as_CFType()), None);
    }

    #[test]
    fn choose_requires_one_matching_label() {
        let choices = [
            ("First".into(), ()),
            ("first".into(), ()),
            ("Second".into(), ()),
        ];
        assert_eq!(option_index(&choices, "first"), Ok(1));
        assert_eq!(option_index(&choices, " SECOND "), Ok(2));
        assert_eq!(
            option_index(&choices, "FIRST").unwrap_err().0,
            "ambiguous_option"
        );
        assert_eq!(
            option_index(&choices, "Third").unwrap_err().0,
            "option_not_found"
        );
    }
}
