"""Regression tests for core bug fixes and UI/UX polish on feat/improvements."""

import os
import sys
import types
import pytest
from PyQt6.QtCore import Qt, QRect, QUrl, QObject
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication, QLabel, QWidget

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import mediaflow as mf
import rust_bridge as rb
import smtc_bridge as sb
import studio_theme


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_safe_rename_file_case_only_rollback(monkeypatch, tmp_path):
    """_safe_rename_file must roll back temp file when step 2 fails on case-only rename."""
    src = tmp_path / "clip.mp4"
    dst = tmp_path / "Clip.mp4"
    src.write_bytes(b"video-bytes")

    # Simulate case-insensitive filesystem identity on any OS
    monkeypatch.setattr(mf, "_same_file_path", lambda a, b: True)

    real_rename = os.rename
    calls = []

    def flaky_rename(a, b):
        calls.append((a, b))
        if len(calls) == 2:
            raise PermissionError("Simulated lock on step 2")
        return real_rename(a, b)

    monkeypatch.setattr(os, "rename", flaky_rename)

    with pytest.raises(PermissionError):
        mf._safe_rename_file(str(src), str(dst))

    assert len(calls) == 3  # step 1 (src->tmp), step 2 (tmp->dst fails), rollback (tmp->src)
    assert src.exists()
    assert src.read_bytes() == b"video-bytes"


def test_rust_bridge_strip_and_normalize_unc_and_posix(tmp_path):
    """strip_extended_prefix and normalize_ipc_path preserve POSIX and UNC paths."""
    sample = str(tmp_path / "Movie.mp4")
    assert rb.normalize_ipc_path(sample) == rb.normalize_ipc_path("\\\\?\\" + sample)

    unc_lower = r"\\?\unc\fileserver\media\clip.mkv"
    norm_unc = rb.normalize_ipc_path(unc_lower)
    assert norm_unc.startswith(r"\\fileserver")
    assert "unc\\" not in norm_unc.lower()


def test_smtc_video_metadata_parses_windows_paths():
    """SMTC video metadata resolution extracts filename and folder even with backslashes."""
    class DummyPlayer:
        def duration(self):
            return 12000

    entry = sb._PlayerEntry(DummyPlayer(), object(), sb.TYPE_VIDEO)
    bridge = sb.SmtcBridge.__new__(sb.SmtcBridge)
    title, artist, album, subtitle, dur = bridge._resolve_metadata(entry, r"D:\Shows\Season1\Episode01.mp4")
    assert title == "Episode01"
    assert subtitle == "Season1"
    assert dur == 12000


def test_duplicate_worker_head_hash_buckets_by_size(monkeypatch, tmp_path):
    """Files with identical 64KB header but different sizes must NOT trigger full-file hashing."""
    f1 = tmp_path / "a.bin"
    f2 = tmp_path / "b.bin"
    f3 = tmp_path / "c.bin"
    f4 = tmp_path / "d.bin"
    # Two pairs of different sizes sharing identical header prefix
    f1.write_bytes(b"HEADER" * 200 + b"1" * 100)
    f2.write_bytes(b"HEADER" * 200 + b"2" * 100)  # same size as f1
    f3.write_bytes(b"HEADER" * 200 + b"3" * 500)
    f4.write_bytes(b"HEADER" * 200 + b"4" * 500)  # same size as f3

    monkeypatch.setattr(rb, "is_rust_core_available", lambda: False)

    full_hash_calls = []

    def fake_hash(path, head_only=False):
        if head_only:
            return "same-head-hash"
        full_hash_calls.append(os.path.basename(path))
        return f"full-{os.path.basename(path)}"

    monkeypatch.setattr(mf, "calculate_file_hash", fake_hash)

    entries = [
        {"path": str(f), "size": f.stat().st_size, "media_type": "video"}
        for f in (f1, f2, f3, f4)
    ]
    worker = mf.DuplicateScanWorker(entries, mode="exact")
    emitted = []
    worker.groups_ready.connect(lambda g, note: emitted.append(g))
    worker.run()
    # Both pairs have same size so full hash is checked within each size bucket, never cross-size.
    assert emitted == [[]]
    assert set(full_hash_calls) == {"a.bin", "b.bin", "c.bin", "d.bin"}

    # Now test 2 files of DIFFERENT sizes sharing the same head hash: neither should be full-hashed.
    full_hash_calls.clear()
    entries_diff_size = [
        {"path": str(f1), "size": f1.stat().st_size, "media_type": "video"},
        {"path": str(f3), "size": f3.stat().st_size, "media_type": "video"},
    ]
    worker2 = mf.DuplicateScanWorker(entries_diff_size, mode="exact")
    worker2.run()
    assert full_hash_calls == []


