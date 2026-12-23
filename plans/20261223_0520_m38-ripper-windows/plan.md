# m38 Disc Reader for Windows: Implementation Plan

**Goal:** a Windows computer with a CD/DVD drive reads discs for ImmaScan: install, type the address and the code
once, and from then on everything happens on the Disc page. No administrator rights.

**Architecture:** the same `immascan-ripper` program. The MMC commands, recovery and sense handling of m35 become a
layer shared by all systems; Windows adds one thin transport (SPTI). A new small crate `ripper-desktop` holds the pairing
window and the tray icon, written directly on Win32, and knows nothing of HTTP or discs.

**Spec:** `plans/archive/20261222_2243_m35-optical-ripper/design.md` (amendments win). m39 (planned in the ledger, added when m39 starts) builds on the
contracts below.

**Estimate:** 8 tasks of 20-40 min for one agent each. m35 took 4.5 h for 8 such tasks, gate and release included.

## Settled, with evidence

| Question | Answer | Evidence |
|---|---|---|
| Rights for raw access | An ordinary user signed in at the computer is enough. **Measured** on a Windows runner on 2026-12-23 (virtual DVD, ordinary user with INTERACTIVE): opens, reads the whole disc. The handle must be opened for read **and** write. A Remote Desktop session gets execute access only, so opening the drive fails there. | Microsoft, "ACLs and the Device Stack": since Vista the I/O manager grants the interactive user full access to CD drives; pass-through needs read and write; remote users get execute. "Providing User Permissions for Media Burning Devices" says the same. Not tried on a real Windows yet: t07 |
| Does our handle disturb others? | Yes, measured: while it is open another program cannot lock the drive (burning), though it can eject. So the drive is closed between two looks and only kept open while a disc is described or read (ruling of 2026-12-23; also for m39, where a claim is exclusive). | Windows runner |
| Administrator, service? | Neither. A service would not be the interactive user. The program runs in the user's session, started by the user's `Run` key. | follows from the row above |
| Splitting `drive/linux.rs` | Of its 1037 lines, about 510 are shared and move unchanged but for 3 places, 370 are tests of that shared part, about 180 are Linux. | Spike: after the split all 96 Rust tests pass on Linux (25 agent, 32 core, 39 index) and `cargo deny check licenses` is ok |
| Compiles for Windows? | `ripper-core` does today, unchanged. The agent has 5 errors in 3 files. After the port: `immascan-ripper.exe` 3.0-3.3 MB, imports only DLLs that Windows has. | Spike in the pinned Rust container, targets `-gnu` and `-gnullvm` |
| Runs? | Under Wine 10: `--version`, `pair` (reports the refused connection), `run` ("not paired yet"), the pairing dialog (typed into, screenshot looked at) and the tray icon. All 32 core tests pass as Windows programs. | Spike |
| Does the SPTI transport read a disc? | Through Wine, yes: `read_disc.exe` (about 100 lines of transport, `-gnullvm`) read `vmtest`'s kind of damaged CD in QEMU. Bad: sectors 1000-1009 and 8000, as injected; the image equals the expected one (SHA-256). Wine turns SPTI into Linux's SG_IO, so this proves our structures and the shared layer, not Windows' rights, alignment or error codes. | Spike |
| Window and tray | Plain Win32 through `windows-sys` (MIT/Apache): 2 crates, 280 kB (`-gnu` build) for dialog, tray, menu and notification. `tray-icon` 0.28: 15 crates and no text fields, so the dialog would be Win32 anyway. `eframe` 0.38: 174 crates. The whole agent has 51 today. | `cargo tree`, spike |
| Key storage | The existing file, in `%LOCALAPPDATA%`. Credential Manager and DPAPI protect per user, not per program: any program of the same user can read them, as with the file. | Microsoft devblogs (Raymond Chen, 2024-03-27); t07 checks the file's access list |
| SmartScreen, unsigned | "Windows protected your PC", then "More info" and "Run anyway"; again for every new version, since an unsigned file starts at zero. An EV certificate no longer avoids it. | Microsoft Learn, "SmartScreen reputation", 2026-08-17 |
| Smart App Control | Where it is on, an unsigned program is **blocked**, with no exception for one program: only switching the feature off helps (it can be switched on again since 2026). | Microsoft support FAQ |

