//! ISO 9660 (ECMA-119) directories with Joliet or Rock Ridge (SUSP/RRIP 1.12) names.
use std::ops::Range;

use crate::SECTOR;
use crate::index::{
    Child, DIRECTORY_UNREADABLE, Disc, FILE_UNREADABLE, Fs, MAX_EXTENTS, Node, Stream, u16le,
    u32le, utc, utf16be,
};

const DIRECTORY: u8 = 0x02;
const ASSOCIATED: u8 = 0x04;
const MORE_EXTENTS: u8 = 0x80;
/// Continuation areas of one record.
const MAX_CONTINUATIONS: usize = 32;
/// Only files over 4 GiB have several records, so the later parts of one cannot begin before this.
const MIN_LATER_PART: u64 = 1 << 30;

pub(crate) struct Iso {
    joliet: bool,
    /// Bytes per logical block: 2048, rarely 512 or 1024.
    block: u64,
    root: (u32, u32),
    /// Where Rock Ridge fields start in a system use area; none without Rock Ridge.
    rock_ridge: Option<usize>,
}

/// The trees of a session: Joliet first, then the primary one.
pub(crate) fn mount(disc: &mut Disc, session: Range<u64>) -> Vec<Iso> {
    let (mut joliet, mut primary) = (None, None);
    for lba in session.skip(16).take(32) {
        let Some(d) = disc.sector(lba) else { continue };
        if &d[1..6] != b"CD001" || d[0] == 255 {
            break;
        }
        let root = record(&d[156..190]);
        let iso = |joliet| Iso {
            joliet,
            block: match u16le(&d, 128) {
                n @ (512 | 1024) => n.into(),
                _ => SECTOR as u64,
            },
            root: root.as_ref().map_or((0, 0), |r| (r.block, r.size)),
            rock_ridge: None,
        };
        let escapes = &d[88..120];
        if d[0] == 1 && primary.is_none() {
            primary = Some(iso(false));
        } else if d[0] == 2
            && joliet.is_none()
            && [b"%/@", b"%/C", b"%/E"]
                .iter()
                .any(|e| escapes.starts_with(*e))
        {
            joliet = Some(iso(true));
        }
    }
    if let Some(iso) = &mut primary {
        iso.rock_ridge = iso.find_rock_ridge(disc);
    }
    joliet.into_iter().chain(primary).collect()
}

/// A directory record; borrowed from the directory.
struct Record<'a> {
    len: usize,
    block: u32,
    size: u32,
    mtime: Option<String>,
    flags: u8,
    name: &'a [u8],
    system_use: &'a [u8],
}

fn record(b: &[u8]) -> Option<Record<'_>> {
    let len = usize::from(*b.first()?);
    let b = b.get(..len).filter(|b| b.len() > 33)?;
    let name = b.get(33..33 + usize::from(b[32]))?;
    Some(Record {
        len,
        // the extended attribute record comes first in the extent
        block: u32le(b, 2).saturating_add(b[1].into()),
        size: u32le(b, 10),
        mtime: short_time(&b[18..25]),
        flags: b[25],
        name,
        // the name is padded to an even length
        system_use: b
            .get((33 + name.len()).next_multiple_of(2)..)
            .unwrap_or(&[]),
    })
}

fn short_time(b: &[u8]) -> Option<String> {
    let rest = [b[1], b[2], b[3], b[4], b[5]];
    utc(1900 + i64::from(b[0]), rest, i64::from(b[6] as i8) * 15)
}

