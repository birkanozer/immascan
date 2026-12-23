//! The index against images of genisoimage and xorriso, one that the Linux kernel filled, and built ones.
mod common;

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::{self, Cursor, Read, Seek, SeekFrom};
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Duration, Instant};

use common::{Kind, MTIME, Piece, SECTOR, START, Writer, is_sealed, put, seal};
use ripper_core::index::{Entry, Summary, index};
use ripper_core::info::{DiscInfo, Media, Session, Track, TrackKind};
use ripper_core::map::{SectorMap, State};

type Files = BTreeMap<String, Vec<u8>>;

fn info(sessions: &[u64]) -> DiscInfo {
    DiscInfo {
        media: Media::Dvd,
        sector_bytes: 2048,
        sectors: 0,
        label: None,
        sessions: sessions
            .iter()
            .map(|&first_lba| Session { first_lba })
            .collect(),
        tracks: Vec::new(),
        volume_sha256: None,
        encrypted: false,
    }
}

/// All sectors good except the given ones.
fn map(sectors: u64, bad: &[u64]) -> SectorMap {
    let mut map = SectorMap::new(sectors);
    for &lba in bad {
        map.mark(lba, 1, State::Bad);
    }
    let mut from = 0;
    for &lba in bad.iter().chain([&sectors]) {
        map.mark(from, lba - from, State::Good);
        from = lba + 1;
    }
    map
}

fn run(img: &mut (impl Read + Seek), map: &SectorMap, info: &DiscInfo) -> (Vec<Entry>, Summary) {
    let mut entries = Vec::new();
    let summary = index(img, map, info, &mut |e| entries.push(e)).unwrap();
    (entries, summary)
}

fn list(img: &[u8], bad: &[u64], sessions: &[u64]) -> (Vec<Entry>, Summary) {
    let sectors = (img.len() / SECTOR) as u64;
    run(&mut Cursor::new(img), &map(sectors, bad), &info(sessions))
}

/// A file as a download would join it.
fn content(img: &[u8], e: &Entry) -> Vec<u8> {
    let mut all = Vec::new();
    for &(at, len) in &e.extents {
        match at {
            Some(at) => all.extend(&img[at as usize..(at + len) as usize]),
            None => all.resize(all.len() + len as usize, 0),
        }
    }
    all
}

fn check_all(
    img: &[u8],
    (entries, summary): &(Vec<Entry>, Summary),
    filesystem: &str,
    files: &Files,
) {
    assert_eq!(summary.filesystem, Some(filesystem));
    assert_eq!(summary.warnings, [""; 0]);
    let found: Files = entries
        .iter()
        .map(|e| (e.path.clone(), content(img, e)))
        .collect();
    assert_eq!(
        found.keys().collect::<Vec<_>>(),
        files.keys().collect::<Vec<_>>()
    );
    assert!(found == *files, "contents differ");
    assert_eq!(entries.len(), files.len());
    for e in entries {
        assert_eq!(e.size, files[&e.path].len() as u64);
        assert!(e.bad.is_empty() && e.mtime.is_some());
    }
}

fn noise(seed: u64, len: usize) -> Vec<u8> {
    let mut rng = Rng(seed);
    (0..len).map(|_| rng.next() as u8).collect()
}

struct Rng(u64);
impl Rng {
    fn next(&mut self) -> u64 {
        self.0 = self
            .0
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        self.0 >> 32
    }
    fn below(&mut self, n: usize) -> usize {
        self.next() as usize % n
    }
}

fn sample() -> Files {
    let mut files = Files::from([
        ("Doğum günü/ŞÜKRÜ.JPG".into(), noise(1, 5000)),
        ("Doğum günü/küçük.txt".into(), b"iyi ki var".to_vec()),
        ("a/b/c/long.bin".into(), noise(2, 90_000)),
        ("empty".into(), Vec::new()),
    ]);
    for i in 0..60 {
        files.insert(
            format!("many/photo number {i:03}.txt"),
            format!("file {i}").into_bytes(),
        );
    }
    files
}

fn scratch(name: &str) -> PathBuf {
    let dir = Path::new(env!("CARGO_TARGET_TMPDIR")).join(name);
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn write_tree(dir: &Path, files: &Files) {
    for (path, data) in files {
        let path = dir.join(path);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, data).unwrap();
    }
}

/// The image a tool makes of a tree; `args` before the output and the tree.
fn make(name: &str, tool: &[&str], files: &Files) -> Vec<u8> {
    let dir = scratch(name);
    write_tree(&dir.join("tree"), files);
    let out = Command::new(tool[0])
        .args(&tool[1..])
        .args(["-quiet", "-o", "image", "tree"])
        .current_dir(&dir)
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    fs::read(dir.join("image")).unwrap()
}

const GENISOIMAGE: [&str; 3] = ["genisoimage", "-input-charset", "utf-8"];

fn genisoimage(name: &str, args: &[&str], files: &Files) -> Vec<u8> {
    make(name, &[&GENISOIMAGE, args].concat(), files)
}

/// The sample files in an image of our own, with holes, continued descriptors and a deleted file.
fn udf(kind: Kind) -> (Vec<u8>, Files) {
    let mut files = sample();
    let mut w = Writer::new(kind);
    let root = w.dir(None, None, &[]);
    let old = w.file(&[Piece::Data(b"deleted")]);
    let long = &files["a/b/c/long.bin"];
    let long: Vec<Piece> = [
        &long[..2048 * 3],
        &long[2048 * 3..2048 * 4],
        &long[2048 * 4..],
    ]
    .map(Piece::Data)
    .into();
    let long = w.file(&long);
    let c = w.dir(None, Some(root), &[("long.bin", 0, long), ("old", 4, old)]);
    let b = w.dir(None, Some(root), &[("c", 2, c)]);
    let a = w.dir(None, Some(root), &[("b", 2, b)]);
    let photo = w.file(&[Piece::Data(&files["Doğum günü/ŞÜKRÜ.JPG"])]);
    let text = w.file(&[Piece::Data(&files["Doğum günü/küçük.txt"])]);
    let birthday = w.dir(
        None,
        Some(root),
        &[("ŞÜKRÜ.JPG", 0, photo), ("küçük.txt", 0, text)],
    );
    let many: Vec<(String, u32)> = files
        .iter()
        .filter_map(|(path, data)| Some((path.strip_prefix("many/")?.to_owned(), data)))
        .map(|(name, data)| (name, w.file(&[Piece::Data(data)])))
        .collect();
    let many: Vec<_> = many.iter().map(|(name, icb)| (&**name, 0, *icb)).collect();
    let many = w.dir(None, Some(root), &many);
    let empty = w.file(&[]);
    let (head, tail) = (noise(3, 2048), noise(4, 100));
    let sparse = w.file(&[Piece::Data(&head), Piece::Hole(4096), Piece::Data(&tail)]);
    files.insert("sparse".into(), [head, vec![0; 4096], tail].concat());
    let entries = [
        ("Doğum günü", 2, birthday),
        ("a", 2, a),
        ("empty", 0, empty),
        ("many", 2, many),
        ("sparse", 0, sparse),
    ];
    w.dir(Some(root), None, &entries);
    (w.finish(root), files)
}

