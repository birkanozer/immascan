//! What a real Mac does with an optical drive and with a program that has no paid signature (m39 t01). Not part of any
//! release: `apps/ripper/mactest/probe.sh` packs it, `apps/ripper/mactest/probe.md` tells its user what to do.
//! It writes one file, on the Desktop, and never to the disc. The file must stay free of personal data: no serial number,
//! no disc or folder name, no typed address, no error text of the system, only codes and numbers.
//! `--check [diskN]` is for CI: no questions, no drive; unmounts the given disc image.

#[cfg(not(target_os = "macos"))]
fn main() {
    eprintln!("only for macOS");
}

#[cfg(target_os = "macos")]
fn main() {
    mac::main();
}

#[cfg(target_os = "macos")]
mod mac {
    use std::cell::Cell;
    use std::ffi::{CStr, CString, c_void};
    use std::fmt::Write as _;
    use std::fs::File;
    use std::io::{ErrorKind, Write as _};
    use std::net::{TcpStream, ToSocketAddrs};
    use std::panic::{AssertUnwindSafe, catch_unwind};
    use std::process::Command;
    use std::ptr::{self, NonNull};
    use std::sync::mpsc;
    use std::thread::sleep;
    use std::time::{Duration, Instant};

    use block2::RcBlock;
    use objc2::runtime::Bool;
    use objc2_core_foundation::{
        CFDictionary, CFMutableDictionary, CFNumber, CFRetained, CFRunLoop, CFString, CFType,
        CFUUID, CFUUIDBytes, kCFRunLoopDefaultMode,
    };
    use objc2_disk_arbitration::{DADisk, DADissenter, DASession, kDADiskUnmountOptionWhole};
    use objc2_foundation::{NSBundle, NSError};
    use objc2_io_kit::{
        IOCFPlugInInterface, IOCreatePlugInInterfaceForService, IODestroyPlugInInterface,
        IOIteratorNext, IOObjectCopyClass, IOObjectRelease, IORegistryEntrySearchCFProperty,
        IOServiceGetMatchingServices, IOServiceMatching, io_object_t, kIORegistryIterateParents,
        kIORegistryIterateRecursively,
    };
    use objc2_user_notifications::{
        UNAuthorizationOptions, UNNotificationSettings, UNUserNotificationCenter,
    };
    use ripper_core::drive::macos::*;

    const SECTOR: usize = 2048;

    pub fn main() {
        let args: Vec<String> = std::env::args().skip(1).collect();
        let check = args.first().is_some_and(|a| a == "--check");
        if !check && !welcome() {
            return;
        }
        let mut report = Report::create();
        let run = AssertUnwindSafe(|| {
            system(&mut report);
            if check {
                checks(&mut report, args.get(1).map(String::as_str));
            } else {
                drive(&mut report);
                network(&mut report);
                // last: an Objective-C exception in there would end the program
                notifications(&mut report);
            }
        });
        let failed = catch_unwind(run).is_err();
        if failed {
            report.line("STOPPED by an error in this program");
        }
        report.line("");
        report.line("--- End. Please send this text back. ---");
        if !check {
            report.hand_over();
        }
        std::process::exit(failed.into());
    }

    fn welcome() -> bool {
        ask(
            "This program asks your CD/DVD drive a few questions for ImmaScan. It takes about 3 minutes.\n\n\
             It writes nothing to the disc. It makes one text file on your Desktop with the \
             answers; macOS may ask whether it may use the Desktop: choose Allow.\n\n\
             Before you start: connect the drive, put in a CD or DVD with files on it, wait until you see it in \
             Finder, and close everything that uses it.",
            &["Stop", "Start"],
        ) == "Start"
    }

    // ---- the answer file ----

    struct Report {
        text: String,
        file: Option<File>,
        name: String,
    }

    impl Report {
        /// Never over a file that is there.
        fn create() -> Self {
            let mut report = Self {
                text: String::new(),
                file: None,
                name: "immascan-probe.txt".into(),
            };
            let desktop = std::env::home_dir().unwrap_or_default().join("Desktop");
            for n in 2..100 {
                match File::create_new(desktop.join(&report.name)) {
                    Ok(file) => report.file = Some(file),
                    Err(e) if e.kind() == ErrorKind::AlreadyExists => {
                        report.name = format!("immascan-probe-{n}.txt");
                        continue;
                    }
                    Err(e) => report.line(&format!("answer file: {}", io_code(&e))),
                }
                break;
            }
            report.line("ImmaScan drive check, version 1");
            report
        }

