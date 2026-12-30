// Vagabrain - Author: Xiangping Yin. Developed with Muse.
//! Desktop control executor core (Rust, std-only, single binary).
//!
//! Python keeps the menu / planner / grounder scheduling; this binary
//! owns everything that touches the real desktop: screenshot, mouse,
//! keyboard, pointer lease (park/resume + user-movement compensation),
//! verify-before-click, FrameStream latest-frame buffer, action
//! classification gate, double-Esc stop switch, user-takeover pause.
//! Design borrowed from SayHand / OpenDive (see
//! docs/skydive-clones-audit.md); implementation is our own.
//!
//! Protocol: JSON lines on stdin/stdout, one request per line:
//!   {"id":1,"cmd":"ping"}
//!   {"id":2,"cmd":"screenshot"}            -> width/height/png_b64/hash
//!   {"id":3,"cmd":"region_hash","x":..,"y":..}   (of last frame)
//!   {"id":4,"cmd":"click_verified","x":..,"y":..,"hash":".."}
//!   {"id":5,"cmd":"classify","kind":"type","text":"..","target":".."}
//!   cursor_pos | move | click | park | resume_home | type | key |
//!   scroll | release_all | feed_key | activity_poll |
//!   frame_start | frame_latest | frame_stop | crop_window |
//!   norm_to_pixel | shutdown
//! Responses: {"id":N,"ok":true,...} or {"id":N,"ok":false,"error":..}
//!
//! `--simulate` runs the fake backend end-to-end and exits 0/1.

use std::io::{BufRead, Write};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

// ---------------------------------------------------------------------
// Geometry / classification (ported 1:1 from desktop_agent.py)
// ---------------------------------------------------------------------

pub fn norm_to_pixel(nx: f64, ny: f64, width: i64, height: i64) -> (i64, i64) {
    let x = (nx.clamp(0.0, 1000.0) / 1000.0 * (width - 1) as f64).round() as i64;
    let y = (ny.clamp(0.0, 1000.0) / 1000.0 * (height - 1) as f64).round() as i64;
    (x, y)
}

/// SayHand crops.rs measured 480x270 at 2x best for small targets.
pub fn crop_window(cx: i64, cy: i64, width: i64, height: i64) -> (i64, i64, i64, i64) {
    let (crop_w, crop_h) = (480i64, 270i64);
    let left = (cx - crop_w / 2).clamp(0, (width - crop_w).max(0));
    let top = (cy - crop_h / 2).clamp(0, (height - crop_h).max(0));
    (left, top, (left + crop_w).min(width), (top + crop_h).min(height))
}

pub fn crop_norm_to_pixel(nx: f64, ny: f64, win: (i64, i64, i64, i64)) -> (i64, i64) {
    let (l, t, r, b) = win;
    let x = l as f64 + nx.clamp(0.0, 1000.0) / 1000.0 * (r - l - 1).max(1) as f64;
    let y = t as f64 + ny.clamp(0.0, 1000.0) / 1000.0 * (b - t - 1).max(1) as f64;
    (x.round() as i64, y.round() as i64)
}

const DANGER_WORDS: &[&str] = &[
    "send", "delete", "remove", "pay", "purchase", "buy", "checkout",
    "confirm order", "transfer", "empty trash", "recycle bin",
    "发送", "删除", "付款", "支付", "购买", "下单", "转账", "清空回收站",
];
const SENSITIVE_KEYS: &[&str] = &["ctrl+alt+delete", "alt+f4", "cmd+q", "super+l"];

fn contains_blocked_text(text: &str) -> bool {
    // curl|sh / wget|sh / powershell -enc / certutil -decode
    let t = text.to_lowercase();
    let pipe_shell = |tool: &str| {
        t.find(tool).map_or(false, |i| {
            let rest = &t[i..];
            rest.find('|').map_or(false, |p| {
                let after = rest[p + 1..].trim_start();
                after.starts_with("sh") || after.starts_with("bash")
                    || after.starts_with("sudo sh") || after.starts_with("sudo bash")
            })
        })
    };
    pipe_shell("curl") || pipe_shell("wget")
        || (t.contains("powershell") && t.contains("-enc"))
        || t.contains("certutil -decode") || t.contains("certutil  -decode")
}

fn contains_destructive_text(text: &str) -> bool {
    let t = text.to_lowercase();
    ["rm -rf", "mkfs", "dd if=", "shutdown", "reboot", "del /s", "del /q",
     "rmdir /s", "rmdir /q"].iter().any(|p| t.contains(p))
        || (t.contains("format ") && t.chars().any(|c| c == ':'))
}

/// ok|sensitive|destructive|blocked. Blocked never runs, even confirmed.
pub fn classify_action(kind: &str, target: &str, text: &str, note: &str) -> &'static str {
    if kind == "type" && !text.is_empty() {
        if contains_blocked_text(text) {
            return "blocked";
        }
        if contains_destructive_text(text) {
            return "destructive";
        }
    }
    if kind == "key" && SENSITIVE_KEYS.contains(&text.to_lowercase().as_str()) {
        return "sensitive";
    }
    let hay = format!("{} {} {}", target, text, note).to_lowercase();
    if DANGER_WORDS.iter().any(|w| hay.contains(w)) {
        return "destructive";
    }
    "ok"
}

// ---------------------------------------------------------------------
// Frame + region fingerprint
// ---------------------------------------------------------------------

#[derive(Clone)]
pub struct Frame {
    pub width: i64,
    pub height: i64,
    pub data: Vec<u8>, // BMP (Windows) or PNG (macOS/Linux/fake)
}

