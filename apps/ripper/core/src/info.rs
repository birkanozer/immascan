//! What a disc says about itself; the server derives the disc's identity from it.
//! The parsers take the drive's answers (MMC) as they are: none instead of a guess when they make no sense.
use std::ops::Range;

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::SECTOR;
use crate::drive::FILM;
use crate::recover::Region;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Media {
    Cd,
    Dvd,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TrackKind {
    Data,
    Audio,
    VideoCd,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Session {
    pub first_lba: u64,
}

/// `sectors` ends where the session's data ends: between two sessions lies a gap that belongs to no track.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Track {
    pub n: u8,
    pub lba: u64,
    pub sectors: u64,
    pub kind: TrackKind,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct DiscInfo {
    pub media: Media,
    pub sector_bytes: u32,
    pub sectors: u64,
    pub label: Option<String>,
    pub sessions: Vec<Session>,
    pub tracks: Vec<Track>,
    /// Hash of the volume descriptors; none when they could not be read.
    pub volume_sha256: Option<String>,
    pub encrypted: bool,
    /// The image has the content of the film tracks. Set by the server; without it their sectors are zeros that count as good.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub films: bool,
}

impl DiscInfo {
    /// Whether the sectors touch the first 16 of a data track, which belong to no file system. On a Video CD they are Form 2
    /// padding, which some drives hand out like data, with bit errors that change from read to read.
    pub fn system_area(&self, lba: u64, count: u64) -> bool {
        let mut data = self.tracks.iter().filter(|t| t.kind == TrackKind::Data);
        data.any(|t| lba < t.lba + 16 && t.lba < lba.saturating_add(count))
    }

    /// The whole disc in the order to read it: files first, then each film. Without films their tracks are data, which reads as
    /// zeros.
    pub fn regions(&self, films: bool) -> Vec<Region> {
        let mut regions = Vec::new();
        let (mut at, mut film) = (0, Vec::new());
        for t in &self.tracks {
            if films && t.kind == TrackKind::VideoCd {
                regions.push(Region {
                    range: at..t.lba,
                    unit: SECTOR,
                });
                at = t.lba + t.sectors;
                film.push(Region {
                    range: t.lba..at,
                    unit: FILM,
                });
            }
        }
        regions.push(Region {
            range: at..self.sectors,
            unit: SECTOR,
        });
        regions.append(&mut film);
        regions.retain(|r| !r.range.is_empty());
        regions
    }
}

/// Tracks and sessions, before anything on the disc was read.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Layout {
    pub sectors: u64,
    pub sessions: Vec<Session>,
    pub tracks: Vec<Track>,
}

impl Layout {
    /// One session with one data track.
    pub fn plain(sectors: u64) -> Self {
        Self {
            sectors,
            sessions: vec![Session { first_lba: 0 }],
            tracks: vec![Track {
                n: 1,
                lba: 0,
                sectors,
                kind: TrackKind::Data,
            }],
        }
    }

    /// From `(session, number, first sector, end, kind)` in disc order.
    fn new(found: &[(u16, u8, u64, u64, TrackKind)]) -> Option<Self> {
        let mut layout = Self {
            sectors: found.last()?.3,
            sessions: Vec::new(),
            tracks: Vec::new(),
        };
        let mut last = (0, 0, 0);
        for &(session, n, lba, end, kind) in found {
            if n <= last.1 || lba < last.2 || end <= lba || session < last.0 {
                return None;
            }
            if session != last.0 {
                layout.sessions.push(Session { first_lba: lba });
            }
            layout.tracks.push(Track {
                n,
                lba,
                sectors: end - lba,
                kind,
            });
            last = (session, n, end);
        }
        Some(layout)
    }

    /// Adds what the table of contents leaves out: `(number, track)` of a session that is not closed.
    pub fn with(&self, tracks: &[(u8, TrackInformation)]) -> Option<Self> {
        let session = |lba| self.sessions.iter().filter(|s| s.first_lba <= lba).count() as u16;
        let known = self.tracks.iter();
        let mut found: Vec<_> = known
            .map(|t| (session(t.lba), t.n, t.lba, t.lba + t.sectors, t.kind))
            .collect();
        let new = tracks.iter().filter(|(_, t)| !t.blank && t.sectors > 0);
        found.extend(new.map(|(n, t)| (t.session, *n, t.lba, t.lba + t.sectors, t.kind)));
        Self::new(&found)
    }

    /// Nothing yet, for `with`.
    pub fn empty() -> Self {
        Self {
            sectors: 0,
            sessions: Vec::new(),
            tracks: Vec::new(),
        }
    }

    /// Whether both say the same about where tracks start and the disc ends.
    pub fn agrees(&self, other: &Self) -> bool {
        let starts = |l: &Self| l.tracks.iter().map(|t| (t.n, t.lba)).collect::<Vec<_>>();
        self.sectors == other.sectors && starts(self) == starts(other)
    }

    /// Where the newest file system starts: the first data track of the last session that has one.
    fn volume_start(&self) -> Option<u64> {
        let data = |from: u64, to: u64| {
            self.tracks
                .iter()
                .find(|t| t.kind == TrackKind::Data && (from..to).contains(&t.lba))
        };
        let mut to = self.sectors;
        for s in self.sessions.iter().rev() {
            if let Some(t) = data(s.first_lba, to) {
                return Some(t.lba);
            }
            to = s.first_lba;
        }
        None
    }
}

/// The useful part of an answer that starts with its own length (16 bit, without the length field itself).
fn answer(a: &[u8]) -> Option<&[u8]> {
    let len = be16(a, 0)? as usize + 2;
    Some(&a[..len.min(a.len())])
}

/// The same, but only if all of it arrived: a cut table of contents looks like a disc with fewer sessions.
fn whole_answer(a: &[u8]) -> Option<&[u8]> {
    a.get(..be16(a, 0)? as usize + 2)
}

fn be16(a: &[u8], at: usize) -> Option<u16> {
    Some(u16::from_be_bytes(a.get(at..at + 2)?.try_into().ok()?))
}

fn be32(a: &[u8], at: usize) -> Option<u64> {
    let bytes = a.get(at..at + 4)?.try_into().ok()?;
    Some(u32::from_be_bytes(bytes).into())
}

fn le(a: &[u8], at: usize, len: usize) -> u64 {
    a[at..at + len]
        .iter()
        .rev()
        .fold(0, |n, b| n << 8 | u64::from(*b))
}

fn track_kind(control: u8) -> TrackKind {
    if control & 4 != 0 {
        TrackKind::Data
    } else {
        TrackKind::Audio
    }
}

/// READ TOC format 0 with sector addresses: all tracks, but not where sessions end.
pub fn parse_toc(a: &[u8]) -> Option<Layout> {
    let (entries, _) = whole_answer(a)?.get(4..)?.as_chunks::<8>();
    let entries: Vec<_> = entries
        .iter()
        .map(|e| Some((e[2], be32(e, 4)?, track_kind(e[1]))))
        .collect::<Option<_>>()?;
    let ends = entries.iter().skip(1).map(|e| e.1);
    let found: Vec<_> = entries
        .iter()
        .zip(ends)
        .map(|(&(n, lba, kind), end)| (1, n, lba, end, kind))
        .collect();
    let lead_out = entries.last()?.0 == 0xAA;
    lead_out.then(|| Layout::new(&found))?
}

/// READ TOC format 2: every session with its lead-out.
pub fn parse_full_toc(a: &[u8]) -> Option<Layout> {
    let (mut tracks, mut ends) = (Vec::new(), Vec::new());
    for e in whole_answer(a)?.get(4..)?.as_chunks::<11>().0 {
        if e[1] >> 4 != 1 {
            continue; // no position
        }
        let (m, s, f) = (u64::from(e[8]), u64::from(e[9]), u64::from(e[10]));
        let lba = ((m * 60 + s) * 75 + f).checked_sub(150);
        match e[3] {
            n @ 1..=99 => tracks.push((u16::from(e[0]), n, lba?, track_kind(e[1]))),
            0xA2 => ends.push((u16::from(e[0]), lba?)),
            _ => {}
        }
    }
    tracks.sort_by_key(|t| (t.0, t.1));
    let mut found = Vec::new();
    for (i, &(session, n, lba, kind)) in tracks.iter().enumerate() {
        let end = match tracks.get(i + 1) {
            Some(next) if next.0 == session => next.2,
            _ => ends.iter().find(|e| e.0 == session)?.1,
        };
        found.push((session, n, lba, end, kind));
    }
    Layout::new(&found)
}

/// READ DISC INFORMATION.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DiscInformation {
    pub blank: bool,
    /// Something can still be added.
    pub open: bool,
    /// Nothing was written after the last closed session.
    pub last_session_empty: bool,
    /// The last one may be empty on an open disc.
    pub sessions: u16,
    pub last_track: u16,
}

