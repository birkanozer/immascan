//! Optical drives on Linux. Every command goes to the drive itself through SG_IO: the kernel's own reads would add
//! read-ahead and retries that take minutes on damaged discs.
use std::collections::BTreeMap;
use std::ffi::c_void;
use std::fmt;
use std::fs::{self, File, OpenOptions};
use std::io;
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::thread::sleep;
use std::time::Duration;

use super::{Drive, DriveState, ReadError};
use crate::SECTOR;
use crate::info::{self, DiscInfo, Layout, Media, TrackInformation, TrackKind};

const TIMEOUT_MS: u32 = 60_000;
/// Between two questions to a drive that is spinning up.
const WAIT: Duration = Duration::from_millis(if cfg!(test) { 1 } else { 1000 });

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DriveId {
    /// The same after a restart and in another port when the drive has a serial number.
    pub id: String,
    pub model: String,
    pub dev: PathBuf,
}

/// The drives with a device file in `dir`: /dev, or where a container has the machine's /dev.
pub fn list(dir: &Path) -> Vec<DriveId> {
    let mut found: Vec<(DriveId, String)> = fs::read_dir(dir)
        .into_iter()
        .flatten()
        .flatten()
        .filter(|e| {
            let name = e.file_name();
            let number = name.to_str().and_then(|n| n.strip_prefix("sr"));
            number.is_some_and(|n| n.parse::<u32>().is_ok())
        })
        .filter_map(|e| identify(&e.path()))
        .collect();
    found.sort_by(|a, b| a.0.dev.cmp(&b.0.dev));
    // some USB adapters all have the same serial number
    let ids: Vec<String> = found.iter().map(|f| f.0.id.clone()).collect();
    for (drive, bus) in &mut found {
        if ids.iter().filter(|id| **id == drive.id).count() > 1 {
            drive.id = format!("{}:{bus}", drive.id);
        }
    }
    found.into_iter().map(|f| f.0).collect()
}

/// By device number, since a container may call the machine's sr1 sr0.
fn identify(dev: &Path) -> Option<(DriveId, String)> {
    let number = fs::metadata(dev).ok()?.rdev();
    let (major, minor) = (libc::major(number), libc::minor(number));
    let device = fs::canonicalize(format!("/sys/dev/block/{major}:{minor}/device")).ok()?;
    let text = |p: PathBuf| {
        let text = String::from_utf8_lossy(&fs::read(p).ok()?).into_owned();
        Some(
            text.trim_matches(|c: char| c.is_whitespace() || c.is_control())
                .to_owned(),
        )
        .filter(|t| !t.is_empty())
    };
    let (vendor, model) = (text(device.join("vendor")), text(device.join("model")));
    let model = [vendor, model].into_iter().flatten().collect::<Vec<_>>();
    let model = model.join(" ");
    // .../usb1/1-2/1-2:1.0/host6/... or .../0000:00:1f.2/ata2/host1/...: what the adapter hangs on
    let bus = device
        .ancestors()
        .find(|p| name(p).starts_with("host"))
        .and_then(Path::parent)
        .map(name)
        .unwrap_or_default();
    // and the place on it: the device is called host:channel:target:lun, and the host number is not stable
    let place = name(&device);
    let bus = format!("{bus}:{}", place.split_once(':').unwrap_or_default().1);
    let usb = device.ancestors().find(|p| p.join("idVendor").exists());
    let serial = usb.and_then(|p| text(p.join("serial")));
    let id = format!("{model}:{}", serial.as_ref().unwrap_or(&bus));
    let drive = DriveId {
        id: id.replace(char::is_whitespace, "_"),
        model,
        dev: dev.to_owned(),
    };
    Some((drive, bus))
}

fn name(p: &Path) -> String {
    p.file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default()
}

/// Sends a command, puts the answer in the buffer and returns its length.
type Transport = Box<dyn FnMut(&[u8], &mut [u8]) -> Result<usize, Fault> + Send>;

pub struct LinuxDrive {
    send: Transport,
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
    /// Failed commands by operation code and reason, and how often: to see what a real drive says about real damage.
    pub faults: BTreeMap<String, u32>,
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
enum Fault {
    /// The drive's own answer: sense key, additional code and qualifier.
    Sense(u8, u8, u8),
    /// No answer: timeout, reset, unplugged.
    Lost(String),
    /// The kernel refused the call.
    Os(io::Error),
}

impl fmt::Display for Fault {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        match self {
            Fault::Sense(key, asc, ascq) => write!(f, "sense {key:x}/{asc:02x}/{ascq:02x}"),
            Fault::Lost(e) => f.write_str(e),
            Fault::Os(e) => e.fmt(f),
        }
    }
}