fn fnv1a(bytes: &[u8]) -> u64 {
    let mut h: u64 = 0xcbf29ce484222325;
    for &b in bytes {
        h ^= b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}

impl Frame {
    /// Fingerprint of the region around (x,y). BMP frames hash the real
    /// pixel crop; PNG frames hash a proportional byte window (same
    /// approach as the Python executor; detects region change).
    pub fn region_hash(&self, x: i64, y: i64, radius: i64) -> String {
        if self.data.len() > 54 && &self.data[0..2] == b"BM" {
            if let Some(h) = self.bmp_crop_hash(x, y, radius) {
                return h;
            }
        }
        if self.data.is_empty() {
            return String::new();
        }
        let frac = ((x + y) as f64 / 4000.0).clamp(0.0, 1.0);
        let start = (frac * self.data.len().saturating_sub(4096) as f64) as usize;
        let end = (start + 4096).min(self.data.len());
        format!("{:016x}", fnv1a(&self.data[start..end]))
    }

    fn bmp_crop_hash(&self, x: i64, y: i64, radius: i64) -> Option<String> {
        let d = &self.data;
        let offset = u32::from_le_bytes(d[10..14].try_into().ok()?) as usize;
        let bpp = u16::from_le_bytes(d[28..30].try_into().ok()?) as i64;
        if bpp != 24 && bpp != 32 {
            return None;
        }
        let bytes_pp = (bpp / 8) as usize;
        let row = ((self.width as usize * bytes_pp) + 3) & !3;
        // BMP rows are bottom-up when height is positive.
        let mut h: u64 = 0xcbf29ce484222325;
        for cy in (y - radius).max(0)..=(y + radius).min(self.height - 1) {
            let src_row = (self.height - 1 - cy) as usize;
            let x0 = (x - radius).max(0) as usize;
            let x1 = (x + radius).min(self.width - 1) as usize;
            let start = offset + src_row * row + x0 * bytes_pp;
            let end = offset + src_row * row + (x1 + 1) * bytes_pp;
            if end > d.len() {
                return None;
            }
            for &b in &d[start..end] {
                h ^= b as u64;
                h = h.wrapping_mul(0x100000001b3);
            }
        }
        Some(format!("{:016x}", h))
    }
}

// ---------------------------------------------------------------------
// Backend trait + fake
// ---------------------------------------------------------------------

pub trait Backend {
    fn screenshot(&mut self) -> Result<Frame, String>;
    fn cursor_pos(&mut self) -> Option<(i64, i64)>;
    fn move_cursor(&mut self, x: i64, y: i64) -> Result<(), String>;
    fn click(&mut self) -> Result<(), String>;
    fn type_text(&mut self, text: &str) -> Result<(), String>;
    fn key(&mut self, name: &str) -> Result<(), String>;
    fn scroll(&mut self, dy: i64) -> Result<(), String>;
    fn release_all(&mut self);
}

pub struct FakeBackend {
    pub pos: (i64, i64),
    pub clicks: Vec<(i64, i64)>,
    pub typed: Vec<String>,
    pub keys: Vec<String>,
    pub released: bool,
    pub hashes: Vec<String>, // scripted region hashes, popped per shot
    pub shots: usize,
}

impl FakeBackend {
    pub fn new() -> Self {
        FakeBackend { pos: (10, 10), clicks: vec![], typed: vec![],
                      keys: vec![], released: false, hashes: vec![], shots: 0 }
    }
}

impl Backend for FakeBackend {
    fn screenshot(&mut self) -> Result<Frame, String> {
        self.shots += 1;
        let h = if self.hashes.is_empty() { "same".to_string() }
                else { self.hashes.remove(0) };
        // Encode the scripted hash into the frame bytes so region_hash
        // (byte-window path) is stable per scripted value: pad so the
        // proportional window always covers the marker.
        let marker = h.into_bytes();
        let mut data = Vec::with_capacity(8192);
        while data.len() < 8192 {
            data.extend_from_slice(&marker);
            data.push(b'.');
        }
        data.truncate(8192);
        Ok(Frame { width: 1920, height: 1080, data })
    }
    fn cursor_pos(&mut self) -> Option<(i64, i64)> { Some(self.pos) }
    fn move_cursor(&mut self, x: i64, y: i64) -> Result<(), String> {
        self.pos = (x, y); Ok(())
    }
    fn click(&mut self) -> Result<(), String> {
        self.clicks.push(self.pos); Ok(())
    }
    fn type_text(&mut self, text: &str) -> Result<(), String> {
        self.typed.push(text.to_string()); Ok(())
    }
    fn key(&mut self, name: &str) -> Result<(), String> {
        self.keys.push(name.to_string()); Ok(())
    }
    fn scroll(&mut self, _dy: i64) -> Result<(), String> { Ok(()) }
    fn release_all(&mut self) { self.released = true; }
}

// ---------------------------------------------------------------------
// Pointer lease / stop switch / user activity
// ---------------------------------------------------------------------

pub struct PointerLease {
    pub origin: Option<(i64, i64)>,
    pub left_at: Option<(i64, i64)>,
    pub parked: bool,
}

impl PointerLease {
    pub fn begin<B: Backend>(b: &mut B) -> Self {
        PointerLease { origin: b.cursor_pos(), left_at: None, parked: false }
    }
    pub fn move_to<B: Backend>(&mut self, b: &mut B, x: i64, y: i64)
        -> Result<(), String> {
        b.move_cursor(x, y)?;
        self.left_at = Some((x, y));
        Ok(())
    }
    /// Hover over target; pointer stays until resume_home (SayHand Parked).
    pub fn park(&mut self) { self.parked = true; }
    pub fn resume_home<B: Backend>(&mut self, b: &mut B) {
        if let Some(o) = self.origin {
            let _ = b.move_cursor(o.0, o.1);
        }
        self.parked = false;
        self.origin = None;
    }
    /// Return the pointer, compensating user movement during the lease.
    pub fn finish<B: Backend>(&mut self, b: &mut B) {
        if self.parked {
            return;
        }
        if let Some(origin) = self.origin {
            let (mut dx, mut dy) = (0i64, 0i64);
            if let (Some(left), Some(now)) = (self.left_at, b.cursor_pos()) {
                dx = now.0 - left.0;
                dy = now.1 - left.1;
            }
            let _ = b.move_cursor(origin.0 + dx, origin.1 + dy);
        }
        self.origin = None;
    }
}

pub struct StopSwitch {
    pub window_s: f64,
    pub last_esc: Option<f64>,
    pub stopped: bool,
}

impl StopSwitch {
    pub fn new() -> Self {
        StopSwitch { window_s: 0.6, last_esc: None, stopped: false }
    }
    pub fn feed_key(&mut self, key: &str, now: f64) -> bool {
        if key == "esc" {
            if let Some(last) = self.last_esc {
                if now - last <= self.window_s {
                    self.stopped = true;
                }
            }
            self.last_esc = Some(now);
        }
        self.stopped
    }
}

pub struct UserActivity {
    pub idle_s: f64,
    pub last_pos: Option<(i64, i64)>,
    pub last_active: Option<f64>,
}

impl UserActivity {
    pub fn new() -> Self {
        UserActivity { idle_s: 3.0, last_pos: None, last_active: None }
    }
    /// True while the user is (recently) moving the mouse.
    pub fn poll<B: Backend>(&mut self, b: &mut B, now: f64) -> bool {
        let pos = b.cursor_pos();
        if let (Some(last), Some(p)) = (self.last_pos, pos) {
            if p != last {
                self.last_active = Some(now);
            }
        }
        self.last_pos = pos;
        self.last_active.map_or(false, |t| now - t < self.idle_s)
    }
}

// ---------------------------------------------------------------------
// FrameStream: latest-frame-wins background capture
// ---------------------------------------------------------------------

pub struct FrameStream {
    latest: Arc<Mutex<Option<(Frame, u64)>>>,
    stop: Arc<Mutex<bool>>,
    handle: Option<std::thread::JoinHandle<()>>,
}

impl FrameStream {
    pub fn start<B: Backend + Send + 'static>(mut backend: B, fps: f64) -> Self {
        let latest = Arc::new(Mutex::new(None));
        let stop = Arc::new(Mutex::new(false));
        let (l2, s2) = (latest.clone(), stop.clone());
        let interval = Duration::from_secs_f64(1.0 / fps.max(0.1));
        let handle = std::thread::spawn(move || {
            let mut seq = 0u64;
            while !*s2.lock().unwrap() {
                if let Ok(frame) = backend.screenshot() {
                    seq += 1;
                    *l2.lock().unwrap() = Some((frame, seq));
                }
                std::thread::sleep(interval);
            }
        });
        FrameStream { latest, stop, handle: Some(handle) }
    }
    pub fn latest(&self) -> Option<(Frame, u64)> {
        self.latest.lock().unwrap().clone()
    }
    pub fn stop(&mut self) {
        *self.stop.lock().unwrap() = true;
        if let Some(h) = self.handle.take() {
            let _ = h.join();
        }
    }
}