pub fn parse_disc_information(a: &[u8]) -> Option<DiscInformation> {
    let a = answer(a)?;
    let wide = |low: usize, high: usize| Some(u16::from_be_bytes([*a.get(high)?, *a.get(low)?]));
    Some(DiscInformation {
        blank: a.get(2)? & 3 == 0,
        open: a[2] & 3 == 1,
        last_session_empty: a[2] >> 2 & 3 == 0,
        sessions: wide(4, 9)?,
        last_track: wide(6, 11)?,
    })
}

/// READ TRACK INFORMATION.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct TrackInformation {
    pub session: u16,
    pub kind: TrackKind,
    pub blank: bool,
    pub lba: u64,
    /// Written sectors, also for a track that is still open.
    pub sectors: u64,
}

pub fn parse_track_information(a: &[u8]) -> Option<TrackInformation> {
    let a = answer(a)?;
    let (lba, next, size) = (be32(a, 8)?, be32(a, 12)?, be32(a, 24)?);
    let next_valid = a[7] & 1 != 0 && next >= lba;
    let session_high = a.get(33).copied().unwrap_or(0); // older drives answer 32 bytes
    Some(TrackInformation {
        session: u16::from_be_bytes([session_high, a[3]]),
        kind: track_kind(a[5]),
        blank: a[6] & 0x40 != 0,
        lba,
        sectors: if next_valid {
            size.min(next - lba)
        } else {
            size
        },
    })
}

