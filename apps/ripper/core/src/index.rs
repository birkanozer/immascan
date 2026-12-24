//! Image and sector map to a list of files. The disc is untrusted and may be damaged: every read may fail,
//! every number may be wrong, and all work is counted against a budget that a sane disc cannot use up.
use std::collections::{BTreeSet, HashSet};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::io::{self, Read, Seek, SeekFrom};
use std::ops::Range;

use serde::Serialize;

use crate::carve::{self, Claimed};
use crate::film;
use crate::info::{DiscInfo, Track, TrackKind};
use crate::map::{SectorMap, State};
use crate::{SECTOR, iso9660, udf};

const BLOCK: u64 = SECTOR as u64;
const MAX_DEPTH: usize = 64;
const MAX_ENTRIES: u64 = 1_000_000;
/// Fragments of one file; the rest of a file with more is lost.
pub(crate) const MAX_EXTENTS: usize = 262_144;
/// The same for a directory, of which up to `MAX_DEPTH` are open at a time.
const MAX_DIRECTORY_EXTENTS: usize = 16_384;
/// Damaged places of one file. Together with the extents this stays under the 8 MiB a manifest line may have.
const MAX_BAD: usize = 65_536;
/// Sessions looked at, newest first.
const MAX_SESSIONS: usize = 16;
/// Characters, as the server takes them.
const MAX_PATH: usize = 4096;

pub(crate) const DIRECTORY_UNREADABLE: &str = "directory_unreadable";
pub(crate) const FILE_UNREADABLE: &str = "file_unreadable";
pub(crate) const OUTDATED_DATA: &str = "outdated_data";
const DIRECTORY_LOOP: &str = "directory_loop";
pub(crate) const LIMIT_REACHED: &str = "limit_reached";
const LAST_SESSION_UNREADABLE: &str = "last_session_unreadable";
pub(crate) const SESSION_UNREADABLE: &str = "session_unreadable";

/// One file, as a line of the manifest.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Entry {
    /// Relative, `/` between the parts; no part is empty, `.` or `..` or holds a control character.
    pub path: String,
    pub size: u64,
    /// UTC, ISO 8601.
    pub mtime: Option<String>,
    /// `(byte offset in the image, length)`. No offset: that part is not in the image and reads as zeros.
    /// They add up to `size`, except that a missing end is left out.
    pub extents: Vec<(Option<u64>, u64)>,
    /// `(offset in the file, length)` of what is lost, sorted and merged.
    pub bad: Vec<(u64, u64)>,
    /// Found by its content; no directory names it.
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub carved: bool,
}

/// The last line of the manifest.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Summary {
    pub end: bool,
    /// `udf` or `iso9660`.
    pub filesystem: Option<&'static str>,
    pub warnings: Vec<&'static str>,
}

