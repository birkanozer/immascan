//! `run`: tells the server what is in the drives and reads what it wants. The server owns the image, the sector map and
//! the wish, so a restart of either side needs nothing special here.
use std::cell::Cell;
use std::collections::{BTreeMap, HashMap};
use std::io;
#[cfg(not(windows))]
use std::sync::LazyLock;
use std::sync::{Condvar, Mutex, MutexGuard, PoisonError};
use std::thread;
use std::time::{Duration, Instant, SystemTime};

use ripper_core::SECTOR;
use ripper_core::drive::mmc::MmcDrive;
use ripper_core::drive::{self, Drive, DriveId, DriveState, FILM, ReadError};
use ripper_core::info::{DiscInfo, Track, TrackKind};
use ripper_core::map::{SectorMap, State};
use ripper_core::recover::{Control, Outcome, Progress, Region, Sink, SinkError, recover};
use ripper_desktop::{DriveLine, Link, Notice, Status};
use serde::{Deserialize, Serialize};
use serde_json::json;
use sha2::{Digest, Sha256};

use crate::client::{Client, Failure, PROTOCOL, VERSION, hex};
use crate::config::Config;
#[cfg(any(test, feature = "test-drive"))]
use crate::file_drive::FileDrive;

/// How often a drive is asked for a new disc.
const TICK: Duration = Duration::from_secs(2);
/// After a no that only a person can change: key revoked, agent too old, a disc description the server refused.
pub const REFUSED_PAUSE: Duration = Duration::from_secs(60);
const MAX_AWAY_PAUSE: Duration = Duration::from_secs(30);
/// A pause or another pairing is noticed after this long at most.
const LOOK: Duration = Duration::from_secs(1);
/// Between two reads this is long enough to put another disc into the drive.
const PAUSE: Duration = Duration::from_secs(if cfg!(test) { 1 } else { 3 });
/// So long a drive may be locked by another program, or missing after the computer slept, before that ends a read.
const BACK: Duration = Duration::from_millis(if cfg!(test) { 1000 } else { 30_000 });
const BACK_TRIES: u32 = 30;
/// Outcome of a run that was stopped, but not for a pause or the end of the session: the server takes what is still sent until it hears `finish`, and ignores the outcome of a
/// run that it stopped itself. That leaves a drive that was unplugged.
const STOPPED: &str = "drive_error";
const DONE: &str = "done";
/// Failed commands by operation code and reason, and how often.
pub type Faults = BTreeMap<String, u32>;
/// The server's limit.
const MAX_DRIVES: usize = 16;

/// What the agent runs in: a terminal, or the window of the desktop program. Nothing it is told holds the key.
pub trait Host: Sync {
    fn log(&self, line: &str);
    /// The user wants the drives left alone for now. Whoever pauses also raises `stops`, right after this.
    fn paused(&self) -> bool {
        false
    }
    /// Another number after every start of a pause and every pairing or unpairing: the drive threads from before it leave their
    /// drives for good, however short it was and although a request may hang. `paused` changes first.
    fn stops(&self) -> u64 {
        0
    }
    /// About once a second while a disc is read, and whenever something changed.
    fn status(&self, _: Status) {}
    fn notice(&self, _: Notice) {}
    /// Before the next try after a no, or while this computer is not paired. The window ends it early after pairing.
    fn rest(&self, d: Duration) {
        thread::sleep(d);
    }
}

pub trait Device: Drive {
    fn state(&mut self) -> DriveState;
    fn info(&mut self) -> Result<DiscInfo, ReadError>;
    /// Since the last call; for the log, the only trace of what a real drive says.
    fn faults(&mut self) -> Faults;
    /// Nothing to ask for a while: lets other programs at the drive, and knows the disc again at the next question.
    fn release(&mut self);
}

impl Device for MmcDrive {
    fn state(&mut self) -> DriveState {
        MmcDrive::state(self)
    }

    fn info(&mut self) -> Result<DiscInfo, ReadError> {
        MmcDrive::info(self)
    }

    fn faults(&mut self) -> Faults {
        std::mem::take(&mut self.faults)
    }

    fn release(&mut self) {
        MmcDrive::release(self);
    }
}

fn open(id: &DriveId) -> io::Result<Box<dyn Device>> {
    #[cfg(any(test, feature = "test-drive"))]
    if id.dev.is_file() {
        return Ok(Box::new(FileDrive::open(id.dev.clone())));
    }
    Ok(Box::new(drive::open(id)?))
}

/// An open drive, and what it was opened as; none while it is closed.
type Opened = Option<(DriveId, Box<dyn Device>)>;

/// A drive as `poll` reports it.
#[derive(Clone, Serialize)]
struct Report {
    id: String,
    model: String,
    state: DriveState,
    disc_id: Option<String>,
    pass: Option<u8>,
    lba: Option<u64>,
    bytes_per_s: Option<u64>,
    /// `no_permission`, `drive_error`, `paused` or a code of the server.
    error: Option<String>,
}

impl Report {
    fn new(id: &DriveId, state: DriveState, error: Option<&str>) -> Self {
        Self {
            id: id.id.clone(),
            model: id.model.clone(),
            state,
            disc_id: None,
            pass: None,
            lba: None,
            bytes_per_s: None,
            error: error.map(Into::into),
        }
    }
}