/// The tracks that hold video if this is a video CD: the other data tracks of the first session. A session added later is an
/// ordinary one.
fn video_candidates(layout: &mut Layout) -> impl Iterator<Item = &mut Track> {
    let end = layout
        .sessions
        .get(1)
        .map_or(layout.sectors, |s| s.first_lba);
    let others = layout.tracks.iter_mut().skip(1);
    others.filter(move |t| t.kind == TrackKind::Data && t.lba < end)
}

/// On a video CD those tracks hold video in sectors that a data read refuses.
pub fn mark_video_cd(layout: &mut Layout, info_sector: &[u8]) {
    if [&b"VIDEO_CD"[..], b"SUPERVCD", b"HQ-VCD  "].contains(&&info_sector[..8]) {
        video_candidates(layout).for_each(|t| t.kind = TrackKind::VideoCd);
    }
}

/// Nine sectors of the range.
pub fn spread(range: Range<u64>) -> impl Iterator<Item = u64> {
    (0..9).map(move |n| range.start + (range.end - range.start) * (2 * n + 1) / 18)
}

/// The same without that sector: `film` tells of one sector whether it begins a piece of a film. Three of up to nine spread
/// over the track have to.
pub fn find_video_tracks<E>(
    layout: &mut Layout,
    film: &mut dyn FnMut(u64) -> Result<bool, E>,
) -> Result<(), E> {
    for t in video_candidates(layout) {
        let (mut yes, mut no) = (0, 0);
        for lba in spread(t.lba..t.lba + t.sectors) {
            match film(lba)? {
                true => yes += 1,
                false => no += 1,
            }
            if yes == 3 {
                t.kind = TrackKind::VideoCd;
                break;
            }
            if no == 7 {
                break;
            }
        }
    }
    Ok(())
}

