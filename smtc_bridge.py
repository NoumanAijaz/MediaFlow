"""
Windows System Media Transport Controls (SMTC) bridge for MediaFlow.

Registers the app as a first-class Windows media session so that keyboard /
headset media keys (play-pause, next, previous, stop) and the Windows media
overlay control whichever MediaFlow player is active — without stealing keys
from other apps (Windows routes the key to the most-recently-active session).

The heavy lifting lives in a small Rust `cdylib` (`mediaflow_smtc.dll`) that owns
the WinRT SMTC object and queues button events. This module:

  * locates and loads the DLL (PyInstaller bundle, project root, or cargo target),
  * attaches the session to a top-level window's HWND,
  * tracks registered players (audio + video) and picks the active one,
  * publishes playback state, timeline position, and track metadata,
  * polls queued button events on the Qt main thread and dispatches them to the
    active player's controller.

If the DLL is missing or fails to load, every method degrades to a safe no-op so
the rest of the app is unaffected.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
from typing import Any, Callable, Dict, List, Optional

try:
    from PyQt6.QtCore import QObject
except Exception:  # pragma: no cover - PyQt6 always present in the app/test venv
    class QObject:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            pass

logger = logging.getLogger("mediaflow.smtc")

# Event codes returned by mf_smtc_poll_event() — must match the Rust crate.
EV_NONE = 0
EV_PLAY = 1
EV_PAUSE = 2
EV_STOP = 3
EV_NEXT = 4
EV_PREV = 5
EV_SEEK = 6

# Playback state codes for mf_smtc_set_state().
STATE_STOPPED = 0
STATE_PAUSED = 1
STATE_PLAYING = 2

# Media type codes for mf_smtc_set_metadata().
TYPE_MUSIC = 0
TYPE_VIDEO = 1


def find_smtc_dll() -> Optional[str]:
    """Locate mediaflow_smtc.dll, mirroring rust_bridge's discovery order."""
    dll_name = "mediaflow_smtc.dll" if sys.platform == "win32" else None
    if not dll_name:
        return None

    candidates: List[str] = []

    # 1. PyInstaller bundled location (onefile extracts to _MEIPASS).
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, dll_name))

    app_dir = os.path.dirname(os.path.abspath(__file__))

    # 2. Same directory as the script / executable.
    candidates.append(os.path.join(app_dir, dll_name))

    # 3. Cargo release target directory (development).
    candidates.append(os.path.join(app_dir, "mediaflow-smtc", "target", "release", dll_name))

    # 4. Cargo debug target directory (development).
    candidates.append(os.path.join(app_dir, "mediaflow-smtc", "target", "debug", dll_name))

    for path in candidates:
        if path and os.path.isfile(path):
            logger.info("Found SMTC bridge DLL: %s", path)
            return path

    logger.info("SMTC bridge DLL not found; media-key support disabled.")
    return None


class _SmtcNative:
    """Thin ctypes wrapper around the mediaflow_smtc.dll C ABI."""

    def __init__(self, dll_path: str):
        self._lib = ctypes.CDLL(dll_path)

        self._lib.mf_smtc_init.argtypes = [ctypes.c_ssize_t]
        self._lib.mf_smtc_init.restype = ctypes.c_int32

        # set_metadata(media_type, title, artist, album, subtitle, duration_ms, can_next, can_prev)
        self._lib.mf_smtc_set_metadata.argtypes = [
            ctypes.c_int32,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_int64,
            ctypes.c_int32,
            ctypes.c_int32,
        ]
        self._lib.mf_smtc_set_metadata.restype = ctypes.c_int32

        # set_state(state_code, position_ms)
        self._lib.mf_smtc_set_state.argtypes = [ctypes.c_int32, ctypes.c_int64]
        self._lib.mf_smtc_set_state.restype = ctypes.c_int32

        self._lib.mf_smtc_poll_event.argtypes = []
        self._lib.mf_smtc_poll_event.restype = ctypes.c_int32

        self._lib.mf_smtc_poll_position_ms.argtypes = []
        self._lib.mf_smtc_poll_position_ms.restype = ctypes.c_int64

        self._lib.mf_smtc_shutdown.argtypes = []
        self._lib.mf_smtc_shutdown.restype = ctypes.c_int32

    def init(self, hwnd: int) -> int:
        return int(self._lib.mf_smtc_init(ctypes.c_ssize_t(hwnd)))

    def set_metadata(
        self,
        media_type: int,
        title: str,
        artist: str,
        album: str,
        subtitle: str,
        duration_ms: int,
        can_next: bool,
        can_prev: bool,
    ) -> int:
        return int(self._lib.mf_smtc_set_metadata(
            media_type, title or "", artist or "", album or "", subtitle or "",
            int(duration_ms), 1 if can_next else 0, 1 if can_prev else 0,
        ))

    def set_state(self, state_code: int, position_ms: int) -> int:
        return int(self._lib.mf_smtc_set_state(state_code, int(position_ms)))

    def poll_event(self) -> int:
        return int(self._lib.mf_smtc_poll_event())

    def poll_position_ms(self) -> int:
        return int(self._lib.mf_smtc_poll_position_ms())

    def shutdown(self) -> int:
        return int(self._lib.mf_smtc_shutdown())


