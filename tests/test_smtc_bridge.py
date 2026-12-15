"""Tests for the Windows SMTC media-key bridge (smtc_bridge.py).

These run without a real DLL or Windows media session: a fake native object
records every call, and fake players/controllers exercise the active-player
selection, metadata publishing, event dispatch, and teardown paths.
"""

import itertools
import sys
import types
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smtc_bridge as sb

try:
    from PyQt6.QtMultimedia import QMediaPlayer
    _PLAYING = QMediaPlayer.PlaybackState.PlayingState
    _PAUSED = QMediaPlayer.PlaybackState.PausedState
    _STOPPED = QMediaPlayer.PlaybackState.StoppedState
except ImportError:  # pragma: no cover - PyQt6 always present in the test venv
    _PLAYING = _PAUSED = _STOPPED = 0


# ── Fakes ────────────────────────────────────────────────────────────────

class FakeSignal:
    """Minimal stand-in for a Qt signal supporting connect/emit."""

    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for slot in list(self._slots):
            slot(*args)


class FakePlayer:
    """Mimics the QMediaPlayer surface the bridge relies on."""

    def __init__(self, state=_STOPPED, source="", duration=0, position=0):
        self._state = state
        self._source = source
        self._duration = duration
        self._position = position
        self.setPositionCalls = []
        self.stopCalls = 0

        self.playbackStateChanged = FakeSignal()
        self.sourceChanged = FakeSignal()
        self.mediaStatusChanged = FakeSignal()
        self.destroyed = FakeSignal()

    def playbackState(self):
        return self._state

    def source(self):
        if not self._source:
            return None
        return SimpleNamespace(scheme=lambda: "file", toString=lambda: self._source)

    def duration(self):
        return self._duration

    def position(self):
        return self._position

    def setPosition(self, ms):
        self.setPositionCalls.append(int(ms))
        self._position = int(ms)

    def stop(self):
        self.stopCalls += 1
        self._state = _STOPPED
        self.playbackStateChanged.emit()


class FakeController:
    """Records which transport methods the bridge invokes."""

    def __init__(self, filepath="", has_next=True, has_prev=True):
        self.filepath = filepath
        self.calls = []
        if not has_next:
            self.play_next = None
        else:
            self.play_next = lambda: self.calls.append("next")
        if not has_prev:
            self.play_prev = None
        else:
            self.play_prev = lambda: self.calls.append("prev")

    def _toggle_playback(self):
        self.calls.append("toggle")

    def play_pause(self):
        self.calls.append("play_pause")

    def stop(self):
        self.calls.append("stop")


class FakeNative:
    """Records every C-ABI call the bridge makes."""

    def __init__(self, init_rc=0):
        self.init_rc = init_rc
        self.init_calls = []
        self.metadata_calls = []
        self.state_calls = []
        self.shutdown_calls = 0
        self._event_queue = []
        self._position_ms = 0

    def init(self, hwnd):
        self.init_calls.append(hwnd)
        return self.init_rc

    def set_metadata(self, media_type, title, artist, album, subtitle, duration_ms, can_next, can_prev):
        self.metadata_calls.append({
            "media_type": media_type, "title": title, "artist": artist,
            "album": album, "subtitle": subtitle, "duration_ms": duration_ms,
            "can_next": can_next, "can_prev": can_prev,
        })
        return 0

    def set_state(self, state_code, position_ms):
        self.state_calls.append((state_code, position_ms))
        return 0

    def poll_event(self):
        if self._event_queue:
            return self._event_queue.pop(0)
        return sb.EV_NONE

    def poll_position_ms(self):
        return self._position_ms

    def shutdown(self):
        self.shutdown_calls += 1
        return 0

    # Test helpers
    def queue_event(self, code, position_ms=0):
        self._event_queue.append(code)
        self._position_ms = position_ms


def make_bridge(native=None):
    native = native or FakeNative()
    bridge = sb.SmtcBridge(native=native)
    # Mark attached without a real window/timers for logic tests.
    bridge._attached = True
    return bridge, native


# ── DLL discovery ────────────────────────────────────────────────────────

