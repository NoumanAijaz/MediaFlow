import os
import shutil
import subprocess
import sys
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtGui import QWheelEvent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import build
import mediaflow as mf


@pytest.mark.parametrize("outcome", ["failed", "cancelled", "empty", "success"])
def test_trim_replaces_existing_destination_only_after_success(tmp_path, monkeypatch, outcome):
    source = tmp_path / "recording.mp4"
    output = tmp_path / "clip.mp4"
    source.write_bytes(b"original recording")
    output.write_bytes(b"previous clip")
    worker = mf.TrimExportWorker(str(source), 1, 3, str(output))
    results = []
    worker.trim_finished.connect(lambda *args: results.append(args))
    monkeypatch.setattr(mf, "get_ffmpeg_command", lambda hint: "ffmpeg")

    def start(command, **kwargs):
        candidate = Path(command[-1])
        assert candidate.suffix == output.suffix

        def communicate():
            candidate.write_bytes(b"" if outcome == "empty" else b"encoded frames")
            if outcome == "cancelled":
                worker.cancel()
            return "", "encoder failed"

        return SimpleNamespace(communicate=communicate, returncode=int(outcome == "failed"),
                               terminate=lambda: None, kill=lambda: None, wait=lambda timeout: None)

    monkeypatch.setattr(mf.subprocess, "Popen", start)
    worker.run()
    assert len(results) == 1
    assert results[0][0] == (outcome == "success")
    assert output.read_bytes() == (b"encoded frames" if outcome == "success" else b"previous clip")
    assert set(tmp_path.iterdir()) == {source, output}


def test_trim_cancelled_before_start_skips_encoder(tmp_path, monkeypatch):
    worker = mf.TrimExportWorker(str(tmp_path / "input.mp4"), 0, 2, str(tmp_path / "out.mp4"))
    monkeypatch.setattr(mf, "get_ffmpeg_command", lambda hint: "ffmpeg")
    monkeypatch.setattr(mf.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("encoder started after cancel"))
    results = []
    worker.trim_finished.connect(lambda *args: results.append(args))
    worker.cancel()
    worker.run()
    assert len(results) == 1 and not results[0][0]
    assert "cancel" in results[0][2].lower()


@pytest.mark.parametrize("succeeds", [False, True])
@pytest.mark.skipif(os.name != "nt", reason="Windows executable build")
def test_build_keeps_last_executable_until_replacement(tmp_path, monkeypatch, succeeds):
    monkeypatch.setattr(build, "__file__", str(tmp_path / "build.py"))
    monkeypatch.setattr(build, "preflight_check", lambda cmd: None)
    dist = tmp_path / "dist"
    dist.mkdir()
    output = dist / "MediaFlow.exe"
    output.write_bytes(b"working build")

    def bundle(command, **kwargs):
        folder = Path(command[command.index("--distpath") + 1]) if "--distpath" in command else dist
        (folder / output.name).write_bytes(b"new executable" if succeeds else b"incomplete")
        return SimpleNamespace(returncode=0 if succeeds else 1)

    monkeypatch.setattr(build.subprocess, "run", bundle)
    if succeeds:
        build.main()
    else:
        with pytest.raises(SystemExit):
            build.main()
    assert output.read_bytes() == (b"new executable" if succeeds else b"working build")
    assert list(dist.iterdir()) == [output]


@pytest.fixture
def audio_library(qtbot, tmp_path, monkeypatch):
    tab = mf.MediaTab("audio")
    qtbot.addWidget(tab)
    monkeypatch.setattr(mf.QMediaPlayer, "setSource", lambda *args: None)
    monkeypatch.setattr(mf.QMediaPlayer, "play", lambda *args: None)
    for name in ("alpha", "bravo", "charlie"):
        path = tmp_path / (name + ".mp3")
        path.write_bytes(b"audio")
        tab._on_file_found(mf.MediaInfo(str(path), "audio"))
    tab.table.sortItems(tab.COL_FILENAME, mf.Qt.SortOrder.AscendingOrder)
    return tab


