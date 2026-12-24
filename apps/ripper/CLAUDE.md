# apps/ripper

Optical disc reader in Rust. `core` (`ripper-core`, library): sector map, recovery engine, drives, disc description, ISO 9660 and UDF, file index. `agent` (binary `immascan-ripper`): `pair`, `run`, `index`. `desktop` (library `ripper-desktop`): what the window and tray icon of the Windows program show and ask for; no HTTP, no discs. All Win32 of the window is in its `windows.rs`, every text (English and Turkish) in `text.rs`; errors cross as codes (`text::reason`). `agent/src/tray.rs` joins the two: on Windows the program without arguments is the tray program, with arguments the command line. In `core/src/drive`, `mmc.rs` holds the commands, recovery and sense handling for all systems; `linux.rs` (SG_IO) and `windows.rs` (SPTI, needs a handle for reading and writing) only find drives and send commands. The core API owns image and map; the agent only polls and sends sectors.

## Commands (repo root, no Rust on the host)

- `scripts/cargo.sh <cargo args>`: pinned container, runs as you, cache in `~/.cache/immascan/cargo`, output in `target/`. `test -p ripper-core`, `clippy --all-targets -- -D warnings`, `fmt --check`, `deny check licenses`. `CARGO_TARGET_DIR=$PWD/target/<name>` gives a parallel run its own output.
- Static binary: `scripts/cargo.sh build --release --target x86_64-unknown-linux-musl`.
- Windows: target `x86_64-pc-windows-gnullvm` (LLVM's mingw-w64, no GPL runtime), in the gate as `clippy --target … --workspace --lib --bins --examples`; not `--all-targets`, since `core/tests` uses Unix calls; a second line with `-p ripper-core --lib --profile test` covers the Windows-only tests. `docker/build-ripper.sh windows` in the pinned Rust image makes the release program and its licence file.
- Virtual-drive bench (outside the gate): `apps/ripper/vmtest/run.sh` boots QEMU with an IDE and two SCSI CD drives, injected read errors, an eject and an unplugged drive; prints `VMTEST PASS`.
- The whole path in the same machine: `uv run python apps/ripper/vmtest/agent.py` runs `immascan-ripper run` as an ordinary user against the API of the checkout (insert, stop, resume, bad sectors, download, eject, another disc); prints `VMTEST AGENT PASS`. Without a machine, on an image file: `scripts/tests/test_ripper_e2e.py` (binary built with `--features test-drive`, which no release has; `<disc>.films` beside the image makes it a Video CD, `<disc>.bad` lists film sectors that cannot be read). QEMU's CDs have one track, and films begin at the second: `run.sh` shows only that the command passes the kernel for an ordinary user.
- Windows programs under Wine (outside the gate): `apps/ripper/wintest/run.sh` runs the unit tests of all crates, the window (`ui.sh`), the installer (`setup.sh`) and, in vmtest's machine, `read_disc.exe` against its damaged CD (`vm.sh`); prints `WINTEST PASS`.
- Real Windows: `.github/workflows/ripper-desktop.yml` runs the unit tests, the installer (`wintest/setup.sh`) and `wintest/drive.ps1` on a runner when `feature/m38-*`, `feature/m39-*` or `feature/m40-*` is pushed with changes here. As an administrator and as an ordinary user it prints what Windows' virtual DVD drive answers, reads its disc, and checks what is listed under "Windows" below. The same facts from a real drive: the ignored tests `probe*` in `core/src/drive/windows.rs`.
- Windows installer: `agent/packaging/windows.nsi` (NSIS, per user, zlib only), made by `docker buildx build -f docker/Dockerfile.ripper --target setup -o out/windows .` It waits until the running program has ended, keeps `config.json` on an update, and the uninstaller removes it. Unsigned; where signing goes is at its top.
- The window under Wine: `wintest/ui.sh` in the image of `wintest/Dockerfile` types a wrong and a right code against `server.py` and leaves pictures; `LANG=tr_TR.UTF-8` for Turkish, `DPI=192` for 200 %.
- A real drive without a server: build `--example read_disc -p ripper-core` for the musl target, then `read_disc /dev/sr0 FOLDER [retry]`. An interrupted read goes on when run again. It prints the disc description and every fault by command and sense code.

## Rights on Linux (measured in the bench, kernel 6.12, uid 10001, no capabilities)

- Group `cdrom` (24) with read and write on the device file is enough: all commands the bench sends (TEST UNIT READY, READ(10), READ TOC, GET CONFIGURATION, READ DISC INFORMATION, READ CAPACITY, READ DISC STRUCTURE, SET CD SPEED) pass. No capability, no `privileged`.
- With a read-only device file everything works except SET CD SPEED (`EPERM`): the last pass then runs at full speed.
- Not sent in the bench: READ TRACK INFORMATION (only for DVDs with several sessions).
- In the container the machine's /dev is mounted at `/drives` (`IMMASCAN_DRIVES`) with the device rule `b 11:* rw` instead of `devices:`: it starts without a drive and finds one plugged in later; every other block device is refused, also for root.

## Windows (measured 2026-12-23 on `windows-2025`, `Msft Virtual DVD-ROM`; real drives not yet)

- An ordinary user (medium integrity, INTERACTIVE in the token) opens the volume and sends commands; no administrator needed. Only a handle for reading and writing may: with any other the open works and the command gets `ERROR_ACCESS_DENIED` (5). Remote Desktop is not tried.
- An open handle, even idle, makes `FSCTL_LOCK_VOLUME` of another program fail (5); dismount and eject still work. So `MmcDrive::release` closes it between two looks (every 2 s, one TEST UNIT READY); Linux keeps its handle.
- While another program has the drive locked, our open fails with 5 as well, the same as missing rights: `no_permission` names both causes and is tried again. The name query (no access rights) still answers.
- Ejected: sense 2/3A/02. The drive itself gone: for some ms status 2 without sense data, then `ERROR_DEV_NOT_EXIST` (55) on that handle for good, also when the drive is back under the same letter; a new handle works.
- Status 2 without sense data is also its answer to commands it does not know (SET CD SPEED, READ CD). READ(10) works up to 4 MiB; past the end 5/21; no size was refused, so the codes for that are still from documents.

## Conventions

- `carve.rs` looks for JPEGs in the sectors no listed file claims, and only when the index has a warning; they go into the list as `found/found_<sector>.jpg` with `carved`.
- `film.rs` lists the films of a Video CD as `video-cd/track_NN.mpg`, one a track, from the track list and not from the directories; only with `DiscInfo.films`, else their sectors are zeros marked good. An unread sector beside the content counts as damage of the film, one between empty sectors does not.
- Films (m40): the sectors of a `video_cd` track hold 2324 bytes, are read with READ CD (`Drive::read_film`) and lie in `image.bin` at `sectors * 2048 + lba * 2324`. `DiscInfo::regions` gives the order: files first, then films. A film sector is good when all bytes came, the sync pattern is right and the address is that sector's (one flipped byte allowed); wrong bytes inside are neither noticed nor corrected (no check sums on many discs), hence `film_errors` in the index. Server and reader each say `films` before any film is sent (poll and map); without both all is as before m40.
- Permissive crates only (`deny.toml`); never read or copy GPL code (ddrescue, libcdio, libdvdread, kernel).
- Never log or quote what was typed for pairing: the code may be in the address field.
- After a pause or unpairing a drive thread sends no `finish` (`Watcher::left`): that would end the user's wish. `Host::stops` rises with every pause, pairing and unpairing, and stays risen, so a short pause cannot look like an unplugged drive.
- A drive that reads may be locked or missing for 30 s (`BACK`): its slot stays, and `describe_again` keeps trying. One that is really gone ends the read at its next failed command.
- Windows ends a process only when its drive has answered (60 s at most): the installer waits 70 s, and a new start waits for an ending one (`only_window`).
- At most 4 MiB in memory per chunk or buffer, never an image or a file.
- `SectorMap::mark` only raises a state (`unread < skipped < bad < good`); `retry` alone lowers `bad`. The sink accepts first, then the local map changes.
- `ReadError`: `Medium` for anything a scratch can cause (a wrong `Device` would make a damaged disc unfinishable), `Device` only for a dead drive or bus. "No medium" on a read counts only after TEST UNIT READY says it too.
- `ReadError::Form2` is not damage: READ(10) refuses Mode 2 Form 2 sectors with 5/64/00, and READ CD tells what they are (`MmcDrive::form`). Padding (no video, audio or data bit in the submode, first 2048 bytes zero) is zeros and good; every other Form 2 sector of a data track is `bad` at once, because its 2324 bytes are not in the image. Good means that the image holds the sector: when in doubt it is `Medium`.
- The first 16 sectors of a data track (`DiscInfo::system_area`): READ(10) of a real drive let the padding there through, bit errors included. On a CD their form is asked for when they are not zero, and a difference there does not make another disc in `same_disc`; the server offers them only when it has nothing else.
- Sectors outside data tracks are zeros without a read (`MmcDrive::read`), so the layout must never leave data out: a cut or contradictory table of contents is refused, and an open session that cannot be located leaves one sector that always reads as bad.
- Tests use `drive::fake::FakeDrive`; test discs are generated, never real ones.
