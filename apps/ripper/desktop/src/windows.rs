//! The window and the tray icon on Windows, on plain Win32. One thread owns every window; pairing runs on its own.
use std::cell::{Cell, OnceCell, RefCell};
use std::ffi::c_void;
use std::io;
use std::ptr::{null, null_mut, without_provenance};
use std::sync::{Arc, Mutex, PoisonError};
use std::thread;
use std::time::Duration;

use windows_sys::Win32::Foundation::*;
use windows_sys::Win32::Globalization::GetUserDefaultUILanguage;
use windows_sys::Win32::System::Com::{
    COINIT_APARTMENTTHREADED, COINIT_DISABLE_OLE1DDE, CoInitializeEx,
};
use windows_sys::Win32::System::Console::{ATTACH_PARENT_PROCESS, AttachConsole};
use windows_sys::Win32::System::LibraryLoader::GetModuleHandleW;
use windows_sys::Win32::System::Power::{
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED, SetThreadExecutionState,
};
use windows_sys::Win32::System::Registry::*;
use windows_sys::Win32::System::Threading::CreateMutexW;
use windows_sys::Win32::System::WindowsProgramming::QueryUnbiasedInterruptTime;
use windows_sys::Win32::UI::Accessibility::NotifyWinEvent;
use windows_sys::Win32::UI::Controls::EM_SETSEL;
use windows_sys::Win32::UI::HiDpi::{GetDpiForWindow, GetSystemMetricsForDpi};
use windows_sys::Win32::UI::Input::KeyboardAndMouse::EnableWindow;
use windows_sys::Win32::UI::Shell::*;
use windows_sys::Win32::UI::WindowsAndMessaging::*;

use crate::text::{self, Key, Lang, Look, text};
use crate::{App, Link, Notice, Status, icon, parse_pairing};

/// The installer finds the running program by it.
const CLASS: &str = "ImmaScanDiscReader";
const RUN_KEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";
/// Where Windows keeps that someone switched the start off in Task Manager or the settings; the Run value stays then.
const APPROVED_KEY: &str =
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run";
const RUN_VALUE: &str = if cfg!(test) {
    "ImmaScanDiscReaderTest"
} else {
    "ImmaScanDiscReader"
};

const WM_TRAY: u32 = WM_APP;
const WM_PAIRED: u32 = WM_APP + 1;
/// The program was started a second time.
const WM_OPEN: u32 = WM_APP + 2;
const NIN_KEYSELECT: u32 = NIN_SELECT | NINF_KEY;

const ID_ADDRESS: i32 = 101;
const ID_CODE: i32 = 102;
const ID_MESSAGE: i32 = 103;

const MENU_PAGE: usize = 1;
const MENU_PAUSE: usize = 2;
const MENU_AUTOSTART: usize = 3;
const MENU_PAIR: usize = 4;
const MENU_UNPAIR: usize = 5;
const MENU_QUIT: usize = 6;

/// What the pairing thread brings back; `WM_PAIRED` says that it is there.
static PAIRED: Mutex<Option<Result<String, String>>> = Mutex::new(None);

thread_local!(static UI: OnceCell<Ui> = const { OnceCell::new() });

struct Ui {
    app: Arc<dyn App>,
    lang: Lang,
    /// Hidden; gets the messages of the icon and of Windows.
    main: HWND,
    /// The pairing window, or null.
    dialog: Cell<HWND>,
    pairing: Cell<bool>,
    icon: Cell<HICON>,
    /// What the icon shows; none to draw it anew.
    shown: RefCell<Option<Status>>,
    /// Is Windows told to stay awake?
    awake: Cell<bool>,
    /// Is the icon in the taskbar?
    there: Cell<bool>,
    /// Explorer started again and has forgotten every icon.
    taskbar_created: u32,
}

/// The language of the user's Windows.
pub fn language() -> Lang {
    const TURKISH: u16 = 0x1f;
    // SAFETY: no arguments, no memory
    match unsafe { GetUserDefaultUILanguage() } & 0x3ff {
        TURKISH => Lang::Tr,
        _ => Lang::En,
    }
}

/// A program with a window has no console of its own: print to the one it was started from.
pub fn attach_console() {
    // SAFETY: no memory involved; without such a console nothing changes
    unsafe { AttachConsole(ATTACH_PARENT_PROCESS) };
}

/// Since the computer started, without the time it slept.
pub fn awake() -> Duration {
    let mut tenth_micros = 0;
    // SAFETY: Windows writes one number, which outlives the call
    unsafe { QueryUnbiasedInterruptTime(&mut tenth_micros) };
    Duration::from_nanos(tenth_micros.saturating_mul(100))
}

