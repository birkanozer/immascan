//! UDF 1.02-2.60 (ECMA-167 with the OSTA rules) directories: physical, sparable, virtual (VAT) and metadata
//! partitions. Descriptors count only with a right checksum and CRC.
use std::collections::{BTreeMap, BTreeSet};
use std::ops::Range;

use crate::SECTOR;
use crate::index::{
    Child, DIRECTORY_UNREADABLE, Disc, FILE_UNREADABLE, Fs, MAX_EXTENTS, Node, OUTDATED_DATA,
    SESSION_UNREADABLE, Stream, u16le, u32le, utc, utf16be,
};

const BLOCK: u64 = SECTOR as u64;

// tag identifiers
const ANCHOR: u16 = 2;
const POINTER: u16 = 3;
const PARTITION: u16 = 5;
const LOGICAL_VOLUME: u16 = 6;
const TERMINATOR: u16 = 8;
const FILE_SET: u16 = 256;
const FILE_IDENTIFIER: u16 = 257;
const ALLOCATION_EXTENT: u16 = 258;
const INDIRECT_ENTRY: u16 = 259;
const FILE_ENTRY: u16 = 261;
const EXTENDED_FILE_ENTRY: u16 = 266;

// ICB file types
const TYPE_DIRECTORY: u8 = 4;
const TYPE_VAT: u8 = 248;

/// Sectors of one volume descriptor sequence, and sequences followed.
const MAX_SEQUENCE: u64 = 512;
const MAX_POINTERS: usize = 16;
/// UDF has a plain partition and at most two on top of it; each may bring a large table.
const MAX_PARTITIONS: u32 = 4;
/// Virtual allocation tables tried, newest first.
const MAX_VATS: usize = 16;
/// Rewrites of one file record on write-once discs (strategy 4096).
const MAX_REWRITES: usize = 256;

/// The tag identifier of a descriptor that is intact.
fn tag(b: &[u8]) -> Option<u16> {
    let head = b.get(..16)?;
    let sum = (0..16)
        .filter(|&i| i != 4)
        .fold(0u8, |sum, i| sum.wrapping_add(head[i]));
    let body = b.get(16..16 + usize::from(u16le(b, 10)))?;
    let id = u16le(b, 0);
    (sum == b[4] && id != 0 && crc(body) == u16le(b, 8)).then_some(id)
}

/// CRC-16 with polynomial 0x1021, start 0.
fn crc(b: &[u8]) -> u16 {
    const TABLE: [u16; 256] = {
        let mut table = [0; 256];
        let mut i = 0;
        while i < 256 {
            let mut c = (i as u16) << 8;
            let mut bit = 0;
            while bit < 8 {
                c = if c & 0x8000 != 0 {
                    c << 1 ^ 0x1021
                } else {
                    c << 1
                };
                bit += 1;
            }
            table[i] = c;
            i += 1;
        }
        table
    };
    b.iter()
        .fold(0, |c, &x| c << 8 ^ TABLE[usize::from((c >> 8) as u8 ^ x)])
}

/// A block of a partition, as disc structures name it: an index into the partition maps.
type Address = (u16, u32);

/// `long_ad`: length with the extent type, address.
fn long_ad(b: &[u8], at: usize) -> (u32, Address) {
    (u32le(b, at), (u16le(b, at + 8), u32le(b, at + 4)))
}

enum Kind {
    Physical,
    /// Packets that were moved: first block of the packet -> where it is now, absolute.
    Sparable {
        packet: u32,
        moved: BTreeMap<u32, u32>,
    },
    Virtual(Vec<u32>),
    /// The metadata file and its mirror: `(first block in it, count, absolute sector)`.
    Metadata([Vec<(u32, u32, u64)>; 2]),
}

struct Partition {
    number: u16,
    /// Absolute sector of block 0, not used by `Metadata`.
    start: u64,
    kind: Kind,
}

pub(crate) struct Udf {
    partitions: Vec<Partition>,
    root: Address,
    /// Found while its tables were read; they hold for every listing.
    warnings: BTreeSet<&'static str>,
}

