//! Optical drives on Windows: commands go through SCSI pass-through (SPTI). An ordinary user may do that, but only when
//! signed in at the computer itself and with a handle for reading and writing.
use std::collections::BTreeMap;
use std::fs::{File, OpenOptions};
use std::io;
use std::mem::offset_of;
use std::os::windows::fs::OpenOptionsExt;
use std::os::windows::io::AsRawHandle;
use std::path::{Path, PathBuf};
use std::ptr;
use std::sync::Mutex;

use windows_sys::Win32::Foundation::{
    ERROR_ACCESS_DENIED, ERROR_DEV_NOT_EXIST, ERROR_DEVICE_NOT_CONNECTED, ERROR_DEVICE_REMOVED,
    ERROR_FILE_INVALID, ERROR_FILE_NOT_FOUND, ERROR_INSUFFICIENT_BUFFER, ERROR_INVALID_FUNCTION,
    ERROR_INVALID_HANDLE, ERROR_INVALID_PARAMETER, ERROR_MEDIA_CHANGED, ERROR_NO_MEDIA_IN_DRIVE,
    ERROR_NO_SUCH_DEVICE, ERROR_NO_SYSTEM_RESOURCES, ERROR_NOT_ENOUGH_MEMORY, ERROR_NOT_READY,
    ERROR_NOT_SUPPORTED,
};
use windows_sys::Win32::Storage::FileSystem::{
    FILE_SHARE_READ, FILE_SHARE_WRITE, GetDriveTypeW, GetLogicalDrives,
};
use windows_sys::Win32::Storage::IscsiDisc::{
    IOCTL_SCSI_PASS_THROUGH_DIRECT, SCSI_IOCTL_DATA_IN, SCSI_IOCTL_DATA_UNSPECIFIED,
    SCSI_PASS_THROUGH_DIRECT,
};
use windows_sys::Win32::System::IO::DeviceIoControl;
use windows_sys::Win32::System::Ioctl::{
    IOCTL_STORAGE_QUERY_PROPERTY, PropertyStandardQuery, STORAGE_DEVICE_DESCRIPTOR,
    STORAGE_PROPERTY_QUERY, StorageDeviceProperty,
};

use super::mmc::{Fault, MmcDrive, TIMEOUT_MS, Transport, outcome};
use super::{DriveId, distinct};

/// The drives with a letter; the folder only means something on Linux.
/// shortcut: a drive without a letter is not found, enumerate \\.\CdRomN when someone has one
pub fn list(_: &Path) -> Vec<DriveId> {
    const CD_ROM: u32 = 5; // DRIVE_CDROM
    // SAFETY: takes nothing and only returns a bit per letter.
    let letters = unsafe { GetLogicalDrives() };
    let is_cd = |letter: &char| {
        let root: Vec<u16> = format!("{letter}:\\\0").encode_utf16().collect();
        // SAFETY: `root` ends with a zero and outlives the call, which only reads it.
        unsafe { GetDriveTypeW(root.as_ptr()) == CD_ROM }
    };
    let asked = ('A'..='Z')
        .enumerate()
        .filter(|(n, _)| letters >> n & 1 == 1)
        .map(|(_, letter)| letter)
        .filter(is_cd)
        .map(|letter| (letter, descriptor(letter)))
        .collect();
    static KNOWN: Mutex<BTreeMap<char, Vec<u8>>> = Mutex::new(BTreeMap::new());
    let mut known = KNOWN.lock().unwrap_or_else(|e| e.into_inner());
    remember(&mut known, asked);
    distinct(known.iter().map(|(l, d)| identify(*l, d)).collect())
}

/// Where a drive did not answer, what it said the last time: its id must not change while it is there.
fn remember(known: &mut BTreeMap<char, Vec<u8>>, asked: Vec<(char, io::Result<Vec<u8>>)>) {
    let mut before = std::mem::take(known);
    for (letter, answer) in asked {
        let last = before.remove(&letter);
        known.insert(letter, answer.ok().or(last).unwrap_or_default());
    }
}

fn device(letter: char) -> String {
    format!(r"\\.\{letter}:")
}

