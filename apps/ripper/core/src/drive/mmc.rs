//! Optical drives as the MMC standard describes them, the same on every system. Every command goes to the drive itself: the
//! system's own reads would add read-ahead and retries that take minutes on damaged discs. Each system adds only its way
//! to send a command (`Transport`).
use std::collections::BTreeMap;
use std::fmt;
use std::io;
use std::ops::Range;
use std::thread::sleep;
use std::time::Duration;

use super::{Drive, DriveState, FILM, ReadError};
use crate::SECTOR;
use crate::info::{self, DiscInfo, Layout, Media, TrackInformation, TrackKind, spread};

pub(crate) const TIMEOUT_MS: u32 = 60_000;
/// Between two questions to a drive that is spinning up.
const WAIT: Duration = Duration::from_millis(if cfg!(test) { 1 } else { 1000 });

/// A sector with sync, address, headers and check sum.
const RAW: usize = 2352;
/// Film reads without a film sector in the answer (refused, lost, something else) before the first one with it. Then a look at
/// all films decides.
const FILM_MISSES: u32 = 8;

/// A system's way to a drive.
pub(crate) trait Transport: Send {
    /// Sends a command, puts the answer in the buffer and returns its length.
    fn send(&mut self, cdb: &[u8], buf: &mut [u8]) -> Result<usize, Fault>;
    /// See `MmcDrive::release`; the next command opens the drive again.
    fn release(&mut self) {}
}

impl<F: FnMut(&[u8], &mut [u8]) -> Result<usize, Fault> + Send> Transport for F {
    fn send(&mut self, cdb: &[u8], buf: &mut [u8]) -> Result<usize, Fault> {
        self(cdb, buf)
    }
}

pub struct MmcDrive {
    transport: Box<dyn Transport>,
    /// The description of the disc in the drive, forgotten when the drive reports another one or none.
    disc: Option<Result<DiscInfo, ReadError>>,
    /// The description that was forgotten last: the drive may announce the same disc again.
    last: Option<DiscInfo>,
    /// Commands in a row that got no answer from the drive.
    lost: u32,
    /// Sectors per READ: some USB adapters take less than others.
    largest: usize,
    /// The largest READ that worked.
    proven: usize,
    /// A sector that stands for data the drive could not locate: never reads, so that the disc does not count as whole.
    unlocated: Option<u64>,
    /// The drive announced another disc.
    news: bool,
    /// READ CDs in a row without an answer, and one more until the first answer. At two it is not sent any more: an adapter
    /// that hangs on it costs a minute each time.
    read_cd_lost: u32,
    /// `largest` and `proven` for films: the sectors are longer.
    film_largest: usize,
    film_proven: usize,
    films: Films,
    /// Failed commands by operation code and reason, and how often: to see what a real drive says about real damage.
    pub faults: BTreeMap<String, u32>,
}

/// Whether this drive can read films. The answer holds for all films, as long as the drive is open.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Films {
    /// Reads in vain.
    Unknown(u32),
    /// It has read a film sector: from here on a failure is a bad spot.
    Read,
    Cannot,
}

/// What came of a command that reads sectors.
enum Sent {
    Whole,
    /// Too many sectors for the adapter.
    TooLarge,
    /// Fewer bytes than asked for.
    Short,
    Failed(Fault),
}

/// What a sector is that a data read refuses.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Form {
    /// Mode 2 Form 2 without content: 2048 zeros say all there is.
    Empty,
    /// Mode 2 Form 2: 2324 bytes, more than a sector of the image holds.
    Content,
    Other,
}

#[derive(Debug)]
pub(crate) enum Fault {
    /// The drive's own answer: sense key, additional code and qualifier.
    Sense(u8, u8, u8),
    /// No answer: timeout, reset, unplugged.
    Lost(String),
    /// The system refused the call, perhaps for its length.
    Size(io::Error),
    /// The system refused the call.
    Os(io::Error),
}

impl fmt::Display for Fault {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        match self {
            Fault::Sense(key, asc, ascq) => write!(f, "sense {key:x}/{asc:02x}/{ascq:02x}"),
            Fault::Lost(e) => f.write_str(e),
            Fault::Size(e) | Fault::Os(e) => e.fmt(f),
        }
    }
}

impl MmcDrive {
    pub(crate) fn new(transport: impl Transport + 'static) -> Self {
        MmcDrive {
            transport: Box::new(transport),
            disc: None,
            last: None,
            lost: 0,
            largest: 32,
            proven: 0,
            unlocated: None,
            news: false,
            read_cd_lost: 1,
            film_largest: 26, // 61 KB: many USB adapters end at 64
            film_proven: 0,
            films: Films::Unknown(0),
            faults: BTreeMap::new(),
        }
    }

    /// Nothing to ask for a while: where an open drive is in the way of other programs, it is closed until the next command.
    /// What is known of the disc stays.
    pub fn release(&mut self) {
        self.transport.release();
    }

    /// The disc's description. Reads it after a disc change, which takes seconds, on a damaged disc minutes;
    /// `Changed` while the drive is still loading.
    pub fn info(&mut self) -> Result<DiscInfo, ReadError> {
        match self.ready() {
            DriveState::Ready => {}
            DriveState::Empty => return Err(ReadError::NoMedium),
            DriveState::Loading => return Err(ReadError::Changed),
            DriveState::Unsupported => return Err(ReadError::Medium),
            _ => return Err(ReadError::Device("drive not ready".into())),
        }
        if self.disc.is_none() {
            self.news = false;
            self.last = None;
            let disc = self.describe();
            if self.news {
                return Err(ReadError::Changed); // it may be a mix of two discs
            }
            if matches!(disc, Ok(_) | Err(ReadError::Medium)) {
                self.disc = Some(disc);
            } else {
                return disc;
            }
        }
        self.disc.clone().unwrap_or(Err(ReadError::Changed))
    }

    /// Cheap enough for every poll, except the first call after a disc change (see `info`). Never `Reading`: only the
    /// caller knows that.
    pub fn state(&mut self) -> DriveState {
        match self.info() {
            Ok(info) if info.encrypted => DriveState::Encrypted,
            Ok(info) if info.tracks.iter().any(|t| t.kind == TrackKind::Data) => DriveState::Ready,
            // audio only, blank, Blu-ray, or no readable table of contents
            Ok(_) | Err(ReadError::Medium | ReadError::Form2 { .. }) => DriveState::Unsupported,
            Err(ReadError::NoMedium) => DriveState::Empty,
            Err(ReadError::Changed) => DriveState::Loading,
            Err(ReadError::Device(_)) => DriveState::Error,
        }
    }

    /// TEST UNIT READY.
    fn ready(&mut self) -> DriveState {
        for _ in 0..8 {
            return match self.command(&[0; 6], &mut []) {
                Ok(_) => DriveState::Ready,
                Err(Fault::Sense(6, ..)) => continue, // news since the last command, told once
                Err(Fault::Sense(2, 0x3A, _)) => {
                    self.forget();
                    DriveState::Empty
                }
                Err(Fault::Sense(2, 0x04, _)) => {
                    self.forget();
                    DriveState::Loading
                }
                Err(Fault::Sense(2, 0x30, _)) => DriveState::Unsupported,
                Err(_) => DriveState::Error,
            };
        }
        DriveState::Loading
    }

    fn describe(&mut self) -> Result<DiscInfo, ReadError> {
        let mut a = [0; 2048];
        // GET CONFIGURATION, header only: the current profile
        let profile = match self.command(&[0x46, 0, 0, 0, 0, 0, 0, 0, 8, 0], &mut a[..8]) {
            Ok(8) => u16::from_be_bytes([a[6], a[7]]),
            _ => 0,
        };
        let capacity = self.capacity();
        let media = match profile {
            0x08..=0x0A => Media::Cd,
            0x10..=0x2B => Media::Dvd,
            // an old drive: no CD holds this much
            0 if capacity.as_ref().is_ok_and(|n| *n > 500_000) => Media::Dvd,
            0 => Media::Cd,
            _ => return Err(ReadError::Medium), // Blu-ray, HD DVD
        };
        // READ DISC INFORMATION; drives that only read may not have it
        let cdb = [0x51, 0, 0, 0, 0, 0, 0, 0, 34, 0];
        let written = match self.command(&cdb, &mut a[..34]) {
            Ok(n) => info::parse_disc_information(&a[..n]),
            Err(_) => None,
        };
        if written.is_some_and(|w| w.blank) {
            return Err(ReadError::Medium);
        }
        let open = written.is_some_and(|w| w.open);
        let mut layout = match media {
            Media::Cd => match self.cd_layout() {
                Err(ReadError::Medium) if open => Layout::empty(), // no session is closed
                layout => layout?,
            },
            Media::Dvd => Layout::empty(),
        };
        // A CD's table of contents lists closed sessions only, a DVD's no sessions at all.
        let mut missing = false;
        if let Some(w) = written.filter(|w| w.open || media == Media::Dvd && w.sessions > 1) {
            let first = layout.tracks.last().map_or(1, |t| u16::from(t.n) + 1);
            let tracks = self.tracks(first, w.last_track, media);
            match tracks.and_then(|tracks| layout.with(&tracks)) {
                Some(all) => layout = all,
                None => missing = open && !w.last_session_empty,
            }
        }
        if layout.tracks.is_empty() {
            layout = match media {
                Media::Cd => return Err(ReadError::Medium),
                Media::Dvd => Layout::plain(capacity?),
            };
        }
        self.unlocated = missing.then_some(layout.sectors);
        if let (true, Some(last)) = (missing, layout.tracks.last_mut()) {
            last.sectors += 1;
            layout.sectors += 1;
        }
        if media == Media::Cd && layout.tracks.len() > 1 {
            // INFO.VCD / INFO.SVD have a fixed place
            match self.sector(150)? {
                Some(sector) => info::mark_video_cd(&mut layout, &sector),
                None => self.find_films(&mut layout)?,
            }
        }
        // READ DISC STRUCTURE, copyright: 1 is CSS
        let cdb = [0xAD, 0, 0, 0, 0, 0, 0, 1, 0, 8, 0, 0];
        let mut a = [0; 8];
        let encrypted =
            media == Media::Dvd && self.command(&cdb, &mut a).is_ok_and(|n| n >= 5) && a[4] == 1;
        let mut ended = None;
        let (label, volume_sha256) = info::volume(&layout, &mut |lba| match self.sector(lba) {
            Ok(sector) => sector,
            Err(e) => {
                ended = Some(e);
                None
            }
        });
        if let Some(e) = ended {
            return Err(e);
        }
        Ok(DiscInfo {
            media,
            sector_bytes: SECTOR as u32,
            sectors: layout.sectors,
            label,
            sessions: layout.sessions,
            tracks: layout.tracks,
            volume_sha256,
            encrypted,
            films: false,
        })
    }

