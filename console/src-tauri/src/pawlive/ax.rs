use accessibility::{AXAttribute, AXUIElement};
use chrono::{DateTime, Local, NaiveDate, NaiveTime};
use core_foundation::{
    array::CFArray,
    base::{CFType, TCFType},
    boolean::CFBoolean,
    date::CFDate,
    number::CFNumber,
    string::CFString,
};
use serde_json::{json, Value};
use std::{
    collections::VecDeque,
    thread,
    time::{Duration, Instant},
};

use super::{
    input::{enabled, selection, text_format, Receipt},
    surface::{children, descendant},
    target::{attr, ax_available, ax_string, is_text, settable, Target},
    local::TabDirection,
    LiveResult,
};
use crate::desktop_media::Source;

pub(super) enum Action {
    Click,
    Type(String, Option<super::input::EditState>),
    Select(Option<String>),
    SetValue(Value),
    Confirm,
    Scroll,
    Key(String),
}

impl Action {
    pub fn name(&self) -> &'static str {
        match self {
            Self::Click => "click",
            Self::Type(..) => "type",
            Self::Select(_) => "select",
            Self::SetValue(_) => "set_value",
            Self::Confirm => "confirm",
            Self::Scroll => "scroll",
            Self::Key(_) => "press_key",
        }
    }
}

pub(super) struct Control {
    pub id: String,
    pub ax: AXUIElement,
    pub info: Value,
}

// AX uses CFAbsoluteTime (seconds since 2001 UTC). Edit only the requested
// local component, rejecting ambiguous and nonexistent times at DST changes.
const CF_EPOCH: i64 = 978_307_200;

fn local_date(date: &CFDate) -> Option<DateTime<Local>> {
    DateTime::from_timestamp(date.abs_time().floor() as i64 + CF_EPOCH, 0)
        .map(|utc| utc.with_timezone(&Local))
}

fn edit_date(date: &CFDate, text: &str) -> Option<CFDate> {
    let old = local_date(date)?;
    let new = match text.len() {
        10 => NaiveDate::parse_from_str(text, "%Y-%m-%d").ok()?.and_time(old.time()),
        5 => old.date_naive().and_time(NaiveTime::parse_from_str(text, "%H:%M").ok()?),
        _ => return None,
    };
    Some(CFDate::new((new.and_local_timezone(Local).single()?.timestamp() - CF_EPOCH) as f64))
}

pub(super) fn date_role(role: &str) -> bool {
    matches!(role, "AXDateField" | "AXTimeField" | "AXDateTimeArea")
}

pub(super) fn value(node: &AXUIElement, key: &str) -> Value {
    let Ok(v) = node.attribute(&attr(key)) else {
        return Value::Null;
    };
    if let Some(s) = v.downcast::<CFString>() {
        json!(s.to_string().chars().take(300).collect::<String>())
    } else if let Some(n) = v.downcast::<CFNumber>().and_then(|n| n.to_f64()) {
        json!(n)
    } else if let Some(b) = v.downcast::<CFBoolean>() {
        json!(bool::from(b))
    } else if let Some(date) = v.downcast::<CFDate>().as_ref().and_then(local_date) {
        json!(date.format("%Y-%m-%dT%H:%M:%S").to_string())
    } else {
        Value::Null
    }
}

pub(super) fn label(node: &AXUIElement) -> String {
    ["AXTitle", "AXDescription", "AXHelp"]
        .into_iter()
        .find_map(|key| ax_string(node, key).filter(|s| !s.is_empty()))
        .unwrap_or_default()
}

pub(super) fn control_label(node: &AXUIElement, role: &str) -> String {
    let name = label(node);
    let name = if name.is_empty() && matches!(role, "AXTextField" | "AXTextArea" | "AXComboBox") {
        ax_string(node, "AXPlaceholderValue").unwrap_or_default()
    } else if name.is_empty() && matches!(role, "AXRow" | "AXCell") {
        row_label(node).unwrap_or_default()
    } else {
        name
    };
    name.chars().take(160).collect()
}

fn supported(node: &AXUIElement, action: &str) -> bool {
    node.action_names()
        .is_ok_and(|names| names.iter().any(|n| n.to_string() == action))
}

