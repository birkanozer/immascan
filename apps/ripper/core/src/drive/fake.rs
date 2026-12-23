//! A disc in memory with faults, for tests here and in the agent.
use std::collections::HashMap;
use std::ops::Range;

use super::{Drive, ReadError};
use crate::SECTOR;

#[derive(Default)]
pub struct FakeDrive {
    pub data: Vec<u8>,
    /// Sectors that never read.
    pub bad: Vec<Range<u64>>,
    /// Sectors that fail this many times, then read.
    pub flaky: HashMap<u64, u32>,
    /// The disc is gone for good once a read touches this sector.
    pub eject_at: Option<u64>,
    pub ejected: bool,
    /// Every read as `(lba, count)`.
    pub reads: Vec<(u64, u64)>,
    pub slow: bool,
}

impl Drive for FakeDrive {
    fn read(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        let count = (buf.len() / SECTOR) as u64;
        let range = lba..lba + count;
        self.reads.push((lba, count));
        self.ejected |= self.eject_at.is_some_and(|at| range.contains(&at));
        if self.ejected {
            return Err(ReadError::NoMedium);
        }
        if self
            .bad
            .iter()
            .any(|b| b.start < range.end && range.start < b.end)
        {
            return Err(ReadError::Medium);
        }
        let flaky = self
            .flaky
            .iter_mut()
            .find(|(s, n)| range.contains(s) && **n > 0);
        if let Some((_, fails)) = flaky {
            *fails -= 1;
            return Err(ReadError::Medium);
        }
        let start = lba as usize * SECTOR;
        let data = self.data.get(start..start + buf.len());
        buf.copy_from_slice(data.ok_or(ReadError::Medium)?);
        Ok(())
    }

    fn set_slow(&mut self, slow: bool) {
        self.slow = slow;
    }
}