## Global constraints

- Permissive crates only (`deny.toml`), no GPL code read or linked. `libfreemkv` turns up in every search for this topic:
  do not read it, its licence was not checked.
- `apps/api` is not touched. `core/src/{carve,index,lib}.rs` and `core/tests/` belong to m36 (its plan, line 27).
- m37's raw 2352-byte reads are planned after m39 (`plan-m37.md`, release 2). They go into the shared `mmc.rs` of t01, once for all systems. No order between m37's first release and this one,
  except for the web and text files of t08.
- The program opens no port. The key is never logged and never shown in a window.
- At most 4 MiB per buffer. Every `unsafe` block says why it is sound.
- Texts of the window, menu and notifications: English source plus Turkish.
- The Linux binary gets no new dependency and does not grow.

## What the user sees

**Settings > Disc readers > Add a computer** (t08, after m36): step 1 names Windows and Linux; step 2 shows address and code
for the window, and the command for Linux.

**First start on Windows:** window "ImmaScan disc reader": *Address of ImmaScan*, *Pairing code*, *Connect*, *Cancel*, and one line
for progress or the reason of a refusal. Pasting the whole command from ImmaScan into the address field fills both fields, so
the window works with the web page as it is today. On success it closes and a notification says "Connected as <name>".

**Tray icon:** a disc in a colour, and the same in words in the tooltip and the first menu line (colour is never the only sign).

| State | Colour | Words |
|---|---|---|
| not paired, server away, refused, paused | grey | "Not connected" / "Cannot reach ImmaScan" / the reason / "Paused" |
| connected | green | "Ready" |
| reading | blue | "Reading, 42 %" |
| last read left bad sectors, until the disc leaves or a new read starts | orange | "Done, some parts could not be read" |

**Menu:** state line · Open the Disc page · Pause reading (checkable) · one line per drive (model, state; not clickable) · Start with the
computer (checkable) · Pair… or Unpair… · Quit. **Notifications:** a read ended (whole, or with damaged parts); the disc was taken out during a read.

## Review Focus

1. Pause, Unpair, Quit or a Windows shutdown in the middle of a read → the server keeps the wish ("waiting"), no "drive error", and
   the read goes on later (t03).
2. A damaged spot must stay `Medium` on Windows too: a timeout or I/O error code of Windows taken for a dead drive would make a
   damaged disc unfinishable (t04).
3. A failed command whose buffer holds old data, or a short answer, counted as good (t04).
4. Explorer restarts (`TaskbarCreated`) → the icon comes back; a second start of the program → no second reader with the same key (t05).
5. The installer over a running, reading program → it ends cleanly, the new one starts, the key survives; uninstall removes key and
   `Run` entry (t06).

## Shared contracts