/// Is this the only disc reader of this user session? Two with the same key would take each other's reads.
pub fn only_one() -> bool {
    first(r"Local\immascan-ripper")
}

/// `only_one` for the program with the window. One that runs already is asked to show itself.
pub fn only_window() -> bool {
    if !free(r"Local\immascan-ripper-window", show_running) {
        return false;
    }
    // a second look, since the two names of a program that ends do not go in one moment
    if only_one() || {
        thread::sleep(Duration::from_millis(250));
        only_one()
    } {
        return true;
    }
    message_box(text(language(), Key::AlreadyRunning), MB_ICONINFORMATION);
    false
}

/// Takes `name`. While another program has it but does not show itself, that one is ending: it is gone when its drive has
/// answered, which can take a minute on a damaged disc.
fn free(name: &str, shows: impl Fn() -> bool) -> bool {
    while !first(name) {
        if shows() {
            return false;
        }
        thread::sleep(Duration::from_millis(250));
    }
    true
}

fn first(name: &str) -> bool {
    let name = wide(name);
    // SAFETY: `name` ends with a zero and outlives the call; the handle of the first one stays open until the process ends
    unsafe {
        let mutex = CreateMutexW(null(), 0, name.as_ptr());
        // null: somebody has it whose things this process may not touch, a reader started as administrator for example
        let first = !mutex.is_null() && GetLastError() != ERROR_ALREADY_EXISTS;
        if !first && !mutex.is_null() {
            CloseHandle(mutex); // or the name would never be free
        }
        first
    }
}

/// Asks the program that runs already to show itself; false if it has no window.
fn show_running() -> bool {
    let class = wide(CLASS);
    // SAFETY: `class` ends with a zero and outlives the call; the messages carry no pointers
    let window = unsafe { FindWindowW(class.as_ptr(), null()) };
    if window.is_null() {
        return false;
    }
    // SAFETY: `process` outlives the call; a window that is gone by now makes the calls fail, nothing else
    unsafe {
        let mut process = 0;
        GetWindowThreadProcessId(window, &mut process);
        AllowSetForegroundWindow(process);
        PostMessageW(window, WM_OPEN, 0, 0);
    }
    true
}