def test_find_smtc_dll_returns_none_when_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(sb.sys, "platform", "win32")
    # Point __file__-derived dirs at an empty temp dir so nothing is found.
    monkeypatch.setattr(sb, "__file__", str(tmp_path / "smtc_bridge.py"))
    monkeypatch.delattr(sb.sys, "_MEIPASS", raising=False)
    assert sb.find_smtc_dll() is None


def test_find_smtc_dll_finds_bundled_copy(monkeypatch, tmp_path):
    dll = tmp_path / "mediaflow_smtc.dll"
    dll.write_bytes(b"\x00")
    monkeypatch.setattr(sb.sys, "platform", "win32")
    monkeypatch.setattr(sb.sys, "_MEIPASS", str(tmp_path), raising=False)
    assert sb.find_smtc_dll() == str(dll)


def test_broken_dll_degrades_to_noop(monkeypatch, tmp_path):
    # A DLL that is found but cannot be loaded (bad file, missing runtime deps)
    # must not crash startup — the bridge degrades to a safe no-op.
    bogus = tmp_path / "mediaflow_smtc.dll"
    bogus.write_bytes(b"not a real dll")
    monkeypatch.setattr(sb, "find_smtc_dll", lambda: str(bogus))
    bridge = sb.SmtcBridge()  # must not raise
    assert bridge._available is False
    bridge.register_player(FakePlayer(), FakeController())
    assert bridge._entries == []


# ── Attachment lifecycle ─────────────────────────────────────────────────

def test_attach_window_calls_init_with_hwnd():
    native = FakeNative()
    bridge = sb.SmtcBridge(native=native)
    window = SimpleNamespace(winId=lambda: 12345)
    assert bridge.attach_window(window) is True
    assert native.init_calls == [12345]
    assert bridge.available is True
    bridge.shutdown()


def test_attach_window_publishes_preregistered_player(monkeypatch):
    fake_mf = types.ModuleType("mediaflow")
    fake_mf._load_track_metadata = lambda fp: {
        "title": "Preloaded", "artist": "Artist", "album": "Album", "duration_ms": 120000,
    }
    monkeypatch.setitem(sys.modules, "mediaflow", fake_mf)

    native = FakeNative()
    bridge = sb.SmtcBridge(native=native)
    player = FakePlayer(state=_PLAYING, source="preloaded.mp3", duration=120000, position=4500)
    bridge.register_player(player, FakeController("preloaded.mp3"))
    assert native.metadata_calls == []
    assert native.state_calls == []

    window = SimpleNamespace(winId=lambda: 12345)
    try:
        assert bridge.attach_window(window) is True
        assert len(native.metadata_calls) == 1
        assert native.metadata_calls[0]["title"] == "Preloaded"
        assert (sb.STATE_PLAYING, 4500) in native.state_calls
    finally:
        bridge.shutdown()


def test_attach_window_failure_disables_bridge():
    native = FakeNative(init_rc=-2)
    bridge = sb.SmtcBridge(native=native)
    window = SimpleNamespace(winId=lambda: 999)
    assert bridge.attach_window(window) is False
    assert bridge.available is False


def test_register_player_is_noop_without_native(monkeypatch):
    # No DLL -> bridge has no native; registration must be a safe no-op.
    monkeypatch.setattr(sb, "find_smtc_dll", lambda: None)
    bridge = sb.SmtcBridge()
    assert bridge._available is False
    assert bridge._native is None
    bridge.register_player(FakePlayer(), FakeController())
    assert bridge._entries == []


def test_register_player_works_before_attach():
    # Players register during window construction, before attach_window().
    native = FakeNative()
    bridge = sb.SmtcBridge(native=native)
    player = FakePlayer(state=_PLAYING, source="a.mp3")
    bridge.register_player(player, FakeController("a.mp3"))
    assert len(bridge._entries) == 1


# ── Active-player selection ──────────────────────────────────────────────