#[derive(Clone, PartialEq, Eq, Deserialize)]
struct Want {
    drive: String,
    disc_id: String,
    /// A new one for every press of Read. For a retry the server has already opened the bad ranges again, so
    /// `mode` makes no difference here.
    run: String,
}

#[derive(Deserialize)]
struct PollAnswer {
    want: Vec<Want>,
    poll_s: f64,
    gone: Vec<String>,
}

#[derive(Deserialize)]
struct DiscId {
    disc_id: String,
}

#[derive(Deserialize)]
struct MapAnswer {
    #[serde(flatten)]
    map: SectorMap,
    check: Vec<Check>,
    /// Of the record; null when no drive could read it yet.
    volume_sha256: Option<String>,
    /// The server takes the films of this disc. An older one does not say so, and gets zeros for them.
    #[serde(default)]
    films: bool,
}

/// Something the image already holds.
#[derive(Deserialize)]
struct Check {
    lba: u64,
    count: u64,
    sha256: String,
}

struct Slot {
    /// Where the drive is now: plugged in again it can have another device name.
    id: DriveId,
    report: Report,
    want: Option<Want>,
    /// Since when the drive is not listed, while it reads.
    missing: Option<Instant>,
    /// Of the disc that is read now.
    percent: Option<u8>,
    /// The last read left bad sectors, and the disc is still there.
    damaged: bool,
}

/// Why a session is over.
#[derive(Clone)]
enum Over {
    /// The server's no: its code, and the text for the log.
    Refused(String, String),
    /// Unpaired, or paired again.
    Changed,
}

#[derive(Default)]
struct Inner {
    drives: BTreeMap<String, Slot>,
    /// The server should hear about a drive before the next regular poll.
    news: bool,
    halt: Option<Over>,
}

/// What the poll thread and the drive threads share.
#[derive(Default)]
struct Shared {
    inner: Mutex<Inner>,
    changed: Condvar,
}

/// Runs until the process is stopped. `load` is asked again after every refusal, so pairing again is enough.
pub fn run(
    load: impl Fn() -> Result<Config, String>,
    list: impl Fn() -> Vec<DriveId>,
    host: &dyn Host,
    pause: Duration,
) -> ! {
    let mut last = String::new();
    loop {
        let client = load().and_then(|c| Client::new(&c).map(|client| (c, client)));
        let (link, why) = match client {
            Ok((config, client)) => match session(&config, &client, &load, &list, host) {
                Over::Refused(code, why) => (Link::Refused(code), why),
                Over::Changed => continue,
            },
            Err(e) => (Link::Unpaired, e),
        };
        host.status(Status {
            link,
            paused: host.paused(),
            drives: Vec::new(),
            damaged: false,
        });
        if why != last {
            host.log(&why);
            last = why;
        }
        host.rest(pause);
    }
}

/// Works for the server until it refuses this agent or `load` gives another configuration. No drive is read any more then.
fn session(
    config: &Config,
    client: &Client,
    load: &impl Fn() -> Result<Config, String>,
    list: &impl Fn() -> Vec<DriveId>,
    host: &dyn Host,
) -> Over {
    let shared = Shared::default();
    thread::scope(|scope| {
        let mut threads: HashMap<String, thread::ScopedJoinHandle<()>> = HashMap::new();
        let mut away = Backoff::default();
        let mut link = Link::Connecting;
        let mut stops = host.stops();
        loop {
            let found: Vec<_> = list().into_iter().take(MAX_DRIVES).collect();
            let before = std::mem::replace(&mut stops, host.stops());
            let paused = host.paused();
            if paused || stops != before {
                shared.release();
            }
            let reports = if paused {
                let report = |id| Report::new(id, DriveState::Error, Some("paused"));
                found.iter().map(report).collect()
            } else {
                shared.set_drives(&found);
                for id in found {
                    if threads.get(&id.id).is_none_or(|t| t.is_finished()) {
                        let watcher = Watcher {
                            shared: &shared,
                            client,
                            host,
                            stops,
                            id: id.id.clone(),
                            model: id.model,
                        };
                        threads.insert(id.id, scope.spawn(move || watcher.watch()));
                    }
                }
                shared.reports()
            };
            host.status(shared.status(&link, paused, &reports));
            let body =
                json!({"protocol": PROTOCOL, "version": VERSION, "drives": reports, "films": true});
            let was = link.clone();
            let wait = match client.post::<PollAnswer>("/api/agent/poll", &body) {
                Ok(answer) => {
                    if link != Link::Connected {
                        host.log("connected to ImmaScan");
                    }
                    (link, away) = (Link::Connected, Backoff::default());
                    let wait = Duration::from_secs_f64(answer.poll_s.clamp(0.1, 60.0));
                    shared.follow(answer);
                    wait
                }
                Err(Failure::Away(e)) => {
                    if link == Link::Connected || away == Backoff::default() {
                        host.log(&format!("cannot reach ImmaScan, trying again: {e}"));
                    }
                    link = Link::Away;
                    away.next()
                }
                Err(Failure::Refused(status, code)) => {
                    shared.refused(status, &code);
                    Duration::ZERO
                }
            };
            if link != was {
                host.status(shared.status(&link, paused, &reports));
            }
            let until = Instant::now() + wait;
            loop {
                let left = until.saturating_duration_since(Instant::now());
                let news = shared.rest(left.min(LOOK));
                if load().ok().as_ref() != Some(config) {
                    shared.halt(Over::Changed);
                }
                if let Some(over) = shared.lock().halt.clone() {
                    return over;
                }
                if news || left <= LOOK || host.paused() != paused || host.stops() != stops {
                    break;
                }
            }
        }
    })
}

