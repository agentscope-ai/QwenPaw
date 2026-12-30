//! Window capture and observation on macOS.
//!
//! Mirrors the Windows `capture.rs` leaf: produces the screenshot plus the
//! observation that binds later input to what the model actually saw.

use base64::Engine;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::time::{Duration, Instant};

use super::super::state::{
    accessibility_revision, next_id, Observation, ScreenshotTarget, ServerState, WindowInfo,
};
use super::accessibility_tree::collect_accessibility;
use super::video::{Clip, Source, WindowVideo};
use super::{resolve_window, window_bounds};
use crate::desktop_media::still::{self, bounded_dimensions, Target, JPEG_QUALITY, MAX_EDGE};

pub(crate) fn observe_window(
    state: &mut ServerState,
    window: &WindowInfo,
    include_screenshot: bool,
) -> Result<Value, (&'static str, String)> {
    observe(state, window, include_screenshot, None)
}

fn bounds_for(window: &WindowInfo) -> Option<[i32; 4]> {
    window_bounds(window.hwnd as i64).map(|(x, y, w, h)| [x as i32, y as i32, w as i32, h as i32])
}

pub(in crate::computer_use_server) fn observe_video_window(
    state: &mut ServerState,
    window: &WindowInfo,
    deadline: Instant,
) -> Result<Value, (&'static str, String)> {
    let bounds = bounds_for(window)
        .filter(|bounds| bounds[2] > 0 && bounds[3] > 0)
        .ok_or((
            "video_unavailable",
            "The window has no capture geometry.".to_string(),
        ))?;
    let source = Source {
        window_id: u32::try_from(window.hwnd).map_err(|_| {
            (
                "video_unavailable",
                "The selected window is unavailable.".to_string(),
            )
        })?,
        pid: window.owner_pid,
        bounds,
    };
    if state
        .video
        .as_ref()
        .is_none_or(|video| video.source != source)
    {
        state.video = None;
        let budget = deadline.saturating_duration_since(Instant::now());
        if budget.is_zero() {
            return Err((
                "video_unavailable",
                "No video is ready for this window. Wait or select the window again.".to_string(),
            ));
        }
        let (width, height) = bounded_dimensions(bounds[2], bounds[3]);
        state.video = Some(WindowVideo::start(
            source,
            (width.max(2) & !1) as u32,
            (height.max(2) & !1) as u32,
            budget,
        )?);
    }
    let clip = state
        .video
        .as_ref()
        .unwrap()
        .recent(deadline.saturating_duration_since(Instant::now()));
    let clip = match clip {
        Ok(clip) => clip,
        Err(error) => {
            state.video = None;
            return Err(error);
        }
    };
    let current = resolve_window(&window.hwnd.to_string())?;
    if current.owner_pid != source.pid || bounds_for(&current) != Some(source.bounds) {
        state.video = None;
        return Err((
            "stale_observation",
            "The window changed during video capture.".to_string(),
        ));
    }
    observe(state, &current, false, Some(clip))
}

