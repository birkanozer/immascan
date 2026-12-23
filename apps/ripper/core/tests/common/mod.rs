//! Writes small UDF images with the partition kinds no Linux tool can fill: a virtual allocation table
//! (1.50 and 2.01, as packet-written CD-R and DVD-R) and a metadata partition (2.50). `udf/cross-check.sh`
//! lets the Linux kernel read them: alone they would only prove that writer and reader share a mistake.

pub const SECTOR: usize = 2048;
/// First sector of the partition.
pub const START: u32 = 272;
const CHARSET: &[u8] = b"\0OSTA Compressed Unicode";

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Kind {
    Vat150,
    Vat201,
    Metadata250,
}

fn crc(b: &[u8]) -> u16 {
    b.iter().fold(0, |c, &x| {
        (0..8).fold(c ^ u16::from(x) << 8, |c, _| {
            if c & 0x8000 != 0 {
                c << 1 ^ 0x1021
            } else {
                c << 1
            }
        })
    })
}

/// Makes checksum and CRC of the descriptor at the start of `b` right.
pub fn seal(b: &mut [u8]) {
    let len = usize::from(u16::from_le_bytes([b[10], b[11]]));
    if let Some(body) = b.get(16..16 + len) {
        let crc = crc(body);
        put(b, 8, &crc.to_le_bytes());
    }
    b[4] = 0;
    b[4] = b[..16].iter().fold(0, |sum, x| sum.wrapping_add(*x));
}

/// Whether `seal` would change nothing and there is a descriptor at all.
pub fn is_sealed(b: &[u8]) -> bool {
    let mut copy = b.to_vec();
    b.len() >= 16 && b[..2] != [0, 0] && {
        seal(&mut copy);
        copy == b
    }
}

pub fn put(b: &mut [u8], at: usize, value: &[u8]) {
    b[at..at + value.len()].copy_from_slice(value);
}

fn long_ad(len: u32, partition: u16, block: u32) -> Vec<u8> {
    let mut b = [len.to_le_bytes(), block.to_le_bytes()].concat();
    b.extend(partition.to_le_bytes());
    b.extend([0; 6]);
    b
}

/// OSTA compressed Unicode, with 8 bits per character where possible.
fn cs0(name: &str) -> Vec<u8> {
    if name.chars().all(|c| u32::from(c) < 256) {
        [8].into_iter()
            .chain(name.chars().map(|c| c as u8))
            .collect()
    } else {
        let units = name.encode_utf16().flat_map(u16::to_be_bytes);
        [16].into_iter().chain(units).collect()
    }
}

/// What every entry gets as its time: 2006-07-01 15:30:05 at UTC+3.
pub const MTIME: &str = "2006-07-01T12:30:05Z";
fn time() -> [u8; 12] {
    let mut t = [0; 12];
    put(&mut t, 0, &(1u16 << 12 | 180).to_le_bytes());
    put(&mut t, 2, &2006u16.to_le_bytes());
    put(&mut t, 4, &[7, 1, 15, 30, 5]);
    t
}

enum Data {
    Embedded(Vec<u8>),
    Short(Vec<u8>),
    Long(Vec<u8>),
}

/// A piece of a file.
pub enum Piece<'a> {
    Data(&'a [u8]),
    Hole(u32),
    /// Length, partition, block: wherever a test wants it.
    At(u32, u16, u32),
}

pub struct Writer {
    kind: Kind,
    img: Vec<u8>,
    /// Virtual block -> block.
    pub vat: Vec<u32>,
    /// Blocks used in the metadata partition.
    meta: u32,
    unique: u64,
}

/// The metadata file is in two pieces (block, count); its mirror is in one.
pub const PIECES: [(u32, u32); 2] = [(40, 24), (100, 60)];
pub const MIRROR: u32 = 200;

impl Writer {
    pub fn new(kind: Kind) -> Self {
        let blocks = if kind == Kind::Metadata250 { 300 } else { 0 };
        Self {
            kind,
            img: vec![0; (START as usize + blocks) * SECTOR],
            vat: Vec::new(),
            meta: 0,
            unique: 16,
        }
    }

