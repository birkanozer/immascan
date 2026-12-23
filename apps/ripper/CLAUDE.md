# apps/ripper

Optical disc reader in Rust. `core` (`ripper-core`, library): sector map, recovery engine, drives, disc description, ISO 9660 and UDF, file index. `agent` (binary `immascan-ripper`): `pair`, `run`, `index`. `desktop` (library `ripper-desktop`): what the window and tray icon of the Windows program show and ask for; no HTTP, no discs. In `core/src/drive`, `mmc.rs` holds the commands, recovery and sense handling for all systems; `linux.rs` (SG_IO) and `windows.rs` (SPTI, needs a handle for reading and writing) only find drives and send commands. The core API owns image and map; the agent only polls and sends sectors.

## Commands (repo root, no Rust on the host)

- `scripts/cargo.sh <cargo args>`: pinned container, runs as you, cache in `~/.cache/immascan/cargo`, output in `target/`. `test -p ripper-core`, `clippy --all-targets -- -D warnings`, `fmt --check`, `deny check licenses`. `CARGO_TARGET_DIR=$PWD/target/<name>` gives a parallel run its own output.
- Static binary: `scripts/cargo.sh build --release --target x86_64-unknown-linux-musl`.
- Windows: target `x86_64-pc-windows-gnullvm` (LLVM's mingw-w64, no GPL runtime), in the gate as `clippy --target … --workspace --lib --bins --examples`; not `--all-targets`, since `core/tests` uses Unix calls; a second line with `-p ripper-core --lib --profile test` covers the Windows-only tests. `docker/build-ripper.sh windows` in the pinned Rust image makes the release program and its licence file.
- Virtual-drive bench (outside the gate): `apps/ripper/vmtest/run.sh` boots QEMU with an IDE and two SCSI CD drives, injected read errors, an eject and an unplugged drive; prints `VMTEST PASS`.
- The whole path in the same machine: `uv run python apps/ripper/vmtest/agent.py` runs `immascan-ripper run` as an ordinary user against the API of the checkout (insert, stop, resume, bad sectors, download, eject, another disc); prints `VMTEST AGENT PASS`. Without a machine, on an image file: `scripts/tests/test_ripper_e2e.py` (binary built with `--features test-drive`, which no release has).
- Real Windows: `.github/workflows/ripper-desktop.yml` runs the unit tests and `wintest/drive.ps1` on a runner when `feature/m38-*` or `feature/m39-*` is pushed with changes here. The script prints what Windows and its virtual DVD drive answer, to an administrator and to an ordinary user; it checks nothing. The same facts from a real drive: the ignored tests `probe*` in `core/src/drive/windows.rs`.
- A real drive without a server: build `--example read_disc -p ripper-core` for the musl target, then `read_disc /dev/sr0 FOLDER [retry]`. An interrupted read goes on when run again. It prints the disc description and every fault by command and sense code.

## Rights on Linux (measured in the bench, kernel 6.12, uid 10001, no capabilities)

- Group `cdrom` (24) with read and write on the device file is enough: all commands the bench sends (TEST UNIT READY, READ(10), READ TOC, GET CONFIGURATION, READ DISC INFORMATION, READ CAPACITY, READ DISC STRUCTURE, SET CD SPEED) pass. No capability, no `privileged`.
- With a read-only device file everything works except SET CD SPEED (`EPERM`): the last pass then runs at full speed.
- Not sent in the bench: READ TRACK INFORMATION (only for DVDs with several sessions).
- In the container the machine's /dev is mounted at `/drives` (`IMMASCAN_DRIVES`) with the device rule `b 11:* rw` instead of `devices:`: it starts without a drive and finds one plugged in later; every other block device is refused, also for root.

## Conventions

- Permissive crates only (`deny.toml`); never read or copy GPL code (ddrescue, libcdio, libdvdread, kernel).
- At most 4 MiB in memory per chunk or buffer, never an image or a file.
- `SectorMap::mark` only raises a state (`unread < skipped < bad < good`); `retry` alone lowers `bad`. The sink accepts first, then the local map changes.
- `ReadError`: `Medium` for anything a scratch can cause (a wrong `Device` would make a damaged disc unfinishable), `Device` only for a dead drive or bus. "No medium" on a read counts only after TEST UNIT READY says it too.
- Sectors outside data tracks are zeros without a read (`MmcDrive::read`), so the layout must never leave data out: a cut or contradictory table of contents is refused, and an open session that cannot be located leaves one sector that always reads as bad.
- Tests use `drive::fake::FakeDrive`; test discs are generated, never real ones.