/// Lists the files of the newest session that has any, then those that only an earlier session has, under
/// `session N/`: many discs were burned session by session without taking over what was there.
/// Of a session's file systems the one with the most files wins; with equal numbers UDF, then Joliet, then
/// plain ISO 9660 with Rock Ridge names. When this list is known to be incomplete, the photos in what is left
/// of the disc follow under `found/`; on a healthy disc those would be the ones somebody deleted.
/// The films of a Video CD are listed by track, whatever the directories say.
///
/// What is damaged is known from `map`. An error of the image file itself is an error, not damage; the entries
/// before it are then worthless.
pub fn index(
    img: &mut (impl Read + Seek),
    map: &SectorMap,
    info: &DiscInfo,
    out: &mut dyn FnMut(Entry),
) -> io::Result<Summary> {
    let mut disc = Disc::new(img, map, info);
    let mut sessions: Vec<u64> = info.sessions.iter().map(|s| s.first_lba).collect();
    sessions.push(0);
    sessions.sort_unstable();
    sessions.dedup();

    let mut filesystem = None;
    let mut warnings = BTreeSet::new();
    let mut films = film::films(map, info);
    let room = MAX_ENTRIES - films.len() as u64;
    let mut listed = 0;
    // the files of newer sessions
    let mut known: HashSet<(u64, u64)> = HashSet::new();
    let mut claimed = Claimed::new(disc.sectors);
    for (i, &start) in sessions.iter().enumerate().rev().take(MAX_SESSIONS) {
        let newest = i + 1 == sessions.len();
        let end = sessions.get(i + 1).copied().unwrap_or(disc.sectors);
        if newest {
            disc.budget = disc.full_budget();
        } else if i + 2 == sessions.len() {
            // all earlier sessions share this
            disc.budget = disc.full_budget().saturating_mul(2);
        }
        let has_data = |t: &Track| t.kind == TrackKind::Data && (start..end).contains(&t.lba);
        let data_end = info.tracks.iter().filter(|t| has_data(t));
        let data_end = data_end.map(|t| t.lba.saturating_add(t.sectors)).max();
        if !newest && !info.tracks.is_empty() && data_end.is_none() {
            continue; // the audio part of a mixed disc
        }
        // without the gap between two sessions
        let end = data_end.map_or(end, |e| e.min(end));
        if disc.budget == 0 {
            warnings.insert(LIMIT_REACHED);
            break;
        }
        let mut found: Vec<Box<dyn Fs>> = Vec::new();
        if let Some(fs) = udf::mount(&mut disc, start..end, newest) {
            found.push(Box::new(fs));
        }
        warnings.append(&mut disc.warnings);
        if newest {
            disc.budget = disc.full_budget();
        }
        for fs in iso9660::mount(&mut disc, start..end) {
            found.push(Box::new(fs));
        }
        let mut best = None;
        let several = found.len() > 1;
        // of UDF: files, records known to be lost, warnings
        let mut udf = None;
        for fs in found {
            if newest {
                disc.budget = disc.full_budget();
            }
            let mut files = 0;
            if several {
                disc.warnings.clear();
                disc.lost_files = 0;
                files = walk(&*fs, &mut disc, "", &mut |_| ());
                if fs.name() == "udf" {
                    udf = Some((files, disc.lost_files, disc.warnings.clone()));
                }
            }
            if best.as_ref().is_none_or(|(most, _)| files > *most) {
                best = Some((files, fs));
            }
        }
        let Some((files, fs)) = best else {
            if listed > 0 {
                warnings.insert(SESSION_UNREADABLE);
            }
            continue;
        };
        if newest {
            disc.budget = disc.full_budget();
        }
        disc.warnings.clear();
        if let Some((udf_files, lost, damage)) = udf
            && fs.name() != "udf"
            // when only file records are lost in UDF, their number tells whether the other tree has them all
            && (files < udf_files + lost || damage.iter().any(|w| *w != FILE_UNREADABLE))
        {
            warnings.extend(damage);
        }
        let first = listed == 0;
        let folder = if first {
            String::new()
        } else {
            format!("session {}", i + 1)
        };
        let mut new = Vec::new();
        walk(&*fs, &mut disc, &folder, &mut |entry| {
            claimed.add(&entry);
            let key = identity(&entry, &folder);
            if known.contains(&key) {
                return;
            }
            if listed == room {
                warnings.insert(LIMIT_REACHED);
                return;
            }
            listed += 1;
            if i > 0 {
                new.push(key);
            }
            if !film::names(&mut films, &entry) {
                out(entry);
            }
        });
        known.extend(new);
        warnings.append(&mut disc.warnings);
        if first && (listed > 0 || filesystem.is_none()) {
            filesystem = Some(fs.name());
        }
        if first && listed > 0 && !newest {
            warnings.insert(LAST_SESSION_UNREADABLE);
        }
    }
    if sessions.len() > MAX_SESSIONS {
        warnings.insert(LIMIT_REACHED);
    }
    if filesystem.is_none() {
        warnings.insert(SESSION_UNREADABLE);
    }
    let mut film_errors = false;
    for film in films {
        let (entry, wrong) = film::read(&mut disc, map, film);
        film_errors |= wrong;
        out(entry);
    }
    if warnings.iter().any(|w| *w != LIMIT_REACHED) {
        // every sector once
        disc.budget = disc.sectors.saturating_add(4096);
        disc.warnings.clear();
        carve::carve(&mut disc, claimed, room - listed, out);
        warnings.append(&mut disc.warnings);
    }
    // after the search: it says nothing about the directories
    if film_errors {
        warnings.insert(film::FILM_ERRORS);
    }
    match disc.error {
        Some(e) => Err(e),
        None => Ok(Summary {
            end: true,
            filesystem,
            warnings: warnings.into_iter().collect(),
        }),
    }
}