/// The STORAGE_DEVICE_DESCRIPTOR with its texts. Asks the driver, not the disc, and needs no rights to the drive.
fn descriptor(letter: char) -> io::Result<Vec<u8>> {
    let file = OpenOptions::new()
        .access_mode(0)
        .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE)
        .open(device(letter))?;
    let query = STORAGE_PROPERTY_QUERY {
        PropertyId: StorageDeviceProperty,
        QueryType: PropertyStandardQuery,
        AdditionalParameters: [0],
    };
    let mut answer = vec![0u8; 1024];
    let mut len = 0;
    // SAFETY: the handle is open, and the pointers and lengths describe `query`, `answer` and `len`, which outlive the
    // call: without an OVERLAPPED it returns when the driver is done. The answer is only used as bytes.
    let done = unsafe {
        DeviceIoControl(
            file.as_raw_handle(),
            IOCTL_STORAGE_QUERY_PROPERTY,
            (&raw const query).cast(),
            size_of_val(&query) as u32,
            answer.as_mut_ptr().cast(),
            answer.len() as u32,
            &raw mut len,
            ptr::null_mut(),
        )
    };
    if done == 0 {
        return Err(io::Error::last_os_error());
    }
    answer.truncate(len as usize);
    Ok(answer)
}

/// The drive and its place, from what `descriptor` found; that may be nothing.
fn identify(letter: char, descriptor: &[u8]) -> (DriveId, String) {
    let text = |field: usize| {
        let at = descriptor.get(field..field + 4)?;
        let at = u32::from_le_bytes(at.try_into().ok()?) as usize;
        let text = descriptor.get(at..).filter(|_| at != 0)?; // 0: the drive did not say
        let text = text.split(|b| *b == 0).next()?;
        // the server takes at most 200 characters for the whole id
        let text = String::from_utf8_lossy(text);
        let text: String = text.chars().filter(|c| !c.is_control()).take(64).collect();
        Some(text.trim().to_owned()).filter(|t| !t.is_empty())
    };
    let vendor = text(offset_of!(STORAGE_DEVICE_DESCRIPTOR, VendorIdOffset));
    let product = text(offset_of!(STORAGE_DEVICE_DESCRIPTOR, ProductIdOffset));
    let serial = text(offset_of!(STORAGE_DEVICE_DESCRIPTOR, SerialNumberOffset));
    let model = [vendor, product].into_iter().flatten().collect::<Vec<_>>();
    let model = match model.join(" ") {
        m if m.is_empty() => format!("CD/DVD drive {letter}:"),
        m => m,
    };
    let place = letter.to_string();
    let id = format!("{model}:{}", serial.as_ref().unwrap_or(&place));
    let drive = DriveId {
        id: id.replace(char::is_whitespace, "_"),
        model,
        dev: device(letter).into(),
    };
    (drive, place)
}

/// ERROR_ACCESS_DENIED has two causes: the user is not signed in at the computer itself, or another program has locked the
/// drive, as one that burns discs does.
pub fn open(id: &DriveId) -> io::Result<MmcDrive> {
    Ok(MmcDrive::new(Volume {
        file: Some(open_volume(&id.dev)?),
        dev: id.dev.clone(),
        pages: Vec::new(),
    }))
}

fn open_volume(dev: &Path) -> io::Result<File> {
    OpenOptions::new()
        .read(true)
        .write(true)
        .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE)
        .open(dev)
}

struct Volume {
    dev: PathBuf,
    /// While it is open no other program can lock the drive.
    file: Option<File>,
    pages: Vec<Page>,
}

impl Transport for Volume {
    fn send(&mut self, cdb: &[u8], buf: &mut [u8]) -> Result<usize, Fault> {
        let file = match &mut self.file {
            Some(file) => file,
            none => none.insert(open_volume(&self.dev).map_err(Fault::Os)?),
        };
        send(file, &mut self.pages, cdb, buf)
    }

    fn release(&mut self) {
        self.file = None;
    }
}

/// The adapter reads and writes memory itself and may ask for any alignment up to a page.
#[derive(Clone, Copy)]
#[repr(C, align(4096))]
struct Page([u8; 4096]);

