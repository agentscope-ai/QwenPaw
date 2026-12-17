//! Timestamped AVCC samples from a single, continuously captured window.

use bytes::Bytes;
use mp4::{AvcConfig, Mp4Config, Mp4Sample, Mp4Writer, TrackConfig};
use std::collections::VecDeque;
use std::ffi::c_void;
use std::io::Cursor;
use std::ptr::NonNull;
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

const MICROS: u32 = 1_000_000;
const FRAME_US: u32 = MICROS / 15;
const CLIP_US: u64 = 4_000_000;
const BUFFER_US: u64 = 6_000_000;
const MAX_BUFFER_BYTES: usize = 4 * 1024 * 1024;
// Match QwenPaw's default per-file inline cap. The formatter enforces its
// configured limit independently.
const MAX_CLIP_BYTES: usize = 2 * 1024 * 1024;

pub(in crate::computer_use_server) type VideoError = (&'static str, String);

#[derive(Clone, Copy, PartialEq, Eq)]
pub(in crate::computer_use_server) struct Source {
    pub window_id: u32,
    pub pid: i32,
    pub bounds: [i32; 4],
}

pub(in crate::computer_use_server) struct Clip {
    pub mp4: Vec<u8>,
    pub width: u32,
    pub height: u32,
    pub duration_ms: u64,
}

pub(in crate::computer_use_server) struct WindowVideo {
    pub source: Source,
    handle: Option<NonNull<c_void>>,
    shared: Arc<Shared>,
}

#[derive(Default)]
struct Shared {
    buffer: Mutex<VideoBuffer>,
    changed: Condvar,
}

impl WindowVideo {
    pub fn start(
        source: Source,
        width: u32,
        height: u32,
        budget: Duration,
    ) -> Result<Self, VideoError> {
        let shared = Arc::new(Shared::default());
        // The bridge retains the stream and drains its callbacks before stop
        // returns. The shared buffer outlives the handle, including during Drop.
        let handle = unsafe {
            qp_video_start(
                source.window_id,
                source.pid,
                width,
                height,
                budget.as_secs_f64(),
                on_sample,
                Arc::as_ptr(&shared).cast(),
            )
        };
        let handle = NonNull::new(handle).ok_or_else(|| {
            unavailable("Could not start ScreenCaptureKit for the selected window.")
        })?;
        Ok(Self {
            source,
            handle: Some(handle),
            shared,
        })
    }

    pub fn recent(&self, budget: Duration) -> Result<Clip, VideoError> {
        let buffer = self.shared.buffer.lock().unwrap();
        let (buffer, _) = self
            .shared
            .changed
            .wait_timeout_while(buffer, budget, |buffer| buffer.clip_start().is_none())
            .unwrap();
        let snapshot = buffer.snapshot().ok_or_else(|| {
            unavailable(
                "A fresh four-second window video is unavailable. Observe the window again.",
            )
        })?;
        drop(buffer);
        let width = u32::from(snapshot.config.width);
        let height = u32::from(snapshot.config.height);
        let duration_ms = snapshot.duration_us() / 1000;
        Ok(Clip {
            mp4: snapshot.encode()?,
            width,
            height,
            duration_ms,
        })
    }
}

impl Drop for WindowVideo {
    fn drop(&mut self) {
        if let Some(handle) = self.handle {
            unsafe { qp_video_stop(handle.as_ptr()) };
        }
    }
}

#[derive(Clone)]
struct Sample {
    timestamp: u64,
    is_sync: bool,
    bytes: Bytes,
}

#[derive(Default)]
struct VideoBuffer {
    config: Option<AvcConfig>,
    samples: VecDeque<Sample>,
    bytes: usize,
    received_at: Option<Instant>,
}

impl VideoBuffer {
    fn push(&mut self, config: AvcConfig, sample: Sample) {
        let changed = self.config.as_ref() != Some(&config);
        if changed {
            *self = Self::default();
            self.config = Some(config);
        }
        if self
            .samples
            .back()
            .is_some_and(|last| sample.timestamp <= last.timestamp)
            || (self.samples.is_empty() && !sample.is_sync)
        {
            return;
        }
        let timestamp = sample.timestamp;
        self.bytes += sample.bytes.len();
        self.samples.push_back(sample);
        while let Some(first) = self.samples.front() {
            if first.is_sync
                && self.bytes <= MAX_BUFFER_BYTES
                && timestamp - first.timestamp <= BUFFER_US
            {
                break;
            }
            self.bytes -= self.samples.pop_front().unwrap().bytes.len();
        }
        self.received_at = Some(Instant::now());
    }

    fn clip_start(&self) -> Option<usize> {
        if self.received_at?.elapsed() > Duration::from_millis(500) {
            return None;
        }
        let end = self.samples.back()?.timestamp + u64::from(FRAME_US);
        let cutoff = end.checked_sub(CLIP_US)?;
        self.samples
            .iter()
            .rposition(|sample| sample.is_sync && sample.timestamp <= cutoff)
    }

    fn snapshot(&self) -> Option<Snapshot> {
        let start = self.clip_start()?;
        Some(Snapshot {
            config: self.config.clone()?,
            samples: self.samples.iter().skip(start).cloned().collect(),
        })
    }
}

struct Snapshot {
    config: AvcConfig,
    samples: Vec<Sample>,
}

impl Snapshot {
    fn duration_us(&self) -> u64 {
        self.samples.last().unwrap().timestamp - self.samples[0].timestamp + u64::from(FRAME_US)
    }

    fn encode(self) -> Result<Vec<u8>, VideoError> {
        let config = Mp4Config {
            major_brand: "isom".parse().unwrap(),
            minor_version: 512,
            compatible_brands: vec!["isom".parse().unwrap(), "avc1".parse().unwrap()],
            timescale: MICROS,
        };
        let mut writer =
            Mp4Writer::write_start(Cursor::new(Vec::new()), &config).map_err(mux_error)?;
        writer
            .add_track(&TrackConfig {
                timescale: MICROS,
                ..self.config.into()
            })
            .map_err(mux_error)?;
        let origin = self.samples[0].timestamp;
        for (index, sample) in self.samples.iter().enumerate() {
            let duration = self
                .samples
                .get(index + 1)
                .map_or(FRAME_US, |next| (next.timestamp - sample.timestamp) as u32);
            writer
                .write_sample(
                    1,
                    &Mp4Sample {
                        start_time: sample.timestamp - origin,
                        duration,
                        rendering_offset: 0,
                        is_sync: sample.is_sync,
                        bytes: sample.bytes.clone(),
                    },
                )
                .map_err(mux_error)?;
        }
        writer.write_end().map_err(mux_error)?;
        let mp4 = writer.into_writer().into_inner();
        if mp4.len() > MAX_CLIP_BYTES {
            return Err(unavailable(
                "The window video exceeds the inline media limit.",
            ));
        }
        Ok(mp4)
    }
}

fn unavailable(message: &str) -> VideoError {
    ("video_unavailable", message.to_owned())
}

fn mux_error(error: mp4::Error) -> VideoError {
    (
        "video_unavailable",
        format!("Could not package the window video: {error}"),
    )
}

type SampleCallback = unsafe extern "C" fn(
    *const c_void,
    *const u8,
    usize,
    u64,
    bool,
    u32,
    u32,
    *const u8,
    usize,
    *const u8,
    usize,
);

#[link(name = "pawlive_video", kind = "static")]
#[link(name = "Foundation", kind = "framework")]
#[link(name = "ScreenCaptureKit", kind = "framework")]
#[link(name = "CoreMedia", kind = "framework")]
#[link(name = "CoreVideo", kind = "framework")]
#[link(name = "VideoToolbox", kind = "framework")]
extern "C" {
    fn qp_video_start(
        window_id: u32,
        pid: i32,
        width: u32,
        height: u32,
        timeout: f64,
        callback: SampleCallback,
        context: *const c_void,
    ) -> *mut c_void;
    fn qp_video_stop(handle: *mut c_void);
}

// ScreenCaptureKit owns this memory for the duration of the callback.
unsafe extern "C" fn on_sample(
    context: *const c_void,
    data: *const u8,
    size: usize,
    timestamp: u64,
    sync: bool,
    width: u32,
    height: u32,
    sps: *const u8,
    sps_len: usize,
    pps: *const u8,
    pps_len: usize,
) {
    let shared = &*context.cast::<Shared>();
    let Ok(mut buffer) = shared.buffer.lock() else {
        return;
    };
    if data.is_null() {
        *buffer = VideoBuffer::default();
    } else if size <= MAX_BUFFER_BYTES && !sps.is_null() && !pps.is_null() {
        let config = AvcConfig {
            width: width as u16,
            height: height as u16,
            seq_param_set: std::slice::from_raw_parts(sps, sps_len).to_vec(),
            pic_param_set: std::slice::from_raw_parts(pps, pps_len).to_vec(),
        };
        buffer.push(
            config,
            Sample {
                timestamp,
                is_sync: sync,
                bytes: Bytes::copy_from_slice(std::slice::from_raw_parts(data, size)),
            },
        );
    }
    shared.changed.notify_all();
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn video_clip_replays_and_releases() {
        let fixture = include_bytes!("../../../../../tests/fixtures/pawlive/order-1.mp4");
        let mut input =
            mp4::Mp4Reader::read_header(Cursor::new(fixture), fixture.len() as u64).unwrap();
        let track = &input.tracks()[&1];
        let config = AvcConfig {
            width: track.width(),
            height: track.height(),
            seq_param_set: track.sequence_parameter_set().unwrap().to_vec(),
            pic_param_set: track.picture_parameter_set().unwrap().to_vec(),
        };
        let mut buffer = VideoBuffer::default();
        for i in 0..135 {
            let sample = input.read_sample(1, i % 60 + 1).unwrap().unwrap();
            buffer.push(
                config.clone(),
                Sample {
                    timestamp: u64::from(i) * u64::from(FRAME_US),
                    is_sync: sample.is_sync,
                    bytes: sample.bytes,
                },
            );
        }
        let mp4 = buffer.snapshot().unwrap().encode().unwrap();
        let mut output = mp4::Mp4Reader::read_header(Cursor::new(&mp4), mp4.len() as u64).unwrap();
        let first = output.read_sample(1, 1).unwrap().unwrap();
        assert!(first.is_sync);
        assert_eq!(first.start_time, 0);
        assert_eq!(
            (output.tracks()[&1].width(), output.tracks()[&1].height()),
            (960, 540)
        );
        assert!((4_000..=5_000).contains(&(output.tracks()[&1].duration().as_millis())));

        let shared = Arc::new(Shared::default());
        let released = Arc::downgrade(&shared);
        let mut state = super::super::super::state::ServerState::default();
        state.video = Some(WindowVideo {
            source: Source {
                window_id: 1,
                pid: 2,
                bounds: [0, 0, 960, 540],
            },
            handle: None,
            shared,
        });
        state.clear_turn();
        assert!(released.upgrade().is_none());
    }
}
