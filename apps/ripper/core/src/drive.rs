//! The drive as the recovery engine sees it.
pub mod fake;
#[cfg(target_os = "linux")]
mod linux;
#[cfg_attr(not(target_os = "linux"), allow(dead_code))] // until the system has its `Transport`
pub mod mmc;

use std::path::PathBuf;

#[cfg(target_os = "linux")]
pub use linux::{list, open};
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ReadError {
    /// These sectors cannot be read now; others may.
    Medium,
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

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DriveId {
    /// The same after a restart and in another port when the drive has a serial number.
    pub id: String,
    pub model: String,
    pub dev: PathBuf,
}

/// `found` holds each drive and its place in the computer: some USB adapters all have the same serial number.
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
pub(crate) fn distinct(mut found: Vec<(DriveId, String)>) -> Vec<DriveId> {
    let ids: Vec<String> = found.iter().map(|f| f.0.id.clone()).collect();
    for (drive, place) in &mut found {
        if ids.iter().filter(|id| **id == drive.id).count() > 1 {
            drive.id = format!("{}:{place}", drive.id);
        }
    }
    found.into_iter().map(|f| f.0).collect()
}

// shortcut: no drives on other systems, replace when Windows (m38) and macOS (m39) get their `Transport`
#[cfg(not(target_os = "linux"))]
pub fn list(_: &std::path::Path) -> Vec<DriveId> {
    Vec::new()
}

#[cfg(not(target_os = "linux"))]
pub fn open(_: &DriveId) -> std::io::Result<mmc::MmcDrive> {
    Err(std::io::ErrorKind::Unsupported.into())
}