    /// READ CAPACITY, in sectors.
    fn capacity(&mut self) -> Result<u64, ReadError> {
        let mut a = [0; 8];
        match self.command(&[0x25, 0, 0, 0, 0, 0, 0, 0, 0, 0], &mut a) {
            Ok(8) if a[..4] != [0; 4] && a[4..] == (SECTOR as u32).to_be_bytes() => {
                Ok(u64::from(u32::from_be_bytes([a[0], a[1], a[2], a[3]])) + 1)
            }
            Ok(_) => Err(ReadError::Medium),
            Err(fault) => Err(self.read_error(fault)),
        }
    }

    /// READ TOC: the full one, if the plain one does not contradict it (some drives answer decimal-coded times), else the
    /// plain one: then the gap before a second session is read and fails, but nothing is left out.
    fn cd_layout(&mut self) -> Result<Layout, ReadError> {
        let mut a = [0; 8192]; // 99 sessions take 6 KiB
        let mut toc = |format, parse: fn(&[u8]) -> Option<Layout>| {
            let msf = if format == 2 { 2 } else { 0 };
            let cdb = [0x43, msf, format, 0, 0, 0, 1, 0x20, 0, 0];
            match self.command(&cdb, &mut a) {
                Ok(n) => parse(&a[..n]).ok_or(ReadError::Medium),
                Err(fault) => Err(self.read_error(fault)),
            }
        };
        match (toc(2, info::parse_full_toc), toc(0, info::parse_toc)) {
            (Ok(full), Ok(plain)) if !full.agrees(&plain) => Ok(plain),
            (Ok(full), _) => Ok(full),
            (Err(_), plain) => plain,
        }
    }

    /// READ TRACK INFORMATION from `first` to `last`; none if there is none, or an answer is missing or makes no
    /// sense.
    fn tracks(
        &mut self,
        first: u16,
        last: u16,
        media: Media,
    ) -> Option<Vec<(u8, TrackInformation)>> {
        let mut tracks = Vec::new();
        for n in first..=last {
            let n = u8::try_from(n).ok()?;
            let mut a = [0; 36];
            let cdb = [0x52, 1, 0, 0, 0, n, 0, 0, 36, 0];
            let len = self.command(&cdb, &mut a).ok()?;
            let mut track = info::parse_track_information(&a[..len])?;
            if media == Media::Dvd {
                track.kind = TrackKind::Data; // DVDs have no other
            }
            tracks.push((n, track));
        }
        Some(tracks).filter(|t| !t.is_empty())
    }

    /// One sector for the description, with a few tries; none if it does not read.
    fn sector(&mut self, lba: u64) -> Result<Option<Vec<u8>>, ReadError> {
        let mut buf = vec![0; SECTOR];
        for _ in 0..5 {
            match self.read_sectors(lba, &mut buf) {
                Ok(()) => return Ok(Some(buf)),
                Err(ReadError::Medium) => {}
                Err(ReadError::Form2 { .. }) => break,
                Err(e) => return Err(e),
            }
        }
        Ok(None)
    }

    /// Reads in pieces as large as the adapter takes.
    fn read_sectors(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        let mut done = 0;
        while done < buf.len() {
            let count = self.largest.min((buf.len() - done) / SECTOR);
            let piece = &mut buf[done..done + count * SECTOR];
            if self.read_piece(lba + (done / SECTOR) as u64, piece)? {
                done += count * SECTOR;
            }
        }
        Ok(())
    }

    /// READ(10). False: too large for the adapter, try again with `largest`, which is now smaller.
    fn read_piece(&mut self, lba: u64, buf: &mut [u8]) -> Result<bool, ReadError> {
        let count = buf.len() / SECTOR;
        let (Ok(at), Ok(blocks)) = (u32::try_from(lba), u16::try_from(count)) else {
            return Err(ReadError::Medium);
        };
        let ([a, b, c, d], [e, f]) = (at.to_be_bytes(), blocks.to_be_bytes());
        let cdb = [0x28, 0, a, b, c, d, 0, e, f, 0];
        match self.transfer(&cdb, buf, count, count > self.proven)? {
            Sent::Whole => {
                self.proven = self.proven.max(count);
                Ok(true)
            }
            Sent::TooLarge => {
                self.largest = count / 2;
                Ok(false)
            }
            Sent::Short => Err(ReadError::Medium),
            // illegal mode for this track: not always damage
            Sent::Failed(Fault::Sense(5, 0x64, 0)) if self.read_cd_lost < 2 => {
                self.read_forms(lba, buf).map(|()| true)
            }
            Sent::Failed(fault) => Err(self.read_error(fault)),
        }
    }

    /// Sends a command for `count` sectors, again after a reset or a spin-up. `untried`: none of this size has worked yet.
    fn transfer(
        &mut self,
        cdb: &[u8],
        buf: &mut [u8],
        count: usize,
        untried: bool,
    ) -> Result<Sent, ReadError> {
        for _ in 0..8 {
            let fault = match self.command(cdb, buf) {
                Ok(n) if n == buf.len() => return Ok(Sent::Whole),
                Ok(_) => return Ok(Sent::Short),
                Err(fault) => fault,
            };
            let too_large = match &fault {
                Fault::Size(_) => true,
                Fault::Sense(5, 0x24, _) => untried, // invalid field in the command
                _ => false,
            };
            match fault {
                _ if too_large && count > 1 => return Ok(Sent::TooLarge),
                // it spins up again
                Fault::Sense(2, 0x04, _) => match self.confirm() {
                    ReadError::Medium => {}
                    e => return Err(e),
                },
                // it was reset
                Fault::Sense(6, asc, _) if asc != 0x28 => {}
                fault => return Ok(Sent::Failed(fault)),
            }
        }
        Err(ReadError::Medium)
    }

    /// READ CD for sectors of a film. False: too large, as in `read_piece`.
    fn read_film_piece(&mut self, lba: u64, buf: &mut [u8]) -> Result<bool, ReadError> {
        let count = buf.len() / FILM;
        let mut raw = vec![0; count * RAW];
        let cdb = read_cd(lba, count).ok_or(ReadError::Medium)?;
        let sent = self.transfer(&cdb, &mut raw, count, count > self.film_proven)?;
        let whole = matches!(sent, Sent::Whole);
        let right = |(n, raw): (usize, &[u8])| is_sector(raw, lba + n as u64);
        if whole {
            self.film_proven = self.film_proven.max(count);
        }
        if whole && raw.chunks(RAW).enumerate().any(right) {
            self.films = Films::Read;
        } else if let Films::Unknown(misses) = &mut self.films {
            // a drive that names a bad spot says nothing about the command, all else does
            let named = matches!(sent, Sent::Failed(Fault::Sense(key, ..)) if key != 5);
            *misses += u32::from(!named && !matches!(sent, Sent::TooLarge));
        }
        match sent {
            Sent::Whole => {}
            Sent::TooLarge => {
                self.film_largest = count / 2;
                return Ok(false);
            }
            Sent::Short => return Err(ReadError::Medium),
            // the system may keep READ CD from the drive, which says nothing about the drive
            Sent::Failed(Fault::Size(_) | Fault::Os(_)) if self.films != Films::Read => {
                return Err(match self.command(&[0; 6], &mut []) {
                    Ok(_) => ReadError::Medium,
                    Err(fault) => self.read_error(fault),
                });
            }
            Sent::Failed(fault) => return Err(self.read_error(fault)),
        }
        if !raw.chunks(RAW).enumerate().all(right) {
            return Err(ReadError::Medium);
        }
        for (raw, to) in raw.chunks(RAW).zip(buf.chunks_mut(FILM)) {
            to.copy_from_slice(&raw[24..24 + FILM]);
        }
        Ok(true)
    }

    /// After too many reads in vain: whether the drive reads any of nine sectors spread over all films. An adapter that hangs
    /// on the command takes a minute each time, so two of those in a row are enough.
    fn look_for_films(&mut self, films: &[Range<u64>]) -> Result<(), ReadError> {
        let len = |f: &Range<u64>| f.end - f.start;
        let mut hung = 0;
        for mut n in spread(0..films.iter().map(len).sum()) {
            let sector = films.iter().find_map(|f| {
                let here = (n < len(f)).then(|| f.start + n);
                n = n.saturating_sub(len(f));
                here
            });
            let lost = self.lost;
            match self.read_film_piece(sector.unwrap_or(films[0].start), &mut [0; FILM]) {
                Ok(_) | Err(ReadError::Medium) => {}
                Err(e) => return Err(e),
            }
            hung = if self.lost > lost { hung + 1 } else { 0 };
            if self.films == Films::Read {
                return Ok(());
            }
            if hung == 2 {
                break;
            }
        }
        self.films = Films::Cannot;
        Ok(())
    }

    /// One lost answer is not enough here to give up READ CD: these are the first ones sent, and all films depend on them.
    fn find_films(&mut self, layout: &mut Layout) -> Result<(), ReadError> {
        let (before, mut asked) = (self.read_cd_lost, false);
        if before < 2 {
            self.read_cd_lost = 0;
        }
        info::find_video_tracks(layout, &mut |lba| {
            asked = true;
            self.begins_film(lba)
        })?;
        if !asked {
            self.read_cd_lost = before;
        }
        Ok(())
    }

