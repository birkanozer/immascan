//! The agent against a small HTTP server that answers like the API.
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::ops::Range;
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::time::Instant;

use ripper_core::drive::fake::FakeDrive;
use serde_json::Value;

use super::*;
use crate::file_drive::{HANDLES, Handles};

const KEY: &str = "test-key-that-must-never-be-logged"; // leak-scan: allow
const MIB: usize = 1 << 20;

struct Record {
    sectors: u64,
    map: SectorMap,
    image: Vec<u8>,
    /// 2324 bytes for each sector of the disc.
    films: Vec<u8>,
    check: Vec<Value>,
}

/// What happens to one PUT before it is handled normally again.
enum Trouble {
    Store,
    StoreButDropTheAnswer,
    StoreAndAnswerLate,
    DropTheRequest,
    Refuse(u16, &'static str),
}

#[derive(Default)]
struct Server {
    sectors: u64,
    /// It takes films, and the disc wants them; without it is a server that never heard of them.
    films: bool,
    discs: Vec<Option<Record>>,
    /// Index of the wanted disc, and the run.
    want: Option<(usize, u32)>,
    /// The disc whose read was stopped, until `finish`.
    late: Option<usize>,
    trouble: Vec<Trouble>,
    /// The answer to this PUT comes after more than `PAUSE`.
    slow: bool,
    /// Another disc that this drive should read, but that is not in it.
    waiting: bool,
    /// The record for the disc is made, but the agent does not hear of it.
    drop_mismatch: bool,
    /// GET map is not answered.
    no_map: bool,
    /// This drive disappears before the next answer to GET map.
    pull: Option<PathBuf>,
    maps: u32,
    /// So many answers to GET map come only after the agent had time to hear of a pause.
    slow_maps: u32,
    /// No poll is answered while this is set; so many wait.
    hang: bool,
    hanging: u32,
    finish_fails: u32,
    revoked: bool,
    puts: Vec<(usize, Range<u64>)>,
    posts: Vec<(String, Value)>,
    drive: Value,
    /// What the reader says it can.
    can_films: Value,
}

struct Test {
    server: Arc<Mutex<Server>>,
    /// None after unpairing.
    config: Mutex<Option<Config>>,
    disc: PathBuf,
    /// The drive's device file.
    dev: Mutex<PathBuf>,
    unplugged: AtomicBool,
    data: Vec<u8>,
    paused: AtomicBool,
    stops: AtomicU32,
    log: Mutex<Vec<String>>,
    statuses: Mutex<Vec<Status>>,
    notices: Mutex<Vec<Notice>>,
}

impl Host for Test {
    fn log(&self, line: &str) {
        self.log.lock().unwrap().push(line.to_owned());
    }

    fn paused(&self) -> bool {
        self.paused.load(Ordering::SeqCst)
    }

    fn stops(&self) -> u64 {
        self.stops.load(Ordering::SeqCst).into()
    }

    fn status(&self, status: Status) {
        self.statuses.lock().unwrap().push(status);
    }

    fn notice(&self, notice: Notice) {
        self.notices.lock().unwrap().push(notice);
    }

    /// Until a computer without a key gets one.
    fn rest(&self, _: Duration) {
        while self.config.lock().unwrap().is_none() {
            thread::sleep(Duration::from_millis(5));
        }
    }
}

impl Test {
    /// A disc of `mib` MiB in the drive, wanted from the start.
    fn new(mib: usize) -> Self {
        static N: AtomicU32 = AtomicU32::new(0);
        let n = N.fetch_add(1, Ordering::Relaxed);
        let data: Vec<u8> = (0..mib * MIB / 4)
            .flat_map(|i| (i as u32).wrapping_mul(2654435761).to_le_bytes())
            .collect();
        let disc = std::env::temp_dir().join(format!("ripper-{}-{n}.iso", std::process::id()));
        fs::write(&disc, &data).unwrap();
        let sectors = (data.len() / SECTOR) as u64;
        let server = Arc::new(Mutex::new(Server {
            sectors,
            want: Some((0, 1)),
            ..Server::default()
        }));
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let shared = server.clone();
        thread::spawn(move || {
            for stream in listener.incoming() {
                let shared = shared.clone();
                thread::spawn(move || serve(&shared, stream.unwrap()));
            }
        });
        let config = Config {
            url,
            key: KEY.into(),
            ca_cert: None,
        };
        Self {
            server,
            config: Mutex::new(Some(config)),
            dev: Mutex::new(disc.clone()),
            unplugged: AtomicBool::new(false),
            disc,
            data,
            paused: AtomicBool::new(false),
            stops: AtomicU32::new(0),
            log: Mutex::new(Vec::new()),
            statuses: Mutex::new(Vec::new()),
            notices: Mutex::new(Vec::new()),
        }
    }

    fn server(&self) -> MutexGuard<'_, Server> {
        self.server.lock().unwrap()
    }

    fn load(&self) -> Result<Config, String> {
        self.config.lock().unwrap().clone().ok_or("no key".into())
    }

    fn list(&self) -> Vec<DriveId> {
        let drive = DriveId {
            id: "d1".into(),
            model: "Drive".into(),
            dev: self.dev.lock().unwrap().clone(),
        };
        let there = !self.unplugged.load(Ordering::Relaxed);
        there.then_some(drive).into_iter().collect()
    }

    fn pause(&self, on: bool) {
        let was = self.paused.swap(on, Ordering::SeqCst);
        if on && !was {
            self.stops.fetch_add(1, Ordering::SeqCst);
        }
    }

    fn handles(&self) -> Handles {
        HANDLES.lock().unwrap().as_ref().unwrap()[&self.disc]
    }

    /// Runs the agent until `done`, then takes its key away and returns why it says it ended.
    fn run(&self, done: impl FnMut(&mut Server) -> bool) -> String {
        match self.session(done) {
            Over::Refused(_, why) => why,
            Over::Changed => "changed".into(),
        }
    }

