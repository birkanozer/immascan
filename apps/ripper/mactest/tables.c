/* What Apple's own header says about the interface tables that core/src/drive/macos.rs declares by hand. Its test
   `table_sizes_and_offsets` compiles this on a Mac and compares the numbers. */
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <IOKit/IOCFPlugIn.h>
#include <IOKit/IOKitLib.h>
#include <IOKit/scsi/SCSITaskLib.h>

#define VALUE(v) printf(#v " %d\n", (int)(v))
#define SIZE(t) printf("sizeof " #t " %zu\n", sizeof(t))
#define FIELD(t, f) printf(#t "." #f " %zu\n", offsetof(t, f))

/* The functions we call, in the types that the Rust side uses: a difference does not compile. */
#define CALLED(t, f, ret, ...) \
    _Static_assert(__builtin_types_compatible_p(__typeof__(((t *)0)->f), ret (*)(__VA_ARGS__)), #t "." #f)
#define UNKNOWN(t) \
    CALLED(t, QueryInterface, int32_t, void *, CFUUIDBytes, void **); \
    CALLED(t, Release, uint32_t, void *)

UNKNOWN(IOCFPlugInInterface);
UNKNOWN(MMCDeviceInterface);
UNKNOWN(SCSITaskDeviceInterface);
UNKNOWN(SCSITaskInterface);
CALLED(MMCDeviceInterface, TestUnitReady, int32_t, void *, uint32_t *, SCSI_Sense_Data *);
CALLED(MMCDeviceInterface, GetSCSITaskDeviceInterface, SCSITaskDeviceInterface **, void *);
CALLED(SCSITaskDeviceInterface, ObtainExclusiveAccess, int32_t, void *);
CALLED(SCSITaskDeviceInterface, ReleaseExclusiveAccess, int32_t, void *);
CALLED(SCSITaskDeviceInterface, CreateSCSITask, SCSITaskInterface **, void *);
CALLED(SCSITaskInterface, SetTaskAttribute, int32_t, void *, uint32_t);
CALLED(SCSITaskInterface, SetCommandDescriptorBlock, int32_t, void *, uint8_t *, uint8_t);
CALLED(SCSITaskInterface, SetScatterGatherEntries, int32_t, void *, IOVirtualRange *, uint8_t, uint64_t, uint8_t);
CALLED(SCSITaskInterface, SetTimeoutDuration, int32_t, void *, uint32_t);
CALLED(SCSITaskInterface, ExecuteTaskSync, int32_t, void *, SCSI_Sense_Data *, uint32_t *, uint64_t *);
CALLED(SCSITaskInterface, GetSCSIServiceResponse, int32_t, void *, uint32_t *);

static void uuid(const char *name, CFUUIDRef id) {
    CFUUIDBytes b = CFUUIDGetUUIDBytes(id);
    const uint8_t *p = (const uint8_t *)&b;
    printf("%s ", name);
    for (size_t i = 0; i < sizeof b; i++) printf("%02x", p[i]);
    printf("\n");
}
#define UUID(id) uuid(#id, id)

int main(void) {
    UUID(kIOCFPlugInInterfaceID);
    UUID(kIOMMCDeviceUserClientTypeID);
    UUID(kIOMMCDeviceInterfaceID);

    SIZE(SCSI_Sense_Data);
    FIELD(SCSI_Sense_Data, SENSE_KEY);
    FIELD(SCSI_Sense_Data, ADDITIONAL_SENSE_CODE);
    FIELD(SCSI_Sense_Data, ADDITIONAL_SENSE_CODE_QUALIFIER);
    SIZE(IOVirtualRange);
    FIELD(IOVirtualRange, address);
    FIELD(IOVirtualRange, length);

    VALUE(kSCSITask_SIMPLE);
    VALUE(kSCSIDataTransfer_FromTargetToInitiator);
    VALUE(kSCSIServiceResponse_TASK_COMPLETE);
    VALUE(kSCSITaskStatus_GOOD);
    VALUE(kSCSITaskStatus_CHECK_CONDITION);
    VALUE(kIOReturnBusy);
    VALUE(kIOReturnExclusiveAccess);
    VALUE(kIOReturnNoDevice);
    VALUE(kIOReturnNotPermitted);
    VALUE(kIOReturnNotPrivileged);
    VALUE(kIOReturnTimeout);

    SIZE(MMCDeviceInterface);
    FIELD(MMCDeviceInterface, _reserved);
    FIELD(MMCDeviceInterface, QueryInterface);
    FIELD(MMCDeviceInterface, AddRef);
    FIELD(MMCDeviceInterface, Release);
    FIELD(MMCDeviceInterface, version);
    FIELD(MMCDeviceInterface, revision);
    FIELD(MMCDeviceInterface, Inquiry);
    FIELD(MMCDeviceInterface, TestUnitReady);
    FIELD(MMCDeviceInterface, GetPerformance);
    FIELD(MMCDeviceInterface, GetConfiguration);
    FIELD(MMCDeviceInterface, ModeSense10);
    FIELD(MMCDeviceInterface, SetWriteParametersModePage);
    FIELD(MMCDeviceInterface, GetTrayState);
    FIELD(MMCDeviceInterface, SetTrayState);
    FIELD(MMCDeviceInterface, ReadTableOfContents);
    FIELD(MMCDeviceInterface, ReadDiscInformation);
    FIELD(MMCDeviceInterface, ReadTrackInformation);
    FIELD(MMCDeviceInterface, ReadDVDStructure);
    FIELD(MMCDeviceInterface, GetSCSITaskDeviceInterface);
    FIELD(MMCDeviceInterface, GetPerformanceV2);
    FIELD(MMCDeviceInterface, SetCDSpeed);
    FIELD(MMCDeviceInterface, ReadFormatCapacities);
    const size_t later[] = {
        offsetof(MMCDeviceInterface, ReadDiscInformationV2),
        offsetof(MMCDeviceInterface, ReadDiscStructure),
        offsetof(MMCDeviceInterface, ReadTrackInformationV2),
        offsetof(MMCDeviceInterface, SetStreaming),
    };
    size_t first = later[0];
    for (size_t i = 1; i < sizeof later / sizeof *later; i++) if (later[i] < first) first = later[i];
    printf("MMCDeviceInterface.later %zu\n", first);

    SIZE(SCSITaskDeviceInterface);
    FIELD(SCSITaskDeviceInterface, _reserved);
    FIELD(SCSITaskDeviceInterface, QueryInterface);
    FIELD(SCSITaskDeviceInterface, AddRef);
    FIELD(SCSITaskDeviceInterface, Release);
    FIELD(SCSITaskDeviceInterface, version);
    FIELD(SCSITaskDeviceInterface, revision);
    FIELD(SCSITaskDeviceInterface, IsExclusiveAccessAvailable);
    FIELD(SCSITaskDeviceInterface, AddCallbackDispatcherToRunLoop);
    FIELD(SCSITaskDeviceInterface, RemoveCallbackDispatcherFromRunLoop);
    FIELD(SCSITaskDeviceInterface, ObtainExclusiveAccess);
    FIELD(SCSITaskDeviceInterface, ReleaseExclusiveAccess);
    FIELD(SCSITaskDeviceInterface, CreateSCSITask);

    SIZE(SCSITaskInterface);
    FIELD(SCSITaskInterface, _reserved);
    FIELD(SCSITaskInterface, QueryInterface);
    FIELD(SCSITaskInterface, AddRef);
    FIELD(SCSITaskInterface, Release);
    FIELD(SCSITaskInterface, version);
    FIELD(SCSITaskInterface, revision);
    FIELD(SCSITaskInterface, IsTaskActive);
    FIELD(SCSITaskInterface, SetTaskAttribute);
    FIELD(SCSITaskInterface, GetTaskAttribute);
    FIELD(SCSITaskInterface, SetCommandDescriptorBlock);
    FIELD(SCSITaskInterface, GetCommandDescriptorBlockSize);
    FIELD(SCSITaskInterface, GetCommandDescriptorBlock);
    FIELD(SCSITaskInterface, SetScatterGatherEntries);
    FIELD(SCSITaskInterface, SetTimeoutDuration);
    FIELD(SCSITaskInterface, GetTimeoutDuration);
    FIELD(SCSITaskInterface, SetTaskCompletionCallback);
    FIELD(SCSITaskInterface, ExecuteTaskAsync);
    FIELD(SCSITaskInterface, ExecuteTaskSync);
    FIELD(SCSITaskInterface, AbortTask);
    FIELD(SCSITaskInterface, GetSCSIServiceResponse);
    FIELD(SCSITaskInterface, GetTaskState);
    FIELD(SCSITaskInterface, GetTaskStatus);
    FIELD(SCSITaskInterface, GetRealizedDataTransferCount);
    FIELD(SCSITaskInterface, GetAutoSenseData);
    FIELD(SCSITaskInterface, SetAutoSenseDataBuffer);
    FIELD(SCSITaskInterface, ResetForNewTask);
    return 0;
}