    /// Whether the sector belongs to a film, where the table of contents calls every track with files or films a data track.
    fn begins_film(&mut self, lba: u64) -> Result<bool, ReadError> {
        let (Some(cdb), mut s) = (read_cd(lba, 1), [0; RAW]) else {
            return Ok(false);
        };
        if self.read_cd_lost >= 2 {
            return Ok(false);
        }
        let result = self.command(&cdb, &mut s);
        self.read_cd_lost = match result {
            Err(Fault::Lost(_) | Fault::Size(_) | Fault::Os(_)) => self.read_cd_lost + 1,
            _ => 0,
        };
        match result {
            Ok(RAW) => Ok(is_sector(&s, lba)
                && s[15] == 2
                && s[18] & s[22] & FORM2 != 0
                && s[24..28] == [0, 0, 1, 0xBA]),
            Err(fault @ Fault::Sense(..)) => match self.read_error(fault) {
                ReadError::Medium => Ok(false),
                e => Err(e),
            },
            _ => Ok(false),
        }
    }

    /// Reads what READ(10) refused as a whole because of the kind of a sector. Video CDs fill up their data track with Form 2
    /// sectors. Without one it was a bad spot.
    fn read_forms(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        let mut forms = Vec::new();
        for at in lba..lba + (buf.len() / SECTOR) as u64 {
            let form = match self.form(at) {
                Err(e) if e != ReadError::Medium => return Err(e),
                form => form,
            };
            if forms.last() == Some(&Form::Content) && form != Ok(Form::Content) {
                break; // the caller asks for the rest again
            }
            forms.push(form?);
        }
        if forms.iter().all(|f| *f == Form::Other) {
            return Err(ReadError::Medium);
        }
        let mut done = 0;
        for run in forms.chunk_by(|a, b| a == b) {
            let first = lba + done as u64;
            let part = &mut buf[done * SECTOR..(done + run.len()) * SECTOR];
            match run[0] {
                Form::Empty => part.fill(0),
                Form::Other => self.read_sectors(first, part)?,
                Form::Content => {
                    return Err(ReadError::Form2 {
                        lba: first,
                        count: run.len() as u64,
                    });
                }
            }
            done += run.len();
        }
        Ok(())
    }

    /// READ CD: one sector with its headers.
    fn form(&mut self, lba: u64) -> Result<Form, ReadError> {
        const VIDEO_AUDIO_DATA: u8 = 0x0E;
        let cdb = read_cd(lba, 1).ok_or(ReadError::Medium)?;
        let mut s = [0; RAW];
        let result = self.command(&cdb, &mut s);
        if let Err(Fault::Lost(_) | Fault::Size(_) | Fault::Os(_)) = result {
            self.read_cd_lost += 1;
            return Err(ReadError::Medium);
        }
        self.read_cd_lost = 0;
        match result {
            Ok(RAW) => {}
            Ok(_) => return Err(ReadError::Medium),
            Err(fault) => return Err(self.read_error(fault)),
        }
        // the sector asked for; the submode is there twice, and nothing corrects it
        if s[..12] != SYNC
            || s[12..15] != address(lba)
            || s[15] != 2
            || s[18] != s[22]
            || s[18] & FORM2 == 0
        {
            return Ok(Form::Other);
        }
        // Padding says that it is neither video, audio nor data. Some writers sign it behind byte 2048; anything before that
        // is damage or content.
        let empty = s[18] & VIDEO_AUDIO_DATA == 0 && s[24..24 + SECTOR].iter().all(|b| *b == 0);
        Ok(if empty { Form::Empty } else { Form::Content })
    }

    /// A command without an answer is first taken for a bad spot; when it happens again the drive has to prove that
    /// it is still there, or a disc that makes it hang twice could never be finished.
    fn read_error(&mut self, fault: Fault) -> ReadError {
        match fault {
            Fault::Sense(2, ..) => self.confirm(),
            Fault::Sense(6, 0x28, _) => self.again(),
            Fault::Sense(key, asc, _) => sense_error(key, asc),
            Fault::Size(e) | Fault::Os(e) => ReadError::Device(e.to_string()),
            Fault::Lost(_) if self.lost < 2 => ReadError::Medium,
            Fault::Lost(e) => match self.command(&[0; 6], &mut []) {
                Ok(_) => ReadError::Medium,
                Err(Fault::Sense(2, ..)) => self.confirm(),
                Err(Fault::Sense(6, 0x28, _)) => self.again(),
                Err(Fault::Sense(key, asc, _)) => sense_error(key, asc),
                Err(_) => ReadError::Device(e),
            },
        }
    }

    /// Some drives say "not ready" or "no medium" on a damaged spot. That ends the run only if the drive still says so
    /// when asked again, or if another disc may be in it now.
    fn confirm(&mut self) -> ReadError {
        match self.loaded() {
            DriveState::Empty => ReadError::NoMedium,
            DriveState::Loading => ReadError::Changed,
            // it loaded a disc
            DriveState::Ready if self.last.is_some() => self.again(),
            _ => ReadError::Medium,
        }
    }

    /// `ready`, once the drive has spun up.
    fn loaded(&mut self) -> DriveState {
        let mut state = self.ready();
        for _ in 0..60 {
            if state != DriveState::Loading {
                break;
            }
            sleep(WAIT);
            state = self.ready();
        }
        state
    }

    /// The drive announced a disc in the middle of a read. After a reset, which a scratch can cause, it is the same one: then
    /// that was a bad spot. Without a volume hash only the caller can tell, by the data.
    fn again(&mut self) -> ReadError {
        if let Some(before) = self.last.take().filter(|d| d.volume_sha256.is_some()) {
            // a descriptor may not read every time
            for _ in 0..3 {
                if self.loaded() == DriveState::Empty {
                    return ReadError::NoMedium;
                }
                if self.info().is_ok_and(|now| now == before) {
                    return ReadError::Medium;
                }
                self.disc = None;
            }
        }
        ReadError::Changed
    }

    fn forget(&mut self) {
        if let Some(Ok(disc)) = self.disc.take() {
            self.last = Some(disc);
        }
    }

    fn command(&mut self, cdb: &[u8], buf: &mut [u8]) -> Result<usize, Fault> {
        let result = self.transport.send(cdb, buf);
        if let Err(fault) = &result {
            let fault = format!("{:02x} {fault}", cdb[0]);
            *self.faults.entry(fault).or_default() += 1;
        }
        self.lost = match &result {
            Err(Fault::Lost(_)) => self.lost + 1,
            // the check in `read_error` must not hide that reads keep getting lost
            _ if cdb[0] == 0 => self.lost,
            _ => 0,
        };
        if let Err(Fault::Sense(6, 0x28, _)) = result {
            self.forget();
            self.news = true;
        }
        result
    }
}

impl Drive for MmcDrive {
    /// Only after `info`: without it, or after a disc change, the answer is `Changed`. Sectors outside the data tracks (session
    /// gaps, audio, video CD) come back as zeros: the drive would fail on them one by one, slowly.
    fn read(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        let Some(Ok(info)) = &self.disc else {
            return Err(ReadError::Changed);
        };
        let end = lba + (buf.len() / SECTOR) as u64;
        if self.unlocated.is_some_and(|s| (lba..end).contains(&s)) {
            return Err(ReadError::Medium);
        }
        let cd = info.media == Media::Cd;
        let start: Vec<u64> = (lba..end)
            .filter(|at| cd && info.system_area(*at, 1))
            .collect();
        let data: Vec<_> = info
            .tracks
            .iter()
            .filter(|t| t.kind == TrackKind::Data)
            .map(|t| (t.lba.max(lba), (t.lba + t.sectors).min(end)))
            .filter(|(from, to)| from < to)
            .collect();
        if data != [(lba, end)] {
            buf.fill(0);
        }
        let mut result = Ok(());
        for (from, to) in data {
            let part = (from - lba) as usize * SECTOR..(to - lba) as usize * SECTOR;
            result = self.read_sectors(from, &mut buf[part]);
            if result.is_err() {
                break;
            }
        }
        let done = match &result {
            Ok(()) => end,
            Err(ReadError::Form2 { lba, .. }) => *lba,
            Err(_) => return result,
        };
        for at in start.into_iter().filter(|at| *at < done) {
            let part = (at - lba) as usize * SECTOR..(at - lba + 1) as usize * SECTOR;
            if self.read_cd_lost >= 2 || buf[part.clone()].iter().all(|b| *b == 0) {
                continue;
            }
            match self.form(at) {
                Ok(Form::Empty) => buf[part].fill(0),
                Ok(Form::Content) => return Err(ReadError::Form2 { lba: at, count: 1 }),
                Ok(Form::Other) | Err(ReadError::Medium) => {}
                Err(e) => return Err(e),
            }
        }
        result
    }

    /// Only inside one film track.
    fn read_film(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        let Some(Ok(info)) = &self.disc else {
            return Err(ReadError::Changed);
        };
        let end = lba + (buf.len() / FILM) as u64;
        let films = info.tracks.iter().filter(|t| t.kind == TrackKind::VideoCd);
        let films: Vec<_> = films.map(|t| t.lba..t.lba + t.sectors).collect();
        let film = films.iter().find(|f| f.start <= lba && end <= f.end);
        let film = film.ok_or(ReadError::Medium)?;
        if self.unlocated.is_some_and(|s| (lba..end).contains(&s)) {
            return Err(ReadError::Medium);
        }
        let mut done = 0;
        while done < buf.len() {
            let at = lba + (done / FILM) as u64;
            if matches!(self.films, Films::Unknown(misses) if misses >= FILM_MISSES) {
                self.look_for_films(&films)?;
            }
            if self.films == Films::Cannot {
                let count = film.end - at;
                return Err(ReadError::Form2 { lba: at, count });
            }
            let count = self.film_largest.min((buf.len() - done) / FILM);
            if self.read_film_piece(at, &mut buf[done..done + count * FILM])? {
                done += count * FILM;
            }
        }
        Ok(())
    }

    /// SET CD SPEED, in kB/s; a refusal changes nothing.
    fn set_slow(&mut self, slow: bool) {
        let dvd = matches!(&self.disc, Some(Ok(info)) if info.media == Media::Dvd);
        let speed: u16 = match (slow, dvd) {
            (false, _) => 0xFFFF, // as fast as the drive can
            (true, true) => 2770, // 2x
            (true, false) => 706, // 4x
        };
        let [a, b] = speed.to_be_bytes();
        let cdb = [0xBB, 0, a, b, 0xFF, 0xFF, 0, 0, 0, 0, 0, 0];
        let _ = self.command(&cdb, &mut []);
    }
}

const SYNC: [u8; 12] = [0, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 0];
/// In the submode of a Mode 2 sector.
const FORM2: u8 = 0x20;

