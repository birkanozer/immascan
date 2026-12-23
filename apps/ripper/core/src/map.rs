//! What is known about every sector of a disc. `map.json` and the wire use the same JSON.
use std::ops::Range;

use serde::{Deserialize, Serialize};

use crate::SECTOR;

/// Ordered by rank: a merge keeps the higher one.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum State {
    Unread,
    Skipped,
    Bad,
    Good,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(try_from = "Json", into = "Json")]
pub struct SectorMap {
    /// Sorted, merged, covering `0..sectors` without gaps.
    ranges: Vec<(Range<u64>, State)>,
}

#[derive(Serialize, Deserialize)]
struct Json {
    v: u32,
    sector_bytes: u64,
    sectors: u64,
    ranges: Vec<(u64, u64, State)>,
}

impl SectorMap {
    pub fn new(sectors: u64) -> Self {
        let mut map = Self { ranges: Vec::new() };
        map.push(0..sectors, State::Unread);
        map
    }

    pub fn sectors(&self) -> u64 {
        self.ranges.last().map_or(0, |(r, _)| r.end)
    }

    /// `(lba, count, state)` in disc order.
    pub fn ranges(&self) -> impl Iterator<Item = (u64, u64, State)> + '_ {
        self.ranges
            .iter()
            .map(|(r, s)| (r.start, r.end - r.start, *s))
    }

    /// Raises the sectors to `s`; a sector that already has a higher state keeps it. The part beyond the disc is ignored.
    pub fn mark(&mut self, lba: u64, count: u64, s: State) {
        let end = lba.saturating_add(count).min(self.sectors());
        if lba >= end {
            return;
        }
        let first = self.ranges.partition_point(|(r, _)| r.end <= lba);
        let last = self.ranges.partition_point(|(r, _)| r.start < end);
        // one neighbour on each side, so that equal states merge
        let (from, to) = (first.saturating_sub(1), (last + 1).min(self.ranges.len()));
        let mut part = Self { ranges: Vec::new() };
        for (r, old) in &self.ranges[from..to] {
            let (a, b) = (lba.clamp(r.start, r.end), end.clamp(r.start, r.end));
            part.push(r.start..a, *old);
            part.push(a..b, s.max(*old));
            part.push(b..r.end, *old);
        }
        self.ranges.splice(from..to, part.ranges);
    }

    /// The first run of sectors in state `s` at or after `from`.
    pub fn next(&self, from: u64, s: State) -> Option<Range<u64>> {
        let first = self.ranges.partition_point(|(r, _)| r.end <= from);
        self.ranges[first..]
            .iter()
            .find(|(_, state)| *state == s)
            .map(|(r, _)| r.start.max(from)..r.end)
    }

    pub fn count(&self, s: State) -> u64 {
        self.ranges()
            .filter(|r| r.2 == s)
            .map(|(_, count, _)| count)
            .sum()
    }

    /// Bad sectors get another chance: the only way a state goes down.
    pub fn retry(&mut self) {
        let mut map = Self { ranges: Vec::new() };
        for (r, s) in self.ranges.drain(..) {
            map.push(r, if s == State::Bad { State::Skipped } else { s });
        }
        *self = map;
    }

    /// Appends a run that starts where the last one ended.
    fn push(&mut self, r: Range<u64>, s: State) {
        if r.is_empty() {
            return;
        }
        match self.ranges.last_mut() {
            Some((last, state)) if *state == s => last.end = r.end,
            _ => self.ranges.push((r, s)),
        }
    }
}

impl TryFrom<Json> for SectorMap {
    type Error = &'static str;

    fn try_from(json: Json) -> Result<Self, Self::Error> {
        if json.v != 1 || json.sector_bytes != SECTOR as u64 {
            return Err("unknown sector map version or sector size");
        }
        let mut map = Self { ranges: Vec::new() };
        for (lba, count, state) in json.ranges {
            let end = lba.checked_add(count).ok_or("sector range too large")?;
            if count == 0 || lba != map.sectors() {
                return Err("sector ranges leave a gap or overlap");
            }
            map.push(lba..end, state);
        }
        if map.sectors() != json.sectors {
            return Err("sector ranges do not cover the disc");
        }
        Ok(map)
    }
}