/// The icon, its menu and the pairing window. Call it on the main thread; returns when the user quits.
pub fn run(app: Arc<dyn App>) -> Result<(), String> {
    start(app)?;
    UI.with(|ui| {
        let ui = ui.get().expect("start has set it");
        if ui.app.status().link == Link::Unpaired {
            ui.open_pairing();
        }
        // SAFETY: `MSG` is plain data that GetMessageW fills; it lives through the loop
        unsafe {
            let mut msg = std::mem::zeroed();
            while GetMessageW(&mut msg, null_mut(), 0, 0) > 0 {
                let dialog = ui.dialog.get();
                // Tab, Enter and Esc in the pairing window
                if dialog.is_null() || IsDialogMessageW(dialog, &msg) == 0 {
                    TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
            }
        }
    });
    Ok(())
}

/// Makes the hidden window and the icon.
fn start(app: Arc<dyn App>) -> Result<(), String> {
    // some browsers are started through COM; if this fails, `shell_open` says so
    // SAFETY: once on this thread, which keeps it until the program ends
    unsafe {
        CoInitializeEx(
            null(),
            (COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE) as u32,
        )
    };
    let lang = language();
    let (class, title) = (wide(CLASS), wide(text(lang, Key::Name)));
    let created = wide("TaskbarCreated");
    // SAFETY: the texts end with a zero and outlive the calls; `main_proc` has the signature Windows asks for
    let (main, taskbar_created) = unsafe {
        let instance = GetModuleHandleW(null());
        let window_class = WNDCLASSW {
            lpfnWndProc: Some(main_proc),
            hInstance: instance,
            lpszClassName: class.as_ptr(),
            ..Default::default()
        };
        if RegisterClassW(&window_class) == 0 {
            return Err(io::Error::last_os_error().to_string());
        }
        // a real window, only never shown: a message-only one does not hear of Explorer or of a shutdown
        let main = CreateWindowExW(
            0,
            class.as_ptr(),
            title.as_ptr(),
            WS_OVERLAPPED,
            0,
            0,
            0,
            0,
            null_mut(),
            null_mut(),
            instance,
            null(),
        );
        if main.is_null() {
            return Err(io::Error::last_os_error().to_string());
        }
        (main, RegisterWindowMessageW(created.as_ptr()))
    };
    let ui = Ui {
        app,
        lang,
        main,
        dialog: Cell::new(null_mut()),
        pairing: Cell::new(false),
        icon: Cell::new(null_mut()),
        shown: RefCell::new(None),
        awake: Cell::new(false),
        there: Cell::new(false),
        taskbar_created,
    };
    UI.with(|cell| {
        assert!(cell.set(ui).is_ok(), "started twice");
        cell.get().expect("just set").tick();
    });
    // SAFETY: `main` is this thread's window
    unsafe { SetTimer(main, 1, 1000, None) };
    Ok(())
}

unsafe extern "system" fn main_proc(
    window: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    UI.with(|ui| ui.get()?.message(msg, wparam, lparam))
        // SAFETY: the arguments are the ones Windows gave
        .unwrap_or_else(|| unsafe { DefWindowProcW(window, msg, wparam, lparam) })
}

unsafe extern "system" fn dialog_proc(
    dialog: HWND,
    msg: u32,
    wparam: WPARAM,
    _lparam: LPARAM,
) -> isize {
    UI.with(|ui| {
        ui.get()
            .is_some_and(|ui| ui.dialog_message(dialog, msg, wparam))
    }) as isize
}

impl Ui {
    /// None for what Windows itself should do.
    fn message(&self, msg: u32, wparam: WPARAM, lparam: LPARAM) -> Option<LRESULT> {
        match msg {
            WM_TIMER => self.tick(),
            WM_TRAY => match lparam as u32 & 0xffff {
                NIN_SELECT | NIN_KEYSELECT | WM_CONTEXTMENU => {
                    // two signed halves: a screen left of the main one has negative places
                    self.menu(wparam as i16, (wparam >> 16) as i16);
                }
                NIN_BALLOONUSERCLICK => self.open_page(),
                _ => {}
            },
            WM_PAIRED => self.paired(),
            WM_OPEN if self.can_pair() => self.open_pairing(),
            WM_OPEN => self.open_page(),
            WM_DPICHANGED => {
                self.shown.take();
                self.tick();
            }
            // Quit, or the installer. Whatever is read now is safe: the server has all that was sent, and keeps the wish.
            WM_CLOSE => {
                // SAFETY: this thread's window
                unsafe { DestroyWindow(self.main) };
            }
            WM_DESTROY => {
                self.remove_icon();
                // SAFETY: ends this thread's message loop
                unsafe { PostQuitMessage(0) };
            }
            WM_ENDSESSION if wparam != 0 => {
                self.remove_icon();
                std::process::exit(0);
            }
            _ if msg == self.taskbar_created => {
                self.there.set(false);
                self.tick();
            }
            _ => return None,
        }
        Some(0)
    }

    /// Once a second: icon, notifications, and keeping the computer awake.
    fn tick(&self) {
        let status = self.app.status();
        if !self.there.get() || self.shown.borrow().as_ref() != Some(&status) {
            self.show(&status);
            // blue: a disc is read, and the server takes it
            self.stay_awake(text::state(self.lang, &status).0 == Look::Blue);
            self.shown.replace(Some(status));
        }
        if self.there.get() {
            for notice in self.app.notices() {
                self.notify(&notice);
            }
        }
    }

    fn stay_awake(&self, on: bool) {
        if self.awake.replace(on) == on {
            return;
        }
        // SAFETY: no memory involved. With ES_CONTINUOUS it holds for this thread, which lives as long as the program
        unsafe {
            // counts as a key press: a short trouble with the network gets the whole time until Windows sleeps by itself
            SetThreadExecutionState(ES_SYSTEM_REQUIRED);
            SetThreadExecutionState(ES_CONTINUOUS | if on { ES_SYSTEM_REQUIRED } else { 0 });
        }
    }

    fn show(&self, status: &Status) {
        let (look, _) = text::state(self.lang, status);
        // SAFETY: `main` is this thread's window
        let size = unsafe { GetSystemMetricsForDpi(SM_CXSMICON, GetDpiForWindow(self.main)) };
        let icon = make_icon(look.rgb(), size.max(16));
        let mut data = self.icon_data(NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP);
        data.uCallbackMessage = WM_TRAY;
        data.hIcon = icon;
        data.szTip = fixed(&text::tip(self.lang, status));
        data.Anonymous.uVersion = NOTIFYICON_VERSION_4;
        // SAFETY: `data` is complete, says its own size and outlives the calls; the old icon is no longer in use
        unsafe {
            if self.there.get() {
                self.there.set(Shell_NotifyIconW(NIM_MODIFY, &data) != 0);
            }
            if !self.there.get() {
                // while the taskbar is busy the add can fail although it worked
                let added = Shell_NotifyIconW(NIM_ADD, &data) != 0
                    || Shell_NotifyIconW(NIM_MODIFY, &data) != 0;
                self.there.set(added);
                Shell_NotifyIconW(NIM_SETVERSION, &data);
            }
            DestroyIcon(self.icon.replace(icon));
        }
    }

    fn icon_data(&self, flags: NOTIFY_ICON_DATA_FLAGS) -> NOTIFYICONDATAW {
        NOTIFYICONDATAW {
            cbSize: size_of::<NOTIFYICONDATAW>() as u32,
            hWnd: self.main,
            uID: 1,
            uFlags: flags,
            ..Default::default()
        }
    }

    fn remove_icon(&self) {
        // SAFETY: the data is complete, says its own size and outlives the call
        unsafe { Shell_NotifyIconW(NIM_DELETE, &self.icon_data(0)) };
    }

    fn notify(&self, notice: &Notice) {
        let (title, body) = text::notice(self.lang, notice);
        let mut data = self.icon_data(NIF_INFO);
        data.szInfoTitle = fixed(&title);
        data.szInfo = fixed(&body);
        let fine = matches!(
            notice,
            Notice::Connected(_) | Notice::ReadEnded { bad_sectors: 0, .. }
        );
        data.dwInfoFlags = if fine { NIIF_INFO } else { NIIF_WARNING };
        // SAFETY: the data is complete, says its own size and outlives the call
        unsafe { Shell_NotifyIconW(NIM_MODIFY, &data) };
    }

    /// Is a new code what this computer needs?
    fn can_pair(&self) -> bool {
        match self.app.status().link {
            Link::Unpaired => true,
            Link::Refused(code) => code == "agent_unknown",
            _ => false,
        }
    }

    fn menu(&self, x: i16, y: i16) {
        let status = self.app.status();
        let can_pair = self.can_pair();
        let checked = |on| if on { MF_CHECKED } else { MF_UNCHECKED };
        let say = |key| text(self.lang, key).to_owned();
        // `&` in a name would underline the next letter
        let line = |text: String| (MF_DISABLED, 0, text.replace('&', "&&"));
        let separator = || (MF_SEPARATOR, 0, String::new());

        let mut items = vec![line(text::state(self.lang, &status).1), separator()];
        if self.app.page(self.lang).is_some() {
            items.push((MF_STRING, MENU_PAGE, say(Key::OpenPage)));
        }
        items.push((checked(status.paused), MENU_PAUSE, say(Key::Pause)));
        items.push(separator());
        let drives = text::drives(self.lang, &status);
        if !drives.is_empty() {
            items.extend(drives.into_iter().map(line));
            items.push(separator());
        }
        items.push((checked(autostart()), MENU_AUTOSTART, say(Key::Autostart)));
        items.push(match can_pair {
            true => (MF_STRING, MENU_PAIR, say(Key::Pair)),
            false => (MF_STRING, MENU_UNPAIR, say(Key::Unpair)),
        });
        items.push((MF_STRING, MENU_QUIT, say(Key::Quit)));

        // SAFETY: the menu is made and destroyed here; every text ends with a zero and outlives its call
        let chosen = unsafe {
            let menu = CreatePopupMenu();
            for (flags, id, text) in items {
                AppendMenuW(menu, flags, id, wide(&text).as_ptr());
            }
            SetForegroundWindow(self.main); // or a click elsewhere does not close the menu
            let (x, y) = (x.into(), y.into());
            let flags = TPM_RETURNCMD | TPM_RIGHTBUTTON;
            let chosen = TrackPopupMenuEx(menu, flags, x, y, self.main, null());
            PostMessageW(self.main, WM_NULL, 0, 0); // the same, for the next time
            DestroyMenu(menu);
            if chosen == 0 {
                Shell_NotifyIconW(NIM_SETFOCUS, &self.icon_data(0)); // Esc: the keyboard goes back to the icon
            }
            chosen as usize
        };
        match chosen {
            MENU_PAGE => self.open_page(),
            MENU_PAUSE => {
                self.app.pause(!status.paused);
                self.tick();
            }
            MENU_AUTOSTART => self.complain(set_autostart(!autostart())),
            MENU_PAIR => self.open_pairing(),
            MENU_UNPAIR => {
                let question = text(self.lang, Key::ConfirmUnpair);
                let yes =
                    message_box(question, MB_ICONQUESTION | MB_YESNO | MB_DEFBUTTON2) == IDYES;
                if yes {
                    self.complain(self.app.unpair());
                    self.tick();
                }
            }
            MENU_QUIT => {
                // SAFETY: this thread's window
                unsafe { DestroyWindow(self.main) };
            }
            _ => {}
        }
    }

    fn complain(&self, result: Result<(), String>) {
        if let Err(why) = result {
            message_box(&text::reason(self.lang, &why), MB_ICONWARNING);
        }
    }

    fn open_page(&self) {
        // only what a browser opens, whatever the configuration file says
        let web = |p: &String| p.starts_with("http://") || p.starts_with("https://");
        if let Some(page) = self.app.page(self.lang).filter(web)
            && !shell_open(self.main, &page)
        {
            let sorry = text(self.lang, Key::PageFailed).replace("{}", &page);
            message_box(&sorry, MB_ICONWARNING);
        }
    }

    fn open_pairing(&self) {
        if self.dialog.get().is_null() {
            let template = pairing_template(self.lang);
            // SAFETY: the template is laid out as Windows describes it, aligned to 4 bytes, and only needed during the call;
            // `dialog_proc` has the signature Windows asks for
            let dialog = unsafe {
                CreateDialogIndirectParamW(
                    GetModuleHandleW(null()),
                    template.as_ptr().cast(),
                    null_mut(),
                    Some(dialog_proc),
                    0,
                )
            };
            if dialog.is_null() {
                return self.complain(Err(io::Error::last_os_error().to_string()));
            }
        }
        // SAFETY: this thread's window
        unsafe {
            ShowWindow(self.dialog.get(), SW_SHOW);
            SetForegroundWindow(self.dialog.get());
        }
    }

    /// Returns whether that was all there is to do.
    fn dialog_message(&self, dialog: HWND, msg: u32, wparam: WPARAM) -> bool {
        match msg {
            WM_INITDIALOG => {
                self.dialog.set(dialog);
                // SAFETY: icon 1 is in the program (build.rs); without it the window has none. It is shared, so nobody frees it
                unsafe {
                    let icon = |metric| {
                        let size = GetSystemMetricsForDpi(metric, GetDpiForWindow(dialog));
                        let module = GetModuleHandleW(null());
                        let name = without_provenance(1); // a number in place of a name
                        LoadImageW(module, name, IMAGE_ICON, size, size, LR_SHARED) as LPARAM
                    };
                    SendMessageW(dialog, WM_SETICON, ICON_BIG as WPARAM, icon(SM_CXICON));
                    SendMessageW(dialog, WM_SETICON, ICON_SMALL as WPARAM, icon(SM_CXSMICON));
                }
                if self.pairing.get() {
                    self.busy(true); // opened again while the first try still runs
                }
                true // Windows puts the keyboard into the first field
            }
            WM_COMMAND => {
                match (wparam as i32 & 0xffff, (wparam >> 16) as u32) {
                    (IDOK, _) => self.connect(),
                    (IDCANCEL, _) => {
                        // SAFETY: this thread's window. A read goes on, it has nothing to do with this window
                        unsafe { DestroyWindow(dialog) };
                    }
                    (ID_ADDRESS, EN_CHANGE) => {
                        if let Some((address, code)) = parse_pairing(&self.field(ID_ADDRESS)) {
                            self.set(ID_ADDRESS, &address);
                            self.set(ID_CODE, &code);
                        }
                    }
                    _ => return false,
                }
                true
            }
            WM_DESTROY => {
                self.dialog.set(null_mut());
                true
            }
            _ => false,
        }
    }

    fn connect(&self) {
        if self.pairing.get() {
            return;
        }
        let [address, code] = [ID_ADDRESS, ID_CODE].map(|id| self.field(id).trim().to_owned());
        if address.is_empty() || code.is_empty() {
            let empty = if address.is_empty() {
                ID_ADDRESS
            } else {
                ID_CODE
            };
            return self.ask_again(text(self.lang, Key::BothNeeded), empty);
        }
        self.busy(true);
        let (app, main) = (self.app.clone(), self.main as usize);
        thread::spawn(move || {
            let result = app.pair(&address, &code);
            *PAIRED.lock().unwrap_or_else(PoisonError::into_inner) = Some(result);
            // SAFETY: the message carries no pointer; if the window is gone the call fails, nothing else
            unsafe { PostMessageW(main as HWND, WM_PAIRED, 0, 0) };
        });
    }

    /// The pairing thread is done. The window may be closed by now.
    fn paired(&self) {
        let result = PAIRED.lock().unwrap_or_else(PoisonError::into_inner).take();
        let Some(result) = result else {
            return;
        };
        self.busy(false);
        match result {
            Ok(name) => {
                // SAFETY: this thread's window, or null, which makes the call fail
                unsafe { DestroyWindow(self.dialog.get()) };
                self.tick();
                self.notify(&Notice::Connected(name));
            }
            Err(why) => {
                let field = match why.as_str() {
                    "address_invalid" | "unreachable" | "unreachable_https" => ID_ADDRESS,
                    _ => ID_CODE,
                };
                self.ask_again(&text::reason(self.lang, &why), field);
            }
        }
    }

    fn busy(&self, on: bool) {
        self.pairing.set(on);
        self.set(
            ID_MESSAGE,
            if on {
                text(self.lang, Key::Connecting)
            } else {
                ""
            },
        );
        if on {
            self.focus(ID_CODE); // a button that is switched off would keep the keyboard for itself
        }
        // SAFETY: a control of this thread's window, or null, which makes the call fail
        unsafe { EnableWindow(self.control(IDOK), i32::from(!on)) };
    }

    /// Says what is wrong and puts the keyboard where to mend it.
    fn ask_again(&self, why: &str, field: i32) {
        self.set(ID_MESSAGE, why);
        self.focus(field);
        // SAFETY: as in `busy`; a screen reader reads the line although the keyboard is elsewhere
        unsafe {
            NotifyWinEvent(
                EVENT_SYSTEM_ALERT,
                self.control(ID_MESSAGE),
                OBJID_CLIENT,
                0,
            )
        };
    }

    // Without a window these do nothing: the calls fail on a null handle.

    fn control(&self, id: i32) -> HWND {
        // SAFETY: no memory involved
        unsafe { GetDlgItem(self.dialog.get(), id) }
    }

    fn focus(&self, id: i32) {
        let field = self.control(id);
        // SAFETY: a control of this thread's window, or null; the messages carry numbers and that handle
        unsafe {
            SendMessageW(self.dialog.get(), WM_NEXTDLGCTL, field as WPARAM, 1);
            SendMessageW(field, EM_SETSEL, 0, -1); // typing replaces what is there
        }
    }

    fn set(&self, id: i32, value: &str) {
        // SAFETY: the text ends with a zero and outlives the call
        unsafe { SetDlgItemTextW(self.dialog.get(), id, wide(value).as_ptr()) };
    }

    fn field(&self, id: i32) -> String {
        let mut buf = [0; 1024];
        // SAFETY: Windows writes at most as many units as it is told, and returns how many
        let len =
            unsafe { GetDlgItemTextW(self.dialog.get(), id, buf.as_mut_ptr(), buf.len() as i32) };
        String::from_utf16_lossy(&buf[..(len as usize).min(buf.len())])
    }
}

/// Did Windows find a program for it?
fn shell_open(window: HWND, what: &str) -> bool {
    let (open, what) = (wide("open"), wide(what));
    let (open, what) = (open.as_ptr(), what.as_ptr());
    // SAFETY: both texts end with a zero and outlive the call
    let result = unsafe { ShellExecuteW(window, open, what, null(), null(), SW_SHOWNORMAL) };
    result as usize > 32 // as Windows defines it; not a real handle
}

/// With a zero at the end.
fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain([0]).collect()
}

