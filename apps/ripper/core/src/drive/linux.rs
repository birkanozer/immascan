//! Optical drives on Linux: commands go through SG_IO.
use std::ffi::c_void;
use std::fs::{self, File, OpenOptions};
use std::io;
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};

use super::mmc::{Fault, MmcDrive, TIMEOUT_MS, outcome, sense_codes};
use super::{DriveId, distinct};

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
    distinct(found)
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

pub fn open(id: &DriveId) -> io::Result<MmcDrive> {
    // The kernel lets an ordinary user set the speed only on a writable descriptor.
    let open = |write| {
        OpenOptions::new()
            .read(true)
            .write(write)
            .custom_flags(libc::O_NONBLOCK)
            .open(&id.dev)
    };
    let file = open(true).or_else(|_| open(false))?;
    Ok(MmcDrive::new(move |cdb: &[u8], buf: &mut [u8]| {
        sg_io(&file, cdb, buf)
    }))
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
        return Err(refused(error));
    }
    answer(header.status, host, driver, sense)?;
    Ok(buf.len() - (header.resid.max(0) as usize).min(buf.len()))
}

/// The kernel did not take the command.
fn refused(error: io::Error) -> Fault {
    match error.raw_os_error() {
        Some(libc::EINVAL | libc::ENOMEM | libc::EIO) => Fault::Size(error),
        _ => Fault::Os(error),
    }
}

/// What the kernel says about a command that was sent.
fn answer(status: u8, host: u16, driver: u16, sense: &[u8]) -> Result<(), Fault> {
    const SENSE_PRESENT: u16 = 8; // a flag older kernels set in the driver status
    let lost =
        || format!("no answer from the drive (status {status}, host {host}, driver {driver})");
    // the driver status counts only if the drive gave no reason of its own
    let arrived = host == 0 && (driver & !SENSE_PRESENT == 0 || sense_codes(sense).is_some());
    let delivered = if arrived { Ok(()) } else { Err(lost()) };
    outcome(status, delivered, sense).map_err(|fault| match fault {
        Fault::Lost(_) => Fault::Lost(lost()), // the log needs all three
        fault => fault,
    })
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
    use super::super::ReadError;
    use super::super::mmc::sense_error;
    use super::*;

    fn mapped(status: u8, host: u16, driver: u16, sense: &[u8]) -> Result<(), ReadError> {
        answer(status, host, driver, sense).map_err(|f| match f {
            Fault::Sense(key, asc, _) => sense_error(key, asc),
            Fault::Lost(e) => ReadError::Device(e),
            Fault::Size(e) | Fault::Os(e) => ReadError::Device(e.to_string()),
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

    #[test]
    fn a_corrected_error_is_good_data_whatever_the_driver_status() {
        let corrected = [0x72, 1, 0x17, 1, 0, 0, 0, 0];
        assert_eq!(mapped(2, 0, 6, &corrected), Ok(()));
        let lost = "no answer from the drive (status 2, host 7, driver 8)";
        let want = Err(ReadError::Device(lost.into()));
        assert_eq!(mapped(2, 7, 8, &corrected), want);
    }

    #[test]
    fn linux_codes_that_mean_too_large() {
        let fault = |code| refused(io::Error::from_raw_os_error(code));
        for code in [libc::EINVAL, libc::ENOMEM, libc::EIO] {
            assert!(matches!(fault(code), Fault::Size(_)), "{code}");
        }
        for code in [libc::EACCES, libc::ENODEV] {
            assert!(matches!(fault(code), Fault::Os(_)), "{code}");
        }
    }
}