/// UDF 2.01 with a sparing table (packet-written CD-RW), formatted by mkudffs and filled by the Linux kernel.
fn sparable() -> Vec<u8> {
    let file = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/udf/sparable-201.img.gz");
    let out = Command::new("gzip").args(["-dc", file]).output().unwrap();
    assert!(out.status.success());
    out.stdout
}

fn u16_at(b: &[u8], at: usize) -> usize {
    u16::from_le_bytes([b[at], b[at + 1]]).into()
}
fn u32_at(b: &[u8], at: usize) -> usize {
    u32::from_le_bytes(b[at..at + 4].try_into().unwrap()) as usize
}

/// Sector of the first intact descriptor with this tag.
fn find_tag(img: &[u8], id: u16) -> usize {
    let is = |s: &[u8]| s[..2] == id.to_le_bytes() && is_sealed(s);
    img.chunks(SECTOR).position(is).unwrap()
}

/// Moves the packets that hold these sectors to the spare area, as a drive writer does with worn-out ones,
/// and destroys the originals.
fn move_packets(img: &mut [u8], sectors: &[usize]) {
    let start = u32_at(img, find_tag(img, 5) * SECTOR + 188);
    let map = find_tag(img, 6) * SECTOR + 440;
    let map = (0..2).fold(map, |at, _| {
        if img[at] == 2 {
            at
        } else {
            at + usize::from(img[at + 1])
        }
    });
    let packet = u16_at(img, map + 40);
    let moved: BTreeSet<usize> = sectors
        .iter()
        .map(|s| (s - start) / packet * packet)
        .collect();
    let tables: Vec<usize> = (0..img[map + 42].into())
        .map(|i| u32_at(img, map + 48 + 4 * i) * SECTOR)
        .collect();
    for (i, &from) in moved.iter().enumerate() {
        let entry = 56 + 8 * i;
        let to = u32_at(img, tables[0] + entry + 4) * SECTOR;
        let old = (start + from) * SECTOR;
        img.copy_within(old..old + packet * SECTOR, to);
        img[old..old + packet * SECTOR].fill(0xaa);
        for &table in &tables {
            assert_eq!(u32_at(img, table + entry), 0xffff_ffff);
            put(img, table + entry, &(from as u32).to_le_bytes());
        }
    }
    for table in tables {
        let len = 56 + 8 * u16_at(img, table + 48);
        seal(&mut img[table..table + len.next_multiple_of(SECTOR)]);
    }
}

fn sparable_moved() -> Vec<u8> {
    let mut img = sparable();
    let (entries, _) = list(&img, &[], &[0]);
    let long = entries
        .iter()
        .find(|e| e.path.ends_with("long.bin"))
        .unwrap();
    let data = long.extents[0].0.unwrap() as usize / SECTOR;
    let file_set = find_tag(&img, 256);
    move_packets(&mut img, &[file_set, data + 40]);
    img
}

/// Zeros behind `head`, and `tail` at the very end: a full disc without its memory.
struct Long {
    head: Vec<u8>,
    tail: Vec<u8>,
    len: u64,
    pos: u64,
}

impl Read for Long {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let n = (self.len - self.pos).min(buf.len() as u64) as usize;
        let tail = self.len - self.tail.len() as u64;
        for (at, b) in (self.pos..).zip(&mut buf[..n]) {
            *b = match self.head.get(at as usize) {
                Some(b) => *b,
                None if at >= tail => self.tail[(at - tail) as usize],
                None => 0,
            };
        }
        self.pos += n as u64;
        Ok(n)
    }
}

impl Seek for Long {
    fn seek(&mut self, to: SeekFrom) -> io::Result<u64> {
        self.pos = match to {
            SeekFrom::Start(n) => n,
            SeekFrom::End(0) => self.len,
            _ => unimplemented!(),
        };
        Ok(self.pos)
    }
}

/// A plain ISO 9660 image: descriptors and a root directory of `(name, flags, block, size)`.
fn iso(records: impl Iterator<Item = (String, u8, u32, u32)>) -> Vec<u8> {
    let record = |name: &[u8], flags, block: u32, size: u32| {
        let mut b = vec![0; (33 + name.len()).next_multiple_of(2)];
        b[0] = b.len() as u8;
        put(
            &mut b,
            2,
            &[block.to_le_bytes(), block.to_be_bytes()].concat(),
        );
        put(
            &mut b,
            10,
            &[size.to_le_bytes(), size.to_be_bytes()].concat(),
        );
        put(&mut b, 18, &[106, 7, 1, 12, 0, 0, 0, flags]);
        put(&mut b, 28, &[1, 0, 0, 1, name.len() as u8]);
        put(&mut b, 33, name);
        b
    };
    let mut dir = record(&[0], 2, 18, 0);
    for (name, flags, block, size) in records {
        let r = record(name.as_bytes(), flags, block, size);
        if dir.len() % SECTOR + r.len() > SECTOR {
            dir.resize(dir.len().next_multiple_of(SECTOR), 0);
        }
        dir.extend(r);
    }
    dir.resize(dir.len().next_multiple_of(SECTOR), 0);
    let mut img = vec![0; 18 * SECTOR];
    put(&mut img, 16 * SECTOR, b"\x01CD001\x01");
    put(&mut img, 16 * SECTOR + 128, &[0, 8, 8, 0]);
    put(
        &mut img,
        16 * SECTOR + 156,
        &record(&[0], 2, 18, dir.len() as u32),
    );
    put(&mut img, 17 * SECTOR, b"\xffCD001\x01");
    img.extend(dir);
    img
}

fn quick<T>(f: impl FnOnce() -> T) -> T {
    let start = Instant::now();
    let result = f();
    assert!(
        start.elapsed() < Duration::from_secs(5),
        "took {:?}",
        start.elapsed()
    );
    result
}

#[test]
fn joliet_turkish_names() {
    let files = sample();
    let img = genisoimage("joliet", &["-J"], &files);
    let found = list(&img, &[], &[0]);
    check_all(&img, &found, "iso9660", &files);
    assert!(found.0.iter().any(|e| e.path == "Doğum günü/ŞÜKRÜ.JPG"));
}