    fn revision(&self) -> [u8; 2] {
        match self.kind {
            Kind::Vat150 => [0x50, 1],
            Kind::Vat201 => [1, 2],
            Kind::Metadata250 => [0x50, 2],
        }
    }

    /// `b` starts with room for the tag.
    fn tagged(&self, id: u16, location: u32, mut b: Vec<u8>) -> Vec<u8> {
        put(&mut b, 0, &id.to_le_bytes());
        b[2] = if self.kind == Kind::Vat150 { 2 } else { 3 };
        let len = (b.len() - 16) as u16;
        put(&mut b, 10, &len.to_le_bytes());
        put(&mut b, 12, &location.to_le_bytes());
        seal(&mut b);
        b
    }

    fn write(&mut self, sector: u32, b: &[u8]) {
        let at = sector as usize * SECTOR;
        let end = at + b.len().next_multiple_of(SECTOR);
        if self.img.len() < end {
            self.img.resize(end, 0);
        }
        put(&mut self.img, at, b);
    }

    /// The block `data` will use next: always one after a gap, so that nothing merges by chance.
    fn next_free(&self) -> u32 {
        (self.img.len() / SECTOR) as u32 + 1 - START
    }

    fn data(&mut self, b: &[u8]) -> u32 {
        let block = self.next_free();
        self.write(START + block, b);
        block
    }

    fn new_blocks(&mut self, n: u32) -> u32 {
        if self.kind == Kind::Metadata250 {
            self.meta += n;
            self.meta - n
        } else {
            self.vat.resize(self.vat.len() + n as usize, u32::MAX);
            self.vat.len() as u32 - n
        }
    }

    /// Writes a block of the virtual or metadata partition; a second time replaces it.
    fn put_block(&mut self, block: u32, b: &[u8]) {
        if self.kind == Kind::Metadata250 {
            let [first, second] = PIECES;
            let main = if block < first.1 {
                first.0 + block
            } else {
                assert!(block < first.1 + second.1);
                second.0 + block - first.1
            };
            self.write(START + main, b);
            self.write(START + MIRROR + block, b);
        } else {
            self.vat[block as usize] = self.data(b);
        }
    }

    fn entry(&mut self, location: u32, file_type: u8, size: u64, data: Data) -> Vec<u8> {
        let (flags, ads) = match data {
            Data::Short(b) => (0u16, b),
            Data::Long(b) => (1, b),
            Data::Embedded(b) => (3, b),
        };
        let extended = self.kind != Kind::Vat150;
        let mut b = vec![0; if extended { 216 } else { 176 }];
        put(&mut b, 20, &4u16.to_le_bytes());
        put(&mut b, 24, &1u16.to_le_bytes());
        b[27] = file_type;
        put(&mut b, 34, &flags.to_le_bytes());
        put(&mut b, 44, &0x14a5u32.to_le_bytes());
        put(&mut b, 48, &1u16.to_le_bytes());
        put(&mut b, 56, &size.to_le_bytes());
        let (times, id, unique, len): (&[usize], _, _, _) = if extended {
            put(&mut b, 64, &size.to_le_bytes());
            (&[80, 92, 104, 116], 168, 200, 212)
        } else {
            (&[72, 84, 96], 128, 160, 172)
        };
        for &at in times {
            put(&mut b, at, &time());
        }
        put(&mut b, id + 1, b"*ImmaScan test");
        self.unique += 1;
        put(&mut b, unique, &self.unique.to_le_bytes());
        put(&mut b, len, &(ads.len() as u32).to_le_bytes());
        b.extend(ads);
        self.tagged(if extended { 266 } else { 261 }, location, b)
    }

