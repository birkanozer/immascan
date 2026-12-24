//! The agent behind the window and the tray icon of `ripper-desktop`.
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use ripper_desktop::{App, Lang, Link, Notice, Status};

use crate::agent::Host;
use crate::client::Failure;
use crate::config::{self, Config};
use crate::{PairError, pair};

const MAX_LOG: u64 = 1 << 20;

struct State {
    status: Status,
    notices: Vec<Notice>,
    /// Paired or unpaired: the agent looks at its configuration at once.
    changed: bool,
}

pub struct Tray {
    state: Mutex<State>,
    wake: Condvar,
    paused: AtomicBool,
    /// See `Host::stops`.
    stops: AtomicU64,
    log: PathBuf,
}

/// Runs until the user quits.
#[cfg(windows)]
pub fn run() -> Result<(), String> {
    use std::sync::Arc;

    if !ripper_desktop::only_window() {
        return Ok(());
    }
    let tray = Arc::new(Tray::new(config::folder()?));
    tray.log(&format!("immascan-ripper {} started", crate::VERSION));
    let host = tray.clone();
    std::panic::set_hook(Box::new(move |panic| {
        // an icon without an agent behind it would say "Ready" for ever
        host.log(&panic.to_string());
        std::process::exit(101);
    }));
    let host = tray.clone();
    std::thread::spawn(move || {
        crate::agent::run(
            config::load,
            crate::drives,
            &*host,
            crate::agent::REFUSED_PAUSE,
        )
    });
    ripper_desktop::run(tray.clone()).inspect_err(|e| tray.log(e))
}

impl Tray {
    fn new(folder: PathBuf) -> Self {
        let link = match config::load() {
            Ok(_) => Link::Connecting,
            Err(_) => Link::Unpaired,
        };
        Self {
            state: Mutex::new(State {
                status: Status {
                    link,
                    paused: false,
                    drives: Vec::new(),
                    damaged: false,
                },
                notices: Vec::new(),
                changed: false,
            }),
            wake: Condvar::new(),
            paused: AtomicBool::new(false),
            stops: AtomicU64::new(0),
            log: folder.join("log.txt"),
        }
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// The drives and the window learn of it at once, the rest of the agent when it looks at its configuration.
    fn changed(&self, link: Link) {
        self.stops.fetch_add(1, Ordering::SeqCst);
        let mut state = self.state();
        state.changed = true;
        state.status = Status {
            link,
            paused: false,
            drives: Vec::new(),
            damaged: false,
        };
        self.wake.notify_all();
    }
}

impl Host for Tray {
    fn log(&self, line: &str) {
        let _one_at_a_time = self.state();
        if fs::metadata(&self.log).is_ok_and(|m| m.len() > MAX_LOG) {
            let _ = fs::rename(&self.log, self.log.with_file_name("log.old.txt"));
        }
        if let Some(folder) = self.log.parent() {
            let _ = fs::create_dir_all(folder);
        }
        let file = OpenOptions::new().create(true).append(true).open(&self.log);
        // a full disk must not stop the reading
        let _ = file.and_then(|mut f| writeln!(f, "{} {line}", stamp(SystemTime::now())));
    }

    fn paused(&self) -> bool {
        self.paused.load(Ordering::SeqCst)
    }

    fn stops(&self) -> u64 {
        self.stops.load(Ordering::SeqCst)
    }

    fn status(&self, status: Status) {
        self.state().status = status;
    }

    fn notice(&self, notice: Notice) {
        self.state().notices.push(notice);
    }

    fn rest(&self, d: Duration) {
        let wait = self
            .wake
            .wait_timeout_while(self.state(), d, |s| !s.changed);
        wait.unwrap_or_else(PoisonError::into_inner).0.changed = false;
    }
}

impl App for Tray {
    fn status(&self) -> Status {
        Status {
            paused: Host::paused(self), // at once, not only when the agent has noticed
            ..self.state().status.clone()
        }
    }

    fn notices(&self) -> Vec<Notice> {
        std::mem::take(&mut self.state().notices)
    }

