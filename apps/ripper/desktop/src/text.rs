//! Every text of the window, the menu and the notifications, in English and Turkish.
use ripper_core::drive::DriveState;

use crate::{Link, Notice, Status};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Lang {
    En,
    Tr,
}

impl Lang {
    /// As in the addresses of ImmaScan's pages.
    pub fn code(self) -> &'static str {
        match self {
            Self::En => "en",
            Self::Tr => "tr",
        }
    }
}

macro_rules! texts {
    ($($key:ident: $en:literal, $tr:literal;)*) => {
        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        pub enum Key { $($key),* }

        #[cfg(test)]
        const ALL: &[Key] = &[$(Key::$key),*];

        /// `{}` stands for a value; `&` in the window and the menu marks the letter that works with Alt.
        pub fn text(lang: Lang, key: Key) -> &'static str {
            match (key, lang) {
                $((Key::$key, Lang::En) => $en, (Key::$key, Lang::Tr) => $tr,)*
            }
        }
    };
}

texts! {
    Name: "ImmaScan disc reader", "ImmaScan disk okuyucu";

    // the pairing window
    Help: "In ImmaScan, open Settings > Disc readers > Add a computer. You can paste the whole command from there into the first field.",
        "ImmaScan'de Ayarlar > Disk okuyucular > Bilgisayar ekle'yi açın. Oradaki komutun tamamını ilk alana yapıştırabilirsiniz.";
    Address: "&Address of ImmaScan, for example http://server:8470", "ImmaScan &adresi, örneğin http://sunucu:8470";
    Code: "&Pairing code", "&Eşleştirme kodu";
    Connect: "&Connect", "&Bağlan";
    Cancel: "Cancel", "İptal";
    Connecting: "Connecting…", "Bağlanıyor…";
    BothNeeded: "Enter the address and the pairing code.", "Adresi ve eşleştirme kodunu girin.";

    // states
    NotConnected: "Not connected", "Bağlı değil";
    Away: "Cannot reach ImmaScan", "ImmaScan'e ulaşılamıyor";
    Paused: "Paused", "Duraklatıldı";
    Ready: "Ready", "Hazır";
    Reading: "Reading", "Okunuyor";
    ReadingPercent: "Reading, {} %", "Okunuyor, %{}";
    Damaged: "Done, some parts could not be read", "Bitti, bazı bölümler okunamadı";
    DriveEmpty: "no disc", "disk yok";
    DriveLoading: "loading a disc", "disk yükleniyor";
    DriveReady: "disc inserted", "disk takılı";
    DriveEncrypted: "copy-protected disc", "kopya korumalı disk";
    DriveUnsupported: "unreadable kind of disc", "okunamayan disk türü";
    DriveError: "drive error", "sürücü hatası";
    NoDrive: "No CD or DVD drive found", "CD ya da DVD sürücüsü bulunamadı";

    // the menu
    OpenPage: "&Open the Disc page", "&Disk sayfasını aç";
    Pause: "&Pause reading", "Okumayı d&uraklat";
    Autostart: "&Start with the computer", "&Bilgisayarla birlikte başlat";
    Pair: "P&air…", "&Eşleştir…";
    Unpair: "&Unpair…", "&Eşleştirmeyi kaldır…";
    Quit: "&Quit", "&Çıkış";
    ConfirmUnpair: "Unpair this computer from ImmaScan?\n\nIt will read no more discs. What it has already read stays in ImmaScan. The computer also stays in the list there: remove it under Settings > Disc readers.",
        "Bu bilgisayarın ImmaScan ile eşleştirmesi kaldırılsın mı?\n\nArtık disk okumaz. Şimdiye kadar okudukları ImmaScan'de kalır. Bilgisayar oradaki listede de kalır; Ayarlar > Disk okuyucular bölümünden kaldırın.";
    AlreadyRunning: "The disc reader is already running.", "Disk okuyucu zaten çalışıyor.";

    // notifications
    Connected: "Connected as {}", "{} adıyla bağlandı";
    ReadWell: "The disc was read completely", "Disk eksiksiz okundu";
    ReadDamaged: "Some parts of the disc could not be read", "Diskin bazı bölümleri okunamadı";
    TryAgain: "Unreadable sectors: {}. You can try them again on the Disc page.", "Okunamayan sektör: {}. Disk sayfasından yeniden deneyebilirsiniz.";
    TakenOut: "The disc was taken out during a read", "Okuma sürerken disk çıkarıldı";
    PutBack: "What was read so far is kept. Insert the disc again to continue.", "Şimdiye kadar okunanlar duruyor. Devam etmek için diski yeniden takın.";

    // why something does not work
    AgentUnknown: "ImmaScan does not know this computer any more. Pair it again.", "ImmaScan bu bilgisayarı artık tanımıyor. Yeniden eşleştirin.";
    AgentOutdated: "This program needs an update.", "Bu programın güncellenmesi gerekiyor.";
    AgentNotLocal: "ImmaScan accepts disc readers from the local network only.", "ImmaScan yalnızca yerel ağdaki disk okuyucuları kabul eder.";
    CodeInvalid: "The pairing code is wrong, used or expired. Get a new one.", "Eşleştirme kodu yanlış, kullanılmış ya da süresi dolmuş. Yeni bir kod alın.";
    RateLimited: "Too many attempts. Try again in a minute.", "Çok fazla deneme yapıldı. Bir dakika sonra tekrar deneyin.";
    AddressInvalid: "This is not an address of ImmaScan. It is what the browser shows when ImmaScan is open.", "Bu, ImmaScan'in adresi değil. Doğru adres, ImmaScan açıkken tarayıcıda görünen adrestir.";
    Unreachable: "Cannot reach ImmaScan at this address. Check the address and the network connection.", "Bu adreste ImmaScan'e ulaşılamıyor. Adresi ve ağ bağlantısını kontrol edin.";
    UnreachableHttps: "Cannot reach ImmaScan at this address, or its certificate is not trusted. For a certificate of your own authority, pair on the command line with --ca-cert.",
        "Bu adreste ImmaScan'e ulaşılamıyor ya da sertifikasına güvenilmiyor. Sertifika kendi kurumunuzdansa komut satırında --ca-cert ile eşleştirin.";
    PageFailed: "The page could not be opened. Type this address into the browser: {}", "Sayfa açılamadı. Şu adresi tarayıcıya yazın: {}";
    Failed: "That did not work: {}", "İşlem başarısız oldu: {}";
}

