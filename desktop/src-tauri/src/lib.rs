//! QuietFlow's native shell.
//!
//! # Why this exists, and why it is not a rewrite
//!
//! The dictation pipeline -- audio capture, Silero VAD, Whisper, three LLM
//! providers, terminal-aware text insertion -- is ~7,800 lines of mature Python
//! that works. Rewriting it in Rust would buy 2-10 ms per dictation, because the
//! second-scale costs are Whisper inference and network round trips, not the
//! interpreter. So we do not rewrite it.
//!
//! What Rust is genuinely better at here is the *window*: a frameless,
//! per-pixel-alpha, always-on-top, click-through overlay that never steals focus.
//! Tkinter can only fake that with chroma-keying and hand-written ctypes calls.
//!
//! # Architecture
//!
//! Python stays the main process. It owns the hotkeys, the microphone, and the
//! pipeline, and it spawns this binary as a child, writing one JSON object per
//! line to our stdin:
//!
//! ```text
//!   {"state":"recording","label":"Listening","seconds":1.4}
//!   {"state":"processing","label":"Transcribing"}
//!   {"state":"done","label":"Inserted","detail":"1.1s"}
//!   {"state":"hidden"}
//! ```
//!
//! Each line becomes a Tauri event the web layer renders. Nothing in the Python
//! app has to change beyond "also write these lines", so the working app keeps
//! working while the UI moves over one surface at a time.

use std::io::BufRead;
use tauri::{Emitter, Manager};

/// Validate a message without narrowing it.
///
/// This deliberately does NOT deserialize into a fixed struct. serde drops fields
/// it does not know about, so a typed struct here would silently swallow every new
/// field the engine starts sending (`level`, `position`, `levelOnly`...) and the
/// web layer would never see them — the exact opposite of the "upgrade the two
/// sides independently" property this protocol is supposed to have. We check the
/// one field we actually depend on and forward the object untouched.
fn validate(value: &serde_json::Value) -> Result<(), &'static str> {
    match value.get("state") {
        Some(serde_json::Value::String(_)) => Ok(()),
        Some(_) => Err("`state` must be a string"),
        None => Err("missing `state`"),
    }
}

/// Where the pill should sit, in the coordinate space of the monitor the user is
/// actually on. Computed in Rust so multi-monitor placement is correct by
/// construction rather than by asking Tk for a primary-screen-only size.
fn place_pill(window: &tauri::WebviewWindow, position: &str) -> tauri::Result<()> {
    let monitor = match window.current_monitor()? {
        Some(m) => m,
        None => match window.primary_monitor()? {
            Some(m) => m,
            None => return Ok(()),
        },
    };
    let mpos = monitor.position();
    let msize = monitor.size();
    let wsize = window.outer_size()?;

    let margin: i32 = 24;
    let x = if position.contains("left") {
        mpos.x + margin
    } else if position.contains("right") {
        mpos.x + msize.width as i32 - wsize.width as i32 - margin
    } else {
        mpos.x + (msize.width as i32 - wsize.width as i32) / 2
    };
    let y = if position.contains("top") {
        mpos.y + margin + 36
    } else if position == "center" {
        mpos.y + (msize.height as i32 - wsize.height as i32) / 2
    } else {
        // Bottom. 96px clears a standard taskbar with room to spare; the exact
        // work area is not exposed cross-platform, so we keep a margin.
        mpos.y + msize.height as i32 - wsize.height as i32 - 96
    };
    window.set_position(tauri::PhysicalPosition::new(x, y))
}

#[tauri::command]
fn move_pill(window: tauri::WebviewWindow, position: String) -> Result<(), String> {
    place_pill(&window, &position).map_err(|e| e.to_string())
}

/// Let the pill be clicked through, so it never intercepts a click meant for the
/// app underneath. This is the whole reason the overlay can sit over a text field
/// the user is dictating into.
#[tauri::command]
fn set_click_through(window: tauri::WebviewWindow, enabled: bool) -> Result<(), String> {
    window
        .set_ignore_cursor_events(enabled)
        .map_err(|e| e.to_string())
}

/// Resize the window to the measured content, then re-place it.
///
/// The Tk pill measured its own text and grew to fit. A fixed-width window here
/// would clip anything longer than the default -- and the longest strings are the
/// error messages, exactly the ones the user most needs to read.
#[tauri::command]
fn resize_pill(
    window: tauri::WebviewWindow,
    width: f64,
    height: f64,
    position: String,
) -> Result<(), String> {
    let w = width.clamp(120.0, 900.0).ceil() as u32;
    let h = height.clamp(40.0, 200.0).ceil() as u32;
    window
        .set_size(tauri::LogicalSize::new(w, h))
        .map_err(|e| e.to_string())?;
    place_pill(&window, &position).map_err(|e| e.to_string())
}

#[tauri::command]
fn show_pill(window: tauri::WebviewWindow) -> Result<(), String> {
    window.show().map_err(|e| e.to_string())
}

#[tauri::command]
fn hide_pill(window: tauri::WebviewWindow) -> Result<(), String> {
    window.hide().map_err(|e| e.to_string())
}

/// Read newline-delimited JSON from stdin and republish each line as an event.
///
/// A malformed line is skipped rather than fatal: the engine and the shell are
/// separate processes that can be upgraded independently, so an unrecognised
/// message must never take the UI down. EOF means the parent went away, and we
/// exit with it rather than leaving an orphan overlay pinned on screen.
fn pump_stdin(app: tauri::AppHandle) {
    std::thread::spawn(move || {
        let stdin = std::io::stdin();
        for line in stdin.lock().lines() {
            let line = match line {
                Ok(l) => l,
                Err(_) => break,
            };
            let line = line.trim();
            if line.is_empty() {
                continue;
            }
            match serde_json::from_str::<serde_json::Value>(line) {
                Ok(msg) => match validate(&msg) {
                    Ok(()) => {
                        let _ = app.emit("qf://state", msg);
                    }
                    Err(why) => eprintln!("[shell] ignoring message: {why}"),
                },
                Err(e) => eprintln!("[shell] ignoring unparseable line: {e}"),
            }
        }
        // Parent closed our stdin: shut down instead of orphaning the overlay.
        app.exit(0);
    });
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .invoke_handler(tauri::generate_handler![
            move_pill,
            resize_pill,
            set_click_through,
            show_pill,
            hide_pill
        ])
        .setup(|app| {
            if let Some(window) = app.get_webview_window("pill") {
                // Click-through by default; the web layer turns it off for any
                // surface that needs to be interactive.
                let _ = window.set_ignore_cursor_events(true);
                let _ = place_pill(&window, "bottom-center");
            }
            pump_stdin(app.handle().clone());
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running QuietFlow shell");
}