    /// Neither the address nor an error that quotes it goes into the log: the code may be in the wrong field.
    fn pair(&self, address: &str, code: &str) -> Result<String, String> {
        let failed = |why: &str| self.log(&format!("pairing failed: {why}"));
        let result = server(address).and_then(|url| {
            let https = url.starts_with("https://");
            let config = Config {
                url,
                key: String::new(),
                ca_cert: None,
            };
            pair(config, code).map_err(|e| match e {
                PairError::Server(Failure::Away(_)) if https => "unreachable_https".into(),
                PairError::Server(Failure::Away(_)) => "unreachable".into(),
                PairError::Server(Failure::Refused(status, why)) => {
                    if !is_code(&why) {
                        failed(&format!("the server answered {status}"));
                    }
                    why
                }
                PairError::Here(why) => {
                    failed(&why); // about the file with the key, not what is in it
                    why
                }
            })
        });
        match &result {
            Ok(_) => {
                self.paused.store(false, Ordering::SeqCst);
                self.changed(Link::Connecting);
                self.log("paired");
            }
            Err(why) if is_code(why) => failed(why),
            Err(_) => {} // logged above
        }
        result
    }

    fn unpair(&self) -> Result<(), String> {
        config::remove()?;
        self.changed(Link::Unpaired);
        self.log("unpaired");
        Ok(())
    }

    fn pause(&self, on: bool) {
        self.paused.store(on, Ordering::SeqCst);
        if on {
            self.stops.fetch_add(1, Ordering::SeqCst);
        }
        self.log(if on { "paused" } else { "going on" });
    }

    fn page(&self, lang: Lang) -> Option<String> {
        let url = config::load().ok()?.url;
        Some(format!("{url}/{}/discs/", lang.code()))
    }
}

/// One of our error codes, not a text that could quote what was typed: pairing codes have no small letters.
fn is_code(why: &str) -> bool {
    why.bytes().all(|b| b.is_ascii_lowercase() || b == b'_')
}

/// The server in an address, which may be the one of any page of ImmaScan.
fn server(address: &str) -> Result<String, String> {
    let url = config::server_url(address, false).map_err(|_| "address_invalid")?;
    Ok(url.split('/').take(3).collect::<Vec<_>>().join("/"))
}

/// `2026-12-23 07:20:33Z`
fn stamp(now: SystemTime) -> String {
    let secs = now.duration_since(UNIX_EPOCH).unwrap_or_default().as_secs();
    let (h, m, s) = (secs / 3600 % 24, secs / 60 % 60, secs % 60);
    // years that begin in March, so that the leap day is the last one; day 0 is 0000-03-01
    let days = secs / 86400 + 719_468;
    let (era, day) = (days / 146_097, days % 146_097);
    let year = (day - day / 1460 + day / 36_524 - day / 146_096) / 365;
    let day = day - (365 * year + year / 4 - year / 100);
    let month = (5 * day + 2) / 153;
    let day = day - (153 * month + 2) / 5 + 1;
    let (month, next) = if month < 10 {
        (month + 3, 0)
    } else {
        (month - 9, 1)
    };
    let year = era * 400 + year + next;
    format!("{year}-{month:02}-{day:02} {h:02}:{m:02}:{s:02}Z")
}

#[cfg(test)]
mod tests {
    use std::time::Instant;

    use super::*;

    fn tray(name: &str) -> Tray {
        let folder = format!("ripper-tray-{}-{name}", std::process::id());
        Tray::new(std::env::temp_dir().join(folder))
    }

    impl Drop for Tray {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(self.log.parent().unwrap());
        }
    }

    #[test]
    fn neither_code_nor_address_gets_into_the_log() {
        let tray = tray("secret");
        const CODE: &str = "SECR3TC0DE";
        for (address, code, why) in [
            ("http://127.0.0.1:1", CODE, "unreachable"),
            ("https://127.0.0.1:1", CODE, "unreachable_https"),
            (CODE, "x", "unreachable"), // both fields mixed up
            ("SECR3TC0DE and more", "x", "address_invalid"),
        ] {
            assert_eq!(tray.pair(address, code), Err(why.into()));
        }
        let log = fs::read_to_string(&tray.log).unwrap();
        assert_eq!(log.lines().count(), 4);
        assert!(
            !log.to_uppercase().contains(CODE) && !log.contains("127.0.0.1"),
            "{log}"
        );
    }

