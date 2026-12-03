//! `run_steps`: several element actions written against one observation.
//!
//! A single action consumes its observation and renumbers every element, which
//! is why the model otherwise spends one round trip per click. A batch keeps
//! the observation it was written against for its whole run and lets each step
//! check its own control instead of the whole tree: the native handle the model
//! referred to must still be the same live, visible, enabled control. Each
//! platform performs and verifies one step (`run_step`) and counts the menus
//! and popups its application is showing (`related_surfaces`); the loop, the
//! checks between steps, where to stop, and what to return are shared here.
//!
//! The batch stops at the first step that cannot be carried out or verified,
//! when the foreground window changes, when a menu or popup appears or goes
//! away, and when the user touches the keyboard or pointer. It never searches
//! for a control by name: every target was chosen by the model from the
//! observation.

use serde_json::{json, Map, Value};
use std::io::{Read, Write};

use super::dispatch::{action_changed_active_window, enforce_input_guard, observe_handoff};
use super::state::{ServerState, WindowInfo, ACTION_SETTLE_DELAY};
use super::{active_window, observe_window, resolve_window};

#[cfg(any(target_os = "linux", target_os = "macos"))]
use super::{related_surfaces, run_step};

pub(super) const MAX_STEPS: usize = 10;
const MAX_STEP_TEXT_CHARS: usize = 2000;
const STEP_KINDS: &[&str] = &["click", "fill", "choose", "check", "uncheck", "press_key"];

/// Validate the batch before anything is touched.
pub(super) fn parse_steps(
    params: &Map<String, Value>,
) -> Result<Vec<Map<String, Value>>, (&'static str, String)> {
    let steps = params
        .get("steps")
        .and_then(Value::as_array)
        .filter(|steps| !steps.is_empty() && steps.len() <= MAX_STEPS)
        .ok_or((
            "invalid_request",
            format!("steps must contain 1 to {MAX_STEPS} steps."),
        ))?;
    let mut parsed = Vec::with_capacity(steps.len());
    let mut text_chars = 0;
    for (index, step) in steps.iter().enumerate() {
        let step = step.as_object().ok_or((
            "invalid_request",
            format!("steps[{index}] must be an object."),
        ))?;
        let kind = step.get("do").and_then(Value::as_str).unwrap_or("");
        if !STEP_KINDS.contains(&kind) {
            return Err((
                "invalid_request",
                format!("steps[{index}].do must be one of {}.", STEP_KINDS.join(", ")),
            ));
        }
        let required: &[&str] = match kind {
            "press_key" => &["key"],
            "fill" => &["element_id", "text"],
            "choose" => &["element_id", "option"],
            _ => &["element_id"],
        };
        for field in required {
            let value = step.get(*field).and_then(Value::as_str).ok_or((
                "invalid_request",
                format!("steps[{index}] ({kind}) requires {field}."),
            ))?;
            if *field != "text" && value.trim().is_empty() {
                return Err((
                    "invalid_request",
                    format!("steps[{index}] ({kind}) requires a non-empty {field}."),
                ));
            }
        }
        if let Some(extra) = step
            .keys()
            .find(|key| key.as_str() != "do" && !required.contains(&key.as_str()))
        {
            return Err((
                "invalid_request",
                format!("steps[{index}] ({kind}) does not accept {extra}."),
            ));
        }
        if let Some(text) = step.get("text").and_then(Value::as_str) {
            text_chars += text.chars().count();
            if text_chars > MAX_STEP_TEXT_CHARS {
                return Err((
                    "invalid_request",
                    format!("Batch text is limited to {MAX_STEP_TEXT_CHARS} characters."),
                ));
            }
        }
        parsed.push(step.clone());
    }
    Ok(parsed)
}

/// Why a batch ended before its last step.
enum Stop {
    Failed {
        index: usize,
        code: &'static str,
        message: String,
        surface_changed: bool,
        window: Option<WindowInfo>,
    },
    WindowChanged {
        index: usize,
        window: WindowInfo,
    },
    SurfaceChanged {
        index: usize,
    },
}

