//! An image file in place of a drive, for tests of the whole path without a disc.
#[cfg(test)]
use std::collections::HashMap;
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::PathBuf;
#[cfg(test)]
use std::sync::Mutex;
use std::thread::sleep;
use std::time::Duration;

use ripper_core::SECTOR;
use ripper_core::drive::{Drive, DriveState, FILM, ReadError};
use ripper_core::info::{DiscInfo, Media, Session, Track, TrackKind};

use crate::agent::{Device, Faults};

/// A file `*.films` beside it makes it a Video CD: that is its second track, 2324 bytes a sector. The
/// numbers in a file `*.bad` are sectors of it that cannot be read.
/// The disc is "in the drive" as long as the file exists. Like a real drive it describes the disc once: another file in its
/// place goes unnoticed until the drive is opened again.
pub struct FileDrive {
    path: PathBuf,
    disc: Option<DiscInfo>,
    #[cfg(test)]
    hung: bool,
    #[cfg(test)]
    dead: bool,
    faults: Faults,
}

/// How often a file was opened as a drive, and how many handles it has now and had at most. By path, since tests run side by
/// side.
#[cfg(test)]
pub static HANDLES: Mutex<Option<HashMap<PathBuf, Handles>>> = Mutex::new(None);
#[cfg(test)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Handles {
    pub opened: u32,
    pub now: u32,
    pub most: u32,
    /// How often one was told that it is not needed for a while.
    pub released: u32,
}

#[cfg(test)]
impl Drop for FileDrive {
    fn drop(&mut self) {
        let mut all = HANDLES.lock().unwrap();
        all.get_or_insert_default()
            .entry(self.path.clone())
            .or_default()
            .now -= 1;
    }
}

impl FileDrive {
    pub fn open(path: PathBuf) -> Self {
        #[cfg(test)]
        {
            let mut all = HANDLES.lock().unwrap();
            let handles = all.get_or_insert_default().entry(path.clone()).or_default();
            handles.opened += 1;
            handles.now += 1;
            handles.most = handles.most.max(handles.now);
        }
        Self {
            path,
            disc: None,
            #[cfg(test)]
            hung: false,
            #[cfg(test)]
            dead: false,
            faults: Faults::new(),
        }
    }
}

impl Device for FileDrive {
    fn state(&mut self) -> DriveState {
        // the drive was unplugged and is back: this handle never answers again
        #[cfg(test)]
        {
            self.dead |= std::fs::remove_file(self.path.with_extension("dead")).is_ok();
            if self.dead {
                return DriveState::Error;
            }
        }
        match self.path.metadata() {
            Ok(m) if m.len() >= SECTOR as u64 => DriveState::Ready,
            _ => {
                self.disc = None;
                DriveState::Empty
            }
        }
    }

    fn info(&mut self) -> Result<DiscInfo, ReadError> {
        if let Some(disc) = &self.disc {
            return Ok(disc.clone());
        }
        let bytes = self.path.metadata().map_err(|_| ReadError::NoMedium)?.len();
        let data = bytes / SECTOR as u64;
        let films = self.path.with_extension("films").metadata();
        let films = films.map_or(0, |m| m.len() / FILM as u64);
        let track = |n, lba, sectors, kind| Track {
            n,
            lba,
            sectors,
            kind,
        };
        let kind = match self.path.with_extension("video").exists() {
            true if cfg!(test) => TrackKind::VideoCd,
            _ => TrackKind::Data,
        };
        let mut tracks = vec![track(1, 0, data, kind)];
        if films > 0 {
            tracks.push(track(2, data, films, TrackKind::VideoCd));
        }
        let disc = DiscInfo {
            media: if films > 0 { Media::Cd } else { Media::Dvd },
            sector_bytes: SECTOR as u32,
            sectors: data + films,
            label: None,
            sessions: vec![Session { first_lba: 0 }],
            tracks,
            volume_sha256: None,
            encrypted: false,
            films: false,
        };
        self.disc = Some(disc.clone());
        Ok(disc)
    }

    fn faults(&mut self) -> Faults {
        std::mem::take(&mut self.faults)
    }

    fn release(&mut self) {
        #[cfg(test)]
        if let Some(handles) = HANDLES.lock().unwrap().as_mut() {
            handles.entry(self.path.clone()).or_default().released += 1;
        }
    }
}

impl Drive for FileDrive {
    fn read(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        sleep(Duration::from_millis(2)); // 32 MB/s, about a fast drive
        #[cfg(test)]
        if lba < 64 && self.path.with_extension("scratched").exists() {
            return Err(ReadError::Medium);
        }
        // sector 1000 makes the drive say that its disc changed: at once, or, after a hang, at the next read
        #[cfg(test)]
        {
            let there = (lba..lba + (buf.len() / SECTOR) as u64).contains(&1000);
            let hangs = there && self.path.with_extension("hanging").exists();
            let restless = there && self.path.with_extension("restless").exists();
            if std::mem::take(&mut self.hung) || restless {
                *self.faults.entry("28 sense 6/28/00".into()).or_default() += 1;
                return Err(ReadError::Changed);
            }
            if hangs {
                self.hung = true;
                return Err(ReadError::Medium);
            }
        }
        let mut file = File::open(&self.path).map_err(|_| ReadError::NoMedium)?;
        // like a real drive: zeros for the film
        let data = self.disc.as_ref().map_or(u64::MAX, |d| d.tracks[0].sectors);
        let bytes = data.saturating_mul(SECTOR as u64);
        let at = (lba * SECTOR as u64).min(bytes);
        let (data, film) = buf.split_at_mut((bytes - at).min(buf.len() as u64) as usize);
        film.fill(0);
        file.seek(SeekFrom::Start(at))
            .and_then(|_| file.read_exact(data))
            .map_err(|_| ReadError::Medium)
    }

    fn read_film(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        sleep(Duration::from_millis(2));
        let bytes = self.path.metadata().map_err(|_| ReadError::NoMedium)?.len();
        let first = lba.checked_sub(bytes / SECTOR as u64);
        let first = first.ok_or(ReadError::Medium)?;
        let bad = std::fs::read_to_string(self.path.with_extension("bad")).unwrap_or_default();
        let sectors = first..first + (buf.len() / FILM) as u64;
        let mut bad = bad.split_whitespace().flat_map(str::parse::<u64>);
        if bad.any(|n| sectors.contains(&n)) {
            return Err(ReadError::Medium);
        }
        File::open(self.path.with_extension("films"))
            .and_then(|mut film| {
                film.seek(SeekFrom::Start(first * FILM as u64))?;
                film.read_exact(buf)
            })
            .map_err(|_| ReadError::Medium)
    }

    fn set_slow(&mut self, _slow: bool) {}
}
