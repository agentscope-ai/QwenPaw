//! Safe ownership of the recording callbacks linked into the macOS app.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use serde_json::Value;
use tokio::sync::mpsc;

#[derive(Debug)]
pub(super) struct NativeInputEvent {
    pub(super) seq: u64,
    pub(super) event_type: u32,
    pub(super) monotonic_ns: u64,
    pub(super) source_pid: i64,
    pub(super) x: f64,
    pub(super) y: f64,
    pub(super) scroll_x: f64,
    pub(super) scroll_y: f64,
    pub(super) flags: u64,
    pub(super) key_code: u16,
    pub(super) button: i64,
    pub(super) click_count: i64,
    pub(super) foreground_pid: i64,
    pub(super) application_generation: u64,
}

struct CallbackContext {
    sender: mpsc::Sender<NativeInputEvent>,
    next_seq: Arc<AtomicU64>,
    host_pid: i64,
}

pub(super) struct NativeInputSource {
    #[cfg(all(target_os = "macos", not(test)))]
    raw: *mut std::ffi::c_void,
    callback: Box<CallbackContext>,
    active: bool,
}

pub(super) type EmergencyStopCallback = unsafe extern "C" fn();

// Calls are serialized by EventStreamRecorder. Swift locks its callback fields
// and mutates only thread-safe CFRunLoop source state across the ABI.
unsafe impl Send for NativeInputSource {}

impl NativeInputSource {
    pub(super) fn create(
        sender: mpsc::Sender<NativeInputEvent>,
        next_seq: Arc<AtomicU64>,
    ) -> Result<Self, &'static str> {
        #[cfg(all(target_os = "macos", not(test)))]
        {
            let raw = unsafe { platform::create() };
            if raw.is_null() {
                return Err("native_source_create_failed");
            }
            Ok(Self {
                raw,
                callback: Box::new(CallbackContext {
                    sender,
                    next_seq,
                    host_pid: i64::from(std::process::id()),
                }),
                active: false,
            })
        }
        #[cfg(any(not(target_os = "macos"), test))]
        {
            let _ = (sender, next_seq);
            Err("native_runtime_unavailable")
        }
    }

    pub(super) fn start(&mut self) -> Result<(), &'static str> {
        if self.active {
            return Err("recording_already_active");
        }
        #[cfg(all(target_os = "macos", not(test)))]
        {
            let context = self.callback.as_mut() as *mut CallbackContext;
            let status =
                unsafe { platform::start(self.raw, Some(native_input_callback), context.cast()) };
            if status != 0 {
                return Err(match status {
                    13 => "input_monitoring_denied",
                    16 => "recording_already_active",
                    _ => "native_source_start_failed",
                });
            }
            self.active = true;
            Ok(())
        }
        #[cfg(any(not(target_os = "macos"), test))]
        Err("native_runtime_unavailable")
    }

    pub(super) fn stop(&mut self) -> Result<(), &'static str> {
        if !self.active {
            return Ok(());
        }
        #[cfg(all(target_os = "macos", not(test)))]
        {
            let status = unsafe { platform::stop(self.raw) };
            if status != 0 {
                return Err("native_source_stop_failed");
            }
            self.active = false;
            Ok(())
        }
        #[cfg(any(not(target_os = "macos"), test))]
        Err("native_runtime_unavailable")
    }
}

impl Drop for NativeInputSource {
    fn drop(&mut self) {
        #[cfg(all(target_os = "macos", not(test)))]
        {
            if self.active {
                unsafe {
                    platform::stop(self.raw);
                }
            }
            unsafe {
                platform::destroy(self.raw);
            }
        }
    }
}

unsafe extern "C" fn native_input_callback(
    context: *mut std::ffi::c_void,
    event_type: u32,
    monotonic_ns: u64,
    source_pid: i64,
    x: f64,
    y: f64,
    scroll_x: f64,
    scroll_y: f64,
    flags: u64,
    key_code: u16,
    button: i64,
    click_count: i64,
    foreground_pid: i64,
    application_generation: u64,
) {
    if context.is_null() {
        return;
    }
    let context = unsafe { &*(context.cast::<CallbackContext>()) };
    if source_pid == context.host_pid {
        return;
    }
    let seq = context.next_seq.fetch_add(1, Ordering::Relaxed);
    let event = NativeInputEvent {
        seq,
        event_type,
        monotonic_ns,
        source_pid,
        x,
        y,
        scroll_x,
        scroll_y,
        flags,
        key_code,
        button,
        click_count,
        foreground_pid,
        application_generation,
    };
    // The callback never waits for backpressure. Sequence allocation happens
    // before try_send, so the worker can report every lost range explicitly.
    let _ = context.sender.try_send(event);
}

#[cfg(all(target_os = "macos", not(test)))]
mod platform {
    use serde_json::Value;
    use std::ffi::{c_char, c_void, CStr};

