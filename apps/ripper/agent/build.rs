//! Icon, version and manifest of the Windows program; nothing for other systems.
use std::env;

/// Current controls, sharp text on every screen, and no question for administrator rights.
const MANIFEST: &str = r#"<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
<trustInfo xmlns="urn:schemas-microsoft-com:asm.v3"><security><requestedPrivileges>
<requestedExecutionLevel level="asInvoker" uiAccess="false"/>
</requestedPrivileges></security></trustInfo>
<dependency><dependentAssembly>
<assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls" version="6.0.0.0" processorArchitecture="*" publicKeyToken="6595b64144ccf1df" language="*"/><!-- Microsoft's public key, leak-scan: allow -->
</dependentAssembly></dependency>
<compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1"><application>
<supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/>
</application></compatibility>
<application xmlns="urn:schemas-microsoft-com:asm.v3"><windowsSettings>
<dpiAware xmlns="http://schemas.microsoft.com/SMI/2005/WindowsSettings">true/pm</dpiAware>
<dpiAwareness xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">PerMonitorV2, PerMonitor</dpiAwareness>
</windowsSettings></application>
</assembly>"#;

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed=packaging/icon.ico");
    println!("cargo:rerun-if-env-changed=IMMASCAN_VERSION");
    // the system the program is for, not the one it is built on
    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }
    let version = env::var("IMMASCAN_VERSION").unwrap_or("dev".into());
    let mut parts = version.split(['.', '-']).map(|p| p.parse().unwrap_or(0));
    let number = (0..4).fold(0, |n, _| n << 16 | parts.next().unwrap_or(0) & 0xffff);
    winresource::WindowsResource::new()
        .set_icon("packaging/icon.ico")
        .set_manifest(MANIFEST)
        .set_version_info(winresource::VersionInfo::FILEVERSION, number)
        .set_version_info(winresource::VersionInfo::PRODUCTVERSION, number)
        .set("FileVersion", &version)
        .set("ProductVersion", &version)
        .set("FileDescription", "ImmaScan disc reader") // the name in the Task Manager
        .set("ProductName", "ImmaScan disc reader")
        .compile()
        .expect("windres of llvm-mingw makes the resources");
}