/// What the driver gets and fills in: the sense data goes behind the header.
#[repr(C)]
struct Request {
    header: SCSI_PASS_THROUGH_DIRECT,
    sense: [u8; 64],
}
#[cfg(target_pointer_width = "64")]
const _: () = assert!(
    size_of::<SCSI_PASS_THROUGH_DIRECT>() == 56
        && offset_of!(SCSI_PASS_THROUGH_DIRECT, DataBuffer) == 24
        && offset_of!(SCSI_PASS_THROUGH_DIRECT, Cdb) == 36
        && offset_of!(Request, sense) == 56
        && size_of::<Request>() == 120
);

/// Sends one command; the answer goes to `buf`, by way of `pages`. Returns the bytes received.
fn send(file: &File, pages: &mut Vec<Page>, cdb: &[u8], buf: &mut [u8]) -> Result<usize, Fault> {
    let request = pass_through(file, pages, cdb, buf.len()).map_err(fault)?;
    received(&request, pages, buf)
}

/// The driver's own answer to a command that may bring `len` bytes.
fn pass_through(file: &File, pages: &mut Vec<Page>, cdb: &[u8], len: usize) -> io::Result<Request> {
    // nothing of the answer before this one may be taken for this one's
    pages.clear();
    pages.resize(len.div_ceil(size_of::<Page>()), Page([0; 4096]));
    let mut request = request(pages, cdb, len);
    let (size, mut written) = (size_of::<Request>() as u32, 0);
    let at = (&raw mut request).cast();
    // SAFETY: the handle is open. `request` has the driver's layout, is input and output, and outlives the call, as does
    // `pages`, whose address and at most whose length it holds (see `request`): without an OVERLAPPED the call returns when
    // the driver is done with both.
    let done = unsafe {
        DeviceIoControl(
            file.as_raw_handle(),
            IOCTL_SCSI_PASS_THROUGH_DIRECT,
            at,
            size,
            at,
            size,
            &raw mut written,
            ptr::null_mut(),
        )
    };
    if done == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(request)
}

/// `len` is at most what `pages` hold.
fn request(pages: &mut [Page], cdb: &[u8], len: usize) -> Request {
    assert!(len <= size_of_val(pages));
    let mut header = SCSI_PASS_THROUGH_DIRECT {
        Length: size_of::<SCSI_PASS_THROUGH_DIRECT>() as u16,
        CdbLength: cdb.len() as u8,
        SenseInfoLength: 64,
        DataIn: SCSI_IOCTL_DATA_IN as u8,
        DataTransferLength: len as u32,
        TimeOutValue: TIMEOUT_MS / 1000,
        DataBuffer: pages.as_mut_ptr().cast(),
        SenseInfoOffset: offset_of!(Request, sense) as u32,
        ..Default::default()
    };
    if len == 0 {
        header.DataIn = SCSI_IOCTL_DATA_UNSPECIFIED as u8;
        header.DataBuffer = ptr::null_mut();
    }
    header.Cdb[..cdb.len()].copy_from_slice(cdb);
    Request {
        header,
        sense: [0; 64],
    }
}

/// The driver took the command: what the drive said, and only if that was no error its data.
fn received(request: &Request, pages: &[Page], buf: &mut [u8]) -> Result<usize, Fault> {
    // the sense data is zeros, so no reason, where the drive wrote none
    outcome(request.header.ScsiStatus, Ok(()), &request.sense)?;
    let len = buf.len().min(request.header.DataTransferLength as usize);
    for (to, from) in buf[..len].chunks_mut(size_of::<Page>()).zip(pages) {
        to.copy_from_slice(&from.0[..to.len()]);
    }
    Ok(len)
}

