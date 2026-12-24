//! Reading, recovering and indexing CDs and DVDs. No network and no knowledge of the server.
mod carve;
pub mod drive;
mod film;
pub mod index;
pub mod info;
pub mod iso9660;
pub mod map;
pub mod recover;
pub mod udf;

/// Data sectors of CDs and DVDs, as the image stores them.
pub const SECTOR: usize = 2048;
