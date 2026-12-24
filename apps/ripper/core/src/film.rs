//! The films of a Video CD: one for each film track. Their content lies behind the image's own sectors.
use std::ops::Range;

use crate::drive::FILM;
use crate::index::{Disc, Entry, good_runs, mark_bad};
use crate::info::{DiscInfo, TrackKind};
use crate::map::SectorMap;

pub(crate) const FILM_ERRORS: &str = "film_errors";
const UNIT: u64 = FILM as u64;
const PACK: [u8; 4] = [0, 0, 1, 0xba];
const SEQUENCE: [u8; 4] = [0, 0, 1, 0xb3];
/// Sectors of one film whose start is looked at.
const SAMPLES: u64 = 10_000;

pub(crate) struct Film {
    n: u8,
    track: Range<u64>,
    /// Of the directory's entry for it.
    mtime: Option<String>,
}

/// The film tracks inside the disc, by their start, each sector in one of them at most. None when the image does not have
/// their content.
pub(crate) fn films(map: &SectorMap, info: &DiscInfo) -> Vec<Film> {
    let mut tracks: Vec<_> = info
        .tracks
        .iter()
        .filter(|t| info.films && t.kind == TrackKind::VideoCd)
        .collect();
    tracks.sort_by_key(|t| t.lba);
    let mut films = Vec::new();
    let mut at = 0;
    for t in tracks {
        let track = t.lba.max(at)..t.lba.saturating_add(t.sectors).min(map.sectors());
        if !track.is_empty() {
            at = track.end;
            films.push(Film {
                n: t.n,
                track,
                mtime: None,
            });
        }
    }
    films
}

/// Whether the entry is the directory's name for one of the films, which then gets its date.
pub(crate) fn names(films: &mut [Film], entry: &Entry) -> bool {
    let Some(&(Some(at), _)) = entry.extents.first() else {
        return false;
    };
    let lba = at / crate::SECTOR as u64;
    let Some(film) = films.iter_mut().find(|f| f.track.contains(&lba)) else {
        return false;
    };
    if film.mtime.is_none() {
        film.mtime.clone_from(&entry.mtime);
    }
    true
}

/// The film from its first sequence header to its last content; the whole track when it has no header. The second value is
/// true when more than one of a thousand sectors begins wrong: a drive hands out such sectors without an error.
pub(crate) fn read(disc: &mut Disc, map: &SectorMap, film: Film) -> (Entry, bool) {
    let base = disc.sectors * crate::SECTOR as u64;
    // the image can end before the last sectors, which were never read then
    let stored = disc.len.saturating_sub(base) / UNIT;
    let track = film.track;
    let readable = track.start..track.end.min(stored);
    let mut reader = Reader {
        base,
        good: good_runs(map, std::slice::from_ref(&readable)),
        disc,
    };
    let range = match reader.edge(track.clone(), has_sequence) {
        // the sector with the header ends the search
        Some(start) => {
            let end = reader.edge(track.clone().rev(), |s| !is_empty(s));
            start..end.map_or(track.end, |last| last + 1)
        }
        None => track,
    };

    let step = (range.end - range.start).div_ceil(SAMPLES) as usize;
    let (mut looked, mut wrong) = (0, 0);
    for lba in range.clone().step_by(step) {
        if let Some(s) = reader.sector(lba).filter(|s| !is_empty(s)) {
            looked += 1;
            wrong += u64::from(!s.starts_with(&PACK));
        }
    }

    let mut bad = Vec::new();
    let mut at = range.start;
    for run in &reader.good {
        let (start, end) = (run.start.max(at), run.end.min(range.end));
        if start < end {
            mark_bad(&mut bad, (at - range.start) * UNIT, (start - at) * UNIT);
            at = end;
        }
    }
    let (at, len) = (at - range.start, range.end - at);
    mark_bad(&mut bad, at * UNIT, len * UNIT);
    let inside = stored.clamp(range.start, range.end) - range.start;
    let mut extents = Vec::new();
    if inside > 0 {
        extents.push((Some(base + range.start * UNIT), inside * UNIT));
    }
    let entry = Entry {
        path: format!("video-cd/track_{:02}.mpg", film.n),
        size: (range.end - range.start) * UNIT,
        mtime: film.mtime,
        extents,
        bad,
        carved: false,
    };
    (entry, wrong * 1000 > looked)
}

/// A sector with a wrong start does not count: import knows a film by its first bytes.
fn has_sequence(sector: &[u8; FILM]) -> bool {
    sector.starts_with(&PACK) && sector.windows(4).any(|w| w == SEQUENCE)
}

/// Such a sector is not all zeros on a real disc: some bytes at its end are set, and others are read wrong.
fn is_empty(sector: &[u8; FILM]) -> bool {
    !sector.starts_with(&PACK) && sector.iter().filter(|b| **b != 0).count() < FILM / 2
}

struct Reader<'a, 'b> {
    disc: &'a mut Disc<'b>,
    base: u64,
    good: Vec<Range<u64>>,
}

impl Reader<'_, '_> {
    /// None when it was not read.
    fn sector(&mut self, lba: u64) -> Option<[u8; FILM]> {
        let i = self.good.partition_point(|g| g.end <= lba);
        self.good.get(i).filter(|g| g.start <= lba)?;
        let mut buf = [0; FILM];
        let at = self.base + lba * UNIT;
        self.disc.read(at, &mut buf).then_some(buf)
    }

    /// The first sector that is `wanted`. Unread ones before it belong to the film unless an empty one lies between: nobody
    /// knows what they held.
    fn edge(
        &mut self,
        lbas: impl Iterator<Item = u64>,
        wanted: fn(&[u8; FILM]) -> bool,
    ) -> Option<u64> {
        let mut gap = None;
        for lba in lbas {
            match self.sector(lba) {
                None => {
                    gap.get_or_insert(lba);
                }
                Some(s) if wanted(&s) => return Some(gap.unwrap_or(lba)),
                Some(s) if is_empty(&s) => gap = None,
                Some(_) => (),
            }
        }
        None
    }
}
