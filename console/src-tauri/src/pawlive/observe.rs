//! Observe one approved main display without entering the automation runtime.

use base64::{engine::general_purpose::STANDARD, Engine};
use core_graphics::{access::ScreenCaptureAccess, display::CGDisplay};
use serde::Deserialize;
use serde_json::{json, Value};
use std::time::Duration;

use crate::desktop_media::{clock_us, still, FrameGrid};

use super::{target, LiveResult};

const MAX_JPEG: usize = 2 * 1024 * 1024;

#[derive(Deserialize)]
pub(super) struct WindowSource {
    pub(super) id: u32,
    pub(super) pid: i32,
    pub(super) launched: f64,
}

impl WindowSource {
    pub(super) fn capture(self) -> LiveResult<Value> {
        if !target::desktop_ready() {
            return Err("desktop_locked");
        }
        if !ScreenCaptureAccess::default().preflight() {
            return Err("screen_recording_permission_required");
        }
        let source = target::observation_source(&self)?;
        let (width, height) = still::bounded_dimensions(source.bounds[2], source.bounds[3]);
        let scale = 1.0_f64.min(1280.0 / width as f64).min(720.0 / height as f64);
        let rgb = still::capture(
            still::Target::Window(source.window_id),
            ((width as f64 * scale) as usize).max(1),
            ((height as f64 * scale) as usize).max(1),
            Duration::from_millis(400),
        )?.rgb().map_err(|_| "capture_failed")?;
        if !target::desktop_ready() || target::observation_source(&self)? != source {
            return Err("stale_frame");
        }
        let jpeg = [75, 50, 28].into_iter().find_map(|quality| {
            rgb.jpeg(quality).ok().filter(|jpeg| jpeg.len() <= 190 * 1024)
        }).ok_or("capture_failed")?;
        Ok(json!({"jpeg": STANDARD.encode(jpeg)}))
    }
}

pub(super) struct Observation {
    pub(super) display_id: u32,
    pub(super) previous: Option<(u64, [i32; 4], FrameGrid)>,
}

impl Observation {
    pub(super) fn begin() -> LiveResult<(Self, Value)> {
        target::permissions()?;
        let id = CGDisplay::main().id;
        let observation = Self {
            display_id: id,
            previous: None,
        };
        Ok((observation, json!({ "display_id": id })))
    }

    pub(super) fn capture(&mut self, seq: u64) -> LiveResult<Value> {
        if !target::desktop_ready() {
            return Err("desktop_locked");
        }
        if !ScreenCaptureAccess::default().preflight() {
            return Err("screen_recording_permission_required");
        }
        let display = CGDisplay::main();
        if display.id != self.display_id {
            return Err("main_display_changed");
        }
        let rect = display.bounds();
        let bounds = [
            rect.origin.x as i32,
            rect.origin.y as i32,
            rect.size.width as i32,
            rect.size.height as i32,
        ];
        let (width, height) = still::bounded_dimensions(bounds[2], bounds[3]);
        let image = still::capture(
            still::Target::Display(display.id),
            width,
            height,
            Duration::from_millis(200),
        )
        .map_err(|err| {
            if err == "capture_timeout" {
                err
            } else {
                "capture_failed"
            }
        })?;
        let rgb = image.rgb().map_err(|_| "capture_failed")?;
        let encode = |quality| rgb.jpeg(quality).map_err(|_| "capture_failed");
        let mut jpeg = encode(still::JPEG_QUALITY)?;
        if jpeg.len() > MAX_JPEG {
            jpeg = encode(55)?;
        }
        if jpeg.len() > MAX_JPEG {
            return Err("capture_failed");
        }
        let change = self.compare(seq, bounds, FrameGrid::from_rgb(&rgb));
        let jpeg = STANDARD.encode(jpeg);
        Ok(json!({
            "seq": seq,
            "display_id": self.display_id,
            "width": rgb.width,
            "height": rgb.height,
            "bounds": bounds,
            "jpeg": jpeg,
            "change": change,
            "age_ms": clock_us().saturating_sub(image.captured_us) / 1000,
        }))
    }

    fn compare(&mut self, seq: u64, bounds: [i32; 4], grid: FrameGrid) -> &'static str {
        match self.previous.replace((seq, bounds, grid)) {
            Some((prior, geometry, previous)) if prior + 1 == seq && geometry == bounds => {
                if previous.layout_changed(&grid) {
                    "changed"
                } else {
                    "similar"
                }
            }
            _ => "unknown",
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compares_consecutive_frames_with_matching_geometry() {
        let mut observation = Observation {
            display_id: 1,
            previous: None,
        };
        let image = |value| {
            FrameGrid::from_rgb(&still::RgbImage {
                width: 1,
                height: 1,
                pixels: vec![value; 3],
            })
        };
        assert_eq!(observation.compare(0, [0, 0, 4, 3], image(0)), "unknown");
        assert_eq!(observation.compare(1, [0, 0, 4, 3], image(0)), "similar");
        assert_eq!(observation.compare(2, [0, 0, 4, 3], image(255)), "changed");
        assert_eq!(observation.compare(4, [0, 0, 4, 3], image(0)), "unknown");
        assert_eq!(observation.compare(5, [0, 0, 3, 4], image(0)), "unknown");
    }
}