/// For the fields of fixed length; the last unit stays zero.
fn fixed<const N: usize>(value: &str) -> [u16; N] {
    let mut field = [0; N];
    let value = text::clip(value, N - 1);
    for (to, unit) in field.iter_mut().zip(value.encode_utf16()) {
        *to = unit;
    }
    field
}

fn message_box(text: &str, style: MESSAGEBOX_STYLE) -> MESSAGEBOX_RESULT {
    let (text, title) = (wide(text), wide(self::text(language(), Key::Name)));
    let style = style | MB_SETFOREGROUND;
    // SAFETY: both texts end with a zero and outlive the call
    unsafe { MessageBoxW(null_mut(), text.as_ptr(), title.as_ptr(), style) }
}

fn make_icon(rgb: [u8; 3], size: i32) -> HICON {
    let mut pixels = icon::disc(rgb, size as usize);
    for pixel in pixels.as_chunks_mut::<4>().0 {
        pixel.swap(0, 2); // Windows wants blue first
    }
    let mask = vec![0u8; pixels.len()]; // unused, the pixels say how opaque they are
    // SAFETY: both buffers are at least as large as the size and depth ask for, and are copied
    unsafe {
        CreateIcon(
            null_mut(),
            size,
            size,
            1,
            32,
            mask.as_ptr(),
            pixels.as_ptr(),
        )
    }
}