impl Fs for Iso {
    fn name(&self) -> &'static str {
        "iso9660"
    }

    fn root(&self, disc: &mut Disc) -> Option<Node> {
        let (block, size) = self.root;
        (size > 0).then(|| self.node(disc, block, &[(block, size)], None))
    }

    fn next(&self, disc: &mut Disc, dir: &mut Stream) -> Option<Child> {
        // the parts of a file larger than 4 GiB: one record each, all with the same name
        let mut parts: Vec<(u32, u32)> = Vec::new();
        let mut first: Option<(Vec<u8>, Details, Option<String>)> = None;
        let mut more = false;
        loop {
            let in_sector = SECTOR - (dir.pos % SECTOR as u64) as usize;
            dir.peek(disc, in_sector);
            if dir.damaged && more {
                break; // the next part may be among what is lost here
            }
            let bytes = dir.peek(disc, in_sector);
            if bytes.is_empty() {
                break;
            }
            // records do not cross sectors: a zero ends the sector, and so does nonsense
            let Some(r) = record(bytes) else {
                if bytes[0] != 0 {
                    disc.warnings.insert(DIRECTORY_UNREADABLE);
                    dir.damaged = true;
                }
                dir.skip(in_sector);
                continue;
            };
            let len = r.len;
            if matches!(r.name, [0] | [1]) || r.flags & ASSOCIATED != 0 {
                dir.skip(len);
                continue;
            }
            if first.as_ref().is_some_and(|f| f.0 != r.name) {
                break; // the last part is missing; this record is the next file
            }
            let (block, size, flags) = (r.block, r.size, r.flags);
            let (raw, mtime) = (r.name.to_vec(), r.mtime);
            let fields = r.system_use.to_vec();
            dir.skip(len);
            if std::mem::take(&mut dir.damaged)
                && flags & DIRECTORY == 0
                && u64::from(block) * self.block >= MIN_LATER_PART
            {
                // perhaps the end of a file whose first records are lost
                disc.warnings.insert(FILE_UNREADABLE);
            }
            let details = match self.rock_ridge {
                Some(skip) => rock_ridge(disc, fields.get(skip..).unwrap_or(&[]).to_vec()),
                None => Details::default(),
            };
            if details.hidden {
                continue;
            }
            if let Some(child) = details.child {
                // a directory that was moved because it was too deep: its own first record has the size
                let start = u64::from(child) * self.block;
                let sector = disc.sector(start / SECTOR as u64);
                let size = sector
                    .as_ref()
                    .and_then(|s| record(&s[(start % SECTOR as u64) as usize..]))
                    .filter(|r| r.name == [0])
                    .map(|r| r.size);
                let Some(size) = size else {
                    disc.warnings.insert(DIRECTORY_UNREADABLE);
                    continue;
                };
                return Some(Child {
                    name: self.name_of(&raw, &details),
                    is_dir: true,
                    node: self.node(disc, child, &[(child, size)], None),
                });
            }
            if flags & DIRECTORY != 0 {
                return Some(Child {
                    name: self.name_of(&raw, &details),
                    is_dir: true,
                    node: self.node(disc, block, &[(block, size)], None),
                });
            }
            more = flags & MORE_EXTENTS != 0;
            if parts.len() == MAX_EXTENTS {
                more = true;
            } else {
                parts.push((block, size));
            }
            if first.is_none() {
                first = Some((raw, details, mtime));
            }
            if flags & MORE_EXTENTS == 0 {
                break;
            }
        }
        let (raw, details, mtime) = first?;
        let mtime = details.mtime.clone().or(mtime);
        if more {
            // nobody knows how much is missing: one lost byte marks the file as damaged
            disc.warnings.insert(FILE_UNREADABLE);
            parts.push((u32::MAX, 1));
        }
        Some(Child {
            name: self.name_of(&raw, &details),
            is_dir: false,
            node: self.node(disc, parts[0].0, &parts, mtime),
        })
    }
}

impl Iso {
    // shortcut: interleaved files (file unit size not 0) are read as if they were in one piece, add when a disc has one
    fn node(&self, disc: &mut Disc, key: u32, parts: &[(u32, u32)], mtime: Option<String>) -> Node {
        let size = parts.iter().map(|p| u64::from(p.1)).sum();
        let mut node = Node::new(disc, key.into(), size);
        node.mtime = mtime;
        for &(block, size) in parts {
            node.add(disc, Some(u64::from(block) * self.block), size.into());
        }
        node.finish(disc)
    }

    fn name_of(&self, raw: &[u8], details: &Details) -> String {
        if self.joliet {
            let name = utf16be(raw);
            return name.strip_suffix(";1").unwrap_or(&name).to_owned();
        }
        if !details.name.is_empty() {
            return text(&details.name);
        }
        let name = text(raw);
        let name = name.rsplit_once(';').map_or(&*name, |(name, _)| name);
        name.strip_suffix('.').unwrap_or(name).to_owned()
    }