fn observe(
    state: &mut ServerState,
    window: &WindowInfo,
    include_screenshot: bool,
    clip: Option<Clip>,
) -> Result<Value, (&'static str, String)> {
    let window_id = u32::try_from(window.hwnd).map_err(|_| {
        (
            "window_not_capturable",
            "The selected window is no longer available.".to_string(),
        )
    })?;
    let point_bounds = bounds_for(window);
    let (capture_width, capture_height) = point_bounds
        .map(|bounds| bounded_dimensions(bounds[2], bounds[3]))
        .unwrap_or((MAX_EDGE, MAX_EDGE));
    let accessibility = collect_accessibility(window);
    // Menus and similar transient surfaces are separate Window Server objects.
    // A desktop-independent capture of the content window would show a
    // different interface from the AX tree below, so expose the authoritative
    // accessibility state without a misleading screenshot.
    let has_transient_surface = accessibility
        .as_ref()
        .is_ok_and(|(_, _, transient)| *transient);
    let capture = if !include_screenshot {
        None
    } else if has_transient_surface {
        Some(Err(
            "The active transient surface is available through accessibility but is not part of the selected window capture."
                .to_string(),
        ))
    } else {
        Some(
            still::capture(
                Target::Window(window_id),
                capture_width,
                capture_height,
                Duration::from_secs(3),
            )
            .map_err(str::to_string),
        )
    };
    if include_screenshot && !capture.as_ref().is_some_and(Result::is_ok) && accessibility.is_err()
    {
        let capture_error = capture
            .as_ref()
            .and_then(|result| result.as_ref().err())
            .cloned()
            .unwrap_or_else(|| "Screenshot capture was not requested.".to_string());
        let accessibility_error = accessibility
            .as_ref()
            .err()
            .cloned()
            .unwrap_or_else(|| "Accessibility text was unavailable.".to_string());
        return Err((
            "capture_failed",
            format!("{capture_error} Accessibility was also unavailable: {accessibility_error}",),
        ));
    }

    let (accessibility, elements) = match accessibility {
        Ok((accessibility, elements, _)) => (accessibility, elements),
        Err(reason) => (
            json!({"available": false, "reason": reason, "elements": []}),
            Default::default(),
        ),
    };
    let point_bounds = point_bounds.unwrap_or([0, 0, capture_width as i32, capture_height as i32]);
    let accessibility_revision = accessibility_revision(&accessibility);
    let mut screenshot_targets = HashMap::new();
    let mut video_b64 = None;
    let (display_width, display_height, visual, screenshots) = match (clip, capture) {
        (Some(clip), _) => {
            if state.video.as_ref().map(|stream| stream.source.bounds) != Some(point_bounds)
                || bounds_for(window) != Some(point_bounds)
            {
                state.video = None;
                return Err((
                    "stale_observation",
                    "The window changed during video observation.".to_string(),
                ));
            }
            let id = next_id("frame");
            if !has_transient_surface {
                register_visual_target(
                    &mut screenshot_targets,
                    &id,
                    window,
                    point_bounds,
                    clip.width,
                    clip.height,
                );
            }
            video_b64 = Some(base64::engine::general_purpose::STANDARD.encode(&clip.mp4));
            (
                clip.width,
                clip.height,
                json!({"available": true, "kind": "video", "screenshot_id": id,
                   "width": clip.width, "height": clip.height, "duration_ms": clip.duration_ms,
                   "coordinates_available": !has_transient_surface}),
                json!([]),
            )
        }
        (None, Some(Ok(capture))) => {
            let rgb = capture
                .rgb()
                .map_err(|reason| ("capture_failed", reason.into()))?;
            let (display_width, display_height) = (rgb.width, rgb.height);
            let jpeg = rgb
                .jpeg(JPEG_QUALITY)
                .map_err(|error| ("capture_failed", format!("JPEG encoding failed: {error}")))?;
            let screenshot_id = next_id("screenshot");
            register_visual_target(
                &mut screenshot_targets,
                &screenshot_id,
                window,
                point_bounds,
                display_width as u32,
                display_height as u32,
            );
            (
                display_width as u32,
                display_height as u32,
                json!({"available": true}),
                json!([{
                    "id": screenshot_id,
                    "url": format!(
                        "data:image/jpeg;base64,{}",
                        base64::engine::general_purpose::STANDARD.encode(&jpeg),
                    ),
                    "origin_x": point_bounds[0],
                    "origin_y": point_bounds[1],
                    "width": display_width,
                    "height": display_height,
                    "z_index": 0,
                    "kind": "main",
                }]),
            )
        }
        (None, Some(Err(reason))) => (
            0,
            0,
            json!({"available": false, "reason": reason}),
            json!([]),
        ),
        (None, None) => (
            0,
            0,
            json!({"available": false, "requested": false}),
            json!([]),
        ),
    };

    let observation_id = next_id("observation");
    state.observations.insert(
        observation_id.clone(),
        Observation {
            window: window.clone(),
            window_bounds: point_bounds,
            screenshots: screenshot_targets,
            accessibility_revision,
            transient_text_ready: false,
            elements,
        },
    );

    let mut result = json!({
        "observation_id": observation_id,
        "window": window.to_json(),
        "viewport": {"width": display_width, "height": display_height},
        "visual": visual,
        "accessibility": accessibility,
        "screenshots": screenshots,
    });
    if let Some(video) = video_b64 {
        result["video_b64"] = json!(video);
    }
    Ok(result)
}

fn register_visual_target(
    targets: &mut HashMap<String, ScreenshotTarget>,
    id: &str,
    window: &WindowInfo,
    bounds: [i32; 4],
    display_width: u32,
    display_height: u32,
) {
    targets.insert(
        id.to_owned(),
        ScreenshotTarget {
            hwnd: window.hwnd,
            bounds,
            display_width,
            display_height,
        },
    );
}

#[cfg(test)]
mod tests {
    use super::super::super::state::{map_point, screenshot_target};
    use super::*;

    #[test]
    fn video_target_maps_and_expires() {
        let bounds = [100, 50, 1920, 1080];
        let window = WindowInfo {
            hwnd: 1,
            owner_pid: 2,
            app_id: "ai.qwenpaw.test".to_string(),
            display_name: "Test".to_string(),
            title: "Window".to_string(),
            class_name: String::new(),
        };
        let target = next_id("frame");
        let mut observation = Observation {
            window: window.clone(),
            window_bounds: bounds,
            screenshots: HashMap::new(),
            accessibility_revision: None,
            transient_text_ready: false,
            elements: HashMap::new(),
        };
        register_visual_target(
            &mut observation.screenshots,
            &target,
            &window,
            bounds,
            1280,
            720,
        );
        let params = json!({"screenshot_id": target});
        let params = params.as_object().unwrap();
        let located = screenshot_target(&observation, params).unwrap();
        let (x, y) = map_point(located, 640, 360).unwrap();
        assert_eq!(
            (
                f64::from(located.bounds[0]) + x,
                f64::from(located.bounds[1]) + y
            ),
            (1060.0, 590.0)
        );
        observation.screenshots.clear();
        register_visual_target(
            &mut observation.screenshots,
            &next_id("frame"),
            &window,
            bounds,
            1280,
            720,
        );
        assert!(screenshot_target(&observation, params).is_err());
    }
}