/// READ CD: whole sectors with their headers, whatever their kind.
fn read_cd(lba: u64, count: usize) -> Option<[u8; 12]> {
    let [a, b, c, d] = u32::try_from(lba).ok()?.to_be_bytes();
    let [e, f] = u16::try_from(count).ok()?.to_be_bytes();
    Some([0xBE, 0, a, b, c, d, 0, e, f, 0xF8, 0, 0])
}

/// Minute, second and frame, decimal-coded, as a sector's header has them.
fn address(lba: u64) -> [u8; 3] {
    let f = lba + 150;
    [f / 4500, f / 75 % 60, f % 75].map(|n| (n / 10 * 16 + n % 10) as u8)
}

/// Whether this is the sector asked for, where nothing corrects the header: one byte of the address may be wrong. But another
/// frame number is another sector, the one next to it perhaps.
fn is_sector(raw: &[u8], lba: u64) -> bool {
    let want = address(lba);
    let wrong = (0..3).filter(|n| raw[12 + n] != want[*n]).count();
    let frame = raw[14];
    let other_frame = frame != want[2] && frame >> 4 < 8 && frame & 15 < 10 && frame < 0x75;
    raw[..12] == SYNC && wrong <= 1 && !other_frame
}

/// Sense key, additional code and qualifier; none if the drive gave no reason.
pub(crate) fn sense_codes(sense: &[u8]) -> Option<(u8, u8, u8)> {
    match (sense.first().map(|b| b & 0x7F), sense) {
        (Some(0x70 | 0x71), s) if s.len() >= 14 => Some((s[2] & 0xF, s[12], s[13])),
        (Some(0x72 | 0x73), s) if s.len() >= 4 => Some((s[1] & 0xF, s[2], s[3])),
        _ => None,
    }
}

/// What came of a command that was sent: `status` is the drive's, `delivered` what the system says about the way there and
/// back.
pub(crate) fn outcome(
    status: u8,
    delivered: Result<(), String>,
    sense: &[u8],
) -> Result<(), Fault> {
    match (sense_codes(sense), delivered) {
        // an error that the drive corrected: the data is good
        (Some((1, ..)), Ok(())) => Ok(()),
        (Some((0, ..)), Ok(())) if status == 0 => Ok(()),
        (Some((key, asc, ascq)), _) if key > 1 => Err(Fault::Sense(key, asc, ascq)),
        (None, Ok(())) if status == 0 => Ok(()),
        (_, Err(why)) => Err(Fault::Lost(why)),
        _ => Err(Fault::Lost(format!(
            "no answer from the drive (status {status})"
        ))),
    }
}

/// All that a scratch can cause is `Medium`, servo and other hardware errors included; so are the ILLEGAL REQUEST/21
/// and ABORTED COMMAND with which emulated drives report an unreadable sector.
pub(crate) fn sense_error(key: u8, asc: u8) -> ReadError {
    match (key, asc) {
        (2, 0x3A) => ReadError::NoMedium,
        (6, 0x28) => ReadError::Changed,
        _ => ReadError::Medium,
    }
}

#[cfg(test)]
mod tests {
    use std::collections::VecDeque;
    use std::sync::{Arc, Mutex};

    use super::*;
    use crate::map::{SectorMap, State};
    use crate::recover::{Control, Outcome, Progress, Sink, SinkError, recover};

    #[test]
    fn sense_of_a_delivered_command() {
        let read = |status, sense: &[u8]| match outcome(status, Ok(()), sense) {
            Err(Fault::Sense(key, asc, _)) => Err(sense_error(key, asc)),
            Err(fault) => Err(ReadError::Device(fault.to_string())),
            Ok(()) => Ok(()),
        };
        for (key, asc, ascq, want) in [
            (3, 0x11, 5, Err(ReadError::Medium)), // a Slimtype DS8A4S on an unreadable sector, after 4 s
            (5, 0x64, 0, Err(ReadError::Medium)), // and on a sector of another kind (CD-XA Form 2)
            (4, 0x09, 1, Err(ReadError::Medium)),
            (2, 0x3A, 0, Err(ReadError::NoMedium)),
            (6, 0x28, 0, Err(ReadError::Changed)),
            (1, 0x17, 1, Ok(())), // read after retries
        ] {
            let mut fixed = [0; 64];
            (fixed[0], fixed[2], fixed[12], fixed[13]) = (0x70, key, asc, ascq);
            assert_eq!(read(2, &fixed), want, "fixed {key:x}/{asc:x}");
            let mut descriptor = [0; 64];
            descriptor[..4].copy_from_slice(&[0x72, key, asc, ascq]);
            assert_eq!(read(2, &descriptor), want, "{key:x}/{asc:x}");
        }
        // a buffer that the drive did not write to
        assert_eq!(read(0, &[0; 64]), Ok(()));
        assert!(matches!(read(2, &[0; 64]), Err(ReadError::Device(_))));
    }

    #[test]
    fn a_command_that_was_not_delivered_is_lost_unless_the_drive_says_why() {
        let sense = |key| [0x72, key, 0x11, 0, 0, 0, 0, 0];
        let reset = || Err("reset".to_owned());
        let text = |r: Result<(), Fault>| r.map_err(|f| f.to_string());
        for (status, sense) in [(0, &[][..]), (2, &[]), (0, &sense(0)), (2, &sense(1))] {
            assert_eq!(text(outcome(status, reset(), sense)), Err("reset".into()));
        }
        let told = text(outcome(2, reset(), &sense(3)));
        assert_eq!(told, Err("sense 3/11/00".into()));
        let silent = text(outcome(2, Ok(()), &[]));
        let want = "no answer from the drive (status 2)";
        assert_eq!(silent, Err(want.into()));
    }

    type ReadCd = Result<Vec<u8>, (u8, u8, u8)>;

    /// A disc of numbered sectors behind the commands `info` and `read` send.
    #[derive(Default)]
    struct Fake {
        /// READ TOC format 2: session, control, point, sector.
        toc: Vec<(u8, u8, u8, u32)>,
        /// READ DISC INFORMATION: status byte, last track.
        written: (u8, u8),
        /// READ TRACK INFORMATION: number, session, first sector, sectors.
        open_tracks: Vec<(u8, u8, u32, u32)>,
        /// Answers for the next READs, before the disc's own.
        read: VecDeque<Fault>,
        /// Answers for the next TEST UNIT READYs.
        ready: VecDeque<Fault>,
        reads: Vec<(u32, u16)>,
        largest: u16,
        /// These do not read.
        bad: Vec<u32>,
        /// After so many commands there are only these answers.
        dies: Option<(u32, VecDeque<Fault>)>,
        volume: u8,
        /// The volume descriptor does not read.
        no_volume: bool,
        /// Sectors that READ(10) refuses, with the answer of READ CD: a Slimtype DS8A4S on a Video CD.
        refused: BTreeMap<u32, ReadCd>,
        read_cds: u32,
        /// The same, but READ(10) lets them through, damaged another way each time.
        passed: BTreeMap<u32, Vec<u8>>,
        /// Sectors that hold a film.
        films: std::ops::Range<u32>,
        /// Every READ CD in there.
        film_reads: Vec<(u32, u16)>,
        /// The answer to a READ CD of more sectors than that, or in front of that sector.
        film_fault: Option<FilmFault>,
    }

    struct FilmFault {
        most: u16,
        before: u32,
        fault: fn() -> Fault,
    }

    impl Fake {
        fn answer(&mut self, cdb: &[u8]) -> Result<Vec<u8>, Fault> {
            let refused = Err(Fault::Sense(5, 0x20, 0));
            let with_len =
                |body: Vec<u8>| Ok([&(body.len() as u16).to_be_bytes()[..], &body].concat());
            let at = u32::from_be_bytes([cdb[2], cdb[3], cdb[4], cdb[5]]);
            match &mut self.dies {
                Some((0, faults)) => return Err(faults.pop_front().unwrap()),
                Some((left, _)) => *left -= 1,
                None => {}
            }
            match cdb[0] {
                0 => self.ready.pop_front().map_or(Ok(vec![]), Err),
                0x46 => Ok(vec![0, 0, 0, 0, 0, 0, 0, 8]),
                0x43 if cdb[2] == 2 => {
                    let mut body = vec![1, 2];
                    for &(session, control, point, lba) in &self.toc {
                        let f = lba + 150;
                        let msf = [f / 4500, f / 75 % 60, f % 75].map(|n| n as u8);
                        body.extend([session, 0x10 | control, 0, point, 0, 0, 0, 0]);
                        body.extend(msf);
                    }
                    with_len(body)
                }
                0x51 if self.written.1 > 0 => {
                    let mut a = vec![0; 34];
                    (a[1], a[2], a[4], a[6]) = (32, self.written.0, 1, self.written.1);
                    Ok(a)
                }
                0x52 => {
                    let track = self.open_tracks.iter().find(|t| t.0 == cdb[5]);
                    let Some(&(_, session, lba, sectors)) = track else {
                        return refused;
                    };
                    let mut a = vec![0; 36];
                    (a[1], a[3], a[5]) = (34, session, 4);
                    a[8..12].copy_from_slice(&lba.to_be_bytes());
                    a[24..28].copy_from_slice(&sectors.to_be_bytes());
                    Ok(a)
                }
                0x28 => {
                    let count = u16::from_be_bytes([cdb[7], cdb[8]]);
                    self.reads.push((at, count));
                    if count > self.largest {
                        return Err(Fault::Size(io::Error::other("too large")));
                    }
                    if let Some(fault) = self.read.pop_front() {
                        return Err(fault);
                    }
                    if self.no_volume && (at..at + u32::from(count)).contains(&13_416) {
                        return Err(Fault::Sense(3, 0x11, 0));
                    }
                    if self
                        .bad
                        .iter()
                        .any(|b| (at..at + u32::from(count)).contains(b))
                    {
                        return Err(Fault::Sense(3, 0x11, 0));
                    }
                    let film = (at..at + u32::from(count)).any(|lba| self.films.contains(&lba));
                    if film || self.refused.range(at..at + u32::from(count)).count() > 0 {
                        return Err(Fault::Sense(5, 0x64, 0));
                    }
                    let sectors = (at..at + u32::from(count)).flat_map(|lba| {
                        let mut s = sector(lba);
                        if self.passed.contains_key(&lba) {
                            s = vec![self.reads.len() as u8; SECTOR];
                        }
                        if lba == 150 && !self.films.is_empty() {
                            s[..8].copy_from_slice(b"VIDEO_CD");
                        }
                        if lba == 13_416 {
                            s[..7].copy_from_slice(&[1, b'C', b'D', b'0', b'0', b'1', self.volume]);
                        }
                        s
                    });
                    Ok(sectors.collect())
                }
                0xBE => {
                    self.read_cds += 1;
                    let count = u16::from_be_bytes([cdb[7], cdb[8]]);
                    assert_eq!((cdb[1], cdb[6], &cdb[9..]), (0, 0, &[0xF8, 0, 0][..]));
                    if self.films.contains(&at) {
                        self.film_reads.push((at, count));
                        let fault = self.film_fault.as_ref();
                        if let Some(f) = fault.filter(|f| count > f.most || at < f.before) {
                            return Err((f.fault)());
                        }
                    } else {
                        assert_eq!(count, 1);
                    }
                    let sectors = (at..at + u32::from(count)).map(|lba| {
                        if let Some(raw) = self.passed.get(&lba) {
                            return Ok(raw.clone());
                        }
                        match self.refused.get(&lba) {
                            Some(Err((key, asc, ascq))) => Err(Fault::Sense(*key, *asc, *ascq)),
                            Some(Ok(raw)) => Ok(raw.clone()),
                            None if self.films.contains(&lba) => Ok(raw(lba, 0x62, &film(lba))),
                            None => Ok(raw(lba, 0x08, &sector(lba))),
                        }
                    });
                    Ok(sectors.collect::<Result<Vec<_>, _>>()?.concat())
                }
                _ => refused,
            }
        }
    }