/// The driver did not take the command, or got no answer from the drive.
fn fault(error: io::Error) -> Fault {
    match error.raw_os_error().unwrap_or_default() as u32 {
        ERROR_INVALID_PARAMETER
        | ERROR_NOT_ENOUGH_MEMORY
        | ERROR_INSUFFICIENT_BUFFER
        | ERROR_NO_SYSTEM_RESOURCES => Fault::Size(error),
        ERROR_NOT_READY => Fault::Sense(2, 0x04, 0),
        ERROR_MEDIA_CHANGED => Fault::Sense(6, 0x28, 0),
        ERROR_NO_MEDIA_IN_DRIVE => Fault::Sense(2, 0x3A, 0),
        // it will be the same for the next command
        ERROR_ACCESS_DENIED
        | ERROR_DEVICE_NOT_CONNECTED
        | ERROR_DEVICE_REMOVED
        | ERROR_DEV_NOT_EXIST
        | ERROR_FILE_INVALID
        | ERROR_FILE_NOT_FOUND
        | ERROR_INVALID_FUNCTION
        | ERROR_INVALID_HANDLE
        | ERROR_NOT_SUPPORTED
        | ERROR_NO_SUCH_DEVICE => Fault::Os(error),
        // Timeout, reset, CRC and whatever else a bad spot can cause: the shared layer asks the drive if it happens again.
        // An unknown code taken for a dead drive would end every run at the same spot.
        _ => Fault::Lost(error.to_string()),
    }
}

#[cfg(test)]
mod tests {
    use std::time::{Duration, Instant};

    use windows_sys::Win32::Foundation::{
        ERROR_BUS_RESET, ERROR_CRC, ERROR_GEN_FAILURE, ERROR_IO_DEVICE, ERROR_OPERATION_ABORTED,
        ERROR_SEM_TIMEOUT,
    };
    use windows_sys::Win32::System::Ioctl::{
        FSCTL_DISMOUNT_VOLUME, FSCTL_LOCK_VOLUME, FSCTL_UNLOCK_VOLUME, IOCTL_STORAGE_EJECT_MEDIA,
    };

    use super::*;
    use crate::drive::DriveState;

    #[test]
    fn windows_error_table() {
        let said = |code: u32| match fault(io::Error::from_raw_os_error(code as i32)) {
            Fault::Sense(key, asc, ascq) => format!("{key:x}/{asc:x}/{ascq:x}"),
            Fault::Size(_) => "size".into(),
            Fault::Lost(_) => "lost".into(),
            Fault::Os(_) => "os".into(),
        };
        for (code, want) in [
            (ERROR_INVALID_PARAMETER, "size"),
            (ERROR_NOT_ENOUGH_MEMORY, "size"),
            (ERROR_INSUFFICIENT_BUFFER, "size"),
            (ERROR_NO_SYSTEM_RESOURCES, "size"),
            (ERROR_SEM_TIMEOUT, "lost"),
            (ERROR_IO_DEVICE, "lost"),
            (ERROR_CRC, "lost"),
            (ERROR_GEN_FAILURE, "lost"),
            (ERROR_BUS_RESET, "lost"),
            (ERROR_OPERATION_ABORTED, "lost"),
            (65_000, "lost"), // no such code: one nobody thought of must not end every run at the same spot
            (ERROR_NOT_READY, "2/4/0"),
            (ERROR_MEDIA_CHANGED, "6/28/0"),
            (ERROR_NO_MEDIA_IN_DRIVE, "2/3a/0"),
            (ERROR_DEVICE_NOT_CONNECTED, "os"),
            (ERROR_NO_SUCH_DEVICE, "os"),
            (ERROR_DEV_NOT_EXIST, "os"), // seen when a virtual drive went away
            (ERROR_ACCESS_DENIED, "os"),
        ] {
            assert_eq!(said(code), want, "{code}");
        }
    }