pub(super) fn bounds(node: &AXUIElement, source: Source) -> Option<[f64; 4]> {
    use accessibility_sys::{
        kAXValueTypeCGPoint, kAXValueTypeCGSize, AXValueGetTypeID, AXValueGetValue,
    };
    use core_graphics::geometry::{CGPoint, CGSize};
    fn get<T>(node: &AXUIElement, key: &str, kind: u32, out: &mut T) -> Option<()> {
        let v = node.attribute(&attr(key)).ok()?;
        unsafe {
            (v.type_of() == AXValueGetTypeID()
                && AXValueGetValue(
                    v.as_concrete_TypeRef().cast_mut().cast(),
                    kind,
                    (out as *mut T).cast(),
                ))
            .then_some(())
        }
    }
    let mut p = CGPoint::new(0.0, 0.0);
    let mut s = CGSize::new(0.0, 0.0);
    get(node, "AXPosition", kAXValueTypeCGPoint, &mut p)?;
    get(node, "AXSize", kAXValueTypeCGSize, &mut s)?;
    Some([
        p.x - f64::from(source.bounds[0]),
        p.y - f64::from(source.bounds[1]),
        s.width,
        s.height,
    ])
}

fn selected(node: &AXUIElement) -> bool {
    if value(node, "AXSelected") == true {
        return true;
    }
    node.attribute(&AXAttribute::parent())
        .ok()
        .and_then(|p| p.attribute(&attr("AXSelectedRows")).ok())
        .and_then(|v| v.downcast::<CFArray>())
        .is_some_and(|rows| {
            rows.iter().any(|row| {
                !row.is_null()
                    && unsafe { CFType::wrap_under_get_rule((*row).cast()) == node.as_CFType() }
            })
        })
}