/// The volume of the session at `start`; the end of the disc belongs to the newest session.
pub(crate) fn mount(disc: &mut Disc, session: Range<u64>, newest: bool) -> Option<Udf> {
    let mut anchors: Vec<u64> = [256, 512]
        .iter()
        .map(|n| session.start.saturating_add(*n))
        .filter(|n| session.contains(n))
        .collect();
    if newest {
        // a drive may count a few unreadable run-out sectors
        let ends = (1..=4)
            .flat_map(|n| [n, n + 256])
            .filter_map(|n| disc.sectors.checked_sub(n));
        anchors.extend(ends);
    }
    let mut tried = Vec::new();
    for anchor in anchors {
        let Some(d) = disc.sector(anchor) else {
            continue;
        };
        if tag(&d) != Some(ANCHOR) || u64::from(u32le(&d, 12)) != anchor {
            continue;
        }
        for at in [16, 24] {
            let sequence = (
                u64::from(u32le(&d, at + 4)),
                u64::from(u32le(&d, at)) / BLOCK,
            );
            if !tried.contains(&sequence) {
                tried.push(sequence);
                if let Some(udf) = volume(disc, sequence, session.end) {
                    return Some(udf);
                }
            }
        }
    }
    // no anchor left: writers put the descriptors between the recognition sequence and the anchor
    let first = session.start.saturating_add(16);
    let count = session.end.saturating_sub(first).min(496);
    let found = volume(disc, (first, count), session.end);
    let mut recognition = session.skip(16).take(32);
    if found.is_none()
        && recognition.any(|lba| {
            let d = disc.sector(lba);
            d.is_some_and(|d| d[1..].starts_with(b"NSR02") || d[1..].starts_with(b"NSR03"))
        })
    {
        // it is there, and what else the session has may be less
        disc.warnings.insert(SESSION_UNREADABLE);
    }
    found
}

/// Reads a volume descriptor sequence and opens what it describes, as it was when the disc ended at `end`.
fn volume(disc: &mut Disc, sequence: (u64, u64), end: u64) -> Option<Udf> {
    disc.warnings.clear();
    // the copy with the highest sequence number counts
    let mut logical: Option<(u32, [u8; SECTOR])> = None;
    let mut physical: BTreeMap<u16, (u32, u64)> = BTreeMap::new();
    let mut next = Some(sequence);
    for _ in 0..MAX_POINTERS {
        let Some((start, count)) = next.take() else {
            break;
        };
        for lba in start..start.saturating_add(count.min(MAX_SEQUENCE)) {
            let Some(d) = disc.sector(lba) else { continue };
            let number = u32le(&d, 16);
            match tag(&d) {
                Some(POINTER) => {
                    next = Some((u32le(&d, 24).into(), u64::from(u32le(&d, 20)) / BLOCK))
                }
                Some(PARTITION) => {
                    let known = physical.entry(u16le(&d, 22)).or_default();
                    if number >= known.0 {
                        *known = (number, u32le(&d, 188).into());
                    }
                }
                Some(LOGICAL_VOLUME) if logical.is_none_or(|l| number >= l.0) => {
                    logical = Some((number, d))
                }
                Some(TERMINATOR) => break,
                _ => {}
            }
        }
    }
    let d = logical?.1;
    if u32le(&d, 212) != SECTOR as u32 {
        return None;
    }
    let mut udf = Udf {
        partitions: Vec::new(),
        root: (0, 0),
        warnings: BTreeSet::new(),
    };
    let mut maps = &d[440..];
    let count = u32le(&d, 268);
    if count > MAX_PARTITIONS {
        return None;
    }
    for _ in 0..count {
        let len = usize::from(*maps.get(1)?);
        let map = maps.get(..len).filter(|m| m.len() >= 6)?;
        maps = &maps[len..];
        let number = if map[0] == 2 {
            u16le(map, 38)
        } else {
            u16le(map, 4)
        };
        let start = physical.get(&number)?.1;
        let base = udf.partitions.iter().position(|p| p.number == number);
        let kind = udf.open(disc, map, base.map(|i| i as u16), start..end)?;
        udf.partitions.push(Partition {
            number,
            start,
            kind,
        });
    }
    let (_, file_set) = udf.read(disc, long_ad(&d, 248).1)?;
    if tag(&file_set) != Some(FILE_SET) {
        return None;
    }
    udf.root = long_ad(&file_set, 400).1;
    udf.warnings = std::mem::take(&mut disc.warnings);
    Some(udf)
}

