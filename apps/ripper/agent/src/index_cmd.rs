//! `immascan-ripper index IMAGE MAP DISC`: the files of a disc image as NDJSON on stdout.
use std::fs::File;
use std::io::{self, BufReader, BufWriter, Write};
use std::process::ExitCode;

use ripper_core::index::index;

/// `args`: what follows `index`, the paths of the image, its `map.json` and its `info.json`.
pub fn run(args: &[String]) -> ExitCode {
    let [image, map, disc] = args else {
        eprintln!("usage: immascan-ripper index IMAGE MAP DISC");
        return ExitCode::from(2);
    };
    match list(image, map, disc) {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("index: {e}");
            ExitCode::FAILURE
        }
    }
}

fn list(image: &str, map: &str, disc: &str) -> io::Result<()> {
    let map = serde_json::from_reader(BufReader::new(File::open(map)?))?;
    let info = serde_json::from_reader(BufReader::new(File::open(disc)?))?;
    let mut out = BufWriter::new(io::stdout().lock());
    let mut written = Ok(());
    let summary = index(&mut File::open(image)?, &map, &info, &mut |entry| {
        if written.is_ok() {
            written = line(&mut out, &entry);
        }
    })?;
    written?;
    line(&mut out, &summary)?;
    out.flush()
}

fn line(out: &mut impl Write, value: &impl serde::Serialize) -> io::Result<()> {
    serde_json::to_writer(&mut *out, value)?;
    out.write_all(b"\n")
}