impl Target {
    pub fn controls(
        &self,
        generation: u64,
        source: Source,
    ) -> (Vec<Control>, Option<&'static str>) {
        let Some(window) = self
            .active_surface()
            .map(|surface| &surface.node)
            .or(self.window.as_ref())
        else {
            return (vec![], Some("unavailable"));
        };
        let mut queue = VecDeque::from([(window.clone(), 0, None::<usize>)]);
        let mut controls: Vec<Control> = vec![];
        let deadline = Instant::now() + Duration::from_millis(350);
        let mut truncated = None;
        for _ in 0..320 {
            let Some((node, depth, parent)) = queue.pop_front() else {
                break;
            };
            if Instant::now() >= deadline {
                truncated = Some("time_budget");
                break;
            }
            let role = ax_string(&node, "AXRole").unwrap_or_default();
            if ax_string(&node, "AXSubrole").as_deref() == Some("AXSecureTextField")
                || (depth > 0 && matches!(role.as_str(), "AXWindow" | "AXMenu"))
            {
                continue;
            }
            let mut parent = parent;
            let is_row = matches!(role.as_str(), "AXRow" | "AXCell");
            let standard = date_role(&role) || matches!(
                role.as_str(),
                "AXButton"
                    | "AXCheckBox"
                    | "AXRadioButton"
                    | "AXLink"
                    | "AXPopUpButton"
                    | "AXMenuButton"
                    | "AXMenuItem"
                    | "AXSlider"
                    | "AXScrollBar"
                    | "AXTextField"
                    | "AXTextArea"
                    | "AXComboBox"
                    | "AXIncrementor"
                    | "AXRow"
                    | "AXCell"
            );
            // Custom controls can expose AXPress without a standard button role.
            // Do not infer editing or selection support for these elements.
            let pressable = !standard && supported(&node, "AXPress");
            let actionable = standard || pressable
                && matches!(role.as_str(), "AXGroup" | "AXImage" | "AXStaticText" | "AXHeading");
            let custom = (pressable && !actionable)
                .then(|| control_label(&node, &role)).filter(|label| !label.is_empty());
            if actionable || custom.is_some() || role == "AXStaticText" && parent.is_none() {
                let name = custom.unwrap_or_else(|| control_label(&node, &role));
                let current = value(&node, "AXValue");
                let mut actions = Vec::new();
                if !actionable && pressable && enabled(&node) {
                    actions.push("click");
                } else if actionable && enabled(&node) {
                    let names = node.action_names().ok();
                    let has = |a| {
                        names
                            .as_ref()
                            .is_some_and(|names| names.iter().any(|n| n.to_string() == a))
                    };
                    if has("AXPress") {
                        actions.push("click");
                    }
                    if is_text(&node)
                        && (settable(&node, "AXSelectedText") || settable(&node, "AXValue"))
                    {
                        actions.push("type");
                    }
                    if role == "AXTextArea" && settable(&node, "AXSelectedTextRange") {
                        actions.push("select");
                    }
                    if (matches!(
                        role.as_str(),
                        "AXMenuItem" | "AXPopUpButton" | "AXMenuButton" | "AXComboBox"
                    ) && (has("AXPress") || has("AXShowMenu")))
                        || is_row
                            && (has("AXPress")
                                || settable(&node, "AXSelected")
                                || node
                                    .attribute(&AXAttribute::parent())
                                    .is_ok_and(|p| settable(&p, "AXSelectedRows")))
                    {
                        actions.push("select");
                    }
                    if date_role(&role) {
                        if settable(&node, "AXValue") && node.attribute(&attr("AXValue"))
                            .is_ok_and(|v| v.instance_of::<CFDate>()) {
                            actions.push("set_value");
                        }
                    } else if settable(&node, "AXValue") || has("AXIncrement") || has("AXDecrement") {
                        actions.push("set_value");
                    }
                    if has("AXConfirm") {
                        actions.push("confirm");
                    }
                    if has("AXScrollToVisible") {
                        actions.push("scroll");
                    }
                    if is_text(&node) {
                        actions.push("press_key");
                    }
                }
                let rect = bounds(&node, source);
                let visible = rect.map(|[x, y, w, h]| {
                    w > 0.0
                        && h > 0.0
                        && x + w > 0.0
                        && y + h > 0.0
                        && x < f64::from(source.bounds[2])
                        && y < f64::from(source.bounds[3])
                });
                let id = format!("{generation}.{}", controls.len());
                let mut info = json!({
                    "id": id, "role": role, "label": name,
                    "value": current, "actions": actions, "window_rect": rect, "intersects_window": visible,
                });
                if let Some(id) = ax_string(&node, "AXIdentifier").filter(|id| !id.is_empty()) {
                    info["identifier"] = json!(id);
                }
                // Never offer whole-field replacement for a truncated value.
                if role == "AXTextField" && actions.contains(&"set_value")
                    && settable(&node, "AXValue") && current.is_string()
                    && ax_string(&node, "AXValue").as_deref() == current.as_str()
                {
                    info["replaceable"] = json!(true);
                }
                if role == "AXTextArea" {
                    if let Some(text) = current.as_str().filter(|text| !text.is_empty()) {
                        if let Some(format) =
                            text_format(&node, 0, text.encode_utf16().count() as isize)
                        {
                            info["text_format"] = format;
                        }
                    }
                }
                if is_row || role == "AXMenuItem" {
                    info["selected"] = json!(selected(&node));
                }
                if let Some(parent) = parent {
                    info["parent"] = json!(controls[parent].id);
                }
                for (key, attr) in [("min", "AXMinValue"), ("max", "AXMaxValue")] {
                    if current.is_number() {
                        let v = value(&node, attr);
                        if v.is_number() {
                            info[key] = v;
                        }
                    }
                }
                if is_row && actions.contains(&"select") {
                    parent = Some(controls.len());
                }
                controls.push(Control {
                    id,
                    ax: node.clone(),
                    info,
                });
            }
            if depth < 14 {
                queue.extend(children(&node).map(|n| (n, depth + 1, parent)));
            }
        }
        if !queue.is_empty() && truncated.is_none() {
            truncated = Some("node_limit");
        }
        if controls.len() > 96 {
            truncated = Some("control_limit");
            // Keep value controls and usable actions ahead of descriptive text.
            // Preserve traversal order within a priority and keep opaque IDs.
            controls.sort_by_key(|control| {
                let role = control.info["role"].as_str().unwrap_or_default();
                if date_role(role) || matches!(
                    role,
                    "AXSlider" | "AXScrollBar" | "AXTextField" | "AXTextArea"
                ) {
                    0
                } else if control.info["actions"]
                    .as_array()
                    .is_some_and(|a| !a.is_empty())
                {
                    1
                } else {
                    2
                }
            });
            controls.truncate(96);
        }
        (controls, truncated)
    }

