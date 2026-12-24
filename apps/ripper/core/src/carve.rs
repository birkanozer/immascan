//! Photos that no directory names any more: JPEGs found by their own structure in the sectors that no
//! listed file has. JPEG only: other formats have no end mark, or a small picture comes first.
use std::ops::Range;

use crate::SECTOR;
use crate::index::{Disc, Entry, LIMIT_REACHED, Node};

const BLOCK: u64 = SECTOR as u64;
/// Sectors of one file, 64 MiB.
const MAX_FILE: u64 = (64 << 20) / BLOCK;
pub(crate) const MAX_FILES: u64 = 10_000;
/// Shorter sides are thumbnails and web graphics.
const MIN_SIDE: u16 = 200;
/// Sectors carved at most, as many as the server takes for a disc. The bitmap then has 1 MiB.
const MAX_SECTORS: u64 = 1 << 23;
/// Ranges held back, 1 MiB.
const MAX_PENDING: usize = 65_536;

/// The sectors of the listed files. Bounded, however many pieces they have.
pub(crate) struct Claimed {
    sectors: u64,
    bits: Vec<u64>,
    /// Not in `bits` yet. Files may overlap: merged first, a whole batch costs one pass over the disc.
    pending: Vec<Range<u64>>,
}

impl Claimed {
    pub fn new(sectors: u64) -> Self {
        let sectors = sectors.min(MAX_SECTORS);
        Self {
            sectors,
            bits: vec![0; sectors.div_ceil(64) as usize],
            pending: Vec::new(),
        }
    }

    pub fn add(&mut self, entry: &Entry) {
        for &(at, len) in &entry.extents {
            let Some(at) = at else { continue };
            if self.pending.len() == MAX_PENDING {
                self.settle();
            }
            let end = at.saturating_add(len).div_ceil(BLOCK);
            self.pending.push(at / BLOCK..end.min(self.sectors));
        }
    }

    fn settle(&mut self) {
        self.pending.sort_unstable_by_key(|r| r.start);
        let mut done = 0;
        for r in self.pending.drain(..) {
            for lba in r.start.max(done)..r.end {
                self.bits[(lba / 64) as usize] |= 1 << (lba % 64);
            }
            done = done.max(r.end);
        }
    }

    /// Only right after `settle`.
    fn has(&self, lba: u64) -> bool {
        self.bits[(lba / 64) as usize] >> (lba % 64) & 1 == 1
    }
}

/// Lists up to `room` files under `found/`, named by their first sector, so that a later run gives the same
/// file the same name. One pass over the disc: nothing is read twice, whatever a candidate turns out to be.
pub(crate) fn carve(disc: &mut Disc, mut claimed: Claimed, room: u64, out: &mut dyn FnMut(Entry)) {
    claimed.settle();
    if disc.sectors > claimed.sectors {
        disc.warnings.insert(LIMIT_REACHED);
    }
    let mut left = room.min(MAX_FILES);
    // false when the list is full; `end` is a byte of the image
    let mut keep = |disc: &mut Disc, jpeg: Option<Jpeg>, end: u64, whole: bool| {
        let Some(jpeg) = jpeg.filter(Jpeg::is_photo) else {
            return true;
        };
        if left == 0 {
            disc.warnings.insert(LIMIT_REACHED);
            return false;
        }
        left -= 1;
        out(entry(disc, jpeg.start, end, whole));
        true
    };
    let mut at = 0;
    for track in disc.tracks.clone() {
        let end = track.end.min(claimed.sectors);
        at = at.max(track.start);
        let mut open: Option<Jpeg> = None;
        while at < end {
            let lba = at;
            at += 1;
            let is_claimed = claimed.has(lba);
            if (is_claimed || open.as_ref().is_some_and(|j| lba - j.start == MAX_FILE))
                && !keep(disc, open.take(), lba * BLOCK, false)
            {
                return;
            }
            if is_claimed {
                continue;
            }
            if !disc.is_good(lba) {
                if let Some(jpeg) = &mut open {
                    jpeg.lost_sector();
                }
                continue;
            }
            let Some(data) = disc.sector(lba) else {
                // out of budget, or an error of the image file
                disc.warnings.insert(LIMIT_REACHED);
                return;
            };
            if data.starts_with(&[0xff, 0xd8, 0xff])
                && !open.as_ref().is_some_and(Jpeg::in_header_segment)
            {
                if !keep(disc, open.take(), lba * BLOCK, false) {
                    return;
                }
                open = Some(Jpeg::new(lba));
            }
            let Some(jpeg) = &mut open else { continue };
            match jpeg.feed(&data) {
                Step::More => (),
                Step::Broken => open = None,
                Step::End(n) => {
                    if !keep(disc, open.take(), lba * BLOCK + n as u64, true) {
                        return;
                    }
                }
            }
        }
        if !keep(disc, open, at * BLOCK, false) {
            return;
        }
    }
}

fn entry(disc: &mut Disc, start: u64, end: u64, whole: bool) -> Entry {
    let size = end - start * BLOCK;
    let mut node = Node::new(disc, start, size);
    node.add(disc, Some(start * BLOCK), size);
    let mut entry = node.into_entry(format!("found/found_{start:07}.jpg"));
    entry.carved = true;
    if !whole {
        // the end mark is missing, so the file must not look complete
        let mark = size - 2;
        match entry.bad.last_mut() {
            Some((at, len)) if *at + *len >= mark => *len = size - *at,
            _ => entry.bad.push((mark, 2)),
        }
    }
    entry
}