/// A file entry, plain or extended, and where it is.
struct Record {
    lba: u64,
    /// The partition its short descriptors point into.
    partition: u16,
    data: [u8; SECTOR],
}

impl Record {
    /// Of the fields after the times: extended entries have more of them.
    fn extended(&self) -> bool {
        u16le(&self.data, 0) == EXTENDED_FILE_ENTRY
    }

    fn file_type(&self) -> u8 {
        self.data[27]
    }

    fn size(&self) -> u64 {
        u64::from(u32le(&self.data, 60)) << 32 | u64::from(u32le(&self.data, 56))
    }

    fn mtime(&self) -> Option<String> {
        let b = &self.data[if self.extended() { 92 } else { 84 }..][..12];
        let zone = u16le(b, 0);
        // 12 bits, signed; -2047: not given
        let offset = i64::from((zone << 4) as i16 >> 4);
        let offset = if zone >> 12 == 1 && offset != -2047 {
            offset
        } else {
            0
        };
        let year = i64::from(u16le(b, 2) as i16);
        utc(year, [b[4], b[5], b[6], b[7], b[8]], offset)
    }

    /// Offset and bytes of the allocation descriptors, or of the file itself when it is small.
    fn allocation(&self) -> (usize, &[u8]) {
        let (attributes, start) = if self.extended() {
            (208, 216)
        } else {
            (168, 176)
        };
        let at = start + (u32le(&self.data, attributes) as usize).min(SECTOR);
        let rest = self.data.get(at..).unwrap_or(&[]);
        let len = (u32le(&self.data, attributes + 4) as usize).min(rest.len());
        (at, &rest[..len])
    }
}

impl Udf {
    /// The partition a map describes. `base`: the plain or sparable partition its tables are in.
    fn open(
        &self,
        disc: &mut Disc,
        map: &[u8],
        base: Option<u16>,
        extent: Range<u64>,
    ) -> Option<Kind> {
        if map[0] == 1 {
            return Some(Kind::Physical);
        }
        let id = map.get(5..28)?;
        if id.starts_with(b"*UDF Virtual Partition") {
            return self
                .allocation_table(disc, base?, extent)
                .map(Kind::Virtual);
        }
        if id.starts_with(b"*UDF Sparable Partition") {
            let tables = map.get(48..)?.as_chunks().0.iter().take(map[42].into());
            let newest = tables
                .filter_map(|at| sparing_table(disc, u32::from_le_bytes(*at).into()))
                .max_by_key(|table| table.0);
            // without a whole table, moved packets are read where their old content still is
            let ((_, whole), moved) = newest.unwrap_or_default();
            if !whole {
                disc.warnings.insert(OUTDATED_DATA);
            }
            return Some(Kind::Sparable {
                packet: u16le(map, 40).max(1).into(),
                moved,
            });
        }
        if id.starts_with(b"*UDF Metadata Partition") {
            let base = base?;
            let files = [40, 44].map(|at| self.metadata_file(disc, (base, u32le(map, at))));
            return files
                .iter()
                .any(|f| !f.is_empty())
                .then_some(Kind::Metadata(files));
        }
        None
    }

    fn metadata_file(&self, disc: &mut Disc, icb: Address) -> Vec<(u32, u32, u64)> {
        let Some(record) = self.record(disc, icb) else {
            return Vec::new();
        };
        let mut first = 0;
        let mut parts = Vec::new();
        for (at, len) in self.node(disc, &record).into_extents() {
            let count = (len / BLOCK) as u32; // no node is larger than the disc
            if let Some(at) = at {
                parts.push((first, count, at / BLOCK));
            }
            first += count;
        }
        parts
    }

