//! MediaFlow Windows SMTC bridge.
//!
//! A tiny `cdylib` that owns the Windows System Media Transport Controls (SMTC)
//! session for a given top-level window, publishes playback state + metadata,
//! and forwards media-key button events back to the caller through a polled
//! queue. All WinRT calls are expected to happen on a single thread (the Qt main
//! thread); button callbacks fire on a WinRT thread and only push into a global
//! mutex-guarded queue.
//!
//! C ABI (all functions return 0 on success, negative HRESULT code on error):
//!   mf_smtc_init(hwnd) -> i32
//!   mf_smtc_set_metadata(media_type, title, artist, album, subtitle, duration_ms, can_next, can_prev) -> i32
//!   mf_smtc_set_state(state, position_ms) -> i32
//!   mf_smtc_poll_event() -> i32          // 0 = none; else one of EV_* codes
//!   mf_smtc_poll_position_ms() -> i64    // last requested seek position (ms)
//!   mf_smtc_shutdown() -> i32

use std::cell::RefCell;
use std::collections::VecDeque;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicI64, Ordering};
use std::sync::Mutex;

use windows::core::HSTRING;
use windows::Foundation::{TimeSpan, TypedEventHandler};
use windows::Media::*;
use windows::Win32::Foundation::HWND;
use windows::Win32::System::WinRT::ISystemMediaTransportControlsInterop;

// ── Event codes returned by mf_smtc_poll_event() ─────────────────────────────
pub const EV_NONE: i32 = 0;
pub const EV_PLAY: i32 = 1;
pub const EV_PAUSE: i32 = 2;
pub const EV_STOP: i32 = 3;
pub const EV_NEXT: i32 = 4;
pub const EV_PREV: i32 = 5;
pub const EV_SEEK: i32 = 6;

// ── Playback state codes for mf_smtc_set_state() ─────────────────────────────
#[allow(dead_code)]
const STATE_STOPPED: i32 = 0;
const STATE_PAUSED: i32 = 1;
const STATE_PLAYING: i32 = 2;

// Media type codes for mf_smtc_set_metadata()
#[allow(dead_code)]
const TYPE_MUSIC: i32 = 0;
const TYPE_VIDEO: i32 = 1;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct QueuedEvent {
    code: i32,
    position_ms: i64,
}

/// Global queue of button/seek events raised by WinRT on an arbitrary thread.
static EVENT_QUEUE: Mutex<VecDeque<QueuedEvent>> = Mutex::new(VecDeque::new());
/// Seek position (ms) captured when `mf_smtc_poll_event()` pops `EV_SEEK`.
static SEEK_POSITION_MS: AtomicI64 = AtomicI64::new(0);

fn push_event(code: i32, position_ms: i64) {
    if let Ok(mut q) = EVENT_QUEUE.lock() {
        // Cap the queue so a stuck consumer can't grow it without bound.
        if q.len() < 64 {
            q.push_back(QueuedEvent { code, position_ms });
        }
    }
}

struct SmtcState {
    controls: SystemMediaTransportControls,
    display_updater: SystemMediaTransportControlsDisplayUpdater,
    timeline: SystemMediaTransportControlsTimelineProperties,
    button_token: Option<i64>,
    seek_token: Option<i64>,
    duration_ms: i64,
}

/// Rolls back partial WinRT/COM setup if `init_inner` fails before committing `STATE`.
struct InitGuard {
    committed: bool,
    controls: Option<SystemMediaTransportControls>,
    enabled: bool,
    button_token: Option<i64>,
    seek_token: Option<i64>,
}

impl Drop for InitGuard {
    fn drop(&mut self) {
        if self.committed {
            return;
        }
        if let Some(controls) = self.controls.take() {
            if let Some(token) = self.seek_token {
                let _ = controls.RemovePlaybackPositionChangeRequested(token);
            }
            if let Some(token) = self.button_token {
                let _ = controls.RemoveButtonPressed(token);
            }
            if self.enabled {
                let _ = controls.SetIsEnabled(false);
            }
            // Release the COM interface pointer before CoUninitialize runs.
            drop(controls);
        }
        #[cfg(windows)]
        {
            use windows::Win32::System::Com::CoUninitialize;
            if COM_OWNED.with(|c| c.get()) {
                unsafe { CoUninitialize() };
                COM_OWNED.with(|c| c.set(false));
            }
        }
    }
}