fn refusal(status: u16, code: &str) -> String {
    match code {
        "agent_unknown" => "ImmaScan does not know this computer any more (it was removed there); nothing is read. \
             To use it again: immascan-ripper pair ADDRESS CODE"
            .into(),
        "agent_outdated" => format!("ImmaScan needs another version of immascan-ripper than {VERSION}; nothing is read"),
        "agent_not_local" => "ImmaScan accepts disc readers from the local network only; nothing is read".into(),
        _ => format!("ImmaScan refused this computer ({status}: {code}); nothing is read"),
    }
}

/// 1, 2, 4 ... 30 s.
#[derive(Default, PartialEq, Eq)]
struct Backoff(u32);

impl Backoff {
    fn next(&mut self) -> Duration {
        self.0 += 1;
        MAX_AWAY_PAUSE.min(Duration::from_secs(1 << (self.0 - 1).min(5)))
    }
}

impl Shared {
    fn lock(&self) -> MutexGuard<'_, Inner> {
        self.inner.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn halt(&self, over: Over) {
        self.lock().halt.get_or_insert(over);
        self.changed.notify_all();
    }

    fn refused(&self, status: u16, code: &str) {
        self.halt(Over::Refused(code.into(), refusal(status, code)));
    }

    /// Forgets every drive; the threads that `Host::stops` sent away close them.
    fn release(&self) {
        let mut inner = self.lock();
        inner.drives.clear();
        inner.news = false; // of the drives that are gone from here
        drop(inner);
        self.changed.notify_all();
    }

    fn status(&self, link: &Link, paused: bool, reports: &[Report]) -> Status {
        let inner = self.lock();
        let line = |r: &Report| DriveLine {
            model: r.model.clone(),
            state: r.state,
            percent: inner.drives.get(&r.id).and_then(|s| s.percent),
        };
        Status {
            link: link.clone(),
            paused,
            drives: reports.iter().map(line).collect(),
            damaged: inner.drives.values().any(|s| s.damaged),
        }
    }

    fn set_drives(&self, found: &[DriveId]) {
        let mut inner = self.lock();
        inner.drives.retain(|id, slot| {
            if found.iter().any(|f| f.id == *id) {
                slot.missing = None;
                return true;
            }
            // Back late after the computer slept? One that was pulled out ends its read by itself.
            slot.report.state == DriveState::Reading
                && slot.missing.get_or_insert_with(Instant::now).elapsed() < BACK
        });
        for f in found {
            let slot = inner.drives.entry(f.id.clone()).or_insert_with(|| Slot {
                id: f.clone(),
                report: Report::new(f, DriveState::Loading, None),
                want: None,
                missing: None,
                percent: None,
                damaged: false,
            });
            slot.id = f.clone();
        }
    }

    fn reports(&self) -> Vec<Report> {
        let mut inner = self.lock();
        inner.news = false;
        inner.drives.values().map(|s| s.report.clone()).collect()
    }

    fn follow(&self, answer: PollAnswer) {
        for slot in self.lock().drives.values_mut() {
            // a disc that waits for this drive must not hide the one that is in it
            let here = answer.want.iter().filter(|w| w.drive == slot.report.id);
            slot.want = here
                .min_by_key(|w| Some(&w.disc_id) != slot.report.disc_id.as_ref())
                .cloned();
            if slot
                .report
                .disc_id
                .as_ref()
                .is_some_and(|id| answer.gone.contains(id))
            {
                slot.report.disc_id = None;
            }
        }
        self.changed.notify_all();
    }

    /// The poll thread's pause: ends early when a drive has news, which it returns, or the session is over.
    fn rest(&self, wait: Duration) -> bool {
        let quiet = |inner: &mut Inner| !inner.news && inner.halt.is_none();
        let (inner, _) = self
            .changed
            .wait_timeout_while(self.lock(), wait, quiet)
            .unwrap_or_else(PoisonError::into_inner);
        inner.news
    }
}

/// One drive's thread.
struct Watcher<'a> {
    shared: &'a Shared,
    client: &'a Client,
    host: &'a dyn Host,
    stops: u64,
    id: String,
    model: String,
}

/// How one attempt at a disc ended.
enum End {
    /// Read to the end; this many sectors are bad.
    Done(u64),
    Broken,
    Stopped,
    /// The disc has the same table of contents as the record, but other data; the record it got.
    OtherDisc(String),
    /// The disc of the run is not in the drive any more.
    TakenOut,
    /// It is a Video CD, which was not reported.
    VideoCd,
    /// Nobody watched the drive for a while, or it says that its disc changed: the next attempt looks what is in it.
    Unsure,
}

/// A read: sector, bytes. What makes a drive announce its disc again fails from the second strike on without asking the drive, or
/// every attempt would end there.
type Strikes = HashMap<(u64, usize), u32>;
/// Stands for the command that sets the speed.
const SPEED: (u64, usize) = (0, 0);

/// What the attempts of one run leave to the next one.
#[derive(Default)]
struct Notes {
    strikes: Strikes,
    faults: Faults,
}

