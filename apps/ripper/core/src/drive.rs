//! The drive as the recovery engine sees it.
pub mod fake;
#[cfg(target_os = "linux")]
pub mod linux;

use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ReadError {
    /// These sectors cannot be read now; others may.
    Medium,
    /// These sectors are Mode 2 Form 2 with content: they read, but a sector of the image cannot hold them. Those before `lba`
    /// are in the buffer, those behind were not tried.
    Form2 {
        lba: u64,
        count: u64,
    },
    NoMedium,
    /// The disc was changed since the last command.
    Changed,
    /// The drive itself is gone or broken.
    Device(String),
}

pub trait Drive {
    /// Fills `buf` (whole sectors) from `lba` on, or fails as a whole.
    fn read(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError>;
    /// Slow reading recovers more; a drive that cannot change its speed ignores it.
    fn set_slow(&mut self, slow: bool);
}

/// `state` of a drive in the agent API.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DriveState {
    Empty,
    Loading,
    Ready,
    Reading,
    Encrypted,
    Unsupported,
    Error,
}