    /// Returns the block of the file's entry.
    pub fn file(&mut self, pieces: &[Piece]) -> u32 {
        let len = |p: &Piece| match p {
            Piece::Data(b) => b.len() as u64,
            Piece::Hole(n) | Piece::At(n, ..) => (*n).into(),
        };
        let size = pieces.iter().map(len).sum();
        let block = self.new_blocks(1);
        let data = match pieces {
            [] => Data::Embedded(Vec::new()),
            [Piece::Data(b)] if b.len() < 1000 => Data::Embedded(b.to_vec()),
            _ => {
                let mut ads: Vec<Vec<u8>> = Vec::new();
                for piece in pieces {
                    ads.push(match *piece {
                        Piece::Data(b) => long_ad(b.len() as u32, 0, self.data(b)),
                        Piece::Hole(n) => long_ad(n | 2 << 30, 0, 0),
                        Piece::At(n, partition, block) => long_ad(n, partition, block),
                    });
                }
                // the first and what fits go into the entry, the rest into continuations, last one first
                let mut rest = if ads.len() > 2 {
                    ads.split_off(1)
                } else {
                    Vec::new()
                };
                let mut link = Vec::new();
                while !rest.is_empty() {
                    let mut part = rest.split_off(rest.len().saturating_sub(120)).concat();
                    part.extend(link);
                    let more = self.new_blocks(1);
                    let mut head = vec![0; 24];
                    put(&mut head, 20, &(part.len() as u32).to_le_bytes());
                    let head = self.tagged(258, more, head);
                    self.put_block(more, &[head, part].concat());
                    link = long_ad(SECTOR as u32 | 3 << 30, 1, more);
                }
                ads.push(link);
                Data::Long(ads.concat())
            }
        };
        let entry = self.entry(block, 5, size, data);
        self.put_block(block, &entry);
        block
    }

    /// The write-once strategy (4096) on a VAT image: the block behind the entry `old` leads to `new`.
    /// `old` must be the block used last.
    pub fn replace(&mut self, old: u32, new: u32) {
        let at = (START + self.vat[old as usize]) as usize * SECTOR;
        put(&mut self.img, at + 20, &4096u16.to_le_bytes());
        seal(&mut self.img[at..at + SECTOR]);
        let behind = self.new_blocks(1);
        assert_eq!(behind, old + 1);
        let mut b = vec![0; 52];
        put(&mut b, 36, &long_ad(SECTOR as u32, 1, new));
        let b = self.tagged(259, behind, b);
        self.put_block(behind, &b);
    }

    /// A directory of `(name, flags, block of the entry)`; `at`: write this one again. Returns its block.
    pub fn dir(
        &mut self,
        at: Option<u32>,
        parent: Option<u32>,
        entries: &[(&str, u8, u32)],
    ) -> u32 {
        let block = at.unwrap_or_else(|| self.new_blocks(1));
        let parent = ("", 0x0a, parent.unwrap_or(block));
        let entries: Vec<_> = [parent].iter().chain(entries).copied().collect();
        let id = |name: &str| {
            if name.is_empty() {
                Vec::new()
            } else {
                cs0(name)
            }
        };
        let len = |name: &str| (38 + id(name).len()).next_multiple_of(4);
        let size: usize = entries.iter().map(|e| len(e.0)).sum();
        // where the directory's own bytes will be
        let first = match self.kind {
            _ if size < 1500 => block,
            Kind::Metadata250 => self.new_blocks(size.div_ceil(SECTOR) as u32),
            _ => self.next_free(),
        };
        let mut bytes = Vec::new();
        for (name, flags, icb) in entries {
            let id = id(name);
            let mut b = vec![0; 38];
            put(&mut b, 16, &1u16.to_le_bytes());
            b[18] = flags;
            b[19] = id.len() as u8;
            put(&mut b, 20, &long_ad(SECTOR as u32, 1, icb));
            b.extend(id);
            b.resize(len(name), 0);
            let inside = if first == block {
                0
            } else {
                bytes.len() / SECTOR
            };
            bytes.extend(self.tagged(257, first + inside as u32, b));
        }
        let data = if first == block {
            Data::Embedded(bytes)
        } else if self.kind == Kind::Metadata250 {
            for (i, b) in bytes.chunks(SECTOR).enumerate() {
                self.put_block(first + i as u32, b);
            }
            Data::Short([(size as u32).to_le_bytes(), first.to_le_bytes()].concat())
        } else {
            assert_eq!(self.data(&bytes), first);
            Data::Long(long_ad(size as u32, 0, first))
        };
        let entry = self.entry(block, 4, size as u64, data);
        self.put_block(block, &entry);
        block
    }

