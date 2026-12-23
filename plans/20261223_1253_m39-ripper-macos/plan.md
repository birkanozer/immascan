# m39 Disc Reader for macOS: Implementation Plan

**Goal:** a Mac with a USB CD/DVD drive reads discs for ImmaScan, from a menu-bar icon, without administrator rights. The user
tries it on an M-series MacBook. Signed by Apple's rules only at the very end, if the user wants to pay for it.

**Architecture:** m38's shared MMC layer (`drive/mmc.rs`), `Host` and `ripper-desktop` stay as they are. New: a transport through Apple's
SCSITask interface, a menu-bar front end in AppKit, an app bundle.

**Starts after:** t01 (the probe) needs only m38 t01 and t07's workflow with its amendment of ADR 0008, so the user can try it while m38's window is still being built. The rest needs m38 t02-t05. **Spec:** `plans/archive/20261222_2243_m35-optical-ripper/design.md`; contracts in `plan-m38.md`.

**Estimate:** 7 tasks of 20-40 min for one agent each, plus two sittings of the user at the MacBook (t01 and t07), which decide the calendar time.

## Settled, with evidence

| Question | Answer | Evidence |
|---|---|---|
| Can a user program send MMC commands? | Yes, any command, through `SCSITaskDeviceInterface`, once it has exclusive access. Without it only a fixed set works (TEST UNIT READY, INQUIRY, table of contents, disc, track and DVD information, speed), and no READ. | Apple's header `SCSITaskLib.h`; "Accessing SCSI Architecture Model Devices" |
| To a mounted disc? | **No.** `ObtainExclusiveAccess`: "if media is still mounted it returns kIOReturnBusy". Unmount the whole disc first (Disk Arbitration, `DADiskUnmount` with the whole-disk option). While we hold it the system's driver is suspended and Finder does not see the disc; on release, or when the program ends, the disc comes back. | the same header and guide |
| Root, entitlement? | The user client makes no check of privileges. | Apple's published source, `SCSITaskUserClient.cpp`. **Old code** (from 2005; the newest published version, 139.0.2, is the same byte for byte): t01 checks it on today's macOS |
| Which drives? | Every CD and DVD drive, not only writers: the user client attaches to `IOCompactDiscServices` and `IODVDServices`. | the same source, matching rules |
| Do optical drives still work? | Apple's Mac Help still describes them. Users of macOS 26 report both working drives and drives that do not show up at all; low USB power and "Allow accessories to connect" are named as reasons. | Apple Support, forum threads: weak evidence, t01 |
| Building on this machine | **Not allowed with Apple's SDK**: it may be installed only on "Apple-branded computers", and "you agree not to install, use or run the Apple Software … on any non-Apple-branded computer". So no osxcross. Type-checking Rust without the SDK is fine: `cargo check --target aarch64-apple-darwin` of `ripper-core` passes here. So does a small program with a menu-bar item, menu, text field and dialog in `objc2-app-kit` (it needs the feature `objc2-core-foundation`). The agent does not: `ring` compiles C and the container's compiler does not know Apple's options. So `core` and `desktop` are checked here, the agent on the runner. | Xcode and Apple SDKs Agreement, 2.2 A and 2.7; spike |
| Where it is built | GitHub's `macos-26` runner (M1), free for public repositories. | GitHub Docs |
| Key storage | The existing file `~/.config/immascan-ripper/config.json`, 0600: no new code. **Not the Keychain**: without a stable signature every new version counts as another program and the user is asked for the password again. | Apple DTS in the developer forums (ad-hoc code has no stable designated requirement) |
| Window and menu bar | `objc2-app-kit` (Zlib/Apache/MIT): 8 crates. `tray-icon`: 29, still without a window. `eframe`: 176. | `cargo tree` |

### What Gatekeeper does with an unsigned program

Apple silicon runs no code without any signature, so "unsigned" means **ad-hoc signed** (`codesign -s -`, free, no account).

| How it got there | What happens |
|---|---|
| Downloaded with a browser (quarantined) | Blocked: "Apple cannot check … for malicious software", *Move to Trash* / *Done*. Apple's documented way on: System Settings > Privacy & Security > *Open Anyway* (shown for about an hour after the try), then the login password. Control-click > Open does not work any more since macOS 15. |
| Fetched with `curl` in Terminal (no quarantine mark) | "Launched normally, without any warning dialog" (test on macOS 26.6.1). |

**Not settled:** the same test calls a quarantined ad-hoc app "directed to the Trash" and does not mention *Open Anyway*; a blog post says the button is missing for some unsigned
apps on Apple silicon. So the documentation leads with the Terminal way and names *Open Anyway* second. t01 records what the user's Mac really shows. Sources: Apple Support 102445 and
mh40616, eclecticlight.co 2026-08-11.

