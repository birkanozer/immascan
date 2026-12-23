//! HTTP to the server. Every connection goes out from here; nothing listens.
use std::sync::Arc;
use std::time::Duration;

use serde::Serialize;
use serde::de::DeserializeOwned;
use sha2::{Digest, Sha256};
use ureq::tls::{Certificate, PemItem, RootCerts, TlsConfig, parse_pem};

use crate::config::{Config, check_tls};

pub const PROTOCOL: u32 = 1;
pub const VERSION: &str = match option_env!("IMMASCAN_VERSION") {
    Some(v) => v,
    None => "dev",
};
/// A sector map of a badly damaged disc is a few MiB.
const MAX_ANSWER: u64 = 64 << 20;

#[derive(Debug, PartialEq, Eq)]
pub enum Failure {
    /// No usable answer, or the server is in trouble: worth another try.
    Away(String),
    /// The server's no: status and code.
    Refused(u16, String),
}

pub struct Client {
    agent: ureq::Agent,
    url: String,
    key: String,
}

impl Client {
    // deprecated only for want of post-quantum key exchange, which a disc on the LAN can do without
    #[allow(deprecated)]
    pub fn new(config: &Config) -> Result<Self, String> {
        check_tls(&config.url, config.ca_cert.is_some())?;
        let mut tls = TlsConfig::builder()
            .unversioned_rustls_crypto_provider(Arc::new(rustls::crypto::ring::default_provider()));
        if let Some(pem) = &config.ca_cert {
            tls = tls.root_certs(RootCerts::new_with_certs(&certificates(pem)?));
        }
        let agent = ureq::Agent::config_builder()
            .tls_config(tls.build())
            .http_status_as_error(false)
            .max_redirects(0) // the key goes to the paired address only, never to where a redirect points
            .proxy(None) // the server is on the LAN
            .timeout_connect(Some(Duration::from_secs(10)))
            .timeout_global(Some(Duration::from_secs(120)))
            .max_idle_age(Duration::from_secs(3)) // the server closes idle connections after 5 s
            .build()
            .into();
        Ok(Self {
            agent,
            url: config.url.clone(),
            key: config.key.clone(),
        })
    }

    pub fn get<T: DeserializeOwned>(&self, path: &str) -> Result<T, Failure> {
        let request = self.agent.get(format!("{}{path}", self.url));
        json(&answer(self.headers(request).call())?)
    }

    pub fn post<T: DeserializeOwned>(
        &self,
        path: &str,
        body: &impl Serialize,
    ) -> Result<T, Failure> {
        json(&self.tell(path, body)?)
    }

    /// A POST whose answer has no content.
    pub fn tell(&self, path: &str, body: &impl Serialize) -> Result<Vec<u8>, Failure> {
        let body = serde_json::to_vec(body).map_err(|e| Failure::Away(e.to_string()))?;
        let request = self.agent.post(format!("{}{path}", self.url));
        let request = self
            .headers(request)
            .header("Content-Type", "application/json");
        answer(request.send(&body[..]))
    }

    pub fn put(&self, path: &str, data: &[u8]) -> Result<(), Failure> {
        let request = self.agent.put(format!("{}{path}", self.url));
        let request = self
            .headers(request)
            .header("X-Sha256", hex(&Sha256::digest(data)));
        answer(request.send(data)).map(|_| ())
    }

    fn headers<B>(&self, request: ureq::RequestBuilder<B>) -> ureq::RequestBuilder<B> {
        let request = request.header("X-ImmaScan", "1");
        if self.key.is_empty() {
            return request; // pairing
        }
        request.header("Authorization", format!("Bearer {}", self.key))
    }
}

/// The certificates in a PEM file; none is an error, it would trust nobody.
pub fn certificates(pem: &str) -> Result<Vec<Certificate<'static>>, String> {
    let certs: Vec<_> = parse_pem(pem.as_bytes())
        .filter_map(|item| match item {
            Ok(PemItem::Certificate(c)) => Some(c),
            _ => None,
        })
        .collect();
    if certs.is_empty() {
        return Err("the CA file holds no certificate (PEM)".into());
    }
    Ok(certs)
}

pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn answer(
    result: Result<ureq::http::Response<ureq::Body>, ureq::Error>,
) -> Result<Vec<u8>, Failure> {
    let away = |e: ureq::Error| Failure::Away(e.to_string());
    let mut response = result.map_err(away)?;
    let status = response.status().as_u16();
    let body = response
        .body_mut()
        .with_config()
        .limit(MAX_ANSWER)
        .read_to_vec();
    match status {
        200..=299 => body.map_err(away),
        300..=399 => {
            let to = response
                .headers()
                .get("Location")
                .and_then(|l| l.to_str().ok());
            Err(Failure::Refused(
                status,
                format!(
                    "redirected to {}: pair with the server name in there",
                    to.unwrap_or("?")
                ),
            ))
        }
        507 | 400..=499 => {
            #[derive(serde::Deserialize)]
            struct Problem {
                #[serde(rename = "type")]
                _type: String,
                detail: Option<String>,
            }
            Err(
                match serde_json::from_slice::<Problem>(&body.unwrap_or_default()) {
                    Ok(p) => Failure::Refused(status, p.detail.unwrap_or("no reason given".into())),
                    // not ImmaScan's: a proxy in front of it, which says 404 while ImmaScan restarts
                    Err(_) => Failure::Away(format!("something before ImmaScan answered {status}")),
                },
            )
        }
        _ => Err(Failure::Away(format!("the server answered {status}"))),
    }
}

fn json<T: DeserializeOwned>(body: &[u8]) -> Result<T, Failure> {
    serde_json::from_slice(body)
        .map_err(|e| Failure::Refused(200, format!("not an answer of ImmaScan: {e}")))
}

#[cfg(test)]
mod tests {
    use std::io::{ErrorKind, Read, Write};
    use std::net::TcpListener;

    use super::*;

    fn config(url: String, ca_cert: Option<&str>) -> Config {
        Config {
            url,
            key: "k".into(),
            ca_cert: ca_cert.map(Into::into),
        }
    }

    #[test]
    fn a_saved_ca_with_a_plain_address_is_refused() {
        let error = Client::new(&config("http://scan.lan".into(), Some("a CA"))).err();
        assert!(error.unwrap().contains("needs an https:// address"));
    }

    #[test]
    fn only_a_problem_document_is_the_word_of_immascan() {
        let got = |status: u16, body: &str| {
            let response = ureq::http::Response::builder().status(status);
            answer(Ok(response.body(ureq::Body::builder().data(body)).unwrap())).unwrap_err()
        };
        let refused = |status, code: &str| Failure::Refused(status, code.into());
        let problem = r#"{"type": "about:blank", "detail": "disc_not_found"}"#;
        assert_eq!(got(404, problem), refused(404, "disc_not_found"));
        assert_eq!(
            got(422, r#"{"type": "about:blank"}"#),
            refused(422, "no reason given")
        );
        for (status, body) in [
            (404, "404 page not found"),
            (413, "<html>"),
            (401, ""),
            (507, "{}"),
        ] {
            let Failure::Away(why) = got(status, body) else {
                panic!("{status}")
            };
            assert!(why.contains(&status.to_string()));
        }
    }

    #[test]
    fn redirects_are_not_followed() {
        let server = TcpListener::bind("127.0.0.1:0").unwrap();
        let elsewhere = TcpListener::bind("127.0.0.1:0").unwrap();
        elsewhere.set_nonblocking(true).unwrap();
        let url = |l: &TcpListener| format!("http://{}", l.local_addr().unwrap());
        let client = Client::new(&config(url(&server), None)).unwrap();
        let to = url(&elsewhere);
        let answering = std::thread::spawn(move || {
            for status in [301, 302, 307, 308] {
                let (mut stream, _) = server.accept().unwrap();
                let _ = stream.read(&mut [0; 4096]).unwrap();
                write!(
                    stream,
                    "HTTP/1.1 {status} X\r\nLocation: {to}/x\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                )
                .unwrap();
            }
        });
        for status in [301, 302, 307, 308] {
            let answer = client.get::<serde_json::Value>("/x");
            assert!(matches!(answer, Err(Failure::Refused(s, _)) if s == status));
        }
        answering.join().unwrap();
        assert_eq!(
            elsewhere.accept().unwrap_err().kind(),
            ErrorKind::WouldBlock
        );
    }
}
