# apps/ripper

Optical disc reader in Rust. `core` (`ripper-core`, library): sector map, recovery engine, drives, disc description, ISO 9660 and UDF, file index. `agent` (binary `immascan-ripper`): `pair`, `run`, `index`. The core API owns image and map; the agent only polls and sends sectors.

## Commands (repo root, no Rust on the host)

- `scripts/cargo.sh <cargo args>`: pinned container, runs as you, cache in `~/.cache/immascan/cargo`, output in `target/`. `test -p ripper-core`, `clippy --all-targets -- -D warnings`, `fmt --check`, `deny check licenses`. `CARGO_TARGET_DIR=$PWD/target/<name>` gives a parallel run its own output.
- Static binary: `scripts/cargo.sh build --release --target x86_64-unknown-linux-musl`.
- Virtual-drive bench (outside the gate): `apps/ripper/vmtest/run.sh` boots QEMU with an IDE and two SCSI CD drives, injected read errors, an eject and an unplugged drive; prints `VMTEST PASS`.
- The whole path in the same machine: `uv run python apps/ripper/vmtest/agent.py` runs `immascan-ripper run` as an ordinary user against the API of the checkout (insert, stop, resume, bad sectors, download, eject, another disc); prints `VMTEST AGENT PASS`. Without a machine, on an image file: `scripts/tests/test_ripper_e2e.py` (binary built with `--features test-drive`, which no release has).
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
- `ReadError::Form2` is not damage: READ(10) refuses Mode 2 Form 2 sectors with 5/64/00, and READ CD tells what they are (`LinuxDrive::form`). Padding (no video, audio or data bit in the submode, first 2048 bytes zero) is zeros and good; every other Form 2 sector is `bad` at once, because its 2324 bytes are not in the image. Good means that the image holds the sector: when in doubt it is `Medium`.
- The first 16 sectors of a data track (`DiscInfo::system_area`): READ(10) of a real drive let the padding there through, bit errors included. On a CD their form is asked for when they are not zero, and a difference there does not make another disc in `same_disc`; the server offers them only when it has nothing else.
- Sectors outside data tracks are zeros without a read (`LinuxDrive::read`), so the layout must never leave data out: a cut or contradictory table of contents is refused, and an open session that cannot be located leaves one sector that always reads as bad.
- Tests use `drive::fake::FakeDrive`; test discs are generated, never real ones.