impl Watcher<'_> {
    fn watch(&self) {
        let mut device: Opened = None;
        let mut asked = false; // did `device` answer since it was opened?
        let mut disc: Option<(DiscInfo, String)> = None;
        let mut over = None; // the last run that ended here; the server may still name it once
        let mut away = Backoff::default();
        while let Some(id) = self.slot(|s| s.id.clone()) {
            device = device.filter(|(opened, _)| *opened == id);
            let Some((_, drive)) = device.as_mut() else {
                match open(&id) {
                    Ok(d) => {
                        device = Some((id, d));
                        asked = false;
                    }
                    Err(e) => {
                        self.cannot_open(&id, &e);
                        self.rest(TICK, |_| true);
                    }
                }
                continue;
            };
            let state = drive.state();
            if std::mem::replace(&mut asked, true) && state == DriveState::Error {
                // unplugged and back, or another program has it: a new handle tells
                self.log_faults(&drive.faults());
                device = None;
                continue;
            }
            let info = (state == DriveState::Ready)
                .then(|| drive.info().ok())
                .flatten();
            let Some(info) = info else {
                disc = None;
                let error = (state == DriveState::Error).then_some("drive_error");
                let disc = match state {
                    DriveState::Unsupported | DriveState::Encrypted => drive.info().ok(),
                    _ => None,
                };
                let faults = drive.faults();
                if self.report(state, None, error) {
                    let disc = disc.map_or(String::new(), |d| format!(", {}", describe(&d)));
                    self.log(&(format!("{state:?}").to_lowercase() + &disc));
                    self.log_faults(&faults);
                }
                if error.is_some() {
                    device = None; // plugged in again it is another device
                }
                if let Some((_, drive)) = &mut device {
                    drive.release();
                }
                self.rest(TICK, |_| true);
                continue;
            };
            drive.release(); // a read opens it anew
            let known = disc.as_ref().filter(|(i, id)| {
                same_description(i, &info)
                    && self.slot(|s| s.report.disc_id.as_ref() == Some(id)) == Some(true)
            });
            if known.is_none() {
                match self
                    .client
                    .post("/api/agent/discs", &json!({"drive": self.id, "info": info}))
                {
                    Ok(DiscId { disc_id }) => {
                        away = Backoff::default();
                        self.report(DriveState::Ready, Some(&disc_id), None);
                        self.log(&format!("disc {disc_id}: {}", describe(&info)));
                        self.log_faults(&drive.faults());
                        disc = Some((info, disc_id));
                    }
                    Err(Failure::Away(e)) => {
                        if away == Backoff::default() {
                            self.log(&format!("cannot report the disc, trying again: {e}"));
                        }
                        self.rest(away.next(), |_| true);
                    }
                    Err(Failure::Refused(status, code)) => {
                        self.refused(status, &code);
                        self.report(DriveState::Error, None, Some(&code));
                        self.rest(REFUSED_PAUSE, |_| true);
                    }
                }
                continue;
            }
            let Some(want) = self.slot(|s| s.due(over.as_ref())).flatten() else {
                self.rest(TICK, |s| s.due(over.as_ref()).is_none());
                continue;
            };
            self.report(DriveState::Reading, Some(&want.disc_id), None);
            let mut notes = Notes::default();
            let id = self.read_disc(&mut device, &info, &want, &mut notes);
            self.log_faults(&notes.faults);
            over = Some(want.run);
            if id.is_some() {
                self.report(DriveState::Ready, id.as_deref(), None);
            } else {
                // for one poll: the server then forgets what it knew of the disc in this drive
                self.report(DriveState::Loading, None, None);
                self.rest(TICK, |_| true);
            }
            disc = id.map(|id| (info, id));
        }
    }

    /// One run, to its end. Returns the disc's record, if it still has one.
    fn read_disc(
        &self,
        device: &mut Opened,
        info: &DiscInfo,
        want: &Want,
        notes: &mut Notes,
    ) -> Option<String> {
        self.log(&format!("reading disc {}", want.disc_id));
        let mut away = Backoff::default();
        loop {
            let end = self.attempt(device, info, want, &mut notes.strikes);
            if let Some((_, drive)) = device {
                drive.release();
                for (fault, n) in drive.faults() {
                    *notes.faults.entry(fault).or_default() += n;
                }
            }
            match end {
                Ok(End::Unsure) => away = Backoff::default(),
                Ok(End::OtherDisc(id)) => {
                    self.log(&format!(
                        "this is another disc than {}, it is now {id}",
                        want.disc_id
                    ));
                    return Some(id);
                }
                Ok(End::Stopped) => {
                    self.log("stopped");
                    self.finish(want, STOPPED);
                    break;
                }
                Ok(End::TakenOut) => {
                    self.log(&format!(
                        "disc {} is not in the drive any more",
                        want.disc_id
                    ));
                    if !self.left() {
                        self.host.notice(Notice::DiscTakenOut);
                    }
                    self.finish(want, "no_medium");
                    return None;
                }
                Ok(End::VideoCd) => {
                    self.log(&format!(
                        "disc {} is a Video CD, which did not show before: read it again",
                        want.disc_id
                    ));
                    self.finish(want, "no_medium");
                    return None;
                }
                // stopped, or given to another drive, before the last chunk arrived
                Err(Failure::Refused(409, _)) => {
                    self.log("stopped");
                    self.finish(want, STOPPED);
                    break;
                }
                Ok(End::Done(bad_sectors)) => {
                    self.log("finished: done");
                    self.set_damaged(bad_sectors > 0);
                    self.host.notice(Notice::ReadEnded {
                        label: info.label.clone(),
                        bad_sectors,
                    });
                    self.finish(want, DONE);
                    break;
                }
                Ok(End::Broken) => {
                    self.log("finished: drive_error");
                    self.finish(want, "drive_error");
                    break;
                }
                Err(Failure::Away(e)) => {
                    if away == Backoff::default() {
                        self.log(&format!("cannot reach ImmaScan, trying again: {e}"));
                    }
                    self.rest(away.next(), |s| s.wants(want));
                    if !self.wanted(want) {
                        return None; // maybe the lost answer named another record for this disc
                    }
                }
                Err(Failure::Refused(status, code)) => {
                    self.log(&format!("ended by ImmaScan: {code}"));
                    self.refused(status, &code);
                    match status {
                        404 => return None,         // deleted
                        401 | 403 | 426 | 507 => {} // the server has ended the run itself
                        _ => self.finish(want, "drive_error"),
                    }
                    break;
                }
            }
        }
        Some(want.disc_id.clone())
    }

    fn attempt(
        &self,
        device: &mut Opened,
        known: &DiscInfo,
        want: &Want,
        strikes: &mut Strikes,
    ) -> Result<End, Failure> {
        // First, since the answer may take long, and the drive rests while the server is away.
        let path = format!("/api/agent/discs/{}", want.disc_id);
        let MapAnswer {
            mut map,
            check,
            volume_sha256,
            films,
        } = self.client.get(&format!("{path}/map"))?;
        // Nobody watched the drive until now, and an open drive goes on with the description it has if the kernel took the
        // notice of a disc change.
        // What it says now counts from here on: it may no longer read a volume hash that `known` has.
        let (drive, info) = match self.describe_again(device, want) {
            // The drive reads these tracks as zeros, and the server would take them for the files: it has to hear of it first.
            Ok((_, now)) if video_tracks(&now) > video_tracks(known) => {
                return Ok(End::VideoCd);
            }
            Ok((drive, now)) if same_description(known, &now) => (drive, now),
            Ok(_) | Err(ReadError::NoMedium | ReadError::Changed) => return Ok(End::TakenOut),
            Err(ReadError::Medium | ReadError::Form2 { .. }) => {
                return Ok(self.broken("the table of contents does not read"));
            }
            Err(ReadError::Device(e)) => return Ok(self.broken(&e)),
        };
        if map.sectors() != info.sectors {
            return Err(Failure::Refused(200, "map_invalid".into()));
        }
        let paused = Cell::new(false);
        let mut drive = Watched {
            drive: &mut **drive,
            clock: &clock,
            seen: SystemTime::now(),
            paused: &paused,
            strikes,
            suspect: None,
            log: &|text| self.log(text),
        };
        match same_disc(&mut drive, &info, &check, volume_sha256.as_deref()) {
            Ok(true) => {}
            Err(ReadError::Changed) => return Ok(End::Unsure),
            Ok(false) => {
                let body = json!({"drive": self.id, "info": info});
                let DiscId { disc_id } = self.client.post(&format!("{path}/mismatch"), &body)?;
                return Ok(End::OtherDisc(disc_id));
            }
            Err(ReadError::Device(e)) => return Ok(self.broken(&e)),
            Err(_) => return Ok(End::TakenOut),
        }
        let regions = if films {
            film_regions(known, &info)
        } else {
            info.regions(false)
        };
        let mut sink = HttpSink {
            watcher: self,
            want,
            path,
            paused: &paused,
            sectors: map.sectors(),
            tried: map.count(State::Good) + map.count(State::Bad),
            failure: None,
        };
        let outcome = recover(&mut drive, &mut map, &regions, &mut sink);
        if let Some(failure) = sink.failure {
            return Err(failure);
        }
        Ok(match outcome {
            Outcome::Done => End::Done(map.count(State::Bad)),
            Outcome::Stopped => End::Stopped,
            Outcome::Changed => End::Unsure,
            Outcome::NoMedium => End::TakenOut,
            Outcome::Device(e) => self.broken(&e),
            Outcome::Sink(e) => return Err(Failure::Away(e.0)),
        })
    }

    /// Opens the drive anew, for some time also one that is locked, missing or spins up. The old handle goes first, since macOS
    /// allows only one; without a new one `watch` goes on as with a drive that never opened.
    fn describe_again<'d>(
        &self,
        device: &'d mut Opened,
        want: &Want,
    ) -> Result<(&'d mut Box<dyn Device>, DiscInfo), ReadError> {
        *device = None;
        let mut opened = None;
        let mut why = ReadError::Changed;
        for _ in 0..BACK_TRIES {
            // asked every time: it may be back under another device name
            let id = self.slot(|s| s.wants(want).then(|| s.id.clone())).flatten();
            let id = id.ok_or_else(|| ReadError::Device("stopped or unplugged".into()))?;
            let now = opened
                .take()
                .map_or_else(|| open(&id).map(|drive| (id, drive)), Ok::<_, io::Error>);
            let error = match now {
                Err(e) => e.to_string(),
                Ok(mut now) => match now.1.info() {
                    Err(ReadError::Changed) => {
                        opened = Some(now);
                        self.rest(BACK / BACK_TRIES, |s| s.wants(want));
                        continue;
                    }
                    Err(ReadError::Device(e)) => e,
                    other => return other.map(|info| (&mut device.insert(now).1, info)),
                },
            };
            if why == ReadError::Changed {
                self.log(&format!("cannot ask the drive, trying again: {error}"));
            }
            why = ReadError::Device(error);
            self.rest(BACK / BACK_TRIES, |s| s.wants(want));
        }
        *device = opened; // what it said is for the log
        Err(why)
    }

    fn broken(&self, error: &str) -> End {
        self.log(&format!("the drive failed: {error}"));
        End::Broken
    }

    /// Until it arrived, or the server wants nothing more: it would show the disc as being read for ever.
    /// After a pause or the end of the session only a finished disc is news: anything else would end the user's wish, which
    /// waits for this drive.
    fn finish(&self, want: &Want, outcome: &str) {
        if outcome != DONE && self.left() {
            return;
        }
        let path = format!("/api/agent/discs/{}/finish", want.disc_id);
        let body = json!({"run": want.run, "outcome": outcome});
        let mut away = Backoff::default();
        loop {
            match self.client.tell(&path, &body) {
                Err(Failure::Away(_)) if self.wanted(want) => {
                    self.rest(away.next(), |s| s.wants(want));
                }
                Err(Failure::Refused(status, code)) => return self.refused(status, &code),
                _ => return,
            }
        }
    }

    /// A no that is about this computer, not about the disc, ends everything.
    fn refused(&self, status: u16, code: &str) {
        if matches!(status, 401 | 403 | 426) {
            self.shared.refused(status, code);
        }
    }

    /// Must this thread leave its drive, for a reason that has nothing to do with the drive?
    fn left(&self) -> bool {
        self.left_in(&self.shared.lock())
    }

    fn left_in(&self, inner: &Inner) -> bool {
        inner.halt.is_some() || self.host.paused() || self.host.stops() != self.stops
    }

    /// `f` of this drive; none when it is unplugged, given up for a pause, or the session is over.
    fn slot<T>(&self, f: impl FnOnce(&Slot) -> T) -> Option<T> {
        let inner = self.shared.lock();
        if self.left_in(&inner) {
            return None;
        }
        inner.drives.get(&self.id).map(f)
    }

    fn wanted(&self, want: &Want) -> bool {
        self.slot(|s| s.wants(want)) == Some(true)
    }

    /// Sleeps while `quiet` holds, the drive is there and the session goes on, at most for `wait`.
    fn rest(&self, wait: Duration, quiet: impl Fn(&Slot) -> bool) {
        let shared = self.shared;
        let sleep = |inner: &mut Inner| {
            !self.left_in(inner) && inner.drives.get(&self.id).is_some_and(&quiet)
        };
        drop(
            shared
                .changed
                .wait_timeout_while(shared.lock(), wait, sleep),
        );
    }

    /// Returns whether that was news, which the server then gets at once.
    fn report(&self, state: DriveState, disc_id: Option<&str>, error: Option<&str>) -> bool {
        let mut inner = self.shared.lock();
        let paused = self.host.stops() != self.stops; // the drive may have a new thread already
        let Some(slot) = inner.drives.get_mut(&self.id).filter(|_| !paused) else {
            return false;
        };
        let old = slot.report.clone();
        slot.report = Report {
            state,
            disc_id: disc_id.map(Into::into),
            error: error.map(Into::into),
            pass: None,
            lba: None,
            bytes_per_s: None,
            ..old.clone()
        };
        slot.percent = None;
        slot.damaged &= state == DriveState::Ready;
        let new = &slot.report;
        let news = (old.state, &old.disc_id, &old.error) != (new.state, &new.disc_id, &new.error);
        if news {
            inner.news = true;
            self.shared.changed.notify_all();
        }
        news
    }

    fn set_damaged(&self, damaged: bool) {
        let mut inner = self.shared.lock();
        if !self.left_in(&inner)
            && let Some(slot) = inner.drives.get_mut(&self.id)
        {
            slot.damaged = damaged;
        }
    }

    fn cannot_open(&self, id: &DriveId, e: &io::Error) {
        let denied = e.kind() == io::ErrorKind::PermissionDenied;
        let code = if denied {
            "no_permission"
        } else {
            "drive_error"
        };
        if self.report(DriveState::Error, None, Some(code)) {
            let hint = match denied {
                true if cfg!(windows) => {
                    "; either another program uses it, which is tried again, or you must sign in at the computer itself, not over Remote Desktop"
                }
                true => "; the user must be in the drive's group (cdrom)",
                false => "",
            };
            self.log(&format!("cannot open {}: {e}{hint}", id.dev.display()));
        }
    }

    fn log_faults(&self, faults: &Faults) {
        if !faults.is_empty() {
            let faults: Vec<_> = faults.iter().map(|(f, n)| format!("{f} x{n}")).collect();
            self.log(&format!("the drive said: {}", faults.join(", ")));
        }
    }

    fn log(&self, text: &str) {
        self.host.log(&format!("{}: {text}", self.model));
    }
}

