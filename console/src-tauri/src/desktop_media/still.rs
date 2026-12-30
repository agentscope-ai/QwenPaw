//! Single-frame ScreenCaptureKit capture shared by both helpers.

use block2::RcBlock;
use core_graphics::image::CGImageRef;
use jpeg_encoder::{ColorType, Encoder, EncodingError};
use objc2::AnyThread;
use objc2_foundation::NSArray;
use objc2_screen_capture_kit::{
    SCContentFilter, SCScreenshotManager, SCShareableContent, SCStreamConfiguration,
};
use std::{sync::mpsc, time::Duration};

pub(crate) const MAX_EDGE: usize = 1600;
pub(crate) const JPEG_QUALITY: u8 = 80;

#[derive(Clone, Copy)]
pub(crate) enum Target {
    Window(u32),
    Panel { parent: u32, child: u32 },
    Display(u32),
}

pub(crate) struct CapturedImage {
    width: usize,
    height: usize,
    stride: usize,
    pixel_size: usize,
    pixels: Vec<u8>,
    pub captured_us: u64,
}

pub(crate) struct RgbImage {
    pub width: usize,
    pub height: usize,
    pub pixels: Vec<u8>,
}

pub(crate) fn bounded_dimensions(width: i32, height: i32) -> (usize, usize) {
    let (width, height) = (width.max(1) as usize, height.max(1) as usize);
    let scale = (MAX_EDGE as f64 / width.max(height) as f64).min(1.0);
    (
        ((width as f64 * scale).round() as usize).max(1),
        ((height as f64 * scale).round() as usize).max(1),
    )
}

pub(crate) fn capture(
    target: Target,
    width: usize,
    height: usize,
    timeout: Duration,
) -> Result<CapturedImage, &'static str> {
    let finish = start_capture(target, width, height, timeout);
    finish()
}

/// Start ScreenCaptureKit now and let the caller do other work before waiting.
pub(crate) fn start_capture(
    target: Target,
    width: usize,
    height: usize,
    timeout: Duration,
) -> impl FnOnce() -> Result<CapturedImage, &'static str> {
    let (sender, receiver) = mpsc::sync_channel(1);
    let window = !matches!(target, Target::Display(_));
    let content_handler = RcBlock::new(
        move |content: *mut SCShareableContent, error: *mut objc2_foundation::NSError| {
            let Some(content) = (unsafe { content.as_ref() }).filter(|_| error.is_null()) else {
                let _ = sender.send(Err("ScreenCaptureKit could not list capture targets."));
                return;
            };
            let config = unsafe { SCStreamConfiguration::init(SCStreamConfiguration::alloc()) };
            let filter = unsafe {
                match target {
                    Target::Window(id) => content
                        .windows()
                        .iter()
                        .find(|w| w.windowID() == id && w.isOnScreen())
                        .map(|w| {
                            SCContentFilter::initWithDesktopIndependentWindow(
                                SCContentFilter::alloc(),
                                &w,
                            )
                        }),
                    // Desktop-independent capture can return the entire window group
                    // scaled into the child buffer. Limit both the window list and
                    // source rectangle, even for a panel extending past the parent.
                    Target::Panel { parent, child } => {
                        let find = |id| {
                            content
                                .windows()
                                .iter()
                                .find(|w| w.windowID() == id && w.isOnScreen())
                        };
                        find(parent).zip(find(child)).and_then(|(root, panel)| {
                            let mut rect = panel.frame();
                            let display = content.displays().iter().find(|d| {
                                let frame = d.frame();
                                let x = rect.origin.x - frame.origin.x;
                                let y = rect.origin.y - frame.origin.y;
                                x >= 0.0
                                    && y >= 0.0
                                    && x + rect.size.width <= frame.size.width
                                    && y + rect.size.height <= frame.size.height
                            })?;
                            rect.origin.x -= display.frame().origin.x;
                            rect.origin.y -= display.frame().origin.y;
                            config.setSourceRect(rect);
                            Some(SCContentFilter::initWithDisplay_includingWindows(
                                SCContentFilter::alloc(),
                                &display,
                                &NSArray::from_retained_slice(&[root, panel]),
                            ))
                        })
                    }
                    Target::Display(id) => content
                        .displays()
                        .iter()
                        .find(|d| d.displayID() == id)
                        .map(|d| {
                            SCContentFilter::initWithDisplay_excludingWindows(
                                SCContentFilter::alloc(),
                                &d,
                                &NSArray::new(),
                            )
                        }),
                }
            };
            let Some(filter) = filter else {
                let _ = sender.send(Err("The capture target is no longer available."));
                return;
            };
            let image_sender = sender.clone();
            let image_handler = RcBlock::new(
                move |image: *mut objc2_core_graphics::CGImage,
                      error: *mut objc2_foundation::NSError| {
                    let _ = image_sender.send(CapturedImage::from_callback(image, error));
                },
            );
            unsafe {
                config.setWidth(width);
                config.setHeight(height);
                config.setShowsCursor(!window);
                SCScreenshotManager::captureImageWithFilter_configuration_completionHandler(
                    &filter,
                    &config,
                    Some(&image_handler),
                );
            }
        },
    );
    unsafe {
        SCShareableContent::getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler(
            window, !window, &content_handler,
        );
    }
    let started = std::time::Instant::now();
    move || {
        receiver
            .recv_timeout(timeout.saturating_sub(started.elapsed()))
            .map_err(|_| "capture_timeout")?
    }
}