/// Run a validated batch. The caller has already applied every guard a single
/// action passes -- approval, the desktop lock, the input guard and a fresh
/// observation -- immediately before the first step.
pub(super) fn run_steps(
    connection: &mut (impl Read + Write),
    meta: &Map<String, Value>,
    state: &mut ServerState,
    window: &WindowInfo,
    observation_id: &str,
    steps: &[Map<String, Value>],
    guard_input: bool,
) -> Result<Value, (&'static str, String)> {
    let mut surfaces_before = related_surfaces(window);
    let mut active_before = active_window();
    let mut outcomes = Vec::with_capacity(steps.len());
    let mut stop = None;
    for (index, step) in steps.iter().enumerate() {
        if index > 0 && guard_input {
            // The settle below has outlasted the grace period for our own
            // input, so recent input here is the user's.
            enforce_input_guard(state).map_err(|(code, message)| {
                (code, format!("{message} {index} of {} steps were done.", steps.len()))
            })?;
        }
        let kind = step.get("do").and_then(Value::as_str).unwrap_or("");
        let observation = state.observations.get(observation_id).ok_or((
            "stale_observation",
            "Observation is stale or already consumed; observe the window again and use its new observation_id."
                .to_string(),
        ))?;
        #[cfg(target_os = "macos")]
        let result = run_step(observation, step).and_then(|(value, pending)| {
            if let Some(pending) = pending {
                state.set_pending_action(pending);
                return Err((
                    "confirmation_required",
                    "Invoke the edited element in the refreshed observation to complete the edit."
                        .into(),
                ));
            }
            Ok(value)
        });
        #[cfg(not(target_os = "macos"))]
        let result = run_step(observation, step);
        let failure = match result {
            Ok(result) => {
                outcomes.push(step_outcome(index, step, &result));
                None
            }
            Err(error) => Some(error),
        };
        std::thread::sleep(ACTION_SETTLE_DELAY);
        // Compared step by step: a pointer step may legitimately bring the
        // target forward, and only a window that appears during the batch is
        // its result.
        let active_after = active_window();
        let window_changed = active_after.clone().filter(|after| {
            action_changed_active_window(window, active_before.as_ref(), Some(after), false)
        });
        active_before = active_after;
        let surfaces = related_surfaces(window);
        // Without a count, any step that can open a menu ends the batch.
        let surface_changed = match (surfaces_before.as_ref(), surfaces.as_ref()) {
            (Some(before), Some(after)) => before != after,
            _ => matches!(kind, "click" | "choose" | "press_key"),
        };
        surfaces_before = surfaces;
        if let Some((code, message)) = failure {
            stop = Some(Stop::Failed {
                index,
                code,
                message,
                surface_changed,
                window: window_changed,
            });
            break;
        }
        if let Some(next) = window_changed {
            stop = Some(Stop::WindowChanged {
                index,
                window: next,
            });
            break;
        }
        if surface_changed {
            stop = Some(Stop::SurfaceChanged { index });
            break;
        }
    }

    // Like any mutation, the batch retires every observation of its
    // application; only the one returned below can authorize the next action.
    state.note_action(window);
    // A window or popup the last step opened is the batch's result rather
    // than a reason it stopped; either way the model needs to see it.
    let remaining = |index: usize| index + 1 < steps.len();
    let (mut response, stopped, changed) = match stop {
        Some(Stop::WindowChanged { index, window: next }) => {
            state.note_action(&next);
            (
                observe_handoff(connection, meta, state, window, json!({}), &next),
                remaining(index).then(|| json!({"index": index, "reason": "window_changed"})),
                Some("window_changed"),
            )
        }
        Some(Stop::SurfaceChanged { index }) => (
            observe_current(state, window, true),
            remaining(index).then(|| json!({"index": index, "reason": "surface_changed"})),
            Some("surface_changed"),
        ),
        Some(Stop::Failed {
            index,
            code,
            message,
            surface_changed,
            window: next,
        }) => {
            let stopped = json!({
                "index": index,
                "reason": "step_failed",
                "code": code,
                "message": message,
            });
            match next {
                Some(next) => {
                    state.note_action(&next);
                    (
                        observe_handoff(connection, meta, state, window, json!({}), &next),
                        Some(stopped),
                        Some("window_changed"),
                    )
                }
                None => (
                    observe_current(state, window, surface_changed),
                    Some(stopped),
                    surface_changed.then_some("surface_changed"),
                ),
            }
        }
        None => (observe_current(state, window, false), None, None),
    };
    if let Some(object) = response.as_object_mut() {
        object.insert("completed_steps".to_string(), json!(outcomes.len()));
        object.insert("steps".to_string(), Value::Array(outcomes));
        if let Some(stopped) = stopped {
            object.insert("stopped".to_string(), stopped);
        }
        if let Some(changed) = changed {
            object.insert(changed.to_string(), json!(true));
        }
    }
    if let Some(pending) = state.pending_action().filter(|pending| {
        response.get("observation_id").is_some()
            && response
                .get("window")
                .and_then(|w| w.get("id"))
                .and_then(Value::as_str)
                .and_then(|id| id.parse::<isize>().ok())
                == Some(pending.hwnd)
    }) {
        super::dispatch::attach_pending_action(&mut response, pending);
    }
    Ok(response)
}