#[test]
fn rock_ridge_long_and_deep() {
    // long names need continuation areas, deep directories are moved to the root
    let mut files = sample();
    files.insert(
        format!("{}/{}.jpg", "d".repeat(200), "ü".repeat(120)),
        noise(5, 3000),
    );
    files.insert("1/2/3/4/5/6/7/8/9/10/11/deep.jpg".into(), noise(6, 3000));
    let img = genisoimage("rock-ridge", &["-R"], &files);
    check_all(&img, &list(&img, &[], &[0]), "iso9660", &files);
    let img = make(
        "xorriso",
        &["xorriso", "-as", "mkisofs", "-R", "-iso-level", "3"],
        &files,
    );
    check_all(&img, &list(&img, &[], &[0]), "iso9660", &files);
}

#[test]
fn plain_names_without_version() {
    let files = Files::from([
        ("DIR/README".into(), noise(1, 10)),
        ("A.JPG".into(), noise(2, 10)),
    ]);
    let img = genisoimage("plain", &[], &files);
    check_all(&img, &list(&img, &[], &[0]), "iso9660", &files);
}

#[test]
fn links_are_not_files() {
    let dir = scratch("links");
    write_tree(&dir.join("tree"), &sample());
    std::os::unix::fs::symlink("empty", dir.join("tree/link")).unwrap();
    let ok = Command::new("genisoimage")
        .args(["-quiet", "-R", "-o", "image", "tree"])
        .current_dir(&dir)
        .status()
        .unwrap()
        .success();
    assert!(ok);
    let img = fs::read(dir.join("image")).unwrap();
    check_all(&img, &list(&img, &[], &[0]), "iso9660", &sample());
}

/// Adds a session with `files`, which takes over what the disc has (`import`) or not. Returns its start.
fn add_session(name: &str, img: &mut Vec<u8>, args: &[&str], files: &Files, import: bool) -> u64 {
    let dir = scratch(name);
    let start = (img.len() / SECTOR).next_multiple_of(16) + 160;
    img.resize(start * SECTOR, 0);
    fs::write(dir.join("disc"), &img).unwrap();
    write_tree(&dir.join("tree"), files);
    let out = Command::new("genisoimage")
        .args(["-quiet", "-input-charset", "utf-8"])
        .args(args)
        .args(["-C", &format!("0,{start}"), "-o", "image"])
        .args(if import { &["-M", "disc"][..] } else { &[] })
        .arg("tree")
        .current_dir(&dir)
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    img.extend(fs::read(dir.join("image")).unwrap());
    start as u64
}

fn prefixed(prefix: &str, files: &Files) -> Files {
    files
        .iter()
        .map(|(path, data)| (format!("{prefix}/{path}"), data.clone()))
        .collect()
}

#[test]
fn multisession_lists_both_sessions() {
    let first = sample();
    let second = Files::from([("new/second.jpg".into(), noise(9, 7000))]);
    let mut img = genisoimage("import", &["-J", "-R"], &first);
    let start = add_session("import-2", &mut img, &["-J", "-R"], &second, true);
    // taken over: nothing twice, not even the empty file
    let both = first
        .iter()
        .chain(&second)
        .map(|(p, d)| (p.clone(), d.clone()))
        .collect();
    check_all(&img, &list(&img, &[], &[0, start]), "iso9660", &both);

    // the second session's descriptors are gone: what the first one has, and a warning
    let bad: Vec<u64> = (start + 16..start + 20).collect();
    let (entries, summary) = list(&img, &bad, &[0, start]);
    assert_eq!(entries.len(), first.len());
    assert!(entries.iter().all(|e| first.contains_key(&e.path)));
    assert_eq!(summary.warnings, ["last_session_unreadable"]);
}

#[test]
fn sessions_without_import_are_all_listed() {
    let [first, second, third] = [1, 2, 3].map(|n| {
        let own = (format!("only {n}.jpg"), noise(n, 5000));
        Files::from([
            own,
            ("photo.jpg".into(), noise(n + 10, 3000)),
            ("none".into(), vec![]),
        ])
    });
    for (args, filesystem) in [(&["-J"][..], "iso9660"), (&["-udf"], "udf")] {
        let mut img = genisoimage("separate", args, &first);
        let b = add_session("separate-2", &mut img, args, &second, false);
        let c = add_session("separate-3", &mut img, args, &third, false);
        let mut all = third.clone();
        all.extend(prefixed("session 2", &second));
        all.extend(prefixed("session 1", &first));
        // an empty file has no content of its own: the same path is the same file
        all.retain(|path, _| !path.starts_with("session") || !path.ends_with("/none"));
        check_all(&img, &list(&img, &[], &[0, b, c]), filesystem, &all);

        // one of the earlier sessions is lost
        let bad: Vec<u64> = (b + 16..c).collect();
        let (entries, summary) = list(&img, &bad, &[0, b, c]);
        assert_eq!(entries.len(), 5);
        assert_eq!(summary.warnings, ["session_unreadable"]);

        // an audio session has no files to miss
        let mut info = info(&[0, b, c]);
        let track = |n, lba, sectors, kind| Track {
            n,
            lba,
            sectors,
            kind,
        };
        let sectors = (img.len() / SECTOR) as u64;
        info.tracks = vec![
            track(1, 0, 1000, TrackKind::Audio),
            track(2, b, c - b, TrackKind::Data),
            track(3, c, sectors - c, TrackKind::Data),
        ];
        let (entries, summary) = run(&mut Cursor::new(&img), &map(sectors, &[]), &info);
        assert_eq!((entries.len(), summary.warnings.len()), (5, 0));
    }
}

#[test]
fn replaced_file_keeps_its_older_version() {
    let old = Files::from([
        ("a.jpg".into(), noise(1, 5000)),
        ("b.jpg".into(), noise(2, 5000)),
    ]);
    // another size: genisoimage takes a file of equal size and time for the old one
    let new = Files::from([("a.jpg".into(), noise(3, 5100))]);
    let mut img = genisoimage("replaced", &["-R"], &old);
    let start = add_session("replaced-2", &mut img, &["-R"], &new, true);
    let mut all = old.clone();
    all.extend(new);
    all.insert("session 1/a.jpg".into(), old["a.jpg"].clone());
    check_all(&img, &list(&img, &[], &[0, start]), "iso9660", &all);
}

#[test]
fn many_sessions_share_one_budget() {
    // 200 sessions that all are the same crafted root directory: 5000 files over a disc full of damage
    let sectors = 200_000;
    let head = iso((0..5000).map(|i| (format!("{i}"), 0, 0, sectors * 2048)));
    let used = head.len() / SECTOR;
    let mut img = head.clone();
    let mut starts = vec![0];
    for i in 1..200 {
        let start = (used + 40 * i) * SECTOR;
        img.resize(start + 40 * SECTOR, 0);
        img.copy_within(16 * SECTOR..18 * SECTOR, start + 16 * SECTOR);
        starts.push((start / SECTOR) as u64);
    }
    let read = (img.len() / SECTOR) as u64;
    let mut map = SectorMap::new(sectors.into());
    map.mark(0, read, State::Good);
    for lba in (read + 1..sectors.into()).step_by(2) {
        map.mark(lba, 1, State::Good);
    }
    let mut img = Long {
        head: img,
        tail: Vec::new(),
        len: u64::from(sectors) * 2048,
        pos: 0,
    };
    let (_, summary) = quick(|| run(&mut img, &map, &info(&starts)));
    assert_eq!(summary.warnings, ["limit_reached"]);
}