    /// The virtual allocation table is the last thing written, so look backwards from the end of the session.
    /// When the newest one is damaged this finds the one before it, and warns: something was written after it.
    fn allocation_table(&self, disc: &mut Disc, base: u16, extent: Range<u64>) -> Option<Vec<u32>> {
        let Range { start, end } = extent;
        let mut before = end;
        let mut tried = 0;
        // good sectors behind the table, and whether they hold anything
        let (mut behind, mut newer) = (0, false);
        while let Some(lba) = disc.good_before(before).filter(|&lba| lba >= start) {
            before = lba;
            let data = disc.sector(lba)?;
            let record = Record {
                lba,
                partition: base,
                data,
            };
            if !matches!(tag(&data), Some(FILE_ENTRY | EXTENDED_FILE_ENTRY))
                || u64::from(u32le(&data, 12)) != lba - start
                || !matches!(record.file_type(), 0 | TYPE_VAT)
            {
                behind += 1;
                newer |= data != [0; SECTOR];
                continue;
            }
            let node = self.node(disc, &record);
            // one entry of 4 bytes per block of the disc is the most there can be
            let sane = node.size() <= disc.sectors * 4 + 4096;
            let table = if sane {
                contents(disc, node)
            } else {
                Vec::new()
            };
            let entries = if record.file_type() == TYPE_VAT {
                table.get(usize::from(u16le(&table, 0)).max(152)..)
            } else {
                // UDF 1.50: the identifier and the place of the previous table come last
                table
                    .len()
                    .checked_sub(36)
                    .filter(|&end| table[end + 1..].starts_with(b"*UDF Virtual Alloc Tbl"))
                    .map(|end| &table[..end])
            };
            if let Some(entries) = entries.filter(|e| !e.is_empty()) {
                // up to two unreadable run-out sectors at the end of a track are normal
                if newer || end - lba - 1 - behind > 2 {
                    disc.warnings.insert(OUTDATED_DATA);
                }
                return Some(
                    entries
                        .as_chunks()
                        .0
                        .iter()
                        .map(|&e| u32::from_le_bytes(e))
                        .collect(),
                );
            }
            (behind, newer) = (behind + 1, true);
            tried += 1;
            if tried == MAX_VATS {
                break;
            }
        }
        None
    }

    /// Where a block is, and how many blocks from there on follow it on the disc.
    fn run(&self, disc: &Disc, (partition, block): Address) -> (Option<u64>, u32) {
        let Some(p) = self.partitions.get(usize::from(partition)) else {
            return (None, u32::MAX);
        };
        let plain = Some(p.start + u64::from(block));
        match &p.kind {
            Kind::Physical => (plain, u32::MAX),
            Kind::Sparable { packet, moved } => {
                let offset = block % packet;
                match moved.range(block - offset..).next() {
                    Some((&from, &to)) if from <= block => {
                        (Some(u64::from(to) + u64::from(offset)), packet - offset)
                    }
                    Some((&from, _)) => (plain, from - block),
                    None => (plain, u32::MAX),
                }
            }
            Kind::Virtual(table) => match table.get(block as usize) {
                Some(&u32::MAX) => (None, 1),
                Some(&e) => (Some(p.start + u64::from(e)), 1),
                None => (None, u32::MAX),
            },
            Kind::Metadata(files) => {
                let [main, mirror] = files.each_ref().map(|parts| {
                    let part = &parts[parts.partition_point(|p| p.0 <= block).checked_sub(1)?];
                    let offset = block - part.0;
                    (offset < part.1).then(|| part.2 + u64::from(offset))
                });
                let lba = match (main, mirror) {
                    (Some(main), Some(mirror)) if !disc.is_good(main) && disc.is_good(mirror) => {
                        Some(mirror)
                    }
                    _ => main.or(mirror),
                };
                if lba.is_some() {
                    return (lba, 1);
                }
                let next = files.iter().filter_map(|parts| {
                    let part = parts.get(parts.partition_point(|p| p.0 <= block))?;
                    Some(part.0 - block)
                });
                (None, next.min().unwrap_or(u32::MAX))
            }
        }
    }