thread_local! {
    static STATE: RefCell<Option<SmtcState>> = const { RefCell::new(None) };
    /// Whether this thread called CoInitializeEx successfully and must uninit.
    static COM_OWNED: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
}

/// Convert a null-terminated UTF-16 pointer to an owned String (lossy).
///
/// # Safety
/// `ptr` must be null or point to a valid null-terminated UTF-16 buffer.
unsafe fn wide_to_string(ptr: *const u16) -> String {
    if ptr.is_null() {
        return String::new();
    }
    // Guard against a runaway length from a bad pointer.
    let mut len = 0usize;
    while len < 4096 {
        if *ptr.add(len) == 0 {
            break;
        }
        len += 1;
    }
    let slice = std::slice::from_raw_parts(ptr, len);
    String::from_utf16_lossy(slice)
}

fn hstring_or_empty(s: &str) -> HSTRING {
    if s.is_empty() {
        HSTRING::new()
    } else {
        HSTRING::from(s)
    }
}

fn not_initialized_error() -> windows::core::Error {
    windows::core::Error::new(windows::core::HRESULT(-1), "SMTC not initialized")
}

fn apply_playback_status(status_code: i32) -> MediaPlaybackStatus {
    match status_code {
        STATE_PLAYING => MediaPlaybackStatus::Playing,
        STATE_PAUSED => MediaPlaybackStatus::Paused,
        _ => MediaPlaybackStatus::Stopped,
    }
}

fn millis_to_timespan(ms: i64) -> TimeSpan {
    let ms = ms.max(0) as u64;
    TimeSpan::from(std::time::Duration::from_millis(ms))
}

fn update_timeline(state: &mut SmtcState, position_ms: i64) -> windows::core::Result<()> {
    let duration = state.duration_ms.max(0);
    // WinRT requires StartTime <= Position <= EndTime (even when duration == 0).
    let pos = position_ms.clamp(0, duration);
    state.timeline.SetStartTime(TimeSpan::default())?;
    state.timeline.SetMinSeekTime(TimeSpan::default())?;
    state.timeline.SetEndTime(millis_to_timespan(duration))?;
    state.timeline.SetMaxSeekTime(millis_to_timespan(duration))?;
    state.timeline.SetPosition(millis_to_timespan(pos))?;
    state.controls.UpdateTimelineProperties(&state.timeline)
}

// ── C ABI entry points ───────────────────────────────────────────────────────

/// Initialize the SMTC session for the given top-level window.
///
/// # Safety
/// `hwnd` must be a valid top-level window handle belonging to this process.
#[no_mangle]
pub extern "C" fn mf_smtc_init(hwnd: isize) -> i32 {
    let result = catch_unwind(AssertUnwindSafe(|| unsafe { init_inner(hwnd) }));
    match result {
        Ok(Ok(())) => 0,
        Ok(Err(e)) => e.code().0,
        Err(_) => -1,
    }
}