    fn identifier(&self, id: &str) -> [u8; 32] {
        let mut b = [0; 32];
        put(&mut b, 1, id.as_bytes());
        put(&mut b, 24, &self.revision());
        b
    }

    /// Puts the volume structures around what was written so far.
    pub fn finish(mut self, root: u32) -> Vec<u8> {
        let file_set = self.new_blocks(1);
        let mut b = vec![0; 512];
        put(&mut b, 16, &time());
        put(&mut b, 28, &[3, 0, 3, 0]);
        put(&mut b, 32, &[1, 0, 0, 0, 1, 0, 0, 0]);
        put(&mut b, 48, CHARSET);
        put(&mut b, 240, CHARSET);
        put(&mut b, 400, &long_ad(SECTOR as u32, 1, root));
        put(&mut b, 416, &self.identifier("*OSTA UDF Compliant"));
        let b = self.tagged(256, file_set, b);
        self.put_block(file_set, &b);

        let mut map = vec![0; 64];
        put(&mut map, 0, &[2, 64]);
        put(&mut map, 36, &[1, 0, 7, 0]);
        if self.kind == Kind::Metadata250 {
            put(&mut map, 4, &self.identifier("*UDF Metadata Partition"));
            let short = |len: u32, at: u32| {
                [(len * SECTOR as u32).to_le_bytes(), at.to_le_bytes()].concat()
            };
            let used = PIECES[0].1 + PIECES[1].1;
            let main = PIECES.map(|(at, len)| short(len, at)).concat();
            for (block, file_type, ads) in [(30, 250, main), (31, 251, short(used, MIRROR))] {
                let size = u64::from(used) * SECTOR as u64;
                let entry = self.entry(block, file_type, size, Data::Short(ads));
                self.write(START + block, &entry);
            }
            for (at, value) in [(40, 30), (44, 31), (48, u32::MAX), (52, 32)] {
                put(&mut map, at, &u32::to_le_bytes(value));
            }
            put(&mut map, 56, &[1, 0, 1]);
        } else {
            put(&mut map, 4, &self.identifier("*UDF Virtual Partition"));
        }
        self.end();
        let last = (self.img.len() / SECTOR) as u32 - 1;

        let standard = if self.kind == Kind::Vat150 {
            b"NSR02"
        } else {
            b"NSR03"
        };
        for (sector, name) in [(16, b"BEA01"), (17, standard), (18, b"TEA01")] {
            self.write(sector, &[&[0], &name[..], &[1]].concat());
        }
        for at in [32, 64] {
            self.sequence(at, last + 1 - START, &map, file_set);
        }
        let mut b = vec![0; 512];
        for (at, sequence) in [(16, 32u32), (24, 64)] {
            put(&mut b, at, &(16 * SECTOR as u32).to_le_bytes());
            put(&mut b, at + 4, &sequence.to_le_bytes());
        }
        let anchors: &[u32] = if self.kind == Kind::Metadata250 {
            &[256, last]
        } else {
            &[256]
        };
        for &at in anchors {
            let b = self.tagged(2, at, b.clone());
            self.write(at, &b);
        }
        self.img
    }

    /// Writes a VAT of what there is now, as when a disc is taken out; more may follow.
    pub fn close(&mut self) {
        self.end();
    }