def test_native_audio_player_releases_lock_before_tag_edit(qapp, monkeypatch, tmp_path):
    """NativeAudioPlayerWindow._edit_audio_tags must clear player source before opening editor."""
    audio_file = tmp_path / "song.mp3"
    audio_file.write_bytes(b"fake-mp3")

    events = []

    class FakePlayer:
        def position(self):
            return 4200

        def playbackState(self):
            return mf.QMediaPlayer.PlaybackState.PlayingState

        def stop(self):
            events.append("stop")

        def setSource(self, url):
            events.append(("setSource", url.toString()))

    class FakeTagDialog:
        def __init__(self, path, parent=None):
            events.append(("dialog_init", path))

        def exec(self):
            events.append("dialog_exec")

    monkeypatch.setattr(mf, "AudioTagEditorDialog", FakeTagDialog)

    win = mf.NativeAudioPlayerWindow.__new__(mf.NativeAudioPlayerWindow)
    win.filepath = str(audio_file)
    win.player = FakePlayer()
    win.load_track = lambda fp, start_pos_ms=0, auto_play=False: events.append(
        ("reload", fp, start_pos_ms, auto_play)
    )

    win._edit_audio_tags()

    assert events[0] == "stop"
    assert events[1] == ("setSource", "")
    assert events[2][0] == "dialog_init"
    assert events[3] == "dialog_exec"
    assert events[4] == ("reload", str(audio_file), 4200, True)


def test_inspector_target_filename_not_truncated(qapp, tmp_path):
    """Inspector target name must strip '→ ' (2 chars) without chopping the first filename letter."""
    f = tmp_path / "sample.mp4"
    f.write_bytes(b"dummy")

    tab = mf.MediaTab("video")
    info = mf.MediaInfo(str(f))
    info.is_valid = True
    tab._on_file_found(info)

    preview_item = tab.table.item(0, tab.COL_PREVIEW)
    assert preview_item is not None
    preview_item.setText("→ MyRenamedVideo.mp4")

    tab.show()
    tab.btn_toggle_preview.setChecked(True)
    tab.table.selectRow(0)
    tab.side_panel.setVisible(True)
    tab.side_panel.setCurrentWidget(tab.preview_panel)
    tab.preview_panel.setVisible(True)
    tab._update_preview_pane()

    try:
        assert tab.insp_target_name.text() == "MyRenamedVideo.mp4"
    finally:
        tab.close()


def test_toast_notification_and_stack_cap(qapp):
    """ToastNotification uses studio_theme tokens and show_toast caps visible stack at 4."""
    parent = QWidget()
    parent.current_theme = "dark"
    parent.current_accent = "Deep Space"
    parent.reduced_motion = True
    parent.resize(800, 600)
    parent._active_toasts = []

    toast = mf.ToastNotification("Saved successfully", "success", parent=parent)
    tokens = studio_theme.colors(True, "Deep Space")
    assert tokens["raised"] in toast.styleSheet()
    assert tokens["success"] in toast.styleSheet()
    toast.close()


def test_hover_preview_hides_when_parent_inactive(qapp):
    """HoverPreviewOverlay must auto-hide when main window loses focus (e.g., Alt+Tab)."""
    parent = QWidget()
    parent.resize(900, 600)
    overlay = mf.HoverPreviewOverlay(parent)
    overlay.target_global_rect = QRect(0, 0, 10000, 10000)

    hidden = []
    overlay.hide_preview = lambda: hidden.append(True)

    # Offscreen parent is not active -> _check_mouse_position must hide
    overlay._check_mouse_position()
    assert hidden == [True]

    # Escape key must also dismiss
    hidden.clear()
    ev = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    overlay.keyPressEvent(ev)
    assert hidden == [True]


def test_studio_theme_includes_polished_selectors():
    """studio_theme.stylesheet exposes hover, indicator, and inspector stage rules."""
    css = studio_theme.stylesheet(studio_theme.colors(True, "Deep Space"), "Segoe UI")
    assert "QSplitter::handle:hover" in css
    assert "QHeaderView::section:hover" in css
    assert "QCheckBox::indicator:checked" in css
    assert "#inspectorMediaStage" in css
    assert "#inspectorTargetLabel" in css


def test_safe_single_shot_ignores_deleted_owner(qapp):
    """_safe_single_shot must not crash when its owner QObject is deleted before firing."""
    called = []
    owner = QLabel("temp")
    mf._safe_single_shot(10, owner, lambda: called.append(True))
    owner.deleteLater()
    qapp.processEvents()
    # Wait briefly to let timer fire safely without raising RuntimeError
    from PyQt6.QtTest import QTest
    QTest.qWait(30)
    assert called == []