/// Name and hash of the newest file system. The hash covers a fixed list of sectors or is none: a hash of what
/// happened to read would give one disc several identities. ISO 9660 descriptors alone if there are any (they carry the
/// time of writing), otherwise the UDF anchor and volume descriptors.
pub fn volume(
    layout: &Layout,
    read: &mut dyn FnMut(u64) -> Option<Vec<u8>>,
) -> (Option<String>, Option<String>) {
    let mut label = None;
    let hash = descriptors(layout, read, &mut label);
    (
        label.filter(|l| !l.is_empty()),
        hash.map(|h| h.iter().map(|b| format!("{b:02x}")).collect()),
    )
}

fn descriptors(
    layout: &Layout,
    read: &mut dyn FnMut(u64) -> Option<Vec<u8>>,
    label: &mut Option<String>,
) -> Option<Vec<u8>> {
    let start = layout.volume_start()?;
    let mut hash = Sha256::new();
    let mut iso = false;
    for lba in (start + 16..layout.sectors).take(32) {
        let d = read(lba)?;
        if &d[1..6] != b"CD001" {
            break;
        }
        hash.update(&d);
        iso = true;
        match d[0] {
            // a Joliet name is the full one, the primary descriptor's is cut and upper case
            1 if label.is_none() => *label = Some(clean(&String::from_utf8_lossy(&d[40..72]))),
            2 if d[88..90] == *b"%/" => {
                let name = clean(&utf16(&d[40..72]));
                if !name.is_empty() {
                    *label = Some(name);
                }
            }
            255 => break,
            _ => {}
        }
    }
    if iso {
        return Some(hash.finalize().to_vec());
    }
    let anchors = [
        start + 256,
        256,
        layout.sectors.saturating_sub(257),
        layout.sectors - 1,
    ];
    for lba in anchors.into_iter().filter(|lba| *lba < layout.sectors) {
        let anchor = read(lba)?;
        if le(&anchor, 0, 2) != 2 || le(&anchor, 12, 4) != lba {
            continue;
        }
        let (len, first) = (le(&anchor, 16, 4), le(&anchor, 20, 4));
        hash.update(&anchor);
        for lba in (first..layout.sectors).take(32.min(len as usize / SECTOR)) {
            let d = read(lba)?;
            hash.update(&d);
            match le(&d, 0, 2) {
                6 => *label = Some(clean(&dstring(&d[84..212]))),
                8 => break,
                _ => {}
            }
        }
        return Some(hash.finalize().to_vec());
    }
    None
}

fn utf16(b: &[u8]) -> String {
    let units = b.as_chunks().0.iter().map(|c| u16::from_be_bytes(*c));
    String::from_utf16_lossy(&units.collect::<Vec<_>>())
}

/// OSTA compressed Unicode in a field whose last byte is the length.
fn dstring(field: &[u8]) -> String {
    let len = usize::from(field[field.len() - 1]).min(field.len() - 1);
    match &field[..len] {
        [8, text @ ..] => text.iter().map(|b| char::from(*b)).collect(),
        [16, text @ ..] => utf16(text),
        _ => String::new(),
    }
}