### What the missing signature costs

- **Local network:** since macOS 15 a program needs the user's permission to reach a local address. The question comes by itself at the first connection, and that first connection
  may fail before the user has answered. macOS remembers the answer by code signature, so with an ad-hoc signature it may ask again after an update. (Apple TN3179.)
- **Notifications** may be refused to an ad-hoc signed app (developer reports, no word from Apple). The icon and the menu line say the same, so nothing is lost.
- **`SMAppService`** (start at login) is reported to fail with ad-hoc signatures. A plain file in `~/Library/LaunchAgents` does not need it.

## Global constraints

Those of m38, and:
- No Apple SDK, no part of it and no copy of its headers in the repo or in a container here. The interface tables are declared by hand, as `SgIoHdr` is today.
- The Linux and Windows binaries do not change.
- Nothing the user must do in Terminal needs `sudo`.

## What the user sees

The pairing window, menu, states, colours and notifications of m38, in the menu bar. Differences:
- The first connection brings Apple's question about the local network. The pairing window says so beforehand, and tries again for 60 s instead of showing an error at once.
- **A disc just put in leaves Finder once for some 10 s or more** (longer if it is damaged), while ImmaScan looks at it. Not avoidable: the Disc page needs the description before anyone can press Read.
- **While ImmaScan reads a disc, it is not in Finder.** It comes back by itself some seconds after the read, and can then be ejected as usual. To eject during a read: Stop on the Disc
  page, or "Pause reading".
- If another program holds the disc (a photo app has a file open) the drive line says "In use by another program".

## Review Focus

1. The drive is always given back: after a read, on pause, quit and crash → the disc is in Finder again. A trapped disc is the worst failure here, since many Mac drives have no button (t03, t07).
2. A second handle on the same drive while the first is open → refused by macOS. m38 t02 closes the old one first; it must hold here (t03).
3. Local network permission not given yet, refused, or forgotten after an update → a clear line, and it goes on by itself once allowed; never "wrong code" (t04).
4. An unplugged drive during a command → the thread ends, no crash through a dead interface pointer (t02).
5. A disc that macOS is just mounting when we want it → tried again, not reported as a broken drive; an idle disc is not mounted and unmounted in a loop (t03).

## Shared contracts

```rust
// core/src/drive/macos.rs
pub fn list(_: &Path) -> Vec<DriveId>;                  // dev = "ioreg:<registry entry id>", so a drive plugged in again is a new handle
pub fn open(id: &DriveId) -> io::Result<MmcDrive>;      // takes no exclusive access yet
trait Bus: Send { fn ready(&mut self) -> Result<(), Fault>; fn claim(&mut self) -> Result<(), Fault>;
                  fn release(&mut self); fn task(&mut self, cdb: &[u8], buf: &mut [u8]) -> Result<usize, Fault>; }
struct Shy<B: Bus> { bus: B, claimed: bool, busy_since: Option<Instant>, last: Instant }   // the policy, testable anywhere
```
**Policy (`Shy`)**, so that Finder keeps the disc whenever we do not need it: TEST UNIT READY goes through the non-exclusive interface unless we hold the drive. Any other command
claims it first (unmount, `ObtainExclusiveAccess`). A TEST UNIT READY that comes 10 s after the last other command releases it. A claim answered with "busy" gives `Sense(2, 0x04, 1)`
("becoming ready", so the agent says "loading" and tries again), and after 30 s of that an `Os` error of kind `ResourceBusy`, for which the agent reports the new code `drive_in_use`.

**Against flapping.** The agent describes every disc as soon as it is put in (`agent.rs`, `watch`), and that reads sectors, so it claims the drive once. When we release it, macOS mounts the disc
again, and TEST UNIT READY may then say "changed" (6/28) or "becoming ready" (2/04). `MmcDrive::ready` forgets the disc on both, describes it again, claims the drive again: **the disc would mount and unmount
for ever.** So for 30 s after its own release `Shy` answers these two as "ready". "No medium" (2/3A) always passes and ends the 30 s. A disc swapped unseen in that time is harmless: the agent describes and compares the
disc again before every run (`describe_again`, `same_disc`).

Bundle: `ImmaScan Disc Reader.app`, identifier `io.github.birkanozer.immascan.ripper`, `LSUIElement` (no Dock icon), `NSLocalNetworkUsageDescription` (EN, TR), macOS 11 or later, Apple silicon and Intel in
one file. Release file `immascan-ripper_<version>_macos.zip`. Autostart: `~/Library/LaunchAgents/io.github.birkanozer.immascan.ripper.plist`, which runs `/usr/bin/open -g <app>`, so that macOS sees the
app itself and not a loose background program. Log: `~/Library/Logs/immascan-ripper.log`.