class _PlayerEntry:
    """Bookkeeping for one registered player + its controller."""

    __slots__ = ("player", "controller", "media_type", "last_active", "has_source")

    def __init__(self, player: Any, controller: Any, media_type: int):
        self.player = player
        self.controller = controller
        self.media_type = media_type
        self.last_active = 0.0
        self.has_source = False


class SmtcBridge(QObject):
    """Owns the SMTC session and routes media-key events to the active player."""

    def __init__(self, native: Optional[_SmtcNative] = None):
        super().__init__()
        # Allow dependency injection for tests; otherwise discover + load the DLL.
        if native is not None:
            self._native = native
        else:
            dll_path = find_smtc_dll()
            try:
                self._native = _SmtcNative(dll_path) if dll_path else None
            except Exception as exc:  # unloadable/incompatible DLL -> degrade to no-op
                logger.warning("SMTC bridge DLL failed to load (%s); media keys disabled.", exc)
                self._native = None

        self._available = self._native is not None
        self._attached = False
        self._entries: List[_PlayerEntry] = []
        self._active: Optional[_PlayerEntry] = None
        self._last_meta_key: Optional[tuple] = None
        self._last_state_code: Optional[int] = None

        # Timers live on the Qt main thread; created lazily in attach().
        self._event_timer = None
        self._timeline_timer = None

    @property
    def available(self) -> bool:
        return self._available and self._attached

    # ── Lifecycle ────────────────────────────────────────────────────────

    def attach_window(self, window) -> bool:
        """Bind the SMTC session to a top-level window. Call after show()."""
        if not self._available or self._attached:
            return False
        try:
            hwnd = int(window.winId())
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("SMTC attach failed (winId): %s", exc)
            return False

        rc = self._native.init(hwnd)
        if rc != 0:
            logger.warning("SMTC init returned %s; media keys disabled.", rc)
            self._available = False
            return False

        self._attached = True
        self._start_timers()
        self._last_meta_key = None
        self._last_state_code = None
        self._refresh_active()
        logger.info("SMTC session attached to window HWND=%s", hwnd)
        return True

    def _start_timers(self):
        try:
            from PyQt6.QtCore import QTimer, QCoreApplication
        except Exception:  # pragma: no cover - headless / test environments
            return
        if QCoreApplication.instance() is None:
            # Timers require a running application instance; skip in that case.
            return

        # Poll for button events frequently so keys feel instant.
        self._event_timer = QTimer(self)
        self._event_timer.setInterval(100)
        self._event_timer.timeout.connect(self._poll_events)
        self._event_timer.start()

        # Refresh the timeline position about once a second while playing.
        self._timeline_timer = QTimer(self)
        self._timeline_timer.setInterval(1000)
        self._timeline_timer.timeout.connect(self._push_timeline)
        self._timeline_timer.start()

    def shutdown(self):
        """Detach the session and stop timers. Safe to call multiple times."""
        if self._event_timer is not None:
            try:
                self._event_timer.stop()
            except Exception:
                pass
            self._event_timer = None
        if self._timeline_timer is not None:
            try:
                self._timeline_timer.stop()
            except Exception:
                pass
            self._timeline_timer = None

        if self._native is not None and self._attached:
            try:
                self._native.shutdown()
            except Exception as exc:  # pragma: no cover - defensive
                logger.debug("SMTC shutdown error: %s", exc)
        self._attached = False
        self._entries.clear()
        self._active = None
        self._last_meta_key = None
        self._last_state_code = None

    # ── Player registration ─────────────────────────────────────────────

    def register_player(self, player, controller, media_type: str = "music") -> None:
        """Register a QMediaPlayer + its controller for media-key control."""
        if not self._available:
            return
        # Avoid double-registration of the same player object.
        for entry in self._entries:
            if entry.player is player:
                return

        type_code = TYPE_VIDEO if media_type == "video" else TYPE_MUSIC
        entry = _PlayerEntry(player, controller, type_code)
        self._entries.append(entry)

        try:
            player.playbackStateChanged.connect(lambda *_: self._on_player_changed(entry))
            player.sourceChanged.connect(lambda *_: self._on_source_changed(entry))
            player.mediaStatusChanged.connect(lambda *_: self._on_player_changed(entry))
            player.destroyed.connect(lambda *_: self._unregister(entry))
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("SMTC signal connect failed: %s", exc)

        self._refresh_active()

    def _unregister(self, entry: _PlayerEntry):
        if entry in self._entries:
            self._entries.remove(entry)
        if self._active is entry:
            self._active = None
            self._last_meta_key = None
            self._last_state_code = None
            self._refresh_active()

    # ── Active-player selection ──────────────────────────────────────────

    def _player_state_code(self, player) -> int:
        try:
            from PyQt6.QtMultimedia import QMediaPlayer
            state = player.playbackState()
            if state == QMediaPlayer.PlaybackState.PlayingState:
                return STATE_PLAYING
            if state == QMediaPlayer.PlaybackState.PausedState:
                return STATE_PAUSED
        except Exception:
            pass
        return STATE_STOPPED

    def _has_source(self, player) -> bool:
        try:
            src = player.source()
            return bool(src and (src.scheme() == "file" or src.toString()))
        except Exception:
            return False

    def _on_player_changed(self, entry: _PlayerEntry):
        entry.last_active = time.monotonic()
        self._refresh_active()

    def _on_source_changed(self, entry: _PlayerEntry):
        entry.has_source = self._has_source(entry.player)
        if entry.has_source:
            entry.last_active = time.monotonic()
        self._refresh_active()

    def _select_active(self) -> Optional[_PlayerEntry]:
        """Most recent Playing, else most recent Paused with a source, else Stopped."""
        candidates = [e for e in self._entries if self._has_source(e.player)]
        if not candidates:
            return None

        playing = [e for e in candidates if self._player_state_code(e.player) == STATE_PLAYING]
        if playing:
            return max(playing, key=lambda e: e.last_active)

        paused = [e for e in candidates if self._player_state_code(e.player) == STATE_PAUSED]
        if paused:
            return max(paused, key=lambda e: e.last_active)

        # Fall back to the most recently active entry that has a source.
        return max(candidates, key=lambda e: e.last_active)

    def _refresh_active(self):
        new_active = self._select_active()
        if new_active is not self._active:
            self._active = new_active
            self._last_meta_key = None  # force metadata re-push on switch
            self._last_state_code = None  # force state/position re-push on switch
        self._push_metadata()
        self._push_state_from_player()

    # ── Publishing state + metadata ──────────────────────────────────────

    def _current_filepath(self, entry: _PlayerEntry) -> str:
        controller = entry.controller
        fp = getattr(controller, "filepath", None) or getattr(controller, "current_filepath", "")
        if not fp:
            try:
                src = entry.player.source()
                fp = src.toLocalFile() if src else ""
            except Exception:
                fp = ""
        return fp or ""

    def _push_metadata(self):
        if not self._available or not self._attached:
            return
        entry = self._active
        if entry is None:
            return

        filepath = self._current_filepath(entry)
        title, artist, album, subtitle, duration_ms = self._resolve_metadata(entry, filepath)

        meta_key = (entry.media_type, filepath, title, artist, album, subtitle, duration_ms)
        if meta_key == self._last_meta_key:
            return
        self._last_meta_key = meta_key

        can_next, can_prev = self._transport_availability(entry)
        rc = self._native.set_metadata(
            entry.media_type, title, artist, album, subtitle, duration_ms, can_next, can_prev,
        )
        # mf_smtc_set_metadata resets native timeline position to 0; invalidate
        # cached state so _push_state_from_player() restores the current position.
        self._last_state_code = None
        if rc != 0:
            logger.debug("SMTC set_metadata returned %s", rc)

    def _resolve_metadata(self, entry: _PlayerEntry, filepath: str):
        """Return (title, artist, album, subtitle, duration_ms) for the active track."""
        # Prefer the player's live duration when known.
        try:
            dur = int(entry.player.duration())
        except Exception:
            dur = 0

        if entry.media_type == TYPE_VIDEO:
            if filepath:
                norm_fp = filepath.replace("\\", "/")
                base = os.path.splitext(os.path.basename(norm_fp))[0] or "Video"
                folder = os.path.basename(os.path.dirname(norm_fp))
            else:
                base, folder = "Video", ""
            return base, "", "", folder or "MediaFlow", dur if dur > 0 else 0

        # Audio: reuse MediaFlow's metadata helpers without re-executing __main__.
        try:
            loader = None
            for mod_name in ("mediaflow", "__main__"):
                mod = sys.modules.get(mod_name)
                candidate = getattr(mod, "_load_track_metadata", None) if mod is not None else None
                if callable(candidate):
                    loader = candidate
                    break
            if loader is None:
                from mediaflow import _load_track_metadata as loader
            meta = loader(filepath) if filepath else {}
        except Exception:
            meta = {}

        title = meta.get("title") or (os.path.splitext(os.path.basename(filepath))[0] if filepath else "Unknown Track")
        artist = meta.get("artist") or "Unknown Artist"
        album = meta.get("album") or ""
        # Qt reports -1 while the duration is unknown; prefer the tag value then.
        duration_ms = dur if dur > 0 else int(meta.get("duration_ms", 0) or 0)
        return title, artist, album, "", duration_ms

    def _transport_availability(self, entry: _PlayerEntry):
        """Whether next/previous make sense for this controller."""
        controller = entry.controller
        has_next = any(callable(getattr(controller, name, None))
                       for name in ("play_next", "play_next_file"))
        has_prev = any(callable(getattr(controller, name, None))
                       for name in ("play_prev", "play_previous_file"))
        return has_next, has_prev

    def _state_code_for_player(self, entry: Optional[_PlayerEntry]) -> int:
        if entry is None:
            return STATE_STOPPED
        return self._player_state_code(entry.player)

    def _push_state_from_player(self):
        if not self._available or not self._attached:
            return
        state_code = self._state_code_for_player(self._active)
        position = 0
        if self._active is not None and state_code != STATE_STOPPED:
            try:
                position = int(self._active.player.position())
            except Exception:
                position = 0

        # Only push when the state actually changed (timeline handled separately).
        if state_code == self._last_state_code:
            return
        self._last_state_code = state_code
        rc = self._native.set_state(state_code, position)
        if rc != 0:
            logger.debug("SMTC set_state returned %s", rc)

    def _push_timeline(self):
        """Periodic timeline refresh while playing (called by the 1s timer)."""
        if not self._available or not self._attached or self._active is None:
            return
        state_code = self._player_state_code(self._active.player)
        if state_code != STATE_PLAYING:
            return
        try:
            position = int(self._active.player.position())
        except Exception:
            return
        self._native.set_state(state_code, position)

    # ── Event polling + dispatch ─────────────────────────────────────────

    def _poll_events(self):
        if not self._available or not self._attached:
            return
        # Drain the queue (bounded) so a burst of keys doesn't stall the UI.
        for _ in range(32):
            event = self._native.poll_event()
            if event == EV_NONE:
                break
            self._dispatch(event)

    def _dispatch(self, event: int):
        entry = self._active
        if entry is None:
            return
        controller = entry.controller
        player = entry.player

        try:
            if event == EV_PLAY:
                if self._player_state_code(player) != STATE_PLAYING:
                    self._invoke(controller, ("play", "_toggle_playback", "play_pause"))
            elif event == EV_PAUSE:
                if self._player_state_code(player) == STATE_PLAYING:
                    self._invoke(controller, ("pause", "_toggle_playback", "play_pause"))
            elif event == EV_STOP:
                self._invoke_stop(player, controller)
            elif event == EV_NEXT:
                self._invoke(controller, ("play_next", "play_next_file"))
            elif event == EV_PREV:
                self._invoke(controller, ("play_prev", "play_previous_file"))
            elif event == EV_SEEK:
                position = self._native.poll_position_ms()
                try:
                    player.setPosition(int(position))
                except Exception as exc:  # pragma: no cover - defensive
                    logger.debug("SMTC seek failed: %s", exc)
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("SMTC dispatch error (event=%s): %s", event, exc)

        # State likely changed after the action; refresh published state.
        self._last_state_code = None
        self._refresh_active()

    def _invoke(self, controller, method_names: tuple) -> bool:
        for name in method_names:
            fn = getattr(controller, name, None)
            if callable(fn):
                try:
                    fn()
                    return True
                except Exception as exc:  # pragma: no cover - defensive
                    logger.debug("SMTC controller.%s() failed: %s", name, exc)
        return False

    def _invoke_stop(self, player, controller):
        stop_fn = getattr(controller, "stop", None)
        if callable(stop_fn):
            try:
                stop_fn()
                return
            except Exception:
                pass
        try:
            player.stop()
        except Exception:
            pass


# ── Module-level singleton ───────────────────────────────────────────────

_bridge: Optional[SmtcBridge] = None


def get_smtc_bridge() -> SmtcBridge:
    """Return the process-wide SMTC bridge, creating it on first use."""
    global _bridge
    if _bridge is None:
        _bridge = SmtcBridge()
    return _bridge


def init_smtc_bridge(app) -> SmtcBridge:
    """Create (or reuse) the bridge and wire shutdown to app.aboutToQuit."""
    bridge = get_smtc_bridge()
    try:
        app.aboutToQuit.connect(bridge.shutdown)
    except Exception:  # pragma: no cover - defensive
        pass
    return bridge