fn clean(s: &str) -> String {
    let printable: String = s.chars().filter(|c| !c.is_control()).collect();
    printable.trim().to_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn with_len(body: &[u8]) -> Vec<u8> {
        [&(body.len() as u16).to_be_bytes()[..], body].concat()
    }

    /// READ TOC format 2 entries from `(session, control, point, lba)`.
    fn full_toc(entries: &[(u8, u8, u8, u64)]) -> Vec<u8> {
        let mut body = vec![1, 2];
        for &(session, control, point, lba) in entries {
            let f = lba + 150;
            let (m, s, f) = ((f / 75 / 60) as u8, (f / 75 % 60) as u8, (f % 75) as u8);
            body.extend([session, 0x10 | control, 0, point, 0, 0, 0, 0, m, s, f]);
        }
        with_len(&body)
    }

    fn toc(entries: &[(u8, u8, u32)]) -> Vec<u8> {
        let mut body = vec![1, 2];
        for &(control, n, lba) in entries {
            body.extend([0, 0x10 | control, n, 0]);
            body.extend(lba.to_be_bytes());
        }
        with_len(&body)
    }

    fn tracks(l: &Layout) -> Vec<(u8, u64, u64, TrackKind)> {
        l.tracks
            .iter()
            .map(|t| (t.n, t.lba, t.sectors, t.kind))
            .collect()
    }

    use TrackKind::{Audio, Data, VideoCd};

    #[test]
    fn audio_and_data_disc() {
        let a = full_toc(&[
            (1, 4, 0xA0, 0),
            (1, 4, 0xA2, 30_000),
            (1, 4, 1, 0),
            (1, 0, 2, 10_000),
            (1, 0, 3, 20_000),
        ]);
        let layout = parse_full_toc(&a).unwrap();
        let want = [
            (1, 0, 10_000, Data),
            (2, 10_000, 10_000, Audio),
            (3, 20_000, 10_000, Audio),
        ];
        assert_eq!(tracks(&layout), want);
        assert_eq!((layout.sectors, layout.sessions.len()), (30_000, 1));
        let b = toc(&[(4, 1, 0), (0, 2, 10_000), (0, 3, 20_000), (0, 0xAA, 30_000)]);
        assert_eq!(parse_toc(&b).unwrap(), layout);
    }

    #[test]
    fn two_session_disc_leaves_the_gap_out() {
        let a = full_toc(&[
            (1, 4, 0xA2, 5000),
            (1, 4, 1, 0),
            (2, 4, 0xA2, 20_000),
            (2, 4, 2, 16_400),
        ]);
        let layout = parse_full_toc(&a).unwrap();
        assert_eq!(
            tracks(&layout),
            [(1, 0, 5000, Data), (2, 16_400, 3600, Data)]
        );
        let starts: Vec<_> = layout.sessions.iter().map(|s| s.first_lba).collect();
        assert_eq!(starts, [0, 16_400]);
        assert_eq!(layout.volume_start(), Some(16_400));
    }

    #[test]
    fn dvd_with_two_sessions_and_an_open_one() {
        let track = |session: u8, flags: u8, lba: u32, next: Option<u32>, size: u32| {
            let mut a = vec![0; 34];
            (a[1], a[3], a[5], a[6]) = (32, session, 4, flags);
            a[7] = u8::from(next.is_some());
            a[8..12].copy_from_slice(&lba.to_be_bytes());
            a[12..16].copy_from_slice(&next.unwrap_or(0).to_be_bytes());
            a[24..28].copy_from_slice(&size.to_be_bytes());
            parse_track_information(&a).unwrap()
        };
        let found = [
            (1, track(1, 0, 0, None, 1000)),
            (2, track(2, 0, 30_000, Some(30_500), 9000)),
            (3, track(3, 0x40, 40_000, Some(40_000), 2_000_000)),
        ];
        let layout = Layout::empty().with(&found).unwrap();
        assert_eq!(
            tracks(&layout),
            [(1, 0, 1000, Data), (2, 30_000, 500, Data)]
        );
        assert_eq!((layout.sectors, layout.sessions.len()), (30_500, 2));

        let mut a = vec![0; 34];
        (a[1], a[2], a[4], a[6]) = (32, 1, 3, 3);
        let info = parse_disc_information(&a).unwrap();
        assert_eq!((info.open, info.blank), (true, false));
        assert!(info.last_session_empty);
        assert_eq!((info.sessions, info.last_track), (3, 3));
    }

    #[test]
    fn short_and_garbage_answers_are_refused() {
        let good = full_toc(&[(1, 4, 0xA2, 5000), (1, 4, 1, 0)]);
        assert!(parse_full_toc(&good).is_some());
        // cut behind a whole session, which alone would make sense
        let two = full_toc(&[
            (1, 4, 0xA2, 5000),
            (1, 4, 1, 0),
            (2, 4, 0xA2, 20_000),
            (2, 4, 2, 16_400),
        ]);
        assert_eq!(parse_full_toc(&two[..4 + 22]), None);
        let plain = toc(&[(4, 1, 0), (4, 0xAA, 5000), (4, 2, 6000)]);
        assert_eq!(parse_toc(&plain[..4 + 16]), None);
        for a in [
            full_toc(&[(1, 4, 1, 0)]),
            full_toc(&[(1, 4, 0xA2, 0), (1, 4, 1, 5000)]),
            full_toc(&[]),
        ] {
            assert_eq!(parse_full_toc(&a), None);
        }
        assert_eq!(parse_toc(&toc(&[(4, 1, 0)])), None, "no lead-out");
        assert_eq!(parse_toc(&toc(&[(4, 0xAA, 0)])), None);
        assert_eq!(parse_toc(&toc(&[(4, 1, 100), (4, 0xAA, 100)])), None);
        let mut x = 7u64;
        for len in 0..2000 {
            let a: Vec<u8> = (0..len % 90)
                .map(|i| {
                    x = x.wrapping_mul(6364136223846793005).wrapping_add(1);
                    if i == 0 { 0 } else { (x >> 56) as u8 }
                })
                .collect();
            let _ = (
                parse_toc(&a),
                parse_full_toc(&a),
                parse_disc_information(&a),
            );
            if let Some(t) = parse_track_information(&a) {
                let _ = Layout::empty().with(&[(1, t), (2, t)]);
                let _ = Layout::plain(9).with(&[(2, t)]);
            }
        }
    }

    fn sectors(at: &[(u64, Vec<u8>)]) -> impl FnMut(u64) -> Option<Vec<u8>> {
        let at = at.to_vec();
        move |lba| {
            let found = at.iter().find(|s| s.0 == lba);
            Some(found.map_or_else(|| vec![0; SECTOR], |s| s.1.clone()))
        }
    }

    fn sector(parts: &[(usize, &[u8])]) -> Vec<u8> {
        let mut s = vec![0; SECTOR];
        for (at, bytes) in parts {
            s[*at..at + bytes.len()].copy_from_slice(bytes);
        }
        s
    }

    #[test]
    fn iso_name_and_hash() {
        let name: Vec<u8> = "Doğum günü"
            .encode_utf16()
            .flat_map(u16::to_be_bytes)
            .collect();
        let disc = [
            (16, sector(&[(0, b"\x01CD001"), (40, b"DOGUM_GUNU      ")])),
            (17, sector(&[(0, b"\x02CD001"), (40, &name), (88, b"%/E")])),
            (18, sector(&[(0, b"\xffCD001")])),
        ];
        let layout = Layout::plain(400);
        let (label, hash) = volume(&layout, &mut sectors(&disc));
        assert_eq!(label.as_deref(), Some("Doğum günü"));
        assert_eq!(hash.as_ref().map(String::len), Some(64));
        assert_eq!(volume(&layout, &mut sectors(&disc[..2])).0, label);
        assert_ne!(volume(&layout, &mut sectors(&disc[..2])).1, hash);

        let mut read = sectors(&disc);
        let (label, hash) = volume(&layout, &mut |lba| read(lba).filter(|_| lba != 18));
        assert_eq!(hash, None, "no hash of a part");
        assert_eq!(label.as_deref(), Some("Doğum günü"));
    }

    #[test]
    fn udf_name_and_hash() {
        let mut anchor = sector(&[(0, &[2, 0]), (12, &256u32.to_le_bytes())]);
        anchor[16..20].copy_from_slice(&(16 * 2048u32).to_le_bytes());
        anchor[20..24].copy_from_slice(&32u32.to_le_bytes());
        let logical = sector(&[(0, &[6, 0]), (84, b"\x08Tatil 2006"), (211, &[11])]);
        let disc = [
            (16, sector(&[(1, b"BEA01")])),
            (32, sector(&[(0, &[1, 0]), (30, b"set 1")])),
            (33, logical),
            (34, sector(&[(0, &[8, 0])])),
            (256, anchor),
        ];
        let (label, hash) = volume(&Layout::plain(400), &mut sectors(&disc));
        assert_eq!(label.as_deref(), Some("Tatil 2006"));
        let mut other = disc.clone();
        other[1].1[34] = b'2';
        assert_ne!(volume(&Layout::plain(400), &mut sectors(&other)).1, hash);
        let nothing = volume(&Layout::plain(400), &mut sectors(&[]));
        assert_eq!(nothing, (None, None));
    }

    #[test]
    fn video_cd_tracks_are_told_apart() {
        let a = toc(&[(4, 1, 0), (4, 2, 1000), (0, 3, 2000), (0, 0xAA, 3000)]);
        let mut layout = parse_toc(&a).unwrap();
        mark_video_cd(&mut layout, &sector(&[]));
        assert_eq!(layout, parse_toc(&a).unwrap());
        mark_video_cd(&mut layout, &sector(&[(0, b"VIDEO_CD")]));
        let kinds: Vec<_> = layout.tracks.iter().map(|t| t.kind).collect();
        assert_eq!(kinds, [Data, VideoCd, Audio]);

        // photos added in a second session stay readable
        let a = full_toc(&[
            (1, 4, 0xA2, 5000),
            (1, 4, 1, 0),
            (1, 4, 2, 1000),
            (2, 4, 0xA2, 20_000),
            (2, 4, 3, 16_400),
        ]);
        let mut layout = parse_full_toc(&a).unwrap();
        mark_video_cd(&mut layout, &sector(&[(0, b"SUPERVCD")]));
        let kinds: Vec<_> = layout.tracks.iter().map(|t| t.kind).collect();
        assert_eq!(kinds, [Data, VideoCd, Data]);
    }

    #[test]
    fn films_without_the_sector_that_names_them() {
        let a = toc(&[
            (4, 1, 0),
            (4, 2, 900),
            (0, 3, 1800),
            (4, 4, 2700),
            (0, 0xAA, 3600),
        ]);
        let kinds = |film: &dyn Fn(u64) -> bool| {
            let mut layout = parse_toc(&a).unwrap();
            let mut asked = 0;
            let mut look = |lba| {
                asked += 1;
                Ok::<_, ()>(film(lba))
            };
            find_video_tracks(&mut layout, &mut look).unwrap();
            let kinds: Vec<_> = layout.tracks.iter().map(|t| t.kind).collect();
            (kinds, asked)
        };
        assert_eq!(kinds(&|_| true), (vec![Data, VideoCd, Audio, VideoCd], 6));
        assert_eq!(kinds(&|_| false), (vec![Data, Data, Audio, Data], 14));
        // three of nine in the second track, two in the last
        let some = |lba| (1500..3100).contains(&lba) && !(2700..2900).contains(&lba);
        assert_eq!(kinds(&some), (vec![Data, VideoCd, Audio, Data], 18));
        let mut layout = parse_toc(&a).unwrap();
        assert_eq!(find_video_tracks(&mut layout, &mut |_| Err(7)), Err(7));
    }

    #[test]
    fn regions_put_files_first() {
        let a = full_toc(&[
            (1, 4, 0xA2, 5000),
            (1, 4, 1, 0),
            (1, 4, 2, 1000),
            (1, 4, 3, 3000),
            (2, 4, 0xA2, 20_000),
            (2, 4, 4, 16_400),
        ]);
        let mut layout = parse_full_toc(&a).unwrap();
        mark_video_cd(&mut layout, &sector(&[(0, b"VIDEO_CD")]));
        let mut info = DiscInfo {
            media: Media::Cd,
            sector_bytes: SECTOR as u32,
            sectors: layout.sectors,
            label: None,
            sessions: layout.sessions,
            tracks: layout.tracks,
            volume_sha256: None,
            encrypted: false,
            films: false,
        };
        let region = |range, unit| Region { range, unit };
        assert_eq!(info.regions(false), [region(0..20_000, SECTOR)]);
        let want = [
            region(0..1000, SECTOR),
            region(5000..20_000, SECTOR),
            region(1000..3000, FILM),
            region(3000..5000, FILM),
        ];
        assert_eq!(info.regions(true), want);
        info.tracks.iter_mut().for_each(|t| t.kind = Data);
        assert_eq!(info.regions(true), info.regions(false));
    }
}