/// The settled state of the batch's window, or a pointer to rediscover it.
fn observe_current(state: &mut ServerState, window: &WindowInfo, screenshot: bool) -> Value {
    resolve_window(&window.hwnd.to_string())
        .ok()
        .filter(|current| current.app_id == window.app_id)
        .and_then(|current| observe_window(state, &current, screenshot).ok())
        .unwrap_or_else(|| json!({"requires_observe": true, "next_action": "list_windows"}))
}

fn step_outcome(index: usize, step: &Map<String, Value>, result: &Value) -> Value {
    let mut outcome = json!({
        "index": index,
        "do": step.get("do").cloned().unwrap_or(Value::Null),
        "result": result.get("result").cloned().unwrap_or(json!("unverified")),
    });
    if let (Some(object), Some(element)) = (outcome.as_object_mut(), step.get("element_id")) {
        object.insert("element_id".to_string(), element.clone());
    }
    outcome
}

#[cfg(not(any(target_os = "linux", target_os = "macos")))]
fn run_step(
    _observation: &super::state::Observation,
    _step: &Map<String, Value>,
) -> Result<Value, (&'static str, String)> {
    Err((
        "unsupported_operation",
        "run_steps is not available on this platform yet; use single actions.".to_string(),
    ))
}

#[cfg(not(any(target_os = "linux", target_os = "macos")))]
fn related_surfaces(_window: &WindowInfo) -> Option<u64> {
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parse(value: Value) -> Result<Vec<Map<String, Value>>, (&'static str, String)> {
        parse_steps(value.as_object().unwrap())
    }

    #[test]
    fn a_batch_names_observed_elements_and_their_inputs() {
        let steps = parse(json!({"steps": [
            {"do": "fill", "element_id": "atspi-3", "text": ""},
            {"do": "choose", "element_id": "atspi-4", "option": "I-Beam"},
            {"do": "check", "element_id": "atspi-5"},
            {"do": "press_key", "key": "ENTER"},
        ]}))
        .unwrap();
        assert_eq!(steps.len(), 4);
    }

    #[test]
    fn a_batch_rejects_incomplete_unknown_and_oversized_steps() {
        for invalid in [
            json!({"steps": []}),
            json!({"steps": [{"do": "type", "element_id": "a"}]}),
            json!({"steps": [{"do": "click"}]}),
            json!({"steps": [{"do": "click", "element_id": " "}]}),
            json!({"steps": [{"do": "fill", "element_id": "a"}]}),
            json!({"steps": [{"do": "choose", "element_id": "a", "option": ""}]}),
            json!({"steps": [{"do": "press_key", "key": "ENTER", "element_id": "a"}]}),
            json!({"steps": [{"do": "click", "element_id": "a", "target": "OK"}]}),
            json!({"steps": vec![json!({"do": "click", "element_id": "a"}); MAX_STEPS + 1]}),
            json!({"steps": [{"do": "fill", "element_id": "a", "text": "x".repeat(MAX_STEP_TEXT_CHARS + 1)}]}),
        ] {
            assert!(parse(invalid.clone()).is_err(), "accepted {invalid}");
        }
    }

    #[test]
    fn an_outcome_names_the_step_it_reports() {
        let step = json!({"do": "check", "element_id": "atspi-5"});
        let outcome = step_outcome(2, step.as_object().unwrap(), &json!({"result": "unchanged"}));
        assert_eq!(
            outcome,
            json!({"index": 2, "do": "check", "element_id": "atspi-5", "result": "unchanged"}),
        );
    }
}