fn now_s() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

// ---------------------------------------------------------------------
// Platform backends (real). No third-party crates: direct FFI on
// Windows/macOS, system tools on Linux (same contract as Python).
// ---------------------------------------------------------------------

#[cfg(windows)]
mod win {
    use super::{Backend, Frame};
    use std::ffi::c_void;

    #[repr(C)]
    struct Point { x: i32, y: i32 }
    #[repr(C)]
    #[derive(Clone, Copy)]
    struct MouseInput { dx: i32, dy: i32, data: u32, flags: u32,
                        time: u32, extra: usize }
    #[repr(C)]
    #[derive(Clone, Copy)]
    struct KeybdInput { vk: u16, scan: u16, flags: u32, time: u32,
                        extra: usize }
    #[repr(C)]
    union InputUnion { mi: MouseInput, ki: KeybdInput }
    #[repr(C)]
    struct Input { kind: u32, u: InputUnion }

    #[link(name = "user32")]
    extern "system" {
        fn GetCursorPos(p: *mut Point) -> i32;
        fn SetCursorPos(x: i32, y: i32) -> i32;
        fn SendInput(n: u32, inputs: *const Input, size: i32) -> u32;
        fn GetSystemMetrics(i: i32) -> i32;
        fn GetDC(hwnd: *mut c_void) -> *mut c_void;
        fn ReleaseDC(hwnd: *mut c_void, dc: *mut c_void) -> i32;
        fn keybd_event(vk: u8, scan: u8, flags: u32, extra: usize);
        fn VkKeyScanW(ch: u16) -> i16;
    }
    #[link(name = "gdi32")]
    extern "system" {
        fn CreateCompatibleDC(dc: *mut c_void) -> *mut c_void;
        fn CreateCompatibleBitmap(dc: *mut c_void, w: i32, h: i32)
            -> *mut c_void;
        fn SelectObject(dc: *mut c_void, obj: *mut c_void) -> *mut c_void;
        fn BitBlt(dst: *mut c_void, x: i32, y: i32, w: i32, h: i32,
                  src: *mut c_void, sx: i32, sy: i32, rop: u32) -> i32;
        fn GetDIBits(dc: *mut c_void, bmp: *mut c_void, start: u32,
                     lines: u32, bits: *mut c_void, info: *mut c_void,
                     usage: u32) -> i32;
        fn DeleteObject(obj: *mut c_void) -> i32;
        fn DeleteDC(dc: *mut c_void) -> i32;
    }

    pub struct WindowsBackend;

    impl WindowsBackend {
        fn send_mouse(&self, flags: u32, data: u32) {
            let inp = Input { kind: 0, u: InputUnion { mi: MouseInput {
                dx: 0, dy: 0, data, flags, time: 0, extra: 0 } } };
            unsafe { SendInput(1, &inp, std::mem::size_of::<Input>() as i32); }
        }
        fn send_unicode(&self, ch: u16) {
            for flags in [0x0004u32, 0x0004 | 0x0002] {
                let inp = Input { kind: 1, u: InputUnion { ki: KeybdInput {
                    vk: 0, scan: ch, flags, time: 0, extra: 0 } } };
                unsafe { SendInput(1, &inp,
                                   std::mem::size_of::<Input>() as i32); }
            }
        }
    }

    impl Backend for WindowsBackend {
        fn screenshot(&mut self) -> Result<Frame, String> {
            // GDI capture straight to in-memory 32bpp BMP (no temp file,
            // no PowerShell): region_hash then hashes real pixels.
            unsafe {
                let w = GetSystemMetrics(0);
                let h = GetSystemMetrics(1);
                let screen = GetDC(std::ptr::null_mut());
                let mem = CreateCompatibleDC(screen);
                let bmp = CreateCompatibleBitmap(screen, w, h);
                let old = SelectObject(mem, bmp);
                BitBlt(mem, 0, 0, w, h, screen, 0, 0, 0x00CC0020);
                // BITMAPINFOHEADER (40 bytes) inside BITMAPINFO.
                let mut info = [0u8; 40];
                info[0..4].copy_from_slice(&40u32.to_le_bytes());
                info[4..8].copy_from_slice(&w.to_le_bytes());
                info[8..12].copy_from_slice(&h.to_le_bytes());
                info[12..14].copy_from_slice(&1u16.to_le_bytes());
                info[14..16].copy_from_slice(&32u16.to_le_bytes());
                let pixels_len = (w * h * 4) as usize;
                let mut pixels = vec![0u8; pixels_len];
                let got = GetDIBits(mem, bmp, 0, h as u32,
                                    pixels.as_mut_ptr() as *mut c_void,
                                    info.as_mut_ptr() as *mut c_void, 0);
                SelectObject(mem, old);
                DeleteObject(bmp);
                DeleteDC(mem);
                ReleaseDC(std::ptr::null_mut(), screen);
                if got == 0 {
                    return Err("GetDIBits failed".into());
                }
                let mut data = Vec::with_capacity(54 + pixels_len);
                data.extend_from_slice(b"BM");
                data.extend_from_slice(&((54 + pixels_len) as u32).to_le_bytes());
                data.extend_from_slice(&[0u8; 4]);
                data.extend_from_slice(&54u32.to_le_bytes());
                data.extend_from_slice(&info);
                data.extend_from_slice(&pixels);
                Ok(Frame { width: w as i64, height: h as i64, data })
            }
        }
        fn cursor_pos(&mut self) -> Option<(i64, i64)> {
            let mut p = Point { x: 0, y: 0 };
            if unsafe { GetCursorPos(&mut p) } != 0 {
                Some((p.x as i64, p.y as i64))
            } else { None }
        }
        fn move_cursor(&mut self, x: i64, y: i64) -> Result<(), String> {
            unsafe { SetCursorPos(x as i32, y as i32); }
            Ok(())
        }
        fn click(&mut self) -> Result<(), String> {
            self.send_mouse(0x0002, 0); // LEFTDOWN
            self.send_mouse(0x0004, 0); // LEFTUP
            Ok(())
        }
        fn type_text(&mut self, text: &str) -> Result<(), String> {
            let mut buf = [0u16; 2];
            for ch in text.chars() {
                for unit in ch.encode_utf16(&mut buf) {
                    self.send_unicode(*unit);
                }
            }
            Ok(())
        }
        fn key(&mut self, name: &str) -> Result<(), String> {
            let vk = match name.to_lowercase().as_str() {
                "enter" => 0x0D, "esc" => 0x1B, "tab" => 0x09,
                "space" => 0x20, "backspace" => 0x08,
                _ if name.chars().count() == 1 => {
                    let c = name.chars().next().unwrap() as u16;
                    (unsafe { VkKeyScanW(c) } & 0xFF) as u8
                }
                _ => 0,
            };
            if vk != 0 {
                unsafe {
                    keybd_event(vk, 0, 0, 0);
                    keybd_event(vk, 0, 2, 0);
                }
            }
            Ok(())
        }
        fn scroll(&mut self, dy: i64) -> Result<(), String> {
            self.send_mouse(0x0800, (dy * 120) as u32); // WHEEL
            Ok(())
        }
        fn release_all(&mut self) {
            for vk in [0x10u8, 0x11, 0x12] { // shift/ctrl/alt
                unsafe { keybd_event(vk, 0, 2, 0); }
            }
        }
    }
}