#[test]
fn udf_102_bridge() {
    let files = sample();
    let img = genisoimage("bridge", &["-J", "-R", "-udf"], &files);
    check_all(&img, &list(&img, &[], &[0]), "udf", &files);
    // without the first anchor, and without any
    let last = (img.len() / SECTOR) as u64 - 1;
    check_all(&img, &list(&img, &[256], &[0]), "udf", &files);
    check_all(&img, &list(&img, &[256, last], &[0]), "udf", &files);

    // a file entry is lost in UDF only: ISO 9660 has more
    let entry = (257..img.len() / SECTOR)
        .rfind(|&i| {
            img[i * SECTOR..][..2] == 261u16.to_le_bytes()
                && is_sealed(&img[i * SECTOR..][..SECTOR])
        })
        .unwrap();
    check_all(&img, &list(&img, &[entry as u64], &[0]), "iso9660", &files);
}

#[test]
fn udf_150_vat() {
    let (img, files) = udf(Kind::Vat150);
    check_all(&img, &list(&img, &[], &[0]), "udf", &files);
    assert_eq!(list(&img, &[], &[0]).0[0].mtime.as_deref(), Some(MTIME));
}

#[test]
fn udf_201_vat() {
    let (mut img, files) = udf(Kind::Vat201);
    check_all(&img, &list(&img, &[], &[0]), "udf", &files);
    // the drive counts run-out sectors at the end that cannot be read
    let last = (img.len() / SECTOR) as u64;
    img.resize(img.len() + 2 * SECTOR, 0);
    check_all(&img, &list(&img, &[last, last + 1], &[0]), "udf", &files);
}

#[test]
fn udf_201_sparable() {
    let img = sparable();
    check_all(&img, &list(&img, &[], &[0]), "udf", &sample());
    let img = sparable_moved();
    check_all(&img, &list(&img, &[], &[0]), "udf", &sample());
}

#[test]
fn udf_250_metadata() {
    let (img, files) = udf(Kind::Metadata250);
    check_all(&img, &list(&img, &[], &[0]), "udf", &files);
    // the mirror stands in for what is lost of the metadata file: its entry, or blocks of it
    let main = u64::from(START + common::PIECES[0].0);
    for bad in [vec![u64::from(START) + 30], (main..main + 24).collect()] {
        check_all(&img, &list(&img, &bad, &[0]), "udf", &files);
    }
}

#[test]
fn every_file_hash_matches() {
    // odd sizes around sector borders, in every kind of image a tool writes
    let files: Files = [1, 2047, 2048, 2049, 4096, 65_536, 65_537, 3_000_001]
        .iter()
        .map(|&len| (format!("DIR/F{len}.BIN"), noise(len as u64, len)))
        .collect();
    for (name, args) in [
        ("plain", &["-l"][..]),
        ("joliet", &["-J"]),
        ("rr", &["-R"]),
        ("udf", &["-udf"]),
    ] {
        let img = genisoimage(&format!("hashes-{name}"), args, &files);
        let filesystem = if name == "udf" { "udf" } else { "iso9660" };
        check_all(&img, &list(&img, &[], &[0]), filesystem, &files);
    }
}

#[test]
fn bad_sectors_become_file_ranges() {
    let files = Files::from([
        ("a.bin".into(), noise(1, 10_000)),
        ("b.bin".into(), noise(2, 10_000)),
    ]);
    let img = genisoimage("bad", &["-J"], &files);
    let (entries, _) = list(&img, &[], &[0]);
    let at = entries[0].extents[0].0.unwrap() / SECTOR as u64;
    let (entries, summary) = list(&img, &[at + 2], &[0]);
    assert_eq!(entries[0].bad, [(4096, 2048)]);
    assert_eq!(entries[1].bad, []);
    assert_eq!(summary.warnings, [""; 0]);
    let (entries, _) = list(&img, &[at, at + 3, at + 4], &[0]);
    assert_eq!(entries[0].bad, [(0, 2048), (6144, 3856)]); // the last sector is only partly used

    // stored as good zeros, but in no data track
    let mut info = info(&[0]);
    let track = |n, lba, sectors, kind| Track {
        n,
        lba,
        sectors,
        kind,
    };
    info.tracks = vec![
        track(1, 0, at + 1, TrackKind::Data),
        track(2, at + 1, 1000, TrackKind::Audio),
    ];
    let sectors = (img.len() / SECTOR) as u64;
    let (entries, _) = run(&mut Cursor::new(&img), &map(sectors, &[]), &info);
    assert_eq!(entries[0].bad, [(2048, 7952)]);
}

#[test]
fn bad_directory_loses_only_itself() {
    let files = sample();
    let img = genisoimage("bad-directory", &["-R"], &files);
    let (entries, _) = list(&img, &[], &[0]);
    let at = img
        .windows(16)
        .position(|w| w == b"photo number 000")
        .unwrap()
        / SECTOR;
    let (left, summary) = list(&img, &[at as u64], &[0]);
    assert_eq!(summary.warnings, ["directory_unreadable"]);
    assert!(left.len() < entries.len());
    assert!(
        entries
            .iter()
            .filter(|e| !e.path.starts_with("many/"))
            .all(|e| left.contains(e))
    );

    let (img, files) = udf(Kind::Vat201);
    let at = img
        .windows(16)
        .rposition(|w| w == b"photo number 000")
        .unwrap()
        / SECTOR;
    let (left, summary) = list(&img, &[at as u64], &[0]);
    assert_eq!(summary.warnings, ["directory_unreadable"]);
    let many = left.iter().filter(|e| e.path.starts_with("many/")).count();
    // the directory has two sectors, and the second one still counts
    assert!((1..60).contains(&many), "{many}");
    assert_eq!(left.len() - many, files.len() - 60);
}

#[test]
fn directory_loop_ends() {
    let img = iso([("LOOP".into(), 2, 18, 2048), ("A.JPG;1".into(), 0, 18, 100)].into_iter());
    let (entries, summary) = list(&img, &[], &[0]);
    assert_eq!(entries.len(), 1);
    assert_eq!(summary.warnings, ["directory_loop"]);

    let mut w = Writer::new(Kind::Metadata250);
    let root = w.dir(None, None, &[]);
    let file = w.file(&[Piece::Data(b"x")]);
    let sub = w.dir(None, Some(root), &[("up", 2, root)]);
    w.dir(
        Some(root),
        None,
        &[("self", 2, root), ("sub", 2, sub), ("file", 0, file)],
    );
    let (entries, summary) = list(&w.finish(root), &[], &[0]);
    assert_eq!(entries.len(), 1);
    assert_eq!(summary.warnings, ["directory_loop"]);
}