    fn session(&self, mut done: impl FnMut(&mut Server) -> bool) -> Over {
        let config = self.load().unwrap();
        let client = Client::new(&config).unwrap();
        thread::scope(|scope| {
            let agent =
                scope.spawn(|| session(&config, &client, &|| self.load(), &|| self.list(), self));
            let start = Instant::now();
            while !agent.is_finished() && !done(&mut self.server()) {
                let late = start.elapsed() > Duration::from_secs(30);
                if late {
                    let mut server = self.server(); // or the scope never ends
                    (server.revoked, server.hang) = (true, false);
                }
                assert!(!late, "timed out; log: {:?}", self.log.lock().unwrap());
                thread::sleep(Duration::from_millis(5));
            }
            {
                let mut server = self.server();
                (server.revoked, server.hang) = (true, false);
            }
            agent.join().unwrap()
        })
    }
}

impl Drop for Test {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.disc);
        for flag in ["scratched", "restless", "hanging", "video", "films"] {
            let _ = fs::remove_file(self.disc.with_extension(flag));
        }
    }
}

impl Server {
    fn finished(&self, outcome: &str) -> bool {
        self.posts
            .iter()
            .any(|(path, body)| path.ends_with("/finish") && body["outcome"] == outcome)
    }

    fn new_disc(&mut self) -> usize {
        self.discs.push(Some(Record {
            sectors: self.sectors,
            map: SectorMap::new(self.sectors),
            image: vec![0; self.sectors as usize * SECTOR],
            films: vec![0; self.sectors as usize * FILM],
            check: Vec::new(),
        }));
        self.discs.len() - 1
    }

    fn answer(
        &mut self,
        method: &str,
        path: &str,
        head: &str,
        body: &[u8],
    ) -> Option<(u16, Value)> {
        assert!(
            head.contains(&format!("Bearer {KEY}"))
                && head.to_lowercase().contains("x-immascan: 1")
        );
        if self.revoked {
            return Some((401, json!({"detail": "agent_unknown"})));
        }
        let json: Value = serde_json::from_slice(body).unwrap_or_default();
        if method == "POST" && path != "/api/agent/poll" {
            self.posts.push((path.to_owned(), json.clone()));
        }
        let parts: Vec<&str> = path.split('/').skip(3).collect();
        let n = parts.get(1).map(|id| id.parse::<usize>().unwrap());
        if n.is_some_and(|n| self.discs[n].is_none()) {
            return Some((404, json!({"detail": "disc_not_found"})));
        }
        Some(match (method, &parts[..]) {
            ("POST", ["poll"]) => {
                self.drive = json["drives"][0].clone();
                self.can_films = json["films"].clone();
                let id = self.drive["disc_id"]
                    .as_str()
                    .and_then(|id| id.parse::<usize>().ok());
                let gone: Vec<_> = id
                    .filter(|n| self.discs[*n].is_none())
                    .iter()
                    .map(usize::to_string)
                    .collect();
                let waiting = self.waiting.then_some((77, 9));
                let want: Vec<_> = waiting
                    .iter()
                    .chain(&self.want)
                    .map(|(n, run)| json!({"drive": "d1", "disc_id": n.to_string(), "mode": "read", "run": run.to_string()}))
                    .collect();
                (200, json!({"want": want, "poll_s": 0.1, "gone": gone}))
            }
            ("POST", ["discs"]) => {
                self.sectors = json["info"]["sectors"].as_u64()?;
                let sectors = self.sectors;
                let same = |d: &Option<Record>| d.as_ref().is_some_and(|d| d.sectors == sectors);
                let wanted = self.want.map(|w| w.0);
                let n = wanted
                    .filter(|n| self.discs.get(*n).is_some_and(same))
                    .or_else(|| self.discs.iter().position(same));
                let n = n.unwrap_or_else(|| self.new_disc());
                (200, json!({"disc_id": n.to_string()}))
            }
            ("POST", ["discs", _, "mismatch"]) => {
                let n = self.new_disc();
                self.want = Some((n, 2));
                if self.drop_mismatch {
                    return None;
                }
                (200, json!({"disc_id": n.to_string()}))
            }
            ("GET", ["discs", _, "map"]) => {
                self.maps += 1;
                if let Some(dev) = self.pull.take() {
                    fs::rename(&dev, dev.with_extension("away")).unwrap();
                }
                if self.no_map {
                    return None;
                }
                let record = self.discs[n?].as_ref()?;
                let mut answer = serde_json::to_value(&record.map).unwrap();
                let mut check = record.check.clone();
                if let (true, Some(good)) = (check.is_empty(), record.map.next(0, State::Good)) {
                    let data =
                        &record.image[good.start as usize * SECTOR..good.end as usize * SECTOR];
                    let sha256 = hex(&Sha256::digest(data));
                    check = vec![
                        json!({"lba": good.start, "count": good.end - good.start, "sha256": sha256}),
                    ];
                }
                answer["check"] = check.into();
                answer["volume_sha256"] = Value::Null;
                if self.films {
                    answer["films"] = true.into();
                }
                (200, answer)
            }
            ("PUT", ["discs", _, kind @ ("sectors" | "films"), lba]) => {
                let trouble = (!self.trouble.is_empty()).then(|| self.trouble.remove(0));
                match trouble {
                    Some(Trouble::Refuse(status, code)) => {
                        return Some((status, json!({"detail": code})));
                    }
                    Some(Trouble::DropTheRequest) => return None,
                    _ => {}
                }
                if self.want.is_none_or(|w| Some(w.0) != n) && (n.is_none() || self.late != n) {
                    return Some((409, json!({"detail": "disc_not_wanted"})));
                }
                assert!(head.contains(&hex(&Sha256::digest(body))));
                let record = self.discs[n?].as_mut()?;
                let (unit, to) = match *kind {
                    "films" => (FILM, &mut record.films),
                    _ => (SECTOR, &mut record.image),
                };
                assert!(body.len().is_multiple_of(unit) && body.len() <= 4 * MIB);
                let (lba, count) = (lba.parse::<u64>().unwrap(), (body.len() / unit) as u64);
                to[lba as usize * unit..][..body.len()].copy_from_slice(body);
                record.map.mark(lba, count, State::Good);
                self.puts.push((n?, lba..lba + count));
                match trouble {
                    Some(Trouble::StoreButDropTheAnswer) => return None,
                    Some(Trouble::StoreAndAnswerLate) => self.slow = true,
                    _ => {}
                }
                (204, Value::Null)
            }
            ("POST", ["discs", _, "marks"]) => {
                let ranges: Vec<(u64, u64, State)> =
                    serde_json::from_value(json["ranges"].clone()).unwrap();
                for (lba, count, state) in ranges {
                    self.discs[n?].as_mut()?.map.mark(lba, count, state);
                }
                (204, Value::Null)
            }
            ("POST", ["discs", _, "finish"]) if self.finish_fails > 0 => {
                self.finish_fails -= 1;
                (500, Value::Null)
            }
            ("POST", ["discs", _, "finish"]) => {
                (self.want, self.late) = (None, None);
                (204, Value::Null)
            }
            _ => panic!("{method} {path}"),
        })
    }
}