    type EventCallback = unsafe extern "C" fn(
        *mut c_void,
        u32,
        u64,
        i64,
        f64,
        f64,
        f64,
        f64,
        u64,
        u16,
        i64,
        i64,
        i64,
        u64,
    );

    extern "C" {
        #[link_name = "qwenpaw_record_replay_input_source_create"]
        pub(super) fn create() -> *mut c_void;
        #[link_name = "qwenpaw_record_replay_input_source_start"]
        pub(super) fn start(
            raw: *mut c_void,
            callback: Option<EventCallback>,
            context: *mut c_void,
        ) -> i32;
        #[link_name = "qwenpaw_record_replay_input_source_stop"]
        pub(super) fn stop(raw: *mut c_void) -> i32;
        #[link_name = "qwenpaw_record_replay_input_source_destroy"]
        pub(super) fn destroy(raw: *mut c_void);
        #[link_name = "qwenpaw_record_replay_event_enrich_json"]
        fn enrich(
            kind: u32,
            timestamp: u64,
            x: f64,
            y: f64,
            pid: i64,
            generation: u64,
        ) -> *mut c_char;
        #[link_name = "qwenpaw_record_replay_string_free"]
        fn string_free(value: *mut c_char);
        #[link_name = "qwenpaw_record_replay_indicator_set"]
        pub(super) fn indicator_set(activity: u32, stop: Option<super::EmergencyStopCallback>);
        #[link_name = "qwenpaw_record_replay_capture_guard"]
        pub(super) fn capture_guard(generation: *mut u64) -> u32;
        #[link_name = "qwenpaw_record_replay_input_monitoring_preflight"]
        pub(super) fn input_granted() -> bool;
        #[link_name = "qwenpaw_record_replay_accessibility_preflight"]
        pub(super) fn access_granted() -> bool;
        #[link_name = "qwenpaw_record_replay_input_monitoring_request"]
        pub(super) fn input_request() -> bool;
        #[link_name = "qwenpaw_record_replay_accessibility_request"]
        pub(super) fn access_request() -> bool;
    }
    pub(super) fn enrich_event(event: &super::NativeInputEvent) -> Result<Value, &'static str> {
        let raw = unsafe {
            enrich(
                event.event_type,
                event.monotonic_ns,
                event.x,
                event.y,
                event.foreground_pid,
                event.application_generation,
            )
        };
        if raw.is_null() {
            return Err("native_enrichment_failed");
        }
        let parsed = unsafe { CStr::from_ptr(raw) }
            .to_str()
            .map_err(|_| "native_enrichment_invalid_utf8")
            .and_then(|value| {
                serde_json::from_str(value).map_err(|_| "native_enrichment_invalid_json")
            });
        unsafe {
            string_free(raw);
        }
        parsed
    }
}

pub(super) fn capture_guard() -> Result<u64, &'static str> {
    #[cfg(all(target_os = "macos", not(test)))]
    {
        let mut generation = 0;
        match unsafe { platform::capture_guard(&mut generation) } {
            0 => Ok(generation),
            1 => Err("recording_screen_locked"),
            2 => Err("recording_secure_input"),
            3 => Err("recording_session_inactive"),
            5 => Err("recording_permission_revoked"),
            _ => Err("recording_environment_unavailable"),
        }
    }
    #[cfg(any(not(target_os = "macos"), test))]
    Err("native_runtime_unavailable")
}

#[cfg(all(target_os = "macos", not(test)))]
pub(super) fn set_activity_indicator(activity: u32, emergency_stop: Option<EmergencyStopCallback>) {
    {
        unsafe {
            platform::indicator_set(activity, emergency_stop);
        }
    }
}

#[cfg(any(not(target_os = "macos"), test))]
pub(super) fn set_activity_indicator(
    _activity: u32,
    _emergency_stop: Option<EmergencyStopCallback>,
) {
}

#[cfg(all(target_os = "macos", not(test)))]
pub(super) fn load() -> Result<(), String> {
    Ok(())
}

#[cfg(any(not(target_os = "macos"), test))]
pub(super) fn load() -> Result<(), String> {
    Err("native desktop runtime is not available on this platform".to_owned())
}

#[cfg(all(target_os = "macos", not(test)))]
pub(super) fn enrich_event(event: &NativeInputEvent) -> Result<Value, &'static str> {
    platform::enrich_event(event)
}

#[cfg(any(not(target_os = "macos"), test))]
pub(super) fn enrich_event(_event: &NativeInputEvent) -> Result<Value, &'static str> {
    Err("native_runtime_unavailable")
}

#[cfg(all(target_os = "macos", not(test)))]
pub(super) fn permissions(request: bool) -> (bool, bool) {
    unsafe {
        if request {
            if !platform::input_granted() {
                platform::input_request();
            }
            if !platform::access_granted() {
                platform::access_request();
            }
        }
        (platform::input_granted(), platform::access_granted())
    }
}

#[cfg(any(not(target_os = "macos"), test))]
pub(super) fn permissions(_request: bool) -> (bool, bool) {
    (false, false)
}
