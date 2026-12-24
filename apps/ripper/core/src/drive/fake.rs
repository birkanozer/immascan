//! A disc in memory with faults, for tests here and in the agent.
use std::collections::HashMap;
use std::ops::Range;

use super::{Drive, FILM, ReadError};
use crate::SECTOR;

#[derive(Default)]
pub struct FakeDrive {
    pub data: Vec<u8>,
    /// What `read_film` gives, `FILM` bytes for each sector of the disc.
    pub films: Vec<u8>,
    /// Sectors that never read.
    pub bad: Vec<Range<u64>>,
    /// Sectors that read, but do not fit into the image.
    pub form2: Vec<Range<u64>>,
    /// Sectors that fail this many times, then read.
    pub flaky: HashMap<u64, u32>,
    /// The disc is gone for good once a read touches this sector.
    pub eject_at: Option<u64>,
    pub ejected: bool,
    /// Every read as `(lba, count)`.
    pub reads: Vec<(u64, u64)>,
    pub film_reads: Vec<(u64, u64)>,
    pub slow: bool,
}

impl FakeDrive {
    /// The faults both kinds of read meet.
    fn touch(&mut self, range: &Range<u64>) -> Result<(), ReadError> {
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
        Ok(())
    }

    fn present(&mut self, range: &Range<u64>) -> Result<(), ReadError> {
        self.ejected |= self.eject_at.is_some_and(|at| range.contains(&at));
        if self.ejected {
            return Err(ReadError::NoMedium);
        }
        Ok(())
    }
}

impl Drive for FakeDrive {
    fn read(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        let count = (buf.len() / SECTOR) as u64;
        let mut range = lba..lba + count;
        self.reads.push((lba, count));
        self.present(&range)?;
        let form2 = self
            .form2
            .iter()
            .filter(|f| f.start < range.end && range.start < f.end)
            .min_by_key(|f| f.start)
            .map(|f| f.start.max(range.start)..f.end.min(range.end));
        if let Some(f) = &form2 {
            range.end = f.start;
        }
        self.touch(&range)?;
        let start = lba as usize * SECTOR;
        let buf = &mut buf[..(range.end - lba) as usize * SECTOR];
        let data = self.data.get(start..start + buf.len());
        buf.copy_from_slice(data.ok_or(ReadError::Medium)?);
        form2.map_or(Ok(()), |f| {
            Err(ReadError::Form2 {
                lba: f.start,
                count: f.end - f.start,
            })
        })
    }

    fn read_film(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        let range = lba..lba + (buf.len() / FILM) as u64;
        self.film_reads.push((lba, range.end - lba));
        self.present(&range)?;
        self.touch(&range)?;
        let start = lba as usize * FILM;
        let data = self.films.get(start..start + buf.len());
        buf.copy_from_slice(data.ok_or(ReadError::Medium)?);
        Ok(())
    }

    fn set_slow(&mut self, slow: bool) {
        self.slow = slow;
    }
}