fn serve(server: &Mutex<Server>, stream: TcpStream) {
    let mut reader = BufReader::new(&stream);
    let mut head = String::new();
    while !head.ends_with("\r\n\r\n") {
        if reader.read_line(&mut head).unwrap_or(0) == 0 {
            return;
        }
    }
    let length = head
        .lines()
        .filter_map(|l| l.split_once(": "))
        .find(|(name, _)| name.eq_ignore_ascii_case("content-length"))
        .map_or(0, |(_, n)| n.parse().unwrap());
    let mut body = vec![0; length];
    reader.read_exact(&mut body).unwrap();
    let mut words = head.split(' ');
    let (method, path) = (words.next().unwrap(), words.next().unwrap());
    let answer = server.lock().unwrap().answer(method, path, &head, &body);
    let Some((status, mut json)) = answer else {
        return;
    };
    if path.ends_with("/poll") {
        server.lock().unwrap().hanging += 1;
        while server.lock().unwrap().hang {
            thread::sleep(Duration::from_millis(5));
        }
        server.lock().unwrap().hanging -= 1;
    }
    if method == "PUT" && std::mem::take(&mut server.lock().unwrap().slow) {
        thread::sleep(PAUSE + Duration::from_millis(500));
    }
    if path.ends_with("/map") {
        let left = server.lock().unwrap().slow_maps;
        server.lock().unwrap().slow_maps = left.saturating_sub(1);
        thread::sleep(Duration::from_millis(if left > 0 { 1500 } else { 0 }));
    }
    if json["detail"].is_string() {
        json["type"] = "about:blank".into();
    }
    let text = if status == 204 {
        String::new()
    } else {
        json.to_string()
    };
    let _ = write!(
        &stream,
        "HTTP/1.1 {status} X\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{text}",
        text.len()
    );
}

#[test]
fn server_away_then_back_loses_nothing() {
    let test = Test::new(20);
    test.server().trouble = vec![Trouble::StoreButDropTheAnswer, Trouble::DropTheRequest];
    test.run(|s| s.finished("done"));
    let server = test.server();
    let disc = server.discs[0].as_ref().unwrap();
    assert_eq!(disc.map.count(State::Good), server.sectors);
    assert!(disc.image == test.data);
    // the same chunk again, not what a second read brings; and nothing else was thrown away
    assert_eq!(server.puts[0], server.puts[1]);
    let sent: u64 = server.puts.iter().map(|(_, r)| r.end - r.start).sum();
    assert_eq!(sent, server.sectors + 2048);
}

#[test]
fn stop_ends_the_run() {
    let test = Test::new(40);
    let mut stopped = false;
    test.run(|s| {
        if !stopped && !s.puts.is_empty() {
            (stopped, s.want, s.late, s.drive) = (true, None, Some(0), Value::Null);
        }
        stopped && s.drive["state"] == "ready" && s.late.is_none()
    });
    let server = test.server();
    let good = server.discs[0].as_ref().unwrap().map.count(State::Good);
    assert!(good > 0 && good < server.sectors, "{good}");
    // what was read before the stop has arrived, and nothing was called an error
    assert!(server.finished("drive_error") && server.want.is_none());
    let log = test.log.lock().unwrap();
    assert!(log.iter().any(|l| l.ends_with(": stopped")), "{log:?}");
    assert!(
        !log.iter()
            .any(|l| l.contains("not_wanted") || l.contains("again")),
        "{log:?}"
    );
}

/// The drive goes on describing the first disc until it is opened again, as when the kernel took the notice of the change.
fn swap_during(trouble: Trouble, mib: usize, ends: &str) {
    let test = Test::new(20);
    test.server().trouble = vec![Trouble::Store, trouble];
    let other = vec![9; mib * MIB];
    let mut swapped = false;
    test.run(|s| {
        if !swapped && s.trouble.is_empty() {
            let new = test.disc.with_extension("new");
            fs::write(&new, &other).unwrap();
            fs::rename(new, &test.disc).unwrap();
            swapped = true;
        }
        if s.finished("no_medium") && s.drive["disc_id"] == "1" && s.want.is_none() {
            s.want = Some((1, 2)); // the user reads the new disc
        }
        s.finished("done")
    });
    let server = test.server();
    assert!(server.finished(ends));
    let (first, second) = (
        server.discs[0].as_ref().unwrap(),
        server.discs[1].as_ref().unwrap(),
    );
    // what was read before the swap has arrived, and nothing else
    let good = first.map.count(State::Good) as usize * SECTOR;
    assert!((8 * MIB..12 * MIB).contains(&good), "{good}");
    assert!(first.image[..good] == test.data[..good]);
    assert!(first.image[good..].iter().all(|b| *b == 0));
    assert!(second.image == other);
}

// another size: another description; the same size: only the data tells
#[test]
fn disc_swapped_while_the_server_is_away_does_not_touch_the_first_image() {
    swap_during(Trouble::DropTheRequest, 12, "no_medium");
    swap_during(Trouble::DropTheRequest, 20, "done");
}

#[test]
fn disc_swapped_during_a_slow_send_does_not_touch_the_first_image() {
    swap_during(Trouble::StoreAndAnswerLate, 12, "no_medium");
    swap_during(Trouble::StoreAndAnswerLate, 20, "done");
}