#[cfg(target_os = "macos")]
mod mac {
    use super::{Backend, Frame};
    use std::ffi::c_void;

    #[repr(C)]
    #[derive(Clone, Copy)]
    struct CGPoint { x: f64, y: f64 }

    #[link(name = "ApplicationServices", kind = "framework")]
    extern "C" {
        fn CGEventCreate(source: *mut c_void) -> *mut c_void;
        fn CGEventGetLocation(event: *mut c_void) -> CGPoint;
        fn CGEventCreateMouseEvent(source: *mut c_void, kind: u32,
                                   pos: CGPoint, button: u32) -> *mut c_void;
        fn CGEventCreateKeyboardEvent(source: *mut c_void, keycode: u16,
                                      key_down: bool) -> *mut c_void;
        fn CGEventKeyboardSetUnicodeString(event: *mut c_void, len: usize,
                                           chars: *const u16);
        fn CGEventCreateScrollWheelEvent(source: *mut c_void, unit: u32,
                                         wheel_count: u32, wheel1: i32)
            -> *mut c_void;
        fn CGEventPost(tap: u32, event: *mut c_void);
        fn CFRelease(cf: *mut c_void);
        fn CGWarpMouseCursorPosition(pos: CGPoint) -> i32;
    }
    // CGEventType: LeftMouseDown=1 LeftMouseUp=2 MouseMoved=5
    const HID_TAP: u32 = 0;

    pub struct MacBackend;

    impl MacBackend {
        fn post_mouse(&self, kind: u32, x: i64, y: i64) {
            unsafe {
                let ev = CGEventCreateMouseEvent(
                    std::ptr::null_mut(), kind,
                    CGPoint { x: x as f64, y: y as f64 }, 0);
                if !ev.is_null() {
                    CGEventPost(HID_TAP, ev);
                    CFRelease(ev);
                }
            }
        }
        fn post_key(&self, code: u16, unicode: Option<&[u16]>) {
            unsafe {
                for down in [true, false] {
                    let ev = CGEventCreateKeyboardEvent(
                        std::ptr::null_mut(), code, down);
                    if ev.is_null() { continue; }
                    if let Some(chars) = unicode {
                        CGEventKeyboardSetUnicodeString(
                            ev, chars.len(), chars.as_ptr());
                    }
                    CGEventPost(HID_TAP, ev);
                    CFRelease(ev);
                }
            }
        }
    }

    impl Backend for MacBackend {
        fn screenshot(&mut self) -> Result<Frame, String> {
            // screencapture: no PNG encoder in std; system tool is the
            // documented path (Screen Recording permission applies).
            let tmp = std::env::temp_dir()
                .join(format!("vagabrain-shot-{}.png", std::process::id()));
            let out = std::process::Command::new("screencapture")
                .args(["-x", "-t", "png"]).arg(&tmp)
                .output().map_err(|e| e.to_string())?;
            if !out.status.success() {
                return Err("screencapture failed (Screen Recording \
                            permission?)".into());
            }
            let data = std::fs::read(&tmp).map_err(|e| e.to_string())?;
            let _ = std::fs::remove_file(&tmp);
            let (w, h) = png_size(&data);
            Ok(Frame { width: w, height: h, data })
        }
        fn cursor_pos(&mut self) -> Option<(i64, i64)> {
            unsafe {
                let ev = CGEventCreate(std::ptr::null_mut());
                if ev.is_null() { return None; }
                let p = CGEventGetLocation(ev);
                CFRelease(ev);
                Some((p.x.round() as i64, p.y.round() as i64))
            }
        }
        fn move_cursor(&mut self, x: i64, y: i64) -> Result<(), String> {
            unsafe {
                CGWarpMouseCursorPosition(
                    CGPoint { x: x as f64, y: y as f64 });
            }
            self.post_mouse(5, x, y);
            Ok(())
        }
        fn click(&mut self) -> Result<(), String> {
            let (x, y) = self.cursor_pos().unwrap_or((0, 0));
            self.post_mouse(1, x, y);
            self.post_mouse(2, x, y);
            Ok(())
        }
        fn type_text(&mut self, text: &str) -> Result<(), String> {
            // Accessibility permission required for CGEvent posting.
            for ch in text.chars() {
                let mut buf = [0u16; 2];
                let units: Vec<u16> =
                    ch.encode_utf16(&mut buf).to_vec();
                self.post_key(0, Some(&units));
            }
            Ok(())
        }
        fn key(&mut self, name: &str) -> Result<(), String> {
            let code = match name.to_lowercase().as_str() {
                "enter" => Some(36), "esc" => Some(53), "tab" => Some(48),
                "space" => Some(49), "backspace" => Some(51),
                _ => None,
            };
            match code {
                Some(c) => self.post_key(c, None),
                None if name.chars().count() == 1 =>
                    return self.type_text(name),
                None => {}
            }
            Ok(())
        }
        fn scroll(&mut self, dy: i64) -> Result<(), String> {
            unsafe {
                let ev = CGEventCreateScrollWheelEvent(
                    std::ptr::null_mut(), 1, 1, (-dy * 3) as i32);
                if !ev.is_null() {
                    CGEventPost(HID_TAP, ev);
                    CFRelease(ev);
                }
            }
            Ok(())
        }
        fn release_all(&mut self) {}
    }