    #[test]
    fn request_layout() {
        let mut pages = vec![Page([0; 4096]); 2];
        let cdb = [0x28, 0, 0, 0, 0, 16, 0, 0, 3, 0];
        let r = request(&mut pages, &cdb, 6144);
        assert_eq!((r.header.Length, r.header.SenseInfoOffset), (56, 56));
        assert_eq!((r.header.CdbLength, &r.header.Cdb[..10]), (10, &cdb[..]));
        assert_eq!((r.header.DataIn, r.header.DataTransferLength), (1, 6144));
        assert_eq!(r.header.TimeOutValue, 60, "seconds");
        assert_eq!(r.header.DataBuffer, pages.as_mut_ptr().cast());
        assert_eq!(r.header.DataBuffer as usize % 4096, 0);
        // READ CD: longer command, and an answer that ends in the middle of a page
        let cdb = [0xBE, 0, 0, 0, 0, 75, 0, 0, 1, 0xF8, 0, 0];
        let r = request(&mut pages, &cdb, 2352);
        assert_eq!((r.header.CdbLength, &r.header.Cdb[..12]), (12, &cdb[..]));
        assert_eq!((r.header.DataIn, r.header.DataTransferLength), (1, 2352));
        // and for as much of a film as one command brings
        let mut long = vec![Page([0; 4096]); 15];
        let r = request(&mut long, &cdb, 26 * 2352);
        assert_eq!((r.header.DataIn, r.header.DataTransferLength), (1, 61_152));
        let r = request(&mut [], &[0; 6], 0);
        assert_eq!((r.header.DataIn, r.header.DataTransferLength), (2, 0));
        assert!(r.header.DataBuffer.is_null());
    }

    /// What the driver leaves behind after a read into two pages full of old data.
    fn answered(status: u8, sense: &[u8], len: u32, buf: &mut [u8]) -> Result<usize, String> {
        let mut pages = vec![Page([7; 4096]); 2];
        let mut r = request(&mut pages, &[0x28; 10], buf.len());
        r.header.ScsiStatus = status;
        r.header.DataTransferLength = len;
        r.sense[..sense.len()].copy_from_slice(sense);
        received(&r, &pages, buf).map_err(|f| f.to_string())
    }

    #[test]
    fn failed_command_leaves_the_buffer_alone() {
        let mut buf = [1; 6144];
        let sense = [0x70, 0, 3, 0, 0, 0, 0, 10, 0, 0, 0, 0, 0x11, 5];
        let result = answered(2, &sense, 6144, &mut buf);
        assert_eq!(result, Err("sense 3/11/05".into()));
        assert!(answered(2, &[], 6144, &mut buf).is_err(), "no reason given");
        // Windows itself refuses: a file is no drive
        let path = std::env::temp_dir().join(format!("ripper-spti-{}", std::process::id()));
        let file = File::create(&path).unwrap();
        assert!(send(&file, &mut Vec::new(), &[0x28; 10], &mut buf).is_err());
        drop(file);
        std::fs::remove_file(path).unwrap();
        assert_eq!(buf, [1; 6144]);
    }

    #[test]
    fn a_short_answer_reports_its_length() {
        let mut buf = [1; 6144];
        assert_eq!(answered(0, &[], 5000, &mut buf), Ok(5000));
        assert!(buf[..5000].iter().all(|b| *b == 7) && buf[5000..].iter().all(|b| *b == 1));
        assert_eq!(answered(0, &[], 0, &mut buf), Ok(0));
        // one whole CD sector, and a driver that cuts it to its data
        assert_eq!(answered(0, &[], 2352, &mut [1; 2352]), Ok(2352));
        assert_eq!(answered(0, &[], 2048, &mut [1; 2352]), Ok(2048));
        // never more than was asked for, whatever the driver says
        assert_eq!(answered(0, &[], u32::MAX, &mut buf), Ok(6144));
        assert_eq!(buf, [7; 6144]);
    }

    /// Vendor, product and serial number at the given places, the texts from byte 40 on.
    fn descriptor(offsets: [u32; 3], texts: &[u8]) -> Vec<u8> {
        let mut d = vec![0; 40];
        for (field, at) in [12, 16, 24].into_iter().zip(offsets) {
            d[field..field + 4].copy_from_slice(&at.to_le_bytes());
        }
        d.extend(texts);
        d
    }