#[test]
fn depth_ends() {
    let mut w = Writer::new(Kind::Vat201);
    let mut dir = w.file(&[]);
    let mut flags = 0;
    for _ in 0..100 {
        dir = w.dir(None, None, &[("d", flags, dir)]);
        flags = 2;
    }
    let (entries, summary) = list(&w.finish(dir), &[], &[0]);
    assert_eq!(
        (entries.len(), summary.warnings),
        (0, vec!["limit_reached"])
    );
}

#[test]
fn extent_past_the_end_is_clipped() {
    let img = iso([("A.JPG".into(), 0, 18, 5000), ("B.JPG".into(), 0, 9999, 10)].into_iter());
    assert_eq!(img.len(), 19 * SECTOR);
    let (entries, _) = list(&img, &[], &[0]);
    assert_eq!(
        (entries[0].size, &*entries[0].extents),
        (5000, &[(Some(18 * 2048), 2048)][..])
    );
    assert_eq!(entries[0].bad, [(2048, 2952)]);
    assert_eq!(
        (&*entries[1].extents, &*entries[1].bad),
        (&[][..], &[(0, 10)][..])
    );

    // a piece in the middle: the place holder keeps what follows where it belongs
    let mut w = Writer::new(Kind::Vat201);
    let data = noise(1, 2048);
    let file = w.file(&[
        Piece::Data(&data),
        Piece::At(2048, 0, 5_000_000),
        Piece::Data(&data),
    ]);
    let root = w.dir(None, None, &[("f", 0, file)]);
    let img = w.finish(root);
    let (entries, _) = list(&img, &[], &[0]);
    assert_eq!(entries[0].bad, [(2048, 2048)]);
    assert_eq!(
        content(&img, &entries[0]),
        [&data[..], &[0; 2048], &data].concat()
    );
}

#[test]
fn large_files_have_several_records() {
    let part = 4_294_965_248; // the largest multiple of a sector in 32 bits
    let records = [
        ("BIG.VOB", 0x80, 1000, part),
        ("BIG.VOB", 0, 3_000_000, 5000),
        ("C", 0, 20, 1),
    ];
    let head = iso(records.into_iter().map(|(n, f, b, s)| (n.into(), f, b, s)));
    let sectors = 3_100_000;
    let mut img = Long {
        head,
        tail: Vec::new(),
        len: sectors * 2048,
        pos: 0,
    };
    let (entries, summary) = run(&mut img, &map(sectors, &[]), &info(&[0]));
    assert_eq!(entries.len(), 2);
    assert_eq!(entries[0].size, u64::from(part) + 5000);
    let extents = [
        (Some(1000 * 2048), part.into()),
        (Some(3_000_000 * 2048), 5000),
    ];
    assert_eq!(entries[0].extents, extents);
    assert_eq!(summary.warnings, [""; 0]);
}

#[test]
fn rewritten_entry_on_write_once_disc() {
    let mut w = Writer::new(Kind::Vat201);
    let newest = w.file(&[Piece::Data(b"newest")]);
    let second = w.file(&[Piece::Data(b"second")]);
    w.replace(second, newest);
    let first = w.file(&[Piece::Data(b"first")]);
    w.replace(first, second);
    // and one that leads to itself
    let endless = w.file(&[Piece::Data(b"x")]);
    w.replace(endless, endless);
    let root = w.dir(None, None, &[("a", 0, first), ("b", 0, endless)]);
    let img = w.finish(root);
    let (entries, _) = quick(|| list(&img, &[], &[0]));
    assert_eq!(content(&img, &entries[0]), b"newest");
    assert_eq!(content(&img, &entries[1]), b"x");
}

/// Sector of the last VAT's own entry, and of the one before it when there is one.
fn vat_entries(img: &[u8]) -> Vec<usize> {
    let sector = |i: usize| &img[i * SECTOR..(i + 1) * SECTOR];
    (0..img.len() / SECTOR)
        .filter(|&i| sector(i)[..2] == 266u16.to_le_bytes() && sector(i)[27] == 248)
        .collect()
}

#[test]
fn older_vat_is_not_silent() {
    // a second VAT, at the end of the same disc, after one more file was written
    let mut w = Writer::new(Kind::Vat201);
    let old = w.file(&[Piece::Data(b"old")]);
    let root = w.dir(None, None, &[("old", 0, old)]);
    w.close();
    let new = w.file(&[Piece::Data(b"new")]);
    w.dir(Some(root), None, &[("old", 0, old), ("new", 0, new)]);
    let img = w.finish(root);
    let last = (img.len() / SECTOR) as u64 - 1;
    let vats = vat_entries(&img);
    assert_eq!((vats.len(), vats[1] as u64), (2, last));
    let (entries, summary) = list(&img, &[], &[0]);
    assert_eq!((entries.len(), summary.warnings.len()), (2, 0));
    // the newest one is lost
    let (_, summary) = list(&img, &[last], &[0]);
    assert!(summary.warnings.contains(&"outdated_data"), "{summary:?}");
    // and with it everything that was written after the older one: many unreadable sectors behind that
    let bad: Vec<u64> = (vats[0] as u64 + 1..=last).collect();
    let (entries, summary) = list(&img, &bad, &[0]);
    assert!(summary.warnings.contains(&"outdated_data"), "{summary:?}");
    assert!(entries.iter().all(|e| e.path != "new"));
}

#[test]
fn older_entry_is_not_silent() {
    let build = |w: &mut Writer| {
        let newest = w.file(&[Piece::Data(b"newest")]);
        let old = w.file(&[Piece::Data(b"old")]);
        w.replace(old, newest);
        (newest, old)
    };
    let mut w = Writer::new(Kind::Vat201);
    let (newest, old) = build(&mut w);
    let at = [newest, old + 1].map(|block| u64::from(START + w.vat[block as usize]));
    let root = w.dir(None, None, &[("a", 0, old)]);
    let img = w.finish(root);
    assert_eq!(list(&img, &[], &[0]).1.warnings, [""; 0]);
    for bad in at {
        let (entries, summary) = list(&img, &[bad], &[0]);
        assert_eq!(content(&img, &entries[0]), b"old");
        assert_eq!(summary.warnings, ["outdated_data"]);
    }
}