**`ripper-core::drive`** (t01; m39 and m37's release 2 rely on it):
```rust
pub struct DriveId { pub id: String, pub model: String, pub dev: PathBuf }   // moves here from linux.rs:23
pub fn list(dir: &Path) -> Vec<DriveId>;      // cfg per system; `dir` only means something on Linux
pub fn open(id: &DriveId) -> io::Result<MmcDrive>;
pub(crate) fn distinct(found: Vec<(DriveId, String)>) -> Vec<DriveId>;  // equal ids get ":<place>" (linux.rs:45-52)
// drive/mmc.rs: LinuxDrive renamed MmcDrive (info, state, faults, Drive), its tests, sense_error, and:
pub(crate) type Transport = Box<dyn FnMut(&[u8], &mut [u8]) -> Result<usize, Fault> + Send>;
pub(crate) enum Fault { Sense(u8, u8, u8), Lost(String), Size(io::Error), Os(io::Error) }
pub(crate) fn outcome(status: u8, delivered: Result<(), String>, sense: &[u8]) -> Result<(), Fault>;
```
`Size` is new: "refused, perhaps for its length". Each transport decides it from its own error codes, which removes the only
`libc` codes from the shared part (`linux.rs:415-418`). `delivered` replaces Linux's host and driver status.

**`ripper-desktop`** (t05; m39 adds `macos.rs`):
```rust
pub enum Link { Unpaired, Connecting, Connected, Away, Refused(String) }
pub struct DriveLine { pub model: String, pub state: DriveState, pub percent: Option<u8> }
pub struct Status { pub link: Link, pub paused: bool, pub drives: Vec<DriveLine>, pub damaged: bool }
pub enum Notice { Connected(String), ReadEnded { label: Option<String>, bad_sectors: u64 }, DiscTakenOut }
pub trait App: Send + Sync + 'static {
    fn status(&self) -> Status;
    fn notices(&self) -> Vec<Notice>;                                  // takes them
    fn pair(&self, address: &str, code: &str) -> Result<String, String>;   // blocking; called off the UI thread
    fn unpair(&self) -> Result<(), String>;
    fn pause(&self, on: bool);
    fn page(&self) -> Option<String>;                                  // https://…/discs/ in the UI language
}
pub fn run(app: Arc<dyn App>) -> Result<(), String>;                   // the main thread, until Quit
```
The window asks `status()` once a second; no callbacks cross threads. It depends on `ripper-core` only (for `DriveState`), so it
compiles for every target without `ring`.

**`agent::Host`** (t03), in place of the `log` closure of `agent::run` (`agent.rs:145`):
```rust
pub trait Host: Sync {
    fn log(&self, line: &str);
    fn paused(&self) -> bool { false }
    fn status(&self, _: Status) {}
    fn notice(&self, _: Notice) {}
    fn rest(&self, d: Duration) { thread::sleep(d) }   // the window wakes it after pairing
}
```

**Command line on Windows:** `immascan-ripper.exe` without arguments is the tray program. With arguments it is the same command
line as on Linux (it attaches to the console it was started from). `pair … --ca-cert FILE` stays command line only.
**Files:** `%LOCALAPPDATA%\immascan-ripper\{config.json,log.txt,log.old.txt}` (a new log at 1 MiB). Program:
`%LOCALAPPDATA%\Programs\ImmaScan Disc Reader\`. Autostart: `HKCU\…\CurrentVersion\Run`, value `ImmaScanDiscReader`. Mutex
`Local\immascan-ripper`, window class `ImmaScanDiscReader`. Release file: `immascan-ripper_<version>_windows_amd64_setup.exe`.

## Every file outside `apps/ripper`

| File | Task | Also edited by m36? |
|---|---|---|
| `Cargo.toml`, `Cargo.lock` (new member) | t02 | no |
| `.dockerignore` (`!apps/ripper/desktop`: without it **the core image stops building**, `docker/Dockerfile` copies the workspace) | t02 | no |
| `scripts/cargo.sh`, `docker/build-ripper.sh` | t02 | no |
| `CLAUDE.md` (gate line; this milestone) | t02 | perhaps, one line |
| `docker/Dockerfile.ripper`, `.github/workflows/release.yml` | t06 | no |
| `.github/workflows/ripper-desktop.yml` (new), `docs/DECISIONS.md` | t07 | DECISIONS: one line each |
| `deploy/README.md`, `README.md`, `CHANGELOG.md`, `BACKLOG.md` | t08 | yes |
| `apps/web/src/components/add-computer.tsx`, `apps/web/messages/{en,tr}.json`, `apps/web/src/lib/errors.ts`, `apps/web/e2e/discs.spec.ts` | t08 | **yes** |

t01-t07 can be built beside m36. **t08 starts after m36 is merged.** If m38 has to ship earlier it can: the window takes the
command that the page shows today.

## Tasks

`plan-m38-spike.patch` (this folder) holds the spike of t01, t02's port and t04 against `dev`: tested as described above, but a spike: old style, `unsafe` without reasons, a short error table, no tests of its own. A start, not the result.

Order: t01 → t02 → {t03, t04 at the same time} → t05 (after t03: both edit `agent/src/main.rs`, and `tray.rs` implements `App` on t03's `Host`; it may overlap t04) → t06 → t07; t08 last.
**t02 alone edits manifests and `Cargo.lock`**: it adds `windows-sys` (core, desktop) and `winresource` (agent) for the later tasks. **[here]** = provable on this machine, **[CI]** = on a GitHub
runner, **[hw]** = only on a real Windows computer with a drive.

### t01 Shared MMC layer · [here]
Files: create `core/src/drive/mmc.rs`; modify `core/src/drive.rs`, `drive/linux.rs`, `core/examples/read_disc.rs`,
`agent/src/{agent,main}.rs` (imports only).
A move, not a rewrite: `git diff --color-moved` shows only the renames, `Fault::Size` and `outcome`. `linux.rs` keeps `list`, `identify`,
`open`, `sg_io`, `SgIoHdr`.
- [ ] All existing tests pass unchanged but for the names. `adapter_with_small_transfers` uses `Fault::Size`.
- [ ] New: `linux_codes_that_mean_too_large` (EINVAL, ENOMEM, EIO → `Size`; EACCES, ENODEV → `Os`).
- [ ] `apps/ripper/vmtest/run.sh` prints `VMTEST PASS`, `vmtest/agent.py` prints `VMTEST AGENT PASS`.

### t02 Windows toolchain, and the agent compiles · [here]
Files: `scripts/cargo.sh`, `docker/build-ripper.sh`, `Cargo.{toml,lock}`, `{core,agent}/Cargo.toml`, `.dockerignore`, `CLAUDE.md`, `agent/src/{config,main,file_drive,agent}.rs`; create
`apps/ripper/desktop/{Cargo.toml,src/lib.rs}` (types and trait only).
- Target `x86_64-pc-windows-gnullvm` with llvm-mingw 20261215, pinned by checksum (ruling 1).
- `scripts/cargo.sh` gets the target and its linker in the pinned image; `build-ripper.sh windows` builds the exe and the licence file (it
  must also name the runtime parts that are linked in: mingw-w64 and LLVM's libunwind, as it does for musl).
- `config.rs`: `mode()` only on Unix; the folder is `LOCALAPPDATA` on Windows. `main.rs:75`: computer name from `COMPUTERNAME` on Windows, `/proc` on Linux.
  `file_drive.rs`: `seek_read` in place of `read_exact_at` on Windows.
- `describe_again` (`agent.rs:585`) opens the new handle while the old one is still open. macOS allows one exclusive owner, so
  the old one must be dropped first. Do it here, for all systems.
- Gate line: add `scripts/cargo.sh clippy --target <target> --all-targets -- -D warnings`.
- [ ] Tests: `the_old_handle_is_closed_before_the_new_one_opens` (`FileDrive` counts open handles); the config test for private rights stays
  Unix only; the existing agent tests pass on both.

### t03 Host: status, pause, unpair · [here]
Files: `agent/src/{agent,agent_tests,main}.rs`.
- **Pause** needs no server change: while `paused()`, the session gives its drives up (`set_drives(&[])`, so the watchers end and close them) and polls with
  every drive as `state: "error", error: "paused"`. The wish stays on the server and the page shows "waiting".
- Today a watcher that stops because its drive vanished sends `finish(…, "drive_error")` (`agent.rs:22`, `End::Stopped`), which ends the wish. After a pause
  or a halt it must send nothing; after a real unplug it stays as it is.
- The session ends when `load()` returns something else than the running configuration (unpaired, or paired again); looked at once per poll.
- `ReadEnded` counts `map.count(State::Bad)` after `Outcome::Done`; `percent` = good and bad sectors of all sectors.
- [ ] Tests, in the style of `agent_tests.rs`: `pause_keeps_the_wish_and_sends_no_finish`; `resume_reads_only_what_is_missing`;
  `an_unplugged_drive_still_ends_the_run`; `a_paused_agent_reports_its_drives_as_paused`; `unpair_during_a_read_stops_within_one_read`; `pairing_again_wakes_the_loop`;
  `a_read_with_bad_sectors_gives_one_notice_with_their_number`; `the_key_is_in_no_status_and_no_notice`.

### t04 Windows drives through SPTI · logic [here], rights and real drives [CI]/[hw]
Files: create `core/src/drive/windows.rs`; modify `core/src/drive.rs`.
- `list`: drive letters of type CD-ROM; `IOCTL_STORAGE_QUERY_PROPERTY` on a handle with no access rights gives vendor, product and serial number, without
  touching the disc. No serial number → the letter is the place. `shortcut: a drive without a letter is not found, enumerate \\.\CdRomN when someone has one`.
- `open`: `\\.\X:`, read and write, shared read and write. Access denied → `PermissionDenied` → the existing code `no_permission`.
- `send`: `IOCTL_SCSI_PASS_THROUGH_DIRECT` with a 64-byte sense buffer behind the header, 60 s, and a page-aligned bounce buffer kept in the closure
  (Microsoft asks for the adapter's alignment, which the caller's buffer does not promise). Bytes received = the returned `DataTransferLength`.
- Error codes, as a pure function `fault(code: u32) -> Fault`:

| Windows error | Fault |
|---|---|
| INVALID_PARAMETER, NOT_ENOUGH_MEMORY, INSUFFICIENT_BUFFER | `Size` |
| SEM_TIMEOUT, IO_DEVICE, CRC, GEN_FAILURE | `Lost`: a bad spot first, the shared layer then asks the drive. For GEN_FAILURE too: a drive that is gone answers the next command with one of the codes below, while a spot taken for a dead drive would end the run |
| NOT_READY | `Sense(2, 0x04, 0)` |
| MEDIA_CHANGED | `Sense(6, 0x28, 0)` |
| NO_MEDIA_IN_DRIVE | `Sense(2, 0x3A, 0)` |
| all others (DEVICE_NOT_CONNECTED, NO_SUCH_DEVICE, ACCESS_DENIED …) | `Os` |

- [ ] Tests: `windows_error_table`; `request_layout` (header 56 bytes, sense offset and alignment asserted at compile time); `descriptor_texts` on made-up
  `STORAGE_DEVICE_DESCRIPTOR` bytes: offset 0, offset past the end, no terminator, spaces; `failed_command_leaves_the_buffer_alone`; `a_short_answer_reports_its_length` (the shared layer then refuses it as a read).
- [ ] `a_drive_that_will_not_name_itself_is_still_listed`. The tests run under Wine (t07's script; until then by hand).
- Nothing locks the disc: Explorer may read it at the same time, as programs can on Linux. Look at the speed on a real drive.

### t05 Pairing window and tray icon · [here] under Wine; its look on Windows [hw]
Files: `desktop/src/{lib,text,icon,windows}.rs`; `agent/src/{main,tray}.rs`; `agent/build.rs` (icon, version and manifest through `winresource`, MIT; does nothing for
other targets); `agent/packaging/{icon.ico,SOURCES.md}`.
- `text.rs`: one `fn text(lang, Key) -> &'static str`, a `match` over both languages. `icon.rs`: `fn disc(rgb, size) -> Vec<u8>` (RGBA), used by m39 too.
- `parse_pairing(&str) -> Option<(String, String)>`: takes the pasted command apart.
- Dialog from a template in memory (labels before fields, so screen readers name them; Tab, Enter and Esc work), pairing on its own thread, *Connect* disabled
  meanwhile. Tray: `Shell_NotifyIconW`, notifications through the same call. The manifest asks for the current controls and per-monitor scaling. The icon file is
  a copy of `apps/web/public/favicon.ico`: the Docker stage that builds this workspace gets `apps/ripper` only, not `apps/web`.
- "Start with the computer" reads and writes the `Run` value; the installer sets it at first.
- Keeps the computer awake while it reads (`SetThreadExecutionState`), or a damaged disc never finishes overnight.
- Quit and a Windows shutdown (`WM_CLOSE`, `WM_ENDSESSION`) just end the process: the server has everything that was acknowledged.
- [ ] Tests: `every_text_exists_in_both_languages_and_fits_its_buffer` (the tooltip holds 127 characters, a notification 255); `icon_state_table`
  (every `Status` → colour and words, as in the table above); `pasted_command_fills_both_fields` (plain address, command, command with `--ca-cert`, rubbish);
  `a_label_from_a_disc_is_plain_text` (control characters, 300 characters).
- [ ] Under Wine: `taskbar_created_adds_the_icon_again` (the registered message sent to the window); `autostart_writes_and_removes_the_run_value`.
- [ ] Wine: `wintest/ui.sh` types an address and a code into the window against a small fake server, sees the config file, the tray icon, and that a second start exits.

### t06 Installer and release files · [here], SmartScreen [hw]
Files: create `agent/packaging/windows.nsi`; modify `docker/Dockerfile.ripper` (`packages`), `.github/workflows/release.yml` (one more line in "Build the disc reader").
- NSIS from Debian in the build container: it makes a Windows installer on Linux, so this machine and the release build the same way. Zlib compression only
  (NSIS is under the zlib licence; its LZMA part is not). `RequestExecutionLevel user`: no administrator question.
- Steps: close a running program (`WM_CLOSE` to its window, up to 10 s), copy, Start menu entry, `Run` entry, "Apps" entry, start. Uninstall: close, remove
  program, `Run` entry, `%LOCALAPPDATA%\immascan-ripper`; it says that the computer still has to be removed in ImmaScan.
- Ships `LICENSE.md` and the third-party licences.
- [ ] Wine: silent install; the program and the `Run` value exist; install again while it runs keeps `config.json`; uninstall leaves nothing.
- [ ] `docker buildx build … --target packages` gives the Linux files as before plus the setup file; `docker buildx bake core ripper` still builds.

### t07 Test bench for Windows · [here] + [CI]
Files: create `apps/ripper/wintest/{Dockerfile,run.sh,ui.sh,drive.ps1}`, `.github/workflows/ripper-desktop.yml`; a dated line in `docs/DECISIONS.md` that amends 0008.
- **Here, outside the gate:** `wintest/run.sh` in a Wine container: the test programs of all three crates, `ui.sh`, the installer. Prints `WINTEST PASS`.
- **Here too:** `read_disc.exe` under Wine in the QEMU bench of `vmtest`, against its damaged CD; image and map must be the expected ones. The spike for this plan passed. What it took: a bridge
  `dosdevices/d::` → `/dev/sr0`, a user in group `cdrom`, 2.5 GB of root image, and output in `/dev/shm` (Wine's own folder fills the VM's `/tmp`). **Known gap:** in that VM Wine reported no drive
  letters, called D: a fixed disk and answered "not supported" (50) to the name query, so `list` was empty and the bench passes the drive by hand. `list` and the drive's name are therefore **untried** until the runner.
- **On a runner:** ADR 0008 says tests stay local. Amend it: what cannot run here may run on Actions, only for the disc reader on Windows and macOS. Standard runners are
  free for public repositories. The workflow starts on a push that touches `apps/ripper/**` on `feature/m38-*` and `feature/m39-*` (a manual start needs the file on `main`),
  with `contents: read`, actions pinned by commit. **Only the main loop pushes**, after the leak scan.
  Job 1 (Ubuntu) builds the setup file with the container of t06 and a generated ISO. Job 2 (`windows-2025`) runs `drive.ps1` on *that* file:
  1. silent install; `icacls` shows only the user, SYSTEM and Administrators on `config.json`;
  2. `Mount-DiskImage` gives a virtual DVD drive behind the real `cdrom.sys`; `read_disc` on it equals the ISO;
  3. the same as a newly made ordinary user (`Start-Process -Credential`), since the runner's own account is an administrator. It prints `whoami /groups`: without INTERACTIVE in that list the step says
     nothing about the rights question.
- **Not known:** whether Microsoft's virtual DVD drive answers pass-through commands. No source says so. If it does not, step 2 still proves `list` and `open`, and reading waits
  for a real drive. In that case the rights row above stays "documented, not tried".
- [ ] `WINTEST PASS` here; a link to the green run in the ledger; the result of steps 2 and 3 written into `apps/ripper/CLAUDE.md` as measured facts.

### t08 Texts and documentation · [here], after m36 is merged
Files: the last two rows of the table above; `apps/ripper/CLAUDE.md`.
- `addStep1`: "Install the disc reader program on the computer that has the optical drive (Windows or Linux): <link>". Then "In its window, enter:" with address and code as
  two fields to copy, then "On Linux, run this command instead:" with the command box. The reader image on the server is not affected.
- `errors.no_permission`: "The disc reader program may not open this drive. On Linux, add its user to the cdrom group. On Windows, sign in at the computer itself, not over
  Remote Desktop." New code `paused`: "Paused on that computer. Untick “Pause reading” in its menu to go on." Both also in Turkish.
- `deploy/README.md`, "A drive on a Windows computer": download, the SmartScreen steps, what Smart App Control does and that ImmaScan does not ask anyone to switch it off,
  where the log is, update, remove. Correct "Not yet" in `README.md` (line 468).
- [ ] Playwright: the dialog shows address and code, and the command; axe; 390 px; EN and TR. `bun test` for `errors.ts`.

## Rulings

1. **Build target `x86_64-pc-windows-gnullvm`.** `-gnu` is Rust tier 1 and needs only Debian's mingw, but its link map shows `libgcc.a` and `libgcc_eh.a`: GPL with a runtime exception, against this
   repo's "never link GPL code". `-gnullvm` links LLVM's libunwind instead (link map: no libgcc) and costs one more pinned download; it is tier 2, so Rust builds it but promises no test runs. `-msvc`
   needs Microsoft's SDK or a Windows runner. Under Wine the `-gnullvm` agent answers `--version`, `pair` and `run` as the `-gnu` one does; the window was built for it but only
   looked at as a `-gnu` build.
2. **No window or tray for Linux** (the design's milestone list has "the same window for Linux"). The Linux program is one static binary that runs everywhere, and a window cannot live
   in it: GTK or `eframe` (274 crates) need a second, dynamically linked program per distribution. A tray icon alone costs 65 crates (`ksni`), more than the agent has now, and
   GNOME shows none without an extension. The gain is typing one command less, once. `pair` and the systemd unit stay.
3. **"Pause reading" stays** although A4 dropped Pause: A4 is about the Disc page. In the tray it means "leave my drive alone for now", and it needs no API change.
4. **Unpair** deletes the key on the computer. The agent API has no route to remove itself (`DELETE /api/agents/{id}` needs a session), so the entry stays in ImmaScan as "offline";
   the question before unpairing says where to remove it.
5. **Installer from NSIS, not an .msi**: an .msi brings nothing for one user on a home computer and is as unsigned as this.
6. **x86_64 only.** Windows on Arm runs it in emulation; not tested.
7. Skipped: automatic updates, a settings window, a log viewer, locking the disc, more than one server.

## Questions for the user (work goes on with the default)

1. No window for Linux (ruling 2)? **Default: yes, leave it out.**
2. May tests for Windows and macOS run on GitHub Actions? They are free, but the branch and its results are public. **Default: yes.** Without it nothing is tried on a real Windows before the release.
3. Is there a Windows computer with a drive for one trial? **Default: no; the release notes then say "not tried on a real drive".**

## Cannot be tested on this machine

Rights on a real Windows, alignment demands of real USB adapters, error codes of `cdrom.sys` on a scratched disc, sleep and wake, the look on a high-resolution screen, SmartScreen and Smart
App Control. Wine passes commands on to Linux: it proves our structures, not Windows' behaviour.