    /// The first record of the root directory starts with an `SP` field on Rock Ridge discs.
    fn find_rock_ridge(&self, disc: &mut Disc) -> Option<usize> {
        let start = u64::from(self.root.0) * self.block;
        let sector = disc.sector(start / SECTOR as u64)?;
        let r = record(&sector[(start % SECTOR as u64) as usize..])?;
        // CD-ROM XA discs have 14 bytes of their own before it
        [0, 14].into_iter().find_map(|at| {
            let sp = r.system_use.get(at..at + 7)?;
            (sp[..6] == *b"SP\x07\x01\xbe\xef").then_some(sp[6].into())
        })
    }
}

fn text(b: &[u8]) -> String {
    match std::str::from_utf8(b) {
        Ok(s) => s.to_owned(),
        // shortcut: names in an old code page are read as ISO 8859-9 (Turkish; Latin-1 but for six letters),
        // offer a choice if someone needs another one
        Err(_) => b
            .iter()
            .map(|&b| match b {
                0xd0 => 'Ğ',
                0xdd => 'İ',
                0xde => 'Ş',
                0xf0 => 'ğ',
                0xfd => 'ı',
                0xfe => 'ş',
                _ => char::from(b),
            })
            .collect(),
    }
}

/// What the Rock Ridge fields of a record say.
#[derive(Default)]
struct Details {
    name: Vec<u8>,
    mtime: Option<String>,
    child: Option<u32>,
    /// A link, a device, or a moved directory that is listed at its real place.
    hidden: bool,
}

fn rock_ridge(disc: &mut Disc, mut area: Vec<u8>) -> Details {
    let mut d = Details::default();
    // whether the name goes on in another field
    let mut unfinished = false;
    for _ in 0..=MAX_CONTINUATIONS {
        let mut more = None;
        let mut rest = &area[..];
        while let [a, b, len, _, ..] = *rest {
            let Some(field) = rest.get(..usize::from(len)).filter(|f| f.len() >= 4) else {
                break;
            };
            rest = &rest[field.len()..];
            let data = &field[4..];
            match &[a, b] {
                b"NM" => {
                    if let [flags, name @ ..] = data
                        && flags & 0x06 == 0
                    {
                        d.name.extend(name);
                        unfinished = flags & 1 != 0;
                    }
                }
                b"PX" if data.len() >= 4 => {
                    // 0: a mode without a type
                    d.hidden |= !matches!(u32le(data, 0) & 0o170_000, 0 | 0o040_000 | 0o100_000);
                }
                b"SL" | b"RE" => d.hidden = true,
                b"CL" if data.len() >= 4 => d.child = Some(u32le(data, 0)),
                b"TF" => d.mtime = modified(data).or(d.mtime),
                b"CE" if data.len() >= 24 => {
                    more = Some((u32le(data, 0), u32le(data, 8), u32le(data, 16)));
                }
                b"ST" => break,
                _ => {}
            }
        }
        let Some((block, offset, len)) = more else {
            if unfinished {
                break;
            }
            return d;
        };
        // shortcut: continuation areas in blocks of 2048 bytes only, as every writer makes them
        let from = offset as usize;
        let part = from..from.saturating_add(len as usize);
        match disc.sector(block.into()).as_ref().and_then(|s| s.get(part)) {
            Some(part) => area = part.to_vec(),
            None => break,
        }
    }
    // the name is cut, or falls back to the short one
    disc.warnings.insert(DIRECTORY_UNREADABLE);
    d
}

/// The modification time of a `TF` field: creation time first if it is there.
fn modified(data: &[u8]) -> Option<String> {
    let flags = *data.first()?;
    if flags & 2 == 0 {
        return None;
    }
    let size = if flags & 0x80 != 0 { 17 } else { 7 };
    let at = 1 + size * usize::from(flags & 1);
    let b = data.get(at..at + size)?;
    if size == 7 {
        return short_time(b);
    }
    let number = |r: Range<usize>| std::str::from_utf8(&b[r]).ok()?.parse::<u16>().ok();
    let two = |at| u8::try_from(number(at..at + 2)?).ok();
    let rest = [two(4)?, two(6)?, two(8)?, two(10)?, two(12)?];
    utc(number(0..4)?.into(), rest, i64::from(b[16] as i8) * 15)
}