@pytest.mark.parametrize("remaining", [1, 0])
def test_initial_audio_play_respects_filtered_rows(audio_library, remaining):
    tab = audio_library
    tab.search_input.setEditText("charlie" if remaining else "absent")
    tab._apply_filter()
    tab.audio_player_bar.play_pause()
    if remaining:
        assert Path(tab.audio_player_bar.current_filepath).name == "charlie.mp3"
    else:
        assert not tab.audio_player_bar.current_filepath


@pytest.mark.parametrize("grid", [False, True], ids=["table", "grid"])
def test_click_audio_plays_clicked_track_then_advances(tmp_path, qtbot, monkeypatch, grid):
    tab = mf.MediaTab("audio")
    qtbot.addWidget(tab)
    bar = tab.audio_player_bar
    plays = []
    monkeypatch.setattr(mf.QMediaPlayer, "setSource", lambda *args: None)
    monkeypatch.setattr(mf.QMediaPlayer, "play", lambda player: plays.append(player))
    for name in ("alpha", "bravo", "charlie"):
        path = tmp_path / (name + ".wav")
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            audio.writeframes(bytes(16000))
        tab._on_file_found(mf.MediaInfo(str(path), "audio"))
    tab.table.sortItems(tab.COL_FILENAME, mf.Qt.SortOrder.DescendingOrder)
    tab.btn_toggle_preview.setChecked(True)
    tab.resize(1200, 680)
    tab.view_stack.setCurrentIndex(int(grid))
    tab.show()
    bar.play_row(2)
    assert Path(bar.current_filepath).stem == "alpha"
    plays.clear()
    view = tab.grid_view if grid else tab.table
    info = tab._get_row_info(0)
    item = tab._grid_item(info) if grid else tab.table.item(0, tab.COL_FILENAME)
    view.scrollToItem(item)
    qtbot.mouseClick(view.viewport(), mf.Qt.MouseButton.LeftButton, pos=view.visualItemRect(item).center())
    assert Path(bar.current_filepath).stem == "charlie"
    assert bar.title_lbl.text() == "charlie"
    assert plays == [bar.player]
    bar._on_media_status_changed(mf.QMediaPlayer.MediaStatus.EndOfMedia)
    assert Path(bar.current_filepath).stem == "bravo"
    assert plays == [bar.player, bar.player]


@pytest.mark.parametrize("direction,row,expected", [("play_next", 2, "bravo"), ("play_prev", 0, "bravo")])
def test_dock_navigation_after_sort(audio_library, direction, row, expected):
    tab = audio_library
    bar = tab.audio_player_bar
    bar.play_row(row)
    tab.table.sortItems(tab.COL_FILENAME, mf.Qt.SortOrder.DescendingOrder)
    getattr(bar, direction)()
    assert Path(bar.current_filepath).stem == expected


@pytest.mark.parametrize("filtered", [False, True])
def test_popout_preserves_filtered_current_track_and_pause(audio_library, monkeypatch, filtered):
    tab = audio_library
    bar = tab.audio_player_bar
    bar.play_row(0)
    if filtered:
        tab.search_input.setEditText("charlie")
        tab._apply_filter()
    playing = set()
    monkeypatch.setattr(mf.QMediaPlayer, "play", lambda player: playing.add(player))
    monkeypatch.setattr(mf.QMediaPlayer, "pause", lambda player: playing.discard(player))
    bar.popout_detached_player()
    detached = tab._native_players[-1]
    try:
        assert detached.filepath == bar.current_filepath
        assert detached.player not in playing
    finally:
        detached.close()


def test_detached_player_seeks_after_loading_audio(qtbot, tmp_path):
    path = tmp_path / "silence.wav"
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio.writeframes(bytes(80000))
    player = mf.NativeAudioPlayerWindow(str(path), start_position_ms=1250)
    qtbot.addWidget(player)
    player.player.pause()
    qtbot.waitUntil(lambda: player.player.duration() > 0)
    qtbot.waitUntil(lambda: abs(player.player.position() - 1250) < 100, timeout=1500)