impl Slot {
    /// What to read now: wanted, in this drive, and not `over`.
    fn due(&self, over: Option<&String>) -> Option<Want> {
        self.want
            .clone()
            .filter(|w| Some(&w.disc_id) == self.report.disc_id.as_ref() && Some(&w.run) != over)
    }

    fn wants(&self, want: &Want) -> bool {
        self.want.as_ref() == Some(want)
    }
}

/// For the log.
fn describe(d: &DiscInfo) -> String {
    let tracks: Vec<_> = d
        .tracks
        .iter()
        .map(|t| format!("{} {:?}", t.n, t.kind))
        .collect();
    let hash = if d.volume_sha256.is_some() {
        "with"
    } else {
        "without"
    };
    format!(
        "{:?}, {} sectors, {} session(s), tracks: {}, label {:?}, {hash} volume hash",
        d.media,
        d.sectors,
        d.sessions.len(),
        tracks.join(", "),
        d.label.as_deref().unwrap_or_default(),
    )
}

fn video_tracks(d: &DiscInfo) -> usize {
    let video = |t: &&Track| t.kind == TrackKind::VideoCd;
    d.tracks.iter().filter(video).count()
}

/// What to read of a disc with films. The sector that tells their tracks from data may not read every time: a film that `known`
/// has and the drive does not see now is left out, as data all of it would fail.
fn film_regions(known: &DiscInfo, now: &DiscInfo) -> Vec<Region> {
    let is_film = |d: &DiscInfo, lba| {
        let mut tracks = d.tracks.iter();
        tracks.any(|t| t.lba == lba && t.kind == TrackKind::VideoCd)
    };
    let mut all = now.clone();
    for t in all.tracks.iter_mut().filter(|t| is_film(known, t.lba)) {
        t.kind = TrackKind::VideoCd;
    }
    let mut regions = all.regions(true);
    regions.retain(|r| r.unit != FILM || is_film(now, r.range.start));
    regions
}