def test_active_prefers_playing_over_paused():
    bridge, _native = make_bridge()
    paused_player = FakePlayer(state=_PAUSED, source="a.mp3")
    playing_player = FakePlayer(state=_PLAYING, source="b.mp3")

    bridge.register_player(paused_player, FakeController("a.mp3"))
    bridge.register_player(playing_player, FakeController("b.mp3"))

    assert bridge._active is not None
    assert bridge._active.player is playing_player


def test_active_falls_back_to_most_recent_paused(monkeypatch):
    ticks = itertools.count(10.0, 10.0)
    monkeypatch.setattr(sb.time, "monotonic", lambda: next(ticks))

    bridge, _native = make_bridge()
    p1 = FakePlayer(state=_PAUSED, source="a.mp3")
    p2 = FakePlayer(state=_PAUSED, source="b.mp3")

    bridge.register_player(p1, FakeController("a.mp3"))
    p1.playbackStateChanged.emit()  # bump activity
    bridge.register_player(p2, FakeController("b.mp3"))
    p2.playbackStateChanged.emit()

    assert bridge._active.player is p2


def test_switching_between_paused_players_pushes_new_state_and_position(monkeypatch):
    ticks = itertools.count(10.0, 10.0)
    monkeypatch.setattr(sb.time, "monotonic", lambda: next(ticks))

    fake_mf = types.ModuleType("mediaflow")
    fake_mf._load_track_metadata = lambda fp: {
        "title": Path(fp).stem, "artist": "Artist", "album": "Album", "duration_ms": 90000,
    }
    monkeypatch.setitem(sys.modules, "mediaflow", fake_mf)

    bridge, native = make_bridge()
    p1 = FakePlayer(state=_PAUSED, source="a.mp3", duration=60000, position=12000)
    p2 = FakePlayer(state=_PAUSED, source="b.mp3", duration=90000, position=34000)

    bridge.register_player(p1, FakeController("a.mp3"))
    p1.playbackStateChanged.emit()
    assert bridge._active.player is p1

    native.metadata_calls.clear()
    native.state_calls.clear()

    bridge.register_player(p2, FakeController("b.mp3"))
    p2.playbackStateChanged.emit()

    assert bridge._active.player is p2
    assert len(native.metadata_calls) == 1
    assert native.metadata_calls[0]["title"] == "b"
    assert native.state_calls == [(sb.STATE_PAUSED, 34000)]


def test_sourceless_players_are_ignored():
    bridge, _native = make_bridge()
    empty = FakePlayer(state=_PLAYING, source="")
    real = FakePlayer(state=_PAUSED, source="real.mp3")

    bridge.register_player(empty, FakeController())
    bridge.register_player(real, FakeController("real.mp3"))

    assert bridge._active.player is real


# ── Metadata publishing ──────────────────────────────────────────────────

def test_metadata_pushed_for_active_music_player(monkeypatch):
    # Stub MediaFlow's metadata helper so the test is hermetic.
    import types
    fake_mf = types.ModuleType("mediaflow")
    fake_mf._load_track_metadata = lambda fp: {
        "title": "Song", "artist": "Artist", "album": "Album", "duration_ms": 200000,
    }
    monkeypatch.setitem(sys.modules, "mediaflow", fake_mf)

    bridge, native = make_bridge()
    player = FakePlayer(state=_PLAYING, source="song.mp3", duration=180000)
    controller = FakeController("song.mp3")
    bridge.register_player(player, controller)

    assert len(native.metadata_calls) == 1
    meta = native.metadata_calls[0]
    assert meta["media_type"] == sb.TYPE_MUSIC
    assert meta["title"] == "Song"
    assert meta["artist"] == "Artist"
    assert meta["album"] == "Album"
    # Live player duration wins over the tag duration.
    assert meta["duration_ms"] == 180000
    assert meta["can_next"] is True and meta["can_prev"] is True