def test_smart_folder_refresh_preserves_undo_and_redo(qtbot, tmp_path, monkeypatch):
    tab = mf.MediaTab("pdf", smart_query="", is_smart_folder=True)
    qtbot.addWidget(tab)
    monkeypatch.setattr(mf, "append_rename_audit", lambda *args, **kwargs: None)
    src = tmp_path / "original.pdf"
    dst = tmp_path / "renamed.pdf"
    dst.write_bytes(b"%PDF-1.4")
    tab._add_to_history(str(src), str(dst), 0)
    window = SimpleNamespace(pdf_tab=SimpleNamespace(media_infos=[]))
    mf.MediaFlowWindow.refresh_smart_folder_tab(window, tab)
    assert tab.btn_undo.isEnabled()
    tab._on_undo_rename()
    assert src.is_file()
    mf.MediaFlowWindow.refresh_smart_folder_tab(window, tab)
    assert tab.btn_redo.isEnabled()
    tab._on_redo_rename()
    assert dst.is_file()


def test_smart_folder_refresh_respects_search_and_rename_readiness(qtbot, tmp_path):
    tab = mf.MediaTab("pdf", smart_query="", is_smart_folder=True)
    qtbot.addWidget(tab)
    path = tmp_path / "invoice.pdf"
    path.write_bytes(b"%PDF-1.4")
    window = SimpleNamespace(pdf_tab=SimpleNamespace(media_infos=[mf.MediaInfo(str(path), "pdf")]))
    tab.search_input.setEditText("missing")
    mf.MediaFlowWindow.refresh_smart_folder_tab(window, tab)
    assert tab.table.rowCount() == 1
    assert tab.table.isRowHidden(0)
    tab.search_input.setEditText("")
    mf.MediaFlowWindow.refresh_smart_folder_tab(window, tab)
    assert not tab.table.isRowHidden(0)
    assert not tab.btn_process.isEnabled()


def test_smart_folder_refresh_reapplies_advanced_filters(qtbot, tmp_path):
    tab = mf.MediaTab("pdf", smart_query="", is_smart_folder=True)
    qtbot.addWidget(tab)
    path = tmp_path / "small.pdf"
    path.write_bytes(b"%PDF-1.4")
    window = SimpleNamespace(pdf_tab=SimpleNamespace(media_infos=[mf.MediaInfo(str(path), "pdf")]))
    tab.adv_size_min.setValue(1)
    mf.MediaFlowWindow.refresh_smart_folder_tab(window, tab)
    assert tab.table.isRowHidden(0)
    assert tab.grid_view.item(0).isHidden()


@pytest.mark.parametrize("prefix", ["²", "9" * 4500], ids=["superscript", "long-decimal"])
def test_natural_sort_handles_unicode_and_long_tokens(qtbot, prefix):
    first = mf.NumericTableWidgetItem(prefix + "2.jpg")
    second = mf.NumericTableWidgetItem(prefix + "10.jpg")
    assert first < second


@pytest.mark.parametrize("value", ["²", "9" * 4500], ids=["superscript", "long-decimal"])
def test_rating_filter_rejects_malformed_threshold_without_raising(value):
    info = SimpleNamespace(filename="clip.mp4", parsed_artist="a", parsed_rating="4")
    assert not mf.matches_query(info, "rating:>" + value)


def test_non_decimal_rating_from_saved_library_is_displayable(qtbot, tmp_path):
    tab = mf.MediaTab("pdf")
    qtbot.addWidget(tab)
    path = tmp_path / "document.pdf"
    path.write_bytes(b"%PDF-1.4")
    info = mf.MediaInfo(str(path), "pdf")
    info.parsed_rating = "²"
    tab._on_file_found(info)
    assert tab.table.item(0, tab.COL_RATING).sort_key == 0