    pub fn perform_ax(&mut self, node: &AXUIElement, action: Action) -> LiveResult<Receipt> {
        if !ax_available() {
            return Err("accessibility_permission_required");
        }
        if !self.owns(node) || !enabled(node) {
            return Err("stale_control");
        }
        if let Some(surface) = self.active_surface() {
            if !descendant(node, &surface.node)
                && self
                    .menu_trigger
                    .as_ref()
                    .is_none_or(|trigger| trigger.as_CFType() != node.as_CFType())
            {
                return Err("stale_control");
            }
        } else if ax_string(node, "AXRole").as_deref() == Some("AXMenuItem") {
            return Err("stale_control");
        }
        self.writable()?;
        match action {
            Action::Type(text, expected) => self.insert(node, &text, expected),
            Action::Click if ax_string(node, "AXRole").as_deref() == Some("AXMenuItem") => {
                self.choose_item(node, self.menu_trigger.as_ref(), &label(node))
            }
            Action::Click => self.ax_action(node, "AXPress", "ax_press"),
            Action::Confirm => self.ax_action(node, "AXConfirm", "ax_confirm"),
            Action::Scroll => self.ax_action(node, "AXScrollToVisible", "ax_scroll"),
            Action::Select(Some(option)) => self.pick_option(node, &option),
            Action::Select(None) if ax_string(node, "AXRole").as_deref() == Some("AXTextArea") => {
                self.select_text(node)
            }
            Action::Select(None) if settable(node, "AXSelected") => self.ax_write(
                node,
                "AXSelected",
                CFBoolean::true_value().as_CFType(),
                "ax_select",
                || selected(node),
            ),
            Action::Select(None)
                if ax_string(node, "AXRole").as_deref() == Some("AXRow")
                    && node
                        .attribute(&AXAttribute::parent())
                        .is_ok_and(|p| self.owns(&p) && settable(&p, "AXSelectedRows")) =>
            {
                let container = node
                    .attribute(&AXAttribute::parent())
                    .map_err(|_| "stale_control")?;
                if !self.owns(&container) {
                    return Err("stale_control");
                }
                let rows = CFArray::from_CFTypes(&[node.clone()]);
                self.ax_write(
                    &container,
                    "AXSelectedRows",
                    rows.as_CFType(),
                    "ax_select",
                    || selected(node),
                )
            }
            Action::Select(None) if ax_string(node, "AXRole").as_deref() == Some("AXMenuItem") => {
                self.choose_item(node, self.menu_trigger.as_ref(), &label(node))
            }
            Action::Select(None) => self.ax_action(node, "AXPress", "ax_select"),
            Action::SetValue(requested) => self.set_value(node, requested),
            Action::Key(key) => self.press_key(Some(node), &key),
        }
    }

    fn select_text(&self, node: &AXUIElement) -> LiveResult<Receipt> {
        use accessibility_sys::{kAXValueTypeCFRange, AXValueCreate};
        use core_foundation::base::CFRange;
        let text = ax_string(node, "AXValue").ok_or("unsupported_action")?;
        let range = CFRange {
            location: 0,
            length: text.encode_utf16().count() as isize,
        };
        if range.length == 0 {
            return Err("unsupported_action");
        }
        let value =
            unsafe { AXValueCreate(kAXValueTypeCFRange, (&range as *const CFRange).cast()) };
        if value.is_null() {
            return Err("event_creation_failed");
        }
        let value = unsafe { CFType::wrap_under_create_rule(value.cast()) };
        self.ax_write(node, "AXSelectedTextRange", value, "ax_select", || {
            selection(node).is_some_and(|actual| {
                actual.location == range.location && actual.length == range.length
            })
        })
    }

    fn ax_action(
        &self,
        node: &AXUIElement,
        action: &str,
        via: &'static str,
    ) -> LiveResult<Receipt> {
        if !supported(node, action) {
            return Err("unsupported_action");
        }
        self.writable()?;
        self.check_dispatch()?;
        Ok(if node.perform_action(&CFString::new(action)).is_ok() {
            Receipt::sent(via, false, None)
        } else {
            Receipt::unknown(via)
        })
    }