    #[test]
    fn descriptor_texts() {
        let names = |offsets, texts: &[u8]| {
            let (drive, place) = identify('E', &descriptor(offsets, texts));
            assert_eq!((drive.dev, place), (r"\\.\E:".into(), "E".into()));
            (drive.model, drive.id)
        };
        let texts = b"Slimtype\0DVD A  DS8A4S  \0  1234 5\0";
        let model = "Slimtype DVD A  DS8A4S";
        assert_eq!(
            names([40, 49, 65], texts),
            (model.into(), "Slimtype_DVD_A__DS8A4S:1234_5".into())
        );
        // 0, or a place behind the end: the letter has to do
        for serial in [0, 75, 76, u32::MAX] {
            let want = (model.into(), "Slimtype_DVD_A__DS8A4S:E".into());
            assert_eq!(names([40, 49, serial], texts), want, "{serial}");
        }
        assert_eq!(names([0, 49, 0], texts).0, "DVD A  DS8A4S");
        // not terminated, no text at all, and one that the server would refuse
        assert_eq!(
            names([0, 40, 0], b"Drive"),
            ("Drive".into(), "Drive:E".into())
        );
        assert_eq!(
            names([0, 40, 43], b"D\0\0 \x01\0"),
            ("D".into(), "D:E".into())
        );
        // it goes into the log
        assert_eq!(names([0, 40, 0], b"D\r\nVD\x1b[2J\0").0, "DVD[2J");
        let id = names([40, 40, 40], &[b'x'; 900]).1;
        assert!(id.len() < 198, "{id}");
    }

    #[test]
    fn a_drive_that_will_not_name_itself_is_still_listed() {
        for silent in [&[][..], &[0; 8], &descriptor([0; 3], b"")] {
            let (drive, _) = identify('D', silent);
            assert_eq!(drive.model, "CD/DVD drive D:");
            assert_eq!(drive.id, "CD/DVD_drive_D::D");
            assert_eq!(drive.dev, Path::new(r"\\.\D:"));
        }
        assert!(super::descriptor('?').is_err());
        list(Path::new("")); // whatever this computer has, it does not fail
    }

    #[test]
    fn a_drive_that_stops_answering_keeps_its_name() {
        let failed = || Err(io::Error::from_raw_os_error(ERROR_GEN_FAILURE as i32));
        let mut known = BTreeMap::new();
        remember(&mut known, vec![('D', Ok(vec![1])), ('E', failed())]);
        remember(&mut known, vec![('D', failed()), ('E', Ok(vec![2]))]);
        assert_eq!(known, [('D', vec![1]), ('E', vec![2])].into());
        remember(&mut known, vec![('E', Ok(vec![3]))]);
        remember(&mut known, vec![('D', failed()), ('E', failed())]); // another drive may be D now
        assert_eq!(known, [('D', vec![]), ('E', vec![3])].into());
    }

    // The rest checks nothing: it prints what Windows and its drives answer, for wintest/drive.ps1 and for a real drive.
    // `ripper_core-….exe --ignored --nocapture --exact drive::windows::tests::probe` (it names the drive's serial number).
    // PROBE_DRIVE is one drive (`\\.\D:`), also if `list` does not find it.

    fn var(name: &str) -> Option<String> {
        std::env::var(name).ok()
    }

    fn by_hand(dev: String) -> DriveId {
        DriveId {
            id: "by hand".into(),
            model: String::new(),
            dev: dev.into(),
        }
    }