/// Two files of different sessions are the same when they begin at the same place and are equally long.
/// Without such a place (empty, or lost as a whole) the path decides.
fn identity(entry: &Entry, folder: &str) -> (u64, u64) {
    let place = match entry.extents.first() {
        Some(&(Some(at), _)) => at,
        _ => {
            let mut hash = DefaultHasher::new();
            let path = &entry.path[folder.len()..];
            path.trim_start_matches('/').hash(&mut hash);
            // no offset is that large
            hash.finish() | 1 << 63
        }
    };
    (place, entry.size)
}

/// A file system the walk can list. Both calls end, whatever is on the disc.
pub(crate) trait Fs {
    fn name(&self) -> &'static str;
    fn root(&self, disc: &mut Disc) -> Option<Node>;
    /// The next file or directory in `dir`; none at its end.
    fn next(&self, disc: &mut Disc, dir: &mut Stream) -> Option<Child>;
}

pub(crate) struct Child {
    pub name: String,
    pub is_dir: bool,
    pub node: Node,
}

/// Depth first with one open directory per level, so memory does not grow with the number of files.
/// Returns the number of files and adds its warnings to those of `disc`. Paths start with `folder`.
fn walk(fs: &dyn Fs, disc: &mut Disc, folder: &str, out: &mut dyn FnMut(Entry)) -> u64 {
    let Some(root) = fs.root(disc) else {
        disc.warnings.insert(DIRECTORY_UNREADABLE);
        return 0;
    };
    if !root.bad.is_empty() {
        disc.warnings.insert(DIRECTORY_UNREADABLE);
    }
    let mut seen = HashSet::from([root.key]);
    let mut path = folder.to_owned();
    // each open directory with the length of its own path
    let mut open = vec![(Stream::new(root), path.len())];
    let (mut files, mut entries) = (0, 0);
    while let Some((dir, len)) = open.last_mut() {
        path.truncate(*len);
        let child = fs.next(disc, dir);
        if disc.budget == 0 || entries == MAX_ENTRIES {
            // a directory with exactly the last allowed entry is complete
            if disc.budget == 0 || child.is_some() {
                disc.warnings.insert(LIMIT_REACHED);
                break;
            }
        }
        let Some(mut child) = child else {
            open.pop();
            continue;
        };
        entries += 1;
        if !path.is_empty() {
            path.push('/');
        }
        push_safe(&mut path, &child.name);
        if path.len() > MAX_PATH && path.chars().count() > MAX_PATH {
            disc.warnings.insert(LIMIT_REACHED);
        } else if !child.is_dir {
            files += 1;
            out(child.node.into_entry(path.clone()));
        } else if open.len() == MAX_DEPTH {
            disc.warnings.insert(LIMIT_REACHED);
        } else if seen.insert(child.node.key) {
            // a lost end has no extent, so reading the directory would not notice it
            if !child.node.bad.is_empty() {
                disc.warnings.insert(DIRECTORY_UNREADABLE);
            }
            if child.node.extents.len() > MAX_DIRECTORY_EXTENTS {
                child.node.extents.truncate(MAX_DIRECTORY_EXTENTS);
                child.node.extents.shrink_to_fit();
                disc.warnings.insert(LIMIT_REACHED);
            }
            open.push((Stream::new(child.node), path.len()));
        } else {
            disc.warnings.insert(DIRECTORY_LOOP);
        }
    }
    files
}

fn push_safe(path: &mut String, name: &str) {
    if matches!(name, "" | "." | "..") {
        path.push_str(&"_".repeat(name.len().max(1)));
    } else {
        path.extend(
            name.chars()
                .map(|c| if c == '/' || c.is_control() { '_' } else { c }),
        );
    }
}

trait Image: Read + Seek {}
impl<T: Read + Seek> Image for T {}

/// The image, as far as it holds what was on the disc.
pub(crate) struct Disc<'a> {
    img: &'a mut dyn Image,
    /// Bytes of the image file.
    pub len: u64,
    /// Sorted and merged: read, in a data track and inside the image file.
    good: Vec<Range<u64>>,
    /// The data tracks inside the image file, by their start.
    pub tracks: Vec<Range<u64>>,
    pub sectors: u64,
    budget: u64,
    pub warnings: BTreeSet<&'static str>,
    /// File records that could not be read, with a known name.
    pub lost_files: u64,
    /// The first error of the image file.
    error: Option<io::Error>,
}