impl From<SectorMap> for Json {
    fn from(map: SectorMap) -> Self {
        Self {
            v: 1,
            sector_bytes: SECTOR as u64,
            sectors: map.sectors(),
            ranges: map.ranges().collect(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mark_never_lowers_good() {
        let mut map = SectorMap::new(100);
        map.mark(10, 10, State::Good);
        map.mark(0, 100, State::Bad);
        map.mark(5, 20, State::Skipped);
        map.mark(0, 100, State::Unread);
        let ranges: Vec<_> = map.ranges().collect();
        assert_eq!(
            ranges,
            [
                (0, 10, State::Bad),
                (10, 10, State::Good),
                (20, 80, State::Bad)
            ]
        );
        map.retry();
        assert_eq!(
            (map.count(State::Skipped), map.count(State::Good)),
            (90, 10)
        );
        assert_eq!(map.next(5, State::Skipped), Some(5..10));
        assert_eq!(map.next(10, State::Skipped), Some(20..100));
        assert_eq!(map.next(0, State::Unread), None);
    }

    #[test]
    fn marks_match_a_plain_array_and_stay_merged() {
        let mut map = SectorMap::new(64);
        let mut plain = [State::Unread; 64];
        let mut x = 1u64;
        for _ in 0..2000 {
            x = x
                .wrapping_mul(6364136223846793005)
                .wrapping_add(1442695040888963407);
            let (lba, count) = ((x >> 33) % 70, (x >> 43) % 20);
            let state = [State::Skipped, State::Bad, State::Good][usize::from(
                (x >> 60).is_multiple_of(16),
            ) + usize::from(
                (x >> 53).is_multiple_of(8),
            )];
            map.mark(lba, count, state);
            for s in plain.iter_mut().skip(lba as usize).take(count as usize) {
                *s = state.max(*s);
            }
            let flat: Vec<_> = map
                .ranges()
                .flat_map(|(_, count, s)| (0..count).map(move |_| s))
                .collect();
            assert_eq!(flat, plain);
            assert!(map.ranges.windows(2).all(|w| w[0].1 != w[1].1));
        }
    }

    #[test]
    fn map_json_round_trip() {
        let text = r#"{"v":1,"sector_bytes":2048,"sectors":2295104,"ranges":[[0,2048,"good"],[2048,32,"bad"],[2080,2293024,"unread"]]}"#;
        let map: SectorMap = serde_json::from_str(text).unwrap();
        assert_eq!(map.count(State::Good), 2048);
        assert_eq!(serde_json::to_string(&map).unwrap(), text);
        let empty = SectorMap::new(0);
        let text = serde_json::to_string(&empty).unwrap();
        assert_eq!(serde_json::from_str::<SectorMap>(&text).unwrap(), empty);
    }

    #[test]
    fn broken_map_is_refused() {
        for ranges in [
            r#"[[0,10,"good"],[20,80,"bad"]]"#,  // gap
            r#"[[0,20,"good"],[10,90,"bad"]]"#,  // overlap
            r#"[[0,99,"good"]]"#,                // too short
            r#"[[0,101,"good"]]"#,               // too long
            r#"[[0,100,"good"],[100,0,"bad"]]"#, // empty range
            r#"[[0,18446744073709551615,"good"],[18446744073709551615,2,"bad"]]"#,
            r#"[[0,100,"fine"]]"#,
            r#"[]"#,
        ] {
            let text = format!(r#"{{"v":1,"sector_bytes":2048,"sectors":100,"ranges":{ranges}}}"#);
            assert!(
                serde_json::from_str::<SectorMap>(&text).is_err(),
                "{ranges}"
            );
        }
        let v2 = r#"{"v":2,"sector_bytes":2048,"sectors":1,"ranges":[[0,1,"good"]]}"#;
        assert!(serde_json::from_str::<SectorMap>(v2).is_err());
    }
}
