//! Reads a disc, easy parts first, and gets what it can out of the damaged ones.
use std::ops::Range;
use std::time::Instant;

use crate::SECTOR;
use crate::drive::{Drive, FILM, ReadError};
use crate::map::{SectorMap, State};

/// Sectors per read while all is well, and the first jump over damage.
const BLOCK: u64 = 32;
const MAX_JUMP: u64 = 8192;
/// One DVD error correction block: it reads or fails as a whole.
const ECC: u64 = 16;
/// Bytes per `Sink::good`: 2048 sectors of data, 1804 of a film.
const CHUNK: usize = 2048 * SECTOR;
const TRIES: u32 = 3;

/// Why the receiver could not take data (server away for good, key revoked, disk full). Ends the run.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SinkError(pub String);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Control {
    Continue,
    Stop,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Progress {
    /// 1 to 3.
    pub pass: u8,
    pub lba: u64,
    pub bytes_per_s: u64,
}

/// A part of the disc whose sectors have one size: `SECTOR`, or `FILM` for `Drive::read_film`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Region {
    pub range: Range<u64>,
    pub unit: usize,
}

/// Where the sectors go. The map the engine works on changes only after the sink accepted.
pub trait Sink {
    /// Whole sectors of `unit` bytes and of one region, at most 4 MiB.
    fn good(&mut self, lba: u64, unit: usize, data: &[u8]) -> Result<(), SinkError>;
    /// `(lba, count, state)`, only `Skipped` and `Bad`.
    fn mark(&mut self, ranges: &[(u64, u64, State)]) -> Result<(), SinkError>;
    /// Called after every read of the drive.
    fn progress(&mut self, p: Progress) -> Control;
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Outcome {
    /// Every sector is good or bad.
    Done,
    Stopped,
    NoMedium,
    Changed,
    Device(String),
    Sink(SinkError),
}

impl From<SinkError> for Outcome {
    fn from(e: SinkError) -> Self {
        Outcome::Sink(e)
    }
}

/// Works on everything in `map` that is not good or bad yet, so it also resumes and, after `SectorMap::retry`, retries.
/// `regions` cover the disc once; each pass goes through them in their order.
pub fn recover(
    d: &mut dyn Drive,
    map: &mut SectorMap,
    regions: &[Region],
    sink: &mut dyn Sink,
) -> Outcome {
    let mut run = Run {
        d,
        map,
        sink,
        unit: SECTOR,
        chunk_lba: 0,
        chunk: Vec::new(),
        buf: vec![0; BLOCK as usize * FILM],
        speed: Speed::new(),
    };
    run.d.set_slow(false); // an earlier run may have ended in the slow pass
    let outcome = run.passes(regions).err().unwrap_or(Outcome::Done);
    // Whatever ended the run, what was read before it counts.
    match (run.flush(), &outcome) {
        (Err(e), Outcome::Done | Outcome::Stopped) => e.into(),
        _ => outcome,
    }
}

struct Run<'a> {
    d: &'a mut dyn Drive,
    map: &'a mut SectorMap,
    sink: &'a mut dyn Sink,
    /// Bytes per sector where it reads now. Changes only while the chunk is empty.
    unit: usize,
    /// Good sectors the sink has not got yet.
    chunk_lba: u64,
    chunk: Vec<u8>,
    buf: Vec<u8>,
    speed: Speed,
}