## Files outside `apps/ripper`

`Cargo.toml`/`Cargo.lock` (target-only crates: `objc2`, `objc2-app-kit`, `objc2-foundation`, `objc2-io-kit`, `objc2-disk-arbitration`, `objc2-user-notifications`, `block2`), `.github/workflows/{ripper-desktop,release}.yml`,
`scripts/cargo.sh` and the gate line in `CLAUDE.md` (check for the Apple target, `-p ripper-core -p ripper-desktop`), `deploy/README.md`, `README.md`, `CHANGELOG.md`, `docs/DECISIONS.md`, `BACKLOG.md`, and in `apps/web`: `add-computer.tsx`,
`messages/{en,tr}.json`, `lib/errors.ts` (`drive_in_use`), `e2e/discs.spec.ts`. `apps/api` is not touched (it takes any text as a drive's error).

## Tasks

Order: **t01 first, and the user's answers before anything else is built.** Then {t02 → t03} beside t04; then t05, t06; t07 last. Marks as in m38: **[here]**, **[CI]**, **[hw]** (the user's MacBook).

### t01 Probe on the MacBook · built [CI], result only [hw]
Files: `core/src/drive/macos.rs` (the interface tables only), `core/examples/mac_probe.rs`, a job `macos-26` in `ripper-desktop.yml`; `Cargo.lock` and all manifests of this milestone, so that no later task edits them.
A small ad-hoc signed app bundle, zipped, that changes nothing on the disc or the Mac and writes a text file to the Desktop with the answers to:
1. Does the drive show up, with which class, vendor, product and serial number?
2. `ObtainExclusiveAccess` with the disc mounted (expected: busy), after the unmount (expected: success), as an ordinary user. READ(10) of sector 16; READ TOC; SET CD SPEED; the largest read that works (32 sectors?).
3. After the release: is the disc back in Finder, and after how many seconds? The answers to TEST UNIT READY once a second for 60 s after it (they decide the rule against flapping below).
4. Does the local network question appear at a connection to the address typed in, and what error comes before the answer?
5. Is the notification permission granted?
And by the user's own eyes: what macOS says when the zip comes from the browser, whether *Open Anyway* is there, and whether the Terminal way opens without a question.
The sheet for the user is one page: what to click, what to send back. The serial number is left out of what is sent.
- [ ] `table_sizes_and_offsets`: our hand-written tables against numbers printed by a small C program that the runner compiles with Apple's own header. **The probe is only built after this passes**: a wrong table is a wild call on the user's Mac.
- [ ] The job is green, the zip is an artifact of the run. The answers are written into `apps/ripper/CLAUDE.md`.
- **If 2 fails as an ordinary user:** stop and tell the user. The fallback, `/dev/rdiskN` (from memory, not checked: readable for the signed-in user on removable discs), leaves retries and read size to the system, so damaged
  discs read far worse. That is a different product and needs a decision.

### t02 The SCSITask transport · type check [here], build [CI], function [hw]
Files: `core/src/drive/macos.rs`, `core/src/drive.rs`.
- `list`: registry entries with `SCSITaskDeviceCategory = SCSITaskAuthoringDevice`; "Device Characteristics" gives names and serial number; no serial number → the USB location is the place (`distinct`, m38).
- Interfaces by hand as `#[repr(C)]` tables: plug-in → `MMCDeviceInterface` → `SCSITaskDeviceInterface` → `SCSITaskInterface`. Each is released in `Drop`, in reverse order.
- `task`: command, one scatter entry, 60 s, `ExecuteTaskSync`; its status, sense data and byte count go to the shared `outcome`. Delivery failure and timeout → `Lost`; `kIOReturnNoDevice` → `Os`.
- [ ] Tests (run in CI): `status_table`; `no_drive_gives_an_empty_list`.
- [ ] `cargo check` and `clippy` for the Apple target pass here.

### t03 Claim and release · [here]
Files: the `Shy` part of `drive/macos.rs` in its own file `drive/shy.rs` (compiled for tests on every system); `agent/src/agent.rs` (`cannot_open` and the error code only).
- [ ] Tests with a fake `Bus` and a clock handed in: `a_described_idle_disc_is_not_claimed_again`; `our_own_release_is_no_news` (6/28 and 2/04 after a release: one claim in ten minutes of polling); `no_medium_after_a_release_is_told`; `a_swapped_disc_is_found_before_the_next_run`; `a_read_claims_once`; `released_ten_seconds_after_the_last_command`; `drop_releases` (also after an error); `busy_is_loading_then_in_use`;
  `mounting_race_is_retried`; `the_same_disc_after_a_release_is_no_other_disc` (through `MmcDrive`: UNIT ATTENTION after the system had the drive).