    fn open_as(dev: &Path, read: bool, write: bool) -> io::Result<File> {
        let mut options = OpenOptions::new();
        options.share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE);
        match (read, write) {
            (false, false) => options.access_mode(0),
            _ => options.read(read).write(write),
        }
        .open(dev)
    }

    /// Windows' code, and the driver's own that it was made from.
    fn codes(e: &io::Error) -> String {
        #[link(name = "ntdll")]
        unsafe extern "system" {
            safe fn RtlGetLastNtStatus() -> i32;
        }
        let status = RtlGetLastNtStatus();
        format!("windows error {e}, NTSTATUS {status:#010x}")
    }

    /// One command and its answer as it came.
    fn raw(file: &File, cdb: &[u8], len: usize) -> String {
        let hex = |b: &[u8]| b.iter().map(|b| format!("{b:02x}")).collect::<String>();
        let mut pages = Vec::new();
        match pass_through(file, &mut pages, cdb, len) {
            Err(e) => codes(&e),
            Ok(r) => {
                let (h, page) = (r.header, pages.first().map_or(&[][..], |p| &p.0));
                let got = (h.DataTransferLength as usize).min(len).min(48);
                format!(
                    "status {} bytes {} of {len} sense[{}] {} data {}",
                    h.ScsiStatus,
                    h.DataTransferLength,
                    h.SenseInfoLength,
                    hex(&r.sense[..18]),
                    hex(&page[..got])
                )
            }
        }
    }

    fn read10(lba: u32, count: u16) -> ([u8; 10], usize) {
        let ([a, b, c, d], [e, f]) = (lba.to_be_bytes(), count.to_be_bytes());
        ([0x28, 0, a, b, c, d, 0, e, f, 0], usize::from(count) * 2048)
    }

    #[test]
    #[ignore = "prints, checks nothing"]
    fn probe() {
        // SAFETY: as in `list`.
        println!("letters {:#x}", unsafe { GetLogicalDrives() });
        let mut drives = list(Path::new(""));
        println!("list {drives:?}");
        if let Some(dev) = var("PROBE_DRIVE") {
            drives = vec![by_hand(dev)];
        }
        let commands: [(&str, &[u8], usize); 13] = [
            ("TEST UNIT READY", &[0; 6], 0),
            ("INQUIRY", &[0x12, 0, 0, 0, 36, 0], 36),
            ("GET CONFIGURATION", &[0x46, 0, 0, 0, 0, 0, 0, 0, 8, 0], 8),
            ("READ CAPACITY", &[0x25, 0, 0, 0, 0, 0, 0, 0, 0, 0], 8),
            ("READ TOC", &[0x43, 0, 0, 0, 0, 0, 1, 0x20, 0, 0], 8192),
            ("READ TOC full", &[0x43, 2, 2, 0, 0, 0, 1, 0x20, 0, 0], 8192),
            ("DISC INFORMATION", &[0x51, 0, 0, 0, 0, 0, 0, 0, 34, 0], 34),
            ("TRACK INFORMATION", &[0x52, 1, 0, 0, 0, 1, 0, 0, 36, 0], 36),
            (
                "DISC STRUCTURE",
                &[0xAD, 0, 0, 0, 0, 0, 0, 1, 0, 8, 0, 0],
                8,
            ),
            ("MODE SENSE 2A", &[0x5A, 0, 0x2A, 0, 0, 0, 0, 0, 64, 0], 64),
            (
                "SET CD SPEED 4x",
                &[0xBB, 0, 2, 0xC2, 0xFF, 0xFF, 0, 0, 0, 0, 0, 0],
                0,
            ),
            (
                "SET CD SPEED max",
                &[0xBB, 0, 0xFF, 0xFF, 0xFF, 0xFF, 0, 0, 0, 0, 0, 0],
                0,
            ),
            (
                "READ CD",
                &[0xBE, 0, 0, 0, 0, 16, 0, 0, 1, 0xF8, 0, 0],
                2352,
            ),
        ];
        for d in &drives {
            if let Some(letter) = d.dev.to_string_lossy().chars().nth(4) {
                match super::descriptor(letter) {
                    Ok(answer) => println!("descriptor {letter}: {answer:02x?}"),
                    Err(e) => println!("descriptor {letter}: {}", codes(&e)),
                }
            }
            for (read, write) in [(false, false), (true, false), (false, true), (true, true)] {
                println!("== {} read {read} write {write}", d.dev.display());
                let file = match open_as(&d.dev, read, write) {
                    Ok(file) => file,
                    Err(e) => {
                        println!("open: {}", codes(&e));
                        continue;
                    }
                };
                let timed = |name: &str, cdb: &[u8], len| {
                    let start = Instant::now();
                    let answer = raw(&file, cdb, len);
                    println!("{name}: {answer} ({} ms)", start.elapsed().as_millis());
                };
                let (cdb, len) = read10(16, 1);
                timed("READ(10)", &cdb, len);
                if !(read && write) {
                    continue;
                }
                for (name, cdb, len) in commands {
                    timed(name, cdb, len);
                }
                for count in [32, 33, 64, 65, 128, 256, 512, 2048] {
                    let (cdb, len) = read10(16, count);
                    timed(&format!("READ(10) of {count}"), &cdb, len);
                }
                let (cdb, len) = read10(0x00FF_FFFF, 1);
                timed("READ(10) past the end", &cdb, len);
            }
            match open(d) {
                Ok(mut drive) => {
                    println!("state {:?} info {:?}", drive.state(), drive.info());
                    println!("faults {:?}", drive.faults);
                }
                Err(e) => println!("open: {}", codes(&e)),
            }
        }
    }

    /// Holds PROBE_DRIVE for PROBE_SECONDS and reads on, with PROBE_PAUSE ms between two reads: what do an eject, an unplug or
    /// another program's lock look like?
    #[test]
    #[ignore = "prints, checks nothing"]
    fn probe_watch() {
        let number = |name| var(name).map_or(0, |s| s.parse().unwrap());
        let dev = var("PROBE_DRIVE").expect("PROBE_DRIVE");
        let file = match open_as(Path::new(&dev), true, true) {
            Ok(file) => file,
            Err(e) => return println!("open: {}", codes(&e)),
        };
        let (start, mut last) = (Instant::now(), String::new());
        for n in 0u32.. {
            if start.elapsed() > Duration::from_secs(number("PROBE_SECONDS")) {
                return println!("{n} reads");
            }
            let (cdb, len) = read10(n % 400 * 32, 32);
            let (at, read) = (start.elapsed().as_millis(), raw(&file, &cdb, len));
            let read = read.split(" data ").next().unwrap().to_owned();
            let ready = raw(&file, &[0; 6], 0);
            let now = format!(
                "read {read}; ready {ready}; list {}",
                list(Path::new("")).len()
            );
            if now != last {
                println!("{at} ms: {now}");
                last = now;
            }
            std::thread::sleep(Duration::from_millis(number("PROBE_PAUSE")));
        }
    }

    /// What the agent does with PROBE_DRIVE while there is nothing to read, for PROBE_SECONDS.
    #[test]
    #[ignore = "prints, checks nothing"]
    fn probe_idle() {
        let id = by_hand(var("PROBE_DRIVE").expect("PROBE_DRIVE"));
        let seconds = var("PROBE_SECONDS").map_or(0, |s| s.parse().unwrap());
        let (start, mut last, mut kept) = (Instant::now(), String::new(), None);
        while start.elapsed() < Duration::from_secs(seconds) {
            let now = match kept.take().map_or_else(|| open(&id), Ok) {
                Ok(mut drive) => {
                    let state = drive.state();
                    drive.release();
                    if state != DriveState::Error {
                        kept = Some(drive);
                    }
                    format!("state {state:?}")
                }
                Err(e) => format!("open: {}", codes(&e)),
            };
            if now != last {
                println!("{} ms: {now}", start.elapsed().as_millis());
                last = now;
            }
            std::thread::sleep(Duration::from_millis(500));
        }
    }

    /// Locks PROBE_DRIVE for PROBE_SECONDS as a burning program does, and with PROBE_EJECT then ejects as Explorer does.
    #[test]
    #[ignore = "prints, checks nothing"]
    fn probe_lock() {
        let dev = var("PROBE_DRIVE").expect("PROBE_DRIVE");
        let file = match open_as(Path::new(&dev), true, true) {
            Ok(file) => file,
            Err(e) => return println!("open: {}", codes(&e)),
        };
        let control = |name: &str, code: u32| {
            let mut len = 0;
            // SAFETY: the handle is open, and these codes take and return no data; `len` outlives the call.
            let done = unsafe {
                DeviceIoControl(
                    file.as_raw_handle(),
                    code,
                    ptr::null(),
                    0,
                    ptr::null_mut(),
                    0,
                    &raw mut len,
                    ptr::null_mut(),
                )
            };
            match done {
                0 => println!("{name}: {}", codes(&io::Error::last_os_error())),
                _ => println!("{name}: ok"),
            }
        };
        control("lock", FSCTL_LOCK_VOLUME);
        let seconds = var("PROBE_SECONDS").map_or(0, |s| s.parse().unwrap());
        std::thread::sleep(Duration::from_secs(seconds));
        if var("PROBE_EJECT").is_some() {
            control("dismount", FSCTL_DISMOUNT_VOLUME);
            control("eject", IOCTL_STORAGE_EJECT_MEDIA);
        }
        control("unlock", FSCTL_UNLOCK_VOLUME);
    }
}