impl Run<'_> {
    fn passes(&mut self, regions: &[Region]) -> Result<(), Outcome> {
        for r in regions {
            self.unit = r.unit;
            self.forward(&r.range)?;
        }
        for r in regions {
            self.unit = r.unit;
            self.trim(&r.range)?;
        }
        if self.map.count(State::Skipped) == 0 {
            return Ok(());
        }
        self.d.set_slow(true);
        for r in regions {
            self.unit = r.unit;
            self.scrape(&r.range)?;
        }
        self.d.set_slow(false);
        Ok(())
    }

    /// The next run of sectors in state `s`, up to the end of the region.
    fn next(&self, at: u64, region: &Range<u64>, s: State) -> Option<Range<u64>> {
        let run = self.map.next(at, s)?;
        (run.start < region.end).then(|| run.start..run.end.min(region.end))
    }

    /// Pass 1: large reads; jumps ever further ahead while they fail.
    fn forward(&mut self, region: &Range<u64>) -> Result<(), Outcome> {
        let (mut at, mut jump) = (region.start, BLOCK);
        while let Some(range) = self.next(at, region, State::Unread) {
            let count = BLOCK.min(range.end - range.start);
            if self.read(1, range.start, count)? {
                at = range.start + count;
                jump = BLOCK;
            } else {
                at = range.end.min(range.start + count + jump);
                self.mark(range.start, at - range.start, State::Skipped)?;
                jump = MAX_JUMP.min(jump * 2);
            }
        }
        self.flush().map_err(Outcome::from)
    }

    /// Pass 2: the skipped areas, one error correction block at a time.
    fn trim(&mut self, region: &Range<u64>) -> Result<(), Outcome> {
        let mut at = region.start;
        while let Some(range) = self.next(at, region, State::Skipped) {
            at = range.end.min((range.start / ECC + 1) * ECC);
            self.read(2, range.start, at - range.start)?;
        }
        self.flush().map_err(Outcome::from)
    }

    /// Pass 3: what is left sector by sector, slowly, from the far edge of the damage.
    fn scrape(&mut self, region: &Range<u64>) -> Result<(), Outcome> {
        let mut at = region.start;
        while let Some(range) = self.next(at, region, State::Skipped) {
            at = range.end;
            for lba in range.rev() {
                let mut good = false;
                for _ in 0..TRIES {
                    good = self.read(3, lba, 1)?;
                    if good {
                        break;
                    }
                }
                if !good {
                    self.mark(lba, 1, State::Bad)?;
                }
            }
            self.flush()?;
        }
        Ok(())
    }

    /// Reads the sectors; false if some did not read. Ends the run when the drive or the user says so.
    fn read(&mut self, pass: u8, mut lba: u64, count: u64) -> Result<bool, Outcome> {
        let end = lba + count;
        while lba < end {
            let buf = &mut self.buf[..(end - lba) as usize * self.unit];
            let result = match self.unit {
                FILM => self.d.read_film(lba, buf),
                _ => self.d.read(lba, buf),
            };
            // sectors in the buffer, and behind them those that do not fit into the image
            let (good, form2) = match result {
                Ok(()) => (end - lba, 0),
                Err(ReadError::Medium) => (0, 0),
                Err(ReadError::Form2 { lba: at, count }) => (at - lba, count),
                Err(ReadError::NoMedium) => return Err(Outcome::NoMedium),
                Err(ReadError::Changed) => return Err(Outcome::Changed),
                Err(ReadError::Device(e)) => return Err(Outcome::Device(e)),
            };
            if good > 0 {
                self.keep(lba, good)?;
            }
            if form2 > 0 {
                self.mark(lba + good, form2, State::Bad)?; // not whole, and another try changes nothing
            }
            let bytes_per_s = self.speed.add(good * self.unit as u64);
            let progress = Progress {
                pass,
                lba,
                bytes_per_s,
            };
            if self.sink.progress(progress) == Control::Stop {
                return Err(Outcome::Stopped);
            }
            if good + form2 == 0 {
                return Ok(false);
            }
            lba += good + form2;
        }
        Ok(true)
    }

    /// Adds the sectors in `buf` to the chunk, before or behind it, or starts a new one.
    fn keep(&mut self, lba: u64, count: u64) -> Result<(), SinkError> {
        let have = (self.chunk.len() / self.unit) as u64;
        let touches = lba == self.chunk_lba + have || lba + count == self.chunk_lba;
        if have + count > (CHUNK / self.unit) as u64 || !touches {
            self.flush()?;
        }
        let data = &self.buf[..count as usize * self.unit];
        if self.chunk.is_empty() || lba < self.chunk_lba {
            self.chunk.splice(0..0, data.iter().copied());
            self.chunk_lba = lba;
        } else {
            self.chunk.extend_from_slice(data);
        }
        Ok(())
    }

    fn flush(&mut self) -> Result<(), SinkError> {
        if self.chunk.is_empty() {
            return Ok(());
        }
        let sent = self.sink.good(self.chunk_lba, self.unit, &self.chunk);
        let count = (self.chunk.len() / self.unit) as u64;
        self.chunk.clear(); // also after an error: the run ends, and must not offer the chunk again
        sent?;
        self.map.mark(self.chunk_lba, count, State::Good);
        Ok(())
    }

    fn mark(&mut self, lba: u64, count: u64, s: State) -> Result<(), SinkError> {
        self.sink.mark(&[(lba, count, s)])?;
        self.map.mark(lba, count, s);
        Ok(())
    }
}