def test_unknown_player_duration_falls_back_to_tag(monkeypatch):
    import types
    fake_mf = types.ModuleType("mediaflow")
    fake_mf._load_track_metadata = lambda fp: {
        "title": "T", "artist": "A", "album": "B", "duration_ms": 200000,
    }
    monkeypatch.setitem(sys.modules, "mediaflow", fake_mf)

    bridge, native = make_bridge()
    # QMediaPlayer reports -1 while the duration is still unknown.
    player = FakePlayer(state=_PLAYING, source="song.mp3", duration=-1)
    bridge.register_player(player, FakeController("song.mp3"))

    meta = native.metadata_calls[0]
    assert meta["duration_ms"] == 200000  # tag fallback used; -1 must not leak through


def test_video_unknown_duration_normalized(monkeypatch):
    import types
    fake_mf = types.ModuleType("mediaflow")
    monkeypatch.setitem(sys.modules, "mediaflow", fake_mf)

    bridge, native = make_bridge()
    player = FakePlayer(state=_PLAYING, source="C:\\movies\\clip.mp4", duration=-1)
    bridge.register_player(player, FakeController("C:\\movies\\clip.mp4"), media_type="video")

    meta = native.metadata_calls[0]
    assert meta["duration_ms"] == 0  # -1 normalized before crossing the FFI boundary


def test_metadata_not_repushed_for_same_track():
    bridge, native = make_bridge()
    player = FakePlayer(state=_PLAYING, source="song.mp3", duration=1000)
    bridge.register_player(player, FakeController("song.mp3"))
    count_after_first = len(native.metadata_calls)

    # Trigger another state change on the same track — metadata should not repeat.
    player.playbackStateChanged.emit()
    assert len(native.metadata_calls) == count_after_first


def test_video_metadata_uses_filename_and_folder(monkeypatch):
    import types
    fake_mf = types.ModuleType("mediaflow")
    monkeypatch.setitem(sys.modules, "mediaflow", fake_mf)

    bridge, native = make_bridge()
    player = FakePlayer(state=_PLAYING, source="C:\\movies\\clip.mp4", duration=5000)
    controller = FakeController("C:\\movies\\clip.mp4")
    bridge.register_player(player, controller, media_type="video")

    meta = native.metadata_calls[0]
    assert meta["media_type"] == sb.TYPE_VIDEO
    assert meta["title"] == "clip"
    assert meta["subtitle"] == "movies"


def test_resolve_metadata_checks_main_before_importing_mediaflow(monkeypatch):
    monkeypatch.delitem(sys.modules, "mediaflow", raising=False)
    monkeypatch.setattr(
        sys.modules["__main__"],
        "_load_track_metadata",
        lambda fp: {"title": "MainSong", "artist": "MainArtist", "album": "MainAlbum", "duration_ms": 77000},
        raising=False,
    )

    bridge, native = make_bridge()
    player = FakePlayer(state=_PLAYING, source="main_song.mp3", duration=-1)
    bridge.register_player(player, FakeController("main_song.mp3"))

    assert "mediaflow" not in sys.modules
    assert len(native.metadata_calls) == 1
    meta = native.metadata_calls[0]
    assert meta["title"] == "MainSong"
    assert meta["artist"] == "MainArtist"
    assert meta["album"] == "MainAlbum"
    assert meta["duration_ms"] == 77000


def test_transport_availability_reflects_controller():
    bridge, native = make_bridge()
    player = FakePlayer(state=_PLAYING, source="x.mp3")
    controller = FakeController("x.mp3", has_next=False, has_prev=True)
    bridge.register_player(player, controller)

    meta = native.metadata_calls[0]
    assert meta["can_next"] is False
    assert meta["can_prev"] is True


# ── State publishing ─────────────────────────────────────────────────────

def test_state_pushed_on_registration():
    bridge, native = make_bridge()
    player = FakePlayer(state=_PLAYING, source="a.mp3", position=500)
    bridge.register_player(player, FakeController("a.mp3"))

    assert (sb.STATE_PLAYING, 500) in native.state_calls