    fn ax_write(
        &self,
        node: &AXUIElement,
        key: &str,
        new: CFType,
        via: &'static str,
        verify: impl Fn() -> bool,
    ) -> LiveResult<Receipt> {
        if !settable(node, key) {
            return Err("unsupported_action");
        }
        self.writable()?;
        self.check_dispatch()?;
        if node.set_attribute(&attr(key), new).is_err() {
            return Ok(Receipt::unknown(via));
        }
        Ok(Receipt::sent(via, check(verify), None))
    }

    fn set_value(&self, node: &AXUIElement, requested: Value) -> LiveResult<Receipt> {
        if ax_string(node, "AXRole").is_some_and(|r| date_role(&r)) {
            let date = node.attribute(&attr("AXValue")).ok()
                .and_then(|v| v.downcast::<CFDate>()).ok_or("unsupported_action")?;
            let new = requested.as_str().and_then(|text| edit_date(&date, text))
                .ok_or("value_out_of_range")?;
            return self.ax_write(node, "AXValue", new.as_CFType(), "ax_value", || {
                node.attribute(&attr("AXValue")).is_ok_and(|v| v == new.as_CFType())
            });
        }
        let before = value(node, "AXValue");
        if let Some(action) = match requested.as_str().filter(|_| !is_text(node)) {
            Some("increment") => Some("AXIncrement"),
            Some("decrement") => Some("AXDecrement"),
            _ => None,
        } {
            let mut receipt = self.ax_action(node, action, "ax_value")?;
            if receipt.dispatch == "sent" && check(|| value(node, "AXValue") != before) {
                receipt.effect = "verified";
            }
            return Ok(receipt);
        }
        let (raw, expected) = if let Some(text) = requested
            .as_str()
            .filter(|_| is_text(node) || ax_string(node, "AXRole").as_deref() == Some("AXComboBox"))
        {
            (CFString::new(text).as_CFType(), requested.clone())
        } else if before.is_number() || ax_string(node, "AXRole").as_deref() == Some("AXSlider") {
            let min = value(node, "AXMinValue").as_f64();
            let max = value(node, "AXMaxValue").as_f64();
            let number = match requested.as_str() {
                Some("min") => min,
                Some("max") => max,
                _ => requested.as_f64(),
            }
            .filter(|n| n.is_finite() && min.is_none_or(|m| *n >= m) && max.is_none_or(|m| *n <= m))
            .ok_or("value_out_of_range")?;
            (CFNumber::from(number).as_CFType(), json!(number))
        } else {
            return Err("unsupported_action");
        };
        self.ax_write(node, "AXValue", raw, "ax_value", || {
            let current = value(node, "AXValue");
            match (expected.as_f64(), current.as_f64()) {
                (Some(x), Some(y)) => (x - y).abs() <= 1e-6 * x.abs().max(1.0),
                _ => expected == current,
            }
        })
    }

    fn pick_option(&mut self, node: &AXUIElement, option: &str) -> LiveResult<Receipt> {
        if matches_option(value(node, "AXValue").as_str().unwrap_or_default(), option) {
            let mut receipt = Receipt::idle(None);
            receipt.effect = "verified";
            receipt.via = Some("ax_select");
            return Ok(receipt);
        }
        let mut surface = self
            .find_surface()
            .filter(|surface| surface.kind == "menu" && descendant(&surface.node, node));
        let mut opened = false;
        if surface.is_none() {
            let action = if supported(node, "AXShowMenu") {
                "AXShowMenu"
            } else {
                "AXPress"
            };
            let before = self.shown_menu();
            let receipt = self.ax_action(node, action, "ax_menu_open")?;
            if receipt.dispatch != "sent" {
                return Ok(receipt);
            }
            self.note_menu_action(before);
            opened = true;
            for _ in 0..4 {
                if super::server::stopped() {
                    break;
                }
                surface = self.find_surface().filter(|surface| surface.kind == "menu");
                if surface.is_some() {
                    break;
                }
                thread::sleep(Duration::from_millis(35));
            }
        }
        let fail = |error| {
            if opened {
                Ok(Receipt::sent("ax_menu_open", false, Some(error)))
            } else {
                Err(error)
            }
        };
        let Some(surface) = surface else {
            return fail("surface_unresolved");
        };
        let current = self.find_surface().filter(|next| {
            next.kind == "menu" && next.node.as_CFType() == surface.node.as_CFType()
        });
        let Some(current) = current else {
            return fail("stale_control");
        };
        let items = menu_options(&current.node, option);
        let [item] = items.as_slice() else {
            return fail(if items.is_empty() {
                "menu_option_not_found"
            } else {
                "ambiguous_menu_option"
            });
        };
        if !enabled(item) || !descendant(item, &current.node) {
            return fail("stale_control");
        }
        self.choose_item(item, Some(node), option).or_else(fail)
    }