    /// A whole Mode 2 sector as READ CD gives it.
    fn raw(lba: u32, submode: u8, data: &[u8]) -> Vec<u8> {
        let mut s = vec![0xFF; 2352];
        (s[0], s[11]) = (0, 0);
        let f = lba + 150;
        let time = [f / 4500, f / 75 % 60, f % 75].map(|n| (n / 10 * 16 + n % 10) as u8);
        s[12..15].copy_from_slice(&time);
        s[15] = 2;
        for copy in [16, 20] {
            s[copy..copy + 4].copy_from_slice(&[1, 0, submode, 0]);
        }
        s[24..].fill(0);
        s[24..24 + data.len()].copy_from_slice(data);
        s
    }

    fn sector(lba: u32) -> Vec<u8> {
        (lba + 1).to_be_bytes().repeat(SECTOR / 4)
    }

    /// The content of a film sector.
    fn film(lba: u32) -> Vec<u8> {
        let mut s = (lba + 1).to_be_bytes().repeat(FILM / 4);
        s[..4].copy_from_slice(&[0, 0, 1, 0xBA]);
        s
    }

    /// Files to 1000, films to 3000 and to 4000.
    fn video_cd() -> Fake {
        Fake {
            toc: vec![
                (1, 4, 0xA2, 4000),
                (1, 4, 1, 0),
                (1, 4, 2, 1000),
                (1, 4, 3, 3000),
            ],
            largest: 32,
            films: 1000..4000,
            ..Default::default()
        }
    }

    fn read_film(d: &mut MmcDrive, lba: u64, count: usize) -> Result<Vec<u8>, ReadError> {
        let mut buf = vec![0xEE; count * FILM];
        d.read_film(lba, &mut buf).map(|()| buf)
    }

    fn films(range: std::ops::Range<u32>) -> Vec<u8> {
        range.flat_map(film).collect()
    }

    /// A two-session disc: data to 1000, audio to 2000, a gap, two data tracks from 13,400 to 15,000.
    fn mixed() -> Fake {
        let toc = vec![
            (1, 0, 0xA2, 2000),
            (1, 4, 1, 0),
            (1, 0, 2, 1000),
            (2, 4, 0xA2, 15_000),
            (2, 4, 3, 13_400),
            (2, 4, 4, 14_000),
        ];
        Fake {
            toc,
            largest: 32,
            ..Default::default()
        }
    }

    fn drive(fake: Fake) -> (MmcDrive, Arc<Mutex<Fake>>) {
        let fake = Arc::new(Mutex::new(fake));
        let shared = fake.clone();
        let drive = MmcDrive::new(move |cdb: &[u8], buf: &mut [u8]| {
            let answer = shared.lock().unwrap().answer(cdb)?;
            let len = answer.len().min(buf.len());
            buf[..len].copy_from_slice(&answer[..len]);
            Ok(len)
        });
        (drive, fake)
    }

    fn read(d: &mut MmcDrive, lba: u64, count: usize) -> Result<Vec<u8>, ReadError> {
        let mut buf = vec![0xEE; count * SECTOR];
        d.read(lba, &mut buf).map(|()| buf)
    }

    #[test]
    fn only_sectors_without_data_are_zeros() {
        let (mut d, fake) = drive(mixed());
        assert_eq!(read(&mut d, 0, 1), Err(ReadError::Changed), "info first");
        assert_eq!(d.state(), DriveState::Ready);
        fake.lock().unwrap().reads.clear();
        let data = |lba: u32| lba < 1000 || (13_400..15_000).contains(&lba);
        for start in [0, 980, 1000, 1990, 13_368, 13_390, 13_400, 13_990, 14_968] {
            let want: Vec<u8> = (start..start + 32)
                .flat_map(|lba| match (data(lba), lba) {
                    (false, _) => vec![0; SECTOR],
                    (true, 13_416) => {
                        let mut s = sector(lba);
                        s[..7].copy_from_slice(b"\x01CD001\0");
                        s
                    }
                    (true, _) => sector(lba),
                })
                .collect();
            assert!(read(&mut d, start.into(), 32).unwrap() == want, "{start}");
        }
        for (lba, count) in &fake.lock().unwrap().reads {
            assert!((*lba..lba + u32::from(*count)).all(data), "{lba} {count}");
        }
    }

    #[test]
    fn form2_is_told_from_damage() {
        let empty = |lba| {
            let mut s = raw(lba, 0x20, &[]);
            s[24 + 2292..24 + 2324].fill(7); // some writers sign their padding there
            Ok(s)
        };
        let content = |lba, count| Err(ReadError::Form2 { lba, count });
        let (mut d, fake) = drive(mixed());
        d.info().unwrap();
        let refuse = |list: Vec<(u32, ReadCd)>| {
            fake.lock().unwrap().refused = list.into_iter().collect();
        };

        // empty ones are zeros, between data and alone
        refuse([75, 78, 79].map(|lba| (lba, empty(lba))).into());
        let want: Vec<u8> = (64..96)
            .flat_map(|lba| match lba {
                75 | 78 | 79 => vec![0; SECTOR],
                _ => sector(lba),
            })
            .collect();
        assert!(read(&mut d, 64, 32).unwrap() == want);
        assert_eq!(read(&mut d, 78, 1).unwrap(), [0; SECTOR]);
        refuse((640..740).map(|lba| (lba, empty(lba))).collect());
        assert!(read(&mut d, 672, 32).unwrap() == [0; 32 * SECTOR]);

        // content the image cannot hold is never whole: video, and padding that is not empty (or damaged)
        let video = |lba| Ok(raw(lba, 0x62, &[0, 0, 1, 0xBA]));
        let noise = |lba| Ok(raw(lba, 0x20, &[0, 3]));
        let blank_video = |lba| Ok(raw(lba, 0x62, &[]));
        refuse(vec![
            (66, empty(66)),
            (75, video(75)),
            (76, noise(76)),
            (77, blank_video(77)),
            (80, video(80)),
        ]);
        let mut buf = vec![0xEE; 32 * SECTOR];
        assert_eq!(d.read(64, &mut buf), content(75, 3));
        let want: Vec<u8> = [sector(64), sector(65), vec![0; SECTOR], sector(67)].concat();
        assert!(buf[..4 * SECTOR] == want && buf[10 * SECTOR..11 * SECTOR] == sector(74));
        assert_eq!(read(&mut d, 80, 1).map(drop), content(80, 1));

        // everything else that is refused stays a bad spot: audio, run-out blocks, Mode 1, Form 1, a damaged header, a short
        // answer, real damage, and a drive without READ CD
        let with = |at: usize, byte| {
            let mut s = raw(75, 0x20, &[]);
            s[at] = byte;
            Ok(s)
        };
        for answer in [
            Ok(vec![0; 2352]),
            with(15, 0xE2),
            with(15, 1),
            Ok(raw(75, 0x08, &[])),
            Ok(raw(76, 0x20, &[])), // the sector next to it
            with(18, 0xFF),
            Ok(raw(75, 0x20, &[])[..2048].to_vec()),
            Err((3, 0x11, 5)),
            Err((5, 0x20, 0)),
        ] {
            refuse(vec![(75, answer.clone())]);
            for (lba, count) in [(75, 1), (64, 32)] {
                let got = read(&mut d, lba, count);
                assert_eq!(got.err(), Some(ReadError::Medium), "{:?}", answer.err());
            }
        }

        // where the file system or the mark of a Video CD should be
        let mut other = mixed();
        other.refused = [(150, video(150)), (13_417, video(13_417))].into();
        assert!(drive(other).0.info().is_ok());
    }

    #[test]
    fn padding_at_the_start_of_a_track_is_not_data() {
        let (mut d, fake) = drive(mixed());
        d.info().unwrap();
        // the first sectors of a track, of any session; an empty one reads as zeros, a damaged one does not count
        for start in [0, 13_400] {
            let damaged = raw(start, 0x20, &[0, 3]);
            let empty = raw(start + 2, 0x20, &[]);
            fake.lock().unwrap().passed = [(start, damaged), (start + 2, empty)].into();
            let at = u64::from(start);
            for _ in 0..2 {
                let form2 = ReadError::Form2 { lba: at, count: 1 };
                assert_eq!(read(&mut d, at, 32), Err(form2));
                let want = [sector(start + 1), vec![0; SECTOR], sector(start + 3)].concat();
                assert!(read(&mut d, at + 1, 3).unwrap() == want);
            }
        }
        // data anywhere else costs no extra command
        fake.lock().unwrap().read_cds = 0;
        read(&mut d, 16, 32).unwrap();
        assert_eq!(fake.lock().unwrap().read_cds, 0);

        // also in front of a Form 2 sector of a later command
        let mut small = mixed();
        small.largest = 8;
        small.passed = [(0, raw(0, 0x20, &[0, 3]))].into();
        small.refused = [(20, Ok(raw(20, 0x62, &[1])))].into();
        let (mut d, _) = drive(small);
        d.info().unwrap();
        let form2 = |lba| Err(ReadError::Form2 { lba, count: 1 });
        assert_eq!(read(&mut d, 0, 32), form2(0));
        assert_eq!(read(&mut d, 1, 31), form2(20));
    }