def test_metadata_update_on_paused_player_repushes_position(monkeypatch):
    fake_mf = types.ModuleType("mediaflow")
    fake_mf._load_track_metadata = lambda fp: {
        "title": "Song", "artist": "Artist", "album": "Album", "duration_ms": 0,
    }
    monkeypatch.setitem(sys.modules, "mediaflow", fake_mf)

    bridge, native = make_bridge()
    player = FakePlayer(state=_PAUSED, source="song.mp3", duration=0, position=42000)
    bridge.register_player(player, FakeController("song.mp3"))
    assert native.state_calls[-1] == (sb.STATE_PAUSED, 42000)

    native.metadata_calls.clear()
    native.state_calls.clear()

    player._duration = 180000
    player.mediaStatusChanged.emit()

    assert len(native.metadata_calls) == 1
    assert native.metadata_calls[0]["duration_ms"] == 180000
    assert native.state_calls == [(sb.STATE_PAUSED, 42000)]


def test_timeline_refresh_only_while_playing():
    bridge, native = make_bridge()
    player = FakePlayer(state=_PLAYING, source="a.mp3", position=1000)
    bridge.register_player(player, FakeController("a.mp3"))
    native.state_calls.clear()

    bridge._push_timeline()
    assert (sb.STATE_PLAYING, 1000) in native.state_calls

    # Paused -> no timeline push.
    player._state = _PAUSED
    native.state_calls.clear()
    bridge._push_timeline()
    assert native.state_calls == []


# ── Event dispatch ───────────────────────────────────────────────────────

def test_dispatch_play_when_paused():
    bridge, native = make_bridge()
    player = FakePlayer(state=_PAUSED, source="a.mp3")
    controller = FakeController("a.mp3")
    bridge.register_player(player, controller)
    controller.calls.clear()

    native.queue_event(sb.EV_PLAY)
    bridge._poll_events()
    assert "toggle" in controller.calls or "play_pause" in controller.calls


def test_dispatch_pause_when_playing():
    bridge, native = make_bridge()
    player = FakePlayer(state=_PLAYING, source="a.mp3")
    controller = FakeController("a.mp3")
    bridge.register_player(player, controller)
    controller.calls.clear()

    native.queue_event(sb.EV_PAUSE)
    bridge._poll_events()
    assert "toggle" in controller.calls or "play_pause" in controller.calls


def test_dispatch_play_is_noop_when_already_playing():
    bridge, native = make_bridge()
    player = FakePlayer(state=_PLAYING, source="a.mp3")
    controller = FakeController("a.mp3")
    bridge.register_player(player, controller)
    controller.calls.clear()

    native.queue_event(sb.EV_PLAY)
    bridge._poll_events()
    assert controller.calls == []


def test_dispatch_pause_is_noop_when_already_paused():
    bridge, native = make_bridge()
    player = FakePlayer(state=_PAUSED, source="a.mp3")
    controller = FakeController("a.mp3")
    bridge.register_player(player, controller)
    controller.calls.clear()

    native.queue_event(sb.EV_PAUSE)
    bridge._poll_events()
    assert controller.calls == []


def test_dispatch_next_and_prev():
    bridge, native = make_bridge()
    player = FakePlayer(state=_PLAYING, source="a.mp3")
    controller = FakeController("a.mp3")
    bridge.register_player(player, controller)
    controller.calls.clear()

    native.queue_event(sb.EV_NEXT)
    native.queue_event(sb.EV_PREV)
    bridge._poll_events()
    assert "next" in controller.calls
    assert "prev" in controller.calls


def test_dispatch_seek_sets_position():
    bridge, native = make_bridge()
    player = FakePlayer(state=_PLAYING, source="a.mp3")
    bridge.register_player(player, FakeController("a.mp3"))

    native.queue_event(sb.EV_SEEK, position_ms=42000)
    bridge._poll_events()
    assert 42000 in player.setPositionCalls


def test_dispatch_stop_calls_controller_stop():
    bridge, native = make_bridge()
    player = FakePlayer(state=_PLAYING, source="a.mp3")
    controller = FakeController("a.mp3")
    bridge.register_player(player, controller)

    native.queue_event(sb.EV_STOP)
    bridge._poll_events()
    assert "stop" in controller.calls


