//! The drive as the recovery engine sees it.
pub mod fake;
#[cfg(target_os = "linux")]
mod linux;
pub mod mmc;
#[cfg(windows)]
mod windows;

use std::path::PathBuf;

#[cfg(target_os = "linux")]
pub use linux::{list, open};
use serde::{Deserialize, Serialize};
#[cfg(windows)]
pub use windows::{list, open};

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

/// Bytes of a film sector (Mode 2 Form 2) without sync, headers and check sum.
pub const FILM: usize = 2324;

pub trait Drive {
    /// Fills `buf` (whole sectors) from `lba` on, or fails as a whole.
    fn read(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError>;
    /// The same for sectors of a Video CD track, `FILM` bytes each. Nothing on the disc corrects them: read is not free of errors.
    /// `Form2` from here on means that this drive cannot read any of them.
    fn read_film(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError>;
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

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DriveId {
    /// The same after a restart and in another port when the drive has a serial number.
    pub id: String,
    pub model: String,
    pub dev: PathBuf,
}

/// `found` holds each drive and its place in the computer: some USB adapters all have the same serial number.
pub(crate) fn distinct(mut found: Vec<(DriveId, String)>) -> Vec<DriveId> {
    let ids: Vec<String> = found.iter().map(|f| f.0.id.clone()).collect();
    for (drive, place) in &mut found {
        if ids.iter().filter(|id| **id == drive.id).count() > 1 {
            drive.id = format!("{}:{place}", drive.id);
        }
    }
    found.into_iter().map(|f| f.0).collect()
}