impl<'a> Disc<'a> {
    fn new(img: &'a mut (impl Read + Seek), map: &SectorMap, info: &DiscInfo) -> Self {
        let (len, error) = match img.seek(SeekFrom::End(0)) {
            Ok(len) => (len, None),
            Err(e) => (0, Some(e)),
        };
        let end = (len / BLOCK).min(map.sectors());
        // sectors outside the data tracks are stored as good zeros
        let mut tracks: Vec<Range<u64>> = info
            .tracks
            .iter()
            .filter(|t| t.kind == TrackKind::Data)
            .map(|t| t.lba..t.lba.saturating_add(t.sectors).min(end))
            .collect();
        if info.tracks.is_empty() {
            tracks.push(0..end);
        }
        tracks.sort_unstable_by_key(|t| t.start);
        Self {
            img,
            len,
            good: good_runs(map, &tracks),
            tracks,
            sectors: map.sectors(),
            budget: 0,
            warnings: BTreeSet::new(),
            lost_files: 0,
            error,
        }
    }

    /// Enough to visit every sector four times: directories, file records, fragments and damaged areas.
    fn full_budget(&self) -> u64 {
        self.sectors.saturating_mul(4).saturating_add(4096)
    }

    pub fn spend(&mut self) -> bool {
        self.budget = self.budget.saturating_sub(1);
        self.budget > 0
    }

    /// The first good run that ends after `lba`.
    fn good_run(&self, lba: u64) -> Option<Range<u64>> {
        let i = self.good.partition_point(|g| g.end <= lba);
        self.good.get(i).cloned()
    }

    pub fn is_good(&self, lba: u64) -> bool {
        self.good_run(lba).is_some_and(|g| g.start <= lba)
    }

    /// The last good sector before `lba`.
    pub fn good_before(&self, lba: u64) -> Option<u64> {
        let i = self.good.partition_point(|g| g.start < lba);
        let run = self.good.get(i.checked_sub(1)?)?;
        Some(run.end.min(lba) - 1)
    }

    pub fn sector(&mut self, lba: u64) -> Option<[u8; SECTOR]> {
        if !self.spend() || !self.is_good(lba) {
            return None;
        }
        let mut buf = [0; SECTOR];
        self.read(lba * BLOCK, &mut buf).then_some(buf)
    }

    /// False after an error of the image file.
    pub fn read(&mut self, at: u64, buf: &mut [u8]) -> bool {
        if self.error.is_some() {
            return false;
        }
        let at = self.img.seek(SeekFrom::Start(at));
        self.error = at.and_then(|_| self.img.read_exact(buf)).err();
        self.error.is_none()
    }
}

/// The good sectors of the tracks, sorted and merged. `tracks` are sorted by their start.
pub(crate) fn good_runs(map: &SectorMap, tracks: &[Range<u64>]) -> Vec<Range<u64>> {
    let mut good: Vec<Range<u64>> = Vec::new();
    for track in tracks {
        let mut at = track.start.max(good.last().map_or(0, |g| g.end));
        while let Some(run) = map.next(at, State::Good) {
            if run.start >= track.end {
                break;
            }
            at = run.end.min(track.end);
            match good.last_mut() {
                Some(last) if last.end == run.start => last.end = at,
                _ => good.push(run.start..at),
            }
            if at == track.end {
                break;
            }
        }
    }
    good
}

/// Where the bytes of a file or directory are.
pub(crate) struct Node {
    /// The same directory has the same key.
    pub key: u64,
    size: u64,
    pub mtime: Option<String>,
    extents: Vec<(Option<u64>, u64)>,
    bad: Vec<(u64, u64)>,
    /// Added so far.
    len: u64,
}

impl Node {
    /// Nothing is larger than the disc.
    pub fn new(disc: &mut Disc, key: u64, size: u64) -> Self {
        if size > disc.sectors * BLOCK {
            disc.warnings.insert(LIMIT_REACHED);
        }
        Self {
            key,
            size: size.min(disc.sectors * BLOCK),
            mtime: None,
            extents: Vec::new(),
            bad: Vec::new(),
            len: 0,
        }
    }