impl LinuxDrive {
    pub fn open(id: &DriveId) -> io::Result<LinuxDrive> {
        // The kernel lets an ordinary user set the speed only on a writable descriptor.
        let open = |write| {
            OpenOptions::new()
                .read(true)
                .write(write)
                .custom_flags(libc::O_NONBLOCK)
                .open(&id.dev)
        };
        let file = open(true).or_else(|_| open(false))?;
        Ok(Self::new(Box::new(move |cdb, buf| sg_io(&file, cdb, buf))))
    }

    fn new(send: Transport) -> Self {
        LinuxDrive {
            send,
            disc: None,
            last: None,
            lost: 0,
            largest: 32,
            proven: 0,
            unlocated: None,
            news: false,
            read_cd_lost: 1,
            faults: BTreeMap::new(),
        }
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
            if let Some(sector) = self.sector(150)? {
                info::mark_video_cd(&mut layout, &sector);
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
        for _ in 0..8 {
            let fault = match self.command(&cdb, buf) {
                Ok(n) if n == buf.len() => {
                    self.proven = self.proven.max(count);
                    return Ok(true);
                }
                Ok(_) => return Err(ReadError::Medium),
                Err(fault) => fault,
            };
            let too_large = match &fault {
                Fault::Os(e) => matches!(
                    e.raw_os_error(),
                    Some(libc::EINVAL | libc::ENOMEM | libc::EIO)
                ),
                Fault::Sense(5, 0x24, _) => count > self.proven, // invalid field in the command
                _ => false,
            };
            match fault {
                _ if too_large && count > 1 => {
                    self.largest = count / 2;
                    return Ok(false);
                }
                // it spins up again
                Fault::Sense(2, 0x04, _) => match self.confirm() {
                    ReadError::Medium => {}
                    e => return Err(e),
                },
                // it was reset
                Fault::Sense(6, asc, _) if asc != 0x28 => {}
                // illegal mode for this track: not always damage
                Fault::Sense(5, 0x64, 0) if self.read_cd_lost < 2 => {
                    return self.read_forms(lba, buf).map(|()| true);
                }
                fault => return Err(self.read_error(fault)),
            }
        }
        Err(ReadError::Medium)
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
        const FORM2: u8 = 0x20;
        const VIDEO_AUDIO_DATA: u8 = 0x0E;
        let [a, b, c, d] = (lba as u32).to_be_bytes(); // READ(10) took it
        let cdb = [0xBE, 0, a, b, c, d, 0, 0, 1, 0xF8, 0, 0];
        let mut s = [0; 2352];
        let result = self.command(&cdb, &mut s);
        if let Err(Fault::Lost(_) | Fault::Os(_)) = result {
            self.read_cd_lost += 1;
            return Err(ReadError::Medium);
        }
        self.read_cd_lost = 0;
        match result {
            Ok(2352) => {}
            Ok(_) => return Err(ReadError::Medium),
            Err(fault) => return Err(self.read_error(fault)),
        }
        let sync = s[0] == 0 && s[1..11] == [0xFF; 10] && s[11] == 0;
        let f = lba + 150;
        let time = [f / 4500, f / 75 % 60, f % 75].map(|n| (n / 10 * 16 + n % 10) as u8);
        // the sector asked for; the submode is there twice, and nothing corrects it
        if !sync || s[12..15] != time || s[15] != 2 || s[18] != s[22] || s[18] & FORM2 == 0 {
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
            Fault::Os(e) => ReadError::Device(e.to_string()),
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
        let result = (self.send)(cdb, buf);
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

/// Sends one command; the answer goes to `buf`. Returns the bytes received.
fn sg_io(file: &File, cdb: &[u8], buf: &mut [u8]) -> Result<usize, Fault> {
    const FROM_DEVICE: i32 = -3;
    const NO_DATA: i32 = -1;
    let mut sense = [0u8; 64];
    let mut header = SgIoHdr {
        interface_id: 'S' as i32,
        dxfer_direction: if buf.is_empty() { NO_DATA } else { FROM_DEVICE },
        cmd_len: cdb.len() as u8,
        mx_sb_len: sense.len() as u8,
        iovec_count: 0,
        dxfer_len: buf.len() as u32,
        dxferp: buf.as_mut_ptr().cast(),
        cmdp: cdb.as_ptr(),
        sbp: sense.as_mut_ptr(),
        timeout: TIMEOUT_MS,
        flags: 0,
        pack_id: 0,
        usr_ptr: std::ptr::null_mut(),
        status: 0,
        masked_status: 0,
        msg_status: 0,
        sb_len_wr: 0,
        host_status: 0,
        driver_status: 0,
        resid: 0,
        duration: 0,
        info: 0,
    };
    const SG_IO: u32 = 0x2285;
    // SAFETY: the header has the kernel's layout, and its pointers and lengths describe `cdb`, `buf` and `sense`,
    // which outlive the call; the kernel writes only into `buf` and `sense`.
    let done = unsafe { libc::ioctl(file.as_raw_fd(), SG_IO as _, &raw mut header) };
    let error = io::Error::last_os_error();
    let sense = &sense[..usize::from(header.sb_len_wr).min(sense.len())];
    let (host, driver) = (header.host_status, header.driver_status);
    if done != 0 {
        return Err(Fault::Os(error));
    }
    outcome(header.status, host, driver, sense)?;
    Ok(buf.len() - (header.resid.max(0) as usize).min(buf.len()))
}

impl Drive for LinuxDrive {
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

/// What the kernel says about a command that was sent.
fn outcome(status: u8, host: u16, driver: u16, sense: &[u8]) -> Result<(), Fault> {
    let sense = match (sense.first().map(|b| b & 0x7F), sense) {
        (Some(0x70 | 0x71), s) if s.len() >= 14 => Some((s[2] & 0xF, s[12], s[13])),
        (Some(0x72 | 0x73), s) if s.len() >= 4 => Some((s[1] & 0xF, s[2], s[3])),
        _ => None,
    };
    const SENSE_PRESENT: u16 = 8; // a flag older kernels set in the driver status
    match sense {
        // an error that the drive corrected: the data is good
        Some((1, ..)) if host == 0 => Ok(()),
        Some((0, ..)) if host == 0 && status == 0 => Ok(()),
        Some((key, asc, ascq)) if key > 1 => Err(Fault::Sense(key, asc, ascq)),
        None if status == 0 && host == 0 && driver & !SENSE_PRESENT == 0 => Ok(()),
        _ => Err(Fault::Lost(format!(
            "no answer from the drive (status {status}, host {host}, driver {driver})"
        ))),
    }
}

/// All that a scratch can cause is `Medium`, servo and other hardware errors included; so are the ILLEGAL REQUEST/21
/// and ABORTED COMMAND with which emulated drives report an unreadable sector.
fn sense_error(key: u8, asc: u8) -> ReadError {
    match (key, asc) {
        (2, 0x3A) => ReadError::NoMedium,
        (6, 0x28) => ReadError::Changed,
        _ => ReadError::Medium,
    }
}

/// `sg_io_hdr_t` of <scsi/sg.h>.
#[repr(C)]
struct SgIoHdr {
    interface_id: i32,
    dxfer_direction: i32,
    cmd_len: u8,
    mx_sb_len: u8,
    iovec_count: u16,
    dxfer_len: u32,
    dxferp: *mut c_void,
    cmdp: *const u8,
    sbp: *mut u8,
    timeout: u32,
    flags: u32,
    pack_id: i32,
    usr_ptr: *mut c_void,
    status: u8,
    masked_status: u8,
    msg_status: u8,
    sb_len_wr: u8,
    host_status: u16,
    driver_status: u16,
    resid: i32,
    duration: u32,
    info: u32,
}
#[cfg(target_pointer_width = "64")]
const _: () = assert!(size_of::<SgIoHdr>() == 88);

#[cfg(test)]
mod tests {
    use std::collections::VecDeque;
    use std::sync::{Arc, Mutex};

    use super::*;

    fn mapped(status: u8, host: u16, driver: u16, sense: &[u8]) -> Result<(), ReadError> {
        outcome(status, host, driver, sense).map_err(|f| match f {
            Fault::Sense(key, asc, _) => sense_error(key, asc),
            Fault::Lost(e) => ReadError::Device(e),
            Fault::Os(e) => ReadError::Device(e.to_string()),
        })
    }

    #[test]
    fn sense_mapping() {
        use ReadError::{Changed, Medium, NoMedium};
        for (key, asc, ascq, want) in [
            (2, 0x3A, 0, Err(NoMedium)),
            (2, 0x3A, 2, Err(NoMedium)), // tray open
            (6, 0x28, 0, Err(Changed)),
            (3, 0x11, 0, Err(Medium)),   // unrecovered read error
            (3, 0x02, 0, Err(Medium)),   // no seek complete
            (4, 0x09, 1, Err(Medium)),   // servo failure: a scratch
            (5, 0x21, 0, Err(Medium)),   // out of range, QEMU's IDE drive on a read error
            (5, 0x64, 0, Err(Medium)),   // audio track
            (5, 0x6F, 3, Err(Medium)),   // CSS
            (8, 0x00, 0, Err(Medium)),   // blank
            (0xB, 0x00, 6, Err(Medium)), // aborted, QEMU's SCSI drive on a read error
            (1, 0x17, 1, Ok(())),        // read after retries
        ] {
            let mut fixed = [0; 18];
            (fixed[0], fixed[2], fixed[12], fixed[13]) = (0x70, key, asc, ascq);
            assert_eq!(mapped(2, 0, 8, &fixed), want, "fixed {key:x}/{asc:x}");
            let descriptor = [0x72, key, asc, ascq, 0, 0, 0, 0];
            assert_eq!(mapped(2, 0, 0, &descriptor), want, "{key:x}/{asc:x}");
        }
        assert_eq!(mapped(0, 0, 0, &[]), Ok(()));
        // no reason given, but the command failed: nothing was read
        let nothing = [0x72, 0, 0, 0, 0, 0, 0, 0];
        assert_eq!(mapped(0, 0, 0, &nothing), Ok(()));
        assert!(mapped(2, 0, 0, &nothing).is_err());
        for (status, host, driver) in [
            (0, 1, 0),
            (0, 3, 0),
            (0, 7, 0),
            (0, 0, 6),
            (8, 0, 0),
            (2, 0, 0),
        ] {
            let lost = mapped(status, host, driver, &[]);
            assert!(matches!(lost, Err(ReadError::Device(_))), "{lost:?}");
        }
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
        volume: u8,
        /// The volume descriptor does not read.
        no_volume: bool,
        /// Sectors that READ(10) refuses, with the answer of READ CD: a Slimtype DS8A4S on a Video CD.
        refused: BTreeMap<u32, ReadCd>,
        read_cds: u32,
        /// The same, but READ(10) lets them through, damaged another way each time.
        passed: BTreeMap<u32, Vec<u8>>,
    }

    impl Fake {
        fn answer(&mut self, cdb: &[u8]) -> Result<Vec<u8>, Fault> {
            let refused = Err(Fault::Sense(5, 0x20, 0));
            let with_len =
                |body: Vec<u8>| Ok([&(body.len() as u16).to_be_bytes()[..], &body].concat());
            let at = u32::from_be_bytes([cdb[2], cdb[3], cdb[4], cdb[5]]);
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
                        return Err(Fault::Os(io::Error::from_raw_os_error(libc::EINVAL)));
                    }
                    if let Some(fault) = self.read.pop_front() {
                        return Err(fault);
                    }
                    if self.no_volume && (at..at + u32::from(count)).contains(&13_416) {
                        return Err(Fault::Sense(3, 0x11, 0));
                    }
                    if self.refused.range(at..at + u32::from(count)).count() > 0 {
                        return Err(Fault::Sense(5, 0x64, 0));
                    }
                    let sectors = (at..at + u32::from(count)).flat_map(|lba| {
                        let mut s = sector(lba);
                        if self.passed.contains_key(&lba) {
                            s = vec![self.reads.len() as u8; SECTOR];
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
                    assert_eq!(cdb[6..], [0, 0, 1, 0xF8, 0, 0], "one whole sector");
                    if let Some(raw) = self.passed.get(&at) {
                        return Ok(raw.clone());
                    }
                    match self.refused.get(&at) {
                        Some(Err((key, asc, ascq))) => Err(Fault::Sense(*key, *asc, *ascq)),
                        Some(Ok(raw)) => Ok(raw.clone()),
                        None => Ok(raw(at, 0x08, &sector(at))),
                    }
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

    fn drive(fake: Fake) -> (LinuxDrive, Arc<Mutex<Fake>>) {
        let fake = Arc::new(Mutex::new(fake));
        let shared = fake.clone();
        let drive = LinuxDrive::new(Box::new(move |cdb, buf| {
            let answer = shared.lock().unwrap().answer(cdb)?;
            let len = answer.len().min(buf.len());
            buf[..len].copy_from_slice(&answer[..len]);
            Ok(len)
        }));
        (drive, fake)
    }

    fn read(d: &mut LinuxDrive, lba: u64, count: usize) -> Result<Vec<u8>, ReadError> {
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
        let mut d = LinuxDrive::new(Box::new(move |cdb, buf| {
            let answer = shared.lock().unwrap().answer(cdb)?;
            if cdb[0] == 0xBE && next.lock().unwrap().pop_front() == Some(true) {
                return Err(Fault::Lost("timeout".into()));
            }
            let len = answer.len().min(buf.len());
            buf[..len].copy_from_slice(&answer[..len]);
            Ok(len)
        }));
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
        let fake = Arc::new(Mutex::new(mixed()));
        let shared = fake.clone();
        let mut d = LinuxDrive::new(Box::new(move |cdb, buf| {
            let answer = shared.lock().unwrap().answer(cdb)?;
            if cdb[0] == 0xBE {
                return Err(Fault::Lost("timeout".into()));
            }
            let len = answer.len().min(buf.len());
            buf[..len].copy_from_slice(&answer[..len]);
            Ok(len)
        }));
        d.info().unwrap();
        fake.lock().unwrap().refused = [(75, Ok(raw(75, 0x20, &[])))].into();
        for _ in 0..3 {
            assert_eq!(read(&mut d, 75, 1), Err(ReadError::Medium));
        }
        assert_eq!(fake.lock().unwrap().read_cds, 1);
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
}