        fn line(&mut self, line: &str) {
            println!("{line}");
            self.text += line;
            self.text.push('\n');
            // written at once: the answers so far count even if the program or the Mac stops
            if let Some(file) = &mut self.file {
                let _ = writeln!(file, "{line}");
            }
        }

        fn hand_over(&self) {
            if self.file.is_some() {
                let text = format!(
                    "Done, thank you.\n\nThe answers are in the file \"{}\" on your Desktop. Open it, select \
                     everything, copy it, and send this text back.",
                    self.name
                );
                ask(&text, &["OK"]);
            } else {
                let text = "Done, thank you.\n\nmacOS did not let this program write to your Desktop, so the answers \
                            are here. Click into the field, press Command-A and Command-C, and send this text back.";
                ask_text(text, &self.text);
            }
        }
    }

    // ---- windows: osascript, which needs no permission for its own dialogs ----

    /// The button that was pressed; nothing when the window could not be shown.
    fn ask(text: &str, buttons: &[&str]) -> String {
        let script = "on run argv\nactivate\nset b to items 2 thru -1 of argv\n\
                      set r to display dialog (item 1 of argv) with title \"ImmaScan drive check\" buttons b \
                      default button (count of b)\nreturn button returned of r\nend run";
        osascript(script, text, buttons)
    }

    fn ask_text(text: &str, filled_in: &str) -> String {
        let script = "on run argv\nactivate\nset r to display dialog (item 1 of argv) with title \
                      \"ImmaScan drive check\" default answer (item 2 of argv) buttons {\"OK\"} default button 1\n\
                      return text returned of r\nend run";
        osascript(script, text, &[filled_in])
    }

    fn osascript(script: &str, text: &str, rest: &[&str]) -> String {
        let out = Command::new("/usr/bin/osascript")
            .args(["-e", script, text])
            .args(rest)
            .output();
        out.map(|o| String::from_utf8_lossy(&o.stdout).trim().to_owned())
            .unwrap_or_default()
    }

    // ---- 0: the Mac ----

    fn system(report: &mut Report) {
        let said = |program: &str, arg: &str| {
            let out = Command::new(program).arg(arg).output();
            out.map(|o| String::from_utf8_lossy(&o.stdout).trim().to_owned())
                .unwrap_or_default()
        };
        report.line(&format!(
            "macOS {} ({}), {}, program {}",
            said("/usr/bin/sw_vers", "-productVersion"),
            said("/usr/bin/sw_vers", "-buildVersion"),
            said("/usr/bin/uname", "-m"),
            std::env::consts::ARCH,
        ));
        // SAFETY: takes nothing and cannot fail.
        let root = unsafe { libc::geteuid() } == 0;
        report.line(&format!(
            "runs as {}",
            if root { "root" } else { "an ordinary user" }
        ));
        // a copy that macOS runs from a hidden place: happens to quarantined programs
        let path = std::env::current_exe().unwrap_or_default();
        report.line(&format!(
            "moved aside by macOS: {}",
            yes(path.to_string_lossy().contains("/AppTranslocation/"))
        ));
    }