    pub fn into_entry(self, path: String) -> Entry {
        Entry {
            path,
            size: self.size,
            mtime: self.mtime,
            extents: self.extents,
            bad: self.bad,
            carved: false,
        }
    }

    pub fn into_extents(self) -> Vec<(Option<u64>, u64)> {
        self.extents
    }

    pub fn size(&self) -> u64 {
        self.size
    }

    pub fn left(&self) -> u64 {
        self.size - self.len
    }

    /// The next `len` bytes are at `at`; none: they are zeros by definition.
    pub fn add(&mut self, disc: &mut Disc, at: Option<u64>, len: u64) {
        let len = len.min(self.left());
        let Some(at) = at else {
            self.put(disc, None, len);
            return;
        };
        let inside = len.min((disc.sectors * BLOCK).saturating_sub(at));
        let (start, end) = (self.len, at + inside);
        if !self.put(disc, Some(at), inside) {
            return;
        }
        let mut pos = at;
        while pos < end {
            if pos > at && !disc.spend() {
                return self.mark_bad(start + (pos - at), end - pos);
            }
            let good = disc
                .good_run(pos / BLOCK)
                .map_or(end..end, |g| (g.start * BLOCK).min(end)..g.end * BLOCK);
            if good.start > pos {
                self.mark_bad(start + (pos - at), good.start - pos);
            }
            pos = good.end;
        }
        self.lose(disc, len - inside);
    }

    /// The next `len` bytes cannot be found on the disc.
    pub fn lose(&mut self, disc: &mut Disc, len: u64) {
        let len = len.min(self.left());
        self.mark_bad(self.len, len);
        self.put(disc, None, len);
    }

    /// Whatever is still missing is lost, and a missing end needs no extent.
    pub fn finish(mut self, disc: &mut Disc) -> Self {
        self.lose(disc, u64::MAX);
        if self.extents.last().is_some_and(|(at, len)| {
            at.is_none() && self.bad.last() == Some(&(self.size - len, *len))
        }) {
            self.extents.pop();
        }
        self
    }

    /// False when the file has too many pieces: then the whole rest is lost.
    fn put(&mut self, disc: &mut Disc, at: Option<u64>, len: u64) -> bool {
        if len == 0 {
            return true;
        }
        if self.extents.len() == MAX_EXTENTS {
            let rest = self.left();
            self.mark_bad(self.len, rest);
            self.len = self.size;
            return false;
        }
        self.len += len;
        match (self.extents.last_mut(), at) {
            (Some((Some(last), n)), Some(at)) if *last + *n == at => *n += len,
            (Some((None, n)), None) => *n += len,
            (last, _) => {
                if last.is_some() {
                    disc.spend();
                }
                self.extents.push((at, len));
            }
        }
        true
    }

    fn mark_bad(&mut self, at: u64, len: u64) {
        mark_bad(&mut self.bad, at, len);
    }
}

/// Adds a lost range behind the others.
pub(crate) fn mark_bad(bad: &mut Vec<(u64, u64)>, at: u64, len: u64) {
    if len == 0 {
        return;
    }
    let full = bad.len() == MAX_BAD;
    match bad.last_mut() {
        Some((start, n)) if *start + *n == at => *n += len,
        // beyond any real damage: rather too much marked as bad than a list without end
        Some((start, n)) if full => *n = at + len - *start,
        _ => bad.push((at, len)),
    }
}

/// Reads a directory from front to back.
pub(crate) struct Stream {
    extents: std::vec::IntoIter<(Option<u64>, u64)>,
    /// What is left of the current extent.
    current: (Option<u64>, u64),
    pub pos: u64,
    buf: Vec<u8>,
    /// Something was lost since the last record.
    pub damaged: bool,
}

impl Stream {
    pub fn new(node: Node) -> Self {
        Self {
            extents: node.extents.into_iter(),
            current: (None, 0),
            pos: 0,
            buf: Vec::new(),
            damaged: false,
        }
    }