unsafe fn init_inner(hwnd: isize) -> windows::core::Result<()> {
    // Tear down any previous session on this thread first.
    shutdown_inner();

    let mut guard = InitGuard {
        committed: false,
        controls: None,
        enabled: false,
        button_token: None,
        seek_token: None,
    };

    // Ensure COM is initialized for this thread (STA). Qt usually already did
    // this; tolerate an existing different-mode initialization.
    #[cfg(windows)]
    {
        use windows::Win32::System::Com::{CoInitializeEx, COINIT_APARTMENTTHREADED};
        let hr = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
        // S_OK / S_FALSE mean we may (or share) an initialization; RPC_E_CHANGED_MODE
        // means another apartment owns this thread — proceed without owning it.
        if hr.is_ok() {
            COM_OWNED.with(|c| c.set(true));
        }
    }

    let interop: ISystemMediaTransportControlsInterop = windows::core::factory::<
        SystemMediaTransportControls,
        ISystemMediaTransportControlsInterop,
    >()?;

    let controls: SystemMediaTransportControls = interop.GetForWindow(HWND(hwnd as *mut _))?;
    guard.controls = Some(controls.clone());

    controls.SetIsEnabled(true)?;
    guard.enabled = true;
    controls.SetIsPlayEnabled(true)?;
    controls.SetIsPauseEnabled(true)?;
    controls.SetIsStopEnabled(true)?;
    // Next/previous start disabled; mf_smtc_set_metadata enables them per track.
    controls.SetIsNextEnabled(false)?;
    controls.SetIsPreviousEnabled(false)?;

    let display_updater = controls.DisplayUpdater()?;
    let timeline = SystemMediaTransportControlsTimelineProperties::new()?;

    // Button-pressed handler: only pushes into the global queue (WinRT thread).
    let button_handler = TypedEventHandler::<
        SystemMediaTransportControls,
        SystemMediaTransportControlsButtonPressedEventArgs,
    >::new(|_, args| {
        if let Some(args) = args.as_ref() {
            if let Ok(button) = args.Button() {
                let code = match button {
                    SystemMediaTransportControlsButton::Play => EV_PLAY,
                    SystemMediaTransportControlsButton::Pause => EV_PAUSE,
                    SystemMediaTransportControlsButton::Stop => EV_STOP,
                    SystemMediaTransportControlsButton::Next => EV_NEXT,
                    SystemMediaTransportControlsButton::Previous => EV_PREV,
                    _ => {
                        return Ok(());
                    }
                };
                push_event(code, 0);
            }
        }
        Ok(())
    });
    let button_token = controls.ButtonPressed(&button_handler)?;
    guard.button_token = Some(button_token);

    // Seek handler: queue EV_SEEK + position atomically so WinRT never races
    // with mf_smtc_poll_position_ms() on the consumer thread.
    let seek_handler = TypedEventHandler::<
        SystemMediaTransportControls,
        PlaybackPositionChangeRequestedEventArgs,
    >::new(|_, args| {
        if let Some(args) = args.as_ref() {
            if let Ok(ts) = args.RequestedPlaybackPosition() {
                let ms = ts.Duration / 10_000; // 100ns ticks -> milliseconds
                push_event(EV_SEEK, ms);
            }
        }
        Ok(())
    });
    let seek_token = controls.PlaybackPositionChangeRequested(&seek_handler)?;
    guard.seek_token = Some(seek_token);

    STATE.with(|s| {
        *s.borrow_mut() = Some(SmtcState {
            controls,
            display_updater,
            timeline,
            button_token: Some(button_token),
            seek_token: Some(seek_token),
            duration_ms: 0,
        });
    });
    guard.committed = true;

    Ok(())
}

/// Publish metadata for the current track.
///
/// # Safety
/// All `*const u16` arguments must be null or valid null-terminated UTF-16 strings.
#[no_mangle]
pub extern "C" fn mf_smtc_set_metadata(
    media_type: i32,
    title: *const u16,
    artist: *const u16,
    album: *const u16,
    subtitle: *const u16,
    duration_ms: i64,
    can_next: i32,
    can_prev: i32,
) -> i32 {
    let result = catch_unwind(AssertUnwindSafe(|| unsafe {
        set_metadata_inner(media_type, title, artist, album, subtitle, duration_ms, can_next, can_prev)
    }));
    match result {
        Ok(Ok(())) => 0,
        Ok(Err(e)) => e.code().0,
        Err(_) => -1,
    }
}