/// Does the program start when the user signs in?
fn autostart() -> bool {
    let (key, approved, value) = (wide(RUN_KEY), wide(APPROVED_KEY), wide(RUN_VALUE));
    let mut state = [0u8; 64];
    let mut len = state.len() as u32;
    // SAFETY: the names end with a zero and outlive the calls; the null pointers ask for nothing but whether it exists, and
    // `len` is the size of `state`
    unsafe {
        let there = RegGetValueW(
            HKEY_CURRENT_USER,
            key.as_ptr(),
            value.as_ptr(),
            RRF_RT_REG_SZ,
            null_mut(),
            null_mut(),
            null_mut(),
        ) == ERROR_SUCCESS;
        RegGetValueW(
            HKEY_CURRENT_USER,
            approved.as_ptr(),
            value.as_ptr(),
            RRF_RT_REG_BINARY,
            null_mut(),
            state.as_mut_ptr().cast(),
            &mut len,
        );
        there && state[0] & 1 == 0 // 2 and 6 are on, 3 and 7 off
    }
}

fn set_autostart(on: bool) -> Result<(), String> {
    let (key, approved, value) = (wide(RUN_KEY), wide(APPROVED_KEY), wide(RUN_VALUE));
    let program = std::env::current_exe().map_err(|e| e.to_string())?;
    let command = wide(&format!("\"{}\"", program.display()));
    // SAFETY: names and data end with a zero and outlive the calls; the length is the data's, in bytes
    let error = unsafe {
        if on {
            let bytes = size_of_val(&command[..]) as u32;
            let data = command.as_ptr().cast::<c_void>();
            // mostly there is none
            RegDeleteKeyValueW(HKEY_CURRENT_USER, approved.as_ptr(), value.as_ptr());
            RegSetKeyValueW(
                HKEY_CURRENT_USER,
                key.as_ptr(),
                value.as_ptr(),
                REG_SZ,
                data,
                bytes,
            )
        } else {
            RegDeleteKeyValueW(HKEY_CURRENT_USER, key.as_ptr(), value.as_ptr())
        }
    };
    match error {
        ERROR_SUCCESS => Ok(()),
        code => Err(io::Error::from_raw_os_error(code as i32).to_string()),
    }
}