def test_poll_drains_multiple_events():
    bridge, native = make_bridge()
    player = FakePlayer(state=_PLAYING, source="a.mp3")
    controller = FakeController("a.mp3")
    bridge.register_player(player, controller)
    controller.calls.clear()

    native.queue_event(sb.EV_NEXT)
    native.queue_event(sb.EV_NEXT)
    native.queue_event(sb.EV_PREV)
    bridge._poll_events()
    assert controller.calls.count("next") == 2
    assert controller.calls.count("prev") == 1


# ── Unregistration / teardown ────────────────────────────────────────────

def test_unregister_removes_entry_and_stops_state():
    bridge, native = make_bridge()
    player = FakePlayer(state=_PLAYING, source="a.mp3")
    bridge.register_player(player, FakeController("a.mp3"))
    assert len(bridge._entries) == 1

    entry = bridge._entries[0]
    native.state_calls.clear()
    bridge._unregister(entry)
    assert bridge._entries == []
    assert (sb.STATE_STOPPED, 0) in native.state_calls


def test_unregister_fails_over_to_remaining_active_player(monkeypatch):
    fake_mf = types.ModuleType("mediaflow")
    fake_mf._load_track_metadata = lambda fp: {
        "title": Path(fp).stem, "artist": "Artist", "album": "Album", "duration_ms": 60000,
    }
    monkeypatch.setitem(sys.modules, "mediaflow", fake_mf)

    bridge, native = make_bridge()
    p1 = FakePlayer(state=_PAUSED, source="a.mp3", duration=60000, position=1500)
    p2 = FakePlayer(state=_PLAYING, source="b.mp3", duration=90000, position=8000)
    bridge.register_player(p1, FakeController("a.mp3"))
    bridge.register_player(p2, FakeController("b.mp3"))
    assert bridge._active is not None
    assert bridge._active.player is p2

    native.metadata_calls.clear()
    native.state_calls.clear()

    entry2 = next(e for e in bridge._entries if e.player is p2)
    bridge._unregister(entry2)
    assert bridge._active is not None
    assert bridge._active.player is p1
    assert len(native.metadata_calls) == 1
    assert native.metadata_calls[0]["title"] == "a"
    assert native.state_calls == [(sb.STATE_PAUSED, 1500)]

    native.state_calls.clear()
    entry1 = bridge._entries[0]
    bridge._unregister(entry1)
    assert bridge._active is None
    assert bridge._entries == []
    assert native.state_calls == [(sb.STATE_STOPPED, 0)]


def test_shutdown_stops_timers_and_releases_native():
    bridge, native = make_bridge()
    # Simulate started timers.
    stopped = {"event": False, "timeline": False}

    class FakeTimer:
        def __init__(self, kind):
            self.kind = kind

        def stop(self):
            stopped[self.kind] = True

    bridge._event_timer = FakeTimer("event")
    bridge._timeline_timer = FakeTimer("timeline")
    bridge._attached = True

    bridge.shutdown()
    assert stopped == {"event": True, "timeline": True}
    assert native.shutdown_calls == 1
    assert bridge._attached is False


def test_shutdown_without_attach_is_safe():
    native = FakeNative()
    bridge = sb.SmtcBridge(native=native)
    # Never attached -> shutdown should not call native.shutdown or raise.
    bridge.shutdown()
    assert native.shutdown_calls == 0


# ── Singleton helpers ────────────────────────────────────────────────────

def test_get_smtc_bridge_is_singleton(monkeypatch):
    monkeypatch.setattr(sb, "_bridge", None)
    # Avoid real DLL discovery.
    monkeypatch.setattr(sb, "find_smtc_dll", lambda: None)
    b1 = sb.get_smtc_bridge()
    b2 = sb.get_smtc_bridge()
    assert b1 is b2


def test_init_smtc_bridge_connects_about_to_quit(monkeypatch):
    monkeypatched = {}

    class FakeApp:
        class aboutToQuit:
            @staticmethod
            def connect(slot):
                monkeypatched["slot"] = slot

    monkeypatch.setattr(sb, "_bridge", None)
    monkeypatch.setattr(sb, "find_smtc_dll", lambda: None)
    bridge = sb.init_smtc_bridge(FakeApp())
    assert monkeypatched.get("slot") == bridge.shutdown