unsafe fn set_metadata_inner(
    media_type: i32,
    title: *const u16,
    artist: *const u16,
    album: *const u16,
    subtitle: *const u16,
    duration_ms: i64,
    can_next: i32,
    can_prev: i32,
) -> windows::core::Result<()> {
    let title_s = wide_to_string(title);
    let artist_s = wide_to_string(artist);
    let album_s = wide_to_string(album);
    let subtitle_s = wide_to_string(subtitle);

    STATE.with(|s| {
        let mut borrow = s.borrow_mut();
        let state = borrow.as_mut().ok_or_else(not_initialized_error)?;

        // Wipe prior track fields so empty artist/album/subtitle values don't persist.
        state.display_updater.ClearAll()?;

        if media_type == TYPE_VIDEO {
            state.display_updater.SetType(MediaPlaybackType::Video)?;
            let props = state.display_updater.VideoProperties()?;
            props.SetTitle(&hstring_or_empty(&title_s))?;
            // Video subtitle is typically the containing folder / series info.
            if !subtitle_s.is_empty() {
                props.SetSubtitle(&hstring_or_empty(&subtitle_s))?;
            }
        } else {
            state.display_updater.SetType(MediaPlaybackType::Music)?;
            let props = state.display_updater.MusicProperties()?;
            props.SetTitle(&hstring_or_empty(&title_s))?;
            if !artist_s.is_empty() {
                props.SetArtist(&hstring_or_empty(&artist_s))?;
            }
            if !album_s.is_empty() {
                props.SetAlbumTitle(&hstring_or_empty(&album_s))?;
            }
        }

        state.duration_ms = duration_ms.max(0);
        state.controls.SetIsNextEnabled(can_next != 0)?;
        state.controls.SetIsPreviousEnabled(can_prev != 0)?;

        // Reset the timeline position to 0 for a new track.
        update_timeline(state, 0)?;
        state.display_updater.Update()
    })
}

/// Publish playback state + current position.
#[no_mangle]
pub extern "C" fn mf_smtc_set_state(state_code: i32, position_ms: i64) -> i32 {
    let result = catch_unwind(AssertUnwindSafe(|| unsafe { set_state_inner(state_code, position_ms) }));
    match result {
        Ok(Ok(())) => 0,
        Ok(Err(e)) => e.code().0,
        Err(_) => -1,
    }
}

unsafe fn set_state_inner(state_code: i32, position_ms: i64) -> windows::core::Result<()> {
    STATE.with(|s| {
        let mut borrow = s.borrow_mut();
        let state = borrow.as_mut().ok_or_else(not_initialized_error)?;
        state.controls.SetPlaybackStatus(apply_playback_status(state_code))?;
        update_timeline(state, position_ms)
    })
}

/// Pop the next queued button event. Returns 0 when the queue is empty.
#[no_mangle]
pub extern "C" fn mf_smtc_poll_event() -> i32 {
    match EVENT_QUEUE.lock() {
        Ok(mut q) => match q.pop_front() {
            Some(ev) => {
                if ev.code == EV_SEEK {
                    SEEK_POSITION_MS.store(ev.position_ms, Ordering::SeqCst);
                }
                ev.code
            }
            None => EV_NONE,
        },
        Err(_) => EV_NONE,
    }
}

/// Return the most recent requested seek position in milliseconds.
#[no_mangle]
pub extern "C" fn mf_smtc_poll_position_ms() -> i64 {
    SEEK_POSITION_MS.load(Ordering::SeqCst)
}

/// Detach and release the SMTC session for this thread.
#[no_mangle]
pub extern "C" fn mf_smtc_shutdown() -> i32 {
    let result = catch_unwind(AssertUnwindSafe(|| unsafe { shutdown_inner() }));
    match result {
        Ok(()) => 0,
        Err(_) => -1,
    }
}

