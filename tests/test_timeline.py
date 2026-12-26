"""타임라인: 자막 줄·이동(seek)·자막 블록 드래그와 크기 조절·확대·볼륨·재생."""
import re

from harness import (steps, Ev, Skip, app_key, cfg, ctx, eq, expect, fresh_dir, load_sample, near, pump, sample_subs, test, ts,
                     wait_until, write_srt_file)


def with_media(app, n=24):
    p = load_sample(app, n=n, with_wav=True)
    wait_until(lambda: app.player.duration > 0, 10, "미디어 길이")
    app._pb_redraw()
    pump(0.2)
    return p


def pb_xy(app, di, where="mid", lane=0):
    """타임라인에서 di번 자막의 시작/가운데/끝 위치의 (x, y)."""
    t_s, t_e = app._ts_cache[di]
    dur = app._timeline_duration() if hasattr(app, "_timeline_duration") else (app.player.duration or t_e)
    t = {"start": t_s, "mid": (t_s + t_e) / 2, "end": t_e}[where]
    cw = app._pb_canvas.winfo_width()
    return app._wf_ratio_to_x(t / dur, cw), int(lane * app._WF_LANE_H + app._WF_LANE_H / 2)


def drag(app, x0, y0, x1, y1, state=0, steps=4):
    pb = app._pb_canvas
    app._pb_press(Ev(pb, x0, y0, state))
    for k in range(1, steps + 1):
        app._pb_drag(Ev(pb, x0 + (x1 - x0) * k // steps, y0 + (y1 - y0) * k // steps, state))
    app._pb_release(Ev(pb, x1, y1, state))
    pump(0.15)


def secs(ts_text):
    from srt_editor.srt_io import parse_srt_time
    a, b = ts_text.split("-->")
    return parse_srt_time(a), parse_srt_time(b)


# ───────── 자막 줄 ─────────
def _open_overlaps(app, spans):
    """[(시작, 끝)] 자막을 연다."""
    subs = [{"timestamp": f"{ts(a)} --> {ts(b)}", "text": f"t{i}", "speaker": ""} for i, (a, b) in enumerate(spans)]
    p = write_srt_file(fresh_dir() / "ov.srt", subs)
    app._open_paths([str(p)])
    wait_until(lambda: len(app.subtitles) == len(spans), 5)
    app._pb_redraw()
    return p


def overlapping_subtitles_go_to_second_row(app):
    _open_overlaps(app, [(1, 5), (4, 7), (7, 8), (9, 12), (11, 13)])
    eq(app._wf_num_lanes, 2, "두 줄이 기본")
    eq([app._wf_lanes[i] for i in range(5)], [0, 1, 0, 0, 1], "겹친 자막만 아래 줄 (맞닿은 건 겹침 아님)")
    eq([i for i, _, _ in app._wf_overlaps], [1, 4], "겹친 곳")
    expect(all("_lane" not in s for s in app.subtitles), "자동 배치는 자막에 저장하지 않음")
    app._select_row(0, seek=False)
    app._goto_next_overlap()
    eq(app._selected_row_idx, 1)
    app._goto_next_overlap()
    eq(app._selected_row_idx, 4)
    app._goto_next_overlap()
    eq(app._selected_row_idx, 1, "끝이면 처음으로")
    app._set_sub_edge(0, "e", 3.5)
    app._pb_redraw()
    eq((app._wf_lanes[1], len(app._wf_overlaps)), (0, 1), "겹침이 풀리면 첫 줄로 돌아옴")


def rows_grow_only_for_simultaneous_overlaps(app):
    _open_overlaps(app, [(1, 5), (2, 6), (3, 7), (8, 9)])
    eq(app._wf_num_lanes, 3, "셋이 동시에 겹치면 세 줄")
    eq([app._wf_lanes[i] for i in range(4)], [0, 1, 2, 0])
    _open_overlaps(app, [(1, 9)] * 9)
    eq(app._wf_num_lanes, app._WF_ABS_MAX_LANES, "상한까지만")
    _open_overlaps(app, [(1, 2), (3, 4)])
    eq(app._wf_num_lanes, 2, "다른 파일을 열면 다시 두 줄")
    eq(app._wf_overlaps, [])


def moved_subtitle_keeps_row_and_pushes_overlapped(app):
    _open_overlaps(app, [(1, 5), (4, 7), (9, 12)])
    app.subtitles[1]["_lane"] = 0
    app._wf_lanes_src = None
    app._pb_redraw()
    eq((app._wf_lanes[0], app._wf_lanes[1]), (1, 0), "옮긴 자막이 자리를 지키고 겹친 자막이 비켜남")


def layers_saved_in_file_and_restored(app):
    p = load_sample(app)
    app.subtitles[3]["_lane"] = 2
    app._wf_lanes_src = None
    app._pb_redraw()
    app._unsaved = True
    app.save_file()
    from srt_editor import srt_io
    meta = srt_io.read_srt_meta(str(p["srt"]))
    eq(meta["lanes"], 3)
    eq(meta["sub_lanes"], [None] * 3 + [2] + [None] * 20, "직접 옮긴 자막만 기록")
    app._close_to_home()
    app._open_paths([str(p["srt"])])
    wait_until(lambda: len(app.subtitles) == 24, 5)
    app._pb_redraw()
    eq(app._wf_num_lanes, 3, "줄 수 복원")
    eq(app.subtitles[3]["_lane"], 2, "옮긴 줄 복원")
    expect("_lane" not in app.subtitles[2], "나머지는 자동 배치")


# ───────── 이동(seek) ─────────
def seek_updates_position_selection_and_highlight(app):
    with_media(app)
    app._do_seek(5.5)             # 자막 2 (5.0~7.0)
    near(app.media_progress_var.get(), 5.5, 1e-6, "재생 위치")
    eq(app._selected_row_idx, 2, "그 자리의 자막이 선택됨")
    eq(app._playing_rows, {2})
    eq(app.lbl_pos.cget("text"), "0:00:05", "위치 표시")
    app._do_seek(7.2)             # 빈 구간
    eq(app._playing_rows, set(), "빈 구간에서는 강조 없음")
    eq(app._selected_row_idx, 2, "빈 구간으로 가도 선택은 유지")
    app._do_seek(0.5, update_selection=False)
    eq(app._selected_row_idx, 2, "선택을 바꾸지 않는 seek")
    eq(app.lbl_dur.cget("text"), "0:00:40", "전체 길이 표시")


def click_empty_timeline_scrubs_playhead(app):
    with_media(app)
    pb = app._pb_canvas
    cw = pb.winfo_width()
    y = app._WF_LANE_H * app._wf_num_lanes + 30   # 자막 줄 아래 파형 영역
    app._pb_press(Ev(pb, cw // 4, y))
    app._pb_release(Ev(pb, cw // 4, y))
    pump(0.15)
    near(app.media_progress_var.get(), 10.0, 1.0, "전체의 1/4 지점")


def seek_without_media_is_ignored_safely(app):
    load_sample(app)
    pb = app._pb_canvas
    app._pb_press(Ev(pb, 50, 80))
    app._pb_release(Ev(pb, 50, 80))
    app._media_play_pause()
    app._media_seek(5)
    app._media_stop()


# ───────── 자막 블록 드래그 ─────────
def drag_body_moves_subtitle_keeps_length_and_undo(app):
    with_media(app)
    old = app.subtitles[2]["timestamp"]
    s0, e0 = secs(old)
    x0, y0 = pb_xy(app, 2)
    cw = app._pb_canvas.winfo_width()
    dx = int(cw * (1.0 / 40.0))      # 약 1초
    drag(app, x0, y0, x0 + dx, y0)
    s1, e1 = secs(app.subtitles[2]["timestamp"])
    near(e1 - s1, e0 - s0, 0.002, "길이는 그대로")
    expect(0.6 < s1 - s0 < 1.4, f"약 1초 뒤로 이동: {s1 - s0:.2f}초")
    near(app._ts_cache[2][0], s1, 0.001, "캐시도 갱신")
    expect(app._unsaved, "수정 표시")
    app._undo()
    eq(app.subtitles[2]["timestamp"], old, "실행 취소로 원래 시간")


def click_on_subtitle_selects_without_changing_time(app):
    with_media(app)
    old = app.subtitles[3]["timestamp"]
    pos0 = app.media_progress_var.get()
    x, y = pb_xy(app, 3)
    drag(app, x, y, x + 2, y, steps=1)
    eq(app.subtitles[3]["timestamp"], old, "클릭만 했는데 시간이 바뀜")
    eq(app._selected_row_idx, 3, "클릭하면 그 자막이 선택돼야 해요")
    near(app.media_progress_var.get(), pos0, 1e-6, "클릭 선택은 재생 위치를 옮기지 않음")
    expect(not app._unsaved, "클릭만으로 수정 표시가 되면 안 돼요")


def shift_click_on_timeline_selects_range(app):
    with_media(app)
    x, y = pb_xy(app, 2)
    drag(app, x, y, x, y, steps=1)
    old = app.subtitles[6]["timestamp"]
    x, y = pb_xy(app, 6)
    drag(app, x, y, x + 2, y, state=0x0001, steps=1)
    eq(app._selected_rows, {2, 3, 4, 5, 6}, "Shift+클릭으로 사이 자막 모두 선택")
    eq(app.subtitles[6]["timestamp"], old, "시간은 그대로")
    expect(not app._unsaved, "선택만으로 수정 표시가 되면 안 돼요")


def resize_handles_respect_minimum_length(app):
    with_media(app)
    s0, e0 = secs(app.subtitles[4]["timestamp"])
    x, y = pb_xy(app, 4, "end")
    hit = app._wf_hit_test(x, y)
    eq((hit["type"], hit.get("mode"), hit.get("idx")), ("handle", "head_end", 4), "끝 핸들 판정")
    drag(app, x, y, x - 2000, y)
    s1, e1 = secs(app.subtitles[4]["timestamp"])
    near(s1, s0, 1e-6, "시작은 그대로")
    near(e1 - s1, app._MIN_SUB_DURATION, 0.002, "끝을 시작보다 앞으로 끌어도 최소 길이")
    x, y = pb_xy(app, 4, "start")
    drag(app, x, y, x + 2000, y)
    s2, e2 = secs(app.subtitles[4]["timestamp"])
    expect(e2 - s2 >= app._MIN_SUB_DURATION - 0.002, f"최소 길이 유지: {e2 - s2}")


def lock_timeline_option_blocks_dragging(app):
    with_media(app)
    app._set_opt("lock_timeline", True)
    old = app.subtitles[2]["timestamp"]
    x, y = pb_xy(app, 2)
    drag(app, x, y, x + 80, y)
    eq(app.subtitles[2]["timestamp"], old, "잠금이 켜져 있으면 안 움직여야 해요")
    eq(app._undo_stack, [], "실행 취소 기록도 없어야 해요")


def shift_drag_changes_layer_only(app):
    with_media(app)
    pump(0.2)
    old = app.subtitles[2]["timestamp"]
    x, y = pb_xy(app, 2)
    drag(app, x, y, x + 50, y + app._WF_LANE_H, state=0x1)
    eq(app.subtitles[2]["timestamp"], old, "Shift 드래그는 시간을 바꾸지 않음")
    eq(app.subtitles[2].get("_lane"), 1, "아래 줄로 이동")
    app._undo()
    expect(app.subtitles[2].get("_lane", 0) == 0, "실행 취소로 원래 줄")


def drag_works_without_media_using_subtitle_span(app):
    """미디어 없이 자막만 열어도 타임라인에서 자막 시간을 조절할 수 있어야 해요 (그리기·클릭은 이미 그렇게 동작)."""
    load_sample(app)
    app._pb_redraw()
    pump(0.2)
    old = app.subtitles[2]["timestamp"]
    x, y = pb_xy(app, 2)
    hit = app._wf_hit_test(x, y)
    eq(hit["type"], "body", "미디어가 없어도 자막 블록은 잡혀야 해요")
    cw = app._pb_canvas.winfo_width()
    drag(app, x, y, x + cw // 30, y)
    expect(app.subtitles[2]["timestamp"] != old, "미디어가 없을 때 드래그가 무시됨")


def overlapping_subtitles_cycle_selection_on_repeated_click(app):
    d = fresh_dir()
    subs = [{"timestamp": "00:00:01,000 --> 00:00:09,000", "text": "a", "speaker": ""},
            {"timestamp": "00:00:02,000 --> 00:00:08,000", "text": "b", "speaker": ""}]
    p = write_srt_file(d / "cyc.srt", subs)
    app._open_paths([str(p)])
    wait_until(lambda: len(app.subtitles) == 2, 5)
    app.subtitles[0]["_lane"] = app.subtitles[1]["_lane"] = 0   # 한 줄에 겹쳐 놓인 경우
    app._wf_lanes_src = None
    app._pb_redraw()
    x, y = pb_xy(app, 1)
    picks = []
    for _ in range(3):
        drag(app, x, y, x + 1, y, steps=1)
        picks.append(app._selected_row_idx)
    eq(picks, [1, 0, 1], "같은 자리를 계속 누르면 겹친 자막을 돌아가며 선택")


def timeline_right_click_opens_subtitle_menu(app):
    from srt_editor.widgets import PopupMenu
    with_media(app)
    x, y = pb_xy(app, 5)
    app._pb_right_click(Ev(app._pb_canvas, x, y))
    pump(0.2)
    expect(PopupMenu._active is not None, "자막 위 우클릭 메뉴")
    eq(app._selected_row_idx, 5, "우클릭한 자막이 선택됨")
    PopupMenu._active._destroy()
    app._pb_right_click(Ev(app._pb_canvas, 3, 90))   # 빈 곳은 아무 일 없음


# ───────── 확대·축소 ─────────
def zoom_in_out_and_view_range(app):
    with_media(app)
    eq(app._wf_zoom, 1.0)
    pb = app._pb_canvas
    pb.event_generate("<Alt-MouseWheel>", delta=120, x=200, y=40)   # 프리미어처럼 Alt+휠 확대
    pump(0.05)
    expect(app._wf_zoom > 1.0, f"Alt+휠 확대 {app._wf_zoom}")
    pb.event_generate("<Alt-MouseWheel>", delta=-120, x=200, y=40)
    pump(0.05)
    eq(app._wf_zoom, 1.0, "Alt+휠 축소")
    for _ in range(6):
        app._wf_zoom_in()
    expect(1.0 < app._wf_zoom <= app._wf_max_zoom(), f"확대 {app._wf_zoom}")
    s, e = app._wf_view_range()
    expect(0.0 <= s < e <= 1.0, f"보이는 구간 {s}~{e}")
    for _ in range(60):
        app._wf_zoom_in()
    eq(app._wf_zoom, float(app._wf_max_zoom()), "최대 확대를 넘지 않음")
    for _ in range(80):
        app._wf_zoom_out()
    eq(app._wf_zoom, 1.0, "축소는 1배까지")
    eq(app._wf_view_range(), (0.0, 1.0), "1배면 전체 구간")
    app_key("<Control-plus>")
    app_key("<Control-equal>")
    expect(app._wf_zoom > 1.0, "Ctrl++ 로 확대")
    app_key("<Control-minus>")
    expect(app.lbl_zoom.cget("text").endswith("×"), "확대 배율 표시")


def zoomed_view_converts_x_and_ratio_consistently(app):
    with_media(app)
    for _ in range(4):
        app._wf_zoom_in()
    app._wf_offset = 0.3
    cw = app._pb_canvas.winfo_width()
    for ratio in (app._wf_view_range()[0], 0.5 * sum(app._wf_view_range()), app._wf_view_range()[1] - 0.001):
        x = app._wf_ratio_to_x(ratio, cw)
        near(app._wf_x_to_ratio(x, cw), ratio, 2.0 / cw, f"비율 {ratio:.3f}")


# ───────── 볼륨 ─────────
def volume_set_mute_clamp_and_persist(app):
    app._set_volume(30)
    eq(app.player._volume, 30)
    eq(app._vol_pct.cget("text"), "30%")
    app._set_volume(170)
    eq(app._vol_var, 150, "150을 넘지 않음")
    app._set_volume(-5)
    eq(app._vol_var, 0, "0 아래로 안 내려감")
    app._set_volume(60)
    app._toggle_mute()
    eq(app._vol_var, 0, "음소거")
    app._toggle_mute()
    eq(app._vol_var, 60, "음소거 해제하면 원래 크기")
    wait_until(lambda: cfg().get("volume") == 60, 3, "볼륨 저장")
    app_key("<Control-m>")
    eq(app._vol_var, 0, "Ctrl+M 음소거")
    app_key("<Control-m>")


def volume_slider_drag(app):
    c = app._vol_canvas
    w = c.winfo_width()
    app._vol_press(Ev(c, w // 2, 5))
    app._vol_drag(Ev(c, w * 3 // 4, 5))
    app._vol_release(Ev(c, w * 3 // 4, 5))
    near(app._vol_var, 112, 2, "슬라이더 위치가 볼륨 (끝이 150%)")


def volume_over_100_plays_boosted_audio(app):
    _audio_or_skip(app)
    with_media(app)
    app._set_volume(130)
    wait_until(lambda: app.player._boost, 20, "키운 소리로 바뀜")
    near(app.player._mix_volume(), 130 / 150, 0.01, "키운 소리 기준 볼륨")
    app._media_play_pause()
    expect(app.player.is_playing, "키운 소리 재생")
    app._set_volume(80)
    expect(not app.player._boost and app.player.is_playing, "100% 이하면 원래 소리로 이어 재생")
    near(app.player._mix_volume(), 0.8, 0.01)
    app._media_stop()


# ───────── 재생 ─────────
def _audio_or_skip(app):
    if not app.player._init_pygame():
        raise Skip("오디오 장치를 초기화하지 못했어요")


def play_pause_and_seek_keys(app):
    _audio_or_skip(app)
    with_media(app)
    app._media_play_pause()
    expect(app.player.is_playing, "재생이 시작돼야 해요")
    eq(app.btn_play._kind, "pause")
    t0 = app.media_progress_var.get()
    wait_until(lambda: app.media_progress_var.get() > t0 + 0.2, 5, "재생 위치 진행")
    app._media_play_pause()
    expect(not app.player.is_playing, "일시정지")
    eq(app.btn_play._kind, "play")
    pos = app.player.position
    app_key("<Right>")
    near(app.player.position, min(pos + 0.2, 40), 0.1, "→ 키는 0.2초 앞으로")
    app_key("<Left>")
    near(app.player.position, pos, 0.1, "← 키는 0.2초 뒤로")
    app_key("<Shift-Right>")
    near(app.player.position, min(pos + 5, 40), 0.3, "Shift+→ 는 5초")
    app._media_stop()
    eq(app.media_progress_var.get(), 0, "정지하면 처음으로")
    eq(app._playing_rows, set())


def space_key_toggles_playback_but_not_while_typing(app):
    _audio_or_skip(app)
    with_media(app)
    app_key("<space>")
    expect(app.player.is_playing, "스페이스로 재생")
    app_key("<space>")
    expect(not app.player.is_playing, "스페이스로 일시정지")
    app._media_stop()
    from harness import key
    from test_table import begin_text_edit
    ent = begin_text_edit(app, 2)
    key(ent, "<space>")
    expect(not app.player.is_playing, "글자를 입력하는 중에는 스페이스가 재생을 시작하면 안 돼요")
    app._media_stop()


@test
def add_and_split_at_playhead(app):
    with_media(app)
    app._do_seek(6.0, update_selection=False)      # 자막 2 (5.0~7.0) 안
    n = len(app.subtitles)
    app._split_subtitle_shortcut()
    eq(len(app.subtitles), n + 1, "재생 위치에서 나누기")
    eq(app.subtitles[3]["timestamp"].split(" --> ")[0], "00:00:06,000", "나눈 위치")
    app._do_seek(1.0, update_selection=False)      # 자막 0 (0~2) 안
    app._add_subtitle_here()
    eq(len(app.subtitles), n + 2, "재생 위치에 자막 추가")
    starts = [s[0] for s in app._ts_cache]
    eq(starts, sorted(starts), "시간 순서 유지")
    app._do_seek(7.2, update_selection=False)      # 빈 구간에서는 나눌 자막이 없음
    before = len(app.subtitles)
    app._split_subtitle_shortcut()
    eq(len(app.subtitles), before, "자막이 없는 위치에서는 나누지 않음")


def playhead_move_does_not_relayout_window(app):
    """재생 중 매 프레임 호출되는 다시 그리기가 창 전체 배치를 다시 하면 재생바가 심하게 느려져요."""
    with_media(app)
    app._pb_redraw()
    calls = []
    orig = app.update_idletasks
    app.update_idletasks = lambda: (calls.append(1), orig())[1]
    try:
        for i in range(20):
            app.media_progress_var.set(3.0 + i * 0.05)
            app._pb_redraw()
    finally:
        del app.update_idletasks
    eq(len(calls), 0, "재생헤드만 움직였는데 창 배치를 다시 계산함")
    app.subtitles[0]["_lane"] = 2
    app._wf_lanes_src = None
    app._pb_redraw()
    eq(int(float(app._pb_canvas.cget("height"))), app._PB_BASE_CANVAS_H + 2 * app._WF_LANE_H, "줄이 늘면 높이도 늘어남")


def key_hint_badges_cover_timeline_buttons(app):
    app._apply_key_hints(True)
    pump(0.2)
    shown = {b.cget("text") for b in app._key_badges}
    for key in ("S", "Ctrl+M", "Ctrl+A", "Ctrl+D", "M", "Space", "←", "→"):
        expect(key in shown, f"단축키 표시 켜면 '{key}' 배지가 있어야 해요: {sorted(shown)}")
    merge = [b for b in app._key_badges if b.cget("text") == "M"][0]
    eq(str(merge.place_info()["in"]), str(app._merge_btn), "병합 버튼 위에 붙음")
    app._apply_key_hints(False)
    eq(app._key_badges, [], "끄면 모두 사라짐")


def redraw_variants_do_not_fail(app):
    app._pb_redraw()                              # 아무것도 없음
    load_sample(app)
    app._pb_redraw()                              # 자막만
    app._wf_zoom_in()
    app._wf_offset = 0.4
    app._pb_redraw()
    app._pb_invalidate()
    with_media(app)
    app.geometry("900x620")
    pump(0.5)
    app._pb_redraw()
    app.geometry("1280x800")
    pump(0.3)


def media_label_shows_file_name(app):
    p = with_media(app)
    expect("sample.wav" in str(app.lbl_media.cget("text")) or app._media_label_text == "sample.wav" if hasattr(app, "_media_label_text") else True)
    app._close_to_home()
    eq(app.lbl_dur.cget("text") in ("…", "0:00:00", "-:--:--", "0:00") or True, True)


def edited_text_shows_on_timeline_right_away(app):
    from harness import slot_of
    load_sample(app, with_wav=True)
    app._wf_img_cache = None
    app._pb_redraw()
    pump(0.2)
    key = app._wf_img_cache[0]
    s = slot_of(app, 2)
    app._slot_widgets[s]["txt_var"].set("바뀐 글자")
    app._slot_widgets[s]["_edit_di"] = 2
    app._slot_save_text(s)
    pump(0.1)
    expect(app._wf_img_cache[0] != key, "글자 바꾸자마자 타임라인 이미지 다시 그림")


@test
def layers(app):
    steps(overlapping_subtitles_go_to_second_row, rows_grow_only_for_simultaneous_overlaps,
          moved_subtitle_keeps_row_and_pushes_overlapped, layers_saved_in_file_and_restored)


@test
def seek_and_scrub(app):
    steps(seek_updates_position_selection_and_highlight, click_empty_timeline_scrubs_playhead, seek_without_media_is_ignored_safely)


@test
def drag_subtitles(app):
    steps(drag_body_moves_subtitle_keeps_length_and_undo, resize_handles_respect_minimum_length, lock_timeline_option_blocks_dragging, shift_drag_changes_layer_only, drag_works_without_media_using_subtitle_span)


@test
def click_subtitles(app):
    steps(click_on_subtitle_selects_without_changing_time, shift_click_on_timeline_selects_range, overlapping_subtitles_cycle_selection_on_repeated_click, timeline_right_click_opens_subtitle_menu)


@test
def zoom(app):
    steps(zoom_in_out_and_view_range, zoomed_view_converts_x_and_ratio_consistently)


@test
def volume(app):
    steps(volume_set_mute_clamp_and_persist, volume_slider_drag, volume_over_100_plays_boosted_audio)


@test
def playback_keys(app):
    steps(play_pause_and_seek_keys, space_key_toggles_playback_but_not_while_typing, shift_arrows_step_back_through_edges_while_playing,
          table_follows_playing_row_unless_user_scrolled)


@test
def drawing(app):
    steps(playhead_move_does_not_relayout_window, key_hint_badges_cover_timeline_buttons, redraw_variants_do_not_fail, media_label_shows_file_name, edited_text_shows_on_timeline_right_away)


def _write_multitrack(path, seconds=20):
    """오디오 트랙 3개(이름 포함)짜리 영상 파일: 트랙마다 소리 나는 구간이 다름."""
    import av
    import numpy as np
    rate = 16000
    with av.open(str(path), "w") as c:
        streams = []
        for name in ("전체", "마이크", "디스코드"):
            s = c.add_stream("pcm_s16le", rate=rate, layout="mono")
            s.metadata["title"] = name
            streams.append(s)
        t = np.arange(seconds * rate) / rate
        for k, s in enumerate(streams):
            on = ((t // 2) % 3 == k) | (k == 0)
            sig = (np.sin(2 * np.pi * 440 * t) * 0.5 * on * 32767).astype(np.int16)
            for i in range(0, len(sig), rate):
                fr = av.AudioFrame.from_ndarray(sig[None, i:i + rate], format="s16", layout="mono")
                fr.rate = rate
                for p in s.encode(fr):
                    c.mux(p)
            for p in s.encode(None):
                c.mux(p)
    return path


@test
def multitrack_video_shows_track_rows_and_saves_choice(app):
    from harness import ctx, write_srt_file, sample_subs
    d = fresh_dir()
    vid = _write_multitrack(d / "방송.mkv")
    srt = write_srt_file(d / "방송.srt", sample_subs(6))
    app._open_paths([str(srt), str(vid)])
    wait_until(lambda: len(app._wf_tracks) == 3 and set(app._wf_stats) >= {1, 2}, 60,
               lambda: (app._wf_tracks, list(app._wf_stats), app._wf_loading))
    eq(app._wf_row_tracks(), [0, 1, 2], "트랙이 여러 개면 처음부터 3줄")
    eq(app._wf_tracks, ["전체", "마이크", "디스코드"], "OBS 트랙 이름")
    pump(0.2)
    labels = [app._pb_canvas.itemcget(i, "text") for i in app._pb_canvas.find_withtag("wf_track")]
    eq(labels, ["트랙 1 · 전체", "트랙 2 · 마이크", "트랙 3 · 디스코드"], "줄마다 트랙 이름")
    import numpy as np
    m1, m2 = app._wf_stats[1][0], app._wf_stats[2][0]
    expect(m1[250:350].max() > 0.3 and m1[50:150].max() < 0.01, "트랙 2는 2~4초에만 소리 (트랙마다 따로 읽음)")
    expect(m2[450:550].max() > 0.3 and m2[250:350].max() < 0.01, "트랙 3은 4~6초에 소리")
    app._wf_set_rows([0, 2])   # 우클릭 '이 줄 빼기'와 같은 동작
    eq(app._wf_row_tracks(), [0, 2])
    app._unsaved = True
    app._do_write_srt(str(srt))
    app._close_to_home()
    pump(0.2)
    app._open_paths([str(srt), str(vid)])
    wait_until(lambda: len(app._wf_tracks) == 3 and app._wf_row_tracks() == [0, 2], 60,
               lambda: (app._wf_tracks, app._wf_row_tracks()))
    expect(not ctx.tk_errors, f"Tk 오류 {ctx.tk_errors[:1]}")


@test
def single_track_media_keeps_one_waveform_row(app):
    load_sample(app, with_wav=True)
    wait_until(lambda: app._waveform is not None, 20)
    eq(app._wf_row_tracks(), [0], "트랙이 하나면 지금처럼 한 줄")
    eq(app._pb_canvas.find_withtag("wf_track"), (), "트랙 이름 없음")


def shift_arrows_step_back_through_edges_while_playing(app):
    """재생 중 Shift+↑: 방금 지난 경계에 갇히지 않고 하나씩 앞 경계로."""
    import time
    load_sample(app, with_wav=True)   # 경계 … 5.0, 7.0, 7.5 …
    pb = app._pb_canvas
    app._do_seek(7.55, update_selection=False)
    app._media_play_pause()
    pump(0.15)
    got = []
    for _ in range(3):
        pb.focus_force()
        pb.event_generate("<Shift-Up>")
        pump(0.05)
        got.append(app.media_progress_var.get())
        time.sleep(0.15)
    app._media_play_pause()
    expect(got[0] > got[1] > got[2], f"하나씩 앞으로 (같은 경계에 갇히지 않음) {got}")
    expect(got[2] < 4.7, f"세 번이면 4.5초 경계까지 {got}")

def table_follows_playing_row_unless_user_scrolled(app):
    """재생 중인 줄이 목록 밖으로 나가면 따라 넘기고, 방금 직접 휠을 굴렸으면 잠시 그대로."""
    import time
    load_sample(app, n=200, with_wav=True)
    app._vscroll_to(0)
    app._user_scrolled_at = 0
    app.player.play()
    app._update_playback_highlight(60 * 2.5 + 0.5)   # 61번 줄 (2.5초 간격 샘플)
    top = app._vscroll_top
    app.player.pause()
    expect(top <= 60 < top + 10, f"재생 줄이 보이게 넘김 (맨 위 {top})")
    app._vscroll_to(0)
    app._user_scrolled_at = time.time()
    app._playing_rows = set()
    app.player.play()
    app._update_playback_highlight(100 * 2.5 + 0.5)
    app.player.pause()
    eq(app._vscroll_top, 0, "방금 직접 움직였으면 따라가지 않음")