#[test]
fn file_with_lost_records_is_damaged() {
    let part = 4_294_965_248;
    let sectors = 3_100_000;
    let run = |records: &[(&str, u8, u32, u32)], bad: &[u64]| {
        let head = iso(records.iter().map(|&(n, f, b, s)| (n.into(), f, b, s)));
        let mut img = Long {
            head,
            tail: Vec::new(),
            len: sectors * 2048,
            pos: 0,
        };
        run(&mut img, &map(sectors, bad), &info(&[0]))
    };
    let damaged = |e: &Entry| e.size == u64::from(part) + 1 && e.bad == [(u64::from(part), 1)];
    // the next record is another file
    let (entries, summary) = run(&[("BIG", 0x80, 1000, part), ("C", 0, 900, 10)], &[]);
    assert_eq!(entries.len(), 2);
    assert!(damaged(&entries[0]) && entries[1].bad.is_empty());
    assert_eq!(summary.warnings, ["file_unreadable"]);
    // the directory ends
    let (entries, _) = run(&[("BIG", 0x80, 1000, part)], &[]);
    assert!(damaged(&entries[0]));

    // 47 records of 42 bytes and the first one leave room for one more in sector 18: the big file is split
    let small: Vec<String> = (0..47).map(|i| format!("A{i:08}")).collect();
    let mut records: Vec<_> = small.iter().map(|n| (&**n, 0, 900, 10)).collect();
    records.extend([
        ("BIG", 0x80, 1000, part),
        ("BIG", 0, 3_000_000, 5000),
        ("C", 0, 900, 10),
    ]);
    let img = iso(records.iter().map(|&(n, f, b, s)| (n.into(), f, b, s)));
    let first = img.windows(4).position(|w| w == b"\x03BIG").unwrap() / SECTOR;
    let last = img.windows(4).rposition(|w| w == b"\x03BIG").unwrap() / SECTOR;
    assert_eq!((first, last), (18, 19));
    let (entries, summary) = run(&records, &[19]);
    assert!(damaged(entries.last().unwrap()));
    assert_eq!(
        summary.warnings,
        ["directory_unreadable", "file_unreadable"]
    );
    // its first record is lost: what is left looks like a file of its own
    let (entries, summary) = run(&records, &[18]);
    assert_eq!((&*entries[0].path, entries[0].size), ("BIG", 5000));
    assert_eq!(
        summary.warnings,
        ["directory_unreadable", "file_unreadable"]
    );
}

#[test]
fn directory_with_a_lost_end_is_not_silent() {
    // half of the directory is where the disc has nothing
    for lost in [Piece::At(2048, 1, 9999), Piece::At(2048, 0, 5_000_000)] {
        let mut w = Writer::new(Kind::Vat201);
        let dir = w.file(&[Piece::Hole(0), lost]);
        let file = w.file(&[Piece::Data(b"x")]);
        let root = w.dir(None, None, &[("dir", 2, dir), ("file", 0, file)]);
        let (entries, summary) = list(&w.finish(root), &[], &[0]);
        assert_eq!(entries.len(), 1);
        assert_eq!(summary.warnings, ["directory_unreadable"]);
    }
}

#[test]
fn damaged_sparing_table_is_not_silent() {
    let img = sparable_moved();
    let map = find_tag(&img, 6) * SECTOR + 440;
    let count = usize::from(img[map + 42]);
    let tables: Vec<u64> = (0..count)
        .map(|i| u32_at(&img, map + 48 + 4 * i) as u64)
        .collect();
    assert!(count > 1);
    // one whole copy is enough
    check_all(&img, &list(&img, &tables[..1], &[0]), "udf", &sample());
    // tables of two sectors, of which the second one is lost
    let mut long = img.clone();
    for table in tables.iter().map(|&t| t as usize * SECTOR) {
        put(&mut long, table + 48, &300u16.to_le_bytes());
    }
    let second: Vec<u64> = tables.iter().map(|t| t + 1).collect();
    assert_eq!(list(&long, &second, &[0]).1.warnings, ["outdated_data"]);
    // no table at all, on an image where nothing was moved
    let (entries, summary) = list(&sparable(), &tables, &[0]);
    assert_eq!(
        (entries.len(), summary.warnings),
        (sample().len(), vec!["outdated_data"])
    );
}

#[test]
fn cut_name_is_not_silent() {
    let name = format!("{}.jpg", "ü".repeat(120));
    let files = Files::from([(name.clone(), noise(5, 3000))]);
    let img = genisoimage("cut-name", &["-R"], &files);
    // the end of the name is in the continuation area only
    let at = img
        .windows(6)
        .position(|w| w == "ü.jpg".as_bytes())
        .unwrap()
        / SECTOR;
    let (entries, summary) = list(&img, &[at as u64], &[0]);
    assert_eq!(entries.len(), 1);
    assert_ne!(entries[0].path, name);
    assert_eq!(summary.warnings, ["directory_unreadable"]);
}

#[test]
fn udf_that_cannot_be_opened_is_not_silent() {
    // all volume descriptors are lost: ISO 9660 may have less
    let img = genisoimage("no-volume", &["-J", "-udf"], &sample());
    let bad: Vec<u64> = (32..257).chain([(img.len() / SECTOR) as u64 - 1]).collect();
    let (entries, summary) = list(&img, &bad, &[0]);
    assert_eq!(summary.filesystem, Some("iso9660"));
    assert_eq!(entries.len(), sample().len());
    assert_eq!(summary.warnings, ["session_unreadable"]);
}

#[test]
fn image_errors_are_errors() {
    struct Broken(Cursor<Vec<u8>>, u64);
    impl Read for Broken {
        fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
            if self.0.position() >= self.1 {
                return Err(io::Error::other("broken"));
            }
            self.0.read(buf)
        }
    }
    impl Seek for Broken {
        fn seek(&mut self, to: SeekFrom) -> io::Result<u64> {
            self.0.seek(to)
        }
    }
    let img = genisoimage("broken", &["-J"], &sample());
    let map = map((img.len() / SECTOR) as u64, &[]);
    for at in [0, 17, 24] {
        let mut img = Broken(Cursor::new(img.clone()), at * SECTOR as u64);
        let e = index(&mut img, &map, &info(&[0]), &mut |_| ()).unwrap_err();
        assert_eq!(e.to_string(), "broken");
    }
}

#[test]
fn old_turkish_names() {
    let dir = scratch("latin5");
    fs::create_dir(dir.join("tree")).unwrap();
    // "Doğum ŞIİşığ.jpg" in ISO 8859-9
    let name = std::ffi::OsStr::from_bytes(b"Do\xf0um \xdeI\xdd\xfe\xfd\xf0.jpg");
    fs::write(dir.join("tree").join(name), b"x").unwrap();
    let done = Command::new("xorriso")
        .args(["-as", "mkisofs", "-quiet", "-R", "-o", "image", "tree"])
        .current_dir(&dir)
        .output()
        .unwrap();
    assert!(done.status.success());
    let (entries, _) = list(&fs::read(dir.join("image")).unwrap(), &[], &[0]);
    assert_eq!(entries[0].path, "Doğum ŞIİşığ.jpg");
}

