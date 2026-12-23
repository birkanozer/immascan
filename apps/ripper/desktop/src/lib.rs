//! What the disc reader's window and tray icon show, and what they can ask of the program behind them. Knows nothing of HTTP
//! or discs.
use ripper_core::drive::DriveState;

/// How this computer stands with ImmaScan.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Link {
    Unpaired,
    Connecting,
    Connected,
    /// The server does not answer.
    Away,
    /// The server refuses this computer; why.
    Refused(String),
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DriveLine {
    pub model: String,
    pub state: DriveState,
    /// While it reads.
    pub percent: Option<u8>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Status {
    pub link: Link,
    pub paused: bool,
    pub drives: Vec<DriveLine>,
    /// The last read left bad sectors; until the disc leaves or a new read starts.
    pub damaged: bool,
}

/// Something to tell the user once.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Notice {
    /// The name this computer got in ImmaScan.
    Connected(String),
    ReadEnded {
        label: Option<String>,
        bad_sectors: u64,
    },
    DiscTakenOut,
}

/// The program behind the window, which asks `status` once a second. No text from here may hold the key.
pub trait App: Send + Sync + 'static {
    fn status(&self) -> Status;
    /// Each one is given out once.
    fn notices(&self) -> Vec<Notice>;
    /// Returns the name this computer got, or why not. Blocks, so never on the window's thread.
    fn pair(&self, address: &str, code: &str) -> Result<String, String>;
    fn unpair(&self) -> Result<(), String>;
    fn pause(&self, on: bool);
    /// Address of the Disc page.
    fn page(&self) -> Option<String>;
}