def test_refreshed_smart_folder_regenerates_thumbnails(qtbot, tmp_path, monkeypatch):
    path = tmp_path / "cover.png"
    image = mf.QImage(12, 12, mf.QImage.Format.Format_RGB32)
    image.fill(mf.Qt.GlobalColor.red)
    assert image.save(str(path))
    info = mf.MediaInfo(str(path), "image")
    tab = mf.MediaTab("image", is_smart_folder=True)
    qtbot.addWidget(tab)
    window = SimpleNamespace(image_tab=SimpleNamespace(media_infos=[info]))
    generated = []
    monkeypatch.setattr(tab, "_generate_thumbnail_async", lambda row, item, label: generated.append(item))
    for _ in range(2):
        mf.MediaFlowWindow.refresh_smart_folder_tab(window, tab)
    assert generated == [info, info]


def test_global_mute_reaches_docked_and_detached_outputs(qtbot, monkeypatch):
    monkeypatch.setattr(mf.MediaFlowWindow, "_load_state", lambda self: None)
    monkeypatch.setattr(mf.MediaFlowWindow, "_save_state", lambda self: None)
    win = mf.MediaFlowWindow()
    qtbot.addWidget(win)
    dock = win.audio_tab.audio_player_bar
    win._toggle_global_mute()
    assert dock.audio_output.isMuted()
    detached = mf.NativeAudioPlayerWindow([], parent=win)
    qtbot.addWidget(detached)
    detached.show()
    win._native_players = [detached]
    assert detached.audio_output.isMuted()
    win._toggle_global_mute()
    assert not dock.audio_output.isMuted()
    assert not detached.audio_output.isMuted()
    win._toggle_global_mute()
    assert detached.audio_output.isMuted()


@pytest.mark.parametrize("case", ["same-tab", "smart-folder", "extended-path", "junction"])
def test_audio_file_operation_releases_only_target_track(qtbot, tmp_path, case):
    window = mf.QStackedWidget()
    qtbot.addWidget(window)
    audio = mf.MediaTab("audio")
    window.addWidget(audio)
    origin = mf.MediaTab("all", is_smart_folder=True) if case == "smart-folder" else audio
    if origin is not audio:
        window.addWidget(origin)
    folder = tmp_path / "album"
    folder.mkdir()
    path = folder / "playing.wav"
    target = path
    if case == "extended-path":
        if os.name != "nt":
            pytest.skip("Windows extended-length path")
        target = Path("\\\\?\\" + str(path))
    if case == "junction":
        link = tmp_path / "library"
        if os.name == "nt":
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(folder)], capture_output=True)
            if result.returncode:
                pytest.skip("could not create a junction on this system")
        else:
            link.symlink_to(folder, target_is_directory=True)
        target = link / path.name
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(80000))
    audio._on_file_found(mf.MediaInfo(str(path), "audio"))
    bar = audio.audio_player_bar
    try:
        bar.play_row(0)
        qtbot.waitUntil(lambda: bar.player.duration() > 0)
        origin._release_file_locks([str(tmp_path / "unrelated.wav")])
        assert bar.current_filepath == str(path)
        origin._release_file_locks([str(target)])
        target.rename(tmp_path / "renamed.wav")
        assert bar.player.source().isEmpty()
        assert bar.current_filepath == ""
    finally:
        bar.stop()


@pytest.mark.parametrize("success", [False, True])
def test_dock_pauses_only_after_external_handoff(audio_library, monkeypatch, success):
    tab = audio_library
    calls = []
    monkeypatch.setattr(tab.audio_player_bar.player, "pause", lambda: calls.append("pause"))
    monkeypatch.setattr(mf.QMessageBox, "warning", lambda *args: calls.append("warning"))

    def launch(*args, **kwargs):
        calls.append("launch")
        if not success:
            raise OSError("No playback application available")

    if sys.platform == "win32":
        monkeypatch.setattr(os, "startfile", launch)
    else:
        monkeypatch.setattr(mf.subprocess, "run", launch)
    tab._play_video(0)
    assert calls == (["launch", "pause"] if success else ["launch", "warning"])


