use std::fs::{File, OpenOptions};
use std::os::fd::AsRawFd;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

use super::event_stream_recorder::show_recording;

pub(super) struct CaptureLease {
    _lock: File,
}

impl CaptureLease {
    pub(super) fn acquire(root: &Path) -> Result<Self, (&'static str, String)> {
        let file = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(false)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW)
            .open(root.join("capture.lock"))
            .map_err(|e| ("staging_failed", e.to_string()))?;
        if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
            return Err(("desktop_busy", "Another recorder owns this capture.".into()));
        }
        show_recording(true);
        Ok(Self { _lock: file })
    }
}

impl Drop for CaptureLease {
    fn drop(&mut self) {
        show_recording(false);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn release_allows_a_second_recorder_to_take_over() {
        let root = tempfile::tempdir().unwrap();
        let first = CaptureLease::acquire(root.path()).unwrap();
        assert!(matches!(
            CaptureLease::acquire(root.path()),
            Err(("desktop_busy", _))
        ));
        drop(first);
        assert!(CaptureLease::acquire(root.path()).is_ok());
    }
}