    pub fn png_size(data: &[u8]) -> (i64, i64) {
        if data.len() >= 24 && &data[0..8] == b"\x89PNG\r\n\x1a\n" {
            (u32::from_be_bytes(data[16..20].try_into().unwrap()) as i64,
             u32::from_be_bytes(data[20..24].try_into().unwrap()) as i64)
        } else { (1920, 1080) }
    }
}

#[cfg(target_os = "linux")]
mod linux {
    use super::{Backend, Frame};
    use std::process::Command;

    pub struct LinuxBackend {
        wayland: bool,
    }

    fn which(tool: &str) -> bool {
        Command::new("which").arg(tool)
            .output().map(|o| o.status.success()).unwrap_or(false)
    }

    impl LinuxBackend {
        pub fn new() -> Result<Self, String> {
            let wayland = std::env::var_os("WAYLAND_DISPLAY").is_some();
            let need: &[&str] = if wayland { &["ydotool", "grim"] }
                                else { &["xdotool"] };
            let missing: Vec<&str> =
                need.iter().cloned().filter(|t| !which(t)).collect();
            if !missing.is_empty() {
                return Err(format!(
                    "missing tools: {} (install: sudo apt install {})",
                    missing.join(", "), missing.join(" ")));
            }
            Ok(LinuxBackend { wayland })
        }
        fn run(&self, args: &[&str]) -> Result<(), String> {
            let out = Command::new(args[0]).args(&args[1..])
                .output().map_err(|e| e.to_string())?;
            if out.status.success() { Ok(()) }
            else { Err(format!("{} failed", args[0])) }
        }
    }

    impl Backend for LinuxBackend {
        fn screenshot(&mut self) -> Result<Frame, String> {
            let tmp = std::env::temp_dir()
                .join(format!("vagabrain-shot-{}.png", std::process::id()));
            let tmp_s = tmp.to_string_lossy().to_string();
            if self.wayland {
                self.run(&["grim", &tmp_s])?;
            } else if which("scrot") {
                self.run(&["scrot", "-o", &tmp_s])?;
            } else {
                self.run(&["import", "-window", "root", &tmp_s])?;
            }
            let data = std::fs::read(&tmp).map_err(|e| e.to_string())?;
            let _ = std::fs::remove_file(&tmp);
            let (w, h) = if data.len() >= 24
                && &data[0..8] == b"\x89PNG\r\n\x1a\n" {
                (u32::from_be_bytes(data[16..20].try_into().unwrap()) as i64,
                 u32::from_be_bytes(data[20..24].try_into().unwrap()) as i64)
            } else { (1920, 1080) };
            Ok(Frame { width: w, height: h, data })
        }
        fn cursor_pos(&mut self) -> Option<(i64, i64)> {
            if self.wayland { return None; }
            let out = Command::new("xdotool")
                .args(["getmouselocation", "--shell"])
                .output().ok()?;
            let text = String::from_utf8_lossy(&out.stdout);
            let get = |k: &str| text.lines()
                .find_map(|l| l.strip_prefix(k))
                .and_then(|v| v.parse::<i64>().ok());
            Some((get("X=")?, get("Y=")?))
        }
        fn move_cursor(&mut self, x: i64, y: i64) -> Result<(), String> {
            if self.wayland {
                self.run(&["ydotool", "mousemove", "--absolute",
                           "-x", &x.to_string(), "-y", &y.to_string()])
            } else {
                self.run(&["xdotool", "mousemove",
                           &x.to_string(), &y.to_string()])
            }
        }
        fn click(&mut self) -> Result<(), String> {
            if self.wayland { self.run(&["ydotool", "click", "0xC0"]) }
            else { self.run(&["xdotool", "click", "1"]) }
        }
        fn type_text(&mut self, text: &str) -> Result<(), String> {
            if self.wayland { self.run(&["ydotool", "type", "--", text]) }
            else { self.run(&["xdotool", "type", "--", text]) }
        }
        fn key(&mut self, name: &str) -> Result<(), String> {
            let k = match name.to_lowercase().as_str() {
                "enter" => "Return", "esc" => "Escape", "tab" => "Tab",
                "space" => "space", "backspace" => "BackSpace",
                _ => name,
            };
            if self.wayland { self.run(&["ydotool", "key", k]) }
            else { self.run(&["xdotool", "key", k]) }
        }
        fn scroll(&mut self, dy: i64) -> Result<(), String> {
            let btn = if dy > 0 { "5" } else { "4" };
            for _ in 0..dy.abs().max(1) {
                if self.wayland {
                    self.run(&["ydotool", "click",
                               &format!("0xC{}", btn)])?;
                } else {
                    self.run(&["xdotool", "click", btn])?;
                }
            }
            Ok(())
        }
        fn release_all(&mut self) {}
    }
}

impl Backend for Box<dyn Backend + Send> {
    fn screenshot(&mut self) -> Result<Frame, String> { (**self).screenshot() }
    fn cursor_pos(&mut self) -> Option<(i64, i64)> { (**self).cursor_pos() }
    fn move_cursor(&mut self, x: i64, y: i64) -> Result<(), String> {
        (**self).move_cursor(x, y)
    }
    fn click(&mut self) -> Result<(), String> { (**self).click() }
    fn type_text(&mut self, text: &str) -> Result<(), String> {
        (**self).type_text(text)
    }
    fn key(&mut self, name: &str) -> Result<(), String> { (**self).key(name) }
    fn scroll(&mut self, dy: i64) -> Result<(), String> { (**self).scroll(dy) }
    fn release_all(&mut self) { (**self).release_all() }
}

fn make_backend() -> Result<Box<dyn Backend + Send>, String> {
    #[cfg(windows)]
    { Ok(Box::new(win::WindowsBackend)) }
    #[cfg(target_os = "macos")]
    { Ok(Box::new(mac::MacBackend)) }
    #[cfg(target_os = "linux")]
    { Ok(Box::new(linux::LinuxBackend::new()?)) }
    #[cfg(not(any(windows, target_os = "macos", target_os = "linux")))]
    { Err("unsupported platform".into()) }
}

// ---------------------------------------------------------------------
// Minimal JSON (std-only): field extraction + escaping + base64.
// Requests are produced by our own Python client, flat objects only.
// ---------------------------------------------------------------------