/// Can these be the same disc? On a damaged one the volume descriptors do not read every time, nor the sector that tells a
/// video CD track from a data track.
fn same_description(a: &DiscInfo, b: &DiscInfo) -> bool {
    let tracks = |d: &DiscInfo| -> Vec<_> {
        let audio = |t: &Track| t.kind == TrackKind::Audio;
        d.tracks
            .iter()
            .map(|t| (t.n, t.lba, t.sectors, audio(t)))
            .collect()
    };
    let volumes = a.volume_sha256.as_ref().zip(b.volume_sha256.as_ref());
    (a.media, a.sectors, &a.sessions) == (b.media, b.sectors, &b.sessions)
        && tracks(a) == tracks(b)
        && volumes.is_none_or(|(a, b)| a == b)
}

/// Does the disc hold what the image already has of it? Two discs can have the same table of contents. `volume` is the hash
/// the record has.
fn same_disc(
    drive: &mut dyn Drive,
    info: &DiscInfo,
    check: &[Check],
    volume: Option<&str>,
) -> Result<bool, ReadError> {
    const BLOCK: u64 = 32;
    let mut buf = vec![0; BLOCK as usize * SECTOR];
    let mut compared = check.is_empty();
    'ranges: for c in check {
        let (mut lba, end) = (c.lba, c.lba.saturating_add(c.count).min(info.sectors));
        let mut sum = Sha256::new();
        while lba < end {
            let count = BLOCK.min(end - lba);
            let part = &mut buf[..count as usize * SECTOR];
            match drive.read(lba, part) {
                Ok(()) => sum.update(part),
                // this drive cannot tell
                Err(ReadError::Medium | ReadError::Form2 { .. }) => continue 'ranges,
                Err(e) => return Err(e),
            }
            lba += count;
        }
        if hex(&sum.finalize()) != c.sha256 {
            if info.system_area(c.lba, c.count) {
                continue; // the same disc may read differently there
            }
            return Ok(false);
        }
        compared = true;
    }
    // Nothing could be compared: the volume descriptors have to do. Without them it counts as another disc, since
    // two discs mixed in one image are worse than one disc in two.
    Ok(compared || volume.is_some() && volume == info.volume_sha256.as_deref())
}