    fn choose_item(
        &self,
        item: &AXUIElement,
        trigger: Option<&AXUIElement>,
        option: &str,
    ) -> LiveResult<Receipt> {
        let mut receipt = self.ax_action(item, "AXPress", "ax_select")?;
        if receipt.dispatch == "sent" {
            let verified = trigger.is_some_and(|trigger| {
                check_for(11, || {
                    matches_option(
                        value(trigger, "AXValue").as_str().unwrap_or_default(),
                        option,
                    ) && self.find_surface().is_none_or(|s| s.kind != "menu")
                })
            });
            if verified {
                receipt.effect = "verified";
            } else {
                receipt.error = Some("menu_selection_unverified");
            }
        }
        Ok(receipt)
    }
}

fn check(verify: impl Fn() -> bool) -> bool {
    check_for(4, verify)
}

fn check_for(attempts: usize, verify: impl Fn() -> bool) -> bool {
    (0..attempts).any(|i| {
        if i > 0 {
            thread::sleep(Duration::from_millis(35));
        }
        !super::server::stopped() && verify()
    })
}

fn row_label(node: &AXUIElement) -> Option<String> {
    children(node).into_iter().take(6).find_map(|child| {
        if ax_string(&child, "AXRole").as_deref() == Some("AXStaticText") {
            ax_string(&child, "AXValue").filter(|s| !s.is_empty())
        } else if ax_string(&child, "AXRole").as_deref() == Some("AXCell") {
            children(&child)
                .into_iter()
                .take(6)
                .find_map(|cell| ax_string(&cell, "AXValue").filter(|s| !s.is_empty()))
        } else {
            None
        }
    })
}

fn matches_option(value: &str, option: &str) -> bool {
    value.trim().eq_ignore_ascii_case(option.trim())
}

fn menu_options(node: &AXUIElement, option: &str) -> Vec<AXUIElement> {
    let deadline = Instant::now() + Duration::from_millis(280);
    let mut queue: VecDeque<_> = children(node).collect();
    let mut matches = vec![];
    for _ in 0..400 {
        if Instant::now() >= deadline {
            break;
        }
        let Some(node) = queue.pop_front() else { break };
        match ax_string(&node, "AXRole").as_deref() {
            Some("AXMenuItem") if matches_option(&label(&node), option) => matches.push(node),
            Some("AXMenu" | "AXGroup" | "AXScrollArea" | "AXList") => queue.extend(children(&node)),
            _ => {}
        }
    }
    // Incomplete enumeration cannot prove an exact unique match.
    if queue.is_empty() {
        matches
    } else {
        vec![]
    }
}

pub(super) struct ScrollRegion {
    pub point: core_graphics::geometry::CGPoint,
    pub extent: f64,
    scrollbar: Option<AXUIElement>,
}

impl ScrollRegion {
    pub fn position(&self) -> Option<f64> {
        value(self.scrollbar.as_ref()?, "AXValue").as_f64()
    }
}

fn walk_local(root: &AXUIElement, mut visit: impl FnMut(&AXUIElement, &str)) -> bool {
    let deadline = Instant::now() + Duration::from_millis(350);
    let mut queue = VecDeque::from([root.clone()]);
    for _ in 0..320 {
        let Some(node) = queue.pop_front() else { return true };
        if Instant::now() >= deadline {
            return false;
        }
        let role = ax_string(&node, "AXRole").unwrap_or_default();
        if matches!(role.as_str(), "AXSecureTextField" | "AXWebArea") {
            // A web area may contain page controls, including its own tab lists.
            visit(&node, &role);
            continue;
        }
        if node.as_CFType() == root.as_CFType() || role != "AXWindow" {
            visit(&node, &role);
            queue.extend(children(&node));
        }
    }
    queue.is_empty()
}