    #[test]
    fn every_pause_and_every_pairing_sends_the_drives_away() {
        let tray = tray("stops");
        let mut seen = vec![tray.stops()];
        tray.pause(true);
        seen.push(tray.stops());
        tray.changed(Link::Unpaired);
        seen.push(tray.stops());
        assert!(seen.is_sorted_by(|a, b| a < b), "{seen:?}");
        tray.pause(false); // the drives that are read after a pause go on
        assert_eq!(tray.stops(), seen[2]);
    }

    /// A server that quotes what it got, and one that sends us elsewhere.
    #[test]
    fn what_a_server_says_gets_into_the_log_only_as_a_code() {
        let tray = tray("quotes");
        let server = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let address = server.local_addr().unwrap().to_string();
        let problem = |detail: &str| {
            let body = format!(r#"{{"type": "about:blank", "detail": "{detail}"}}"#);
            format!("403 X\r\nContent-Length: {}\r\n\r\n{body}", body.len())
        };
        let answers = [
            problem("no such code: SECR3TC0DE"),
            problem("SECR3TC0DE"),
            problem("pairing_code_invalid"),
            "302 X\r\nLocation: http://SECR3TC0DE/\r\nContent-Length: 0\r\n\r\n".into(),
        ];
        std::thread::scope(|s| {
            s.spawn(|| {
                for answer in &answers {
                    let (stream, _) = server.accept().unwrap();
                    // the whole request, or closing resets the connection before the answer is read
                    let mut request = Vec::new();
                    while !request.ends_with(b"}") {
                        let mut part = [0; 4096];
                        let n = std::io::Read::read(&mut &stream, &mut part).unwrap();
                        assert!(n > 0, "the client went away");
                        request.extend(&part[..n]);
                    }
                    let _ = write!(&stream, "HTTP/1.1 {answer}");
                }
            });
            for _ in &answers {
                assert!(tray.pair(&address, "SECR3TC0DE").is_err());
            }
        });
        let log = fs::read_to_string(&tray.log).unwrap();
        let said: Vec<_> = log
            .lines()
            .map(|l| l.split_once("failed: ").unwrap().1)
            .collect();
        let (forbidden, moved) = ("the server answered 403", "the server answered 302");
        assert_eq!(said, [forbidden, forbidden, "pairing_code_invalid", moved]);
    }

    #[test]
    fn any_page_of_immascan_names_the_server() {
        for address in [
            "scan.lan:8470",
            "http://scan.lan:8470/",
            "http://scan.lan:8470/tr/discs/?id=1",
        ] {
            assert_eq!(server(address).unwrap(), "http://scan.lan:8470");
        }
    }

    #[test]
    fn a_change_wakes_the_agent_once_and_shows_at_once() {
        let tray = tray("wake");
        tray.pause(true);
        assert!(App::status(&tray).paused);
        std::thread::scope(|s| {
            let resting = s.spawn(|| tray.rest(Duration::from_secs(60)));
            tray.changed(Link::Connecting);
            resting.join().unwrap();
        });
        assert_eq!(App::status(&tray).link, Link::Connecting);
        let start = Instant::now();
        tray.rest(Duration::from_millis(50));
        assert!(start.elapsed() >= Duration::from_millis(50));
    }

    #[test]
    fn a_full_log_is_kept_once() {
        let tray = tray("log");
        fs::create_dir_all(tray.log.parent().unwrap()).unwrap();
        for old in ["first", "second"] {
            fs::write(&tray.log, old.repeat(MAX_LOG as usize)).unwrap();
            tray.log("next");
        }
        let old = fs::read_to_string(tray.log.with_file_name("log.old.txt")).unwrap();
        assert!(old.starts_with("second"));
        assert!(fs::read_to_string(&tray.log).unwrap().ends_with("Z next\n"));
    }

    #[test]
    fn dates() {
        for (secs, text) in [
            (0, "1970-01-01 00:00:00Z"),
            (951_782_399, "2000-02-28 23:59:59Z"),
            (951_782_400, "2000-02-29 00:00:00Z"),
            (1_735_689_599, "2024-12-31 23:59:59Z"),
            (4_107_542_400, "2100-03-01 00:00:00Z"),
        ] {
            assert_eq!(stamp(UNIX_EPOCH + Duration::from_secs(secs)), text);
        }
    }
}