#[test]
fn nothing_is_read_after_the_computer_slept() {
    let (paused, mut strikes) = (Cell::new(false), Strikes::new());
    let mut disc = Damaged(FakeDrive {
        data: vec![1; SECTOR],
        ..FakeDrive::default()
    });
    let mut drive = Watched {
        drive: &mut disc,
        clock: &clock,
        seen: SystemTime::now(),
        paused: &paused,
        strikes: &mut strikes,
        suspect: None,
        log: &|_| {},
    };
    let mut buf = [0; SECTOR];
    drive.set_slow(false); // a slow drive is no pause
    assert_eq!(drive.read(0, &mut buf), Ok(()));
    drive.seen -= PAUSE;
    assert_eq!(drive.read(0, &mut buf), Err(ReadError::Changed));
    assert_eq!(drive.read(0, &mut buf), Err(ReadError::Changed)); // and it stays so
    assert!(paused.get());
}

#[test]
fn only_a_command_that_the_computer_slept_through_is_a_pause() {
    let hour = Duration::from_secs(3600);
    // how long a command takes on the wall, and how long the computer was awake
    for (wall, awake, slept) in [
        (hour, Duration::ZERO, true),
        (hour, Duration::from_secs(20), true),
        (hour, hour, false), // a damaged spot
        (Duration::ZERO, Duration::ZERO, false),
    ] {
        let now = Cell::new((SystemTime::now(), Duration::ZERO));
        let (paused, mut strikes) = (Cell::new(false), Strikes::new());
        let mut drive = Watched {
            drive: &mut Touchy(false),
            clock: &|| now.get(),
            seen: now.get().0,
            paused: &paused,
            strikes: &mut strikes,
            suspect: None,
            log: &|_| {},
        };
        let answer = drive.ask(|_| now.set((now.get().0 + wall, awake)));
        assert_eq!(
            (answer.is_none(), paused.get()),
            (slept, slept),
            "{wall:?} {awake:?}"
        );
    }
}

#[test]
fn the_clock_counts_the_time_awake() {
    let (wall, awake) = clock();
    thread::sleep(Duration::from_millis(200));
    let (end, awake_then) = clock();
    let (wall, awake) = (end.duration_since(wall).unwrap(), awake_then - awake);
    assert!(awake > Duration::from_millis(150) && wall.abs_diff(awake) < PAUSE);
}

#[test]
fn the_drive_is_left_alone_until_the_map_is_there() {
    let test = Test::new(1);
    test.server().no_map = true;
    let away = test.disc.with_extension("away");
    test.run(|s| {
        if s.maps == 1 && test.disc.exists() {
            fs::rename(&test.disc, &away).unwrap();
        }
        if s.maps == 2 && s.no_map {
            fs::rename(&away, &test.disc).unwrap();
            s.no_map = false;
        }
        s.finished("done") || s.finished("no_medium")
    });
    assert!(test.server().finished("done"));
}

#[test]
fn the_old_handle_is_closed_before_the_new_one_opens() {
    let test = Test::new(1);
    test.run(|s| s.finished("done"));
    let Handles {
        opened, now, most, ..
    } = test.handles();
    assert_eq!((opened, now, most), (2, 0, 1));
}

#[test]
fn an_idle_drive_is_released_and_a_dead_handle_replaced_without_an_error() {
    let test = Test::new(1);
    let mut idle = None;
    test.run(|s| {
        assert_eq!(s.drive["error"], Value::Null);
        if !s.finished("done") || s.drive["state"] != "ready" {
            return false;
        }
        let now = test.handles();
        let before = *idle.get_or_insert_with(|| {
            fs::write(test.disc.with_extension("dead"), "").unwrap();
            now
        });
        // asked again on a new handle, and let go
        now.opened > before.opened && now.released > before.released
    });
}

#[test]
fn a_drive_that_does_not_open_again_ends_the_run_once_and_is_tried_again() {
    let test = Test::new(1);
    test.server().pull = Some(test.disc.clone());
    let mut said_error = false;
    test.run(|s| {
        if !said_error && s.finished("drive_error") && s.drive["error"] == "drive_error" {
            said_error = true;
            fs::rename(test.disc.with_extension("away"), &test.disc).unwrap();
        }
        said_error && s.drive["state"] == "ready"
    });
    let server = test.server();
    let finishes = server.posts.iter().filter(|p| p.0.ends_with("finish"));
    assert_eq!((finishes.count(), server.maps), (1, 1));
    assert!(server.puts.is_empty());
}

/// Locked by another program, or back late after the computer slept.
#[test]
fn a_drive_that_opens_a_moment_later_goes_on() {
    let test = Test::new(1);
    test.server().pull = Some(test.disc.clone());
    let away = test.disc.with_extension("away");
    test.run(|s| {
        assert_eq!(s.drive["error"], Value::Null);
        if away.exists() && test.handles().now == 0 {
            fs::rename(&away, &test.disc).unwrap();
        }
        s.want.is_none()
    });
    assert_eq!(finishes(&test.server()), ["done"]);
    assert!(test.server().discs[0].as_ref().unwrap().image == test.data);
}

#[test]
fn a_drive_that_is_not_listed_for_a_moment_goes_on() {
    let test = Test::new(20);
    let mut since = None;
    test.run(|s| {
        if !s.puts.is_empty() {
            let since = *since.get_or_insert_with(Instant::now);
            let gone = since.elapsed() < BACK / 3; // several polls
            test.unplugged.store(gone, Ordering::Relaxed);
        }
        s.want.is_none()
    });
    assert_eq!(finishes(&test.server()), ["done"]);
}

#[test]
fn a_disc_that_waits_does_not_hide_the_one_in_the_drive() {
    let test = Test::new(1);
    test.server().waiting = true;
    test.run(|s| s.finished("done"));
    assert!(test.server().discs[0].as_ref().unwrap().image == test.data);
}

#[test]
fn a_drive_under_another_device_name_is_used_there() {
    let test = Test::new(1);
    test.server().want = None;
    let other = test.disc.with_extension("sr1");
    test.run(|s| {
        if s.drive["disc_id"] == "0" && test.disc.exists() {
            fs::rename(&test.disc, &other).unwrap();
            *test.dev.lock().unwrap() = other.clone();
            s.want = Some((0, 1));
        }
        s.finished("done")
    });
    fs::remove_file(other).unwrap();
    assert!(test.server().discs[0].as_ref().unwrap().image == test.data);
}

