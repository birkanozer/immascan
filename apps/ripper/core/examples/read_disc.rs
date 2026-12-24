//! Reads the disc in a drive into a folder (`image.bin`, `map.json`, `info.json`) without a server; run again it goes on.
//! For the VM bench (apps/ripper/vmtest) and for trying a real drive: `read_disc DEVICE FOLDER [retry]`.
//! The films of a Video CD lie behind the disc's sectors in `image.bin`, as on the server.
use std::error::Error;
use std::fs::{self, File, OpenOptions};
use std::io::{Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use ripper_core::SECTOR;
use ripper_core::drive::{self, Drive, DriveId, DriveState, FILM};
use ripper_core::info::{DiscInfo, TrackKind};
use ripper_core::map::{SectorMap, State};
use ripper_core::recover::{Control, Progress, Sink, SinkError, recover};

struct Folder {
    image: File,
    /// Saved every second, so that a read can be interrupted.
    map: SectorMap,
    map_file: PathBuf,
    shown: Option<Instant>,
}

impl Folder {
    fn save(&self) -> Result<(), Box<dyn Error>> {
        let part = self.map_file.with_extension("part");
        self.image.sync_data()?;
        fs::write(&part, serde_json::to_vec(&self.map)?)?;
        Ok(fs::rename(part, &self.map_file)?)
    }
}

impl Sink for Folder {
    fn good(&mut self, lba: u64, unit: usize, data: &[u8]) -> Result<(), SinkError> {
        // films lie behind the disc's own sectors
        let start = if unit == FILM {
            self.map.sectors() * SECTOR as u64
        } else {
            0
        };
        let at = SeekFrom::Start(start + lba * unit as u64);
        let written = self.image.seek(at).and_then(|_| self.image.write_all(data));
        written.map_err(|e| SinkError(e.to_string()))?;
        let count = (data.len() / unit) as u64;
        self.map.mark(lba, count, State::Good);
        Ok(())
    }

    fn mark(&mut self, ranges: &[(u64, u64, State)]) -> Result<(), SinkError> {
        for &(lba, count, state) in ranges {
            self.map.mark(lba, count, state);
        }
        Ok(())
    }

    fn progress(&mut self, p: Progress) -> Control {
        if self
            .shown
            .is_none_or(|t| t.elapsed() > Duration::from_secs(1))
        {
            self.shown = Some(Instant::now());
            if let Err(e) = self.save() {
                println!("map.json: {e}");
                return Control::Stop;
            }
            println!(
                "pass {} sector {} {} kB/s",
                p.pass,
                p.lba,
                p.bytes_per_s / 1000
            );
        }
        Control::Continue
    }
}

fn main() -> Result<(), Box<dyn Error>> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let [dev, folder, ..] = &args[..] else {
        return Err("usage: read_disc DEVICE FOLDER [retry]".into());
    };
    let folder = Path::new(folder);
    let drives = drive::list(Path::new("/dev"));
    println!("drives {drives:?}");
    let found = drives.into_iter().find(|d| d.dev == Path::new(dev));
    // a drive that `list` misses is opened as named (Wine calls them fixed disks)
    let id = found.unwrap_or_else(|| DriveId {
        id: "by hand".into(),
        model: String::new(),
        dev: dev.into(),
    });
    let mut drive = drive::open(&id)?;
    let started = Instant::now();
    let mut state = drive.state();
    while state == DriveState::Loading && started.elapsed() < Duration::from_secs(60) {
        std::thread::sleep(Duration::from_secs(1));
        state = drive.state();
    }
    println!(
        "state {state:?} after {:?}, faults {:?}",
        started.elapsed(),
        drive.faults
    );
    let mut info = drive.info().map_err(|e| format!("{e:?}"))?;
    info.films = info.tracks.iter().any(|t| t.kind == TrackKind::VideoCd);
    println!("info {}", serde_json::to_string(&info)?);
    if state != DriveState::Ready {
        return Ok(());
    }

    fs::create_dir_all(folder)?;
    let info_file = folder.join("info.json");
    if let Ok(json) = fs::read(&info_file) {
        let mut before: DiscInfo = serde_json::from_slice(&json)?;
        if before.volume_sha256.is_none() || info.volume_sha256.is_none() {
            // not readable every time on a damaged disc
            before.volume_sha256.clone_from(&info.volume_sha256);
            before.label.clone_from(&info.label);
        }
        if before != info {
            return Err("the folder holds another disc".into());
        }
    }
    fs::write(info_file, serde_json::to_vec(&info)?)?;
    let map_file = folder.join("map.json");
    let mut map = match fs::read(&map_file) {
        Ok(json) => serde_json::from_slice(&json)?,
        Err(_) => SectorMap::new(info.sectors),
    };
    if args.get(2).is_some_and(|a| a == "retry") {
        map.retry();
    }
    let image = OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(folder.join("image.bin"))?;
    let unit = SECTOR + if info.films { FILM } else { 0 };
    image.set_len(info.sectors * unit as u64)?;
    let mut sink = Folder {
        image,
        map: map.clone(),
        map_file,
        shown: None,
    };
    let outcome = recover(&mut drive, &mut map, &info.regions(info.films), &mut sink);
    sink.save()?;
    drive.set_slow(false);
    println!(
        "outcome {outcome:?} after {:?}, faults {:?}",
        started.elapsed(),
        drive.faults
    );
    println!(
        "good {} bad {}",
        map.count(State::Good),
        map.count(State::Bad)
    );
    Ok(())
}