    fn yes(is: bool) -> &'static str {
        if is { "yes" } else { "no" }
    }

    // ---- 1: is the drive there ----

    /// One entry of the I/O registry.
    struct Service(io_object_t);

    impl Drop for Service {
        fn drop(&mut self) {
            IOObjectRelease(self.0);
        }
    }

    impl Service {
        /// The property of this entry, or the first one found below (or above) it.
        fn search(&self, key: &'static str, above: bool) -> Option<CFRetained<CFType>> {
            let mut plane = [0; 128];
            for (to, from) in plane.iter_mut().zip(b"IOService") {
                *to = *from as _;
            }
            let options =
                kIORegistryIterateRecursively | if above { kIORegistryIterateParents } else { 0 };
            // SAFETY: a live registry entry; plane (with its zero) and key are only read.
            unsafe {
                let key = CFString::from_static_str(key);
                IORegistryEntrySearchCFProperty(self.0, &mut plane, Some(&key), None, options)
            }
        }

        fn text(&self, dictionary: &'static str, key: &'static str) -> Option<String> {
            let found = self
                .search(dictionary, true)?
                .downcast::<CFDictionary>()
                .ok()?;
            // SAFETY: dictionaries from the registry have texts as keys and Core Foundation objects as values.
            let found = unsafe { found.cast_unchecked::<CFString, CFType>() };
            let value = found.get(&CFString::from_static_str(key))?;
            Some(value.downcast_ref::<CFString>()?.to_string())
        }

        /// "disk4", when a disc is in the drive.
        fn disk(&self) -> Option<String> {
            let name = self.search("BSD Name", false)?;
            let name = name.downcast_ref::<CFString>()?.to_string();
            let digits = name.strip_prefix("disk")?;
            digits.bytes().all(|b| b.is_ascii_digit()).then_some(name)
        }
    }

    fn services(matching: CFRetained<CFDictionary>) -> Vec<Service> {
        let mut iterator = 0;
        // SAFETY: `iterator` outlives the call; port 0 is the default one.
        let result = unsafe { IOServiceGetMatchingServices(0, Some(matching), &mut iterator) };
        if result != 0 {
            return Vec::new();
        }
        let iterator = Service(iterator);
        let mut found = Vec::new();
        loop {
            match IOIteratorNext(iterator.0) {
                0 => return found,
                entry => found.push(Service(entry)),
            }
        }
    }

    fn drives() -> Vec<Service> {
        let text = CFString::from_static_str;
        let wanted = CFDictionary::from_slices(
            &[&*text("SCSITaskDeviceCategory")],
            &[&*text("SCSITaskAuthoringDevice")],
        );
        let matching =
            CFDictionary::from_slices(&[&*text("IOPropertyMatch")], &[wanted.as_opaque()]);
        // SAFETY: only forgets the types of keys and values.
        services(unsafe { CFRetained::cast_unchecked(matching) })
    }

    fn of_class(class: &CStr) -> usize {
        // SAFETY: the name ends with a zero and is only read.
        let matching: Option<CFRetained<CFMutableDictionary>> =
            unsafe { IOServiceMatching(class.as_ptr()) };
        // SAFETY: a mutable dictionary is a dictionary.
        matching.map_or(0, |m| {
            services(unsafe { CFRetained::cast_unchecked(m) }).len()
        })
    }

    /// Letters, digits and signs only: the names come from the device.
    fn plain(text: Option<String>) -> String {
        let text = text.unwrap_or_else(|| "(none)".into());
        text.chars()
            .filter(|c| (' '..='~').contains(c))
            .take(40)
            .collect::<String>()
            .trim()
            .into()
    }

    fn describe(report: &mut Report, n: usize, drive: &Service) {
        let class = IOObjectCopyClass(drive.0).map(|c| c.to_string());
        let known = |key| drive.text("Device Characteristics", key);
        report.line(&format!(
            "drive {n}: class {}, vendor {}, product {}, revision {}",
            plain(class),
            plain(known("Vendor Name")),
            plain(known("Product Name")),
            plain(known("Product Revision Level")),
        ));
        let length = |text: Option<String>| {
            text.map_or("none".into(), |t| {
                format!("there, {} characters", t.trim().chars().count())
            })
        };
        let usb = drive.search("USB Serial Number", true);
        let usb = usb.and_then(|s| s.downcast_ref::<CFString>().map(|s| s.to_string()));
        let place = drive.search("locationID", true);
        let place = place.is_some_and(|p| p.downcast_ref::<CFNumber>().is_some());
        report.line(&format!(
            "  bus {}, serial number (drive) {}, serial number (USB) {}, USB place {}, disc in it: {}",
            plain(drive.text("Protocol Characteristics", "Physical Interconnect")),
            length(known("Serial Number")),
            length(usb),
            yes(place),
            yes(drive.disk().is_some()),
        ));
    }

    /// Every volume of this disc that is mounted now. New file systems may put a word before the device name.
    fn mounted(disk: &str) -> bool {
        let mut list: *mut libc::statfs = ptr::null_mut();
        // SAFETY: `list` is set to memory of the C library that stays valid until the next call; one thread uses it.
        let count = unsafe { libc::getmntinfo(&mut list, libc::MNT_NOWAIT) };
        (0..usize::try_from(count).unwrap_or(0)).any(|n| {
            // SAFETY: `n` is below the count that came with the list; the name ends with a zero.
            let from = unsafe { CStr::from_ptr((*list.add(n)).f_mntfromname.as_ptr()) };
            let from = from.to_string_lossy();
            from.match_indices(disk)
                .any(|(at, _)| !from[at + disk.len()..].starts_with(|c: char| c.is_ascii_digit()))
        })
    }

    // ---- 2: commands ----

    /// The interfaces of one drive, given back in reverse order.
    struct Interfaces {
        plug_in: *mut *mut IOCFPlugInInterface,
        mmc: *mut *mut MMCDeviceInterface,
        device: *mut *mut SCSITaskDeviceInterface,
        exclusive: bool,
    }

    impl Drop for Interfaces {
        fn drop(&mut self) {
            self.give_back();
            // SAFETY: each pointer is null or came from the system with one reference of ours, used here for the last time.
            unsafe {
                if !self.device.is_null() {
                    ((**self.device).Release)(self.device.cast());
                }
                if !self.mmc.is_null() {
                    ((**self.mmc).Release)(self.mmc.cast());
                }
                if !self.plug_in.is_null() {
                    IODestroyPlugInInterface(self.plug_in);
                }
            }
        }
    }

    impl Interfaces {
        fn open(service: &Service, report: &mut Report) -> Option<Self> {
            let id = |bytes: CFUUIDBytes| CFUUID::from_uuid_bytes(None, bytes);
            let (kind, wanted) = (
                id(kIOMMCDeviceUserClientTypeID)?,
                id(kIOCFPlugInInterfaceID)?,
            );
            let mut all = Self {
                plug_in: ptr::null_mut(),
                mmc: ptr::null_mut(),
                device: ptr::null_mut(),
                exclusive: false,
            };
            let mut score = 0;
            // SAFETY: a live registry entry, two ids of the interface asked for, and room for the two answers.
            let result = unsafe {
                IOCreatePlugInInterfaceForService(
                    service.0,
                    Some(&kind),
                    Some(&wanted),
                    &mut all.plug_in,
                    &mut score,
                )
            };
            if result != 0 || all.plug_in.is_null() {
                report.line(&format!("open the drive: {}", name(result)));
                return None;
            }
            let mut mmc: *mut c_void = ptr::null_mut();
            // SAFETY: the plug-in is live; the id is that of the table type `mmc` is used with.
            let result = unsafe {
                let query = (**all.plug_in).QueryInterface?;
                query(all.plug_in.cast(), kIOMMCDeviceInterfaceID, &mut mmc)
            };
            all.mmc = mmc.cast();
            if !all.mmc.is_null() {
                // SAFETY: the interface is live; the answer is null or a reference of ours.
                all.device = unsafe { ((**all.mmc).GetSCSITaskDeviceInterface)(all.mmc.cast()) };
            }
            let ok = !all.device.is_null();
            report.line(&format!(
                "open the drive: {}",
                if ok { "ok".into() } else { name(result) }
            ));
            ok.then_some(all)
        }

        /// TEST UNIT READY the way that needs no exclusive access.
        fn ready(&self) -> Answer {
            let mut answer = Answer {
                response: kSCSIServiceResponse_TASK_COMPLETE,
                ..Answer::default()
            };
            // SAFETY: the interface is live, both buffers outlive the call.
            answer.result = unsafe {
                ((**self.mmc).TestUnitReady)(self.mmc.cast(), &mut answer.status, &mut answer.sense)
            };
            answer
        }

        fn claim(&mut self) -> IOReturn {
            // SAFETY: the interface is live.
            let result = unsafe { ((**self.device).ObtainExclusiveAccess)(self.device.cast()) };
            self.exclusive = result == 0;
            result
        }

        fn give_back(&mut self) -> IOReturn {
            if !std::mem::take(&mut self.exclusive) {
                return 0;
            }
            // SAFETY: the interface is live and we have the access that is given back.
            unsafe { ((**self.device).ReleaseExclusiveAccess)(self.device.cast()) }
        }

        /// One command, with exclusive access; `buf` is filled by the drive.
        fn task(&self, cdb: &[u8], buf: &mut [u8]) -> Answer {
            let mut answer = Answer::default();
            let mut cdb = cdb.to_vec();
            let mut range = IOVirtualRange {
                address: buf.as_mut_ptr() as u64,
                length: buf.len() as u64,
            };
            // SAFETY: the interface is live; the task is released once, after its last use. Command, range, buffer and
            // answers outlive the call, which is synchronous; the lengths are theirs.
            unsafe {
                let task = ((**self.device).CreateSCSITask)(self.device.cast());
                if task.is_null() {
                    answer.result = -1;
                    return answer;
                }
                let (table, this) = (&**task, task.cast());
                let mut results = vec![
                    (table.SetTaskAttribute)(this, kSCSITask_SIMPLE),
                    (table.SetCommandDescriptorBlock)(this, cdb.as_mut_ptr(), cdb.len() as u8),
                    (table.SetTimeoutDuration)(this, 30_000),
                ];
                if !buf.is_empty() {
                    let (size, direction) = (range.length, kSCSIDataTransfer_FromTargetToInitiator);
                    let set = table.SetScatterGatherEntries;
                    results.push(set(this, &mut range, 1, size, direction));
                }
                answer.result = results.into_iter().find(|r| *r != 0).unwrap_or(0);
                if answer.result == 0 {
                    answer.result = (table.ExecuteTaskSync)(
                        this,
                        &mut answer.sense,
                        &mut answer.status,
                        &mut answer.moved,
                    );
                    (table.GetSCSIServiceResponse)(this, &mut answer.response);
                }
                (table.Release)(this);
            }
            answer
        }

        fn read(&self, lba: u32, sectors: u16) -> (Answer, Vec<u8>) {
            let mut cdb = [0x28, 0, 0, 0, 0, 0, 0, 0, 0, 0];
            cdb[2..6].copy_from_slice(&lba.to_be_bytes());
            cdb[7..9].copy_from_slice(&sectors.to_be_bytes());
            let mut buf = vec![0; usize::from(sectors) * SECTOR];
            (self.task(&cdb, &mut buf), buf)
        }
    }

    #[derive(Default)]
    struct Answer {
        result: IOReturn,
        response: u32,
        status: u32,
        sense: SCSI_Sense_Data,
        moved: u64,
    }

    impl Answer {
        fn ok(&self) -> bool {
            self.result == 0
                && self.response == kSCSIServiceResponse_TASK_COMPLETE
                && self.status == kSCSITaskStatus_GOOD
        }

        fn short(&self) -> String {
            if self.ok() {
                return "ok".into();
            }
            let mut text = name(self.result);
            let _ = write!(text, ", response {}, status {}", self.response, self.status);
            if self.status == kSCSITaskStatus_CHECK_CONDITION {
                let s = &self.sense;
                let _ = write!(text, ", sense {:X}/{:02X}/{:02X}", s[2] & 15, s[12], s[13]);
            }
            text
        }
    }

    #[allow(non_upper_case_globals)] // Apple's names
    fn name(result: IOReturn) -> String {
        let known = match result {
            0 => "success",
            kIOReturnBusy => "busy",
            kIOReturnExclusiveAccess => "another program has exclusive access",
            kIOReturnNoDevice => "no such device",
            kIOReturnNotPermitted => "not permitted",
            kIOReturnNotPrivileged => "not privileged",
            kIOReturnTimeout => "timeout",
            _ => "other",
        };
        format!("result {result:#010x} ({known})")
    }

    fn drive(report: &mut Report) {
        report.line("");
        report.line("== 1. The drive");
        let mut found = drives();
        let any_disc =
            |found: &[Service]| found.iter().any(|d| d.disk().is_some_and(|d| mounted(&d)));
        while !any_disc(&found) {
            let text = if found.is_empty() {
                "No CD/DVD drive was found.\n\nConnect it directly to the Mac. If macOS asks whether the accessory may \
                 connect, choose Allow. Put in a disc with files, wait until you see it in Finder, then choose Try again."
            } else {
                "The drive is there, but no disc with files is in Finder yet.\n\nPut one in, wait until you see it in \
                 Finder, then choose Try again."
            };
            if ask(text, &["Go on without", "Try again"]) != "Try again" {
                break;
            }
            found = drives();
        }
        report.line(&format!("drives found: {}", found.len()));
        for (n, drive) in found.iter().enumerate() {
            describe(report, n + 1, drive);
        }
        for class in [
            c"IOCompactDiscServices",
            c"IODVDServices",
            c"IOBDServices",
            c"IOCDMedia",
            c"IODVDMedia",
            c"IOBDMedia",
        ] {
            report.line(&format!(
                "  {}: {}",
                class.to_string_lossy(),
                of_class(class)
            ));
        }
        let Some(chosen) = found
            .iter()
            .position(|d| d.disk().is_some())
            .or((!found.is_empty()).then_some(0))
        else {
            return;
        };
        report.line("");
        report.line(&format!(
            "== 2. Exclusive access and commands (drive {})",
            chosen + 1
        ));
        let service = &found[chosen];
        let Some(mut drive) = Interfaces::open(service, report) else {
            return;
        };
        report.line(&format!(
            "TEST UNIT READY without exclusive access: {}",
            drive.ready().short()
        ));
        let Some(disk) = service.disk() else {
            report.line("no disc, the rest is left out");
            return;
        };
        if mounted(&disk) {
            let result = drive.claim();
            report.line(&format!(
                "exclusive access while the disc is in Finder: {}",
                name(result)
            ));
            drive.give_back();
            if !unmount_after_asking(report, &disk) {
                return;
            }
        } else {
            report.line("the disc is not mounted");
        }
        let result = drive.claim();
        report.line(&format!(
            "exclusive access after the unmount: {}",
            name(result)
        ));
        if result == 0 {
            commands(report, &drive);
            report.line(&format!("give the drive back: {}", name(drive.give_back())));
        }
        after_release(report, service, &drive);
    }

    fn unmount_after_asking(report: &mut Report, disk: &str) -> bool {
        let mut text = "Next, the disc leaves Finder for a minute or two, and the program reads a little from it. macOS \
                        takes it out the ordinary way; nothing is forced, and the disc stays in the drive. The reading speed is changed for a moment and set back.\n\n\
                        After that it should come back to Finder by itself. The next window opens in about 2 minutes.";
        loop {
            if ask(text, &["Leave this out", "Go on"]) != "Go on" {
                report.line("unmount: left out by the user");
                return false;
            }
            let result = unmount(disk);
            let gone = !mounted(disk);
            report.line(&format!("unmount: {result}, out of Finder: {}", yes(gone)));
            if gone {
                return true;
            }
            text = "macOS could not take the disc out of Finder, because another program is using it.\n\nClose Photos, \
                    Preview, Finder windows and everything else that shows files of the disc. Then choose Go on.";
        }
    }

    /// The whole disc, never forced. What macOS answered, as a code.
    fn unmount(disk: &str) -> String {
        unsafe extern "C-unwind" fn done(
            _: NonNull<DADisk>,
            no: *const DADissenter,
            said: *mut c_void,
        ) {
            // SAFETY: `said` is the leaked cell below; `no` is null or valid during this call.
            unsafe {
                let status = no.as_ref().map_or(0, |no| no.status());
                (*said.cast::<Cell<Option<i32>>>()).set(Some(status));
            }
        }
        let Ok(bsd) = CString::new(disk) else {
            return "bad name".into();
        };
        // leaked: after a timeout the answer may still come
        let said: &'static Cell<Option<i32>> = Box::leak(Box::new(Cell::new(None)));
        // SAFETY: the name ends with a zero; the callback matches its type and runs on this thread's run loop only.
        unsafe {
            let (Some(session), Some(run_loop), Some(mode)) = (
                DASession::new(None),
                CFRunLoop::current(),
                kCFRunLoopDefaultMode,
            ) else {
                return "no session".into();
            };
            let name = NonNull::from(bsd.as_c_str()).cast();
            let Some(disk) = DADisk::from_bsd_name(None, &session, name) else {
                return "no such disk".into();
            };
            session.schedule_with_run_loop(&run_loop, mode);
            disk.unmount(
                kDADiskUnmountOptionWhole,
                Some(done),
                ptr::from_ref(said).cast_mut().cast(),
            );
            let start = Instant::now();
            while said.get().is_none() && start.elapsed() < Duration::from_secs(60) {
                CFRunLoop::run_in_mode(Some(mode), 0.5, true);
            }
            session.unschedule_from_run_loop(&run_loop, mode);
            match said.get() {
                Some(0) => format!("ok after {} ms", start.elapsed().as_millis()),
                Some(code) => format!("refused, code {code:#010x}"),
                None => "no answer in 60 s".into(),
            }
        }
    }

    fn commands(report: &mut Report, drive: &Interfaces) {
        // SET CD SPEED: the current one is not known, 0xFFFF is "as fast as you can", which is what a drive starts with
        struct FullSpeed<'a>(&'a Interfaces);
        impl Drop for FullSpeed<'_> {
            fn drop(&mut self) {
                self.0.task(
                    &[0xBB, 0, 0xFF, 0xFF, 0xFF, 0xFF, 0, 0, 0, 0, 0, 0],
                    &mut [],
                );
            }
        }
        report.line(&format!(
            "TEST UNIT READY: {}",
            drive.task(&[0; 6], &mut []).short()
        ));
        let mut buf = [0; 8];
        let answer = drive.task(&[0x25, 0, 0, 0, 0, 0, 0, 0, 0, 0], &mut buf);
        let last = u32::from_be_bytes([buf[0], buf[1], buf[2], buf[3]]);
        let size = u32::from_be_bytes([buf[4], buf[5], buf[6], buf[7]]);
        report.line(&format!(
            "READ CAPACITY: {}, last sector {last}, sector size {size}",
            answer.short()
        ));
        let last = if answer.ok() { last } else { 16 };
        let mut toc = [0; 804];
        let answer = drive.task(&[0x43, 0, 0, 0, 0, 0, 0, 0x03, 0x24, 0], &mut toc);
        report.line(&format!(
            "READ TOC: {}, {} bytes, tracks {} to {}",
            answer.short(),
            answer.moved,
            toc[2],
            toc[3]
        ));
        let (answer, sector) = drive.read(16, 1);
        report.line(&format!(
            "READ(10) of sector 16: {}, {} bytes, file system mark: {}",
            answer.short(),
            answer.moved,
            yes(&sector[1..6] == b"CD001" || &sector[1..6] == b"BEA01")
        ));
        for sectors in [16, 32, 64, 128, 256, 512, 1024, 2048_u16] {
            if 16 + u32::from(sectors) > last {
                report.line("  the disc ends here");
                break;
            }
            let start = Instant::now();
            let (answer, _) = drive.read(16, sectors);
            report.line(&format!(
                "  read of {sectors} sectors: {}, {} bytes, {} ms",
                answer.short(),
                answer.moved,
                start.elapsed().as_millis()
            ));
            if !answer.ok() {
                let (again, _) = drive.read(16, 1);
                report.line(&format!("  one sector after that: {}", again.short()));
                break;
            }
        }
        let _full_speed = FullSpeed(drive);
        let slow = drive.task(
            &[0xBB, 0, 0x02, 0xC2, 0xFF, 0xFF, 0, 0, 0, 0, 0, 0],
            &mut [],
        );
        report.line(&format!("SET CD SPEED (706 kB/s): {}", slow.short()));
    }

    // ---- 3: after the release ----

    fn after_release(report: &mut Report, service: &Service, drive: &Interfaces) {
        report.line("");
        report.line("== 3. After the drive was given back");
        let start = Instant::now();
        let mut back = None;
        let mut last = String::new();
        for second in 0..=60 {
            sleep(Duration::from_secs(second).saturating_sub(start.elapsed()));
            // asked again each time: the disc may come back under another number
            if back.is_none() && service.disk().is_some_and(|d| mounted(&d)) {
                back = Some(second);
                report.line(&format!("  {second} s: the disc is back in Finder"));
            }
            let answer = drive.ready().short();
            if answer != last {
                report.line(&format!("  {second} s: TEST UNIT READY {answer}"));
                last = answer;
            }
        }
        report.line("  60 s: end; between the lines above nothing changed");
        if back.is_none() {
            report.line("the disc did NOT come back to Finder in 60 s");
            ask(
                "The disc did not come back to Finder. Nothing is lost: unplug the drive and connect it again, or press \
                 its button to take the disc out.",
                &["OK"],
            );
        }
    }

    // ---- 5: notifications ----

    fn notifications(report: &mut Report) {
        report.line("");
        report.line("== 5. Notifications");
        if !in_bundle(report) {
            return;
        }
        ask(
            "Next, macOS may ask in the upper right corner whether this program may send notifications. If it asks, \
             choose Allow. This window's program waits for up to 2 minutes.",
            &["OK"],
        );
        let (tx, rx) = mpsc::channel();
        let block = RcBlock::new(move |granted: Bool, error: *mut NSError| {
            // SAFETY: null or valid during this call.
            let code = unsafe { error.as_ref() }.map(|e| (e.domain().to_string(), e.code()));
            let _ = tx.send((granted.as_bool(), code));
        });
        let options = UNAuthorizationOptions::Alert | UNAuthorizationOptions::Sound;
        UNUserNotificationCenter::currentNotificationCenter()
            .requestAuthorizationWithOptions_completionHandler(options, &block);
        match rx.recv_timeout(Duration::from_secs(120)) {
            Ok((granted, error)) => {
                let error =
                    error.map_or("none".into(), |(domain, code)| format!("{domain} {code}"));
                report.line(&format!(
                    "permission granted: {}, error: {error}",
                    yes(granted)
                ));
            }
            Err(_) => report.line("no answer in 120 s"),
        }
        notification_state(report);
    }

    /// Without a bundle the notification centre ends the program.
    fn in_bundle(report: &mut Report) -> bool {
        let is = NSBundle::mainBundle().bundleIdentifier().is_some();
        report.line(&format!("runs as an app: {}", yes(is)));
        is
    }

    fn notification_state(report: &mut Report) {
        let (tx, rx) = mpsc::channel();
        let block = RcBlock::new(move |settings: NonNull<UNNotificationSettings>| {
            // SAFETY: valid during this call.
            let _ = tx.send(unsafe { settings.as_ref() }.authorizationStatus().0);
        });
        UNUserNotificationCenter::currentNotificationCenter()
            .getNotificationSettingsWithCompletionHandler(&block);
        let state = rx.recv_timeout(Duration::from_secs(20));
        let state = state.map_or("no answer".into(), |s| s.to_string());
        report.line(&format!(
            "state (0 not asked, 1 refused, 2 allowed): {state}"
        ));
    }

    // ---- 4: the local network ----

    fn network(report: &mut Report) {
        report.line("");
        report.line("== 4. The local network");
        let typed = ask_text(
            "Which address do you type into the browser to open ImmaScan? Example: 192.0.2.10:8480\n\n\
             The program connects to it for a moment and sends nothing. The address is not written into the answers. \
             macOS may ask about devices on your local network: choose Allow.\n\nLeave the field empty to skip this.",
            "",
        );
        if typed.is_empty() {
            report.line("left out by the user");
            return;
        }
        let Some((host, port)) = address(&typed) else {
            report.line("the address could not be understood");
            return;
        };
        connect(report, &host, port, Duration::from_secs(60));
        let asked = ask(
            "Did macOS ask whether this program may find devices on your local network?",
            &["No question", "Yes, I refused", "Yes, I allowed"],
        );
        report.line(&format!("the question of macOS: {asked}"));
    }

    fn address(typed: &str) -> Option<(String, u16)> {
        let typed = typed.trim();
        let (rest, usual) = match typed.split_once("://") {
            Some(("https", rest)) => (rest, 443),
            Some((_, rest)) => (rest, 80),
            None => (typed, 80),
        };
        let place = rest.split(['/', '?', '#']).next()?;
        let (host, port) = match place.rsplit_once(':') {
            Some((host, port)) => (host, port.parse().ok()?),
            None => (place, usual),
        };
        (!host.is_empty()).then(|| (host.to_owned(), port))
    }

    /// Once a second until something answers. A refusal by the computer there counts: the network let us through.
    fn connect(report: &mut Report, host: &str, port: u16, patience: Duration) {
        let start = Instant::now();
        let mut last = String::new();
        loop {
            let found = (host, port).to_socket_addrs().map(|mut all| {
                let first = all.next();
                all.chain(first).find(|a| a.is_ipv4()).or(first)
            });
            let tried = match found {
                Ok(Some(to)) => TcpStream::connect_timeout(&to, Duration::from_secs(5)).map(drop),
                Ok(None) => Err(ErrorKind::NotFound.into()),
                // the text of this one may hold the name
                Err(_) => Err(ErrorKind::NotFound.into()),
            };
            let (through, said) = match &tried {
                Ok(()) => (true, "connected".into()),
                Err(e) => (e.kind() == ErrorKind::ConnectionRefused, io_code(e)),
            };
            if said != last {
                report.line(&format!("  {} ms: {said}", start.elapsed().as_millis()));
                last = said;
            }
            if through || start.elapsed() > patience {
                report.line(&format!("  ended after {} ms", start.elapsed().as_millis()));
                return;
            }
            sleep(Duration::from_secs(1));
        }
    }

    /// Kind and number only; the text of an error can hold a path or a name.
    fn io_code(e: &std::io::Error) -> String {
        format!("{:?} ({})", e.kind(), e.raw_os_error().unwrap_or(0))
    }

    // ---- CI ----

    fn checks(report: &mut Report, disk: Option<&str>) {
        report.line(&format!("drives found: {}", drives().len()));
        report.line(&format!("IOMedia: {}", of_class(c"IOMedia")));
        connect(report, "localhost", 9, Duration::ZERO);
        if let Some(disk) = disk {
            report.line(&format!("in Finder before: {}", yes(mounted(disk))));
            report.line(&format!("unmount: {}", unmount(disk)));
            report.line(&format!("in Finder after: {}", yes(mounted(disk))));
        }
        if in_bundle(report) {
            notification_state(report);
        }
    }

    #[cfg(test)]
    mod tests {
        use super::*;

        #[test]
        fn addresses() {
            let is =
                |typed, host: &str, port| assert_eq!(address(typed), Some((host.into(), port)));
            is("192.0.2.10:8480", "192.0.2.10", 8480);
            is(" http://192.0.2.10:8480/tr/discs ", "192.0.2.10", 8480);
            is("https://photos.example", "photos.example", 443);
            is("photos.example/", "photos.example", 80);
            assert_eq!(address("192.0.2.10:x"), None);
            assert_eq!(address("http://"), None);
        }

        #[test]
        fn answers_as_text() {
            let mut answer = Answer {
                response: 2,
                ..Answer::default()
            };
            assert_eq!(answer.short(), "ok");
            answer.status = 2;
            answer.sense[2] = 0x72;
            (answer.sense[12], answer.sense[13]) = (0x3A, 1);
            assert!(answer.short().ends_with("status 2, sense 2/3A/01"));
            assert!(name(kIOReturnBusy).contains("0xe00002d5 (busy)"));
        }
    }
}