    /// The last sector: the entry of the VAT, or room for the second anchor.
    fn end(&mut self) {
        let entries: Vec<u8> = self.vat.iter().flat_map(|e| e.to_le_bytes()).collect();
        let (file_type, table) = match self.kind {
            Kind::Metadata250 => {
                self.data(&[0; SECTOR]);
                return;
            }
            Kind::Vat150 => {
                let id = self.identifier("*UDF Virtual Alloc Tbl");
                (0, [&entries[..], &id, &[0xff; 4]].concat())
            }
            Kind::Vat201 => {
                let mut head = vec![0; 152];
                put(&mut head, 0, &152u16.to_le_bytes());
                put(&mut head, 132, &[0xff; 4]);
                put(&mut head, 144, &[1, 2, 1, 2, 1, 2]);
                (248, [head, entries].concat())
            }
        };
        let at = self.data(&table);
        let block = (self.img.len() / SECTOR) as u32 - START;
        let size = table.len() as u32;
        let ads = [size.to_le_bytes(), at.to_le_bytes()].concat();
        let entry = self.entry(block, file_type, size.into(), Data::Short(ads));
        self.write(START + block, &entry);
    }

    fn sequence(&mut self, at: u32, blocks: u32, map: &[u8], file_set: u32) {
        let dstring = |b: &mut [u8], text: &str| {
            let id = cs0(text);
            put(b, 0, &id);
            b[b.len() - 1] = id.len() as u8;
        };
        let mut volume = vec![0; 512];
        dstring(&mut volume[24..56], "TEST");
        put(
            &mut volume,
            56,
            &[1, 0, 1, 0, 2, 0, 2, 0, 1, 0, 0, 0, 1, 0, 0, 0],
        );
        dstring(&mut volume[72..200], "0123456789ABCDEFTEST");
        put(&mut volume, 200, CHARSET);
        put(&mut volume, 264, CHARSET);
        put(&mut volume, 376, &time());
        put(&mut volume, 388, &self.identifier("*ImmaScan test"));

        let mut partition = vec![0; 512]; // number 7
        put(&mut partition, 20, &[1, 0, 7, 0]);
        let standard = if self.kind == Kind::Vat150 {
            b"+NSR02"
        } else {
            b"+NSR03"
        };
        put(&mut partition, 25, standard);
        partition[184] = if self.kind == Kind::Metadata250 { 1 } else { 2 };
        put(&mut partition, 188, &START.to_le_bytes());
        put(&mut partition, 192, &blocks.to_le_bytes());

        let mut logical = vec![0; 440]; // the plain partition and the special one, both number 7
        put(&mut logical, 20, CHARSET);
        dstring(&mut logical[84..212], "TEST");
        put(&mut logical, 212, &(SECTOR as u32).to_le_bytes());
        put(&mut logical, 216, &self.identifier("*OSTA UDF Compliant"));
        put(&mut logical, 248, &long_ad(SECTOR as u32, 1, file_set));
        put(&mut logical, 264, &70u32.to_le_bytes());
        put(&mut logical, 268, &2u32.to_le_bytes());
        put(&mut logical, 432, &(2 * SECTOR as u32).to_le_bytes());
        put(&mut logical, 436, &96u32.to_le_bytes());
        logical.extend([1, 6, 1, 0, 7, 0]);
        logical.extend(map);

        let unallocated = vec![0; 24];
        let all = [
            (1, volume),
            (5, partition),
            (6, logical),
            (7, unallocated),
            (8, vec![0; 512]),
        ];
        for (at, (id, mut b)) in (at..).zip(all) {
            put(&mut b, 16, &at.to_le_bytes());
            let b = self.tagged(id, at, b);
            self.write(at, &b);
        }

        let mut b = vec![0; 80 + 2 * 8 + 46]; // integrity: closed
        put(&mut b, 16, &time());
        put(&mut b, 28, &1u32.to_le_bytes());
        put(&mut b, 40, &(self.unique + 1).to_le_bytes());
        put(&mut b, 72, &2u32.to_le_bytes());
        put(&mut b, 76, &46u32.to_le_bytes());
        put(&mut b, 88, &blocks.to_le_bytes());
        put(&mut b, 92, &blocks.to_le_bytes());
        put(&mut b, 96, &self.identifier("*ImmaScan test"));
        for at in [136, 138, 140] {
            put(&mut b, at, &self.revision());
        }
        let b = self.tagged(9, 96, b);
        self.write(96, &b);
        let b = self.tagged(8, 97, vec![0; 512]);
        self.write(97, &b);
    }
}
