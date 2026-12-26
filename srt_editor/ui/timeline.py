"""미디어 패널: 재생바·파형·자막 줄·확대/스크롤·볼륨."""
import functools
import threading
import tkinter as tk

from .. import theme
from ..config import _load_config, _save_config
from ..srt_io import format_srt_time
from ..theme import ACCENT, ACCENT_HOVER, BG2, FG, FG_DIM, MEDIA_BG
from ..widgets import IconButton, PopupMenu, Tooltip, _mix, flat_button

VOL_MAX = 150   # 100% 넘으면 키운 소리로 재생


@functools.lru_cache(maxsize=1)
def _block_fonts():
    """타임라인 블록 글꼴 (자막, 작은 화자 이름)."""
    import os
    from PIL import ImageFont
    for regular, bold in (("C:/Windows/Fonts/malgun.ttf", "C:/Windows/Fonts/malgunbd.ttf"),
                          ("C:/Windows/Fonts/NanumGothic.ttf", "C:/Windows/Fonts/NanumGothicBold.ttf"),
                          ("C:/Windows/Fonts/gulim.ttc", "C:/Windows/Fonts/gulim.ttc"),
                          ("/System/Library/Fonts/AppleSDGothicNeo.ttc", "/System/Library/Fonts/AppleSDGothicNeo.ttc"),
                          ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                           "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc")):
        if os.path.exists(regular):
            return (ImageFont.truetype(regular, 12),
                    ImageFont.truetype(bold if os.path.exists(bold) else regular, 10))
    return ImageFont.load_default(12), ImageFont.load_default(10)


def _fit_block_text(text, font, width):
    """width(px)에 들어가게 자른 글자 (한 글자도 안 들어가면 빈 문자열)."""
    if width < 8 or not text:
        return ""
    if font.getlength(text) <= width:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.getlength(text[:mid] + "…") <= width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + "…" if lo else ""