#[test]
fn finish_is_repeated_only_while_the_disc_is_wanted() {
    let test = Test::new(1);
    test.server().finish_fails = 1;
    test.run(|s| s.want.is_none());
    assert_eq!(finishes(&test.server()).len(), 2);

    let test = Test::new(40);
    test.server().finish_fails = u32::MAX;
    test.run(|s| {
        if s.want.is_some() && !s.puts.is_empty() {
            (s.want, s.late, s.drive) = (None, Some(0), Value::Null);
        }
        s.want.is_none() && s.drive["state"] == "ready"
    });
    assert_eq!(finishes(&test.server()).len(), 1);
}

/// How often the drive announced its disc. Only sector 1000, which is why, may be missing at the end.
fn announced(why: &str) -> usize {
    let test = Test::new(8);
    fs::write(test.disc.with_extension(why), "").unwrap();
    test.run(|s| {
        if s.finished("done") {
            let _ = fs::remove_file(&test.disc);
        }
        s.finished("no_medium") || s.drive["state"] == "empty"
    });
    let server = test.server();
    assert!(server.discs.len() == 1 && server.finished("done"));
    let disc = server.discs[0].as_ref().unwrap();
    assert_eq!(disc.map.next(0, State::Bad), Some(1000..1001));
    assert_eq!(disc.map.count(State::Good), server.sectors - 1);
    let at = 1000 * SECTOR;
    assert!(disc.image[..at] == test.data[..at]);
    assert!(disc.image[at + SECTOR..] == test.data[at + SECTOR..]);

    let log = test.log.lock().unwrap();
    let n = log
        .iter()
        .filter(|l| l.contains("announced a disc"))
        .count();
    for line in [
        "Drive: disc 0: Dvd, 4096 sectors, 1 session(s), tracks: 1 Data, label \"\", without volume hash",
        &format!("Drive: the drive said: 28 sense 6/28/00 x{n}"),
        "Drive: empty",
    ] {
        assert!(log.iter().any(|l| l == line), "{line}: {log:?}");
    }
    n
}

// once for every size of read over that sector; twice if it is not clear that this read is why, and once for the speed
#[test]
fn a_disc_without_a_volume_hash_that_is_announced_again_is_read_to_the_end() {
    assert_eq!((announced("hanging"), announced("restless")), (4, 9));
}

/// Announces its disc at the read after the speed was set.
struct Touchy(bool);

impl Drive for Touchy {
    fn read(&mut self, _lba: u64, _buf: &mut [u8]) -> Result<(), ReadError> {
        if std::mem::take(&mut self.0) {
            return Err(ReadError::Changed);
        }
        Ok(())
    }

    fn read_film(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        self.read(lba, buf)
    }

    fn set_slow(&mut self, _slow: bool) {
        self.0 = true;
    }
}

#[test]
fn a_read_after_the_speed_was_set_is_not_to_blame() {
    let mut strikes = Strikes::new();
    let mut results = Vec::new();
    for _ in 0..2 {
        let mut drive = Watched {
            drive: &mut Touchy(false),
            clock: &clock,
            seen: SystemTime::now(),
            paused: &Cell::new(false),
            strikes: &mut strikes,
            suspect: None,
            log: &|_| {},
        };
        drive.set_slow(true);
        results.push(drive.read(7, &mut [0; SECTOR]));
    }
    assert_eq!(results, [Err(ReadError::Changed), Ok(())]);
}

#[test]
fn a_video_cd_that_shows_late_is_reported_before_it_is_read() {
    let test = Test::new(1);
    test.server().want = None;
    let mut nothing_sent = false;
    let kind = |post: &(String, Value)| post.1["info"]["tracks"][0]["kind"].clone();
    test.run(|s| {
        if s.drive["disc_id"] == "0" && s.want.is_none() && s.posts.len() == 1 {
            fs::write(test.disc.with_extension("video"), "").unwrap();
            s.want = Some((0, 1));
        }
        if s.want.is_none() && s.posts.last().is_some_and(|p| kind(p) == "video_cd") {
            nothing_sent = s.puts.is_empty();
            s.want = Some((0, 2)); // the user reads it again
        }
        s.finished("done")
    });
    assert!(nothing_sent);
    assert_eq!(kind(&test.server().posts[0]), "data");
    assert_eq!(test.server().discs.len(), 1);
}

/// A Video CD of 1 MiB of files and a film of `sectors`.
fn video_cd(sectors: usize) -> (Test, Vec<u8>) {
    let test = Test::new(1);
    let film: Vec<u8> = (0..sectors * FILM / 4)
        .flat_map(|i| (i as u32).wrapping_mul(2246822519).to_be_bytes())
        .collect();
    fs::write(test.disc.with_extension("films"), &film).unwrap();
    test.server().sectors += sectors as u64;
    (test, film)
}

#[test]
fn films_go_to_a_server_that_wants_them() {
    let (test, film) = video_cd(4000);
    test.server().films = true;
    test.server().trouble = vec![
        Trouble::Store,
        Trouble::StoreButDropTheAnswer,
        Trouble::DropTheRequest,
    ];
    test.run(|s| s.finished("done"));
    let server = test.server();
    assert_eq!(server.can_films, true);
    let disc = server.discs[0].as_ref().unwrap();
    assert_eq!(disc.map.count(State::Good), 512 + 4000);
    assert!(disc.image[..MIB] == test.data && disc.image[MIB..].iter().all(|b| *b == 0));
    assert!(disc.films[512 * FILM..] == film && disc.films[..512 * FILM].iter().all(|b| *b == 0));
    // the files first; and what got lost on the way is sent again, not read again
    let puts: Vec<_> = server.puts.iter().map(|p| p.1.clone()).collect();
    assert_eq!(puts[..3], [0..512, 512..2304, 512..2304]);
    let sent: u64 = puts.iter().map(|r| r.end - r.start).sum();
    assert_eq!(sent, 512 + 4000 + 1792);
}

#[test]
fn a_server_that_knows_no_films_gets_zeros() {
    let (test, _) = video_cd(3000);
    test.run(|s| s.finished("done"));
    let server = test.server();
    let disc = server.discs[0].as_ref().unwrap();
    assert_eq!(disc.map.count(State::Good), 512 + 3000);
    assert!(disc.image[..MIB] == test.data && disc.image[MIB..].iter().all(|b| *b == 0));
    assert!(disc.films.iter().all(|b| *b == 0));
}