    fn read(&self, disc: &mut Disc, at: Address) -> Option<(u64, [u8; SECTOR])> {
        let lba = self.run(disc, at).0?;
        Some((lba, disc.sector(lba)?))
    }

    /// The newest version of a file entry.
    fn record(&self, disc: &mut Disc, mut icb: Address) -> Option<Record> {
        let mut newest = None;
        for _ in 0..MAX_REWRITES {
            let entry = self.read(disc, icb);
            let entry =
                entry.filter(|(_, d)| matches!(tag(d), Some(FILE_ENTRY | EXTENDED_FILE_ENTRY)));
            let Some((lba, data)) = entry else { break };
            let strategy = u16le(&data, 20);
            newest = Some(Record {
                lba,
                partition: icb.0,
                data,
            });
            if strategy != 4096 {
                return newest;
            }
            // write-once strategy: the block behind it leads to the version that replaced this one
            match self.read(disc, (icb.0, icb.1.saturating_add(1))) {
                Some((_, d)) if tag(&d) == Some(INDIRECT_ENTRY) => icb = long_ad(&d, 36).1,
                Some(_) => return newest,
                None => break,
            }
        }
        if newest.is_some() {
            // the way to its newest version is lost
            disc.warnings.insert(OUTDATED_DATA);
        }
        newest
    }

    fn node(&self, disc: &mut Disc, record: &Record) -> Node {
        let mut node = Node::new(disc, record.lba, record.size());
        node.mtime = record.mtime();
        let (offset, bytes) = record.allocation();
        let size = match u16le(&record.data, 34) & 7 {
            0 => 8,
            1 => 16,
            3 => {
                node.add(
                    disc,
                    Some(record.lba * BLOCK + offset as u64),
                    bytes.len() as u64,
                );
                return node.finish(disc);
            }
            // extended descriptors are not allowed in UDF
            _ => return node.finish(disc),
        };
        let mut area = bytes.to_vec();
        let mut seen = 0;
        loop {
            let mut next = None;
            for ad in area.chunks_exact(size) {
                let (raw, mut at) = long_ad(ad, 0);
                if size == 8 {
                    at.0 = record.partition;
                }
                let len = raw & 0x3fff_ffff;
                seen += 1;
                if len == 0 || node.left() == 0 || seen > MAX_EXTENTS {
                    return node.finish(disc);
                }
                match raw >> 30 {
                    0 => self.add(disc, &mut node, at, len),
                    3 => {
                        next = Some(at);
                        break;
                    }
                    // allocated or not, but never written: zeros
                    _ => node.add(disc, None, len.into()),
                }
            }
            let more = next.and_then(|at| self.read(disc, at));
            let Some((_, d)) = more.filter(|(_, d)| tag(d) == Some(ALLOCATION_EXTENT)) else {
                return node.finish(disc);
            };
            area = d[24..].to_vec();
            area.truncate(u32le(&d, 20) as usize);
        }
    }

    fn add(&self, disc: &mut Disc, node: &mut Node, mut at: Address, len: u32) {
        let mut left = u64::from(len);
        while left > 0 && node.left() > 0 {
            let (lba, blocks) = self.run(disc, at);
            let bytes = left.min(u64::from(blocks) * BLOCK);
            if !disc.spend() {
                return node.lose(disc, left);
            }
            match lba {
                Some(lba) => node.add(disc, Some(lba * BLOCK), bytes),
                None => node.lose(disc, bytes),
            }
            left -= bytes;
            at.1 = at.1.saturating_add(blocks);
        }
    }
}