/// The drive during one attempt. After a pause its disc may be another one without the drive saying so, so nothing is read
/// any more: the attempt ends with `Changed`, and the next one looks at the disc.
struct Watched<'a> {
    drive: &'a mut dyn Drive,
    /// `clock`, but for the tests.
    clock: &'a dyn Fn() -> (SystemTime, Duration),
    /// The last time it answered, by the clock that goes on while the computer sleeps.
    seen: SystemTime,
    paused: &'a Cell<bool>,
    strikes: &'a mut Strikes,
    /// The command before this one, if it may be why the drive announces its disc.
    suspect: Option<(u64, usize)>,
    log: &'a dyn Fn(&str),
}

/// The clock that goes on while the computer sleeps, and how long the computer was awake since some start.
fn clock() -> (SystemTime, Duration) {
    #[cfg(windows)]
    let awake = ripper_desktop::awake(); // `Instant` goes on in its sleep there, unlike on Linux
    #[cfg(not(windows))]
    let awake = {
        static START: LazyLock<Instant> = LazyLock::new(Instant::now);
        START.elapsed()
    };
    (SystemTime::now(), awake)
}

impl Watched<'_> {
    /// None after a pause. Setting the speed counts as an answer too: on some drives it takes seconds.
    fn ask<T>(&mut self, command: impl FnOnce(&mut dyn Drive) -> T) -> Option<T> {
        // a clock that was set back says nothing
        let between = |a: SystemTime, b: SystemTime| b.duration_since(a).unwrap_or(PAUSE);
        let (start, awake) = (self.clock)();
        if self.paused.get() || between(self.seen, start) >= PAUSE {
            self.paused.set(true);
            return None;
        }
        let answer = command(self.drive);
        let (end, awake_then) = (self.clock)();
        // a damaged spot takes long too, but only a computer that slept makes the clocks differ
        if between(start, end).saturating_sub(awake_then.saturating_sub(awake)) >= PAUSE {
            self.paused.set(true);
            return None;
        }
        self.seen = end;
        Some(answer)
    }
}