class TimelineMixin:
    """미디어 패널: 재생바·파형·자막 줄·확대/스크롤·볼륨."""

    def _build_media_panel(self, parent):
        panel = tk.Frame(parent, bg=MEDIA_BG)
        panel.pack(fill="x", side="bottom")
        self.media_panel = panel
        self._media_panel = panel   # 스크롤 바인딩용

        tk.Frame(panel, bg="#111111", height=1).pack(fill="x")

        inner = tk.Frame(panel, bg=MEDIA_BG)
        inner.pack(fill="x", padx=14, pady=(6, 6))

        # ── 타임라인 행: 왼쪽 헤더(겹침 수, 파일명) + 재생바 ──
        tl_row = tk.Frame(inner, bg=MEDIA_BG)
        tl_row.pack(fill="x")
        self._track_hdr = tk.Canvas(tl_row, width=self._TRACK_HDR_W, height=100,
                                    bg=BG2, highlightthickness=1,
                                    highlightbackground="#111111")
        self._track_hdr.pack(side="left", fill="y")
        self._track_hdr_key = None
        self._track_hdr.bind("<Button-1>", self._track_hdr_click)
        self._track_hdr.bind("<Motion>", self._track_hdr_motion)

        self.lbl_media = tk.Label(self._track_hdr, text="",
                                  bg=BG2, fg=FG_DIM, font=(theme.FONT_FAMILY, 8),
                                  justify="left", anchor="nw",
                                  wraplength=self._TRACK_HDR_W - 14)
        self._set_media_label(None)

        def _add_row_and_defocus():
            self._tip("add")
            self._add_subtitle_here()
            self.focus_set()   # 스페이스바로 버튼이 재실행되는 것 방지

        def _split_and_defocus():
            self._tip("split")
            idx, pos = self._subtitle_idx_at_playhead()
            if idx is not None:
                self.split_subtitle_at(idx, pos)
            self.focus_set()

        # ── 파형 Canvas (100px) ────────────────
        self.media_progress_var = tk.DoubleVar(value=0)
        self._pb_canvas = tk.Canvas(tl_row, height=100, bg="#1B1B1B",
                                    highlightthickness=1,
                                    highlightbackground="#111111",
                                    highlightcolor=ACCENT,   # 키보드 포커스가 있을 때 테두리
                                    cursor="hand2")
        self._pb_canvas.pack(side="left", fill="x", expand=True)
        self._pb_dragging  = False
        self._waveform = None   # 10ms 조각별 (최대값, 제곱평균) 배열 쌍
        self._wf_loading   = False
        self._wf_tracks = []      # 미디어의 오디오 트랙 이름들 (2개 이상이면 파형을 트랙별 여러 줄로)
        self._wf_rows = [0]       # 파형 줄마다 보여 줄 트랙 번호
        self._wf_stats = {}       # 트랙 번호 → 파형 (0번은 _waveform)

        # 줌/스크롤 상태: _wf_zoom=1.0~10.0, _wf_offset=0.0~1.0 (좌측 비율)
        self._wf_zoom   = 1.0
        self._wf_offset = 0.0   # 보이는 구간의 시작 비율
        self._wf_num_lanes = self._WF_MIN_LANES   # 자막 줄 수
        self._wf_overlaps = []    # 겹친 구간 [(자막 번호, 시작, 끝)]

        self._pb_canvas.bind("<Shift-Up>",   lambda e: self._seek_edge(-1))
        self._pb_canvas.bind("<Shift-Down>", lambda e: self._seek_edge(1))
        self._pb_canvas.bind("<ButtonPress-1>",   self._pb_press)
        self._pb_canvas.bind("<B1-Motion>",        self._pb_drag)
        self._pb_canvas.bind("<ButtonRelease-1>", self._pb_release)
        self._pb_canvas.bind("<Configure>",       self._pb_configure)
        self._pb_canvas.bind("<Motion>",          self._wf_on_motion)
        self._pb_canvas.bind("<MouseWheel>",      self._wf_mousewheel)
        self._pb_canvas.bind("<Control-MouseWheel>", self._wf_zoom_wheel)
        self._pb_canvas.bind("<Alt-MouseWheel>",     self._wf_zoom_wheel)   # 프리미어: Alt+휠 확대·축소
        self._pb_canvas.bind("<Button-3>",           self._pb_right_click)
        # panel 생성 완료 후 모든 자식 위젯에 스크롤 바인딩
        self._pb_configure_job = None

        # ── 파형 스크롤바 ─────────────────────
        self._wf_hsb = tk.Canvas(inner, height=10, bg="#1B1B1B",
                                  highlightthickness=0, cursor="sb_h_double_arrow")
        self._wf_hsb.pack(fill="x", pady=(1, 0), padx=(self._TRACK_HDR_W + 2, 0))
        self._wf_hsb.bind("<ButtonPress-1>",   self._wf_hsb_press)
        self._wf_hsb.bind("<B1-Motion>",        self._wf_hsb_drag)
        self._wf_hsb.bind("<ButtonRelease-1>", self._wf_hsb_release)
        self._wf_hsb_dragging = False
        self._wf_hsb_drag_x0  = 0
        self._wf_hsb_off0     = 0.0

        # ── 컨트롤 행 (버튼 + 볼륨) ───────────
        ctrl = tk.Frame(inner, bg=MEDIA_BG, height=40)
        ctrl.pack(fill="x", pady=(5, 0))
        ctrl.pack_propagate(False)   # 가운데 재생 묶음(place)까지 들어가게 높이 고정
        self._build_ctx_keys(inner, MEDIA_BG)   # 그 아래: 지금 쓸 수 있는 단축키 한 줄

        # 자막 도구 (재생 위치 기준으로 나누기 / 추가)
        b_split = flat_button(ctrl, "나누기", _split_and_defocus, bg=MEDIA_BG)
        b_split.pack(side="left", padx=(4, 2))
        self._split_btn = b_split
        Tooltip(b_split, "재생 위치에서 자막 나누기  [S]", delay=400)
        b_merge = flat_button(ctrl, "병합", lambda: (self._tip("merge"), self.merge_selected(), self.focus_set()),
                              bg=MEDIA_BG)
        b_merge.pack(side="left", padx=(0, 2))
        Tooltip(b_merge, "선택한 자막 병합 (하나면 다음 자막과)  [M]", delay=400)
        self._merge_btn = b_merge
        b_add = flat_button(ctrl, "+ 자막", _add_row_and_defocus, bg=MEDIA_BG)
        b_add.pack(side="left")
        Tooltip(b_add, "재생 위치에 자막 추가  [Ctrl+A]", delay=400)
        self._add_btn = b_add
        b_del = flat_button(ctrl, "삭제", lambda: (self._tip("delete"), self._on_delete(), self.focus_set()), bg=MEDIA_BG,
                            icon="trash")
        b_del.pack(side="left", padx=(10, 0))
        Tooltip(b_del, "선택한 자막 삭제  [Ctrl+D]", delay=400)
        self._del_btn = b_del

        # 재생 묶음은 재생 바 정중앙에 고정, 시간 표시는 그 오른쪽에 붙임
        btn_group = tk.Frame(ctrl, bg=MEDIA_BG)
        btn_group.place(relx=0.5, rely=0.5, anchor="center")
        time_box = tk.Frame(ctrl, bg=MEDIA_BG)
        time_box.place(in_=btn_group, relx=1.0, rely=0.5, x=12, anchor="w")

        # 재생 컨트롤 — 도형을 직접 그린 아이콘 + 원형 재생 버튼
        self.btn_prev = IconButton(btn_group, "back", lambda: self._media_seek(-self._opt("seek_step")))
        self.btn_prev.pack(side="left", padx=1)
        self.btn_play = IconButton(btn_group, "play", lambda: (self._tip("play"), self._media_play_pause()), size=34,
                                   fg="white", circle=ACCENT, circle_hover=ACCENT_HOVER)
        self.btn_play.pack(side="left", padx=6)
        self.btn_next = IconButton(btn_group, "fwd", lambda: self._media_seek(+self._opt("seek_step")))
        self.btn_next.pack(side="left", padx=1)

        # 처음으로 버튼은 대칭 묶음 바깥 왼쪽에 (재생 버튼이 정중앙에 오도록)
        self.btn_stop = IconButton(ctrl, "start", self._media_stop)
        self.btn_stop.place(in_=btn_group, relx=0.0, rely=0.5, x=-6, anchor="e")

        # 현재 / 전체 시간 (재생 버튼 오른쪽)
        self.lbl_pos = tk.Label(time_box, text="0:00:00", bg=MEDIA_BG, fg=FG,
                                font=(theme.FONT_FAMILY, 9, "bold"), cursor="hand2")
        self.lbl_pos.pack(side="left")
        self.lbl_pos.bind("<Button-1>", self._copy_current_time)
        Tooltip(self.lbl_pos, "클릭: 현재 시간을 자막 타임스탬프 형식으로 복사", delay=400)
        tk.Label(time_box, text="/", bg=MEDIA_BG, fg="#7A7A7A",
                 font=(theme.FONT_FAMILY, 9)).pack(side="left", padx=3)
        self.lbl_dur = tk.Label(time_box, text="0:00:00", bg=MEDIA_BG, fg=FG_DIM,
                                font=(theme.FONT_FAMILY, 9))
        self.lbl_dur.pack(side="left")

        vol_frame = tk.Frame(ctrl, bg=MEDIA_BG)
        vol_frame.pack(side="right", padx=(0, 8))
        # 줌 컨트롤 — 주변 배경과 동일색, 테두리 없음
        zoom_wrap = tk.Frame(ctrl, bg=MEDIA_BG)
        zoom_wrap.pack(side="right", padx=(0, 10))
        tk.Label(zoom_wrap, text="확대", bg=MEDIA_BG, fg=FG_DIM, font=(theme.FONT_FAMILY, 9)).pack(side="left", padx=(0, 2))
        flat_button(zoom_wrap, "−", self._wf_zoom_out, bg=MEDIA_BG,
                    font=(theme.FONT_FAMILY, 10), padx=6, pady=2).pack(side="left")
        self.lbl_zoom = tk.Label(zoom_wrap, text="1×", bg=MEDIA_BG, fg=FG_DIM,
                                 font=(theme.FONT_FAMILY, 9), width=6)
        self.lbl_zoom.pack(side="left")
        flat_button(zoom_wrap, "+", self._wf_zoom_in, bg=MEDIA_BG,
                    font=(theme.FONT_FAMILY, 10), padx=6, pady=2).pack(side="left")

        # 재생 배속 (확대 왼쪽)
        self._speed_btn = flat_button(ctrl, "1배속", self._open_speed_menu, bg=MEDIA_BG,
                                      font=(theme.FONT_FAMILY, 9), padx=8, pady=2)
        self._speed_btn.pack(side="right", padx=(0, 6))
        Tooltip(self._speed_btn, "재생 속도 (음 높이 그대로)\n[ 느리게 · ] 빠르게", delay=400)

        self._vol_icon = IconButton(vol_frame, "vol2", fg=FG_DIM, size=24)
        self._vol_icon.pack(side="left", padx=(0, 4))
        self._vol_icon.bind("<Button-1>", self._toggle_mute)

        self._vol_canvas = tk.Canvas(vol_frame, width=80, height=18,
                                     bg=MEDIA_BG, highlightthickness=0,
                                     cursor="hand2")
        self._vol_canvas.pack(side="left")

        # 퍼센트는 볼륨 영역에 마우스를 올렸을 때만 보임 (자리는 유지)
        self._vol_pct = tk.Label(vol_frame, text="100%", bg=MEDIA_BG, fg=MEDIA_BG,
                                 font=(theme.FONT_FAMILY, 8), width=4, anchor="w")
        self._vol_pct.pack(side="left", padx=(4, 0))

        def _vol_hover(on):
            self._vol_pct.configure(fg=FG_DIM if on else MEDIA_BG)

        def _vol_leave(e, f=vol_frame):
            w = f.winfo_containing(*f.winfo_pointerxy())
            if w is None or not str(w).startswith(str(f)):
                _vol_hover(False)
        for w in (vol_frame, self._vol_icon, self._vol_canvas, self._vol_pct):
            w.bind("<Enter>", lambda e: _vol_hover(True), add="+")
            w.bind("<Leave>", _vol_leave, add="+")

        self._vol_var = 100
        self._vol_before_mute = 100
        self._vol_dragging = False

        self._vol_canvas.bind("<ButtonPress-1>",   self._vol_press)
        self._vol_canvas.bind("<B1-Motion>",        self._vol_drag)
        self._vol_canvas.bind("<ButtonRelease-1>", self._vol_release)
        self._vol_canvas.bind("<Configure>",       self._vol_redraw)
        self.after(100, self._vol_redraw)
        # 마지막으로 쓰던 음량 복원 (설정 파일에 자동 저장됨)
        self._vol_save_job = None
        try:
            saved_vol = int(_load_config().get("volume", 100))
        except Exception:
            saved_vol = 100
        self._set_volume(saved_vol, save=False)

        def _place_transport(e=None):
            """재생 묶음은 가운데에, 창이 좁으면 양옆 버튼과 겹치지 않게 비킨다."""
            w = ctrl.winfo_width()
            half = btn_group.winfo_reqwidth() / 2
            left = b_del.winfo_x() + b_del.winfo_width() + self.btn_stop.winfo_reqwidth() + 14 + half
            right = self._speed_btn.winfo_x() - time_box.winfo_reqwidth() - 20 - half
            dx = int(max(left, min(w / 2, right)) - w / 2)
            if dx != self._transport_dx:   # 넓은 창에서는 가운데 그대로 (끌 때마다 다시 놓지 않게)
                self._transport_dx = dx
                btn_group.place_configure(x=dx)
        self._transport_dx = 0
        ctrl.bind("<Configure>", lambda e: self.after_idle(_place_transport))

        for w in [panel, inner, tl_row, self.lbl_media, ctrl, btn_group]:
            w.bind("<Enter>", lambda e: None)

    # ── 파형 Canvas 헬퍼 ─────────────────────
    def _wf_view_range(self):
        """현재 줌/오프셋 기준 보이는 구간 (start_ratio, end_ratio) 반환."""
        zoom = max(1.0, getattr(self, "_wf_zoom", 1.0))
        off  = getattr(self, "_wf_offset", 0.0)
        span = 1.0 / zoom
        start = max(0.0, min(off, 1.0 - span))
        end   = start + span
        # offset을 clamp된 값으로 동기화
        self._wf_offset = start
        return start, end

    def _wf_ratio_to_x(self, ratio, cw):
        """전체 비율 → 현재 뷰 내 x픽셀."""
        start, end = self._wf_view_range()
        span = end - start
        if span <= 0:
            return 0
        return int((ratio - start) / span * cw)

    def _wf_x_to_ratio(self, x, cw):
        """현재 뷰 내 x픽셀 → 전체 비율."""
        start, end = self._wf_view_range()
        span = end - start
        return max(0.0, min(start + (x / cw) * span, 1.0))

    def _pb_configure(self, event=None):
        """창 크기 변경 시 디바운싱 — 100ms 내 추가 이벤트 없을 때만 redraw."""
        # 이미 새 크기로 그려둔 경우엔 다시 그리지 않는다
        if event is not None and getattr(self, "_pb_drawn_size", None):
            hl = int(self._pb_canvas.cget("highlightthickness"))
            dw, dh = self._pb_drawn_size
            if abs(event.width - dw) <= 2 * hl and abs(event.height - (dh + 2 * hl)) <= 2 * hl:
                return
        if self._pb_configure_job:
            try:
                self.after_cancel(self._pb_configure_job)
            except Exception:
                pass
        self._pb_configure_job = self.after(100, self._pb_invalidate)

    def _pb_invalidate(self):
        """파형 이미지 캐시를 무효화하고 전체 redraw."""
        self._wf_img_cache = None
        self._pb_redraw()

    _WF_MIN_LANES = 2     # 자막 줄은 늘 두 줄 (겹친 자막이 아래 줄로)
    _WF_ABS_MAX_LANES = 6   # 셋 이상 동시에 겹칠 때 늘어나는 상한 (넘으면 가장 덜 겹치는 줄에)
    _WF_LANE_H    = 24    # 자막 줄 하나의 높이
    _PB_BASE_CANVAS_H = 102   # 자막 1줄 기준 재생바 캔버스 높이
    _WF_ROW_EXTRA = 30        # 파형 줄(트랙)이 하나 늘 때마다 늘리는 높이
    _WF_MAX_ROWS = 3

    def _wf_row_tracks(self):
        """파형 줄마다 보여 줄 트랙 번호 (트랙이 하나면 [0])."""
        return list(self._wf_rows) if len(getattr(self, "_wf_tracks", ())) > 1 and self._wf_rows else [0]
    _TRACK_HDR_W = 86         # 재생바 왼쪽 헤더 너비

    def _compute_subtitle_lanes(self, cache):
        """자막마다 줄 번호를 정한다. 겹치지 않으면 첫 줄, 겹치면 빈 아래 줄.
        직접 끌어 옮긴 자막(subtitle["_lane"])은 그 줄을 지킨다.
        줄 수는 두 줄이 기본이고 동시에 겹치는 수만큼만 늘어나며, 편집 중에는 줄지 않는다.
        겹친 구간은 self._wf_overlaps에 남긴다. 반환: ({자막 번호: 줄}, 줄 수)"""
        EPS = 0.005
        items = sorted((t_s, t_e, i) for i, (t_s, t_e) in enumerate(cache) if t_s is not None and t_e is not None)
        pinned = {}
        for _, _, i in items:
            ln = self.subtitles[i].get("_lane") if i < len(self.subtitles) else None
            if isinstance(ln, int) and 0 <= ln < self._WF_ABS_MAX_LANES:
                pinned[i] = ln

        depth, ends, overlaps, last = 0, [], [], 0.0
        for t_s, t_e, i in items:   # 동시에 겹치는 최대 수, 겹친 구간
            ends = [e for e in ends if e > t_s + EPS] + [t_e]
            depth = max(depth, len(ends))
            if last > t_s + EPS:
                o_e = min(last, t_e)
                if overlaps and t_s <= overlaps[-1][2]:   # 이어지는 겹침은 하나로
                    overlaps[-1] = (*overlaps[-1][:2], max(overlaps[-1][2], o_e))
                else:
                    overlaps.append((i, t_s, o_e))
            last = max(last, t_e)
        self._wf_overlaps = overlaps
        n = min(self._WF_ABS_MAX_LANES, max(self._WF_MIN_LANES, depth, getattr(self, "_wf_num_lanes", 0),
                                            max(pinned.values(), default=0) + 1))

        waiting = [[] for _ in range(n)]   # 줄마다 앞으로 놓일 고정 자막 시작 시각 (뒤에서부터 꺼냄)
        for t_s, _, i in reversed(items):
            if i in pinned:
                waiting[pinned[i]].append(t_s)
        lanes, busy = {}, [0.0] * n   # busy: 줄마다 지금까지 놓인 자막의 끝
        for t_s, t_e, i in items:
            if i in pinned:
                ln = pinned[i]
                waiting[ln].pop()
            else:
                def clash(k):
                    nxt = waiting[k][-1] if waiting[k] else t_e
                    return max(0.0, busy[k] - t_s - EPS) + max(0.0, t_e - nxt - EPS)
                ln = min(range(n), key=lambda k: (clash(k), k))
            lanes[i] = ln
            busy[ln] = max(busy[ln], t_e)
        return lanes, n

    def _goto_next_overlap(self):
        """재생 위치 다음의 겹친 자막으로 이동 (끝이면 처음으로)."""
        if not self._wf_overlaps:
            return
        sel = getattr(self, "_selected_row_idx", None)
        cur = self._ts_cache[sel][0] if sel is not None and sel < len(self._ts_cache) else None
        cur = -1.0 if cur is None else cur
        idx = next((i for i, t_s, _ in self._wf_overlaps if t_s > cur + 0.0005), self._wf_overlaps[0][0])
        self._scroll_to_row(idx)
        self._select_row(idx)

    def _pb_redraw(self, event=None):
        c  = self._pb_canvas
        cw = c.winfo_width()
        ch = c.winfo_height()
        if cw <= 1:
            self.after(50, self._pb_redraw)
            return

        from PIL import Image, ImageDraw, ImageTk

        dur    = self.player.duration if self.player.duration > 0 else 0
        pos    = self.media_progress_var.get()
        start_r, end_r = self._wf_view_range()

        # dur=0이면 캐시에서 산출
        cache = getattr(self, "_ts_cache", [])
        if dur > 0:
            dur_ = dur
        else:
            ends = [t_e for _, t_e in cache if t_e is not None]
            dur_ = max(ends, default=0) or 1.0

        # ── 자막 줄 배정 ──────────────────────
        # 자막 시간이 바뀌어 ts_cache 객체가 새로 만들어졌을 때만 다시 계산한다
        # (재생헤드만 움직이는 매 프레임에는 캐시된 값을 씀)
        if getattr(self, "_wf_lanes_src", None) is cache:
            lanes     = self._wf_lanes
            num_lanes = self._wf_num_lanes
        else:
            lanes, num_lanes = self._compute_subtitle_lanes(cache)
            self._wf_lanes     = lanes
            self._wf_num_lanes = num_lanes
            self._wf_lanes_src = cache

        _span_v = end_r - start_r

        def _r2x(ratio, _cw):   # _wf_ratio_to_x와 같은 식 (매번 보이는 구간을 다시 구하지 않게)
            return int((ratio - start_r) / _span_v * _cw) if _span_v > 0 else 0

        _spk_colors = {}

        def _spk_col(spk):
            if not spk:
                return "#9A9A9A"
            if spk not in _spk_colors:
                _spk_colors[spk] = self._speaker_color(spk)
            return _spk_colors[spk]

        # ── 레이아웃 상수 ──────────────────────
        LANE_H = self._WF_LANE_H
        SUB_H  = LANE_H * num_lanes   # 자막 영역 전체 높이(겹치면 최대 3줄)
        GAP    = 1           # 자막/파형 구분선
        TICK_H = 16          # 하단 시간 눈금 영역

        # 겹치는 자막이 많아 레인이 늘어나도 파형이 보이는 높이는 항상
        # 일정하게 유지되도록, 늘어난 레인만큼 캔버스 전체 높이를 늘린다
        # (그렇지 않으면 파형 영역이 레인 수만큼 눌려서 거의 안 보이게 됨).
        # cache_key를 만들기 전에 확정해야 리사이즈된 높이로 이미지 캐시가
        # 올바르게 갱신된다.
        wf_rows = self._wf_row_tracks()
        target_ch = self._PB_BASE_CANVAS_H + (num_lanes - 1) * LANE_H + (len(wf_rows) - 1) * self._WF_ROW_EXTRA
        if int(float(c.cget("height"))) != target_ch:   # winfo_height는 테두리 때문에 항상 조금 달라 매 프레임 재배치됨
            # 재생바·트랙 헤더 높이를 함께 바꾸고 즉시 배치 (깜빡임 방지)
            c.configure(height=target_ch)
            hdr = getattr(self, "_track_hdr", None)
            if hdr is not None:
                hdr.configure(height=target_ch)
            self.update_idletasks()
            cw = c.winfo_width()
        ch = target_ch
        self._pb_drawn_size = (cw, ch)

        sub_top = 0
        sub_bot = SUB_H
        wf_top  = SUB_H + GAP
        wf_bot  = ch - TICK_H
        wf_h    = wf_bot - wf_top
        wf_mid  = wf_top + wf_h // 2   # 파형 중앙 (두 채널 경계)
        self._wf_sub_h = SUB_H   # 히트테스트 등 다른 곳에서도 참조
        self._draw_track_header(SUB_H, ch)

        # ── 캐시 키 ───────────────────────────
        cache_key = (cw, ch, round(self._wf_zoom, 4), round(self._wf_offset, 6),
                     (id(getattr(self, "_waveform", None)), tuple(wf_rows),
                      tuple(id(self._wf_stats.get(t)) for t in wf_rows)),
                     tuple((s.get("speaker",""), s.get("timestamp",""), s.get("text",""))
                            for s in (self.subtitles or [])),
                     round(dur_, 2),
                     self._wf_drag_key())   # 드래그 중엔 블록도 새 위치로 다시 그림

        cached = getattr(self, "_wf_img_cache", None)
        cache_hit = bool(cached and cached[0] == cache_key)

        head_x = _r2x(pos / dur if dur > 0 else 0, cw)

        if cache_hit:
            img_tk = cached[1]
        else:
            # 파형·눈금(아래쪽)은 자막이 바뀌어도 그대로라 따로 캐시해 두고 자막 줄만 다시 그림
            base_key = cache_key[:5] + (cache_key[6],)
            base = getattr(self, "_wf_base_cache", None)
            base_ok = bool(base and base[0] == base_key)
            img    = base[1].copy() if base_ok else Image.new("RGB", (cw, ch), "#1B1B1B")
            draw   = ImageDraw.Draw(img)

            # ── A. 자막 타임라인 행 ───────────
            # 배경
            draw.rectangle([0, sub_top, cw, sub_bot], fill="#262626")
            # 구분선
            draw.line([0, sub_bot, cw, sub_bot], fill="#111111", width=1)

            font, font_b = _block_fonts()
            # 줄 구분선
            for _lane_i in range(1, num_lanes):
                _ly = _lane_i * LANE_H
                draw.line([0, _ly, cw, _ly], fill="#111111", width=1)

            if cache and self.subtitles:
                drag = getattr(self, "_wf_sub_drag", None)
                for i, (t_s, t_e) in enumerate(cache):
                    if t_s is None or t_e is None:
                        continue
                    lane = lanes.get(i, 0)
                    if drag:
                        t_s, t_e, lane = self._wf_drag_pos(drag, i, t_s, t_e, lane)
                    r_s, r_e = t_s / dur_, t_e / dur_
                    if r_e < start_r or r_s > end_r:
                        continue
                    x1 = int(_r2x(max(r_s, start_r), cw))
                    x2 = int(_r2x(min(r_e, end_r), cw))
                    x2 = max(x1 + 2, x2)
                    ln_top = lane * LANE_H
                    ln_bot = ln_top + LANE_H

                    spk  = self.subtitles[i].get("speaker", "")
                    fill = _spk_col(spk)
                    # 화자 색을 옅게 깐 블록 + 앞쪽 진한 막대, 블록 사이는 어두운 틈
                    gap = 2 if x2 - x1 >= 10 else 1
                    draw.line([x1-1, ln_top+1, x1-1, ln_bot-2], fill="#141414")
                    draw.rectangle([x1, ln_top+1, x2-1-gap, ln_bot-2], fill=_mix("#262626", fill, 0.32))
                    draw.rectangle([x1, ln_top+1, min(x1+2, x2-1-gap), ln_bot-2], fill=fill)

                    # 화자 이름(작게) + 자막, 넘치면 '…'
                    x, ty = x1 + 7, ln_top + LANE_H // 2 - 1
                    right = x2 - 5
                    text = self.subtitles[i].get("text", "").replace("\n", " ").strip()
                    parts = [(spk or "미지정", font_b, _mix(fill, "#FFFFFF", 0.25)), (text, font, "#ECECEC")]
                    if text and font_b.getlength(parts[0][0]) + 4 + font.getlength(text[:3]) > right - x:
                        parts = parts[1:]   # 좁으면 이름 대신 자막 (화자는 색으로 구분)
                    for part, f, ink in parts:
                        part = _fit_block_text(part, f, right - x)
                        if not part:
                            break
                        draw.text((x, ty), part, fill=ink, font=f, anchor="lm")
                        if part.endswith("…"):
                            break
                        x += f.getlength(part) + 4

            played_wf = base[2] if base_ok else None
            if not base_ok:
                # ── B. 파형 (상단 채널 ↑ + 하단 채널 ↓) ──
                draw.rectangle([0, wf_top, cw, wf_bot], fill="#1B1B1B")
                row_h = wf_h // len(wf_rows)
                bands = []   # 줄마다 (위, 아래, 가운데, 파형)
                for r, t in enumerate(wf_rows):
                    top = wf_top + r * row_h
                    bot = wf_bot if r == len(wf_rows) - 1 else top + row_h
                    mid = (top + bot) // 2
                    bands.append((top, bot, mid, self._waveform if t == 0 else self._wf_stats.get(t)))
                    draw.line([0, mid, cw, mid], fill="#262626", width=1)   # 중앙 분리선
                    if r:
                        draw.line([0, top, cw, top], fill="#111111", width=1)   # 줄 구분선

                wf = getattr(self, "_waveform", None)
                if wf is not None:
                    import numpy as np
                    from ..waveform import columns
                    ys = np.arange(wf_top, wf_bot)[:, None]
                    on = np.zeros((wf_bot - wf_top, cw), bool)
                    for top, bot, mid, st in bands:
                        if st is None:
                            continue
                        # 보이는 구간을 초 단위로 잘라 10ms 조각에서 바로 계산 (확대해도 소리와 같은 자리)
                        col_amp = columns(st, start_r * dur_, end_r * dur_, cw)
                        px = (col_amp * ((bot - top) // 2 - 2)).astype(np.int32)
                        on |= (((ys >= mid - px) & (ys < mid)) |
                               ((ys >= mid + 1) & (ys < np.minimum(bot, mid + px + 1))))
                    region = np.asarray(img.crop((0, wf_top, cw, wf_bot))).copy()
                    region_p = region.copy()
                    region[on] = (0x6E, 0x6E, 0x6E)
                    region_p[on] = (0xA0, 0xA0, 0xA0)   # 재생된 부분 색 (재생선 왼쪽에만 따로 복사해 씀)
                    img.paste(Image.fromarray(region), (0, wf_top))
                    played_wf = Image.fromarray(region_p)

                elif dur_ > 0:
                    draw.rectangle([0, wf_mid-1, cw, wf_mid+1], fill="#5A5A5A")
                    played_wf = img.crop((0, wf_top, cw, wf_bot))
                    ImageDraw.Draw(played_wf).rectangle([0, wf_mid-1-wf_top, cw, wf_mid+1-wf_top], fill="#A0A0A0")

                # ── C. 시간 눈금 ─────────────────────
                if dur > 0:
                    span_sec = (end_r - start_r) * dur
                    for tick in [0.1, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600]:
                        if span_sec / tick <= self._WF_MAX_TICKS_ON_SCREEN:
                            tick_step = tick; break
                    else:
                        tick_step = 600
                    t = (int(start_r * dur / tick_step)) * tick_step
                    while t <= end_r * dur:
                        if t > dur: break
                        x = _r2x(t / dur, cw)
                        if 0 <= x <= cw:
                            draw.line([x, wf_bot, x, wf_bot+4], fill="#4C4C4C")
                            h_ = int(t//3600); m_ = int((t%3600)//60); s_ = int(t%60)
                            ms = int((t*10)%10)
                            lbl = (f"{m_}:{s_:02d}.{ms}" if tick_step < 1
                                   else f"{h_}:{m_:02d}:{s_:02d}" if h_
                                   else f"{m_}:{s_:02d}")
                            draw.text((x+3, wf_bot+2), lbl, fill="#A4A4A4")
                        t += tick_step
                self._wf_base_cache = (base_key, img.copy(), played_wf)

            if self._wf_overlaps:   # 겹친 구간은 파형 바탕을 밝게
                import numpy as np
                cols = np.zeros(cw, bool)
                for _, o_s, o_e in self._wf_overlaps:
                    if o_e / dur_ >= start_r and o_s / dur_ <= end_r:
                        x0 = max(0, _r2x(o_s / dur_, cw))
                        cols[x0:max(x0 + 1, _r2x(o_e / dur_, cw))] = True

                def _lighten(im):
                    a = np.asarray(im).copy()
                    a[:, cols] = np.maximum(a[:, cols], 0x40)
                    return Image.fromarray(a)
                img.paste(_lighten(img.crop((0, wf_top, cw, wf_bot))), (0, wf_top))
                if played_wf is not None:
                    played_wf = _lighten(played_wf)

            # 보이는 이미지(img_tk)는 '안 재생' 이미지에서 시작해, 재생선 왼쪽만 '재생됨' 이미지에서 복사해 온다
            img_tk = ImageTk.PhotoImage(img)
            plain = ImageTk.PhotoImage(img)
            if played_wf is not None:
                img_p = img.copy()
                img_p.paste(played_wf, (0, wf_top))
                played = ImageTk.PhotoImage(img_p)
            else:
                played = plain
            self._wf_img_cache = (cache_key, img_tk)
            self._wf_play_layers = {"img": img_tk, "plain": plain, "played": played, "x": -1,
                                    "y0": wf_top, "y1": wf_bot}
        self._wf_paint_played(img_tk, head_x)

        # ── Canvas 오버레이 ───────────────────
        # 배경(파형/자막 블록)이 캐시 히트이고 드래그 중도 아니라면 — 즉 이번
        # 호출이 순전히 재생헤드 이동(재생 중 매 프레임 폴링)뿐이라면 — 캔버스
        # 전체를 지우고 이미지·핸들을 통째로 다시 그리는 대신 재생헤드 좌표만
        # 옮긴다. 재생 중 초당 수십 번 호출되는 이 함수에서 매번 delete("all")
        # 후 전체 아이템을 재생성하는 것이 가장 큰 렉의 원인이었다.
        drag_active = getattr(self, "_wf_sub_drag", None) is not None
        overlay_key = (frozenset(getattr(self, "_selected_rows", ())), getattr(self, "_wf_link_hover", None))
        fast_path = (cache_hit and not drag_active
                     and getattr(self, "_wf_last_img", None) is img_tk
                     and getattr(self, "_wf_overlay_key", None) == overlay_key
                     and c.find_withtag("bgimg"))

        if fast_path:
            if dur > 0:
                c.coords("head_line", head_x, 0, head_x, ch)
                c.coords("head_poly", head_x-5, sub_top, head_x+5, sub_top, head_x, sub_top+7)
            return

        c.delete("all")
        c.create_image(0, 0, anchor="nw", image=img_tk, tags="bgimg")
        self._wf_last_img = img_tk
        self._wf_overlay_key = overlay_key

        # 재생 헤드
        if dur > 0:
            c.create_line(head_x, 0, head_x, ch, fill=ACCENT, width=2, tags=("head", "head_line"))
            c.create_polygon(head_x-5, sub_top, head_x+5, sub_top, head_x, sub_top+7,
                             fill=ACCENT, outline="", tags=("head", "head_poly"))

        # 파형 줄별 트랙 이름 (트랙이 여러 개일 때만)
        self._wf_row_area = (wf_top, wf_bot, len(wf_rows))
        if len(self._wf_tracks) > 1:
            row_h = (wf_bot - wf_top) // len(wf_rows)
            for r, t in enumerate(wf_rows):
                name = self._wf_tracks[t] if t < len(self._wf_tracks) else ""
                c.create_text(6, wf_top + r * row_h + 2, anchor="nw", tags="wf_track",
                              text=f"트랙 {t + 1}" + (f" · {name}" if name else ""),
                              fill="#B4B4B4", font=(theme.FONT_FAMILY, 8))

        # 드래그 핸들 (파형 영역 기준)
        if cache and self.subtitles:
            drag = getattr(self, "_wf_sub_drag", None)
            HW   = self._WF_HANDLE_W
            sel  = getattr(self, "_selected_rows", set())
            # 표시할 건 선택·드래그 중인 자막뿐 (나머지는 배경 이미지에 있음) — 전부 돌면 줄 이동마다 느려짐
            todo = set(sel)
            link_pair = ()   # 같이 움직이는 경계: [(줄, 'head_start'|'head_end')]
            if drag:
                todo.add(drag["idx"])
                todo.update(drag.get("group", {}))
                if drag["mode"] != "move" and drag.get("link") is not None:
                    other = "head_end" if drag["mode"] == "head_start" else "head_start"
                    link_pair = ((drag["idx"], drag["mode"]), (drag["link"], other))
            elif getattr(self, "_wf_link_hover", None):
                link_pair = self._wf_link_hover
            todo.update(i for i, _ in link_pair)
            link_idx = {i for i, _ in link_pair}
            for i in sorted(j for j in todo if 0 <= j < len(cache)):
                t_s, t_e = cache[i]
                if t_s is None or t_e is None:
                    continue
                ts, te, ln = t_s, t_e, lanes.get(i, 0)
                if drag:
                    ts, te, ln = self._wf_drag_pos(drag, i, ts, te, ln)
                r_s, r_e = ts / dur_, te / dur_
                if r_e < start_r or r_s > end_r:
                    continue
                x1 = _r2x(max(r_s, start_r), cw)
                x2 = max(x1+2, _r2x(min(r_e, end_r), cw))
                snapped_s = drag and drag["idx"]==i and drag["mode"]=="head_start"
                snapped_e = drag and drag["idx"]==i and drag["mode"]=="head_end"
                moving    = drag and drag["mode"] == "move" and i in drag.get("group", {})
                ln_top = ln * LANE_H
                ln_bot = ln_top + LANE_H
                if i in link_idx:   # 같이 움직이는 두 줄: 테두리 + 맞닿은 경계에 막대
                    c.create_rectangle(x1, ln_top+1, x2, ln_bot-1, outline=ACCENT, width=1)
                    bx = x1 if dict(link_pair)[i] == "head_start" else x2
                    c.create_rectangle(bx - 4, ln_top, bx + 5, ln_bot, fill=ACCENT, outline="", tags="link_bar")
                    if drag and drag["idx"] == i:
                        t0 = drag["t_s"] if drag["mode"] == "head_start" else drag["t_e"]
                        org = cache[i][0] if drag["mode"] == "head_start" else cache[i][1]
                        if abs(t0 - org) >= 0.005:   # 줄 바로 아래 보라 꼬리표로 옮긴 시간
                            tid = c.create_text(bx, ln_bot + 3, text=f"{t0 - org:+.2f}초", anchor="n",
                                                fill="#FFFFFF", font=(theme.FONT_FAMILY, 8), tags="link_delta")
                            bx0, by0, bx1, by1 = c.bbox(tid)
                            c.tag_lower(c.create_rectangle(bx0 - 4, by0 - 1, bx1 + 4, by1 + 1, fill=ACCENT,
                                                           outline="", tags="link_delta"), tid)
                    continue
                if not (moving or snapped_s or snapped_e or i in sel):
                    continue   # 나머지는 배경 이미지에 이미 그려짐
                if moving:
                    # 이동 중인 자막은 테두리로 강조
                    c.create_rectangle(x1, ln_top+1, x2, ln_bot-1,
                                       outline="#FFFFFF", width=1)
                elif i in sel:   # 선택된 자막
                    c.create_rectangle(x1, ln_top+1, x2, ln_bot-1, outline="#FFFFFF", width=2)
                # 크기 조절 핸들은 드래그 중에만 표시
                if snapped_s:
                    c.create_rectangle(x1, ln_top, x1+HW, ln_bot, fill="#FFFFFF", outline="")
                if snapped_e:
                    c.create_rectangle(x2-HW, ln_top, x2, ln_bot, fill="#FFFFFF", outline="")

        if getattr(self, "_wf_loading", False):
            c.create_text(cw//2, wf_top + (wf_bot-wf_top)//2,
                         text="파형 분석 중...", fill="#A4A4A4", font=(theme.FONT_FAMILY, 9))

        self._wf_hsb_redraw()

    def _wf_paint_played(self, img_tk, head_x):
        """재생선 왼쪽 파형을 '재생됨' 색으로 (바뀐 세로 띠만 복사해 가볍게)."""
        lay = getattr(self, "_wf_play_layers", None)
        if not lay or lay["img"] is not img_tk:
            return
        w = img_tk.width()
        new = max(0, min(int(head_x) + 1, w))
        old = max(0, lay["x"])
        if new == lay["x"]:
            return
        lo, hi = (old, new) if new > old else (new, old)
        if lo < hi:
            src = lay["played"] if new > old else lay["plain"]
            img_tk.tk.call(str(img_tk), "copy", str(src), "-from", lo, lay["y0"], hi, lay["y1"],
                           "-to", lo, lay["y0"])
        lay["x"] = new

    def _wf_hit_test(self, x, y):
        """재생바 자막 히트테스트.

        우선순위: 리사이즈 핸들 > 자막 바디 > 빈 타임라인.
        - 핸들: 두 자막이 맞닿아 핸들이 같은 위치에 겹치는 경우, 커서가 그
          자막의 '안쪽'(경계를 넘지 않은 쪽)에 있는 핸들을 우선한다.
          그 다음 가장 가까운 핸들이 이기고, 그래도 동률이면 z-index
          (리스트 뒤쪽 = 나중에 그려짐)가 높은 쪽이 이긴다.
        - 바디: 겹치는 자막이 여러 개면 z-index가 가장 높은 것을 우선 히트로
          반환하되, 겹치는 전체 스택도 함께 돌려줘 클릭 시 순환 선택에 쓴다.

        반환값:
            {"type": "handle", "idx": i, "mode": "head_start"/"head_end"} |
            {"type": "body", "idx": i, "stack": [...]} |
            {"type": "empty"}
        """
        LANE_H    = self._WF_LANE_H
        lanes     = getattr(self, "_wf_lanes", {})
        num_lanes = getattr(self, "_wf_num_lanes", 1)
        SUB_H = LANE_H * num_lanes
        if y > SUB_H:
            return {"type": "empty"}
        lane_idx = int(y // LANE_H)

        dur   = self.player.duration
        cache = getattr(self, "_ts_cache", [])
        if dur <= 0:
            ends = [t_e for _, t_e in cache if t_e is not None]
            dur = max(ends) if ends else 0

        if dur <= 0 or not cache or not self.subtitles:
            return {"type": "empty"}

        cw = self._pb_canvas.winfo_width()
        start_r, end_r = self._wf_view_range()
        HW = max(self._WF_HANDLE_W + 3, 7)

        # 현재 뷰포트에 보이는 자막들의 픽셀 범위 (커서가 있는 레인의
        # 자막만 대상으로 한다 — 겹쳐서 다른 줄에 그려진 자막은 제외)
        visible = []
        for i, (t_s, t_e) in enumerate(cache):
            if t_s is None or t_e is None:
                continue
            if lanes.get(i, 0) != lane_idx:
                continue
            r_s, r_e = t_s / dur, t_e / dur
            if r_e < start_r or r_s > end_r:
                continue
            x1 = self._wf_ratio_to_x(max(r_s, start_r), cw)
            x2 = self._wf_ratio_to_x(min(r_e, end_r), cw)
            visible.append((i, x1, x2))

        # 1순위: 리사이즈 핸들
        # 두 자막이 맞닿아 핸들이 같은 위치에 겹칠 때, 커서가 그 자막의
        # '안쪽'(경계를 아직 넘지 않은 쪽)에 있는 핸들을 우선 선택한다.
        # → 앞 자막의 끝 핸들을 잡으려는데 뒷 자막의 시작 핸들이 대신 잡히는
        #    문제를 방지. 그 다음 가장 가까운 핸들, 그래도 동률이면 z-index
        #    (인덱스 큰 쪽)가 승리한다.
        best_key = None
        best_hit = None
        for i, x1, x2 in visible:
            for mode, xh in (("head_start", x1), ("head_end", x2)):
                d = abs(x - xh)
                if d <= HW:
                    if mode == "head_end":
                        outside = 1 if x > xh else 0   # 경계 넘으면 바깥(다음 자막 쪽)
                    else:
                        outside = 1 if x < xh else 0   # 경계 못 미치면 바깥(이전 자막 쪽)
                    key = (outside, d, -i)   # 안쪽 우선 → 거리 우선 → z-index 큰 쪽 승리
                    if best_key is None or key < best_key:
                        best_key = key
                        best_hit = {"type": "handle", "idx": i, "mode": mode}
        if best_hit is not None:
            return best_hit

        # 2순위: 자막 바디 — 겹치는 모든 자막 중 z-index(인덱스) 높은 게 최상단
        stack = sorted((i for i, x1, x2 in visible if x1 <= x <= x2), reverse=True)
        if stack:
            return {"type": "body", "idx": stack[0], "stack": stack}

        # 3순위: 빈 타임라인
        return {"type": "empty"}

    def _wf_cycle_click(self, stack, default_idx):
        """겹친 자막 바디를 같은 위치에서 반복 클릭하면 z-index 역순으로 순환 선택."""
        stack = sorted(set(stack), reverse=True)   # z-index 높은 것부터
        if len(stack) <= 1:
            return default_idx
        last_stack = getattr(self, "_wf_last_click_stack", None)
        last_idx   = getattr(self, "_wf_last_click_idx", None)

        if last_stack == stack and last_idx in stack:
            pos = stack.index(last_idx)
            next_idx = stack[(pos + 1) % len(stack)]
        else:
            next_idx = stack[0]   # 새 위치 클릭 → 최상단(z-index 최상위)부터

        self._wf_last_click_stack = stack
        self._wf_last_click_idx   = next_idx
        return next_idx

    def _wf_update_link_hover(self, hit, ctrl):
        """Ctrl을 누른 채 붙은 경계 위에 있으면 같이 움직일 두 경계를 미리 보여 줌."""
        pair = None
        if ctrl and hit["type"] == "handle" and not getattr(self, "_wf_sub_drag", None):
            j = self._linked_edge(hit["idx"], "s" if hit["mode"] == "head_start" else "e")
            if j is not None:
                other = "head_end" if hit["mode"] == "head_start" else "head_start"
                pair = ((hit["idx"], hit["mode"]), (j, other))
        if pair != getattr(self, "_wf_link_hover", None):
            self._wf_link_hover = pair
            self._pb_redraw()

    def _on_ctrl_key_change(self, pressed):
        """마우스를 움직이지 않고 Ctrl만 눌렀다 떼도 연결 표시를 바로 갱신."""
        pos = getattr(self, "_wf_last_motion", None)
        pb = getattr(self, "_pb_canvas", None)
        if not pos or pb is None or pb.winfo_containing(*pb.winfo_pointerxy()) is not pb:
            if not pressed and getattr(self, "_wf_link_hover", None):
                self._wf_link_hover = None
                self._pb_redraw()
            return
        self._wf_update_link_hover(self._wf_hit_test(*pos), pressed)

    def _wf_on_motion(self, event):
        """마우스 위치에 따라 커서 변경 + hover 자막 추적."""
        hit = self._wf_hit_test(event.x, event.y)
        self._wf_last_motion = (event.x, event.y)
        self._wf_update_link_hover(hit, bool(event.state & 0x0004))
        if hit["type"] == "handle":
            self._wf_hovered_idx = hit["idx"]
            self._pb_canvas.configure(cursor="sb_h_double_arrow")
        elif hit["type"] == "body":
            self._wf_hovered_idx = hit["idx"]
            self._pb_canvas.configure(cursor="fleur")
        elif event.y <= getattr(self, "_wf_sub_h", 22):
            self._wf_hovered_idx = None
            self._pb_canvas.configure(cursor="tcross")
        else:
            self._wf_hovered_idx = None
            self._pb_canvas.configure(cursor="hand2")

    def _pb_press(self, event):
        if self._other_window_grab():
            self._wf_sub_drag = None
            self._pb_dragging = False
            return "break"
        self._pb_canvas.focus_set()   # 키보드 포커스 (Shift+↑/↓로 자막 경계 이동)
        x, y = event.x, event.y
        self._pb_press_x = x
        self._pb_press_y = y

        # ── 드래그 캡처: 이 프레스에서 확정된 타겟을 버튼을 뗄 때까지 고정한다.
        # 이후 _pb_drag/_pb_release는 hover가 아니라 여기서 만든 drag 상태
        # (self._wf_sub_drag)만 참조하므로, 드래그 중 커서가 다른 자막 위를
        # 지나가도 타겟이 바뀌지 않는다.
        hit = self._wf_hit_test(x, y)
        self._pb_ctrl_click = False

        if hit["type"] == "handle" and event.state & 0x0004:   # Ctrl+드래그: 붙은 옆 줄 경계도 함께 (클릭이면 선택 추가)
            self._start_handle_drag(hit["mode"], hit["idx"], link=True)
            self._wf_sub_drag["locked"] = self._opt("lock_timeline")
            self._wf_sub_drag["ctrl"] = True
            return

        if hit["type"] == "body" and event.state & 0x0004:   # Ctrl+클릭: 선택 추가/해제
            self._wf_sub_drag = None
            self._pb_dragging = False
            self._pb_ctrl_click = True
            self._toggle_select(hit["idx"])
            self._pb_redraw()
            return

        if hit["type"] == "handle":
            self._start_handle_drag(hit["mode"], hit["idx"])
            self._wf_sub_drag["locked"] = self._opt("lock_timeline")
            return

        if hit["type"] == "body":
            shift_lock = bool(event.state & 0x0001)   # Shift 키
            self._start_body_drag(hit["idx"], x, y, shift_lock, stack=hit["stack"])
            self._wf_sub_drag["locked"] = self._opt("lock_timeline")
            return

        # ── 빈 타임라인 / 파형 영역 → 재생 위치 스크럽 ──
        self._wf_sub_drag = None
        self._pb_dragging = True
        self._pb_canvas.configure(cursor="hand2")
        pos = self._pb_pos_from_x(x)
        self.media_progress_var.set(pos)
        self.lbl_pos.configure(text=self._fmt_time(pos))
        self._pb_redraw()

    def _start_handle_drag(self, mode, idx, link=False):
        """리사이즈 핸들 드래그 상태 초기화. 변경 전 상태를 여기서 찍어 두고,
        실제로 바뀐 경우에만 release에서 실행 취소 기록으로 확정한다."""
        cache = getattr(self, "_ts_cache", [])
        self._wf_sub_drag = {
            "undo_snap": self._snapshot(),
            "mode": mode, "idx": idx,
            "t_s": cache[idx][0],
            "t_e": cache[idx][1],
            "link": self._linked_edge(idx, "s" if mode == "head_start" else "e") if link else None,   # Ctrl: 붙은 옆 줄도 함께
        }
        self._pb_dragging = False
        self._pb_sub_click_idx = None
        self._pb_canvas.configure(cursor="sb_h_double_arrow")

    def _on_shift_key_change(self, event, pressed=None):
        """재생바에서 자막을 드래그하는 도중, 마우스를 움직이지 않고 Shift
        키만 눌렀다 떼도 미리보기(흰 박스)가 그 즉시(마우스 이동 없이도)
        목표 위치로 갱신되도록 한다. pressed=True/False로 명시적으로 호출."""
        drag = getattr(self, "_wf_sub_drag", None)
        if not drag or drag.get("mode") != "move":
            return
        drag["shift_lock"] = bool(pressed)
        if pressed:
            drag["t_s"] = drag["orig_t_s"]
            drag["t_e"] = drag["orig_t_e"]
        self._pb_redraw()

    def _start_body_drag(self, idx, x, y, shift_lock, stack=None):
        """자막 바디 드래그 시작: 좌우는 타이밍, 위아래는 줄 (Shift면 줄만)."""
        cache = getattr(self, "_ts_cache", [])
        lanes = getattr(self, "_wf_lanes", {})
        cur_lane = lanes.get(idx, 0)
        sel = getattr(self, "_selected_rows", set())
        members = sorted(sel) if idx in sel and len(sel) > 1 else [idx]   # 여러 개 선택돼 있으면 같이 이동
        group = {j: (cache[j][0], cache[j][1], lanes.get(j, 0)) for j in members
                 if j < len(cache) and cache[j][0] is not None and cache[j][1] is not None}
        group[idx] = (cache[idx][0], cache[idx][1], cur_lane)
        self._wf_sub_drag = {
            "group": group,
            "g_min": min(g[0] for g in group.values()),
            "g_max": max(g[1] for g in group.values()),
            "undo_snap": self._snapshot(),
            "mode": "move", "idx": idx,
            "t_s": cache[idx][0], "t_e": cache[idx][1],
            "orig_t_s": cache[idx][0], "orig_t_e": cache[idx][1],
            "press_x": x, "press_y": y,
            "orig_lane": cur_lane, "target_lane": cur_lane,
            "shift_lock": shift_lock,
            "stack": stack or [idx],
        }
        self._pb_dragging = False
        self._pb_sub_click_idx = idx
        self._pb_canvas.configure(cursor="fleur")
        self._pb_redraw()   # 마우스를 움직이기 전에도 즉시 미리보기(흰 박스)가 보이도록

    def _wf_drag_key(self):
        drag = getattr(self, "_wf_sub_drag", None)
        if not drag:
            return None
        return (drag["mode"], drag["idx"], round(drag.get("t_s") or 0, 3), round(drag.get("t_e") or 0, 3),
                drag.get("target_lane"), drag.get("link"), drag.get("shift_lock"))

    @staticmethod
    def _wf_drag_pos(drag, i, t_s, t_e, lane):
        """드래그 중인 자막 i의 미리보기 위치 (시작, 끝, 줄)."""
        group = drag.get("group")
        if drag["mode"] == "move" and group and i in group:
            os_, oe, ol = group[i]
            dt = drag.get("t_s", drag["orig_t_s"]) - drag["orig_t_s"]
            dl = drag.get("target_lane", drag["orig_lane"]) - drag["orig_lane"]
            return os_ + dt, oe + dt, ol + dl
        if drag["idx"] == i:
            return drag.get("t_s", t_s), drag.get("t_e", t_e), lane
        if drag.get("link") == i:   # 붙어 있던 옆 줄: 맞닿은 경계만 같이
            if drag["mode"] == "head_start":
                return t_s, max(t_s + 0.05, drag["t_s"]), lane
            return min(t_e - 0.05, drag["t_e"]), t_e, lane
        return t_s, t_e, lane

    def _pb_drag(self, event):
        drag = getattr(self, "_wf_sub_drag", None)
        if drag and drag.get("locked"):   # 설정: 타임라인 시간 잠금 (클릭 선택만 허용)
            return
        if drag:
            dur = self.player.duration
            if dur <= 0:
                return
            cw = self._pb_canvas.winfo_width()

            if drag["mode"] == "move":
                # 세로 위치로 목표 줄 계산
                num_lanes = max(1, getattr(self, "_wf_num_lanes", 1))
                target_lane = max(0, min(num_lanes - 1,
                                         int(event.y // self._WF_LANE_H)))
                lanes_g = [g[2] for g in drag["group"].values()]
                dl = target_lane - drag["orig_lane"]
                dl = max(-min(lanes_g), min(dl, num_lanes - 1 - max(lanes_g)))   # 묶음 전체가 줄 안에
                drag["target_lane"] = drag["orig_lane"] + dl

                # Shift 상태는 프레스 시점이 아니라 매 순간 실시간으로 확인한다.
                # (드래그 중간에 Shift를 누르거나 떼도 즉시 반영되도록)
                shift_now = bool(event.state & 0x0001)
                drag["shift_lock"] = shift_now   # release에서도 이 최신 상태를 그대로 씀

                if shift_now:
                    # Shift 드래그: 지금까지 옮긴 타이밍은 무시하고 드래그를
                    # "시작하기 전"의 원래 시간으로 되돌린 채 줄만 옮긴다.
                    drag["t_s"] = drag["orig_t_s"]
                    drag["t_e"] = drag["orig_t_e"]
                    self._pb_redraw()
                    return

                # 자막 전체 이동 — 길이는 고정. 다른 자막(줄이 달라도
                # 상관없이 전부 대상) 시작/끝점·재생헤드에 스냅한다.
                # 후보가 여러 개면 그중 가장 가까운 것에 붙는다.
                press_ratio = self._wf_x_to_ratio(drag["press_x"], cw)
                cur_ratio   = self._wf_x_to_ratio(event.x, cw)
                delta_sec   = (cur_ratio - press_ratio) * dur
                span = drag["orig_t_e"] - drag["orig_t_s"]
                new_s = drag["orig_t_s"] + delta_sec
                new_s = max(0.0, min(new_s, max(0.0, dur - span)))
                new_e = new_s + span

                idx = drag["idx"]
                span_sec_view = (1.0 / max(1.0, self._wf_zoom)) * dur
                snap_sec = span_sec_view * 8 / max(cw, 1)

                # 스냅 후보: 다른 모든 자막의 시작/끝점(줄 무관) + 재생헤드
                candidates = []
                for j, (js, je) in enumerate(self._ts_cache):
                    if j == idx or j in drag["group"]:
                        continue
                    if js is not None:
                        candidates.append(js)
                    if je is not None:
                        candidates.append(je)
                candidates.append(self.media_progress_var.get())

                # 시작점 또는 끝점 중 후보에 가장 가깝게 붙는 오프셋을 찾는다
                best_delta = None
                for c in candidates:
                    for edge in (new_s, new_e):
                        d = c - edge
                        if abs(d) < snap_sec and (best_delta is None or abs(d) < abs(best_delta)):
                            best_delta = d
                if best_delta is not None:
                    new_s += best_delta
                    new_e += best_delta
                if len(drag["group"]) > 1:   # 묶음 전체가 0초~끝 안에 있게
                    dt = new_s - drag["orig_t_s"]
                    dt = max(-drag["g_min"], min(dt, dur - drag["g_max"]))
                    new_s, new_e = drag["orig_t_s"] + dt, drag["orig_t_e"] + dt

                drag["t_s"] = new_s
                drag["t_e"] = new_e
                self._pb_redraw()
                return

            # 리사이즈(핸들 드래그) — 최소 길이 강제 + 인접 자막 경계·재생헤드 스냅
            # (다른 자막과 자유롭게 겹칠 수도 있음 — 스냅 범위 밖이면 그대로 이동)
            idx   = drag["idx"]
            cache = self._ts_cache
            t = max(0.0, self._wf_x_to_ratio(event.x, cw) * dur)
            # 스냅 임계값: 현재 뷰에서 8px에 해당하는 초
            span_sec = (1.0 / max(1.0, self._wf_zoom)) * dur
            snap_sec = span_sec * 8 / max(cw, 1)

            if drag["mode"] == "head_start":
                t = min(t, drag["t_e"] - self._MIN_SUB_DURATION)
                # 스냅 후보: 다른 자막의 끝점 + 재생 헤드
                snap_candidates = []
                for j, (js, je) in enumerate(cache):
                    if j == idx or je is None:
                        continue
                    if abs(je - t) < snap_sec:
                        snap_candidates.append(je)
                pos = self.media_progress_var.get()
                if abs(pos - t) < snap_sec:
                    snap_candidates.append(pos)
                if snap_candidates:
                    t = min(snap_candidates, key=lambda v: abs(v - t))
                drag["t_s"] = max(0.0, t)
            else:
                t = max(t, drag["t_s"] + self._MIN_SUB_DURATION)
                # 스냅 후보: 다른 자막의 시작점 + 재생 헤드
                snap_candidates = []
                for j, (js, je) in enumerate(cache):
                    if j == idx or js is None:
                        continue
                    if abs(js - t) < snap_sec:
                        snap_candidates.append(js)
                pos = self.media_progress_var.get()
                if abs(pos - t) < snap_sec:
                    snap_candidates.append(pos)
                if snap_candidates:
                    t = min(snap_candidates, key=lambda v: abs(v - t))
                drag["t_e"] = t

            self._pb_redraw()
            return
        if not self._pb_dragging:
            return
        pos = self._pb_pos_from_x(event.x)
        self.media_progress_var.set(pos)
        self.lbl_pos.configure(text=self._fmt_time(pos))
        self._pb_redraw()

    def _pb_release(self, event):
        if self._other_window_grab():
            return "break"
        drag      = getattr(self, "_wf_sub_drag", None)
        press_x   = getattr(self, "_pb_press_x", event.x)
        press_y   = getattr(self, "_pb_press_y", event.y)
        moved     = max(abs(event.x - press_x), abs(event.y - press_y))
        CLICK_THR = 5   # 이 픽셀 이하 이동이면 클릭으로 판정

        self._pb_canvas.configure(cursor="hand2")

        if drag:
            idx = drag["idx"]

            # 거의 안 움직였으면 → 클릭으로 판정 (타임스탬프/줄 변경 없음)
            if moved <= CLICK_THR:
                self._wf_sub_drag = None
                if drag.get("ctrl"):   # 경계 Ctrl+클릭: 선택 추가/해제
                    self._pb_ctrl_click = True
                    self._toggle_select(idx)
                    self._pb_redraw()
                elif drag["mode"] == "move" and event.state & 0x0001:   # Shift+클릭: 범위 선택
                    self._shift_select(idx)
                    self._pb_redraw()
                elif drag["mode"] == "move":
                    # 자막 바디 클릭 — 같은 위치를 다시 클릭하면 겹친 자막들을 순환 선택
                    # (재생 위치는 옮기지 않고 '선택'만 한다)
                    target_idx = self._wf_cycle_click(drag.get("stack") or [idx], idx)
                    if target_idx < len(self.subtitles):
                        self._select_row(target_idx, seek=False)
                    else:
                        self._pb_redraw()
                else:
                    cache = getattr(self, "_ts_cache", [])
                    t_s = cache[idx][0] if idx < len(cache) else None
                    if t_s is not None:
                        self._do_seek(t_s)
                    else:
                        self._pb_redraw()
                return

            # 실제 드래그 → 타임스탬프·줄 적용 (바뀐 경우에만 실행 취소 기록)
            changed = []
            targets = list(drag["group"]) if drag["mode"] == "move" else [idx]
            if drag["mode"] != "move" and drag.get("link") is not None:
                targets.append(drag["link"])
            for j in targets:
                if not (0 <= j < len(self.subtitles)):
                    continue
                t_s, t_e, lane = self._wf_drag_pos(drag, j, *self._ts_cache[j],
                                                   getattr(self, "_wf_lanes", {}).get(j, 0))
                if not (drag["mode"] == "move" and drag.get("shift_lock")):   # Shift: 줄만
                    new_ts = f"{format_srt_time(t_s)} --> {format_srt_time(t_e)}"
                    if self.subtitles[j].get("timestamp") != new_ts:
                        self.subtitles[j]["timestamp"] = new_ts
                        self._ts_cache[j] = (t_s, t_e)
                        changed.append(j)
                if drag["mode"] == "move" and lane != drag["group"][j][2]:
                    self.subtitles[j]["_lane"] = lane
                    for k, (k_s, k_e) in enumerate(self._ts_cache):   # 그 줄에 고정돼 있던 겹친 자막은 자동으로 비켜남
                        if k not in drag["group"] and self.subtitles[k].get("_lane") == lane \
                                and None not in (k_s, k_e) and k_s < t_e and t_s < k_e:
                            del self.subtitles[k]["_lane"]
                    changed.append(j)
            if changed:
                self._wf_lanes_src = None   # 줄 다시 배정
                self._commit_undo(drag["undo_snap"])
                self._unsaved = True
                if drag["mode"] in ("head_start", "head_end"):
                    self._tip("nudge")
                for j in set(changed):
                    self._redraw_slot_for(j)
            self._wf_sub_drag = None
            self._wf_img_cache = None   # 이미지 캐시 무효화
            self._pb_redraw()
            return

        self._pb_dragging = False
        if getattr(self, "_pb_ctrl_click", False):
            self._pb_ctrl_click = False
            return
        if not self.media_path:
            return
        self._do_seek(self._pb_pos_from_x(event.x))

    def _pb_right_click(self, event):
        """재생바 우클릭 — 자막 바디/핸들 위일 때만 자막 행과 동일한
        컨텍스트 메뉴(선택 포함)를 띄운다. (자막 추가·나누기는
        타임라인 아래 버튼)"""
        hit = self._wf_hit_test(event.x, event.y)

        if hit["type"] in ("handle", "body"):
            idx = hit["idx"]
            if idx not in getattr(self, "_selected_rows", set()):
                self._select_row(idx)
            self._show_context_menu(event, idx)
            return
        top, bot, n = getattr(self, "_wf_row_area", (0, 0, 1))
        if len(self._wf_tracks) > 1 and top <= event.y < bot:
            self._wf_track_menu(event, min(n - 1, int((event.y - top) // max(1, (bot - top) // n))))

    def _wf_track_menu(self, event, row):
        """파형 줄 우클릭: 이 줄에 보여 줄 트랙 고르기, 줄 추가·빼기."""
        rows = self._wf_row_tracks()
        menu = PopupMenu(self)
        for t, name in enumerate(self._wf_tracks):
            label = f"트랙 {t + 1}" + (f" · {name}" if name else "")
            menu.add_command(label=("✓ " if rows[row] == t else "    ") + label,
                             command=lambda t=t: self._wf_set_row_track(row, t))
        menu.add_separator()
        if len(rows) < min(self._WF_MAX_ROWS, len(self._wf_tracks)):
            spare = next(t for t in range(len(self._wf_tracks)) if t not in rows)
            menu.add_command(label="파형 줄 추가", command=lambda: self._wf_set_rows(rows + [spare]))
        if len(rows) > 1:
            menu.add_command(label="이 줄 빼기", command=lambda: self._wf_set_rows(rows[:row] + rows[row + 1:]))
        menu.tk_popup(event.x_root, event.y_root)

    def _wf_set_row_track(self, row, track):
        rows = self._wf_row_tracks()
        rows[row] = track
        self._wf_set_rows(rows)

    def _wf_set_rows(self, rows):
        """파형 줄 구성 바꾸기 (아직 안 읽은 트랙은 뒤에서 읽어 옴)."""
        self._wf_rows = list(rows)
        self._wf_img_cache = None
        self._pb_redraw()
        missing = [t for t in rows if t and t not in self._wf_stats]
        if missing and self.media_path:
            self._wf_load_tracks(self.media_path, missing)

    def _wf_load_tracks(self, path, tracks):
        """트랙별 파형을 별도 프로세스에서 읽어 옴."""
        def _worker():
            from ..waveform import extract_waveform, load_cached, save_cached
            out = {}
            try:
                need = []
                for t in tracks:
                    st = load_cached(path, t)
                    if st is None:
                        need.append(t)
                    else:
                        out[t] = st
                if need:
                    from concurrent.futures import ProcessPoolExecutor
                    import multiprocessing as _mp
                    with ProcessPoolExecutor(1, mp_context=_mp.get_context("spawn")) as ex:
                        for t in need:
                            out[t] = ex.submit(extract_waveform, path, t).result()
                            save_cached(path, out[t], t)
            except Exception:
                import traceback
                traceback.print_exc()

            def _apply():
                if self.media_path == path and out:
                    self._wf_stats.update(out)
                    self._wf_img_cache = None
                    self._pb_redraw()
            self.after(0, _apply)
        threading.Thread(target=_worker, daemon=True).start()

    # ── 헤더 (재생바 왼쪽: 겹친 자막 수, 파일명) ──
    def _draw_track_header(self, sub_h, ch):
        """'자막' · 겹침 수(누르면 다음 겹친 자막으로) · 파일명."""
        c = getattr(self, "_track_hdr", None)
        if c is None:
            return
        laps = len(self._wf_overlaps)
        key = (sub_h, ch, laps)
        if key == self._track_hdr_key:
            return
        self._track_hdr_key = key
        w = self._TRACK_HDR_W
        if int(c.cget("height")) != ch:
            c.configure(height=ch)
        # 파일명 레이블(창 항목)은 지우지 않고 위치만 옮긴다 — 지웠다 다시 붙이면 깜빡인다
        c.delete("hdr")
        c.create_text(10, 13, text="자막", anchor="w", fill=FG_DIM, font=(theme.FONT_FAMILY, 8), tags="hdr")
        c.create_text(10, 34, text=f"겹침 {laps}곳" if laps else "겹침 없음", anchor="w",
                      fill=FG if laps else FG_DIM, tags="hdr",
                      font=(theme.FONT_FAMILY, 8, "underline") if laps else (theme.FONT_FAMILY, 8))
        self._track_hdr_zones = [(0, 24, w + 2, 46, "overlap")] if laps else []
        c.create_line(0, sub_h + 1, w + 2, sub_h + 1, fill="#111111", tags="hdr")
        if not c.find_withtag("media"):
            c.create_window(8, sub_h + 7, window=self.lbl_media, anchor="nw", width=w - 12, tags="media")
        else:
            c.coords("media", 8, sub_h + 7)

    def _set_media_label(self, name=None):
        """트랙 헤더 파일명 (한 줄로 줄이고 전체 이름은 툴팁)."""
        import tkinter.font as tkfont
        if not getattr(self, "_media_tip", None):
            self._media_tip = Tooltip(self.lbl_media, "", delay=300)
        if not name:
            self.lbl_media.configure(text="미디어 없음", fg=FG_DIM)
            self._media_tip._text = ("음성/영상 파일을 창에 끌어다 놓거나\n"
                                     "파일 열기로 불러오세요 (mp3, mp4, wav 등)")
            return
        font = tkfont.Font(font=self.lbl_media.cget("font"))
        max_w = self._TRACK_HDR_W - 16
        short = name
        if font.measure(short) > max_w:
            while short and font.measure(short + "…") > max_w:
                short = short[:-1]
            short += "…"
        self.lbl_media.configure(text=short, fg=FG_DIM)
        self._media_tip._text = name

    def _track_hdr_zone(self, e):
        for x0, y0, x1, y1, action in getattr(self, "_track_hdr_zones", []):
            if x0 <= e.x <= x1 and y0 <= e.y <= y1:
                return action
        return None

    def _track_hdr_motion(self, e):
        self._track_hdr.configure(cursor="hand2" if self._track_hdr_zone(e) else "arrow")

    def _track_hdr_click(self, e):
        action = self._track_hdr_zone(e)
        if action == "overlap":
            self._goto_next_overlap()
        self.focus_set()   # 스페이스바가 다른 곳에 먹히지 않도록

    def _seek_edge(self, direction):
        """재생 위치를 앞(-1)/뒤(1)의 가장 가까운 자막 시작·끝으로 옮긴다. 시작이면 그 자막 선택."""
        if not self.media_path or not self.subtitles:
            return "break"
        pos = self.player.position if self.player.is_playing else self.media_progress_var.get()
        edges = sorted({t for t_s, t_e in self._ts_cache if t_s is not None and t_e is not None
                        for t in (t_s, t_e)})
        if direction > 0:
            target = next((t for t in edges if t > pos + 0.005), None)
        else:   # 재생 중엔 방금 지난 경계에 갇히지 않게 조금 더 앞에서 찾음
            back = 0.4 if self.player.is_playing else 0.005
            target = next((t for t in reversed(edges) if t < pos - back), None)
        if target is None:
            return "break"
        self._do_seek(target, update_selection=False)
        starts = [i for i, (t_s, _) in enumerate(self._ts_cache)
                  if t_s is not None and abs(t_s - target) < 0.0005]
        if starts:
            cur = getattr(self, "_selected_row_idx", None)
            idx = cur if cur in starts else starts[0]
            self._select_row(idx, seek=False)
            self._scroll_to_row(idx)
        dur = self.player.duration
        if dur > 0 and self._wf_zoom > 1.0:   # 확대 중이면 화면을 따라감
            start, end = self._wf_view_range()
            r = target / dur
            if not start <= r <= end:
                span = end - start
                self._wf_offset = max(0.0, min(r - span * 0.2, 1.0 - span))
                self._pb_redraw()
        return "break"

    def _do_seek(self, pos, update_selection=True):
        """지정 위치로 seek.
        update_selection=True(기본): 재생바 직접 이동 시, 해당 위치 자막을 선택으로 설정.
        update_selection=False: 내부 seek(재생/정지, 좌우키 등)에서 호출 시 현재 선택 자막을 변경하지 않음."""
        was_playing = self.player.is_playing
        self._review_stop_at = None   # 다른 곳으로 옮기면 '? 줄 듣기' 자동 멈춤 해제
        self.player.seek_to(pos)
        self.media_progress_var.set(pos)
        self.lbl_pos.configure(text=self._fmt_time(pos))

        new_rows = self._get_rows_at(pos)

        # 하이라이트 갱신
        if new_rows != self._playing_rows:
            changed = self._playing_rows.symmetric_difference(new_rows)
            self._playing_rows = new_rows
            for idx in changed:
                self._redraw_slot_for(idx)

        # 재생바 직접 이동 시에만 해당 자막을 선택으로 설정
        if update_selection and new_rows:
            anchor = min(new_rows)
            old_sel = set(self._selected_rows) | ({self._selected_row_idx} if self._selected_row_idx is not None else set())
            self._selected_rows = set(new_rows)
            self._selected_row_idx = anchor
            self._last_focused_idx = anchor
            for idx in old_sel.symmetric_difference(self._selected_rows):
                self._redraw_slot_for(idx)
            self._scroll_to_row(anchor)

        self._pb_redraw()
        if was_playing:
            self.btn_play.configure(text="⏸")
            self._start_progress_poll()

    def _wf_hsb_redraw(self):
        c = getattr(self, "_wf_hsb", None)
        if c is None: return
        cw = c.winfo_width(); ch = c.winfo_height()
        if cw <= 1: return
        c.delete("all")
        c.create_rectangle(0, 0, cw, ch, fill="#1B1B1B", outline="")
        if self._wf_zoom <= 1.0: return
        start, end = self._wf_view_range()
        x1 = int(start * cw)
        x2 = max(x1+12, int(end * cw))
        c.create_rectangle(x1, 1, x2, ch-1, fill="#4A4A4A", outline="#A4A4A4")

    def _wf_hsb_press(self, e):
        self._wf_hsb_dragging = True
        self._wf_hsb_drag_x0  = e.x
        self._wf_hsb_off0     = self._wf_offset

    def _wf_hsb_drag(self, e):
        if not self._wf_hsb_dragging: return
        cw = self._wf_hsb.winfo_width()
        if cw <= 1: return
        span = 1.0 / max(1.0, self._wf_zoom)
        self._wf_offset = max(0.0, min(self._wf_hsb_off0 + (e.x - self._wf_hsb_drag_x0) / cw, 1.0 - span))
        self._schedule_tl_redraw()

    def _wf_hsb_release(self, e):
        self._wf_hsb_dragging = False

    def _wf_mousewheel(self, e):
        # 파형 뷰 구간 이동 (재생 위치 무관)
        # 위 스크롤 → 앞, 아래 스크롤 → 뒤 / Shift: 5배 빠르게
        span  = 1.0 / max(1.0, self._wf_zoom)
        step  = span * 0.2 if (e.state & 0x1) else span * 0.03
        delta = -step if e.delta > 0 else step
        self._wf_offset = max(0.0, min(self._wf_offset + delta, 1.0 - span))
        self._schedule_tl_redraw()
        return "break"


    # 시간 눈금이 표시할 수 있는 가장 작은 단위(초). _pb_redraw의 눈금
    # 후보 목록[0.1, 0.5, 1, 2, ...]과 반드시 일치해야 한다.
    _WF_MIN_TICK_SEC = 0.1
    _WF_MAX_TICKS_ON_SCREEN = 24   # 한 화면에 보이는 눈금 최대 개수(_pb_redraw와 동일)

    def _wf_max_zoom(self):
        """더 확대해도 눈금 단위가 0.1초보다 더 세밀해지지 않는(=의미가
        없어지는) 지점을 기준으로 최대 확대 배율을 정수로 계산한다.
        고정된 배율(예: 128배) 대신, 미디어 길이에 따라 '한 틱당 길이'가
        일정 수준(0.1초) 이하로는 내려가지 않도록 동적으로 정한다."""
        dur = self.player.duration if self.player.duration > 0 else 0
        if dur <= 0:
            return 128
        min_span = self._WF_MIN_TICK_SEC * self._WF_MAX_TICKS_ON_SCREEN
        return max(1, int(round(dur / min_span)))

    def _wf_zoom_wheel(self, e):
        cw = self._pb_canvas.winfo_width()
        # 마우스 위치를 pivot으로
        pivot = self._wf_x_to_ratio(e.x, cw) if cw > 1 else None
        if e.delta > 0: self._wf_zoom_in(pivot=pivot)
        else:           self._wf_zoom_out(pivot=pivot)
        return "break"

    def _wf_zoom_in(self, pivot=None):
        old_zoom = self._wf_zoom
        self._wf_zoom = min(float(self._wf_max_zoom()), self._wf_zoom * 1.5)
        self._wf_adjust_offset(old_zoom, pivot)
        self._update_zoom_label()
        self._schedule_tl_redraw()

    def _wf_zoom_out(self, pivot=None):
        old_zoom = self._wf_zoom
        self._wf_zoom = max(1.0, self._wf_zoom / 1.5)
        self._wf_adjust_offset(old_zoom, pivot)
        self._update_zoom_label()
        self._schedule_tl_redraw()

    def _wf_adjust_offset(self, old_zoom, pivot=None):
        """줌 변경 후 pivot 비율이 같은 화면 위치에 유지되도록 offset 조정.
        pivot=None 이면 현재 재생 헤드 위치를 pivot으로 사용."""
        if pivot is None:
            dur = self.player.duration
            pivot = (self.media_progress_var.get() / dur) if dur > 0 else 0.5
        span = 1.0 / self._wf_zoom
        # pivot이 뷰에서 차지하던 상대 위치(0~1) 유지
        old_span  = 1.0 / max(1.0, old_zoom)
        rel = (pivot - self._wf_offset) / old_span if old_span > 0 else 0.5
        rel = max(0.0, min(rel, 1.0))
        new_offset = pivot - rel * span
        self._wf_offset = max(0.0, min(new_offset, 1.0 - span))

    def _update_zoom_label(self):
        z = self._wf_zoom
        try:
            # 10배 이상은 소수점 없이 (칸 밖으로 넘치지 않게)
            self.lbl_zoom.configure(text=f"{z:.0f}×" if z >= 10 or z == int(z) else f"{z:.1f}×")
        except Exception:
            pass

    def _pb_pos_from_x(self, x):
        cw  = self._pb_canvas.winfo_width()
        dur = self.player.duration if self.player.duration > 0 else 1
        return self._wf_x_to_ratio(x, cw) * dur

    # ── 볼륨 제어 (커스텀 Canvas 바) ──────────
    def _vol_redraw(self, event=None):
        """볼륨 바 Canvas 다시 그리기."""
        c = self._vol_canvas
        cw = c.winfo_width()
        ch = c.winfo_height()
        if cw <= 1:
            self.after(50, self._vol_redraw)
            return
        c.delete("all")
        v = self._vol_var          # 0~VOL_MAX
        filled = int(cw * v / VOL_MAX)
        x100 = int(cw * 100 / VOL_MAX)
        track_y = ch // 2

        # 트랙 배경 (라운드 효과는 rect로 근사)
        c.create_rectangle(0, track_y - 4, cw, track_y + 4,
                           fill="#444444", outline="", tags="track")
        # 채워진 부분 — ACCENT보다 약간 어두운 단일 색, 100% 넘은 부분은 주황
        if filled > 0:
            c.create_rectangle(0, track_y - 4, min(filled, x100), track_y + 4,
                               fill="#A8A8A8", outline="", tags="fill")
        if filled > x100:
            c.create_rectangle(x100, track_y - 4, filled, track_y + 4,
                               fill="#C0803A", outline="", tags="fill")
        c.create_line(x100, track_y - 6, x100, track_y + 6, fill="#888888", tags="track")
        # 핸들
        hx = max(6, min(filled, cw - 6))
        c.create_oval(hx - 6, track_y - 6, hx + 6, track_y + 6,
                      fill="white", outline="#555555", width=1, tags="handle")

    def _vol_from_x(self, x):
        cw = self._vol_canvas.winfo_width()
        v = max(0, min(VOL_MAX, int(x / cw * VOL_MAX)))
        return 100 if abs(v - 100) <= 3 else v   # 100%에 살짝 붙음

    def _vol_press(self, event):
        self._vol_dragging = True
        self._set_volume(self._vol_from_x(event.x))

    def _vol_drag(self, event):
        if not self._vol_dragging:
            return
        self._set_volume(self._vol_from_x(event.x))

    def _vol_release(self, event):
        self._vol_dragging = False
        self._set_volume(self._vol_from_x(event.x))

    def _set_volume(self, v, save=True):
        """볼륨 값(0~VOL_MAX) 반영: 플레이어·UI·아이콘 모두 갱신하고 설정에 저장."""
        v = max(0, min(VOL_MAX, v))
        boost_changed = (v > 100) != (getattr(self, "_vol_var", 100) > 100)
        if save:
            # 드래그 중 매 움직임마다 파일을 쓰지 않도록, 멈춘 뒤 한 번만 저장
            if getattr(self, "_vol_save_job", None):
                try:
                    self.after_cancel(self._vol_save_job)
                except Exception:
                    pass
            self._vol_save_job = self.after(400, self._save_volume)
        self._vol_var = v
        self.player._volume = v
        self._vol_pct.configure(text=f"{v}%")
        # 아이콘
        if v == 0:
            self._vol_icon.configure(text="🔇")
        elif v < 40:
            self._vol_icon.configure(text="🔉")
        else:
            self._vol_icon.configure(text="🔊")
        self._vol_redraw()
        # 재생 중이어도 끊김 없이 실시간으로 볼륨만 반영
        self.player.set_volume(v)
        if boost_changed and save:
            self._apply_play_source()   # 100% 경계를 넘으면 키운 소리로 바꿈

    def _save_volume(self):
        self._vol_save_job = None
        cfg = _load_config()
        if cfg.get("volume") != self._vol_var:
            cfg["volume"] = self._vol_var
            _save_config(cfg)

    def _mute_shortcut(self, event=None):
        """단축키 Ctrl+M: 음소거 켜기/끄기."""
        if isinstance(self.focus_get(), tk.Entry):
            return
        self._toggle_mute()
        return "break"

    def _toggle_mute(self, event=None):
        """볼륨 아이콘 클릭 → 음소거/복원 토글."""
        if self._vol_var > 0:
            self._vol_before_mute = self._vol_var
            self._set_volume(0)
        else:
            self._set_volume(self._vol_before_mute if self._vol_before_mute > 0 else 80)

    def _extract_waveform(self, path, src=None):
        """PyAV로 파형 추출 — UI 블로킹 없음. src: 실제로 읽을 소리 파일 (영상이면 뽑아 둔 mp3)."""
        is_video = src is not None and src != path
        src = src or path
        self._wf_loading = True
        self._waveform = None
        self._wf_tracks, self._wf_rows, self._wf_stats = [], [0], {}
        self._pb_redraw()

        def _worker():
            import traceback
            try:
                from ..waveform import extract_waveform, load_cached, save_cached, track_names
                pts = load_cached(src)
                if pts is None:
                    # 계산은 별도 프로세스에서 해 UI 스레드가 멈추지 않게 함
                    from concurrent.futures import ProcessPoolExecutor
                    import multiprocessing as _mp
                    with ProcessPoolExecutor(1, mp_context=_mp.get_context("spawn")) as ex:
                        pts = ex.submit(extract_waveform, src).result()
                    save_cached(src, pts)
                names = []
                if is_video:   # 영상만 트랙 목록 확인 (OBS 다중 트랙)
                    try:
                        names = track_names(path)
                    except Exception:
                        traceback.print_exc()

                def _apply():
                    if self.media_path == path:
                        self._waveform = pts
                        self._wf_loading   = False
                        self._wf_tracks = names
                        if len(names) > 1:
                            saved = [t for t in (getattr(self, "_wf_rows_saved", None) or []) if 0 <= t < len(names)]
                            self._wf_set_rows(saved[:self._WF_MAX_ROWS] or list(range(min(self._WF_MAX_ROWS, len(names)))))
                        self._pb_redraw()
                self.after(0, _apply)

            except Exception:
                traceback.print_exc()   # 콘솔에 오류 출력
                def _done():
                    self._wf_loading = False
                    self._pb_redraw()
                self.after(0, _done)

        threading.Thread(target=_worker, daemon=True).start()