    #[test]
    fn another_disc_ends_the_look_at_form2_sectors() {
        let mut fake = mixed();
        let video = Ok(raw(75, 0x62, &[1]));
        fake.refused = [(75, video), (76, Err((6, 0x28, 0)))].into();
        let (mut d, fake) = drive(fake);
        d.info().unwrap();
        fake.lock().unwrap().volume = 1;
        assert_eq!(read(&mut d, 64, 32), Err(ReadError::Changed));
    }

    #[test]
    fn read_cd_that_got_lost_once_is_asked_again() {
        let fake = Arc::new(Mutex::new(mixed()));
        let (shared, hangs) = (fake.clone(), Arc::new(Mutex::new(VecDeque::new())));
        let next = hangs.clone();
        let mut d = MmcDrive::new(move |cdb: &[u8], buf: &mut [u8]| {
            let answer = shared.lock().unwrap().answer(cdb)?;
            if cdb[0] == 0xBE && next.lock().unwrap().pop_front() == Some(true) {
                return Err(Fault::Lost("timeout".into()));
            }
            let len = answer.len().min(buf.len());
            buf[..len].copy_from_slice(&answer[..len]);
            Ok(len)
        });
        d.info().unwrap();
        fake.lock().unwrap().refused = [(75, Ok(raw(75, 0x20, &[])))].into();
        hangs
            .lock()
            .unwrap()
            .extend([false, true, false, true, true]);
        let good: Vec<_> = (0..6).map(|_| read(&mut d, 75, 1).is_ok()).collect();
        assert_eq!(good, [true, false, true, false, false, false]);
        assert_eq!(fake.lock().unwrap().read_cds, 5, "two in a row are enough");
    }

    #[test]
    fn drive_that_hangs_on_read_cd_is_asked_once() {
        let faults: [fn() -> Fault; 3] = [
            || Fault::Lost("timeout".into()),
            // or the system does not let the command through
            || Fault::Os(io::Error::other("refused")),
            || Fault::Size(io::Error::other("refused")),
        ];
        for fault in faults {
            let fake = Arc::new(Mutex::new(mixed()));
            let shared = fake.clone();
            let mut d = MmcDrive::new(move |cdb: &[u8], buf: &mut [u8]| {
                let answer = shared.lock().unwrap().answer(cdb)?;
                if cdb[0] == 0xBE {
                    return Err(fault());
                }
                let len = answer.len().min(buf.len());
                buf[..len].copy_from_slice(&answer[..len]);
                Ok(len)
            });
            d.info().unwrap();
            fake.lock().unwrap().refused = [(75, Ok(raw(75, 0x20, &[])))].into();
            for _ in 0..3 {
                assert_eq!(read(&mut d, 75, 1), Err(ReadError::Medium));
            }
            assert_eq!(fake.lock().unwrap().read_cds, 1);
        }
    }

    #[test]
    fn session_that_is_not_closed_is_read_too() {
        let mut fake = mixed();
        fake.written = (1 | 1 << 2, 5);
        fake.open_tracks = vec![(5, 3, 22_000, 500)];
        let (mut d, _) = drive(fake);
        let info = d.info().unwrap();
        assert_eq!((info.sectors, info.sessions.len()), (22_500, 3));
        assert_eq!(read(&mut d, 22_499, 1).unwrap(), sector(22_499));

        // no closed session at all
        let (mut d, _) = drive(Fake {
            written: (1 | 1 << 2, 1),
            open_tracks: vec![(1, 1, 0, 700)],
            largest: 32,
            ..Default::default()
        });
        assert_eq!(d.info().unwrap().sectors, 700);
    }

    #[test]
    fn session_that_cannot_be_located_leaves_a_bad_sector() {
        let mut fake = mixed();
        fake.written = (1 | 1 << 2, 5);
        let (mut d, _) = drive(fake);
        assert_eq!(d.info().unwrap().sectors, 15_001);
        assert_eq!(read(&mut d, 15_000, 1), Err(ReadError::Medium));
        assert_eq!(read(&mut d, 14_999, 1).unwrap(), sector(14_999));

        // the drive names no track that the table of contents does not have
        let mut fake = mixed();
        fake.written = (1 | 1 << 2, 4);
        let (mut d, _) = drive(fake);
        assert_eq!(d.info().unwrap().sectors, 15_001);

        // an appendable disc with nothing in the open session is whole
        let mut fake = mixed();
        fake.written = (1, 5);
        let (mut d, _) = drive(fake);
        assert_eq!(d.info().unwrap().sectors, 15_000);
    }

    #[test]
    fn second_lost_command_asks_the_drive() {
        let lost = || Fault::Lost("timeout".into());
        let (mut d, fake) = drive(mixed());
        d.info().unwrap();
        // it answers: a bad spot, however often
        fake.lock().unwrap().read = [lost(), lost(), lost()].into();
        for _ in 0..3 {
            assert_eq!(read(&mut d, 0, 1), Err(ReadError::Medium));
        }
        assert!(read(&mut d, 0, 1).is_ok());
        // it does not: the first is still a bad spot
        fake.lock().unwrap().read = [lost(), lost()].into();
        assert_eq!(read(&mut d, 0, 1), Err(ReadError::Medium));
        fake.lock().unwrap().ready = [lost()].into();
        assert_eq!(read(&mut d, 0, 1), Err(ReadError::Device("timeout".into())));
    }

    struct Nowhere;

    impl Sink for Nowhere {
        fn good(&mut self, _: u64, _: usize, _: &[u8]) -> Result<(), SinkError> {
            Ok(())
        }

        fn mark(&mut self, _: &[(u64, u64, State)]) -> Result<(), SinkError> {
            Ok(())
        }

        fn progress(&mut self, _: Progress) -> Control {
            Control::Continue
        }
    }

    /// Windows 11 when a disc goes away during a read, from logs of a virtual drive: ejected, or gone with the drive.
    #[test]
    fn a_disc_that_goes_away_ends_the_run_and_marks_nothing_bad() {
        let sectors = 200;
        let ejected = |_| Fault::Sense(2, 0x3A, 2);
        let gone = |n| match n {
            0..5 => outcome(2, Ok(()), &[0; 64]).unwrap_err(),
            _ => Fault::Os(io::Error::from_raw_os_error(55)),
        };
        for (fault, want) in [(&ejected as &dyn Fn(u32) -> Fault, true), (&gone, false)] {
            for left in 0.. {
                let fake = Fake {
                    toc: vec![(1, 0, 0xA2, sectors), (1, 4, 1, 0)],
                    largest: 32,
                    bad: vec![100, 101],
                    refused: [(60, Ok(raw(60, 0x20, &[])))].into(),
                    ..Default::default()
                };
                let (mut d, shared) = drive(fake);
                let disc = d.info().unwrap();
                shared.lock().unwrap().dies = Some((left, (0..200).map(fault).collect()));
                let mut map = SectorMap::new(sectors.into());
                let ended = recover(&mut d, &mut map, &disc.regions(true), &mut Nowhere);
                let bad: Vec<_> = map.ranges().filter(|r| r.2 == State::Bad).collect();
                if ended == Outcome::Done {
                    assert_eq!(bad, [(100, 2, State::Bad)]);
                    assert!(left > 30, "{left}: all three passes were ended");
                    break;
                }
                assert_eq!(ended == Outcome::NoMedium, want, "{left}: {ended:?}");
                assert!(want || matches!(ended, Outcome::Device(_)), "{left}");
                let real = |r: &(u64, u64, State)| r.0 >= 100 && r.0 + r.1 <= 102;
                assert!(bad.iter().all(real), "{left}: {bad:?}");
            }
        }
    }

    #[test]
    fn no_medium_needs_a_second_answer() {
        let none = || Fault::Sense(2, 0x3A, 0);
        let (mut d, fake) = drive(mixed());
        d.info().unwrap();
        for fault in [none(), Fault::Sense(2, 0x06, 0)] {
            fake.lock().unwrap().read = [fault].into();
            assert_eq!(read(&mut d, 0, 1), Err(ReadError::Medium));
            assert!(read(&mut d, 0, 1).is_ok(), "goes on");
        }
        // it spins the same disc up again
        fake.lock().unwrap().read = [none()].into();
        fake.lock().unwrap().ready = [Fault::Sense(2, 4, 1), Fault::Sense(2, 4, 1)].into();
        assert_eq!(read(&mut d, 0, 1), Err(ReadError::Medium));
        assert!(read(&mut d, 0, 1).is_ok());
        // it only woke up: not a bad spot at all
        fake.lock().unwrap().read = [Fault::Sense(2, 4, 1)].into();
        fake.lock().unwrap().ready = [Fault::Sense(2, 4, 1)].into();
        assert_eq!(read(&mut d, 0, 1).unwrap(), sector(0));
        // another disc with the same tracks
        fake.lock().unwrap().volume = 1;
        fake.lock().unwrap().read = [none()].into();
        fake.lock().unwrap().ready = [Fault::Sense(2, 4, 1)].into();
        assert_eq!(read(&mut d, 0, 1), Err(ReadError::Changed));
        // gone
        d.info().unwrap();
        fake.lock().unwrap().read = [none()].into();
        fake.lock().unwrap().ready = [none()].into();
        assert_eq!(read(&mut d, 0, 1), Err(ReadError::NoMedium));
        assert_eq!(read(&mut d, 0, 1), Err(ReadError::Changed), "info first");
    }

