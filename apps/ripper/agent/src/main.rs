// or Windows opens a black console window next to the program's own
#![cfg_attr(all(windows, not(test)), windows_subsystem = "windows")]

use std::path::PathBuf;
use std::process::ExitCode;
use std::{env, fs};

use ripper_core::drive;
use serde_json::json;

mod agent;
mod client;
mod config;
#[cfg(any(test, feature = "test-drive"))]
mod file_drive;
mod index_cmd;
#[cfg(any(windows, test))]
mod tray;

use client::{Client, Failure, PROTOCOL, VERSION};
use config::Config;

const USAGE: &str = "\
Reads CDs and DVDs for ImmaScan.

  immascan-ripper pair ADDRESS CODE [--ca-cert FILE]
      connects this computer; the code is in ImmaScan under Settings > Disc readers.
      ADDRESS is what the browser shows, http://<server>:8470 on most installs
      --ca-cert: the CA certificate (PEM) of an https address with its own CA
  immascan-ripper run
      waits for ImmaScan to ask for a disc; everything else happens there
  immascan-ripper index IMAGE MAP DISC
      lists the files of a disc image (used by the server)
  immascan-ripper --version";

fn main() -> ExitCode {
    let args: Vec<String> = env::args().skip(1).collect();
    #[cfg(windows)]
    {
        if args.is_empty() {
            return match tray::run() {
                Ok(()) => ExitCode::SUCCESS,
                Err(_) => ExitCode::FAILURE, // it is in the log
            };
        }
        ripper_desktop::attach_console();
    }
    let words: Vec<&str> = args.iter().map(String::as_str).collect();
    let result = match words[..] {
        ["pair", address, code] => pair_command(address, code, None),
        ["pair", address, code, "--ca-cert", file] | ["pair", "--ca-cert", file, address, code] => {
            pair_command(address, code, Some(file))
        }
        ["run"] => run(),
        ["index", ..] => return index_cmd::run(&args[1..]),
        ["--version"] => {
            println!("immascan-ripper {VERSION}");
            Ok(())
        }
        ["--help" | "-h"] => {
            println!("{USAGE}");
            Ok(())
        }
        _ => {
            eprintln!("{USAGE}");
            return ExitCode::from(2);
        }
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{e}");
            ExitCode::FAILURE
        }
    }
}

fn pair_command(address: &str, code: &str, ca_file: Option<&str>) -> Result<(), String> {
    let read = |f| fs::read_to_string(f).map_err(|e| format!("{f}: {e}"));
    let config = Config {
        url: config::server_url(address, ca_file.is_some())?,
        key: String::new(),
        ca_cert: ca_file.map(read).transpose()?,
    };
    let url = config.url.clone();
    let name = pair(config, code).map_err(|e| match e {
        PairError::Here(e) => e,
        PairError::Server(Failure::Away(e)) => format!("cannot reach ImmaScan at {url}: {e}"),
        PairError::Server(Failure::Refused(_, code)) => match code.as_str() {
            "pairing_code_invalid" => {
                "the code is wrong or too old; get a new one in ImmaScan".into()
            }
            "rate_limited" => "too many tries; wait a minute".into(),
            "agent_outdated" => {
                format!("ImmaScan needs another version of immascan-ripper than {VERSION}")
            }
            "agent_not_local" => "ImmaScan accepts disc readers from the local network only".into(),
            _ => format!("ImmaScan refused: {code}"),
        },
    })?;
    println!("Paired with {url} as \"{name}\". Next: immascan-ripper run");
    Ok(())
}

enum PairError {
    Server(Failure),
    /// Something on this computer.
    Here(String),
}

/// Trades the code for a key and keeps it. Returns the name this computer got.
fn pair(mut config: Config, code: &str) -> Result<String, PairError> {
    #[derive(serde::Deserialize)]
    struct Paired {
        key: String,
        name: String,
    }
    let host = if cfg!(windows) {
        env::var("COMPUTERNAME").unwrap_or_default()
    } else {
        fs::read_to_string("/proc/sys/kernel/hostname").unwrap_or_default()
    };
    let body = json!({"code": code, "host": host.trim(), "version": VERSION, "protocol": PROTOCOL});
    let client = Client::new(&config).map_err(PairError::Here)?;
    let answer: Paired = client
        .post("/api/agent/pair", &body)
        .map_err(PairError::Server)?;
    config.key = answer.key;
    config::save(&config).map_err(PairError::Here)?;
    Ok(answer.name)
}

struct Terminal;

impl agent::Host for Terminal {
    fn log(&self, line: &str) {
        eprintln!("{line}");
    }
}

fn drives() -> Vec<drive::DriveId> {
    // in the container the machine's /dev is somewhere else
    let dir = env::var_os("IMMASCAN_DRIVES").map_or("/dev".into(), PathBuf::from);
    #[cfg(feature = "test-drive")]
    if let Some(file) = env::var_os("IMMASCAN_RIPPER_TEST_IMAGE") {
        return vec![drive::DriveId {
            id: "test-image".into(),
            model: "Test image".into(),
            dev: file.into(),
        }];
    }
    drive::list(&dir)
}

fn run() -> Result<(), String> {
    #[cfg(windows)]
    if !ripper_desktop::only_one() {
        return Err("the disc reader is already running, see its icon in the taskbar".into());
    }
    agent::run(config::load, drives, &Terminal, agent::REFUSED_PAUSE)
}
