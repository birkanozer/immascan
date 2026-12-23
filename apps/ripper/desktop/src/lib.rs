//! What the disc reader's window and tray icon show, and what they can ask of the program behind them. Knows nothing of HTTP
//! or discs.
use ripper_core::drive::DriveState;

pub mod icon;
pub mod text;
#[cfg(windows)]
mod windows;

pub use text::Lang;
#[cfg(windows)]
pub use windows::{attach_console, awake, only_one, run, show_running};

/// How this computer stands with ImmaScan.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Link {
    Unpaired,
    Connecting,
    Connected,
    /// The server does not answer.
    Away,
    /// The server refuses this computer; its code, see `text::reason`.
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
    /// Returns the name this computer got, or why not, as a code or a text for `text::reason`. Blocks, so never on the
    /// window's thread.
    fn pair(&self, address: &str, code: &str) -> Result<String, String>;
    fn unpair(&self) -> Result<(), String>;
    fn pause(&self, on: bool);
    /// Address of the Disc page.
    fn page(&self, lang: Lang) -> Option<String>;
}

/// Address and code from the command that ImmaScan shows, `immascan-ripper pair ADDRESS CODE`.
pub fn parse_pairing(command: &str) -> Option<(String, String)> {
    let mut words = command.split_whitespace();
    // a path in front of the program or `.exe` behind it is fine
    words.find(|w| w.contains("immascan-ripper"))?;
    if words.next()? != "pair" {
        return None;
    }
    let mut rest = Vec::new();
    while let Some(word) = words.next() {
        match word {
            "--ca-cert" => drop(words.next()), // only the command line can use it
            _ => rest.push(word.to_owned()),
        }
    }
    <[String; 2]>::try_from(rest).ok().map(Into::into)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pasted_command_fills_both_fields() {
        let both = Some(("http://server:8470".into(), "ABCD2345".into()));
        for command in [
            "immascan-ripper pair http://server:8470 ABCD2345",
            "  ./immascan-ripper.exe  pair http://server:8470 ABCD2345\r\n",
            "immascan-ripper pair http://server:8470 ABCD2345 --ca-cert root.crt",
            "immascan-ripper pair --ca-cert root.crt http://server:8470 ABCD2345",
        ] {
            assert_eq!(parse_pairing(command), both, "{command}");
        }
        for other in [
            "",
            "http://server:8470",
            "ABCD2345",
            "immascan-ripper run",
            "immascan-ripper pair http://server:8470",
            "immascan-ripper pair a b c",
            "pair http://server:8470 ABCD2345",
        ] {
            assert_eq!(parse_pairing(other), None, "{other}");
        }
    }
}