#[test]
fn a_film_goes_on_where_it_was_stopped() {
    let (test, film) = video_cd(6000);
    test.server().films = true;
    test.run(|s| {
        if s.puts.len() == 2 && s.want == Some((0, 1)) {
            (s.want, s.late) = (None, Some(0));
        } else if s.finished(STOPPED) && s.puts.len() < 4 {
            s.want = Some((0, 2));
        }
        s.finished("done")
    });
    let server = test.server();
    let disc = server.discs[0].as_ref().unwrap();
    assert_eq!(disc.map.count(State::Good), 512 + 6000);
    assert!(disc.films[512 * FILM..] == film && disc.image[..MIB] == test.data);
    let sent: u64 = server.puts.iter().map(|(_, r)| r.end - r.start).sum();
    assert_eq!(sent, 512 + 6000, "nothing twice");
}

#[test]
fn a_film_that_does_not_show_this_time_is_not_read_as_data() {
    let (test, _) = video_cd(3000);
    let known = FileDrive::open(test.disc.clone()).info().unwrap();
    let region = |range, unit| Region { range, unit };
    let both = [region(0..512, SECTOR), region(512..3512, FILM)];
    assert_eq!(film_regions(&known, &known), both);
    let mut now = known.clone();
    now.tracks[1].kind = TrackKind::Data;
    assert_eq!(film_regions(&known, &now), both[..1]);
    assert_eq!(film_regions(&now, &known), both);
    assert_eq!(film_regions(&now, &now), [region(0..3512, SECTOR)]);
}

#[test]
fn a_film_read_has_strikes_and_ends_with_a_pause() {
    let mut strikes = Strikes::from([((7, FILM), 2)]);
    let (paused, said) = (Cell::new(false), Mutex::new(Vec::new()));
    let log = |line: &str| said.lock().unwrap().push(line.to_owned());
    let mut touchy = Touchy(true);
    let mut drive = Watched {
        drive: &mut touchy,
        clock: &clock,
        seen: SystemTime::now(),
        paused: &paused,
        strikes: &mut strikes,
        suspect: None,
        log: &log,
    };
    let mut buf = [0; 3 * FILM];
    let struck = drive.read_film(7, &mut buf[..FILM]);
    assert_eq!(struck, Err(ReadError::Medium), "the drive is not asked");
    assert_eq!(drive.read_film(8, &mut buf), Err(ReadError::Changed));
    assert!(said.lock().unwrap()[0].contains("reading 3 sector(s) at 8"));
    assert_eq!(drive.read_film(8, &mut buf), Ok(()));
    drive.seen -= PAUSE * 2;
    assert_eq!(drive.read_film(9, &mut buf), Err(ReadError::Changed));
    assert!(paused.get());
}

#[test]
fn check_mismatch_opens_a_new_disc() {
    for answer_lost in [false, true] {
        mismatch(answer_lost);
    }
}

fn mismatch(answer_lost: bool) {
    let test = Test::new(4);
    {
        let mut server = test.server();
        server.drop_mismatch = answer_lost;
        server.new_disc();
        let record = server.discs[0].as_mut().unwrap();
        record.map.mark(0, 64, State::Good);
        record.image[..64 * SECTOR].fill(7);
        let sha256 = hex(&Sha256::digest(&record.image[..64 * SECTOR]));
        record.check = vec![json!({"lba": 0, "count": 64, "sha256": sha256})];
    }
    test.run(|s| s.finished("done"));
    let server = test.server();
    let (first, second) = (
        server.discs[0].as_ref().unwrap(),
        server.discs[1].as_ref().unwrap(),
    );
    assert_eq!(first.map.count(State::Good), 64);
    assert!(first.image[..64 * SECTOR].iter().all(|b| *b == 7));
    assert!(second.image == test.data);
    assert!(server.puts.iter().all(|(n, _)| *n == 1));
}

/// The ranges to compare do not read, and nobody knows a volume hash: the image must stay as it is.
#[test]
fn nothing_to_compare_leaves_the_first_image_alone() {
    let test = Test::new(4);
    fs::write(test.disc.with_extension("scratched"), "").unwrap();
    {
        let mut server = test.server();
        server.new_disc();
        let record = server.discs[0].as_mut().unwrap();
        record.map.mark(0, 64, State::Good);
        record.image[..64 * SECTOR].fill(7);
    }
    test.run(|s| s.finished("done"));
    let server = test.server();
    let first = server.discs[0].as_ref().unwrap();
    assert_eq!(first.map.count(State::Good), 64);
    assert!(first.image[64 * SECTOR..].iter().all(|b| *b == 0));
    assert!(!server.puts.is_empty() && server.puts.iter().all(|(n, _)| *n == 1));
}

#[test]
fn deleted_disc_is_identified_again() {
    let test = Test::new(1);
    test.server().want = None;
    test.run(|s| {
        if s.drive["disc_id"] == "0" {
            (s.discs[0], s.want) = (None, Some((1, 1)));
        }
        s.finished("done")
    });
    assert!(test.server().discs[1].as_ref().unwrap().image == test.data);
}

#[test]
fn a_refused_run_ends_and_is_not_repeated() {
    let test = Test::new(8);
    test.server().trouble = vec![Trouble::Refuse(422, "chunk_invalid")];
    test.run(|s| s.finished("drive_error"));
    assert!(test.server().puts.is_empty());

    // 507: the server has ended the run, though the test server still wants it
    let test = Test::new(8);
    test.server().trouble = vec![Trouble::Refuse(507, "disk_full")];
    let mut ready: Option<Instant> = None;
    test.run(|s| {
        let is_ready = s.trouble.is_empty() && s.drive["state"] == "ready";
        ready = is_ready.then(|| ready.unwrap_or_else(Instant::now));
        ready.is_some_and(|t| t.elapsed() > Duration::from_millis(500))
    });
    assert!(test.server().puts.is_empty() && !test.server().finished("drive_error"));
}