/// Bytes per second over the last few seconds, waiting for the sink included.
struct Speed {
    since: Instant,
    bytes: u64,
    last: u64,
}

impl Speed {
    fn new() -> Self {
        Self {
            since: Instant::now(),
            bytes: 0,
            last: 0,
        }
    }

    fn add(&mut self, bytes: u64) -> u64 {
        self.bytes += bytes;
        let elapsed = self.since.elapsed().as_millis() as u64;
        if elapsed >= 3000 {
            *self = Self {
                last: self.bytes * 1000 / elapsed,
                ..Self::new()
            };
        } else if self.last == 0 && elapsed > 0 {
            return self.bytes * 1000 / elapsed; // no full window yet
        }
        self.last
    }
}

#[cfg(test)]
#[allow(clippy::single_range_in_vec_init)] // the bad areas are a list of ranges
mod tests {
    use super::*;
    use crate::drive::fake::FakeDrive;

    /// A server that keeps image and map, and can stop or refuse.
    struct Server {
        image: Vec<u8>,
        films: Vec<u8>,
        /// Every `good` as `(lba, unit, count)`.
        chunks: Vec<(u64, usize, u64)>,
        map: SectorMap,
        stop_at_pass: u8,
        /// Stop after this many more reads.
        stop_after: usize,
        refuse_after: usize,
        passes: Vec<u8>,
    }

    impl Server {
        fn new(sectors: u64) -> Self {
            Self {
                image: vec![0; sectors as usize * SECTOR],
                films: vec![0; sectors as usize * FILM],
                chunks: Vec::new(),
                map: SectorMap::new(sectors),
                stop_at_pass: 9,
                stop_after: usize::MAX,
                refuse_after: usize::MAX,
                passes: Vec::new(),
            }
        }

        fn take(&mut self) -> Result<(), SinkError> {
            let left = self.refuse_after.checked_sub(1);
            self.refuse_after = left.ok_or(SinkError("disk_full".into()))?;
            Ok(())
        }
    }

    impl Sink for Server {
        fn good(&mut self, lba: u64, unit: usize, data: &[u8]) -> Result<(), SinkError> {
            self.take()?;
            let count = (data.len() / unit) as u64;
            assert!(data.len().is_multiple_of(unit) && (1..=4 << 20).contains(&data.len()));
            let to = match unit {
                FILM => &mut self.films,
                _ => &mut self.image,
            };
            let start = lba as usize * unit;
            to[start..start + data.len()].copy_from_slice(data);
            self.chunks.push((lba, unit, count));
            self.map.mark(lba, count, State::Good);
            Ok(())
        }

        fn mark(&mut self, ranges: &[(u64, u64, State)]) -> Result<(), SinkError> {
            self.take()?;
            for &(lba, count, s) in ranges {
                assert!(matches!(s, State::Skipped | State::Bad));
                self.map.mark(lba, count, s);
            }
            Ok(())
        }

        fn progress(&mut self, p: Progress) -> Control {
            self.passes.push(p.pass);
            self.stop_after -= 1;
            if p.pass >= self.stop_at_pass || self.stop_after == 0 {
                Control::Stop
            } else {
                Control::Continue
            }
        }
    }

    fn disc(sectors: u64) -> FakeDrive {
        let data = (0..sectors as usize * SECTOR)
            .map(|i| (i / SECTOR * 31 + i % 251 + 1) as u8)
            .collect();
        FakeDrive {
            data,
            ..Default::default()
        }
    }

    /// Runs and checks what must hold after every run.
    fn run(d: &mut FakeDrive, map: &mut SectorMap, server: &mut Server) -> Outcome {
        let whole = Region {
            range: 0..map.sectors(),
            unit: SECTOR,
        };
        run_in(d, map, &[whole], server)
    }

    fn run_in(
        d: &mut FakeDrive,
        map: &mut SectorMap,
        regions: &[Region],
        server: &mut Server,
    ) -> Outcome {
        let outcome = recover(d, map, regions, server);
        assert_eq!(*map, server.map, "both sides know the same");
        for lba in 0..map.sectors() {
            let good = map.next(lba, State::Good).is_some_and(|r| r.start == lba);
            let unit = regions
                .iter()
                .find(|r| r.range.contains(&lba))
                .unwrap()
                .unit;
            for (of, got, disc) in [
                (SECTOR, &server.image, &d.data),
                (FILM, &server.films, &d.films),
            ] {
                let bytes = lba as usize * of..(lba as usize + 1) * of;
                if good && unit == of {
                    assert!(got[bytes.clone()] == disc[bytes], "{lba}");
                } else {
                    assert!(got[bytes].iter().all(|b| *b == 0), "{lba}");
                }
            }
        }
        for (lba, unit, count) in &server.chunks {
            let inside = |r: &&Region| r.range.start <= *lba && lba + count <= r.range.end;
            let region = regions.iter().find(inside).expect("inside one region");
            assert_eq!(region.unit, *unit);
        }
        outcome
    }