    #[test]
    fn same_disc_announced_again_is_a_bad_spot() {
        let news = || Fault::Sense(6, 0x28, 0);
        let bad = || Fault::Sense(3, 0x11, 0);
        let (mut d, fake) = drive(mixed());
        d.info().unwrap();
        // on the read itself, or when asked after a hang
        fake.lock().unwrap().read = [news()].into();
        assert_eq!(read(&mut d, 0, 1), Err(ReadError::Medium));
        assert_eq!(read(&mut d, 0, 1).unwrap(), sector(0));
        let lost = || Fault::Lost("timeout".into());
        fake.lock().unwrap().read = [lost(), lost()].into();
        assert_eq!(read(&mut d, 0, 1), Err(ReadError::Medium));
        fake.lock().unwrap().ready = [news(), Fault::Sense(2, 4, 1)].into();
        assert_eq!(read(&mut d, 0, 1), Err(ReadError::Medium));
        assert!(read(&mut d, 0, 1).is_ok());
        // the descriptor does not read the first time: five tries each for sector 150 and for it
        for first in [news(), Fault::Sense(2, 0x3A, 0)] {
            let mut answers = VecDeque::from([first]);
            answers.extend((0..10).map(|_| bad()));
            fake.lock().unwrap().read = answers;
            fake.lock().unwrap().ready = [Fault::Sense(2, 4, 1)].into();
            assert_eq!(read(&mut d, 0, 1), Err(ReadError::Medium));
            assert!(fake.lock().unwrap().read.is_empty());
            assert!(read(&mut d, 0, 1).is_ok());
        }
        // taken out
        fake.lock().unwrap().read = [news()].into();
        fake.lock().unwrap().ready = [Fault::Sense(2, 0x3A, 0)].into();
        assert_eq!(read(&mut d, 0, 1), Err(ReadError::NoMedium));
        // another disc with the same tracks
        d.info().unwrap();
        fake.lock().unwrap().volume = 1;
        fake.lock().unwrap().read = [news()].into();
        assert_eq!(read(&mut d, 0, 1), Err(ReadError::Changed));
        assert_eq!(read(&mut d, 0, 1), Err(ReadError::Changed), "info first");
        // nothing to tell the discs apart by
        fake.lock().unwrap().no_volume = true;
        d.info().unwrap();
        let gone = Fault::Sense(2, 0x3A, 0);
        for (fault, ready) in [(news(), None), (gone, Some(Fault::Sense(2, 4, 1)))] {
            fake.lock().unwrap().read = [fault].into();
            fake.lock().unwrap().ready = ready.into_iter().collect();
            assert_eq!(read(&mut d, 0, 1), Err(ReadError::Changed));
            assert_eq!(d.info().unwrap().volume_sha256, None);
        }
    }

    #[test]
    fn a_read_that_brings_less_than_asked_is_a_bad_spot() {
        let short = |_: &[u8], buf: &mut [u8]| Ok(buf.len().saturating_sub(1));
        let read = MmcDrive::new(short).read_sectors(0, &mut [0; SECTOR]);
        assert_eq!(read, Err(ReadError::Medium));
    }

    #[test]
    fn adapter_with_small_transfers() {
        let mut fake = mixed();
        fake.largest = 10;
        let (mut d, fake) = drive(fake);
        d.info().unwrap();
        let want: Vec<u8> = (100..132).flat_map(sector).collect();
        assert!(read(&mut d, 100, 32).unwrap() == want);
        fake.lock().unwrap().reads.clear();
        assert!(read(&mut d, 100, 32).unwrap() == want);
        let sizes: Vec<_> = fake.lock().unwrap().reads.iter().map(|r| r.1).collect();
        assert_eq!(sizes, [8, 8, 8, 8], "the size is kept");

        // refused by the drive; once a size has worked the same answer is about the disc
        let field = || Fault::Sense(5, 0x24, 0);
        let (mut d, fake) = drive(mixed());
        d.info().unwrap();
        fake.lock().unwrap().read = [field()].into();
        assert!(read(&mut d, 100, 32).unwrap() == want);
        assert_eq!(d.largest, 16);
        fake.lock().unwrap().read = [field()].into();
        assert_eq!(read(&mut d, 100, 16), Err(ReadError::Medium));
        assert_eq!(d.largest, 16);
    }

    #[test]
    fn film_sectors_come_with_all_their_bytes() {
        let (mut d, fake) = drive(video_cd());
        assert_eq!(
            read_film(&mut d, 1000, 1),
            Err(ReadError::Changed),
            "info first"
        );
        let info = d.info().unwrap();
        let kinds: Vec<_> = info.tracks.iter().map(|t| t.kind).collect();
        assert_eq!(
            kinds,
            [TrackKind::Data, TrackKind::VideoCd, TrackKind::VideoCd]
        );
        fake.lock().unwrap().film_reads.clear(); // the search for a file system
        assert!(read_film(&mut d, 1000, 32).unwrap() == films(1000..1032));
        assert_eq!(read_film(&mut d, 3999, 1).unwrap(), film(3999));
        assert_eq!(
            fake.lock().unwrap().film_reads,
            [(1000, 26), (1026, 6), (3999, 1)]
        );
        // not in one film
        for (lba, count) in [(0, 1), (999, 2), (2999, 2), (3999, 2), (4000, 1)] {
            assert_eq!(
                read_film(&mut d, lba, count),
                Err(ReadError::Medium),
                "{lba}"
            );
        }
        // for a data read they are what they were
        let want = [sector(999), vec![0; 2 * SECTOR]].concat();
        assert!(read(&mut d, 999, 3).unwrap() == want);
    }

    #[test]
    fn a_film_sector_that_is_another_or_not_whole_is_never_good() {
        let (mut d, fake) = drive(video_cd());
        d.info().unwrap();
        // sector 1275 is at 00:19:00, 1276 at 00:19:01
        let with = |changes: &[(usize, u8)]| {
            let mut s = raw(1275, 0x62, &film(1275));
            for (at, byte) in changes {
                s[*at] = *byte;
            }
            s
        };
        assert_eq!(with(&[])[12..15], [0, 0x19, 0]);
        for (answer, good) in [
            (with(&[]), true),
            // a flipped byte: minute, second, a frame that does not exist
            (with(&[(12, 0x40)]), true),
            (with(&[(13, 0x18)]), true),
            (with(&[(14, 0x80)]), true),
            (with(&[(14, 0x0A)]), true),
            (with(&[(14, 0x75)]), true),
            // mode, both copies of file, channel, submode and coding, and the check sum
            (
                with(&[(15, 0xE2), (16, 9), (18, 0), (20, 7), (22, 8), (2351, 5)]),
                true,
            ),
            // the sector next to it, or one far away
            (raw(1276, 0x62, &film(1276)), false),
            (raw(1274, 0x62, &film(1274)), false),
            (raw(1300, 0x62, &film(1300)), false),
            (raw(9000, 0x62, &film(9000)), false),
            (with(&[(12, 0x40), (13, 0x18)]), false),
            (with(&[(13, 0x18), (14, 0x80)]), false),
            // sync
            (with(&[(0, 1)]), false),
            (with(&[(5, 0xFE)]), false),
            (with(&[(11, 0xFF)]), false),
            (vec![0; RAW], false),
            // less than asked for
            (with(&[])[..RAW - 1].to_vec(), false),
            (Vec::new(), false),
        ] {
            fake.lock().unwrap().refused = [(1275, Ok(answer.clone()))].into();
            for (lba, count) in [(1275, 1), (1274, 2), (1275, 2), (1250, 32)] {
                let got = read_film(&mut d, lba, count);
                if good {
                    let lba = lba as u32;
                    assert!(got.unwrap() == films(lba..lba + count as u32));
                } else {
                    let head = answer.get(..16);
                    assert_eq!(got, Err(ReadError::Medium), "{lba} {count} {head:x?}");
                }
            }
        }
    }

    #[test]
    fn faults_in_a_film_mean_what_they_mean_in_data() {
        for (fault, want) in [
            (Fault::Sense(3, 0x11, 5), ReadError::Medium),
            (Fault::Sense(5, 0x64, 0), ReadError::Medium),
            (Fault::Lost("timeout".into()), ReadError::Medium),
            (Fault::Sense(2, 0x3A, 0), ReadError::NoMedium),
            (Fault::Sense(6, 0x28, 0), ReadError::Changed),
            (
                Fault::Os(io::Error::other("gone")),
                ReadError::Device("gone".into()),
            ),
        ] {
            let fake = Arc::new(Mutex::new(video_cd()));
            let next = Arc::new(Mutex::new(None));
            let (shared, faults) = (fake.clone(), next.clone());
            let mut d = MmcDrive::new(move |cdb: &[u8], buf: &mut [u8]| {
                if cdb[0] == 0xBE
                    && let Some(fault) = faults.lock().unwrap().take()
                {
                    return Err(fault);
                }
                let answer = shared.lock().unwrap().answer(cdb)?;
                let len = answer.len().min(buf.len());
                buf[..len].copy_from_slice(&answer[..len]);
                Ok(len)
            });
            d.info().unwrap();
            read_film(&mut d, 1000, 26).unwrap();
            if want == ReadError::NoMedium {
                fake.lock().unwrap().ready = [Fault::Sense(2, 0x3A, 0)].into();
            }
            *next.lock().unwrap() = Some(fault);
            assert_eq!(read_film(&mut d, 1000, 26), Err(want));
        }
        // a reset is no fault of the disc
        let (mut d, fake) = drive(video_cd());
        d.info().unwrap();
        fake.lock().unwrap().film_reads.clear();
        fake.lock().unwrap().refused = [(1000, Err((6, 0x29, 0)))].into();
        assert_eq!(
            read_film(&mut d, 1000, 1),
            Err(ReadError::Medium),
            "after eight tries"
        );
        assert_eq!(fake.lock().unwrap().film_reads.len(), 8);
    }