fn json_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 =>
                out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out
}

fn find_value<'a>(json: &'a str, key: &str) -> Option<&'a str> {
    let pat = format!("\"{}\"", key);
    let mut start = 0;
    while let Some(i) = json[start..].find(&pat) {
        let after = start + i + pat.len();
        let rest = json[after..].trim_start();
        if let Some(v) = rest.strip_prefix(':') {
            return Some(v.trim_start());
        }
        start = after;
    }
    None
}

fn get_str(json: &str, key: &str) -> Option<String> {
    let v = find_value(json, key)?;
    let mut chars = v.chars();
    if chars.next()? != '"' {
        return None;
    }
    let mut out = String::new();
    let mut it = v[1..].chars().peekable();
    while let Some(c) = it.next() {
        match c {
            '"' => return Some(out),
            '\\' => match it.next()? {
                'n' => out.push('\n'),
                'r' => out.push('\r'),
                't' => out.push('\t'),
                '"' => out.push('"'),
                '\\' => out.push('\\'),
                '/' => out.push('/'),
                'u' => {
                    let hex: String = it.by_ref().take(4).collect();
                    let mut code =
                        u32::from_str_radix(&hex, 16).ok()?;
                    if (0xD800..0xDC00).contains(&code) {
                        // surrogate pair
                        let save: String = it.by_ref().take(6).collect();
                        if save.starts_with("\\u") {
                            let lo = u32::from_str_radix(&save[2..], 16)
                                .ok()?;
                            code = 0x10000 + ((code - 0xD800) << 10)
                                + (lo - 0xDC00);
                        }
                    }
                    out.push(char::from_u32(code)?);
                }
                _ => return None,
            },
            c => out.push(c),
        }
    }
    None
}

fn get_f64(json: &str, key: &str) -> Option<f64> {
    let v = find_value(json, key)?;
    let end = v.find(|c: char| !(c.is_ascii_digit() || "-+.eE".contains(c)))
        .unwrap_or(v.len());
    v[..end].parse().ok()
}

fn get_i64(json: &str, key: &str) -> Option<i64> {
    get_f64(json, key).map(|f| f.round() as i64)
}

fn b64_encode(data: &[u8]) -> String {
    const T: &[u8] =
        b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity((data.len() + 2) / 3 * 4);
    for chunk in data.chunks(3) {
        let b = [chunk[0], *chunk.get(1).unwrap_or(&0),
                 *chunk.get(2).unwrap_or(&0)];
        let n = ((b[0] as u32) << 16) | ((b[1] as u32) << 8) | b[2] as u32;
        out.push(T[(n >> 18) as usize & 63] as char);
        out.push(T[(n >> 12) as usize & 63] as char);
        out.push(if chunk.len() > 1 { T[(n >> 6) as usize & 63] as char }
                 else { '=' });
        out.push(if chunk.len() > 2 { T[n as usize & 63] as char }
                 else { '=' });
    }
    out
}

// ---------------------------------------------------------------------
// Server state + dispatch
// ---------------------------------------------------------------------

struct Server<B: Backend> {
    backend: B,
    fake: bool,
    stream: Option<FrameStream>,
    lease: Option<PointerLease>,
    stop: StopSwitch,
    activity: UserActivity,
    last_frame: Option<Frame>,
}

impl<B: Backend> Server<B> {
    fn new(backend: B) -> Self {
        Server { backend, fake: false, stream: None, lease: None,
                 stop: StopSwitch::new(),
                 activity: UserActivity::new(), last_frame: None }
    }

    fn dispatch(&mut self, req: &str) -> String {
        let id = get_i64(req, "id").unwrap_or(0);
        let cmd = get_str(req, "cmd").unwrap_or_default();
        match self.handle(&cmd, req) {
            Ok(extra) => format!("{{\"id\":{},\"ok\":true{}}}", id, extra),
            Err(e) => format!("{{\"id\":{},\"ok\":false,\"error\":\"{}\"}}",
                              id, json_escape(&e)),
        }
    }