fn element(node: &AXUIElement, name: &str) -> Option<AXUIElement> {
    node.attribute(&attr(name)).ok()?.downcast()
}

fn tabs(group: &AXUIElement) -> Vec<AXUIElement> {
    let tabs = group.attribute(&attr("AXTabs")).ok()
        .and_then(|v| v.downcast::<CFArray>())
        .map(|items| {
            items.iter().take(128).filter_map(|ptr| {
                if ptr.is_null() {
                    return None;
                }
                unsafe { CFType::wrap_under_get_rule((*ptr).cast()) }.downcast()
            }).collect::<Vec<_>>()
        }).unwrap_or_default();
    if tabs.is_empty() {
        children(group).filter(|tab| {
            matches!(ax_string(tab, "AXRole").as_deref(), Some("AXRadioButton" | "AXTab"))
        }).collect()
    } else {
        tabs
    }
}

fn selected_tab(tabs: &[AXUIElement]) -> Option<usize> {
    let mut selected = tabs.iter().enumerate().filter(|(_, tab)| {
        let selected = value(tab, "AXSelected");
        if selected.is_null() {
            let checked = value(tab, "AXValue");
            checked == true || checked.as_f64() == Some(1.0)
        } else {
            selected == true
        }
    });
    let (first, _) = selected.next()?;
    selected.next().is_none().then_some(first)
}

fn adjacent(index: usize, count: usize, direction: &TabDirection) -> LiveResult<usize> {
    match direction {
        TabDirection::Previous => index.checked_sub(1),
        TabDirection::Next => Some(index + 1).filter(|next| *next < count),
    }.ok_or("tab_at_edge")
}

impl Target {
    pub fn poll_effect(&self, verify: impl Fn() -> bool) -> bool {
        let until = Instant::now() + Duration::from_millis(200);
        loop {
            if self.check_dispatch().is_err() || self.source().is_err() {
                return false;
            }
            if verify() {
                return true;
            }
            if Instant::now() + Duration::from_millis(40) >= until {
                return false;
            }
            thread::sleep(Duration::from_millis(40));
        }
    }

    pub fn switch_tab(&mut self, direction: TabDirection) -> LiveResult<Receipt> {
        if !ax_available() {
            super::target::request_ax_access();
            return Err("accessibility_permission_required");
        }
        let root = self.window.as_ref().ok_or("tab_unsupported")?;
        let mut groups = Vec::new();
        if !walk_local(root, |node, role| {
            if role == "AXTabGroup" && !tabs(node).is_empty() {
                groups.push(node.clone());
            }
        }) || groups.len() > 1 {
            return Err("tab_ambiguous");
        }

        let neighbor = if let [group] = groups.as_slice() {
            let items = tabs(group);
            let from = selected_tab(&items).ok_or("tab_ambiguous")?;
            let to = adjacent(from, items.len(), &direction)?;
            let tab = items[to].clone();
            if !self.owns(&tab) || !enabled(&tab) {
                return Err("tab_unsupported");
            }
            Some((group, tab, from, to))
        } else {
            None
        };
        let mut receipt = if let Some((_, tab, _, _)) = &neighbor {
            if supported(tab, "AXPress") {
                self.ax_action(tab, "AXPress", "ax_tab")?
            } else {
                self.tab_key(&direction)?
            }
        } else {
            self.tab_key(&direction)?
        };
        if receipt.dispatch == "sent" {
            if let Some((group, tab, from, to)) = neighbor {
                if self.poll_effect(|| {
                    let items = tabs(group);
                    selected_tab(&items).is_some_and(|index| {
                        items[index].as_CFType() == tab.as_CFType()
                    })
                }) {
                    receipt.effect = "verified";
                    receipt.evidence = Some(json!({"from":from + 1, "to":to + 1}));
                }
            }
        }
        Ok(receipt)
    }