/// Codes of the server and of the program behind the window; anything else is shown as it is.
pub fn reason(lang: Lang, code: &str) -> String {
    let key = match code {
        "agent_unknown" => Key::AgentUnknown,
        "agent_outdated" => Key::AgentOutdated,
        "agent_not_local" => Key::AgentNotLocal,
        "pairing_code_invalid" => Key::CodeInvalid,
        "rate_limited" => Key::RateLimited,
        "address_invalid" => Key::AddressInvalid,
        "unreachable" => Key::Unreachable,
        "unreachable_https" => Key::UnreachableHttps,
        // the cause comes last, behind the path of a file
        _ => return text(lang, Key::Failed).replace("{}", &clip(&line(code), 400)),
    };
    text(lang, key).into()
}

/// Colour of the icon. It is never the only sign: `state` says the same in words.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Look {
    Grey,
    Green,
    Blue,
    Orange,
}

impl Look {
    pub fn rgb(self) -> [u8; 3] {
        match self {
            Self::Grey => [0x8a, 0x8a, 0x8a],
            Self::Green => [0x2a, 0xa1, 0x4a],
            Self::Blue => [0x1e, 0x7b, 0xe0],
            Self::Orange => [0xf0, 0x8a, 0x0c],
        }
    }
}

pub fn state(lang: Lang, status: &Status) -> (Look, String) {
    let say = |look, key| (look, text(lang, key).to_owned());
    match &status.link {
        Link::Unpaired => return say(Look::Grey, Key::NotConnected),
        Link::Refused(code) => return (Look::Grey, clip(&reason(lang, code), 120)),
        _ if status.paused => return say(Look::Grey, Key::Paused),
        Link::Connecting => return say(Look::Grey, Key::Connecting),
        Link::Away => return say(Look::Grey, Key::Away),
        Link::Connected => {}
    }
    let mut reading = status
        .drives
        .iter()
        .filter(|d| d.state == DriveState::Reading);
    match reading.next() {
        Some(drive) => (Look::Blue, drive_state(lang, drive.state, drive.percent)),
        None if status.damaged => say(Look::Orange, Key::Damaged),
        None => say(Look::Green, Key::Ready),
    }
}

/// Under the mouse; Windows takes 127 units.
pub fn tip(lang: Lang, status: &Status) -> String {
    clip(&format!("ImmaScan: {}", state(lang, status).1), 127)
}