def test_click_plays_audio_with_unknown_duration(qtbot, tmp_path, monkeypatch):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg fixture encoder is unavailable")
    path = tmp_path / "song.mka"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono",
                    "-t", "3", "-c:a", "pcm_s16le", str(path)], check=True)
    monkeypatch.setattr(mf, "get_file_deep_metadata", lambda *args: None)
    info = mf.MediaInfo(str(path), "audio")
    assert not info.is_valid and "duration" in info.error_message
    tab = mf.MediaTab("audio")
    qtbot.addWidget(tab)
    tab._on_file_found(info)
    try:
        tab._on_audio_item_clicked(tab.table.model().index(0, tab.COL_FILENAME))
        assert tab.audio_player_bar.current_filepath == str(path)
        qtbot.waitUntil(lambda: tab.audio_player_bar.player.position() > 0)
    finally:
        tab.audio_player_bar.stop()


def test_comparison_can_recycle_track_loaded_in_dock(qtbot, tmp_path, monkeypatch):
    tab = mf.MediaTab("audio")
    qtbot.addWidget(tab)
    for name in ("one", "two"):
        path = tmp_path / (name + ".wav")
        with wave.open(str(path), "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            wav.writeframes(bytes(80000))
        tab._on_file_found(mf.MediaInfo(str(path), "audio"))
    left, right = tab._get_row_info(0), tab._get_row_info(1)
    dlg = mf.ComparisonViewWindow(left, right, parent_tab=tab, parent=tab)
    dlg.show()
    tab._native_players = [dlg]
    destination = tmp_path / "recycled.wav"
    def recycle(path):
        Path(path).rename(destination)
        return True
    monkeypatch.setattr(mf, "send_to_recycle_bin", recycle)
    monkeypatch.setattr(mf, "append_rename_audit", lambda *args, **kwargs: None)
    monkeypatch.setattr(mf.QMessageBox, "question", lambda *args: mf.QMessageBox.StandardButton.Yes)
    try:
        tab.audio_player_bar.play_row(0)
        qtbot.waitUntil(lambda: tab.audio_player_bar.player.duration() > 0)
        dlg._delete_file(left)
        assert destination.is_file()
        assert tab.table.rowCount() == 1
        assert tab.audio_player_bar.player.source().isEmpty()
    finally:
        tab.audio_player_bar.stop()
        dlg.close()


@pytest.mark.parametrize("inverted", [False, True])
@pytest.mark.parametrize("use_pixel", [False, True], ids=["angle", "pixel"])
@pytest.mark.parametrize("delta_y", [-120, 120], ids=["down", "up"])
def test_smooth_wheel_scroller_matches_qlistwidget_direction(qtbot, inverted, use_pixel, delta_y):
    def make_list():
        lw = mf.QListWidget()
        qtbot.addWidget(lw)
        lw.addItems([f"row {i}" for i in range(100)])
        lw.resize(220, 120)
        lw.show()
        lw.verticalScrollBar().setValue(20)
        return lw

    plain = make_list()
    smooth = make_list()
    scroller = mf.SmoothWheelScroller(smooth, duration_ms=10)
    pixel = mf.QPoint(0, delta_y // 3) if use_pixel else mf.QPoint(0, 0)

    def send_wheel(target):
        ev = QWheelEvent(
            mf.QPointF(50, 50),
            mf.QPointF(50, 50),
            pixel,
            mf.QPoint(0, delta_y),
            mf.Qt.MouseButton.NoButton,
            mf.Qt.KeyboardModifier.NoModifier,
            mf.Qt.ScrollPhase.NoScrollPhase,
            inverted,
        )
        mf.QApplication.sendEvent(target.viewport(), ev)

    send_wheel(plain)
    send_wheel(smooth)
    qtbot.waitUntil(lambda: scroller._v_anim.state() != mf.QPropertyAnimation.State.Running)

    plain_delta = plain.verticalScrollBar().value() - 20
    smooth_delta = smooth.verticalScrollBar().value() - 20
    assert plain_delta != 0
    assert (smooth_delta > 0) == (plain_delta > 0)
    assert (smooth_delta < 0) == (plain_delta < 0)