#[test]
fn revoked_key_stops_reading_and_says_so() {
    let test = Test::new(40);
    let why = test.run(|s| s.puts.len() == 1); // then the key is revoked, in the middle of the disc
    assert!(why.contains("removed there"), "{why}");
    let server = test.server();
    assert!(server.puts.len() <= 2, "went on reading");
}

#[test]
fn key_not_in_logs() {
    let test = Test::new(12);
    test.server().trouble = vec![
        Trouble::DropTheRequest,
        Trouble::Refuse(500, "oops"),
        Trouble::Refuse(422, "chunk_invalid"),
    ];
    let mut said = vec![test.run(|s| s.finished("drive_error"))];
    let config = |url: &str| Config {
        url: url.into(),
        key: KEY.into(),
        ca_cert: None,
    };
    for url in [
        "http://127.0.0.1:1",
        "https://127.0.0.1:1",
        "http://no such host",
    ] {
        let client = Client::new(&config(url)).unwrap();
        said.push(format!("{:?}", client.get::<Value>("/x").unwrap_err()));
    }
    said.append(&mut test.log.lock().unwrap());
    assert!(said.len() > 6, "{said:?}");
    assert!(said.iter().all(|line| !line.contains(KEY)), "{said:?}");
}

/// Sets its speed slowly.
struct Damaged(FakeDrive);

impl Drive for Damaged {
    fn read(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        self.0.read(lba, buf)
    }

    fn read_film(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        self.0.read_film(lba, buf)
    }

    fn set_slow(&mut self, _slow: bool) {
        thread::sleep(PAUSE);
    }
}

impl Device for Damaged {
    fn release(&mut self) {}

    fn state(&mut self) -> DriveState {
        DriveState::Ready
    }

    fn info(&mut self) -> Result<DiscInfo, ReadError> {
        Err(ReadError::Medium)
    }

    fn faults(&mut self) -> Faults {
        Faults::new()
    }
}

#[test]
fn a_disc_that_cannot_be_compared_is_the_same_only_by_its_volume_descriptors() {
    let test = Test::new(1);
    let mut info = FileDrive::open(test.disc.clone()).info().unwrap();
    let check = |lba: u64, sha256: &str| Check {
        lba,
        count: 40,
        sha256: sha256.into(),
    };
    let right = hex(&Sha256::digest(&test.data[100 * SECTOR..140 * SECTOR]));
    let mut drive = Damaged(FakeDrive {
        data: test.data.clone(),
        #[allow(clippy::single_range_in_vec_init)]
        bad: vec![20..70],
        #[allow(clippy::single_range_in_vec_init)]
        form2: vec![210..211],
        ..FakeDrive::default()
    });
    let mut same = |info: &DiscInfo, check: &[Check], volume| {
        same_disc(&mut drive, info, check, volume).unwrap()
    };
    assert!(same(&info, &[], None));
    assert!(same(&info, &[check(20, "x"), check(100, &right)], None));
    assert!(!same(&info, &[check(20, "x"), check(100, "x")], None));
    assert!(!same(&info, &[check(20, "x")], None));
    assert!(!same(&info, &[check(20, "x")], Some("v")));
    info.volume_sha256 = Some("v".into());
    assert!(same(&info, &[check(20, "x")], Some("v")));
    assert!(same(&info, &[check(200, "x")], Some("v")));
    assert!(!same(&info, &[check(20, "x")], Some("w")));
    assert!(!same(&info, &[check(20, "x")], None));
}

/// Video CD padding at the start of a disc: nothing corrects it, so a scratch reads differently every time.
struct Noisy(FakeDrive, u8);

impl Drive for Noisy {
    fn read(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        self.0.read(lba, buf)?;
        self.1 += 1;
        if lba == 0 {
            buf[5] = self.1;
        }
        Ok(())
    }

    fn read_film(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        self.0.read_film(lba, buf)
    }

    fn set_slow(&mut self, _slow: bool) {}
}

#[test]
fn padding_that_reads_differently_does_not_make_another_disc() {
    let test = Test::new(1);
    let mut info = FileDrive::open(test.disc.clone()).info().unwrap();
    info.volume_sha256 = Some("v".into());
    let mut drive = Noisy(
        FakeDrive {
            data: test.data.clone(),
            ..FakeDrive::default()
        },
        0,
    );
    let mut first = vec![0; 16 * SECTOR];
    drive.read(0, &mut first).unwrap();
    let check = |lba: u64, sha256: String| Check {
        lba,
        count: 16,
        sha256,
    };
    let padding = || check(0, hex(&Sha256::digest(&first)));
    let data = |lba: usize| {
        hex(&Sha256::digest(
            &test.data[lba * SECTOR..(lba + 16) * SECTOR],
        ))
    };
    let mut same = |check: &[Check], volume| same_disc(&mut drive, &info, check, volume).unwrap();
    assert!(same(&[padding(), check(16, data(16))], None));
    assert!(same(&[padding()], Some("v")), "by the volume descriptors");
    assert!(!same(&[padding()], Some("w")));
    assert!(
        !same(&[padding()], None),
        "nothing says that it is the same"
    );
    // another disc with the same name, even with the same descriptors
    assert!(!same(&[padding(), check(16, data(17))], Some("v")));
    assert!(!same(
        &[check(16, data(16)), check(100, data(101))],
        Some("v")
    ));
}

fn finishes(server: &Server) -> Vec<&Value> {
    let finish = |p: &&(String, Value)| p.0.ends_with("/finish");
    let all = server.posts.iter().filter(finish);
    all.map(|p| &p.1["outcome"]).collect()
}

#[test]
fn pause_keeps_the_wish_and_sends_no_finish() {
    let test = Test::new(40);
    test.run(|s| {
        if !s.puts.is_empty() {
            test.pause(true);
        }
        s.drive["error"] == "paused" && test.handles().now == 0
    });
    let server = test.server();
    assert!(finishes(&server).is_empty() && server.want.is_some());
    let good = server.discs[0].as_ref().unwrap().map.count(State::Good);
    assert!(good > 0 && good < server.sectors, "{good}");
}