    /// Files to 1000 and from 7000, a film of 5000 sectors between them and a short one behind it.
    fn video_cd() -> (FakeDrive, SectorMap, Server, [Region; 4]) {
        let mut d = disc(8000);
        d.films = (0..8000 * FILM)
            .map(|i| (i / FILM * 17 + i % 253 + 1) as u8 | 1)
            .collect();
        let region = |range, unit| Region { range, unit };
        let regions = [
            region(0..1000, SECTOR),
            region(7000..8000, SECTOR),
            region(1000..6000, FILM),
            region(6000..7000, FILM),
        ];
        (d, SectorMap::new(8000), Server::new(8000), regions)
    }

    #[test]
    fn films_come_after_the_files_in_their_own_size() {
        let (mut d, mut map, mut server, regions) = video_cd();
        let done = run_in(&mut d, &mut map, &regions, &mut server);
        assert_eq!((done, map.count(State::Good)), (Outcome::Done, 8000));
        // whole chunks of reads of 32, and none crosses from one region into the next
        let want = [
            (0, SECTOR, 1000),
            (7000, SECTOR, 1000),
            (1000, FILM, 1792),
            (2792, FILM, 1792),
            (4584, FILM, 1416),
            (6000, FILM, 1000),
        ];
        assert_eq!(server.chunks, want);
        // the files are read as on a disc that has nothing else
        let mut files = disc(1000);
        run(
            &mut files,
            &mut SectorMap::new(1000),
            &mut Server::new(1000),
        );
        assert_eq!(d.reads[..files.reads.len()], files.reads);
        assert!(d.reads.iter().all(|r| r.0 < 1000 || r.0 >= 7000));
        assert!(d.film_reads.iter().all(|r| (1000..7000).contains(&r.0)));
    }

    #[test]
    fn damage_in_a_film_goes_through_the_three_passes() {
        let (mut d, mut map, mut server, regions) = video_cd();
        // over the end of the files, of the film and of the disc
        d.bad = vec![990..1010, 3000..3003, 5990..6010, 7999..8000];
        d.flaky = [(2000, 4), (6500, 2)].into();
        let done = run_in(&mut d, &mut map, &regions, &mut server);
        assert_eq!(done, Outcome::Done);
        let left: Vec<_> = map.ranges().filter(|r| r.2 != State::Good).collect();
        let want = [(990, 20), (3000, 3), (5990, 20), (7999, 1)];
        assert_eq!(left, want.map(|(lba, n)| (lba, n, State::Bad)));
        let tries = |lba| d.film_reads.iter().filter(|r| **r == (lba, 1)).count();
        assert_eq!(tries(3001), TRIES as usize);
        assert!(server.passes.is_sorted(), "each pass ends before the next");
        assert!(!d.slow);
    }

    #[test]
    fn stop_and_resume_in_a_film() {
        let (mut d, mut map, mut server, regions) = video_cd();
        d.bad = vec![998..1003, 1100..1101, 6998..7001];
        d.flaky = [(1200, 3), (6100, 2)].into();
        let mut stops = [0; 4];
        for round in 0.. {
            assert!(round < 1000);
            server.stop_after = 7 + round % 90;
            let known: Vec<_> = map.ranges().filter(|r| r.2 == State::Good).collect();
            d.reads.clear();
            d.film_reads.clear();
            let outcome = run_in(&mut d, &mut map, &regions, &mut server);
            for (lba, count) in d.reads.iter().chain(&d.film_reads) {
                let again = known.iter().any(|g| *lba < g.0 + g.1 && g.0 < lba + count);
                assert!(!again, "read a good sector again");
            }
            if outcome == Outcome::Done {
                break;
            }
            assert_eq!(outcome, Outcome::Stopped);
            stops[usize::from(*server.passes.last().unwrap())] += 1;
        }
        assert!(stops[1..].iter().all(|n| *n > 0), "{stops:?}");
        let left: Vec<_> = map.ranges().filter(|r| r.2 != State::Good).collect();
        let want = [(998, 5), (1100, 1), (6998, 3)];
        assert_eq!(left, want.map(|(lba, n)| (lba, n, State::Bad)));
    }