    /// The next `want` bytes, fewer only at the end. What cannot be read is zeros and leaves a warning.
    pub fn peek(&mut self, disc: &mut Disc, want: usize) -> &[u8] {
        while self.buf.len() < want {
            if disc.budget == 0 {
                return &[];
            }
            while self.current.1 == 0 {
                match self.extents.next() {
                    Some(extent) => self.current = extent,
                    None => return &self.buf,
                }
            }
            let (at, left) = self.current;
            let offset = at.map_or(0, |at| (at % BLOCK) as usize);
            let n = left.min((SECTOR - offset) as u64) as usize;
            let data = match at {
                Some(at) => disc.sector(at / BLOCK),
                None => {
                    disc.spend();
                    None
                }
            };
            match data {
                Some(data) => self.buf.extend(&data[offset..offset + n]),
                None => {
                    disc.warnings.insert(DIRECTORY_UNREADABLE);
                    self.damaged = true;
                    self.buf.resize(self.buf.len() + n, 0);
                }
            }
            self.current = (at.map(|at| at + n as u64), left - n as u64);
        }
        &self.buf[..want]
    }

    pub fn skip(&mut self, n: usize) {
        let n = n.min(self.buf.len());
        self.buf.drain(..n);
        self.pos += n as u64;
    }
}

pub(crate) fn u16le(b: &[u8], at: usize) -> u16 {
    b.get(at..at + 2)
        .map_or(0, |b| u16::from_le_bytes([b[0], b[1]]))
}

pub(crate) fn u32le(b: &[u8], at: usize) -> u32 {
    b.get(at..at + 4)
        .map_or(0, |b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
}

pub(crate) fn utf16be(b: &[u8]) -> String {
    let units = b.as_chunks().0.iter().map(|&c| u16::from_be_bytes(c));
    char::decode_utf16(units)
        .map(|c| c.unwrap_or(char::REPLACEMENT_CHARACTER))
        .collect()
}

/// `[month, day, hour, minute, second]` at `offset` minutes east of UTC.
pub(crate) fn utc(year: i64, rest: [u8; 5], offset: i64) -> Option<String> {
    let [month, day, hour, minute, second] = rest.map(i64::from);
    if !(1900..=9999).contains(&year)
        || !(1..=12).contains(&month)
        || !(1..=31).contains(&day)
        || hour > 23
        || minute > 59
        || second > 60
        || offset.abs() > 24 * 60
    {
        return None;
    }
    // days since 1 March of year 0, and back (Howard Hinnant, "chrono-compatible low-level date algorithms")
    let y = if month <= 2 { year - 1 } else { year };
    let days = 365 * y + y / 4 - y / 100 + y / 400 + (153 * ((month + 9) % 12) + 2) / 5 + day - 1;
    let total = days * 1440 + hour * 60 + minute - offset;
    let (z, m) = (total.div_euclid(1440), total.rem_euclid(1440));
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let (day, month) = (doy - (153 * mp + 2) / 5 + 1, (mp + 2) % 12 + 1);
    let year = yoe + era * 400 + i64::from(month <= 2);
    let (hour, minute, second) = (m / 60, m % 60, second.min(59));
    Some(format!(
        "{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}Z"
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn times_become_utc() {
        let t = |y, r, o| utc(y, r, o).unwrap_or_default();
        assert_eq!(t(2006, [7, 1, 12, 0, 5], 0), "2006-07-01T12:00:05Z");
        assert_eq!(t(2006, [1, 1, 1, 30, 0], 120), "2005-12-31T23:30:00Z");
        assert_eq!(t(2004, [2, 28, 23, 0, 0], -180), "2004-02-29T02:00:00Z");
        assert_eq!(t(2000, [2, 29, 0, 0, 0], 0), "2000-02-29T00:00:00Z");
        assert_eq!(t(1999, [12, 31, 23, 59, 59], -1), "2000-01-01T00:00:59Z");
        assert_eq!(utc(1900, [0, 0, 0, 0, 0], 0), None);
        assert_eq!(utc(2006, [13, 1, 0, 0, 0], 0), None);
    }

    #[test]
    fn names_are_safe_parts() {
        let safe = |name| {
            let mut path = String::new();
            push_safe(&mut path, name);
            path
        };
        assert_eq!(safe("Doğum günü.jpg"), "Doğum günü.jpg");
        assert_eq!(safe("../../etc"), ".._.._etc");
        assert_eq!(safe(".."), "__");
        assert_eq!(safe("."), "_");
        assert_eq!(safe(""), "_");
        assert_eq!(safe("a\nb\0c"), "a_b_c");
    }
}