- [ ] A whole read through `agent_tests` with a drive behind `Shy`: the image equals the source.

### t04 Menu bar and pairing window · type check [here], build and start [CI], look [hw]
Files: create `desktop/src/macos.rs`; modify `desktop/src/{lib,text}.rs`, `agent/src/main.rs` (computer name from `scutil --get ComputerName`).
- `NSStatusItem` with `icon::disc`, `NSMenu` rebuilt when it opens, `NSWindow` with two labelled fields. A standard Edit menu, or Cmd-V does not work in the fields. `NSProcessInfo` activity while reading: it keeps the Mac awake and
  stops App Nap from slowing the program down.
- Pairing: a connection that fails is tried again for 60 s with the line "macOS may ask whether this program may use the local network. Choose Allow." After that the error names the place in System Settings.
- [ ] Tests: `every_text_exists_in_both_languages`; `pairing_waits_for_the_permission` (fake `App`: refused three times, then connected).
- [ ] CI: the app starts, is still alive after 10 s, and ends on `SIGTERM` with status 0.

### t05 Bundle and release · [CI]
Files: create `agent/packaging/{macos.sh,Info.plist}`; modify `desktop/src/macos.rs` (autostart), `.github/workflows/release.yml` (a job `macos` beside `packages`).
- Builds both architectures, `lipo`, bundle, icon from `apps/web/public/icon-512.png` (`sips`, `iconutil`), `codesign --force -s -`, `ditto -ck`. The licence file as for the others.
- "Start with the computer" writes or removes the LaunchAgent file; on at the first successful pairing. The path in it is XML-escaped.
- [ ] CI: `codesign --verify --strict`; `lipo -info` names both; `plutil -lint` for both plists; a file fetched with `curl` carries no `com.apple.quarantine`; the app unpacked that way starts.

### t06 Texts and documentation · [here]
Files: the web and documentation files above.
- `deploy/README.md`, "A drive on a Mac": three Terminal lines (`curl`, `ditto -xk … ~/Applications`, `open`), then the browser way with *Open Anyway*, both as t01 found them; the local network question and where to change the answer;
  why the disc leaves Finder; update; remove (app, LaunchAgent, `~/.config/immascan-ripper`).
- The dialog names Windows, macOS and Linux. `errors.drive_in_use`: "Another program on that computer is using the disc. Close it, or eject the disc and put it in again."
- [ ] Playwright and `bun test` as in m38 t08.

### t07 Trial on the MacBook · [hw]
The user, with a sheet: install, pair, read a healthy disc; read a scratched one; pull the plug during a read and go on; Stop, then eject in Finder; Pause; close the lid during a read and open it; restart the Mac. `log.txt` comes back.
- [ ] Each line is answered; what failed is fixed or listed in the release notes. This is also the first trial of m35 on a real drive (BACKLOG "Real optical drive trial"): compare the sense codes in the log with `sense_error`.

### Signing · last, only if the user decides to pay
Nothing above waits for it. macOS: Apple Developer Program (a yearly fee), Developer ID, notarisation on the runner; it removes the Gatekeeper steps and makes the permissions stay after updates. Windows: Microsoft's Artifact Signing starts at $9.99 a month, but
SmartScreen still warns until the publisher has a reputation; Smart App Control accepts a valid signature. The keys live as GitHub secrets, in a job that only a tag starts.

## Rulings

1. **Give the drive back when idle** instead of holding it while the program runs. Holding is less code, but the disc would be missing from Finder all day and could not be ejected on drives without a button.
2. **No Homebrew package**: it needs a second repository and does not spare the Gatekeeper question.
3. **The app is universal** although only an M-series Mac is tried: it is one more compiler run, and older Intel Macs are the ones with built-in drives. The release notes say it was not tried there.
4. **The design's "notarised app" moves to the signing step**, as its "Decided by the user" list says.
5. Skipped: a Mac App Store version (the sandbox would not let us at the drive), an eject command, reading without unmounting.

## Questions for the user (work goes on with the default)

1. Which macOS version is on the MacBook, and which drive will be used? **Default: macOS 26 or 27 and a USB drive on its own port.**
2. Is it acceptable that a disc leaves Finder while it is read? **Default: yes; macOS leaves no other way.**
3. Pay for signing? **Default: no, not before both programs have been used for a while.**

## Cannot be tested on this machine

Everything that touches macOS. Here: type checks, the claim policy, texts and icon states. On a runner: build, tables, bundle, start; runners have no optical drive, and a mounted disc image is, as far as known, not a SCSI device, so it cannot stand in for one.
Only the MacBook shows access, unmounting, permissions and Gatekeeper.