    #[test]
    fn clean_disc_is_all_good_in_one_pass() {
        let (mut d, mut map, mut server) = (disc(5001), SectorMap::new(5001), Server::new(5001));
        assert_eq!(run(&mut d, &mut map, &mut server), Outcome::Done);
        assert_eq!(map.count(State::Good), 5001);
        assert!(server.passes.iter().all(|p| *p == 1));
        assert_eq!(d.reads.len(), 5001usize.div_ceil(32));
    }

    #[test]
    fn scratch_leaves_only_the_bad_sectors() {
        let (mut d, mut map, mut server) = (disc(5000), SectorMap::new(5000), Server::new(5000));
        d.bad = vec![1000..1010, 4999..5000];
        assert_eq!(run(&mut d, &mut map, &mut server), Outcome::Done);
        let ranges: Vec<_> = map.ranges().filter(|r| r.2 != State::Good).collect();
        assert_eq!(ranges, [(1000, 10, State::Bad), (4999, 1, State::Bad)]);
        assert_eq!(map.count(State::Good), 4989);
        assert!(!d.slow, "full speed again at the end");
    }

    #[test]
    fn form2_is_neither_jumped_over_nor_tried_again() {
        let (mut d, mut map, mut server) = (disc(5000), SectorMap::new(5000), Server::new(5000));
        d.form2 = vec![15..16, 75..76, 78..80, 650..750, 4999..5000];
        assert_eq!(run(&mut d, &mut map, &mut server), Outcome::Done);
        assert!(server.passes.iter().all(|p| *p == 1), "no damage");
        let bad: Vec<_> = map.ranges().filter(|r| r.2 != State::Good).collect();
        let want = [(15, 1), (75, 1), (78, 2), (650, 100), (4999, 1)];
        assert_eq!(bad, want.map(|(lba, n)| (lba, n, State::Bad)), "not whole");
        assert!(d.reads.len() < 5000 / 32 + 12);

        // next to real damage, and tried again by the user
        d.bad = vec![70..72];
        d.reads.clear();
        map = SectorMap::new(5000);
        server = Server::new(5000);
        assert_eq!(run(&mut d, &mut map, &mut server), Outcome::Done);
        assert_eq!(map.count(State::Bad), 107);
        assert_eq!(d.reads.iter().filter(|r| **r == (75, 1)).count(), 1);
        map.retry();
        server.map.retry();
        assert_eq!(run(&mut d, &mut map, &mut server), Outcome::Done);
        assert_eq!(map.count(State::Bad), 107);
    }

    #[test]
    fn large_damage_is_jumped_over_first() {
        let (mut d, mut map, mut server) =
            (disc(40_000), SectorMap::new(40_000), Server::new(40_000));
        d.bad = vec![2000..12_000];
        server.stop_at_pass = 2;
        assert_eq!(run(&mut d, &mut map, &mut server), Outcome::Stopped);
        let failed = d.reads.iter().filter(|r| (1980..12_000).contains(&r.0));
        assert!(failed.count() < 12, "pass 1 leaves damage quickly");
        assert_eq!(map.count(State::Unread), 0);
        assert!(map.count(State::Good) > 20_000);
    }

    #[test]
    fn flaky_sector_is_recovered() {
        let (mut d, mut map, mut server) = (disc(3000), SectorMap::new(3000), Server::new(3000));
        // passes 1 and 2 each use up one failure
        d.flaky = [(70, 2), (1500, 4)].into();
        assert_eq!(run(&mut d, &mut map, &mut server), Outcome::Done);
        assert_eq!(map.count(State::Good), 3000);
    }

    #[test]
    fn stop_and_resume_reads_no_good_sector_twice() {
        let (mut d, mut map, mut server) = (disc(5000), SectorMap::new(5000), Server::new(5000));
        d.bad = vec![100..103];
        server.stop_at_pass = 2;
        assert_eq!(run(&mut d, &mut map, &mut server), Outcome::Stopped);
        let good: Vec<_> = map.ranges().filter(|r| r.2 == State::Good).collect();
        assert!(!good.is_empty() && map.count(State::Skipped) > 0);
        d.reads.clear();
        server.stop_at_pass = 9;
        assert_eq!(run(&mut d, &mut map, &mut server), Outcome::Done);
        for (lba, count) in &d.reads {
            assert!(good.iter().all(|g| lba + count <= g.0 || g.0 + g.1 <= *lba));
        }
        assert_eq!(map.count(State::Bad), 3);
    }