#[test]
fn unsafe_names() {
    let names = ["..", "a/../../b", "x\ny"];
    let mut w = Writer::new(Kind::Vat201);
    let file = w.file(&[Piece::Data(b"x")]);
    let root = w.dir(None, None, &names.map(|n| (n, 0, file)));
    let (entries, _) = list(&w.finish(root), &[], &[0]);
    let paths: Vec<_> = entries.iter().map(|e| &*e.path).collect();
    assert_eq!(paths, ["__", "a_.._.._b", "x_y"]);
}

#[test]
fn nothing_there() {
    for img in [vec![], vec![0; SECTOR * 600], noise(1, SECTOR * 600)] {
        let (entries, summary) = list(&img, &[], &[0]);
        assert_eq!((entries.len(), summary.filesystem), (0, None));
        assert_eq!(summary.warnings, ["session_unreadable"]);
        assert!(summary.end);
    }
}

#[test]
fn truncated_image() {
    for (img, _) in images() {
        let sectors = (img.len() / SECTOR) as u64;
        for part in [10, 17, 18, 60, 257, 300, 500, 600] {
            let cut = &img[..img.len().min(part * SECTOR + 77)];
            quick(|| run(&mut Cursor::new(cut), &map(sectors, &[]), &info(&[0])));
        }
        // half the disc was never read, and the image ends there
        let half = &img[..img.len() / 2];
        let (entries, _) = quick(|| run(&mut Cursor::new(half), &map(sectors, &[]), &info(&[0])));
        for e in entries {
            check_shape(&e, half.len() as u64 / 2048 * 2048);
        }
    }
}

/// What the server relies on.
fn check_shape(e: &Entry, good_end: u64) {
    let sum: u64 = e.extents.iter().map(|x| x.1).sum();
    let mut end = 0;
    for &(at, len) in &e.bad {
        assert!(len > 0 && (at > end || at == 0), "{e:?}");
        end = at + len;
    }
    assert!(end <= e.size, "{e:?}");
    if sum != e.size {
        let missing = (sum, e.size - sum);
        assert!(
            e.bad
                .last()
                .is_some_and(|b| b.0 <= missing.0 && b.0 + b.1 == e.size),
            "{e:?}"
        );
    }
    let mut pos = 0;
    for &(at, len) in &e.extents {
        // whatever lies beyond the readable part is bad
        let lost = at.map_or(0, |at| (at + len).saturating_sub(good_end.max(at)));
        let is_bad = |p| e.bad.iter().any(|b| b.0 <= p && p < b.0 + b.1);
        assert!(lost == 0 || is_bad(pos + len - 1), "{e:?}");
        pos += len;
    }
    assert!(
        e.path.split('/').all(|p| !matches!(p, "" | "." | "..")),
        "{e:?}"
    );
}

fn images() -> Vec<(Vec<u8>, &'static str)> {
    let mut deep = sample();
    deep.insert(format!("{}.jpg", "ü".repeat(120)), noise(5, 3000));
    deep.insert("1/2/3/4/5/6/7/8/9/10/11/deep.jpg".into(), noise(6, 3000));
    let id = std::thread::current().name().unwrap_or("").to_owned();
    vec![
        (
            genisoimage(&format!("{id}-j"), &["-J"], &sample()),
            "joliet",
        ),
        (
            genisoimage(&format!("{id}-r"), &["-R"], &deep),
            "rock ridge",
        ),
        (
            genisoimage(&format!("{id}-u"), &["-udf"], &sample()),
            "bridge",
        ),
        (udf(Kind::Vat150).0, "vat 1.50"),
        (udf(Kind::Vat201).0, "vat 2.01"),
        (udf(Kind::Metadata250).0, "metadata"),
        (sparable_moved(), "sparable"),
    ]
}

/// Remembers which sectors were read.
struct Spy<'a>(Cursor<&'a [u8]>, BTreeSet<usize>);
impl Read for Spy<'_> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.1.insert(self.0.position() as usize / SECTOR);
        self.0.read(buf)
    }
}
impl Seek for Spy<'_> {
    fn seek(&mut self, to: SeekFrom) -> io::Result<u64> {
        self.0.seek(to)
    }
}

/// 10,000 damaged copies of each image. The flips hit the sectors the index reads, and half of the time the
/// checksums are made right again, or nothing behind them would ever be tested.
#[test]
fn random_byte_flips() {
    let work = |(mut img, name): (Vec<u8>, &str)| {
        let sectors = (img.len() / SECTOR) as u64;
        let (map, info) = (map(sectors, &[]), info(&[0]));
        let mut spy = Spy(Cursor::new(&img), BTreeSet::new());
        run(&mut spy, &map, &info);
        let read: Vec<usize> = spy.1.into_iter().collect();
        let mut rng = Rng(7);
        for round in 0..10_000 {
            let mut undo = Vec::new();
            for _ in 0..=rng.below(4) {
                let at = read[rng.below(read.len())] * SECTOR;
                let old = img[at..at + SECTOR].to_vec();
                let sector = &mut img[at..at + SECTOR];
                let tags: Vec<usize> = (0..SECTOR - 16)
                    .step_by(4)
                    .filter(|&i| is_tag(&sector[i..]))
                    .collect();
                let used = sector.iter().rposition(|&b| b != 0).unwrap_or(0) + 1;
                for _ in 0..=rng.below(3) {
                    let value = [0, 1, 0x7f, 0x80, 0xff, rng.next() as u8][rng.below(6)];
                    sector[rng.below(used)] = value;
                }
                if round % 2 == 0 {
                    for i in tags {
                        seal(&mut sector[i..]);
                    }
                }
                undo.push((at, old));
            }
            let start = Instant::now();
            let (entries, _) = run(&mut Cursor::new(&img[..]), &map, &info);
            assert!(start.elapsed() < Duration::from_secs(5), "{name} {round}");
            for e in &entries {
                check_shape(e, sectors * 2048);
            }
            for (at, old) in undo.into_iter().rev() {
                put(&mut img, at, &old);
            }
        }
    };
    let images = images();
    std::thread::scope(|s| {
        for image in images {
            s.spawn(|| work(image));
        }
    });
}

/// The cheap part of `is_sealed`, enough to find what looks like a tag.
fn is_tag(b: &[u8]) -> bool {
    let sum = (0..16)
        .filter(|&i| i != 4)
        .fold(0u8, |sum, i| sum.wrapping_add(b[i]));
    b[..2] != [0, 0] && sum == b[4]
}

/// A small volume that claims to be on a disc of 2 GB, where only the volume itself was read.
fn on_large_disc(img: &[u8]) -> (Vec<Entry>, Summary) {
    let mut map = SectorMap::new(1_000_000);
    map.mark(0, (img.len() / SECTOR) as u64, State::Good);
    quick(|| run(&mut Cursor::new(img), &map, &info(&[0])))
}