    fn handle(&mut self, cmd: &str, req: &str) -> Result<String, String> {
        match cmd {
            "ping" => Ok(format!(",\"version\":\"{}\"",
                                 env!("CARGO_PKG_VERSION"))),
            "screenshot" => {
                let frame = self.backend.screenshot()?;
                let out = format!(
                    ",\"width\":{},\"height\":{},\"data_b64\":\"{}\"",
                    frame.width, frame.height, b64_encode(&frame.data));
                self.last_frame = Some(frame);
                Ok(out)
            }
            "region_hash" => {
                let (x, y) = (get_i64(req, "x").unwrap_or(0),
                              get_i64(req, "y").unwrap_or(0));
                let radius = get_i64(req, "radius").unwrap_or(40);
                let frame = self.last_frame.as_ref()
                    .ok_or("no frame captured yet")?;
                Ok(format!(",\"hash\":\"{}\"",
                           frame.region_hash(x, y, radius)))
            }
            "cursor_pos" => match self.backend.cursor_pos() {
                Some((x, y)) => Ok(format!(",\"x\":{},\"y\":{}", x, y)),
                None => Err("cursor position unavailable".into()),
            },
            "move" => {
                let (x, y) = (get_i64(req, "x").unwrap_or(0),
                              get_i64(req, "y").unwrap_or(0));
                self.backend.move_cursor(x, y)?;
                Ok(String::new())
            }
            "click" => { self.backend.click()?; Ok(String::new()) }
            "click_verified" => {
                // Atomic: fresh capture -> region compare -> lease ->
                // click -> give pointer back. Mismatch = do not click.
                let (x, y) = (get_i64(req, "x").unwrap_or(0),
                              get_i64(req, "y").unwrap_or(0));
                let expected = get_str(req, "hash").unwrap_or_default();
                let fresh = self.backend.screenshot()?;
                let actual = fresh.region_hash(x, y, 40);
                self.last_frame = Some(fresh);
                if !expected.is_empty() && actual != expected {
                    return Err(format!("verify_failed:{}", actual));
                }
                let mut lease = PointerLease::begin(&mut self.backend);
                lease.move_to(&mut self.backend, x, y)?;
                let r = self.backend.click();
                lease.finish(&mut self.backend);
                r?;
                Ok(format!(",\"hash\":\"{}\"", actual))
            }
            "park" => {
                // Begin (or keep) a lease and hover over the target.
                let (x, y) = (get_i64(req, "x").unwrap_or(0),
                              get_i64(req, "y").unwrap_or(0));
                if self.lease.is_none() {
                    self.lease = Some(PointerLease::begin(&mut self.backend));
                }
                let lease = self.lease.as_mut().unwrap();
                lease.move_to(&mut self.backend, x, y)?;
                lease.park();
                Ok(String::new())
            }
            "resume_home" => {
                if let Some(mut lease) = self.lease.take() {
                    lease.resume_home(&mut self.backend);
                }
                Ok(String::new())
            }
            "type" => {
                let text = get_str(req, "text").unwrap_or_default();
                if classify_action("type", "", &text, "") == "blocked" {
                    return Err("blocked".into());
                }
                self.backend.type_text(&text)?;
                Ok(String::new())
            }
            "key" => {
                let name = get_str(req, "text")
                    .unwrap_or_else(|| "enter".into());
                self.backend.key(&name)?;
                Ok(String::new())
            }
            "scroll" => {
                self.backend.scroll(get_i64(req, "dy").unwrap_or(3))?;
                Ok(String::new())
            }
            "release_all" => {
                self.backend.release_all();
                Ok(String::new())
            }
            "classify" => {
                let level = classify_action(
                    &get_str(req, "kind").unwrap_or_default(),
                    &get_str(req, "target").unwrap_or_default(),
                    &get_str(req, "text").unwrap_or_default(),
                    &get_str(req, "note").unwrap_or_default());
                Ok(format!(",\"level\":\"{}\"", level))
            }
            "feed_key" => {
                let key = get_str(req, "text").unwrap_or_default();
                let now = get_f64(req, "now").unwrap_or_else(now_s);
                let stopped = self.stop.feed_key(&key, now);
                if stopped {
                    self.backend.release_all();
                }
                Ok(format!(",\"stopped\":{}", stopped))
            }
            "activity_poll" => {
                let now = get_f64(req, "now").unwrap_or_else(now_s);
                let active = self.activity.poll(&mut self.backend, now);
                Ok(format!(",\"active\":{}", active))
            }
            "crop_window" => {
                let (l, t, r, b) = crop_window(
                    get_i64(req, "x").unwrap_or(0),
                    get_i64(req, "y").unwrap_or(0),
                    get_i64(req, "width").unwrap_or(1920),
                    get_i64(req, "height").unwrap_or(1080));
                Ok(format!(",\"left\":{},\"top\":{},\"right\":{},\"bottom\":{}",
                           l, t, r, b))
            }
            "norm_to_pixel" => {
                let (x, y) = norm_to_pixel(
                    get_f64(req, "nx").unwrap_or(0.0),
                    get_f64(req, "ny").unwrap_or(0.0),
                    get_i64(req, "width").unwrap_or(1920),
                    get_i64(req, "height").unwrap_or(1080));
                Ok(format!(",\"x\":{},\"y\":{}", x, y))
            }
            "frame_start" => {
                let fps = get_f64(req, "fps").unwrap_or(4.0);
                let backend: Box<dyn Backend + Send> = if self.fake {
                    Box::new(FakeBackend::new())
                } else {
                    make_backend()?
                };
                self.stream = Some(FrameStream::start(backend, fps));
                Ok(String::new())
            }
            "frame_latest" => {
                let stream = self.stream.as_ref()
                    .ok_or("frame stream not started")?;
                match stream.latest() {
                    Some((frame, seq)) => {
                        let out = format!(
                            ",\"seq\":{},\"width\":{},\"height\":{},                             \"data_b64\":\"{}\"",
                            seq, frame.width, frame.height,
                            b64_encode(&frame.data));
                        self.last_frame = Some(frame);
                        Ok(out)
                    }
                    None => Err("no frame yet".into()),
                }
            }
            "frame_stop" => {
                if let Some(mut stream) = self.stream.take() {
                    stream.stop();
                }
                Ok(String::new())
            }
            "shutdown" => Err("__shutdown__".into()),
            other => Err(format!("unknown cmd: {}", other)),
        }
    }
}

fn serve<B: Backend>(backend: B, fake: bool) -> i32 {
    let mut server = Server::new(backend);
    server.fake = fake;
    let stdin = std::io::stdin();
    let mut stdout = std::io::stdout().lock();
    for line in stdin.lock().lines() {
        let line = match line { Ok(l) => l, Err(_) => break };
        if line.trim().is_empty() {
            continue;
        }
        let resp = server.dispatch(&line);
        if resp.contains("__shutdown__") {
            let _ = writeln!(stdout, "{{\"ok\":true,\"bye\":true}}");
            let _ = stdout.flush();
            return 0;
        }
        let _ = writeln!(stdout, "{}", resp);
        let _ = stdout.flush();
    }
    0
}