    #[test]
    fn film_reads_get_smaller_for_an_adapter_and_data_reads_do_not() {
        for fault in [
            (|| Fault::Size(io::Error::other("too large"))) as fn() -> Fault,
            || Fault::Sense(5, 0x24, 0),
        ] {
            let mut fake = video_cd();
            let (most, before) = (8, 0);
            fake.film_fault = Some(FilmFault {
                most,
                before,
                fault,
            });
            let (mut d, fake) = drive(fake);
            d.info().unwrap();
            assert!(read_film(&mut d, 1000, 32).unwrap() == films(1000..1032));
            fake.lock().unwrap().film_reads.clear();
            assert!(read_film(&mut d, 1000, 32).unwrap() == films(1000..1032));
            let sizes: Vec<_> = fake
                .lock()
                .unwrap()
                .film_reads
                .iter()
                .map(|r| r.1)
                .collect();
            assert_eq!(sizes, [6, 6, 6, 6, 6, 2], "the size is kept");
            fake.lock().unwrap().reads.clear();
            read(&mut d, 0, 32).unwrap();
            assert_eq!(fake.lock().unwrap().reads, [(0, 32)]);
        }
    }

    #[test]
    fn a_drive_that_cannot_read_films_gives_up_early() {
        let run = |fault: fn() -> Fault, before, bad: &[u32]| {
            let mut fake = video_cd();
            fake.film_fault = Some(FilmFault {
                most: 99,
                before,
                fault,
            });
            fake.bad = bad.to_vec();
            let (mut d, fake) = drive(fake);
            let info = d.info().unwrap();
            fake.lock().unwrap().film_reads.clear();
            let mut map = SectorMap::new(4000);
            let done = recover(&mut d, &mut map, &info.regions(true), &mut Nowhere);
            assert_eq!(done, Outcome::Done);
            let left: Vec<_> = map.ranges().filter(|r| r.2 != State::Good).collect();
            (left, fake.lock().unwrap().film_reads.len())
        };
        let faults: [fn() -> Fault; 6] = [
            || Fault::Sense(5, 0x20, 0),
            || Fault::Sense(5, 0x24, 0),
            || Fault::Sense(5, 0x64, 0),
            || Fault::Lost("timeout".into()),
            || Fault::Size(io::Error::other("refused")),
            || Fault::Os(io::Error::other("refused")),
        ];
        for fault in faults {
            let (left, reads) = run(fault, u32::MAX, &[500]);
            let want = [(500, 1, State::Bad), (1000, 3000, State::Bad)];
            assert_eq!(left, want, "{}: and the files are whole", fault());
            let look = if matches!(fault(), Fault::Lost(_)) {
                2
            } else {
                9
            };
            // an odd size is halved first
            assert!(reads <= 8 + look + 5, "{}: {reads}", fault());
            if matches!(fault(), Fault::Size(_) | Fault::Os(_)) {
                continue; // the system does not refuse by place
            }
            // it is the start of the film that it refuses, not films
            let (left, _) = run(fault, 2500, &[]);
            assert_eq!(left, [(1000, 1500, State::Bad)], "{}", fault());
        }
        // another try, when only damage is left and the drive refuses it instead of failing: the rest of the film still counts
        let mut fake = video_cd();
        let (most, before) = (99, 1200);
        fake.film_fault = Some(FilmFault {
            most,
            before,
            fault: faults[2],
        });
        let mut d = drive(fake).0;
        let regions = d.info().unwrap().regions(true);
        let mut map = SectorMap::new(4000);
        map.mark(0, 1000, State::Good);
        map.mark(1000, 200, State::Skipped);
        map.mark(1200, 1700, State::Good);
        map.mark(2900, 50, State::Skipped);
        map.mark(2950, 1050, State::Good);
        assert_eq!(
            recover(&mut d, &mut map, &regions, &mut Nowhere),
            Outcome::Done
        );
        assert_eq!(map.next(0, State::Bad), Some(1000..1200));
        assert_eq!(map.count(State::Good), 3800);
        // bad spots, however many, are no refusal
        let (left, reads) = run(|| Fault::Sense(3, 0x11, 0), 3900, &[]);
        assert_eq!(left, [(1000, 2900, State::Bad)]);
        assert!(reads > 3 * 2900);
    }

    /// A disc of 98 films behind a drive that cannot read them: the verdict holds for all.
    fn many_films(break_it: impl FnOnce(&mut Fake)) -> (Vec<(u64, u64, State)>, usize) {
        let mut fake = video_cd();
        fake.toc = vec![(1, 4, 0xA2, 1000 + 98 * 500)];
        fake.toc.extend((0..99).map(|n| {
            (
                1,
                4,
                n + 1,
                if n == 0 { 0 } else { 500 + u32::from(n) * 500 },
            )
        }));
        fake.films = 1000..50_000;
        break_it(&mut fake);
        let (mut d, fake) = drive(fake);
        let info = d.info().unwrap();
        fake.lock().unwrap().film_reads.clear();
        let mut map = SectorMap::new(50_000);
        let done = recover(&mut d, &mut map, &info.regions(true), &mut Nowhere);
        assert_eq!(done, Outcome::Done);
        let reads = fake.lock().unwrap().film_reads.len();
        (map.ranges().collect(), reads)
    }

    #[test]
    fn a_hanging_adapter_costs_minutes_not_hours_whatever_the_disc() {
        let want = [(0, 1000, State::Good), (1000, 49_000, State::Bad)];
        let fault = |fault| {
            move |fake: &mut Fake| {
                let (most, before) = (99, u32::MAX);
                fake.film_fault = Some(FilmFault {
                    most,
                    before,
                    fault,
                });
            }
        };
        // a minute each
        let (left, reads) = many_films(fault(|| Fault::Lost("timeout".into())));
        assert_eq!((&left[..], reads), (&want[..], 10));
        let (left, reads) = many_films(fault(|| Fault::Sense(5, 0x20, 0)));
        assert_eq!((&left[..], reads), (&want[..], 17));
    }

    #[test]
    fn answers_that_never_are_the_sector_asked_for_are_no_films() {
        let shifted = |fake: &mut Fake| {
            let next = |lba| (lba, Ok(raw(lba + 1, 0x62, &film(lba + 1))));
            fake.refused = fake.films.clone().map(next).collect();
        };
        let (left, reads) = many_films(shifted);
        assert_eq!(left, [(0, 1000, State::Good), (1000, 49_000, State::Bad)]);
        assert_eq!(reads, 17);
        // but one right sector among them is enough to go on
        let (left, reads) = many_films(|fake| {
            shifted(fake);
            fake.refused.remove(&1025);
        });
        assert_eq!(left[1..3], [(1000, 25, State::Bad), (1025, 1, State::Good)]);
        assert!(reads > 10_000);
    }

    #[test]
    fn a_wrong_header_does_not_make_the_reads_smaller() {
        let mut fake = video_cd();
        fake.refused = [(1000, Ok(raw(1001, 0x62, &[])))].into();
        let (mut d, fake) = drive(fake);
        d.info().unwrap();
        assert_eq!(read_film(&mut d, 1000, 26), Err(ReadError::Medium));
        // the size has worked, so this is about the disc
        let fault = || Fault::Sense(5, 0x24, 0);
        let (most, before) = (99, 1100);
        fake.lock().unwrap().film_fault = Some(FilmFault {
            most,
            before,
            fault,
        });
        assert_eq!(read_film(&mut d, 1026, 26), Err(ReadError::Medium));
        assert_eq!(d.film_largest, 26);
    }

    #[test]
    fn one_lost_answer_does_not_hide_the_films() {
        let kinds = |lost: u32| {
            let mut fake = video_cd();
            fake.bad = vec![150];
            let fake = Mutex::new(fake);
            let mut left = lost;
            let mut d = MmcDrive::new(move |cdb: &[u8], buf: &mut [u8]| {
                if cdb[0] == 0xBE && left > 0 {
                    left -= 1;
                    return Err(Fault::Lost("timeout".into()));
                }
                let answer = fake.lock().unwrap().answer(cdb)?;
                let len = answer.len().min(buf.len());
                buf[..len].copy_from_slice(&answer[..len]);
                Ok(len)
            });
            let tracks = d.info().unwrap().tracks;
            (tracks[1].kind, d.read_cd_lost)
        };
        assert_eq!(kinds(1), (TrackKind::VideoCd, 0));
        assert_eq!(
            kinds(2),
            (TrackKind::Data, 2),
            "an adapter that hangs on it"
        );
    }

    #[test]
    fn films_are_found_without_the_sector_that_names_them() {
        let kinds = |mut fake: Fake| {
            fake.bad.push(150);
            let tracks = drive(fake).0.info().unwrap().tracks;
            tracks.iter().map(|t| t.kind).collect::<Vec<_>>()
        };
        use TrackKind::{Audio, Data, VideoCd};
        assert_eq!(kinds(video_cd()), [Data, VideoCd, VideoCd]);
        // six of nine in the second track do not read
        let mut fake = video_cd();
        fake.refused = (1000..2300).map(|lba| (lba, Err((3, 0x11, 0)))).collect();
        assert_eq!(kinds(fake), [Data, VideoCd, VideoCd]);
        // sound, and a second session
        assert_eq!(kinds(mixed()), [Data, Audio, Data, Data]);
        // two tracks of files, CD-XA Form 1, also with an MPEG file in them; and Form 2 without a film
        let files = || Fake {
            films: 0..0,
            ..video_cd()
        };
        assert_eq!(kinds(files()), [Data, Data, Data]);
        for (submode, start) in [
            (0x08, [0, 0, 1, 0xBA]),
            (0x20, [0; 4]),
            (0x64, [0, 0, 0, 1]),
        ] {
            let mut fake = files();
            let track = (1000..4000).map(|lba| (lba, Ok(raw(lba, submode, &start))));
            fake.refused = track.collect();
            assert_eq!(kinds(fake), [Data, Data, Data], "{submode:x}");
        }
    }

    #[test]
    fn data_is_read_the_same_with_and_without_films() {
        let run = |films| {
            let mut fake = video_cd();
            fake.bad = vec![40, 700, 701];
            let (mut d, fake) = drive(fake);
            let info = d.info().unwrap();
            fake.lock().unwrap().reads.clear();
            let mut map = SectorMap::new(4000);
            let regions = info.regions(films);
            recover(&mut d, &mut map, &regions, &mut Nowhere);
            let bad: Vec<_> = map.ranges().filter(|r| r.2 == State::Bad).collect();
            assert_eq!(bad, [(40, 1, State::Bad), (700, 2, State::Bad)]);
            let reads: Vec<_> = fake.lock().unwrap().reads.iter().map(|r| r.0).collect();
            reads
        };
        assert_eq!(run(true), run(false));
    }
}