impl Fs for Udf {
    fn name(&self) -> &'static str {
        "udf"
    }

    fn root(&self, disc: &mut Disc) -> Option<Node> {
        disc.warnings.extend(&self.warnings);
        let record = self.record(disc, self.root)?;
        (record.file_type() == TYPE_DIRECTORY).then(|| self.node(disc, &record))
    }

    fn next(&self, disc: &mut Disc, dir: &mut Stream) -> Option<Child> {
        loop {
            // no file identifier is longer than a block
            let b = dir.peek(disc, SECTOR);
            if b.is_empty() {
                return None;
            }
            let name_at = 38 + usize::from(u16le(b, 36));
            let end = name_at + usize::from(b.get(19).copied().unwrap_or(0));
            // the checksummed part cannot be longer than the identifier itself
            let whole = &b[..end.next_multiple_of(4).min(b.len())];
            let name = whole
                .get(name_at..end)
                .filter(|_| tag(whole) == Some(FILE_IDENTIFIER));
            let Some(name) = name else {
                // damaged: go on with the next thing that looks like one
                let next = (4..b.len())
                    .step_by(4)
                    .find(|&i| u16le(b, i) == FILE_IDENTIFIER);
                let skip = next.unwrap_or(b.len());
                dir.skip(skip);
                disc.warnings.insert(DIRECTORY_UNREADABLE);
                if !disc.spend() {
                    return None;
                }
                continue;
            };
            let (name, flags, icb) = (name_text(name), b[18], long_ad(b, 20).1);
            dir.skip(end.next_multiple_of(4));
            // deleted, or the parent directory
            if flags & 0x0c != 0 {
                continue;
            }
            let Some(record) = self.record(disc, icb) else {
                let lost = if flags & 2 != 0 {
                    DIRECTORY_UNREADABLE
                } else {
                    disc.lost_files += 1;
                    FILE_UNREADABLE
                };
                disc.warnings.insert(lost);
                continue;
            };
            let is_dir = flags & 2 != 0 || record.file_type() == TYPE_DIRECTORY;
            // not specified, plain, real-time (video recorders); the others are links and devices
            if !is_dir && !matches!(record.file_type(), 0 | 5 | 249) {
                continue;
            }
            return Some(Child {
                name,
                is_dir,
                node: self.node(disc, &record),
            });
        }
    }
}

/// OSTA compressed Unicode: the first byte is the number of bits per character.
fn name_text(b: &[u8]) -> String {
    match b {
        [16 | 255, name @ ..] => utf16be(name),
        [_, name @ ..] => name.iter().map(|&c| char::from(c)).collect(),
        [] => String::new(),
    }
}

/// A table on the disc as a whole; `0xff` where it is lost.
fn contents(disc: &mut Disc, node: Node) -> Vec<u8> {
    let mut all = Vec::new();
    for (at, len) in node.into_extents() {
        let end = all.len() + len as usize;
        let mut at = at;
        while let Some(pos) = at.filter(|_| all.len() < end) {
            let offset = (pos % BLOCK) as usize;
            let n = (end - all.len()).min(SECTOR - offset);
            match disc.sector(pos / BLOCK) {
                Some(d) => all.extend(&d[offset..offset + n]),
                None => all.resize(all.len() + n, 0xff),
            }
            at = Some(pos + n as u64);
        }
        all.resize(end, 0xff);
    }
    all
}

/// Sequence number, whether all of it could be read, and the moved packets.
fn sparing_table(disc: &mut Disc, lba: u64) -> Option<((u32, bool), BTreeMap<u32, u32>)> {
    let head = disc.sector(lba)?;
    if !head[17..].starts_with(b"*UDF Sparing Table") {
        return None;
    }
    let mut table = head.to_vec();
    let len = 56 + 8 * usize::from(u16le(&head, 48));
    let mut whole = true;
    for i in 1..len.div_ceil(SECTOR) as u64 {
        let part = disc.sector(lba + i);
        whole &= part.is_some();
        // lost entries read as free ones
        table.extend(part.unwrap_or([0xff; SECTOR]));
    }
    let entries = table[56..len]
        .as_chunks::<8>()
        .0
        .iter()
        .map(|e| (u32le(e, 0), u32le(e, 4)));
    // from 0xfffffff0 on: free or unusable
    Some((
        (u32le(&head, 52), whole),
        entries.filter(|e| e.0 < 0xffff_fff0).collect(),
    ))
}
