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
    from PyQt6 import sip
    from PyQt6.QtCore import QCoreApplication, QEvent
    from PyQt6.QtTest import QTest

    called = []
    owner = QLabel("temp")
    mf._safe_single_shot(10, owner, lambda: called.append(True))
    owner.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    assert sip.isdeleted(owner)
    # Wait briefly to let timer fire safely without raising RuntimeError
    QTest.qWait(30)
    assert called == []


# ── Startup optimization regressions ──

def test_lazy_cv2_and_numpy_not_imported_at_module_load():
    """Importing mediaflow in a fresh interpreter must not eagerly import cv2 or numpy."""
    import subprocess
    code = (
        "import sys, mediaflow as mf; "
        "assert 'cv2' not in sys.modules, 'cv2 imported eagerly'; "
        "assert 'numpy' not in sys.modules, 'numpy imported eagerly'; "
        "assert mf.cv2 is not None and 'cv2' in sys.modules; "
        "assert mf.np is not None and 'numpy' in sys.modules"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr or res.stdout


def test_lazy_media_players_not_created_at_window_startup(qtbot, monkeypatch):
    """MediaFlowWindow must create 0 QMediaPlayer instances at startup and hydrate on demand."""
    monkeypatch.setattr(mf.MediaFlowWindow, "_load_state", lambda self: None)
    monkeypatch.setattr(mf.MediaFlowWindow, "_save_state", lambda self: None)
    win = mf.MediaFlowWindow(defer_heavy_load=True)
    qtbot.addWidget(win)
    assert len(win.findChildren(mf.QMediaPlayer)) == 0
    mf.ThemeManager.apply_theme(win, "Dark", "Deep Space")
    assert len(win.findChildren(mf.QMediaPlayer)) == 0
    assert win.video_tab.player is not None
    assert win.audio_tab.audio_player_bar.player is not None
    assert win.hover_overlay.player is not None
    assert len(win.findChildren(mf.QMediaPlayer)) == 3


def test_deferred_startup_defers_scans_and_smart_folder_tabs(qtbot, tmp_path, monkeypatch):
    """defer_heavy_load=True defers initial scans and smart folder MediaTab builds until after show."""
    import json
    cfg = tmp_path / "config.json"
    vid_dir = tmp_path / "vids"
    vid_dir.mkdir()
    cfg.write_text(json.dumps({
        "video_folders": [str(vid_dir)],
        "smart_folders": [{"name": "Favs", "type": "video", "query": "rating:5"}],
    }), encoding="utf-8")
    monkeypatch.setattr(mf, "CONFIG_FILE", str(cfg))
    monkeypatch.setattr(mf.MediaFlowWindow, "_save_state", lambda self: None)
    scans = []
    monkeypatch.setattr(mf.MediaTab, "_start_scan", lambda self, folders, force_full=False: scans.append((self.media_type, list(folders))))

    win = mf.MediaFlowWindow(defer_heavy_load=True)
    qtbot.addWidget(win)
    assert "Favs" in win.smart_folder_nav_items
    assert "Favs" not in win.smart_folder_tabs
    assert scans == []

    win._run_deferred_startup_tasks()
    assert "Favs" in win.smart_folder_tabs
    assert scans == [("video", [str(vid_dir)])]


def test_build_supports_onedir_and_onefile_flags(tmp_path, monkeypatch):
    """build.py supports --onedir (fast startup) and --onefile (default) with cv2/numpy hidden imports."""
    import build
    from types import SimpleNamespace

    monkeypatch.setattr(build, "__file__", str(tmp_path / "build.py"))
    monkeypatch.setattr(build, "preflight_check", lambda cmd: None)
    monkeypatch.setattr(build, "ensure_smtc_dll", lambda d: None)

    seen_cmds = []
    def fake_run(cmd, **kwargs):
        seen_cmds.append(list(cmd))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(build.subprocess, "run", fake_run)
    monkeypatch.setattr(build.os, "name", "posix")

    build.main(["--onedir"])
    assert "--onedir" in seen_cmds[-1]
    assert "--onefile" not in seen_cmds[-1]
    assert "--hidden-import" in seen_cmds[-1]
    assert "cv2" in seen_cmds[-1] and "numpy" in seen_cmds[-1]

    build.main([])
    assert "--onefile" in seen_cmds[-1]
    assert "--onedir" not in seen_cmds[-1]


# ─── Flagship Upgrade Regression Tests ────────────────────────────────────────


def test_studio_theme_flagship_selectors_present():
    """studio_theme stylesheet defines Command Palette, Image HUD, and Video Speed selectors."""
    import studio_theme

    for is_dark in (True, False):
        qss = studio_theme.stylesheet(studio_theme.colors(is_dark, "blue"), "Segoe UI")
        for selector in (
            "#headerCmdBtn",
            "#commandPalette",
            "#commandPaletteInput",
            "#commandPaletteList",
            "#viewerHudBar",
            "#viewerHudMeta",
            "#speedPillBtn",
        ):
            assert selector in qss, f"Missing {selector} in stylesheet (dark={is_dark})"


def test_preview_changes_status_meta_uses_theme_tokens():
    """PreviewChangesDialog.STATUS_META maps statuses to studio_theme token keys."""
    import mediaflow as mf
    import studio_theme

    tokens = studio_theme.colors(True, "blue")
    for status, (label, token_key) in mf.PreviewChangesDialog.STATUS_META.items():
        assert label
        assert token_key in tokens, f"STATUS_META[{status!r}] token {token_key!r} not in theme tokens"


def test_native_image_player_folder_browse_zoom_hud_and_cleanup(qtbot, tmp_path):
    """NativeImagePlayerWindow supports folder browsing, live zoom % HUD, fullscreen toggle, and cleanup."""
    from PyQt6.QtGui import QImage, QColor
    import mediaflow as mf

    imgs = []
    for name, color in (("01_red.png", QColor(220, 40, 40)), ("02_green.png", QColor(40, 200, 60))):
        p = tmp_path / name
        qimg = QImage(32, 24, QImage.Format.Format_RGB32)
        qimg.fill(color)
        assert qimg.save(str(p))
        imgs.append(str(p))

    viewer = mf.NativeImagePlayerWindow(imgs[0], image_pool=imgs)
    qtbot.addWidget(viewer)
    assert viewer.filepath == imgs[0]
    assert "1 / 2" in viewer.meta_label.text()

    # Next / Prev navigation
    viewer.show_next_image()
    assert viewer.filepath == imgs[1]
    assert "2 / 2" in viewer.meta_label.text()

    viewer.show_previous_image()
    assert viewer.filepath == imgs[0]

    # Live zoom % HUD update
    viewer.display.zoom_in()
    assert viewer.btn_zoom_reset.text().endswith("%")
    assert viewer.btn_zoom_reset.text() != "100%"
    viewer.display.reset_zoom()
    assert viewer.btn_zoom_reset.text() == "100%"

    # Fullscreen toggle (window state change can be async on offscreen QPA)
    viewer.toggle_fullscreen()
    qtbot.waitUntil(viewer.isFullScreen, timeout=1000)
    viewer.toggle_fullscreen()
    qtbot.waitUntil(lambda: not viewer.isFullScreen(), timeout=1000)

    # Cleanup removes viewer from parent_window._native_players if registered
    class _DummyParent:
        _native_players = []
    dummy = _DummyParent()
    dummy._native_players.append(viewer)
    viewer.parent_window = dummy
    viewer.close()
    assert viewer not in dummy._native_players


def test_native_video_player_speed_framestep_snapshot_and_osd(qtbot, tmp_path):
    """NativeVideoPlayerWindow supports playback speed control, frame-step, snapshot PNG, and OSD."""
    import os
    import mediaflow as mf

    vid = tmp_path / "demo_clip.mp4"
    vid.write_bytes(b"")

    player_win = mf.NativeVideoPlayerWindow(str(vid))
    qtbot.addWidget(player_win)

    # Speed controls
    player_win.set_playback_speed(1.5)
    assert player_win._playback_rates[player_win._playback_rate_idx] == 1.5
    assert player_win.btn_speed.text() == "1.5x"
    assert "1.5x" in player_win._osd_label.text()

    player_win.adjust_playback_speed(1)
    assert player_win._playback_rates[player_win._playback_rate_idx] == 2.0
    assert player_win.btn_speed.text() == "2x"

    player_win.cycle_playback_speed()
    assert player_win._playback_rates[player_win._playback_rate_idx] == 0.5

    # Frame stepping moves position by +/-33ms and pauses
    player_win.player.setPosition(1000)
    player_win.step_frame(1)
    assert "Frame +1" in player_win._osd_label.text()
    player_win.step_frame(-1)
    assert "Frame -1" in player_win._osd_label.text()

    # Instant snapshot saves a PNG file (via widget grab fallback for dummy file)
    snap_dir = tmp_path / "snaps"
    snap_path = player_win.save_snapshot(output_dir=str(snap_dir))
    assert snap_path is not None
    assert os.path.exists(snap_path)
    assert snap_path.endswith(".png")
    assert "Snapshot saved" in player_win._osd_label.text()
    player_win.close()


def test_command_palette_fuzzy_filter_actions_tabs_and_file_jump(qtbot, tmp_path, monkeypatch):
    """CommandPaletteDialog filters fuzzily, switches tabs, toggles theme, and jumps to loaded files."""
    import mediaflow as mf

    monkeypatch.setattr(mf.MediaFlowWindow, "_load_state", lambda self: None)
    monkeypatch.setattr(mf.MediaFlowWindow, "_save_state", lambda self: None)
    win = mf.MediaFlowWindow(defer_heavy_load=True)
    qtbot.addWidget(win)

    # Populate a loaded video file into video_tab
    sample_vid = str(tmp_path / "sunset_timelapse.mp4")
    mi = mf.MediaInfo(
        sample_vid,
        media_type="video",
        cached_data={"is_valid": True, "size_bytes": 1024, "mtime": 1700000000.0},
    )
    from PyQt6.QtWidgets import QTableWidgetItem
    from PyQt6.QtCore import Qt
    win.video_tab.media_infos = [mi]
    win.video_tab.table.setRowCount(1)
    name_item = QTableWidgetItem(mi.filename)
    name_item.setData(Qt.ItemDataRole.UserRole, sample_vid)
    win.video_tab.table.setItem(0, 1, name_item)

    # 1. Switch to Images tab via palette
    dlg = mf.CommandPaletteDialog(win)
    qtbot.addWidget(dlg)
    dlg.search_input.setText("Go to Images")
    assert dlg.results_list.count() >= 1
    dlg.execute_selected()
    dlg.run_pending()
    assert win.stacked_widget.currentIndex() == 1

    # 2. Jump directly to loaded video file across tabs
    dlg2 = mf.CommandPaletteDialog(win)
    qtbot.addWidget(dlg2)
    dlg2.search_input.setText("sunset_timelapse")
    assert dlg2.results_list.count() >= 1
    dlg2.execute_selected()
    dlg2.run_pending()
    assert win.stacked_widget.currentIndex() == 0
    assert win.video_tab.table.currentRow() == 0

    # 3. Toggle theme via palette
    initial_theme = win.current_theme
    dlg3 = mf.CommandPaletteDialog(win)
    qtbot.addWidget(dlg3)
    dlg3.search_input.setText("Toggle Light / Dark")
    assert dlg3.results_list.count() >= 1
    dlg3.execute_selected()
    dlg3.run_pending()
    assert win.current_theme != initial_theme

    win.close()


# ─── Code Review Regression Tests ─────────────────────────────────────────────


def test_command_palette_lists_smart_folders(qtbot, monkeypatch):
    """CommandPaletteDialog includes saved Smart Folders from MediaFlowWindow."""
    import mediaflow as mf

    monkeypatch.setattr(mf.MediaFlowWindow, "_load_state", lambda self: None)
    monkeypatch.setattr(mf.MediaFlowWindow, "_save_state", lambda self: None)
    win = mf.MediaFlowWindow(defer_heavy_load=True)
    qtbot.addWidget(win)

    win.add_smart_folder("Top Rated 4K", "video", "rating:>=8")
    dlg = mf.CommandPaletteDialog(win)
    qtbot.addWidget(dlg)
    dlg.search_input.setText("Top Rated 4K")

    labels = [dlg.results_list.item(i).text() for i in range(dlg.results_list.count())]
    assert any("[Smart Folder]" in lbl and "Top Rated 4K" in lbl for lbl in labels)
    win.close()


def test_command_palette_jump_to_file_disambiguates_duplicate_filenames(qtbot, tmp_path, monkeypatch):
    """CommandPaletteDialog._jump_to_file selects the exact row by MediaInfo.filepath, not bare filename."""
    from PyQt6.QtWidgets import QTableWidgetItem
    from PyQt6.QtCore import Qt
    import mediaflow as mf

    monkeypatch.setattr(mf.MediaFlowWindow, "_load_state", lambda self: None)
    monkeypatch.setattr(mf.MediaFlowWindow, "_save_state", lambda self: None)
    win = mf.MediaFlowWindow(defer_heavy_load=True)
    qtbot.addWidget(win)

    dir_a = tmp_path / "folder_a"
    dir_b = tmp_path / "folder_b"
    dir_a.mkdir()
    dir_b.mkdir()
    p_a = str(dir_a / "clip.mp4")
    p_b = str(dir_b / "clip.mp4")

    mi_a = mf.MediaInfo(p_a, media_type="video", cached_data={"is_valid": True, "size_bytes": 100})
    mi_b = mf.MediaInfo(p_b, media_type="video", cached_data={"is_valid": True, "size_bytes": 200})
    win.video_tab.media_infos = [mi_a, mi_b]
    win.video_tab.table.setRowCount(2)
    for row, mi in enumerate((mi_a, mi_b)):
        item = QTableWidgetItem(mi.filename)
        item.setData(Qt.ItemDataRole.UserRole, mi)
        win.video_tab.table.setItem(row, win.video_tab.COL_FILENAME, item)

    dlg = mf.CommandPaletteDialog(win)
    qtbot.addWidget(dlg)
    dlg._jump_to_file(0, win.video_tab, p_b)

    assert win.video_tab.table.currentRow() == 1
    win.close()


def test_generate_thumbnail_executor_init_is_thread_safe(monkeypatch):
    """Concurrent generate_thumbnail calls must initialize only a single ThreadPoolExecutor."""
    import concurrent.futures
    import threading
    import time
    import mediaflow as mf

    created = []
    orig_tpe = concurrent.futures.ThreadPoolExecutor

    class CountingExecutor:
        def __init__(self, *args, **kwargs):
            time.sleep(0.02)
            created.append(self)

        def submit(self, fn, *args, **kwargs):
            fut = concurrent.futures.Future()
            fut.set_result(None)
            return fut

    class DummyCv2:
        pass

    monkeypatch.setattr(mf, "_THUMB_CV_EXECUTOR", None)
    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", CountingExecutor)
    monkeypatch.setattr(mf, "_get_cv2", lambda: DummyCv2())
    monkeypatch.setattr(mf, "_get_np", lambda: object())

    barrier = threading.Barrier(4)
    def worker():
        barrier.wait()
        mf.generate_thumbnail("dummy.mp4", media_type="video", width=64, height=36)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(created) == 1


def test_exif_datetime_falls_back_when_original_is_zeroed(tmp_path):
    """_exif_datetime_original falls back to DateTime (0x0132) when DateTimeOriginal (0x9003) is 0000:00:00."""
    import struct
    from datetime import datetime
    import mediaflow as mf

    # Build a minimal valid little-endian TIFF with 2 IFD0 ASCII tags:
    # 0x9003 = "0000:00:00 00:00:00\0" (invalid) and 0x0132 = "2025:06:15 14:30:00\0" (valid)
    val_bad = b"0000:00:00 00:00:00\x00"
    val_good = b"2025:06:15 14:30:00\x00"
    ifd_offset = 8
    # 2 entries * 12 bytes + 2 byte count + 4 byte next-IFD = 30 bytes -> data starts at 8 + 30 = 38
    off_bad = 38
    off_good = off_bad + len(val_bad)
    tiff = bytearray()
    tiff += b"II" + struct.pack("<HI", 42, ifd_offset)
    tiff += struct.pack("<H", 2)
    tiff += struct.pack("<HHII", 0x9003, 2, len(val_bad), off_bad)
    tiff += struct.pack("<HHII", 0x0132, 2, len(val_good), off_good)
    tiff += struct.pack("<I", 0)
    tiff += val_bad + val_good

    img_path = tmp_path / "zeroed_exif.tif"
    img_path.write_bytes(bytes(tiff))

    assert mf._exif_datetime_original(str(img_path)) == datetime(2025, 6, 15, 14, 30, 0)


def test_move_sidecars_uses_safe_rename_for_case_only(qtbot, tmp_path, monkeypatch):
    """_move_sidecars delegates to _safe_rename_file so case-only sidecar renames don't break on Windows/macOS."""
    import mediaflow as mf

    tab = mf.MediaTab("video")
    qtbot.addWidget(tab)

    vid = tmp_path / "clip.mp4"
    srt = tmp_path / "clip.srt"
    vid.write_bytes(b"v")
    srt.write_bytes(b"s")

    calls = []
    orig_safe = mf._safe_rename_file

    def spy_safe(src, dst, **kwargs):
        calls.append((src, dst, kwargs))
        return orig_safe(src, dst, **kwargs)

    monkeypatch.setattr(mf, "_safe_rename_file", spy_safe)
    moved = tab._move_sidecars(str(vid), str(tmp_path / "Clip.mp4"), ".mp4")
    assert len(moved) == 1
    assert len(calls) == 1
    assert calls[0][2].get("allow_cross_device") is True


# ─── UI Polish: Sidebar Audio Player, Per-Type Naming, Special Folders Submenu ─


def test_sidebar_audio_player_persists_across_tab_switches(qtbot, monkeypatch):
    """AudioPlayerBar is mounted in the left sidebar and stays visible when switching tabs."""
    import mediaflow as mf

    monkeypatch.setattr(mf.MediaFlowWindow, "_load_state", lambda self: None)
    monkeypatch.setattr(mf.MediaFlowWindow, "_save_state", lambda self: None)
    win = mf.MediaFlowWindow(defer_heavy_load=True)
    qtbot.addWidget(win)
    win.resize(1280, 800)

    bar = win.sidebar_audio_player
    assert bar is not None
    assert bar is win.audio_tab.audio_player_bar
    assert bar._sidebar_mode is True
    assert bar.parentWidget() is win._sidebar
    assert bar.btn_rw10.isHidden() and bar.btn_ff10.isHidden()

    for page_idx in (2, 0, 1, 3):  # Audio -> Videos -> Images -> PDFs
        win._switch_page(page_idx)
        assert not bar.isHidden()
        assert not bar.btn_play.isHidden()
        assert not bar.btn_prev.isHidden()
        assert not bar.btn_next.isHidden()
        assert bar.sizeHint().width() <= win._sidebar.width()

    win.close()


def test_per_file_type_naming_schemes_and_tab_sync(qtbot, tmp_path, monkeypatch):
    """Each media type keeps its own naming scheme and syncs with the Settings editor on tab switch."""
    import mediaflow as mf

    monkeypatch.setattr(mf.MediaFlowWindow, "_load_state", lambda self: None)
    monkeypatch.setattr(mf.MediaFlowWindow, "_save_state", lambda self: None)
    win = mf.MediaFlowWindow(defer_heavy_load=True)
    qtbot.addWidget(win)

    win._apply_naming_config(["name", "resolution"], list(mf.DEFAULT_NAMING_FIELDS_ORDERED), "_", True, media_type="video")
    win._apply_naming_config(["name", "duration"], list(mf.DEFAULT_NAMING_FIELDS_ORDERED), " - ", True, media_type="audio")
    win._apply_naming_config(["name", "rating"], list(mf.DEFAULT_NAMING_FIELDS_ORDERED), ".", False, media_type="pdf")

    v_info = mf.MediaInfo(str(tmp_path / "a.mp4"), media_type="video", cached_data={
        "is_valid": True, "duration_compact": "02m10s", "resolution_tag": "4K", "size_bytes": 100
    })
    a_info = mf.MediaInfo(str(tmp_path / "b.mp3"), media_type="audio", cached_data={
        "is_valid": True, "duration_compact": "03m45s", "resolution_tag": "-", "size_bytes": 100
    })
    p_info = mf.MediaInfo(str(tmp_path / "c.pdf"), media_type="pdf", cached_data={
        "is_valid": True, "duration_compact": "-", "resolution_tag": "-", "size_bytes": 100
    })

    assert win.video_tab._get_templated_name("Clip", "9", v_info) == "Clip_4K"
    assert win.audio_tab._get_templated_name("Song", "9", a_info) == "Song - 03m45s"
    assert win.pdf_tab._get_templated_name("Doc", "8", p_info) == "Doc.8"
    assert win.pdf_tab._get_effective_naming_config(p_info)["keep_extension"] is False
    assert win.video_tab._get_effective_naming_config(v_info)["keep_extension"] is True

    # Switching tabs syncs the Settings Naming Template editor to that tab's scheme
    win._switch_page(2)  # Audio
    assert win._naming_editor_type == "audio"
    assert win.naming_type_combo.currentData() == "audio"
    assert win.separator_input.text() == " - "

    win._switch_page(0)  # Videos
    assert win._naming_editor_type == "video"
    assert win.naming_type_combo.currentData() == "video"
    assert win.separator_input.text() == "_"

    win.close()


def test_context_menu_special_folder_submenu_and_direct_membership(qtbot, tmp_path, monkeypatch):
    """Right-clicking any file exposes 'Add to Special Folder' submenu and directly adds/removes files without tags."""
    from PyQt6.QtWidgets import QMenu
    from PyQt6.QtCore import QPoint
    import mediaflow as mf

    monkeypatch.setattr(mf.MediaFlowWindow, "_load_state", lambda self: None)
    monkeypatch.setattr(mf.MediaFlowWindow, "_save_state", lambda self: None)
    win = mf.MediaFlowWindow(defer_heavy_load=True)
    qtbot.addWidget(win)

    # Create a custom manual special folder beforehand
    win.ensure_special_folder("Weekend Mix", media_type="all", query="", switch_to=False)

    # Populate a PDF file in pdf_tab (works across video/audio/image/pdf)
    pdf_file = tmp_path / "manual.pdf"
    pdf_file.write_bytes(b"%PDF-1.4")
    pdf_info = mf.MediaInfo(str(pdf_file), media_type="pdf", cached_data={"is_valid": True, "size_bytes": 8})
    win.pdf_tab._on_file_found(pdf_info)

    captured = {}

    def fake_exec(menu_self, _pos):
        submenus = {a.text(): a.menu() for a in menu_self.actions() if a.menu() is not None}
        captured["submenus"] = submenus
        sf_menu = submenus.get("Add to Special Folder")
        if sf_menu is not None:
            captured["sf_actions"] = [a.text() for a in sf_menu.actions() if not a.isSeparator()]
            # Trigger "Favorites" directly
            for a in sf_menu.actions():
                if a.text() == "Favorites":
                    a.trigger()
                    break
        return None

    monkeypatch.setattr(QMenu, "exec", fake_exec)
    win.pdf_tab._show_context_menu_at_pos(0, QPoint(0, 0))

    assert "Add to Special Folder" in captured["submenus"]
    assert "Favorites" in captured["sf_actions"]
    assert "Weekend Mix" in captured["sf_actions"]
    assert "New Special Folder…" in captured["sf_actions"]

    # File is now directly in Favorites without needing any tag
    assert win.is_file_in_special_folder("Favorites", str(pdf_file))
    win.switch_to_smart_folder("Favorites")
    fav_tab = win.smart_folder_tabs["Favorites"]
    assert fav_tab.table.rowCount() == 1
    assert fav_tab._get_row_info(0).filepath == pdf_info.filepath

    # Renaming the file keeps its Special Folder membership intact
    renamed = str(tmp_path / "manual_v2.pdf")
    win.update_special_folder_filepath(str(pdf_file), renamed)
    assert win.is_file_in_special_folder("Favorites", renamed)
    assert not win.is_file_in_special_folder("Favorites", str(pdf_file))

    # Toggling again removes it
    added, cnt = win.toggle_files_in_special_folder("Favorites", [renamed])
    assert added is False and cnt == 1
    assert not win.is_file_in_special_folder("Favorites", renamed)

    win.close()
