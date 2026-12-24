//! Which server this computer sends to, and its key.
use std::fs::{self, OpenOptions};
use std::io::Write;
#[cfg(unix)]
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::PathBuf;
use std::{env, io};

use serde::{Deserialize, Serialize};

// no Debug: it would print the key
#[derive(Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Config {
    pub url: String,
    pub key: String,
    /// PEM text of the only certificates to trust, instead of the public ones.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ca_cert: Option<String>,
}

/// Where the configuration is, and the log of the program with the window.
pub fn folder() -> Result<PathBuf, String> {
    let dir = |name| {
        env::var_os(name)
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
    };
    if cfg!(windows) {
        return dir("LOCALAPPDATA")
            .map(|d| d.join("immascan-ripper"))
            .ok_or_else(|| "LOCALAPPDATA is not set".into());
    }
    dir("XDG_CONFIG_HOME")
        .or_else(|| dir("HOME").map(|h| h.join(".config")))
        .map(|d| d.join("immascan-ripper"))
        .ok_or_else(|| "HOME is not set".into())
}

fn path() -> Result<PathBuf, String> {
    Ok(folder()?.join("config.json"))
}

/// From the environment in the container, else from the file that `pair` wrote.
pub fn load() -> Result<Config, String> {
    if let Ok(url) = env::var("IMMASCAN_URL") {
        let file = env::var("IMMASCAN_RIPPER_KEY_FILE")
            .map_err(|_| "IMMASCAN_RIPPER_KEY_FILE is not set")?;
        let key = fs::read_to_string(&file).map_err(|e| format!("key file {file}: {e}"))?;
        return Ok(Config {
            url: server_url(&url, false)?,
            key: key.trim().to_owned(),
            ca_cert: None,
        });
    }
    let path = path()?;
    let text = fs::read(&path).map_err(|e| match e.kind() {
        io::ErrorKind::NotFound => "not paired yet; get a code in ImmaScan under Settings > Disc \
             readers, then run: immascan-ripper pair ADDRESS CODE"
            .to_owned(),
        _ => format!("{}: {e}", path.display()),
    })?;
    // the message must not quote the file's content
    serde_json::from_slice(&text).map_err(|_| format!("{} is damaged, pair again", path.display()))
}

/// Replaces the file as a whole, readable by its owner only from the start. On Windows the user's own folder sees to that.
pub fn save(config: &Config) -> Result<(), String> {
    let path = path()?;
    write(&path, config).map_err(|e| format!("{}: {e}", path.display()))
}

/// Forgets the server and the key.
#[cfg(any(windows, test))]
pub fn remove() -> Result<(), String> {
    let path = path()?;
    match fs::remove_file(&path) {
        Err(e) if e.kind() != io::ErrorKind::NotFound => Err(format!("{}: {e}", path.display())),
        _ => Ok(()),
    }
}

fn write(path: &std::path::Path, config: &Config) -> io::Result<()> {
    if let Some(dir) = path.parent() {
        let mut builder = fs::DirBuilder::new();
        #[cfg(unix)]
        builder.mode(0o700);
        builder.recursive(true).create(dir)?;
    }
    let part = path.with_extension("part");
    let _ = fs::remove_file(&part); // an old one could have other rights
    let mut options = OpenOptions::new();
    #[cfg(unix)]
    options.mode(0o600);
    let mut file = options.write(true).create_new(true).open(&part)?;
    file.write_all(&serde_json::to_vec(config)?)?;
    file.sync_all()?;
    fs::rename(part, path)
}

/// `scan.lan:8470` is enough: without a scheme it is http, with a CA file https.
pub fn server_url(address: &str, with_ca: bool) -> Result<String, String> {
    let address = address.trim();
    let url = if address.contains("://") {
        address.to_owned()
    } else {
        format!("{}://{address}", if with_ca { "https" } else { "http" })
    };
    let url = url.trim_end_matches('/').to_owned();
    let host = ["http://", "https://"]
        .iter()
        .find_map(|s| url.strip_prefix(s));
    if host.is_none_or(|h| h.is_empty() || h.contains(char::is_whitespace)) {
        return Err(format!("not an address of ImmaScan: {address}"));
    }
    check_tls(&url, with_ca)?;
    Ok(url)
}

/// Who names a CA expects TLS: the key must never go over plain http then.
pub fn check_tls(url: &str, with_ca: bool) -> Result<(), String> {
    if with_ca && !url.starts_with("https://") {
        return Err(format!(
            "a CA certificate needs an https:// address, not {url}"
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn config_file_is_private_and_reads_back() {
        let dir = env::temp_dir().join(format!("ripper-config-{}", std::process::id()));
        let path = dir.join("immascan-ripper/config.json");
        for key in ["first", "second"] {
            let config = Config {
                url: "http://a".into(),
                key: key.into(),
                ca_cert: None,
            };
            write(&path, &config).unwrap();
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                let mode = fs::metadata(&path).unwrap().permissions().mode();
                assert_eq!(mode & 0o777, 0o600);
            }
            let read: Config = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
            assert!(read == config);
        }
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn a_ca_file_means_https() {
        assert_eq!(server_url("scan.lan", true).unwrap(), "https://scan.lan");
        assert_eq!(
            server_url("https://scan.lan", true).unwrap(),
            "https://scan.lan"
        );
        assert!(server_url("http://scan.lan", true).is_err());
    }

    #[test]
    fn addresses() {
        assert_eq!(
            server_url("scan.lan:8470", false).unwrap(),
            "http://scan.lan:8470"
        );
        assert_eq!(
            server_url(" https://scan.lan/ ", false).unwrap(),
            "https://scan.lan"
        );
        for bad in ["", "ftp://x", "http://", "a b"] {
            assert!(server_url(bad, false).is_err(), "{bad}");
        }
    }
}