    /// Stopped after every single read of all three passes: `run` checks each time that both sides know the same.
    #[test]
    fn resume_in_the_middle_of_any_pass() {
        let (mut d, mut map, mut server) = (disc(600), SectorMap::new(600), Server::new(600));
        d.bad = vec![100..103, 300..301];
        d.flaky = [(110, 2), (310, 3)].into();
        let mut stopped_in = [0; 4];
        let mut good = 0;
        for _ in 0..1000 {
            // a pass starts over on resume, so give it one more read each time
            server.stop_after = 1 + stopped_in.iter().sum::<usize>() % 40;
            d.reads.clear();
            let known: Vec<_> = map.ranges().filter(|r| r.2 == State::Good).collect();
            let outcome = run(&mut d, &mut map, &mut server);
            for (lba, count) in &d.reads {
                let again = known.iter().any(|g| *lba < g.0 + g.1 && g.0 < lba + count);
                assert!(!again, "read a good sector again");
            }
            assert!(map.count(State::Good) >= good, "good stays good");
            good = map.count(State::Good);
            if outcome == Outcome::Done {
                break;
            }
            assert_eq!(outcome, Outcome::Stopped);
            stopped_in[usize::from(*server.passes.last().unwrap())] += 1;
        }
        assert!(stopped_in[1] > 0 && stopped_in[2] > 0 && stopped_in[3] > 0);
        let bad: Vec<_> = map.ranges().filter(|r| r.2 != State::Good).collect();
        assert_eq!(bad, [(100, 3, State::Bad), (300, 1, State::Bad)]);
    }

    #[test]
    fn stop_hands_over_what_pass_3_has_read() {
        let (mut d, mut map, mut server) = (disc(64), SectorMap::new(64), Server::new(64));
        d.bad = vec![32..33];
        // pass 1: 2 reads, pass 2: 2 (the second block fails first), pass 3: from sector 47 down
        server.stop_after = 2 + 2 + 5;
        assert_eq!(run(&mut d, &mut map, &mut server), Outcome::Stopped);
        assert_eq!(server.map.next(0, State::Skipped), Some(33 - 1..43));
    }

    #[test]
    fn stop_ends_after_one_read_and_keeps_it() {
        let (mut d, mut map, mut server) = (disc(500), SectorMap::new(500), Server::new(500));
        server.stop_at_pass = 1;
        assert_eq!(run(&mut d, &mut map, &mut server), Outcome::Stopped);
        assert_eq!(d.reads, [(0, 32)]);
        assert_eq!(map.count(State::Good), 32);
    }

    #[test]
    fn retry_on_another_drive_fills_in() {
        let (mut d, mut map, mut server) = (disc(3000), SectorMap::new(3000), Server::new(3000));
        d.bad = vec![500..520];
        assert_eq!(run(&mut d, &mut map, &mut server), Outcome::Done);
        let mut other = disc(3000);
        other.bad = vec![0..100, 515..517];
        map.retry();
        server.map.retry();
        assert_eq!(run(&mut other, &mut map, &mut server), Outcome::Done);
        assert_eq!(map.count(State::Bad), 2);
        assert_eq!(map.count(State::Good), 2998);
    }

    #[test]
    fn eject_marks_nothing_bad() {
        let (mut d, mut map, mut server) = (disc(9000), SectorMap::new(9000), Server::new(9000));
        d.eject_at = Some(5000);
        assert_eq!(run(&mut d, &mut map, &mut server), Outcome::NoMedium);
        assert_eq!((map.count(State::Bad), map.count(State::Skipped)), (0, 0));
        assert_eq!(
            map.count(State::Good),
            5000 / 32 * 32,
            "what was read counts"
        );
    }

    #[test]
    fn refused_data_is_not_good() {
        let (mut d, mut map, mut server) = (disc(9000), SectorMap::new(9000), Server::new(9000));
        server.refuse_after = 2;
        let full = Outcome::Sink(SinkError("disk_full".into()));
        assert_eq!(run(&mut d, &mut map, &mut server), full);
        assert_eq!(map.count(State::Good), 4096);
        assert_eq!(map.count(State::Unread), 9000 - 4096);
    }
}