/// A JPEG read from front to back, in pieces of any length.
struct Jpeg {
    start: u64,
    state: State,
    /// Behind the header: anything between two markers is picture data.
    scanning: bool,
    /// Part of the header is lost, and with it maybe the length of the segment that has the thumbnail: a
    /// JPEG in what follows can be that one, until the picture data of the photo begins.
    unsure: bool,
    /// In that thumbnail.
    thumbnail: bool,
    /// Height and width.
    sides: Option<[u16; 2]>,
}

enum State {
    /// At a marker, or in picture data.
    Marker,
    /// Behind its `ff`.
    Code,
    /// The first `n` bytes behind the marker: length, and in a frame header precision, height and width.
    Head { code: u8, head: [u8; 7], n: usize },
    /// Bytes left of the segment, or of the start mark.
    Skip(usize),
}

enum Step {
    More,
    /// The file ends behind so many bytes of the piece.
    End(usize),
    /// Not a JPEG.
    Broken,
}

impl Jpeg {
    fn new(start: u64) -> Self {
        Self {
            start,
            state: State::Skip(2),
            scanning: false,
            unsure: false,
            thumbnail: false,
            sides: None,
        }
    }

    fn is_photo(&self) -> bool {
        self.scanning && self.sides.is_some_and(|s| s.iter().all(|&s| s >= MIN_SIDE))
    }

    /// A JPEG in there is the thumbnail.
    // shortcut: a photo right behind a header that breaks off within 64 KiB is taken for one and lost,
    // read again from there when real discs show it
    fn in_header_segment(&self) -> bool {
        !self.scanning && matches!(self.state, State::Skip(_))
    }

    /// Goes on behind a sector that cannot be read.
    fn lost_sector(&mut self) {
        match &mut self.state {
            State::Skip(left) if *left > SECTOR => *left -= SECTOR,
            // a marker may be lost: look for the next one
            _ => {
                self.state = State::Marker;
                self.unsure |= !self.scanning;
                self.scanning = true;
                if self.unsure {
                    // the end of the thumbnail may be lost as well
                    self.thumbnail = false;
                    self.forget_small();
                }
            }
        }
    }

    /// Sides that no photo has are those of a thumbnail whose start is lost.
    fn forget_small(&mut self) {
        if !self.is_photo() {
            self.sides = None;
        }
    }

    fn feed(&mut self, data: &[u8]) -> Step {
        let mut i = 0;
        while let Some(&b) = data.get(i) {
            i += 1;
            match &mut self.state {
                State::Marker if b == 0xff => self.state = State::Code,
                State::Marker if self.scanning => {
                    let next = data[i..].iter().position(|&b| b == 0xff);
                    i = next.map_or(data.len(), |n| i + n);
                }
                State::Marker => return Step::Broken,
                State::Code => match b {
                    0xff => (), // fill byte
                    0xd8 if self.unsure => {
                        self.thumbnail = true;
                        self.state = State::Marker;
                    }
                    0xd9 if self.unsure && (self.thumbnail || !self.is_photo()) => {
                        self.thumbnail = false;
                        self.forget_small();
                        self.state = State::Marker;
                    }
                    0xd9 if self.scanning => return Step::End(i),
                    0xc0..=0xcf | 0xda..=0xfe => {
                        let head = [0; 7];
                        self.state = State::Head {
                            code: b,
                            head,
                            n: 0,
                        };
                    }
                    // a stuffed `ff`, a restart mark, or damage
                    _ if self.scanning => self.state = State::Marker,
                    _ => return Step::Broken,
                },
                State::Head { code, head, n } => {
                    head[*n] = b;
                    *n += 1;
                    let is_frame =
                        matches!(*code, 0xc0..=0xcf) && !matches!(*code, 0xc4 | 0xc8 | 0xcc);
                    let want = if is_frame { 7 } else { 2 };
                    if *n < want {
                        continue;
                    }
                    let [a, b, _, sides @ ..] = *head;
                    let len = usize::from(u16::from_be_bytes([a, b]));
                    if len < want {
                        if !self.scanning {
                            return Step::Broken;
                        }
                        self.state = State::Marker;
                        continue;
                    }
                    if is_frame && self.sides.is_none() && !self.thumbnail {
                        let [h1, h2, w1, w2] = sides;
                        self.sides = Some([[h1, h2], [w1, w2]].map(u16::from_be_bytes));
                    }
                    let is_scan = *code == 0xda;
                    self.state = match len - want {
                        0 => State::Marker,
                        left => State::Skip(left),
                    };
                    self.scanning |= is_scan;
                    if is_scan && !self.thumbnail && self.is_photo() {
                        self.unsure = false;
                    }
                }
                State::Skip(left) => {
                    let n = (*left).min(data.len() - (i - 1));
                    i += n - 1;
                    *left -= n;
                    if *left == 0 {
                        self.state = State::Marker;
                    }
                }
            }
        }
        Step::More
    }
}