/// The pause comes before the drive is opened for the run, and is over before the thread that reads notices.
#[test]
fn a_short_pause_before_the_first_sector_keeps_the_wish() {
    let test = Test::new(1);
    test.server().slow_maps = 1;
    let mut paused = false;
    test.run(|s| {
        if s.maps == 1 && !paused {
            paused = true;
            test.pause(true);
        }
        if s.drive["error"] == "paused" {
            test.pause(false);
        }
        s.finished("done")
    });
    assert_eq!(finishes(&test.server()), ["done"]);
    assert_eq!(test.handles().most, 1);
}

/// The menu says "Paused" at once, and then the drive has to be quiet, also while the server accepts a request and does not
/// answer. This pause is over before the session has seen it, which must not look like an unplugged drive.
#[test]
fn a_pause_reaches_the_drive_while_a_poll_hangs() {
    let test = Test::new(40);
    let mut step = 0;
    test.run(|s| {
        if step == 0 && !s.puts.is_empty() {
            (step, s.hang) = (1, true);
        } else if step == 1 && s.hanging > 0 {
            step = 2;
            test.pause(true);
        } else if step == 2 && test.handles().now == 0 {
            step = 3;
            test.pause(false);
            s.hang = false;
        }
        s.finished("done")
    });
    let server = test.server();
    assert_eq!((step, finishes(&server)), (3, vec![&json!("done")]));
    let sent: u64 = server.puts.iter().map(|(_, r)| r.end - r.start).sum();
    assert_eq!(sent, server.sectors);
}

#[test]
fn resume_reads_only_what_is_missing() {
    let test = Test::new(20);
    let mut paused = 0;
    test.run(|s| {
        if s.puts.len() == 1 && paused == 0 {
            paused = 1;
            test.pause(true);
        }
        if s.drive["error"] == "paused" && paused == 1 && test.handles().now == 0 {
            paused = 2;
            test.pause(false);
        }
        s.finished("done")
    });
    let server = test.server();
    assert_eq!((paused, finishes(&server)), (2, vec![&json!("done")]));
    assert!(server.discs[0].as_ref().unwrap().image == test.data);
    let sent: u64 = server.puts.iter().map(|(_, r)| r.end - r.start).sum();
    assert_eq!(sent, server.sectors);
}

#[test]
fn an_unplugged_drive_still_ends_the_run() {
    let test = Test::new(80); // takes longer than `BACK`
    test.run(|s| {
        if !s.puts.is_empty() {
            test.unplugged.store(true, Ordering::Relaxed);
        }
        s.want.is_none() && test.handles().now == 0
    });
    assert_eq!(finishes(&test.server()), ["drive_error"]);
}

#[test]
fn a_paused_agent_reports_its_drives_as_paused() {
    let test = Test::new(1);
    test.pause(true);
    test.run(|s| s.drive["error"] == "paused");
    let server = test.server();
    let drive = json!({"id": "d1", "model": "Drive", "state": "error", "disc_id": null, "pass": null, "lba": null,
        "bytes_per_s": null, "error": "paused"});
    assert_eq!((&server.drive, server.maps), (&drive, 0));
    assert!(test.statuses.lock().unwrap().iter().all(|s| s.paused));
}

#[test]
fn unpair_during_a_read_stops_within_one_read() {
    let test = Test::new(40);
    let over = test.session(|s| {
        if !s.puts.is_empty() {
            *test.config.lock().unwrap() = None;
        }
        false // it has to end by itself
    });
    assert!(matches!(over, Over::Changed));
    let server = test.server();
    assert!(finishes(&server).is_empty() && server.want.is_some());
    assert!(server.puts.len() < 10 && test.handles().now == 0);
}

#[test]
fn pairing_again_wakes_the_loop() {
    let test: &'static Test = Box::leak(Box::new(Test::new(1)));
    let config = test.config.lock().unwrap().take();
    // never ends, like the program
    thread::spawn(|| run(|| test.load(), || test.list(), test, REFUSED_PAUSE));
    let wait = |what: &str, done: &dyn Fn() -> bool| {
        let start = Instant::now();
        while !done() {
            assert!(start.elapsed() < Duration::from_secs(30), "{what}");
            thread::sleep(Duration::from_millis(5));
        }
    };
    let link = || test.statuses.lock().unwrap().last().map(|s| s.link.clone());
    wait("unpaired", &|| link() == Some(Link::Unpaired));
    *test.config.lock().unwrap() = config;
    wait("connected", &|| link() == Some(Link::Connected));
    *test.config.lock().unwrap() = None;
    wait("unpaired again", &|| link() == Some(Link::Unpaired));
    fs::remove_file(&test.disc).unwrap();
}

#[test]
fn a_read_with_bad_sectors_gives_one_notice_with_their_number() {
    let test = Test::new(8);
    fs::write(test.disc.with_extension("restless"), "").unwrap(); // sector 1000 does not read in the end
    test.run(|s| s.finished("done") && s.drive["state"] == "ready");
    let ended = Notice::ReadEnded {
        label: None,
        bad_sectors: 1,
    };
    assert_eq!(*test.notices.lock().unwrap(), [ended]);
    let statuses = test.statuses.lock().unwrap();
    let last = statuses.last().unwrap();
    assert!(last.damaged && last.drives[0].percent.is_none());
    let percent = statuses.iter().filter_map(|s| s.drives.first()?.percent);
    let percent: Vec<_> = percent.collect();
    assert!(
        percent.is_sorted() && percent.last() > Some(&50),
        "{percent:?}"
    );
}

#[test]
fn a_disc_taken_out_during_a_read_gives_one_notice() {
    let test = Test::new(40);
    test.run(|s| {
        if !s.puts.is_empty() {
            let _ = fs::remove_file(&test.disc);
        }
        s.finished("no_medium")
    });
    assert_eq!(*test.notices.lock().unwrap(), [Notice::DiscTakenOut]);
}

#[test]
fn the_key_is_in_no_status_and_no_notice() {
    let test = Test::new(8);
    test.server().trouble = vec![Trouble::DropTheRequest];
    test.run(|s| s.finished("done"));
    let (statuses, notices) = (test.statuses.lock().unwrap(), test.notices.lock().unwrap());
    assert!(statuses.len() > 1 && notices.len() == 1);
    assert!(!format!("{statuses:?} {notices:?}").contains(KEY));
}
