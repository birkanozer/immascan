//! Optical drives on macOS: the interface tables of Apple's SCSITask plug-in, declared by hand because no crate has them.
//! The chain is plug-in (`IOCFPlugInInterface`, in `objc2-io-kit`) -> `MMCDeviceInterface` -> `SCSITaskDeviceInterface` ->
//! `SCSITaskInterface`; each is a pointer to a pointer to its table and is released after use. A wrong slot is a wild
//! call, so `table_sizes_and_offsets` compares everything here with Apple's header on a Mac.
//! Names are Apple's, for that comparison.
#![allow(non_camel_case_types, non_snake_case, non_upper_case_globals)]
use std::ffi::c_void;

use objc2_core_foundation::{CFUUIDBytes, HRESULT, LPVOID, REFIID, ULONG};

pub type IOReturn = i32;

/// A slot we never call: only its place counts.
type Unused = *const c_void;
type Query = unsafe extern "C" fn(*mut c_void, REFIID, *mut LPVOID) -> HRESULT;
type Release = unsafe extern "C" fn(*mut c_void) -> ULONG;

macro_rules! tables {
    ($($(#[$doc:meta])* $table:ident { $($slot:ident: $type:ty,)* })*) => {
        $($(#[$doc])*
        #[repr(C)]
        pub struct $table { $(pub $slot: $type,)* })*

        #[cfg(test)]
        fn layout() -> Vec<(&'static str, i64)> {
            vec![$(
                (concat!("sizeof ", stringify!($table)), size_of::<$table>() as i64),
                $((
                    concat!(stringify!($table), ".", stringify!($slot)),
                    std::mem::offset_of!($table, $slot) as i64,
                ),)*
            )*]
        }
    };
}

tables! {
    /// Fixed commands that need no exclusive access, and the way to the interface below.
    MMCDeviceInterface {
        _reserved: Unused,
        QueryInterface: Query,
        AddRef: Unused,
        Release: Release,
        version: u16,
        revision: u16,
        Inquiry: Unused,
        TestUnitReady: unsafe extern "C" fn(*mut c_void, *mut u32, *mut SCSI_Sense_Data) -> IOReturn,
        GetPerformance: Unused,
        GetConfiguration: Unused,
        ModeSense10: Unused,
        SetWriteParametersModePage: Unused,
        GetTrayState: Unused,
        SetTrayState: Unused,
        ReadTableOfContents: Unused,
        ReadDiscInformation: Unused,
        ReadTrackInformation: Unused,
        ReadDVDStructure: Unused,
        GetSCSITaskDeviceInterface: unsafe extern "C" fn(*mut c_void) -> *mut *mut SCSITaskDeviceInterface,
        GetPerformanceV2: Unused,
        SetCDSpeed: Unused,
        ReadFormatCapacities: Unused,
        // ReadDiscInformationV2, ReadDiscStructure, ReadTrackInformationV2, SetStreaming, in whatever order: newer than
        // Apple's published source, so an older macOS may not have them
        later: [Unused; 4],
    }

    /// Exclusive access: refused with `kIOReturnBusy` while the disc is mounted.
    SCSITaskDeviceInterface {
        _reserved: Unused,
        QueryInterface: Query,
        AddRef: Unused,
        Release: Release,
        version: u16,
        revision: u16,
        IsExclusiveAccessAvailable: Unused,
        AddCallbackDispatcherToRunLoop: Unused,
        RemoveCallbackDispatcherFromRunLoop: Unused,
        ObtainExclusiveAccess: unsafe extern "C" fn(*mut c_void) -> IOReturn,
        ReleaseExclusiveAccess: unsafe extern "C" fn(*mut c_void) -> IOReturn,
        CreateSCSITask: unsafe extern "C" fn(*mut c_void) -> *mut *mut SCSITaskInterface,
    }

    /// One command of our own; needs exclusive access.
    SCSITaskInterface {
        _reserved: Unused,
        QueryInterface: Query,
        AddRef: Unused,
        Release: Release,
        version: u16,
        revision: u16,
        IsTaskActive: Unused,
        SetTaskAttribute: unsafe extern "C" fn(*mut c_void, u32) -> IOReturn,
        GetTaskAttribute: Unused,
        SetCommandDescriptorBlock: unsafe extern "C" fn(*mut c_void, *mut u8, u8) -> IOReturn,
        GetCommandDescriptorBlockSize: Unused,
        GetCommandDescriptorBlock: Unused,
        SetScatterGatherEntries: unsafe extern "C" fn(*mut c_void, *mut IOVirtualRange, u8, u64, u8) -> IOReturn,
        SetTimeoutDuration: unsafe extern "C" fn(*mut c_void, u32) -> IOReturn,
        GetTimeoutDuration: Unused,
        SetTaskCompletionCallback: Unused,
        ExecuteTaskAsync: Unused,
        ExecuteTaskSync: unsafe extern "C" fn(*mut c_void, *mut SCSI_Sense_Data, *mut u32, *mut u64) -> IOReturn,
        AbortTask: Unused,
        GetSCSIServiceResponse: unsafe extern "C" fn(*mut c_void, *mut u32) -> IOReturn,
        GetTaskState: Unused,
        GetTaskStatus: Unused,
        GetRealizedDataTransferCount: Unused,
        GetAutoSenseData: Unused,
        SetAutoSenseDataBuffer: Unused,
        // newer than Apple's published source, like `later` above
        ResetForNewTask: Unused,
    }
}

/// Fixed-format sense data: key in the low half of byte 2, code in 12, qualifier in 13.
pub type SCSI_Sense_Data = [u8; 18];

#[repr(C)]
pub struct IOVirtualRange {
    pub address: u64,
    pub length: u64,
}

pub const kIOCFPlugInInterfaceID: CFUUIDBytes = uuid(0xC244_E858_109C_11D4_91D4_0050_E4C6_426F);
pub const kIOMMCDeviceUserClientTypeID: CFUUIDBytes =
    uuid(0x97AB_CF2C_23CC_11D5_A0E8_0030_6570_4866);
pub const kIOMMCDeviceInterfaceID: CFUUIDBytes = uuid(0x1F65_1106_23CC_11D5_BBDB_0030_6570_4866);

pub const kSCSITask_SIMPLE: u32 = 0;
pub const kSCSIDataTransfer_FromTargetToInitiator: u8 = 2;
pub const kSCSIServiceResponse_TASK_COMPLETE: u32 = 2;
pub const kSCSITaskStatus_GOOD: u32 = 0;
pub const kSCSITaskStatus_CHECK_CONDITION: u32 = 2;

pub const kIOReturnBusy: IOReturn = 0xE000_02D5_u32 as i32;
pub const kIOReturnExclusiveAccess: IOReturn = 0xE000_02C5_u32 as i32;
pub const kIOReturnNoDevice: IOReturn = 0xE000_02C0_u32 as i32;
pub const kIOReturnNotPermitted: IOReturn = 0xE000_02E2_u32 as i32;
pub const kIOReturnNotPrivileged: IOReturn = 0xE000_02C1_u32 as i32;
pub const kIOReturnTimeout: IOReturn = 0xE000_02D6_u32 as i32;

const fn uuid(id: u128) -> CFUUIDBytes {
    let b = id.to_be_bytes();
    CFUUIDBytes {
        byte0: b[0],
        byte1: b[1],
        byte2: b[2],
        byte3: b[3],
        byte4: b[4],
        byte5: b[5],
        byte6: b[6],
        byte7: b[7],
        byte8: b[8],
        byte9: b[9],
        byte10: b[10],
        byte11: b[11],
        byte12: b[12],
        byte13: b[13],
        byte14: b[14],
        byte15: b[15],
    }
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeMap;
    use std::mem::offset_of;
    use std::process::Command;

    use super::*;

    fn hex(id: CFUUIDBytes) -> String {
        // SAFETY: sixteen bytes in a row, as the test below checks against Apple's own.
        let bytes: [u8; 16] = unsafe { std::mem::transmute(id) };
        bytes.iter().map(|b| format!("{b:02x}")).collect()
    }

    #[test]
    fn table_sizes_and_offsets() {
        let source = concat!(env!("CARGO_MANIFEST_DIR"), "/../mactest/tables.c");
        let program = std::env::temp_dir().join(format!("tables-{}", std::process::id()));
        let arch = if cfg!(target_arch = "aarch64") {
            "arm64"
        } else {
            "x86_64"
        };
        let built = Command::new("cc")
            .args([
                "-arch",
                arch,
                "-Wall",
                "-Werror",
                "-framework",
                "CoreFoundation",
                "-o",
            ])
            .arg(&program)
            .arg(source)
            .output()
            .unwrap();
        let errors = String::from_utf8_lossy(&built.stderr);
        assert!(built.status.success(), "{errors}");
        let said = Command::new(&program).output().unwrap();
        std::fs::remove_file(&program).unwrap();
        assert!(said.status.success());
        let said = String::from_utf8(said.stdout).unwrap();
        println!("{arch}\n{said}");
        let apple: BTreeMap<&str, &str> = said
            .lines()
            .map(|line| line.rsplit_once(' ').unwrap())
            .collect();

        macro_rules! values {
            ($($name:ident)*) => { [$((stringify!($name), i64::from($name))),*] };
        }
        macro_rules! ids {
            ($($name:ident)*) => { [$((stringify!($name), hex($name))),*] };
        }
        let ours: BTreeMap<&str, String> = layout()
            .into_iter()
            .chain([
                ("sizeof SCSI_Sense_Data", size_of::<SCSI_Sense_Data>() as i64),
                ("SCSI_Sense_Data.SENSE_KEY", 2),
                ("SCSI_Sense_Data.ADDITIONAL_SENSE_CODE", 12),
                ("SCSI_Sense_Data.ADDITIONAL_SENSE_CODE_QUALIFIER", 13),
                ("sizeof IOVirtualRange", size_of::<IOVirtualRange>() as i64),
                ("IOVirtualRange.address", offset_of!(IOVirtualRange, address) as i64),
                ("IOVirtualRange.length", offset_of!(IOVirtualRange, length) as i64),
            ])
            .chain(values![
                kSCSITask_SIMPLE kSCSIDataTransfer_FromTargetToInitiator kSCSIServiceResponse_TASK_COMPLETE
                kSCSITaskStatus_GOOD kSCSITaskStatus_CHECK_CONDITION
                kIOReturnBusy kIOReturnExclusiveAccess kIOReturnNoDevice kIOReturnNotPermitted
                kIOReturnNotPrivileged kIOReturnTimeout
            ])
            .map(|(name, value)| (name, value.to_string()))
            .chain(ids![kIOCFPlugInInterfaceID kIOMMCDeviceUserClientTypeID kIOMMCDeviceInterfaceID])
            .collect();
        let names = ours
            .keys()
            .chain(apple.keys())
            .collect::<std::collections::BTreeSet<_>>();
        let wrong: Vec<String> = names
            .into_iter()
            .filter(|name| ours.get(*name).map(String::as_str) != apple.get(*name).copied())
            .map(|name| {
                format!(
                    "{name}: ours {:?}, Apple's {:?}",
                    ours.get(name),
                    apple.get(name)
                )
            })
            .collect();
        assert!(wrong.is_empty(), "{wrong:#?}");
        assert!(ours.len() > 70, "only {} compared", ours.len());
    }
}