#[test]
fn unmapped_blocks_cost_something() {
    // 3000 names for one file of 2 GB in blocks that the partition does not have
    let huge: Vec<Piece> = (0..100)
        .map(|_| Piece::At(10_000 * 2048, 1, 50_000))
        .collect();
    let names: Vec<String> = (0..3000).map(|i| format!("{i}")).collect();
    let links = |w: &mut Writer, file| {
        let entries: Vec<_> = names.iter().map(|n| (&**n, 0, file)).collect();
        w.dir(None, None, &entries)
    };
    let mut w = Writer::new(Kind::Vat201);
    let file = w.file(&huge);
    let root = links(&mut w, file);
    // outside the table: one step per piece, so that all are listed
    let (entries, summary) = on_large_disc(&w.finish(root));
    assert_eq!(entries.len(), 3000);
    // most of the disc was not read: a newer VAT may be there
    assert_eq!(summary.warnings, ["outdated_data"]);
    assert_eq!(entries[0].bad, [(0, 1_000_000 * 2048)]);

    // free entries in the table: a step per block, until the budget is gone
    let mut w = Writer::new(Kind::Vat201);
    let file = w.file(&huge);
    let root = links(&mut w, file);
    w.vat.resize(60_000, u32::MAX);
    let (_, summary) = on_large_disc(&w.finish(root));
    assert_eq!(summary.warnings, ["limit_reached", "outdated_data"]);

    let mut w = Writer::new(Kind::Metadata250);
    let file = w.file(&huge);
    let entries: Vec<_> = names[..1000].iter().map(|n| (&**n, 0, file)).collect();
    let root = w.dir(None, None, &entries);
    let (entries, summary) = on_large_disc(&w.finish(root));
    assert_eq!((entries.len(), summary.warnings.len()), (1000, 0));
}

#[test]
fn false_identifiers_cost_something() {
    // every fourth byte starts a tag with a right checksum, every eighth one over almost a whole block
    let junk = [1, 1, 240, 7, 1, 1, 6, 0].repeat(SECTOR * 256);
    assert!(is_tag(&junk) && is_tag(&junk[4..]));
    let mut w = Writer::new(Kind::Vat201);
    let dir = w.file(&[Piece::Data(&junk)]);
    let root = w.dir(None, None, &[("junk", 2, dir)]);
    let img = w.finish(root);
    let (_, summary) = quick(|| list(&img, &[], &[0]));
    assert_eq!(summary.warnings, ["directory_unreadable", "limit_reached"]);
}

#[test]
fn damaged_places_cost_something() {
    // every other sector of the disc is bad, and 3000 files claim all of it
    let sectors = 500_000;
    let img = iso((0..3000).map(|i| (format!("{i}"), 0, 0, sectors * 2048)));
    let used = (img.len() / SECTOR) as u64;
    let mut map = SectorMap::new(sectors.into());
    map.mark(0, used, State::Good);
    for lba in (used + 1..sectors.into()).step_by(2) {
        map.mark(lba, 1, State::Good);
    }
    let mut img = Long {
        head: img,
        tail: Vec::new(),
        len: u64::from(sectors) * 2048,
        pos: 0,
    };
    let (entries, summary) = quick(|| run(&mut img, &map, &info(&[0])));
    assert_eq!(summary.warnings, ["limit_reached"]);
    for e in &entries[..2] {
        check_shape(e, u64::MAX);
        assert_eq!(e.bad.len(), 65_536);
    }
}

#[test]
fn full_dual_layer_disc_is_indexed_whole() {
    // one recording of 8.5 GB in 255,000 pieces of 32 KiB, none next to the one before it, on a VAT disc
    let sectors: u32 = 4_150_000;
    let pieces: u32 = 255_000;
    let first = 40_000;
    let mut w = Writer::new(Kind::Vat201);
    let at = |i: u32| first + (if i.is_multiple_of(2) { i + 1 } else { i - 1 }) * 16;
    let all: Vec<Piece> = (0..pieces)
        .map(|i| Piece::At(16 * 2048, 0, at(i)))
        .collect();
    let file = w.file(&all);
    let root = w.dir(None, None, &[("VIDEO.VRO", 0, file)]);
    let mut head = w.finish(root);
    assert!(head.len() < first as usize * SECTOR);
    let mut tail = head.split_off(head.len() - SECTOR);
    put(&mut tail, 12, &(sectors - 1 - START).to_le_bytes());
    seal(&mut tail);
    let mut img = Long {
        head,
        tail,
        len: u64::from(sectors) * 2048,
        pos: 0,
    };
    // with 1000 damaged places on top
    let bad: Vec<u64> = (0..1000)
        .map(|i| u64::from(START + first) + i * 4001)
        .collect();
    let (entries, summary) = run(&mut img, &map(sectors.into(), &bad), &info(&[0]));
    assert_eq!(summary.warnings, [""; 0]);
    assert_eq!(entries.len(), 1);
    assert_eq!(entries[0].size, u64::from(pieces) * 16 * 2048);
    assert_eq!(entries[0].extents.len(), pieces as usize);
    assert_eq!(entries[0].bad.len(), 1000);
    check_shape(&entries[0], u64::MAX);
}

#[test]
fn a_million_files_and_no_more() {
    let sectors = 1_100_000;
    for (files, warnings) in [(1_000_000, vec![]), (1_000_001, vec!["limit_reached"])] {
        let head = iso((0..files).map(|i| (format!("{i:07}.JPG"), 0, 50_000 + i, 2048)));
        assert!(head.len() < 50_000 * SECTOR);
        let mut img = Long {
            head,
            tail: Vec::new(),
            len: sectors * 2048,
            pos: 0,
        };
        let mut n = 0;
        let summary = index(&mut img, &map(sectors, &[]), &info(&[0]), &mut |e| {
            assert!(e.bad.is_empty());
            n += 1;
        })
        .unwrap();
        assert_eq!((n, summary.warnings), (1_000_000, warnings));
    }
}

/// For `udf/cross-check.sh`: the images of this file, and what must be in them.
#[test]
#[ignore = "writes files for the cross-check"]
fn write_images() {
    let out = Path::new(env!("CARGO_TARGET_TMPDIR")).join("udf-cross-check");
    write_tree(&out.join("tree"), &sample());
    let mut images = vec![];
    if out.join("filled").exists() {
        for (name, kind) in [
            ("vat150", Kind::Vat150),
            ("vat201", Kind::Vat201),
            ("metadata250", Kind::Metadata250),
        ] {
            let (img, files) = udf(kind);
            images.push((name, img, files));
        }
        images.push(("sparable201", sparable_moved(), sample()));
    }
    for (name, img, files) in images {
        fs::write(out.join(name).with_extension("img"), img).unwrap();
        write_tree(&out.join(name), &files);
    }
}