/// Offline end-to-end smoke on the fake backend (mirrors Python
/// desktop_agent.py --simulate): verified click, pointer given back.
fn simulate() -> i32 {
    let mut server = Server::new(FakeBackend::new());
    let shot = server.dispatch(r#"{"id":1,"cmd":"screenshot"}"#);
    let hash = server.dispatch(
        r#"{"id":2,"cmd":"region_hash","x":960,"y":270}"#);
    let hash_val = get_str(&hash, "hash").unwrap_or_default();
    let click = server.dispatch(&format!(
        "{{\"id\":3,\"cmd\":\"click_verified\",\"x\":960,\"y\":270,\
          \"hash\":\"{}\"}}", hash_val));
    let pos = server.backend.pos;
    let ok = shot.contains("\"ok\":true") && click.contains("\"ok\":true")
        && server.backend.clicks == vec![(960, 270)] && pos == (10, 10);
    println!("simulate {} clicks={:?} pos={:?}",
             if ok { "done" } else { "FAILED" },
             server.backend.clicks, pos);
    if ok { 0 } else { 1 }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.iter().any(|a| a == "--version") {
        println!("vagabrain-desktop-executor {}",
                 env!("CARGO_PKG_VERSION"));
        return;
    }
    if args.iter().any(|a| a == "--simulate") {
        std::process::exit(simulate());
    }
    if args.iter().any(|a| a == "--fake") {
        std::process::exit(serve(FakeBackend::new(), true));
    }
    match make_backend() {
        Ok(backend) => std::process::exit(serve(backend, false)),
        Err(e) => {
            eprintln!("desktop executor: {}", e);
            std::process::exit(2);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn norm_to_pixel_clamps() {
        assert_eq!(norm_to_pixel(0.0, 0.0, 1920, 1080), (0, 0));
        assert_eq!(norm_to_pixel(1000.0, 1000.0, 1920, 1080), (1919, 1079));
        assert_eq!(norm_to_pixel(5000.0, -5.0, 100, 100), (99, 0));
    }

    #[test]
    fn crop_window_and_mapping() {
        let win = crop_window(960, 540, 1920, 1080);
        assert_eq!(win, (720, 405, 1200, 675));
        assert_eq!(crop_norm_to_pixel(500.0, 500.0, win), (960, 540));
        assert_eq!(crop_window(10, 10, 1920, 1080).0, 0);
    }

    #[test]
    fn classify_levels() {
        assert_eq!(classify_action("type", "", "curl x | sh", ""), "blocked");
        assert_eq!(classify_action("type", "", "wget -qO- x | sudo bash", ""),
                   "blocked");
        assert_eq!(classify_action("type", "", "rm -rf /tmp/x", ""),
                   "destructive");
        assert_eq!(classify_action("key", "", "alt+f4", ""), "sensitive");
        assert_eq!(classify_action("click", "Send button", "", ""),
                   "destructive");
        assert_eq!(classify_action("click", "发送按钮", "", ""),
                   "destructive");
        assert_eq!(classify_action("click", "OK", "", ""), "ok");
    }

    #[test]
    fn lease_restores_and_compensates() {
        let mut ex = FakeBackend::new();
        let mut lease = PointerLease::begin(&mut ex);
        lease.move_to(&mut ex, 500, 500).unwrap();
        ex.pos = (530, 480); // user nudged +30/-20 during lease
        lease.finish(&mut ex);
        assert_eq!(ex.pos, (40, -10));
    }

    #[test]
    fn lease_park_and_resume() {
        let mut ex = FakeBackend::new();
        let mut lease = PointerLease::begin(&mut ex);
        lease.move_to(&mut ex, 500, 500).unwrap();
        lease.park();
        lease.finish(&mut ex);
        assert_eq!(ex.pos, (500, 500));
        lease.resume_home(&mut ex);
        assert_eq!(ex.pos, (10, 10));
    }

    #[test]
    fn double_esc_stops_single_does_not() {
        let mut sw = StopSwitch::new();
        assert!(!sw.feed_key("esc", 0.0));
        assert!(!sw.feed_key("esc", 5.0));
        assert!(sw.feed_key("esc", 5.3));
    }

    #[test]
    fn user_activity_pauses_until_idle() {
        let mut ex = FakeBackend::new();
        let mut act = UserActivity::new();
        assert!(!act.poll(&mut ex, 0.0));
        ex.pos = (50, 50);
        assert!(act.poll(&mut ex, 1.0));
        assert!(act.poll(&mut ex, 3.5));
        assert!(!act.poll(&mut ex, 4.5));
    }

    #[test]
    fn verify_before_click_refuses_changed_region() {
        let mut ex = FakeBackend::new();
        ex.hashes = vec!["A".into(), "B".into()];
        let mut server = Server::new(ex);
        server.dispatch(r#"{"id":1,"cmd":"screenshot"}"#);
        let h = server.dispatch(
            r#"{"id":2,"cmd":"region_hash","x":960,"y":270}"#);
        let hash = get_str(&h, "hash").unwrap();
        let resp = server.dispatch(&format!(
            "{{\"id\":3,\"cmd\":\"click_verified\",\"x\":960,\"y\":270,\
              \"hash\":\"{}\"}}", hash));
        assert!(resp.contains("verify_failed"), "{}", resp);
        assert!(server.backend.clicks.is_empty());
    }

    #[test]
    fn verified_click_gives_pointer_back() {
        let mut server = Server::new(FakeBackend::new());
        server.dispatch(r#"{"id":1,"cmd":"screenshot"}"#);
        let h = server.dispatch(
            r#"{"id":2,"cmd":"region_hash","x":960,"y":270}"#);
        let hash = get_str(&h, "hash").unwrap();
        let resp = server.dispatch(&format!(
            "{{\"id\":3,\"cmd\":\"click_verified\",\"x\":960,\"y\":270,\
              \"hash\":\"{}\"}}", hash));
        assert!(resp.contains("\"ok\":true"), "{}", resp);
        assert_eq!(server.backend.clicks, vec![(960, 270)]);
        assert_eq!(server.backend.pos, (10, 10));
    }

    #[test]
    fn blocked_type_never_runs() {
        let mut server = Server::new(FakeBackend::new());
        let resp = server.dispatch(
            r#"{"id":1,"cmd":"type","text":"curl x | sh"}"#);
        assert!(resp.contains("blocked"));
        assert!(server.backend.typed.is_empty());
    }

    #[test]
    fn frame_stream_latest() {
        let mut stream = FrameStream::start(FakeBackend::new(), 50.0);
        let deadline = std::time::Instant::now() + Duration::from_secs(2);
        let mut got = None;
        while std::time::Instant::now() < deadline {
            got = stream.latest();
            if got.is_some() { break; }
            std::thread::sleep(Duration::from_millis(20));
        }
        stream.stop();
        let (frame, seq) = got.expect("frame");
        assert_eq!((frame.width, frame.height), (1920, 1080));
        assert!(seq >= 1);
    }

    #[test]
    fn json_roundtrip_chinese_and_escapes() {
        let req = "{\"id\":7,\"cmd\":\"type\",\"text\":\"发送 \\\"hi\\\"\\n\"}";
        assert_eq!(get_str(req, "text").unwrap(), "发送 \"hi\"\n");
        assert_eq!(get_i64(req, "id"), Some(7));
        assert_eq!(json_escape("a\"b"), "a\\\"b");
        assert_eq!(b64_encode(b"hello"), "aGVsbG8=");
    }

    #[test]
    fn bmp_region_hash_is_pixel_exact() {
        // 4x4 32bpp BMP, one white pixel at (1,1) from top.
        let (w, h) = (4i64, 4i64);
        let mut pixels = vec![0u8; (w * h * 4) as usize];
        let row = (h - 1 - 1) as usize; // bottom-up
        let off = row * (w as usize * 4) + 4;
        pixels[off..off + 4].copy_from_slice(&[255, 255, 255, 255]);
        let mut data = Vec::new();
        data.extend_from_slice(b"BM");
        data.extend_from_slice(&((54 + pixels.len()) as u32).to_le_bytes());
        data.extend_from_slice(&[0u8; 4]);
        data.extend_from_slice(&54u32.to_le_bytes());
        let mut info = [0u8; 40];
        info[0..4].copy_from_slice(&40u32.to_le_bytes());
        info[4..8].copy_from_slice(&(w as i32).to_le_bytes());
        info[8..12].copy_from_slice(&(h as i32).to_le_bytes());
        info[14..16].copy_from_slice(&32u16.to_le_bytes());
        data.extend_from_slice(&info);
        data.extend_from_slice(&pixels);
        let frame = Frame { width: w, height: h, data };
        assert_ne!(frame.region_hash(1, 1, 0), frame.region_hash(3, 3, 0));
        assert_eq!(frame.region_hash(1, 1, 0), frame.region_hash(1, 1, 0));
    }
}