unsafe fn shutdown_inner() {
    let taken = STATE.with(|s| s.borrow_mut().take());
    if let Some(state) = taken {
        // Best-effort detach; ignore errors during teardown.
        let _ = state.controls.SetIsEnabled(false);
        if let Some(token) = state.button_token {
            let _ = state.controls.RemoveButtonPressed(token);
        }
        if let Some(token) = state.seek_token {
            let _ = state.controls.RemovePlaybackPositionChangeRequested(token);
        }
        // Release WinRT/COM objects before draining events and CoUninitialize.
        drop(state);
    }

    // Drain pending events after callbacks are detached so nothing leaks into the next session.
    if let Ok(mut q) = EVENT_QUEUE.lock() {
        q.clear();
        SEEK_POSITION_MS.store(0, Ordering::SeqCst);
    } else {
        SEEK_POSITION_MS.store(0, Ordering::SeqCst);
    }

    #[cfg(windows)]
    {
        use windows::Win32::System::Com::CoUninitialize;
        if COM_OWNED.with(|c| c.get()) {
            CoUninitialize();
            COM_OWNED.with(|c| c.set(false));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    static TEST_QUEUE_LOCK: Mutex<()> = Mutex::new(());

    fn reset_event_state() {
        if let Ok(mut q) = EVENT_QUEUE.lock() {
            q.clear();
        }
        SEEK_POSITION_MS.store(0, Ordering::SeqCst);
    }

    #[test]
    fn test_apply_playback_status() {
        assert_eq!(apply_playback_status(STATE_PLAYING), MediaPlaybackStatus::Playing);
        assert_eq!(apply_playback_status(STATE_PAUSED), MediaPlaybackStatus::Paused);
        assert_eq!(apply_playback_status(STATE_STOPPED), MediaPlaybackStatus::Stopped);
        assert_eq!(apply_playback_status(-1), MediaPlaybackStatus::Stopped);
        assert_eq!(apply_playback_status(99), MediaPlaybackStatus::Stopped);
    }

    #[test]
    fn test_millis_to_timespan() {
        assert_eq!(millis_to_timespan(0), TimeSpan { Duration: 0 });
        assert_eq!(millis_to_timespan(-500), TimeSpan { Duration: 0 });
        assert_eq!(millis_to_timespan(1_500), TimeSpan { Duration: 15_000_000 });
    }

    #[test]
    fn test_wide_to_string() {
        unsafe {
            assert_eq!(wide_to_string(std::ptr::null()), "");

            let empty = [0u16];
            assert_eq!(wide_to_string(empty.as_ptr()), "");

            let mut utf16: Vec<u16> = "Hello 🎵".encode_utf16().collect();
            utf16.push(0);
            assert_eq!(wide_to_string(utf16.as_ptr()), "Hello 🎵");

            let invalid_surrogate = [b'A' as u16, 0xD800, b'Z' as u16, 0];
            assert_eq!(wide_to_string(invalid_surrogate.as_ptr()), "A\u{FFFD}Z");

            // Buffer longer than 4096 without NUL stops cleanly at 4096.
            let long_buf = [b'x' as u16; 4200];
            assert_eq!(wide_to_string(long_buf.as_ptr()).len(), 4096);
        }
    }

    #[test]
    fn test_event_queue_seek_atomicity_and_bound() {
        let _guard = TEST_QUEUE_LOCK.lock().unwrap();
        reset_event_state();

        assert_eq!(mf_smtc_poll_event(), EV_NONE);
        assert_eq!(mf_smtc_poll_position_ms(), 0);

        // Pushing EV_SEEK must not mutate SEEK_POSITION_MS before polling.
        push_event(EV_SEEK, 1_234);
        push_event(EV_PLAY, 0);
        push_event(EV_SEEK, 5_678);
        assert_eq!(mf_smtc_poll_position_ms(), 0);

        // Popping the first EV_SEEK publishes its own position even if another push happens.
        assert_eq!(mf_smtc_poll_event(), EV_SEEK);
        push_event(EV_SEEK, 9_999);
        assert_eq!(mf_smtc_poll_position_ms(), 1_234);

        // Non-seek events leave the published seek position intact.
        assert_eq!(mf_smtc_poll_event(), EV_PLAY);
        assert_eq!(mf_smtc_poll_position_ms(), 1_234);

        assert_eq!(mf_smtc_poll_event(), EV_SEEK);
        assert_eq!(mf_smtc_poll_position_ms(), 5_678);
        assert_eq!(mf_smtc_poll_event(), EV_SEEK);
        assert_eq!(mf_smtc_poll_position_ms(), 9_999);
        assert_eq!(mf_smtc_poll_event(), EV_NONE);

        // Once capacity (64) is reached, EV_SEEK drops both code and position atomically.
        reset_event_state();
        for _ in 0..64 {
            push_event(EV_NEXT, 0);
        }
        push_event(EV_SEEK, 42_000);
        push_event(EV_STOP, 0);

        for _ in 0..64 {
            assert_eq!(mf_smtc_poll_event(), EV_NEXT);
        }
        assert_eq!(mf_smtc_poll_event(), EV_NONE);
        assert_eq!(mf_smtc_poll_position_ms(), 0);

        reset_event_state();
    }
}