impl CapturedImage {
    fn from_callback(
        image: *mut objc2_core_graphics::CGImage,
        error: *mut objc2_foundation::NSError,
    ) -> Result<Self, &'static str> {
        let Some(image) = (unsafe { image.as_ref() }).filter(|_| error.is_null()) else {
            return Err("ScreenCaptureKit returned no image.");
        };
        // The callback owns the image. Copy pixels before it returns.
        let image = unsafe { &*(image as *const _ as *const CGImageRef) };
        Ok(Self {
            width: image.width(),
            height: image.height(),
            stride: image.bytes_per_row(),
            pixel_size: image.bits_per_pixel() / 8,
            captured_us: super::clock_us(),
            pixels: image.data().bytes().to_vec(),
        })
    }

    pub fn rgb(&self) -> Result<RgbImage, &'static str> {
        if self.width == 0
            || self.height == 0
            || self.pixel_size < 3
            || self.width.saturating_mul(self.pixel_size) > self.stride
            || self.height.saturating_mul(self.stride) > self.pixels.len()
        {
            return Err("Captured pixel data was incomplete.");
        }
        let (width, height) = bounded_dimensions(self.width as i32, self.height as i32);
        let mut pixels = Vec::with_capacity(width * height * 3);
        for y in 0..height {
            let row = (y * self.height / height) * self.stride;
            for x in 0..width {
                let at = row + (x * self.width / width) * self.pixel_size;
                pixels.extend_from_slice(&[
                    self.pixels[at + 2],
                    self.pixels[at + 1],
                    self.pixels[at],
                ]);
            }
        }
        Ok(RgbImage {
            width,
            height,
            pixels,
        })
    }
}

impl RgbImage {
    pub fn jpeg(&self, quality: u8) -> Result<Vec<u8>, EncodingError> {
        let mut jpeg = Vec::new();
        Encoder::new(&mut jpeg, quality).encode(
            &self.pixels,
            self.width as u16,
            self.height as u16,
            ColorType::Rgb,
        )?;
        Ok(jpeg)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn limits_capture_and_converts_complete_bgra() {
        assert_eq!(bounded_dimensions(3200, 1600), (1600, 800));
        let mut capture = CapturedImage {
            width: 3200,
            height: 2,
            stride: 12800,
            pixel_size: 4,
            pixels: [1, 2, 3, 255].repeat(6400),
            captured_us: 0,
        };
        let rgb = capture.rgb().unwrap();
        assert_eq!((rgb.width, rgb.height), (1600, 1));
        assert_eq!(&rgb.pixels[..3], &[3, 2, 1]);
        capture.pixels.pop();
        assert!(capture.rgb().is_err());
    }
}