/// The pairing window as Windows wants it in memory (DLGTEMPLATEEX). Sizes are in units of the font, so it grows with the
/// screen's scaling. A label comes right before its field: that is how a screen reader finds the field's name.
fn pairing_template(lang: Lang) -> Vec<u32> {
    const BUTTON: u16 = 0x80;
    const EDIT: u16 = 0x81;
    const STATIC: u16 = 0x82;
    const FONT: u32 = (DS_SETFONT | DS_FIXEDSYS) as u32;
    let label = WS_CHILD | WS_VISIBLE;
    let field = label | WS_TABSTOP | WS_BORDER | ES_AUTOHSCROLL as u32;
    let button = label | WS_TABSTOP;
    let say = |key| text(lang, key);
    let items: [(u16, i32, u32, [i16; 4], &str); 8] = [
        (STATIC, -1, label, [8, 8, 244, 26], say(Key::Help)),
        (STATIC, -1, label, [8, 40, 244, 9], say(Key::Address)),
        (EDIT, ID_ADDRESS, field, [8, 51, 244, 13], ""),
        (STATIC, -1, label, [8, 71, 244, 9], say(Key::Code)),
        (EDIT, ID_CODE, field, [8, 82, 90, 13], ""),
        (STATIC, ID_MESSAGE, label, [8, 102, 244, 34], ""),
        (
            BUTTON,
            IDOK,
            button | BS_DEFPUSHBUTTON as u32,
            [138, 142, 55, 14],
            say(Key::Connect),
        ),
        (
            BUTTON,
            IDCANCEL,
            button,
            [197, 142, 55, 14],
            say(Key::Cancel),
        ),
    ];

    let mut t: Vec<u16> = vec![1, 0xffff]; // version, signature
    let long = |t: &mut Vec<u16>, v: u32| t.extend([v as u16, (v >> 16) as u16]);
    long(&mut t, 0); // help
    long(&mut t, WS_EX_APPWINDOW);
    let style = WS_POPUP | WS_CAPTION | WS_SYSMENU | DS_CENTER as u32 | FONT;
    long(&mut t, style);
    t.push(items.len() as u16);
    t.extend([0, 0, 260, 163, 0, 0]); // place, size, no menu, the usual class
    t.extend(wide(say(Key::Name)));
    t.extend([9, 400, 1 << 8]); // points, weight, not italic and any character set
    t.extend(wide("Segoe UI"));
    for (class, id, style, place, text) in items {
        if t.len() % 2 == 1 {
            t.push(0);
        }
        long(&mut t, 0); // help
        long(&mut t, 0); // extended style
        long(&mut t, style);
        t.extend(place.map(|v| v as u16));
        long(&mut t, id as u32);
        t.extend([0xffff, class]);
        t.extend(wide(text));
        t.push(0); // no extra data
    }
    t.push(0); // for an odd length
    let pair = |[low, high]: &[u16; 2]| u32::from(*low) | u32::from(*high) << 16;
    t.as_chunks().0.iter().map(pair).collect()
}