impl Watched<'_> {
    /// One read; `this` names it: the first sector and the bytes.
    fn guard(
        &mut self,
        this: (u64, usize),
        command: impl FnOnce(&mut dyn Drive) -> Result<(), ReadError>,
    ) -> Result<(), ReadError> {
        if self.strikes.get(&this).is_some_and(|n| *n > 1) {
            return Err(ReadError::Medium);
        }
        let result = self.ask(command);
        match &result {
            Some(Err(ReadError::Changed)) => {
                // A drive that hung on a bad spot announces the disc at the next command. Without such a spot this read may
                // be the reason or not: it gets another chance.
                let (cause, strikes) = self.suspect.map_or((this, 1), |s| (s, 2));
                *self.strikes.entry(cause).or_default() += strikes;
                let cause = match cause {
                    SPEED => "setting the speed".into(),
                    (lba, bytes) => {
                        // a read is far shorter than the 1 MB where both sizes fit
                        let unit = if bytes % SECTOR == 0 { SECTOR } else { FILM };
                        format!("reading {} sector(s) at {lba}", bytes / unit)
                    }
                };
                (self.log)(&format!(
                    "the drive announced a disc after {cause}; looking what is in it"
                ));
            }
            Some(Err(ReadError::Medium)) => self.suspect = Some(this),
            _ => self.suspect = None,
        }
        result.unwrap_or(Err(ReadError::Changed))
    }
}

impl Drive for Watched<'_> {
    fn read(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        self.guard((lba, buf.len()), |drive| drive.read(lba, buf))
    }

    fn read_film(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError> {
        self.guard((lba, buf.len()), |drive| drive.read_film(lba, buf))
    }

    fn set_slow(&mut self, slow: bool) {
        // shortcut: blamed for a bad spot at the very next read the drive stays fast, tell them apart if real discs show it
        if !self.strikes.contains_key(&SPEED) {
            self.ask(|drive| drive.set_slow(slow));
            self.suspect.get_or_insert(SPEED);
        }
    }
}

/// Sends what `recover` finds. While the server is away it tries the same again: a sector of a damaged disc may not read a
/// second time.
struct HttpSink<'a> {
    watcher: &'a Watcher<'a>,
    want: &'a Want,
    path: String,
    paused: &'a Cell<bool>,
    sectors: u64,
    /// Good and bad ones.
    tried: u64,
    /// The end of the attempt.
    failure: Option<Failure>,
}

impl HttpSink<'_> {
    fn send<T>(&mut self, call: impl Fn(&Client) -> Result<T, Failure>) -> Result<(), SinkError> {
        let mut away = Backoff::default();
        while self.failure.is_none() {
            // asked before the call: what is in hand at a stop is still taken, so it gets one more try
            let wanted = self.watcher.wanted(self.want);
            match call(self.watcher.client) {
                Ok(_) => return Ok(()),
                Err(Failure::Away(e)) if wanted => {
                    self.paused.set(true);
                    if away == Backoff::default() {
                        self.watcher.log(&format!("cannot send, trying again: {e}"));
                    }
                    self.watcher.rest(away.next(), |s| s.wants(self.want));
                }
                Err(failure) => self.failure = Some(failure),
            }
        }
        Err(SinkError(format!("{:?}", self.failure)))
    }
}

impl Sink for HttpSink<'_> {
    fn good(&mut self, lba: u64, unit: usize, data: &[u8]) -> Result<(), SinkError> {
        let kind = if unit == FILM { "films" } else { "sectors" };
        let path = format!("{}/{kind}/{lba}", self.path);
        self.send(|client| client.put(&path, data))?;
        self.tried += (data.len() / unit) as u64;
        Ok(())
    }

    fn mark(&mut self, ranges: &[(u64, u64, State)]) -> Result<(), SinkError> {
        let path = format!("{}/marks", self.path);
        let body = json!({"ranges": ranges});
        self.send(|client| client.tell(&path, &body))?;
        let bad = ranges.iter().filter(|(_, _, state)| *state == State::Bad);
        self.tried += bad.map(|(_, count, _)| count).sum::<u64>();
        Ok(())
    }

    fn progress(&mut self, p: Progress) -> Control {
        let mut inner = self.watcher.shared.lock();
        let left = self.watcher.left_in(&inner);
        match inner.drives.get_mut(&self.watcher.id) {
            Some(slot) if !left && slot.wants(self.want) => {
                slot.report.pass = Some(p.pass);
                slot.report.lba = Some(p.lba);
                slot.report.bytes_per_s = Some(p.bytes_per_s);
                let percent = self.tried * 100 / self.sectors.max(1);
                slot.percent = Some(percent.min(100) as u8);
                Control::Continue
            }
            _ => Control::Stop,
        }
    }
}

#[cfg(test)]
#[path = "agent_tests.rs"]
mod tests;