    fn tab_key(&self, direction: &TabDirection) -> LiveResult<Receipt> {
        let source = self.keyboard_target(None)?;
        if source.window_id != self.candidate().id {
            return Err("keyboard_target_unknown");
        }
        let menu = element(&self.app, "AXMenuBar").ok_or("tab_unsupported")?;
        let previous = matches!(direction, TabDirection::Previous);
        let modifiers = if previous { 13.0 } else { 12.0 }; // NoCommand | Control | Shift?
        let mut matched = 0;
        let complete = walk_local(&menu, |item, role| {
            if role != "AXMenuItem" || !enabled(item)
                || value(item, "AXMenuItemCmdModifiers").as_f64() != Some(modifiers)
            {
                return;
            }
            let tab = ax_string(item, "AXMenuItemCmdChar").as_deref() == Some("\t")
                || value(item, "AXMenuItemCmdVirtualKey").as_f64() == Some(48.0);
            let title = ax_string(item, "AXTitle").unwrap_or_default().to_lowercase();
            let adjacent = if previous {
                ["previous tab", "上一个标签", "上一标签", "上一個標籤"]
            } else {
                ["next tab", "下一个标签", "下一标签", "下一個標籤"]
            };
            if tab && adjacent.iter().any(|text| title.contains(text)) {
                matched += 1;
            }
        });
        if !complete || matched != 1 {
            return Err("tab_unsupported");
        }
        self.press_key(None, if previous { "ctrl+shift+tab" } else { "ctrl+tab" })
    }

    pub fn scroll_region(&self, source: Source, horizontal: bool) -> LiveResult<ScrollRegion> {
        use core_graphics::geometry::CGPoint;
        let [left, top, w, h] = source.bounds.map(f64::from);
        let axis = if horizontal { "AXHorizontalScrollBar" } else { "AXVerticalScrollBar" };
        let focused = element(&self.app, "AXFocusedUIElement");
        let mut areas = Vec::new();
        if let Some(root) = &self.window {
            if !walk_local(root, |node, role| {
                if !matches!(role, "AXScrollArea" | "AXWebArea") {
                    return;
                }
                let Some(scrollbar) = element(node, axis) else { return };
                let Some([x, y, width, height]) = bounds(node, source) else { return };
                let (x1, y1) = (x.max(0.0), y.max(0.0));
                let (x2, y2) = ((x + width).min(w), (y + height).min(h));
                let (width, height) = (x2 - x1, y2 - y1);
                if width < 2.0 || height < 2.0 {
                    return;
                }
                let contains = focused.as_ref().is_some_and(|focus| descendant(focus, node));
                areas.push((contains, width * height, ScrollRegion {
                    point: CGPoint::new(left + (x1 + x2) * 0.5, top + (y1 + y2) * 0.5),
                    extent: if horizontal { width } else { height },
                    scrollbar: Some(scrollbar),
                }));
            }) {
                if !areas.is_empty() {
                    return Err("scroll_ambiguous");
                }
            }
        }
        // Among regions containing focus prefer the innermost. Otherwise use the largest.
        let rank = |focused, area: f64| if focused { -area } else { area };
        areas.sort_by(|(af, a, _), (bf, b, _)| {
            bf.cmp(af).then_with(|| rank(*bf, *b).total_cmp(&rank(*af, *a)))
        });
        if let [(af, a, _), (bf, b, _), ..] = areas.as_slice() {
            if af == bf && (a - b).abs() < 1.0 {
                return Err("scroll_ambiguous");
            }
        }
        Ok(areas.into_iter().next().map(|(_, _, region)| region).unwrap_or(ScrollRegion {
            point: CGPoint::new(left + w * 0.5, top + h * 0.5),
            extent: if horizontal { w } else { h },
            scrollbar: None,
        }))
    }
}

#[cfg(test)]
#[test]
fn date_edits_preserve_the_other_local_component() {
    let day = edit_date(&CFDate::now(), "2028-02-29").unwrap();
    let updated = edit_date(&day, "18:05").unwrap();
    assert_eq!(local_date(&updated).unwrap().format("%F %R").to_string(), "2028-02-29 18:05");
    assert!(edit_date(&day, "2027-02-29").is_none());
    assert!(edit_date(&day, "24:00").is_none());
}

#[cfg(test)]
#[test]
fn tab_requires_an_unambiguous_neighbor() {
    assert_eq!(adjacent(0, 3, &TabDirection::Previous), Err("tab_at_edge"));
    assert_eq!(adjacent(0, 3, &TabDirection::Next), Ok(1));
    assert_eq!(adjacent(2, 3, &TabDirection::Next), Err("tab_at_edge"));
}