fn drive_state(lang: Lang, state: DriveState, percent: Option<u8>) -> String {
    let key = match state {
        DriveState::Empty => Key::DriveEmpty,
        DriveState::Loading => Key::DriveLoading,
        DriveState::Ready => Key::DriveReady,
        DriveState::Reading => match percent {
            Some(n) => return text(lang, Key::ReadingPercent).replace("{}", &n.to_string()),
            None => Key::Reading,
        },
        DriveState::Encrypted => Key::DriveEncrypted,
        DriveState::Unsupported => Key::DriveUnsupported,
        DriveState::Error => Key::DriveError,
    };
    text(lang, key).into()
}

/// The menu's lines about the drives.
pub fn drives(lang: Lang, status: &Status) -> Vec<String> {
    if status.drives.is_empty() && status.link == Link::Connected {
        return vec![text(lang, Key::NoDrive).into()];
    }
    let line = |d: &crate::DriveLine| {
        let state = match status.paused {
            true => text(lang, Key::Paused).into(),
            false => drive_state(lang, d.state, d.percent),
        };
        format!("{}: {state}", plain(&d.model))
    };
    status.drives.iter().map(line).collect()
}

/// Title and text of a notification.
pub fn notice(lang: Lang, notice: &Notice) -> (String, String) {
    let say = |key| text(lang, key).to_owned();
    match notice {
        Notice::Connected(name) => (
            say(Key::Name),
            text(lang, Key::Connected).replace("{}", &plain(name)),
        ),
        Notice::ReadEnded { label, bad_sectors } => {
            let mut lines: Vec<_> = label.iter().map(|l| plain(l)).collect();
            lines.retain(|l| !l.is_empty());
            if *bad_sectors == 0 {
                lines.push(say(Key::ReadWell));
                return (say(Key::Name), lines.join("\n"));
            }
            lines.push(text(lang, Key::TryAgain).replace("{}", &bad_sectors.to_string()));
            (say(Key::ReadDamaged), lines.join("\n"))
        }
        Notice::DiscTakenOut => (say(Key::TakenOut), say(Key::PutBack)),
    }
}

/// A name from a disc, a drive or the server as one short line.
fn plain(name: &str) -> String {
    clip(&line(name), 80)
}