#[cfg(test)]
mod tests {
    use windows_sys::Win32::System::Threading::CreateEventW;

    use super::*;

    struct Fake;

    impl App for Fake {
        fn status(&self) -> Status {
            Status {
                link: Link::Connected,
                paused: false,
                drives: Vec::new(),
                damaged: false,
            }
        }
        fn notices(&self) -> Vec<Notice> {
            Vec::new()
        }
        fn pair(&self, _: &str, _: &str) -> Result<String, String> {
            Err("agent_outdated".into())
        }
        fn unpair(&self) -> Result<(), String> {
            Ok(())
        }
        fn pause(&self, _: bool) {}
        fn page(&self, _: Lang) -> Option<String> {
            None
        }
    }

    /// One test, since both parts need the one window of the thread.
    #[test]
    fn taskbar_created_adds_the_icon_again_and_a_pasted_command_fills_both_fields() {
        start(Arc::new(Fake)).unwrap();
        UI.with(|ui| {
            let ui = ui.get().unwrap();
            // in place of a new Explorer, which knows no icon
            ui.remove_icon();
            // SAFETY: this thread's window; the message carries nothing
            unsafe { SendMessageW(ui.main, ui.taskbar_created, 0, 0) };
            // SAFETY: the data is complete and outlives the call
            let there = unsafe { Shell_NotifyIconW(NIM_MODIFY, &ui.icon_data(0)) };
            assert_eq!((there != 0, ui.there.get()), (true, true));

            ui.open_pairing();
            ui.set(
                ID_ADDRESS,
                "immascan-ripper pair http://server:8470 ABCD2345",
            );
            let fields = [ID_ADDRESS, ID_CODE].map(|id| ui.field(id));
            assert_eq!(fields, ["http://server:8470", "ABCD2345"]);
            // SAFETY: this thread's window
            unsafe { SendMessageW(ui.dialog.get(), WM_COMMAND, IDCANCEL as WPARAM, 0) };
            assert!(ui.dialog.get().is_null());
        });
    }

