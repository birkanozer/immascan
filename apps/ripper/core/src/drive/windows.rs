//! Optical drives on Windows: commands go through SCSI pass-through (SPTI). An ordinary user may do that, but only when
//! signed in at the computer itself and with a handle for reading and writing.
use std::fs::{File, OpenOptions};
use std::io;
use std::mem::offset_of;
use std::os::windows::fs::OpenOptionsExt;
use std::os::windows::io::AsRawHandle;
use std::path::Path;
use std::ptr;

use windows_sys::Win32::Foundation::{
    ERROR_BUS_RESET, ERROR_CRC, ERROR_GEN_FAILURE, ERROR_INSUFFICIENT_BUFFER,
    ERROR_INVALID_PARAMETER, ERROR_IO_DEVICE, ERROR_MEDIA_CHANGED, ERROR_NO_MEDIA_IN_DRIVE,
    ERROR_NO_SYSTEM_RESOURCES, ERROR_NOT_ENOUGH_MEMORY, ERROR_NOT_READY, ERROR_SEM_TIMEOUT,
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

use super::mmc::{Fault, MmcDrive, TIMEOUT_MS, outcome};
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
    let found = ('A'..='Z')
        .enumerate()
        .filter(|(n, _)| letters >> n & 1 == 1)
        .map(|(_, letter)| letter)
        .filter(is_cd)
        .map(|letter| identify(letter, &descriptor(letter).unwrap_or_default()))
        .collect();
    distinct(found)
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
        let text: String = String::from_utf8_lossy(text).chars().take(64).collect();
        Some(
            text.trim_matches(|c: char| c.is_whitespace() || c.is_control())
                .to_owned(),
        )
        .filter(|t| !t.is_empty())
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

pub fn open(id: &DriveId) -> io::Result<MmcDrive> {
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE)
        .open(&id.dev)?;
    let mut pages = Vec::new();
    Ok(MmcDrive::new(Box::new(move |cdb, buf| {
        send(&file, &mut pages, cdb, buf)
    })))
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
    // nothing of the answer before this one may be taken for this one's
    pages.clear();
    pages.resize(buf.len().div_ceil(size_of::<Page>()), Page([0; 4096]));
    let mut request = request(pages, cdb, buf.len());
    let (size, mut len) = (size_of::<Request>() as u32, 0);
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
            &raw mut len,
            ptr::null_mut(),
        )
    };
    if done == 0 {
        return Err(fault(io::Error::last_os_error()));
    }
    received(&request, pages, buf)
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
        // A bad spot can cause these; the shared layer asks the drive if it happens again. GEN_FAILURE too: a drive that is
        // gone answers the next command with another code, but a spot taken for a dead drive would end the run.
        ERROR_SEM_TIMEOUT | ERROR_IO_DEVICE | ERROR_CRC | ERROR_GEN_FAILURE | ERROR_BUS_RESET => {
            Fault::Lost(error.to_string())
        }
        ERROR_NOT_READY => Fault::Sense(2, 0x04, 0),
        ERROR_MEDIA_CHANGED => Fault::Sense(6, 0x28, 0),
        ERROR_NO_MEDIA_IN_DRIVE => Fault::Sense(2, 0x3A, 0),
        _ => Fault::Os(error),
    }
}

#[cfg(test)]
mod tests {
    use windows_sys::Win32::Foundation::{
        ERROR_ACCESS_DENIED, ERROR_DEVICE_NOT_CONNECTED, ERROR_NO_SUCH_DEVICE,
    };

    use super::*;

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
            (ERROR_NOT_READY, "2/4/0"),
            (ERROR_MEDIA_CHANGED, "6/28/0"),
            (ERROR_NO_MEDIA_IN_DRIVE, "2/3a/0"),
            (ERROR_DEVICE_NOT_CONNECTED, "os"),
            (ERROR_NO_SUCH_DEVICE, "os"),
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
}