/// No control characters, none that turn the writing direction.
fn line(text: &str) -> String {
    let hidden = |c: char| {
        c.is_control()
            || matches!(c, '\u{200e}' | '\u{200f}' | '\u{2028}'..='\u{202e}' | '\u{2066}'..='\u{2069}')
    };
    let line: String = text
        .chars()
        .map(|c| if hidden(c) { ' ' } else { c })
        .collect();
    line.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// At most `units` UTF-16 units, as Windows counts.
pub fn clip(text: &str, units: usize) -> String {
    if text.encode_utf16().count() <= units {
        return text.into();
    }
    let mut left = units - 1;
    let fits = |c: &char| {
        let fits = c.len_utf16() <= left;
        left = left.saturating_sub(c.len_utf16());
        fits
    };
    text.chars().take_while(fits).chain(['…']).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::DriveLine;

    const BOTH: [Lang; 2] = [Lang::En, Lang::Tr];

    fn status(link: Link, state: DriveState, percent: Option<u8>) -> Status {
        Status {
            link,
            paused: false,
            drives: vec![DriveLine {
                model: "Drive".into(),
                state,
                percent,
            }],
            damaged: false,
        }
    }

    #[test]
    fn every_text_exists_in_both_languages_and_fits_its_buffer() {
        for key in ALL {
            let [en, tr] = BOTH.map(|l| text(l, *key));
            assert!(!en.is_empty() && !tr.is_empty() && en != tr, "{key:?}");
            assert_eq!(en.contains("{}"), tr.contains("{}"), "{key:?}");
        }
        let long = "ş".repeat(300);
        for lang in BOTH {
            // 127 units with the name in front of it, see `tip`
            for code in ["agent_unknown", "agent_outdated", "agent_not_local"] {
                let tip = tip(
                    lang,
                    &status(Link::Refused(code.into()), DriveState::Empty, None),
                );
                assert!(
                    tip.encode_utf16().count() <= 127 && !tip.ends_with('…'),
                    "{tip}"
                );
            }
            for n in [
                Notice::Connected(long.clone()),
                Notice::DiscTakenOut,
                Notice::ReadEnded {
                    label: Some(long.clone()),
                    bad_sectors: 0,
                },
                Notice::ReadEnded {
                    label: Some(long.clone()),
                    bad_sectors: u64::MAX,
                },
            ] {
                let (title, body) = notice(lang, &n);
                assert!(title.encode_utf16().count() <= 63, "{title}");
                assert!(body.encode_utf16().count() <= 255, "{body}");
            }
        }
    }

    #[test]
    fn icon_state_table() {
        use DriveState::{Empty, Reading};
        let refused = || Link::Refused("agent_outdated".into());
        let paused = |link| Status {
            paused: true,
            ..status(link, DriveState::Error, None)
        };
        let damaged = |state, n| Status {
            damaged: true,
            ..status(Link::Connected, state, n)
        };
        for (status, look, en, tr) in [
            (
                status(Link::Unpaired, Empty, None),
                Look::Grey,
                "Not connected",
                "Bağlı değil",
            ),
            (
                status(Link::Connecting, Empty, None),
                Look::Grey,
                "Connecting…",
                "Bağlanıyor…",
            ),
            (
                status(Link::Away, Reading, Some(3)),
                Look::Grey,
                "Cannot reach ImmaScan",
                "ImmaScan'e ulaşılamıyor",
            ),
            (
                status(refused(), Empty, None),
                Look::Grey,
                "This program needs an update.",
                "Bu programın güncellenmesi gerekiyor.",
            ),
            (
                paused(Link::Connected),
                Look::Grey,
                "Paused",
                "Duraklatıldı",
            ),
            (paused(Link::Away), Look::Grey, "Paused", "Duraklatıldı"),
            (
                paused(Link::Unpaired),
                Look::Grey,
                "Not connected",
                "Bağlı değil",
            ),
            (
                paused(refused()),
                Look::Grey,
                "This program needs an update.",
                "Bu programın güncellenmesi gerekiyor.",
            ),
            (
                status(Link::Connected, Empty, None),
                Look::Green,
                "Ready",
                "Hazır",
            ),
            (
                status(Link::Connected, Reading, None),
                Look::Blue,
                "Reading",
                "Okunuyor",
            ),
            (
                status(Link::Connected, Reading, Some(42)),
                Look::Blue,
                "Reading, 42 %",
                "Okunuyor, %42",
            ),
            (
                damaged(DriveState::Ready, None),
                Look::Orange,
                "Done, some parts could not be read",
                "Bitti, bazı bölümler okunamadı",
            ),
            (
                damaged(Reading, Some(0)),
                Look::Blue,
                "Reading, 0 %",
                "Okunuyor, %0",
            ),
        ] {
            assert_eq!(state(Lang::En, &status), (look, en.into()));
            assert_eq!(state(Lang::Tr, &status), (look, tr.into()));
        }
    }

    #[test]
    fn the_drives_in_the_menu() {
        let mut s = status(Link::Connected, DriveState::Reading, Some(7));
        assert_eq!(drives(Lang::Tr, &s), ["Drive: Okunuyor, %7"]);
        s.paused = true;
        assert_eq!(drives(Lang::En, &s), ["Drive: Paused"]);
        s.drives.clear();
        assert_eq!(drives(Lang::En, &s), ["No CD or DVD drive found"]);
        s.link = Link::Away;
        assert!(drives(Lang::En, &s).is_empty());
    }

    #[test]
    fn the_cause_of_a_failure_is_not_cut_off() {
        let name = "n".repeat(100);
        let why = format!(
            r"C:\Profiles\{name}\AppData\Local\immascan-ripper\config.json: Access is denied. (os error 5)"
        );
        for lang in BOTH {
            assert!(reason(lang, &why).ends_with("(os error 5)"));
        }
        let status = status(Link::Refused("x ".repeat(300)), DriveState::Empty, None);
        assert!(state(Lang::En, &status).1.len() < 130); // a line of the menu
    }

    #[test]
    fn a_label_from_a_disc_is_plain_text() {
        assert_eq!(plain(" a\0\tb\r\n\u{202e}c "), "a b c");
        let long = plain(&"𝕏".repeat(300));
        assert!(long.encode_utf16().count() <= 80 && long.ends_with("𝕏…"));
        let label = Some("\n\u{7}".into());
        let ended = Notice::ReadEnded {
            label,
            bad_sectors: 0,
        };
        assert_eq!(notice(Lang::En, &ended).1, "The disc was read completely");
    }
}