    #[test]
    fn a_second_reader_does_not_start() {
        let name = format!(r"Local\ripper-test-{}", std::process::id());
        assert!(first(&name));
        assert!(!first(&name));
        // something of this name that cannot be a mutex, in place of one that this user may not open
        let name = format!("{name}-event");
        // SAFETY: the name ends with a zero and outlives the call
        let event = unsafe { CreateEventW(null(), 0, 0, wide(&name).as_ptr()) };
        assert!(!event.is_null() && !first(&name));
    }

    #[test]
    fn a_reader_that_ends_is_waited_for() {
        let name = format!(r"Local\ripper-ending-{}", std::process::id());
        // SAFETY: the name ends with a zero and outlives the call
        let ending = unsafe { CreateMutexW(null(), 0, wide(&name).as_ptr()) };
        assert!(!free(&name, || true)); // it shows itself, so it goes on
        let looks = Cell::new(0);
        let shows = || {
            looks.set(looks.get() + 1);
            if looks.get() == 2 {
                // SAFETY: the handle from above, closed once
                unsafe { CloseHandle(ending) };
            }
            false
        };
        assert!(free(&name, shows));
        assert_eq!(looks.get(), 2);
    }

    #[test]
    fn a_page_that_nothing_opens_is_noticed() {
        // a file, since for an unknown kind of address Windows may offer its shop
        assert!(!shell_open(null_mut(), r"C:\no-such-file-of-ours.xyz"));
    }

    #[test]
    fn autostart_writes_and_removes_the_run_value() {
        set_autostart(true).unwrap();
        assert!(autostart());
        // as Task Manager does it, with the time after the state
        let (key, value) = (wide(APPROVED_KEY), wide(RUN_VALUE));
        for (state, on) in [(3u8, false), (2, true), (7, false), (6, true), (3, false)] {
            let data = [state, 0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8];
            // SAFETY: the names end with a zero; the length is the data's
            let error = unsafe {
                RegSetKeyValueW(
                    HKEY_CURRENT_USER,
                    key.as_ptr(),
                    value.as_ptr(),
                    REG_BINARY,
                    data.as_ptr().cast(),
                    data.len() as u32,
                )
            };
            assert_eq!((error, autostart()), (ERROR_SUCCESS, on));
        }
        set_autostart(true).unwrap();
        assert!(autostart());
        set_autostart(false).unwrap();
        assert!(!autostart());
    }
}
