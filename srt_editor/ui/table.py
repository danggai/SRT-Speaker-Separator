"""자막 표(가상 스크롤 슬롯) 렌더링·선택·열 레이아웃."""
import re
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

from .. import theme
from ..srt_io import trim_text
from ..theme import ACCENT, BG, BG2, BG3, BORDER, FG, FG_DIM, FONT_MONO, ROW_HL
from ..widgets import DarkScrollbar, PopupMenu, SpeakerPicker, Tooltip, rounded_rect_image

_BR = " ↵ "   # 입력칸·목록에서 줄바꿈 표시
_CHECK_FG = "#E8C547"   # 확인 필요 줄 번호 색
_MORE = object()        # 화자 버튼 목록 끝의 "+N"


class SubtitleTableMixin:
    """자막 표(가상 스크롤 슬롯) 렌더링·선택·열 레이아웃."""

    def _rebuild_ts_cache(self):
        """subtitles의 타임스탬프를 float으로 미리 파싱해 캐시."""
        cache = []
        for sub in self.subtitles:
            ts = sub.get("timestamp", "")
            parts = ts.split("-->")
            if len(parts) == 2:
                t_s = self._ts_to_sec(parts[0])
                t_e = self._ts_to_sec(parts[1])
            else:
                t_s = t_e = None
            cache.append((t_s, t_e))
        self._ts_cache = cache


    # ── 자막 테이블 (가상 스크롤, 한 줄 카드) ─────────────
    # 컬럼: num / time(시작 + 길이) / content(가변) / speaker
    _WF_HANDLE_W = 5   # 파형 자막 핸들 너비(px)
    _MIN_SUB_DURATION = 0.05   # 리사이즈 시 강제되는 최소 자막 길이(초)
    _COL_IDS   = ["num", "time", "speaker"]
    _COL_DEF_W = {"num": 40, "time": 150, "speaker": 230}   # 번호 칸: 색 띠 + 4자리
    ROW_H      = 34   # 행 높이
    _CARD_X    = 0    # 행 좌우 여백
    _CARD_BG       = BG
    _CARD_SEL_BG   = ROW_HL
    _CARD_PLAY_BG  = "#2F2C36"       # 재생 중인 줄
    _CARD_CHECK_BG = "#2B2920"       # 확인 필요 줄
    _CHECK_NUM_EXTRA = 12            # ? 줄이 있으면 번호 칸을 이만큼 넓힘
    _TS_EDIT_W = 118  # 시간 편집 입력칸 하나의 너비
    _VSCROLL_BUF = 3  # 뷰포트 위아래로 미리 만들어둘 여분 행 수

    def _build_table(self, parent):
        right = ttk.Frame(parent)
        right.pack(fill="both", expand=True)

        self._col_w = dict(self._COL_DEF_W)
        self._drag_col = None
        self._drag_x0  = 0
        self._drag_w0  = 0

        # ── 헤더 Canvas ───────────────────────
        hdr_c = tk.Canvas(right, bg=BG2, height=28, highlightthickness=0)
        hdr_c.pack(fill="x")
        self._hdr_canvas = hdr_c
        self._build_search_bar(right, hdr_c)

        _titles = {"num": "", "time": "시간",
                   "content": "자막 내용", "speaker": "화자"}
        self._hdr_wins = {}
        for cid in list(self._COL_IDS) + ["content"]:
            lbl = tk.Label(hdr_c, text=_titles[cid],
                           bg=BG2, fg=FG_DIM,
                           font=(theme.FONT_FAMILY, 9, "bold"), anchor="w")
            win_id = hdr_c.create_window(0, 14, window=lbl, anchor="w",
                                         height=20, width=10)
            self._hdr_wins[cid] = (lbl, win_id)
        Tooltip(self._hdr_wins["time"][0], "줄을 선택한 뒤 시간을 클릭하면 편집", delay=400)

        hdr_c.bind("<Configure>",      lambda e: self._layout_header())
        hdr_c.bind("<Motion>",         self._hdr_motion)
        hdr_c.bind("<ButtonPress-1>",  self._hdr_press)
        hdr_c.bind("<B1-Motion>",      self._hdr_b1motion)
        hdr_c.bind("<ButtonRelease-1>",self._hdr_release)

        # ── 가상 스크롤 Canvas ────────────────
        container = tk.Frame(right, bg=BG)
        container.pack(fill="both", expand=True)

        self.canvas = tk.Canvas(container, bg=BG, highlightthickness=0, bd=0)
        self.vsb    = DarkScrollbar(container, command=self._vscroll_cmd)

        # 스크롤바는 _update_vsb로만 갱신 (캔버스는 늘 맨 위라 연결하면 스크롤바가 맨 위로 튐)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vsb.pack(side="right", fill="y")

        # 가상 스크롤 상태
        self._vscroll_top   = 0
        self._slot_data     = []
        self._slot_widgets  = []
        self._last_canvas_w = None   # 마지막 캔버스 (너비, 높이)
        self._layout_debounce_job = None

        self.canvas.bind("<Configure>",      self._on_canvas_configure)
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)
        # 캔버스 레벨 드래그 선택 (슬롯 경계를 넘어도 동작)
        self.canvas.bind("<ButtonPress-1>",   self._canvas_press)
        self.canvas.bind("<Double-Button-1>", self._canvas_double)
        self.canvas.bind("<Shift-Button-1>",  self._canvas_shift_press)
        self.canvas.bind("<Button-3>",        self._canvas_right_press)
        self.canvas.bind("<B1-Motion>",       self._canvas_drag_motion)
        self.canvas.bind("<ButtonRelease-1>", self._canvas_drag_end)
        self.canvas.bind("<Motion>", self._canvas_motion)
        self.canvas.bind("<Leave>", lambda e: self._set_canvas_cursor(""))
        self._drag_sel_active  = False   # 드래그 범위선택 진행 중
        self._drag_sel_anchor  = None    # 드래그 시작 자막 인덱스
        self._drag_autoscroll_job = None

        # 가상 스크롤용 더미 프레임 (scrollregion 설정 목적)
        # 실제 내용은 canvas window로 절대좌표 배치
        self._vport_frame = tk.Frame(self.canvas, bg=BG)
        self._vport_win   = self.canvas.create_window(
            (0, 0), window=self._vport_frame, anchor="nw", width=1, height=1)

        # 행 위젯 참조 (가상 스크롤 - 인덱스별 위젯 접근용 캐시)
        # _slot_widgets[슬롯] → 그림·입력칸 정보, _slot_data[슬롯] → 자막 인덱스
        self._row_widgets = []   # 하위호환: 사용하지 않음, 항상 []

    # ── 가상 스크롤 핵심 ─────────────────────

    def _vscroll_cmd(self, *args):
        self._user_scrolled_at = time.time()
        action = args[0]
        if action == "moveto":
            frac = float(args[1])
            n = len(self.subtitles)
            if n == 0:
                return
            new_first = int(frac * n * self.ROW_H // self.ROW_H)
            self._vscroll_later(new_first)
        elif action == "scroll":
            amount = int(args[1])
            unit   = args[2]
            if unit == "units":
                self._vscroll_to(self._vscroll_top + amount)
            elif unit == "pages":
                visible = max(1, self.canvas.winfo_height() // self.ROW_H)
                self._vscroll_to(self._vscroll_top + amount * visible)

    def _on_mousewheel(self, event):
        # 다른 창(분석·설정 등)이 떠 있으면 뒤의 자막이 스크롤되지 않게 무시
        try:
            if event.widget.winfo_toplevel() is not self or self._other_window_grab():
                return
        except Exception:
            pass
        # 재생바 패널 위면 seek, 그 외엔 자막 스크롤
        try:
            mp = self._media_panel
            if (mp.winfo_rooty() <= event.y_root
                    <= mp.winfo_rooty() + mp.winfo_height()):
                self._wf_mousewheel(event)
                return
        except Exception:
            pass
        delta = -1 if event.delta > 0 else 1
        self._user_scrolled_at = time.time()   # 직접 움직였으면 재생 따라가기를 잠시 멈춤
        self._vscroll_later((self._vscroll_top if self._vscroll_want is None else self._vscroll_want) + delta)

    _vscroll_want = None   # 다음에 그릴 첫 줄 (예약된 스크롤이 없으면 None)

    def _vscroll_later(self, first_idx):
        """몰려 들어온 스크롤은 마지막 위치만 한 번 그린다."""
        first = self._vscroll_want is None
        self._vscroll_want = max(0, min(first_idx, len(self.subtitles) - 1))
        if first:
            self.after_idle(self._vscroll_flush)

    def _vscroll_flush(self):
        want, self._vscroll_want = self._vscroll_want, None
        if want is not None:
            self._vscroll_to(want)

    def _vscroll_to(self, first_idx, offset_y=None):
        """first_idx 행을 맨 위에 표시하도록 스크롤."""
        self._vscroll_want = None
        n = len(self.subtitles)
        if n == 0:
            return
        first_idx = max(0, min(first_idx, n - 1))
        if first_idx == self._vscroll_top:
            return
        self._vscroll_top = first_idx
        self._ensure_slots()
        self._fill_slots(first_idx)

        total_h = n * self.ROW_H
        ch = max(1, self.canvas.winfo_height())
        top_frac = (first_idx * self.ROW_H) / total_h
        bot_frac = min(1.0, top_frac + ch / total_h)
        self.vsb.set(top_frac, bot_frac)

    def _needed_slots(self):
        """현재 캔버스 높이 기준 필요한 슬롯 수."""
        ch = self.canvas.winfo_height()
        if ch <= 1:
            ch = 600
        return (ch // self.ROW_H) + self._VSCROLL_BUF * 2 + 2

    def _ensure_slots(self):
        """필요한 수만큼 슬롯을 확보."""
        needed = self._needed_slots()
        while len(self._slot_widgets) < needed:
            self._create_slot()

    def _create_slot(self):
        """빈 카드(행) 한 세트를 자막 캔버스에 직접 그린다 (줄마다 창을 두면 창 크기 조절이 느려짐)."""
        slot_idx = len(self._slot_widgets)
        c = self.canvas
        t = f"s{slot_idx}"
        card_bg = self._CARD_BG
        c.create_rectangle(0, 0, 0, 0, fill=card_bg, outline="", tags=(t, t + "card"), state="hidden")
        c.create_line(0, 0, 0, 0, fill="#2E2E2E", tags=(t, t + "div"), state="hidden")   # 줄 아래 구분선
        c.create_rectangle(0, 0, 0, 0, fill="#1A1A1A", outline=ACCENT, width=2,
                           tags=(t, t + "box"), state="hidden")   # 선택한 줄의 자막 칸
        c.create_text(0, 0, text="", anchor="e", fill=FG_DIM, font=(theme.FONT_FAMILY, 8),
                      tags=(t, t + "num"), state="hidden")   # 줄 번호 (번호 칸 오른쪽 정렬)
        c.create_text(0, 0, text="", anchor="w", fill=_CHECK_FG, font=(theme.FONT_FAMILY, 9, "bold"),
                      tags=(t, t + "chk"), state="hidden")   # 확인 필요 표시 (번호 칸 왼쪽)
        c.create_rectangle(0, 0, 0, 0, fill="", outline="",
                           tags=(t, t + "bar"), state="hidden")   # 화자 색 띠
        c.create_text(0, 0, text="", anchor="w", fill="#ECECEC",
                      font=(theme.FONT_FAMILY, 9, "bold"), tags=(t, t + "tlbl"), state="hidden")
        c.create_text(0, 0, text="", anchor="w", fill=FG_DIM,
                      font=(theme.FONT_FAMILY, 8), tags=(t, t + "dur"), state="hidden")
        c.create_text(0, 0, text="", anchor="w", fill=FG,
                      font=(theme.FONT_FAMILY, 10), tags=(t, t + "txt"), state="hidden")
        # 화자 버튼: 선택된 버튼 + 이름 글자 (버튼마다 항목을 두면 넘기기가 느림)
        c.create_image(0, 0, anchor="nw", tags=(t, "pill", t + "psel"), state="hidden")
        for key in ("ptA", "ptB"):
            c.create_text(0, 0, text="", anchor="w", fill=FG_DIM, tags=(t, "pill", t + key), state="hidden")
        c.create_text(0, 0, text="", tags=(t, "pill", t + "pselt"), state="hidden")

        wi = {"_ts_editing": False, "_txt_editing": False, "pill_values": [], "pill_w": [],
              "_paint": {}, "_ic": {}, "tag": t}

        def _entry(**kw):
            return tk.Entry(c, relief="flat", highlightthickness=1, **kw)

        # 입력칸은 편집할 때만 나타난다 (평소엔 창이 없음)
        ts_s_var, ts_e_var, txt_var = tk.StringVar(), tk.StringVar(), tk.StringVar()
        ts_kw = dict(bg="#1A1A1A", fg=FG, insertbackground=FG, font=(FONT_MONO, 9),
                     highlightbackground=BORDER, highlightcolor=ACCENT)
        ts_s = _entry(textvariable=ts_s_var, **ts_kw)
        ts_e = _entry(textvariable=ts_e_var, **ts_kw)
        txt_e = _entry(textvariable=txt_var, bg="#1A1A1A", fg="#FFFFFF", insertbackground=FG,
                       font=(theme.FONT_FAMILY, 10), highlightbackground="#1A1A1A",
                       highlightcolor="#1A1A1A")
        wi.update(ts_s=ts_s, ts_s_var=ts_s_var, ts_e=ts_e, ts_e_var=ts_e_var,
                  content=txt_e, txt_var=txt_var)
        for key in ("ts_s", "ts_e", "content"):
            wi[key + "_win"] = c.create_window(0, 0, window=wi[key], anchor="nw",
                                               width=1, height=1, state="hidden")

        def _ts_commit(s=slot_idx):
            wi2 = self._slot_widgets[s]
            # 편집 시작 때 고정한 자막에 저장 (스크롤로 슬롯 매핑이 바뀌어도 안전)
            di = wi2.get("_edit_di")
            if di is None or di < 0:
                di = self._slot_data[s] if s < len(self._slot_data) else -1
            if di < 0 or di >= len(self.subtitles):
                return
            sv = wi2["ts_s_var"].get().strip()
            ev = wi2["ts_e_var"].get().strip()
            self._ts_style(wi2["ts_s"], sv); self._ts_style(wi2["ts_e"], ev)
            if self._ts_valid(sv) and self._ts_valid(ev):
                new_ts = f"{sv} --> {ev}"
                if self.subtitles[di].get("timestamp", "") != new_ts:
                    self._push_undo()
                    self.subtitles[di]["timestamp"] = new_ts
                    self._unsaved = True
                    if hasattr(self, "_ts_cache") and di < len(self._ts_cache):
                        self._ts_cache[di] = (self._ts_to_sec(sv), self._ts_to_sec(ev))
                        self._wf_lanes_src = None   # 겹침이 바뀌었을 수 있음
            wi2["_edit_di"] = None

        def _ts_key(e, s=slot_idx):
            wi2 = self._slot_widgets[s]
            self._ts_style(wi2["ts_s"], wi2["ts_s_var"].get())
            self._ts_style(wi2["ts_e"], wi2["ts_e_var"].get())

        def _ts_focus_out(e, s=slot_idx, f=_ts_commit):
            f()
            # 시작↔종료 입력칸 사이 이동이 아니면 편집 종료 (포커스가 옮겨간 뒤 판단)
            self.after_idle(lambda: self._ts_edit_end_if_left(s))

        for ent in (ts_s, ts_e):
            ent.bind("<Return>",     lambda e: (self.focus_set(), "break")[1])   # 확정 → FocusOut에서 저장
            ent.bind("<FocusOut>",   _ts_focus_out)
            ent.bind("<KeyRelease>", _ts_key)
            ent.bind("<FocusIn>",    lambda e, s=slot_idx: self._slot_focus_in(s))

        def _txt_focus_out(e, s=slot_idx):
            if not self._slot_widgets[s].get("_txt_editing"):   # Tab 등으로 이미 저장·종료한 칸
                return
            self._slot_save_text(s)
            self._txt_edit_end(s)

        txt_e.bind("<FocusOut>", _txt_focus_out)
        txt_e.bind("<Return>",   lambda e, s=slot_idx: self._txt_commit(s))   # 확정: 바로 저장 (이어 누른 키가 먼저 처리돼도 안 사라지게)
        # 교정 흐름: 편집 중에 소리 다시 듣기, 저장하고 다음·이전 줄 편집으로
        txt_e.bind("<Control-space>", lambda e, s=slot_idx: self._txt_replay(s))
        txt_e.bind("<Tab>",           lambda e, s=slot_idx: self._txt_jump(s, 1))
        txt_e.bind("<Control-Return>", lambda e, s=slot_idx: self._txt_jump(s, 1))
        txt_e.bind("<Shift-Tab>",     lambda e, s=slot_idx: self._txt_jump(s, -1))
        txt_e.bind("<Down>",          lambda e, s=slot_idx: self._txt_jump(s, 1, True))
        txt_e.bind("<Up>",            lambda e, s=slot_idx: self._txt_jump(s, -1, True))
        txt_e.bind("<Shift-Return>", lambda e: self._txt_insert_br(e.widget))
        for key in ("BackSpace", "Delete", "Left", "Right"):   # 줄바꿈 표시(3글자)를 한 글자처럼
            txt_e.bind(f"<{key}>", lambda e, k=key: None if e.state & 0x0005 else self._txt_br_key(e.widget, k))
        txt_e.bind("<Escape>",       lambda e, s=slot_idx: self._txt_cancel(s))
        txt_e.bind("<FocusIn>",  lambda e, s=slot_idx: self._slot_focus_in(s))

        self._slot_data.append(-1)
        self._slot_widgets.append(wi)

    # ── 자막 캔버스 클릭 ─────────────────────
    def _slot_at(self, e):
        """이벤트 위치의 슬롯 번호 (없으면 -1)."""
        s = int(self.canvas.canvasy(e.y) // self.ROW_H)
        return s if 0 <= s < len(self._slot_data) and self._slot_data[s] >= 0 else -1

    def _col_at(self, x):
        for cid, (cx, cw) in self._get_col_positions().items():
            if cx <= x < cx + cw:
                return cid
        return None

    def _other_window_grab(self):
        """설정 창처럼 다른 창이 입력을 잡고 있으면 True."""
        grab = self.grab_current()
        return grab is not None and grab.winfo_toplevel() is not self

    def _canvas_press(self, e):
        """화자 버튼 → 지정 / 자막 칸 → 편집 / 선택된 자막의 시간 → 편집 / 그 외 → 선택."""
        if self._other_window_grab():
            return "break"
        self._canvas_pressed = True
        s = self._slot_at(e)
        if s < 0:
            self._canvas_drag_start(e)
            return
        # 편집을 연 클릭은 "break"로 끝내 전역 클릭 처리가 포커스를 뺏지 않게 함
        pi = self._pill_at(s, self.canvas.canvasx(e.x), self.canvas.canvasy(e.y))
        if pi is not None:
            self._tip("speaker")
            self._blur_all_entries()
            self._slot_pill_click(s, pi)
            return "break"
        di = self._slot_data[s]
        col = self._col_at(e.x)
        if (col == "time" and di == getattr(self, "_selected_row_idx", None)
                and len(getattr(self, "_selected_rows", set())) <= 1):
            self._tip("edge")
            self._ts_edit_start(s)
            return "break"
        if col == "content" and not (e.state & 0x4):
            self._txt_edit_start(s, e.x)
            self._drag_sel_anchor = None
            # 이어지는 드래그로 입력칸 글자를 선택
            ent = self._slot_widgets[s]["content"]
            x0 = self.canvas.coords(self._slot_widgets[s]["content_win"])[0]
            self._txt_drag = (ent, ent.index("insert"), x0)
            return "break"
        self._slot_click(s, e)
        self._drag_sel_anchor = di
        self._drag_sel_active = False

    def _canvas_double(self, e):
        if self._other_window_grab():
            return "break"
        s = self._slot_at(e)
        if s >= 0 and self._col_at(e.x) == "time":
            self._tip("edge")
            self._ts_edit_start(s)
            return "break"

    def _close_other_edits(self, keep_slot):
        """다른 줄에 열린 시간·자막 편집칸을 저장하고 닫는다."""
        for s, wi in enumerate(self._slot_widgets):
            if s == keep_slot or not (wi.get("_ts_editing") or wi.get("_txt_editing")):
                continue
            if wi.get("_txt_editing"):
                self._slot_save_text(s)
                self._txt_edit_end(s)
            if wi.get("_ts_editing"):
                wi["_ts_editing"] = False
                self.canvas.itemconfigure(wi["ts_s_win"], state="hidden")
                self.canvas.itemconfigure(wi["ts_e_win"], state="hidden")
                di = self._slot_data_idx(s)
                if 0 <= di < len(self.subtitles):
                    self._paint_slot(s, di, self._get_col_positions(),
                                     max(self.canvas.winfo_width(), 100))

    def _canvas_shift_press(self, e):
        if self._other_window_grab():
            return "break"
        s = self._slot_at(e)
        if s >= 0:
            self._slot_shift_click(s)

    def _canvas_right_press(self, e):
        if self._other_window_grab():
            return "break"
        s = self._slot_at(e)
        if s >= 0:
            self._slot_right_click(s, e)

    def _txt_edit_start(self, slot_idx, x=None):
        """자막 칸 클릭 → 그 자리에 입력칸을 띄워 편집."""
        wi = self._slot_widgets[slot_idx]
        ent = wi["content"]
        if self.focus_get() is not ent:
            self._blur_all_entries()   # 다른 편집칸 내용 먼저 저장
        self._close_other_edits(slot_idx)
        wi["_txt_editing"] = True
        self._apply_col_to_slot(slot_idx, self._get_col_positions(),
                                max(self.canvas.winfo_width(), 100))
        self.update_idletasks()   # 입력칸이 나타난 뒤 포커스
        ent.focus_set()
        if x is not None:
            ent.icursor(f"@{int(x - self.canvas.coords(wi['content_win'])[0])}")

    def _edit_selected_text(self, event=None):
        """Enter: 선택한 줄의 자막 내용 입력칸으로 바로 들어가 편집 (커서는 끝에)."""
        if isinstance(self.focus_get(), tk.Entry) or getattr(self, "_tut", None):
            return
        idx = getattr(self, "_selected_row_idx", None)
        if idx is None or not (0 <= idx < len(self.subtitles)):
            return
        self._scroll_to_row(idx)
        slot = self._find_slot(idx)
        if slot < 0:
            return
        self._txt_edit_start(slot)
        self._slot_widgets[slot]["content"].icursor("end")
        return "break"

    def _txt_commit(self, slot_idx):
        """편집 중 Enter: 그 자리에서 저장하고 편집을 끝낸 뒤 포커스를 표로."""
        if self._slot_widgets[slot_idx].get("_txt_editing"):
            self._slot_save_text(slot_idx)
            self._txt_edit_end(slot_idx)
        self.focus_set()
        return "break"

    @staticmethod
    def _txt_insert_br(ent):
        """Shift+Enter: 커서 위치에 줄바꿈 삽입."""
        if ent.selection_present():
            ent.delete("sel.first", "sel.last")
        ent.insert("insert", _BR)
        return "break"

    @staticmethod
    def _txt_br_key(ent, key):
        """커서가 줄바꿈 표시에 닿아 있으면 통째로 지우거나 건너뜀."""
        if ent.selection_present():
            return None
        text, pos = ent.get(), ent.index("insert")
        for m in re.finditer(re.escape(_BR), text):
            a, b = m.start(), m.end()
            if key == "BackSpace" and a < pos <= b or key == "Delete" and a <= pos < b:
                ent.delete(a, b)
                ent.icursor(a)
                return "break"
            if key == "Left" and a < pos <= b:
                ent.icursor(a)
                return "break"
            if key == "Right" and a <= pos < b:
                ent.icursor(b)
                return "break"
        return None

    def _txt_editing_idx(self, slot_idx):
        di = self._slot_widgets[slot_idx].get("_edit_di")
        return di if di is not None and di >= 0 else self._slot_data_idx(slot_idx)

    def _txt_replay(self, slot_idx):
        """편집 중 Ctrl+Space: 편집은 그대로 두고 이 줄 소리만 다시 들려줌."""
        di = self._txt_editing_idx(slot_idx)
        if 0 <= di < len(self.subtitles):
            self._play_line(di)
        return "break"

    def _txt_jump(self, slot_idx, delta, keep_at_edge=False):
        """편집 중 Tab·↓·Ctrl+Enter(다음), Shift+Tab·↑(이전): 저장하고 옆 줄 편집으로 넘어가 그 줄을 재생."""
        di = self._txt_editing_idx(slot_idx)
        if keep_at_edge and not (0 <= di + delta < len(self.subtitles)):   # 첫·끝 줄에서 ↑↓는 편집 유지
            return "break"
        self._slot_save_text(slot_idx)
        self._txt_edit_end(slot_idx)
        nxt = di + delta
        if not (0 <= di < len(self.subtitles)) or not (0 <= nxt < len(self.subtitles)):
            self.focus_set()
            return "break"
        self._select_row(nxt, seek=False)
        self._scroll_to_row(nxt)
        slot = self._find_slot(nxt)
        if slot < 0:
            self.focus_set()
            return "break"
        self._txt_edit_start(slot)
        self._slot_widgets[slot]["content"].icursor("end")
        self._play_line(nxt)
        return "break"

    def _txt_cancel(self, slot_idx):
        """편집 중 Esc: 고친 내용은 버리고 표로 돌아감."""
        wi = self._slot_widgets[slot_idx]
        di = self._txt_editing_idx(slot_idx)
        if 0 <= di < len(self.subtitles):
            orig = self.subtitles[di].get("text", "").replace("\n", _BR)
            wi["txt_var"].set(orig)
            wi["_txt_shown"] = orig
        wi["_edit_di"] = None
        self._txt_edit_end(slot_idx)   # 편집 상태를 먼저 끝내 포커스가 빠질 때 저장되지 않게
        self.focus_set()
        return "break"

    def _txt_edit_end(self, slot_idx):
        wi = self._slot_widgets[slot_idx]
        if not wi.get("_txt_editing"):
            return
        wi["_txt_editing"] = False
        self.canvas.itemconfigure(wi["content_win"], state="hidden")
        di = self._slot_data_idx(slot_idx)
        if 0 <= di < len(self.subtitles):
            self._paint_slot(slot_idx, di, self._get_col_positions(),
                             max(self.canvas.winfo_width(), 100))

    # ── 슬롯 이벤트 핸들러 ───────────────────

    def _slot_data_idx(self, slot_idx):
        if slot_idx < len(self._slot_data):
            return self._slot_data[slot_idx]
        return -1

    def _slot_click(self, slot_idx, event=None):
        """좌클릭: 단독 선택 (Ctrl이면 토글)."""
        di = self._slot_data_idx(slot_idx)
        if di < 0:
            return
        if event and (event.state & 0x4):   # Ctrl
            self._toggle_select(di)
        else:
            self._select_row(di)
        self._blur_all_entries()

    def _slot_right_click(self, slot_idx, event):
        """우클릭: 해당 행 선택 후 컨텍스트 메뉴 표시."""
        di = self._slot_data_idx(slot_idx)
        if di < 0:
            return
        # 선택 안 된 행이면 단독 선택, 이미 선택된 행이면 다중 선택 유지
        if di not in getattr(self, "_selected_rows", set()):
            self._select_row(di)
        self._show_context_menu(event, di)

    def _show_context_menu(self, event, anchor_idx):
        """자막 행 컨텍스트 메뉴."""
        def make_menu(parent=None):
            return PopupMenu(self)

        menu = make_menu()

        sel = sorted(getattr(self, "_selected_rows", set()) or {anchor_idx})
        n   = len(sel)
        s   = f" ({n}개)" if n > 1 else ""

        # ── 편집 ──────────────────────────────
        menu.add_command(label=f"잘라내기{s}",
                         accelerator="Ctrl+X",
                         command=lambda: self._on_cut(None))
        menu.add_command(label=f"복사{s}",
                         accelerator="Ctrl+C",
                         command=lambda: self._on_copy(None))
        clips = self._clipboard if isinstance(self._clipboard, list) else (
                [self._clipboard] if self._clipboard else [])
        menu.add_command(
            label=f"붙여넣기" + (f" ({len(clips)}개)" if clips else ""),
            accelerator="Ctrl+V",
            state="normal" if clips else "disabled",
            command=lambda: self._on_paste(None))
        menu.add_separator()

        # ── 행 추가/삭제 ──────────────────────
        menu.add_command(label="위에 행 추가",
                         command=lambda: self.add_row(after_idx=anchor_idx - 1))
        menu.add_command(label="아래에 행 추가",
                         command=lambda: self.add_row(after_idx=anchor_idx))
        menu.add_separator()
        menu.add_command(label="병합" + (s if n > 1 else " (다음 자막과)"),
                         accelerator="M",
                         state="normal" if n > 1 or anchor_idx + 1 < len(self.subtitles)
                         else "disabled",
                         command=lambda: self.merge_selected())
        menu.add_command(label=f"삭제{s}",
                         accelerator="Del",
                         command=lambda: self._on_delete())
        menu.add_separator()
        fill = self._fill_targets()
        empty = fill and not any((self.subtitles[i].get("text") or "").strip() for i in fill)
        menu.add_command(label=("이 구간 자동 자막" if empty else "이 구간 다시 받아 적기")
                         + (f" ({len(fill)}개)" if len(fill) > 1 else ""),
                         accelerator="T",
                         state="normal" if fill and self.media_path else "disabled",
                         command=self._fill_text)
        menu.add_separator()

        # ── 화자 변경 ─────────────────────────
        if self.speakers:
            spk_menu = make_menu(menu)
            spk_menu.add_command(label="(없음)",
                                 accelerator="`",
                                 command=lambda: self._ctx_set_speaker(""))
            spk_menu.add_separator()
            for i, spk in enumerate(self.speakers):
                spk_menu.add_command(
                    label=f"{spk}",
                    accelerator=str(i+1) if i < 9 else "",
                    foreground=self._speaker_color(spk),
                    activeforeground=self._speaker_color(spk),
                    command=lambda s=spk: self._ctx_set_speaker(s))
            menu.add_cascade(label=f"화자 변경{s}", menu=spk_menu)

        menu.tk_popup(event.x_root, event.y_root)

    def _ctx_set_speaker(self, val):
        """컨텍스트 메뉴에서 화자 설정 — 다중 선택 일괄 적용."""
        targets = self._selected_targets()
        if not targets:
            return
        self._push_undo()
        for idx in targets:
            if idx < len(self.subtitles):
                self._set_line_speaker(idx, val)
                self._redraw_slot_for(idx)
        self._unsaved = True
        self._refresh_speaker_counts()
        self._update_check_count()
        # 재생바(타임라인)의 자막 색상도 즉시 반영 — 그렇지 않으면 재생/이동
        # 등 다른 동작을 해야 뒤늦게 갱신되는 것처럼 보였다.
        self._wf_img_cache = None
        self._pb_redraw()

    def _slot_shift_click(self, slot_idx):
        """Shift+클릭: anchor부터 현재까지 범위 선택."""
        di = self._slot_data_idx(slot_idx)
        if di >= 0:
            self._shift_select(di)

    def _shift_select(self, di):
        """기준 줄부터 di까지 범위 선택 (표·타임라인 Shift+클릭 공용)."""
        anchor = getattr(self, "_selected_row_idx", None)
        if anchor is None:
            self._select_row(di)
            return
        lo, hi = min(anchor, di), max(anchor, di)
        old = set(self._selected_rows) | {anchor}
        self._selected_rows = set(range(lo, hi + 1))
        self._selected_row_idx = anchor
        self._last_focused_idx = di
        # 변경된 슬롯만 재렌더
        for idx in old.symmetric_difference(self._selected_rows):
            self._redraw_slot_for(idx)

    # ── Canvas 레벨 드래그 범위 선택 ───────────
    def _canvas_y_to_idx(self, y):
        """캔버스 Y 좌표 → 자막 인덱스. 범위 밖이면 클램프."""
        idx = self._vscroll_top + int(y // self.ROW_H)
        return max(0, min(idx, len(self.subtitles) - 1))

    def _canvas_drag_start(self, event):
        """캔버스 빈 공간 클릭 시 드래그 선택 시작 준비."""
        # 슬롯 위젯 위 클릭이면 슬롯 핸들러가 처리 — 여기서는 anchor만 기억
        if not self.subtitles:
            return
        # 드래그 도중 편집 중이던 Entry가 남아있으면 슬롯 재매핑 시 엉뚱한
        # 행에 저장될 수 있으므로, 드래그 시작 시 바로 포커스를 풀어 커밋한다.
        self._blur_all_entries()
        self._drag_sel_anchor = self._canvas_y_to_idx(event.y)
        self._drag_sel_active = False   # motion 이 일어날 때 활성화

    def _canvas_drag_motion(self, event):
        """드래그 중 Y 좌표로 범위 선택 갱신 + 경계 자동 스크롤."""
        txt = getattr(self, "_txt_drag", None)
        if txt is not None:
            self._txt_drag_select(event, *txt)
            return
        if self._drag_sel_anchor is None or not self.subtitles:
            return
        if not self._drag_from_main(event):
            self._canvas_drag_end(event)
            return
        self._drag_sel_active = True
        anchor = self._drag_sel_anchor
        cur    = self._canvas_y_to_idx(event.y)
        lo, hi = min(anchor, cur), max(anchor, cur)
        new_sel = set(range(lo, hi + 1))

        if new_sel != self._selected_rows or self._selected_row_idx != anchor:
            old = set(self._selected_rows)
            self._selected_rows    = new_sel
            self._selected_row_idx = anchor
            self._last_focused_idx = cur
            for idx in old.symmetric_difference(new_sel):
                self._redraw_slot_for(idx)

        # 경계 자동 스크롤
        ch = self.canvas.winfo_height()
        margin = self.ROW_H
        if event.y < margin and self._vscroll_top > 0:
            self._vscroll_to(self._vscroll_top - 1)
            self._schedule_autoscroll(-1)
        elif event.y > ch - margin:
            self._vscroll_to(self._vscroll_top + 1)
            self._schedule_autoscroll(+1)
        else:
            self._cancel_autoscroll()

    def _drag_from_main(self, event):
        """메인 자막 영역에서 시작했고 다른 창이 위에 없을 때만 드래그 선택 허용."""
        if not getattr(self, "_canvas_pressed", False):
            return False
        grab = self.grab_current()
        if grab is not None and grab.winfo_toplevel() is not self:
            return False
        try:
            over = self.winfo_containing(event.x_root, event.y_root)
        except (KeyError, tk.TclError):
            over = None
        return over is None or over.winfo_toplevel() is self

    def _txt_drag_select(self, event, ent, anchor, x0):
        """자막 칸을 누른 채 끌면 입력칸 글자를 선택."""
        try:
            if self.focus_get() is not ent:
                return
            cur = ent.index(f"@{int(event.x - x0)}")
            ent.icursor(cur)
            if cur == anchor:
                ent.selection_clear()
            else:
                ent.selection_range(min(anchor, cur), max(anchor, cur))
        except tk.TclError:
            self._txt_drag = None

    def _canvas_drag_end(self, event):
        self._txt_drag = None
        self._canvas_pressed = False
        self._drag_sel_active = False
        self._drag_sel_anchor = None
        self._cancel_autoscroll()

    def _schedule_autoscroll(self, direction):
        """드래그 중 경계에서 100ms마다 한 행씩 자동 스크롤."""
        self._cancel_autoscroll()
        def _tick():
            if self._drag_sel_active:
                self._vscroll_to(self._vscroll_top + direction)
                self._drag_autoscroll_job = self.after(100, _tick)
        self._drag_autoscroll_job = self.after(100, _tick)

    def _cancel_autoscroll(self):
        if self._drag_autoscroll_job:
            self.after_cancel(self._drag_autoscroll_job)
            self._drag_autoscroll_job = None

    def _toggle_select(self, idx):
        """Ctrl+클릭: 해당 행 선택/해제 토글."""
        if idx in self._selected_rows:
            self._selected_rows.discard(idx)
            if self._selected_row_idx == idx:
                self._selected_row_idx = next(iter(self._selected_rows), None)
        else:
            self._selected_rows.add(idx)
            self._selected_row_idx = idx
            self._last_focused_idx = idx
        self._redraw_slot_for(idx)

    def _slot_save_text(self, slot_idx):
        wi = self._slot_widgets[slot_idx]
        # 편집을 시작한 시점에 고정해둔 자막 인덱스를 우선 사용.
        # (드래그/스크롤로 슬롯 매핑이 바뀌어도 항상 처음 편집하던 자막에
        #  저장되도록 하여, 다른 행에 텍스트가 잘못 저장/복제되는 문제 방지)
        di = wi.get("_edit_di")
        if di is None or di < 0:
            di = self._slot_data_idx(slot_idx)
        if di < 0 or di >= len(self.subtitles):
            return
        val = trim_text(re.sub(r" ?↵ ?", "\n", wi["txt_var"].get()))
        if self.subtitles[di].get("text", "") != val:
            self._push_undo()   # 실제로 바뀐 경우에만 undo 스냅샷 기록
            self._learn_fixes([(self.subtitles[di].get("text", ""), val)])
            self.subtitles[di]["text"] = val
            self._unsaved = True
            if hasattr(self, "_pb_redraw"):
                self._pb_redraw()   # 타임라인 블록 글자도 바로
        wi["_edit_di"] = None

    def _slot_focus_in(self, slot_idx):
        di = self._slot_data_idx(slot_idx)
        if di < 0:
            return
        wi = self._slot_widgets[slot_idx]
        # 지금 이 슬롯이 가리키는 자막 인덱스를 편집 시작 시점 값으로 고정.
        wi["_edit_di"] = di

        # ⚠ 핵심 수정: 가상 스크롤 구조상 이 슬롯(화면 자리)은 방금 전까지
        # 전혀 다른 자막을 보여주고 있었을 수 있다. _fill_slots/_redraw_slot_for는
        # "지금 포커스된 Entry는 덮어쓰지 않는다"는 가드가 있는데, 이 FocusIn
        # 콜백이 실행되는 시점엔 이미 포커스가 이 Entry로 넘어와 있으므로 그
        # 가드에 걸려 새 자막의 실제 텍스트로 채워지지 않고 이전 자막의 텍스트가
        # 그대로 남아있게 된다. 그 상태로 편집/저장하면 엉뚱한 자막에 이전 자막의
        # 내용이 복제 저장되는 문제가 생긴다. 그래서 편집을 "시작하는" 이 시점에는
        # 가드를 우회하고 반드시 지금 자막의 실제 저장값으로 강제 갱신한다.
        sub = self.subtitles[di] if di < len(self.subtitles) else {}
        wi["txt_var"].set(sub.get("text", "").replace("\n", _BR))
        wi["_txt_shown"] = None   # 이제 입력칸 글자가 기준 (입력하면 바뀜)
        ts_full = sub.get("timestamp", "")
        parts   = ts_full.split("-->")
        wi["ts_s_var"].set(parts[0].strip() if len(parts) >= 2 else ts_full.strip())
        wi["ts_e_var"].set(parts[1].strip() if len(parts) >= 2 else "")

        self._last_focused_idx = di
        self._select_row(di)

    def _slot_pill_click(self, slot_idx, pill_idx):
        """pill 클릭 → 해당 슬롯의 자막에 화자 지정."""
        di = self._slot_data_idx(slot_idx)
        if di < 0 or di >= len(self.subtitles):
            return
        wi = self._slot_widgets[slot_idx]
        val = wi["pill_values"][pill_idx]
        if val is _MORE or (wi["pill_compact"] and pill_idx == 0):   # +N, 지정된 화자 → 전체 화자 목록
            self._open_speaker_picker(slot_idx, di)
            return
        if self.subtitles[di].get("speaker", "") == val:
            val = ""   # 선택된 화자를 다시 누르면 해제
        self._pill_select(di, val)

    def _open_speaker_picker(self, slot_idx, di):
        """화자 칸 아래에 전체 화자 목록을 펼친다."""
        from .speakers import speaker_key_label
        cur = self.subtitles[di].get("speaker", "")
        items = [(n, self._speaker_color(n), speaker_key_label(i)) for i, n in enumerate(self.speakers)]
        x, w = self._get_col_positions()["speaker"]
        y = slot_idx * self.ROW_H
        c = self.canvas

        def pick(val):
            if di < len(self.subtitles) and self.subtitles[di].get("speaker", "") != val:
                self._pill_select(di, val)
        SpeakerPicker(self, items, cur, pick).show(c.winfo_rootx() + x + w - 8, c.winfo_rooty() + y,
                                                   c.winfo_rooty() + y + self.ROW_H)

    # ── 슬롯 데이터 채우기 ───────────────────

    def _fill_slots(self, first_idx, defer_pills=False):
        """first_idx 행부터 슬롯 수만큼 데이터를 채워 화면에 표시."""
        # 슬롯 ↔ 자막 매핑이 바뀌기 전에 편집 중인 입력칸을 먼저 저장·해제 (엉뚱한 자막에 저장 방지)
        self._blur_all_entries()
        n   = len(self.subtitles)
        cw  = max(self.canvas.winfo_width(), 100)
        pos = self._get_col_positions()
        limit = self._filled_slots = self._needed_slots()   # 창이 줄어 안 보이는 칸은 비워 둠
        for slot_idx, wi in enumerate(self._slot_widgets):
            di = first_idx + slot_idx if slot_idx < limit else n
            self._slot_data[slot_idx] = di if di < n else -1
            if di >= n:
                self._hide_slot(slot_idx)
                continue
            if wi["_paint"].get("hidden", True):
                self.canvas.itemconfigure(wi["tag"], state="normal")
                wi["_paint"]["hidden"] = False
                wi["_paint"]["pills"] = None   # 칸을 넘는 화자 버튼을 다시 숨기도록
                wi["_ic"].clear()   # 숨김을 풀면서 모든 항목이 보이게 됐으므로 다시 설정
            self._paint_slot(slot_idx, di, pos, cw)

    def _hide_slot(self, slot_idx):
        wi = self._slot_widgets[slot_idx]
        if wi["_paint"].get("hidden") is True:
            return
        self.canvas.itemconfigure(wi["tag"], state="hidden")
        for key in ("ts_s_win", "ts_e_win", "content_win"):
            self.canvas.itemconfigure(wi[key], state="hidden")
        wi["_ts_editing"] = wi["_txt_editing"] = False
        wi["_paint"]["hidden"] = True
        wi["_paint"]["edit"] = ("hidden", "hidden")

    def _slot_bg(self, di):
        """자막 상태별 줄 배경색."""
        if di == getattr(self, "_selected_row_idx", None) or di in getattr(self, "_selected_rows", set()):
            return self._CARD_SEL_BG
        if di in getattr(self, "_playing_rows", set()):
            return self._CARD_PLAY_BG
        if 0 <= di < len(self.subtitles) and self.subtitles[di].get("_check"):
            return self._CARD_CHECK_BG
        return self._CARD_BG

    @staticmethod
    def _fmt_card_time(sec):
        """카드에 표시할 시작 시각 (1시간 미만: 08:04.60, 이상: 1:02:03.45)."""
        cs = int(round(sec * 100))   # 반올림으로 60.00초가 되지 않게 1/100초 단위로 계산
        h, cs = divmod(cs, 360000)
        m, cs = divmod(cs, 6000)
        s = cs / 100
        return f"{h}:{m:02d}:{s:05.2f}" if h else f"{m:02d}:{s:05.2f}"

    def _fit_text(self, text, width):
        """width(px)에 들어가도록 자른 글자 (넘치면 끝에 …)."""
        if self.__dict__.get("_txt_font_family") != theme.FONT_FAMILY:
            self._txt_font = tkfont.Font(self, family=theme.FONT_FAMILY, size=10)
            self._txt_font_family = theme.FONT_FAMILY
            self._fit_cache = {}
        font = self._txt_font
        key = (text, width)
        cache = self._fit_cache
        if key in cache:
            return cache[key]
        full = cache.get(text)
        if full is None:
            full = cache[text] = font.measure(text)
        if full <= width:
            return text
        width -= width % 12   # 창 크기를 끄는 동안 매번 다시 재지 않게
        key = (text, width)
        if key in cache:
            return cache[key]
        else:
            lo, hi = 0, len(text)
            while lo < hi:   # 들어가는 가장 긴 앞부분을 이분 탐색
                mid = (lo + hi + 1) // 2
                if font.measure(text[:mid] + "…") <= width:
                    lo = mid
                else:
                    hi = mid - 1
            out = text[:lo] + "…"
        if len(cache) > 4000:
            cache.clear()
        cache[key] = out
        return out

    def _paint_slot(self, slot_idx, di, pos, cw):
        """슬롯 하나를 자막 di의 내용·상태로 채우고 배치한다."""
        wi  = self._slot_widgets[slot_idx]
        sub = self.subtitles[di]
        t   = wi["tag"]
        bg  = self._slot_bg(di)
        dim = "#CFCFCF" if bg == self._CARD_SEL_BG else FG_DIM
        ic  = self._slot_ic
        ic(wi, t + "card", fill=bg)
        ic(wi, t + "box", state="normal" if di == getattr(self, "_selected_row_idx", None) else "hidden")
        if sub.get("_check"):   # 화자 분석이 확신하지 못한 줄
            ic(wi, t + "num", text=str(di + 1), fill=_CHECK_FG, font=(theme.FONT_FAMILY, 8, "bold"))
            ic(wi, t + "chk", text="?")
        else:
            ic(wi, t + "num", text=str(di + 1), fill=dim, font=(theme.FONT_FAMILY, 8))
            ic(wi, t + "chk", text="")
        spk = sub.get("speaker", "")
        ic(wi, t + "bar", fill=self._speaker_color(spk) if spk else "")

        ts_full  = sub.get("timestamp", "")
        parts    = ts_full.split("-->")
        ts_start = parts[0].strip() if len(parts) >= 2 else ts_full.strip()
        ts_end   = parts[1].strip() if len(parts) >= 2 else ""
        focus = self.focus_get()
        if wi.get("_ts_editing"):   # 시간 입력칸은 펼쳤을 때만 채움 (평소엔 숨겨져 있음)
            # 편집 중(포커스 상태)인 입력칸은 덮어쓰지 않음
            if focus is not wi["ts_s"]:
                wi["ts_s_var"].set(ts_start)
            if focus is not wi["ts_e"]:
                wi["ts_e_var"].set(ts_end)
            self._ts_style(wi["ts_s"], ts_start)
            self._ts_style(wi["ts_e"], ts_end)
        if self._ts_valid(ts_start) and self._ts_valid(ts_end):
            t_s, t_e = self._ts_to_sec(ts_start), self._ts_to_sec(ts_end)
            ic(wi, t + "tlbl", text=self._fmt_card_time(t_s), fill="#ECECEC")
            ic(wi, t + "dur", text=f"+{max(0.0, t_e - t_s):.2f}초", fill=dim)
        else:
            ic(wi, t + "tlbl", text="시간 오류", fill="#FF6B8A")
            ic(wi, t + "dur", text="", fill=dim)

        if focus is not wi["content"] and not wi.get("_txt_editing"):   # 편집 중인 칸은 덮어쓰지 않음
            txt = sub.get("text", "").replace("\n", _BR)
            if wi.get("_txt_shown") != txt:
                wi["txt_var"].set(txt)
                wi["_txt_shown"] = txt
        self._update_slot_pills(slot_idx, di, pos, dim)
        self._apply_col_to_slot(slot_idx, pos, cw)

    # ── 시간 편집 (더블클릭) ─────────────────
    def _ts_edit_start(self, slot_idx):
        """시간 칸 더블클릭 → 시작/종료 타임스탬프 입력칸을 펼쳐 편집."""
        di = self._slot_data_idx(slot_idx)
        if di < 0:
            return
        wi = self._slot_widgets[slot_idx]
        if self.focus_get() not in (wi["ts_s"], wi["ts_e"]):
            self._blur_all_entries()   # 다른 편집칸 내용 먼저 저장
        self._close_other_edits(slot_idx)
        wi["_ts_editing"] = True
        parts = self.subtitles[di].get("timestamp", "").split("-->")
        wi["ts_s_var"].set(parts[0].strip() if len(parts) >= 2 else "".join(parts).strip())
        wi["ts_e_var"].set(parts[1].strip() if len(parts) >= 2 else "")
        self._ts_style(wi["ts_s"], wi["ts_s_var"].get())
        self._ts_style(wi["ts_e"], wi["ts_e_var"].get())
        self._apply_col_to_slot(slot_idx, self._get_col_positions(),
                                max(self.canvas.winfo_width(), 100))
        self.update_idletasks()   # 입력칸이 나타난 뒤 포커스
        wi["ts_s"].focus_set()
        wi["ts_s"].select_range(0, "end")
        wi["ts_s"].icursor("end")

    def _ts_edit_end_if_left(self, slot_idx):
        """포커스가 시작/종료 입력칸 밖으로 나갔으면 입력칸을 접고 시간 표시로 복귀."""
        wi = self._slot_widgets[slot_idx]
        if not wi.get("_ts_editing"):
            return
        try:
            focus = self.focus_get()
        except Exception:
            focus = None
        if focus in (wi["ts_s"], wi["ts_e"]):
            return
        wi["_ts_editing"] = False
        self.canvas.itemconfigure(wi["ts_s_win"], state="hidden")
        self.canvas.itemconfigure(wi["ts_e_win"], state="hidden")
        di = self._slot_data_idx(slot_idx)
        if 0 <= di < len(self.subtitles):
            self._paint_slot(slot_idx, di, self._get_col_positions(),
                             max(self.canvas.winfo_width(), 100))

    _PILL_PADX = 7    # 화자 버튼 글자 좌우 여백
    _PILL_GAP  = 4    # 화자 버튼 사이 간격
    _PILL_H    = 22   # 화자 버튼 높이
    _PILL_R    = 4    # 화자 버튼 모서리 둥글기

    def _pill_font(self, bold):
        """화자 버튼 글꼴 (글자 폭 계산용으로 캐시)."""
        key = (theme.FONT_FAMILY, bold)
        cache = self.__dict__.setdefault("_pill_font_cache", {})
        if key not in cache:
            cache[key] = tkfont.Font(self, family=theme.FONT_FAMILY, size=9,
                                     weight="bold" if bold else "normal")
        return cache[key]

    def _pill_text_w(self, label, bold):
        cache = self.__dict__.setdefault("_pill_w_cache", {})
        key = (theme.FONT_FAMILY, label, bold)
        if key not in cache:
            cache[key] = self._pill_font(bold).measure(label)
        return cache[key]

    def _slot_ic(self, wi, item, **kw):
        """슬롯의 캔버스 항목 설정 (지난번과 같으면 건너뜀)."""
        last = wi["_ic"]
        if last.get(item) != kw:
            self.canvas.itemconfigure(item, **kw)
            last[item] = kw

    _NEAR_ROWS = 30   # 가까이서 말한 화자를 찾는 범위 (앞뒤 줄 수)

    def _pill_width(self, label, bold=False):
        return self._pill_text_w(label, bold) + 2 * self._PILL_PADX

    def _near_speakers(self, di, count):
        """di 가까운 줄에서 말한 다른 화자 count명 (모자라면 목록 순서로 채움, 결과는 목록 순)."""
        cur, out = self.subtitles[di].get("speaker", ""), []
        n = len(self.subtitles)
        for d in range(1, self._NEAR_ROWS + 1):
            for k in (di - d, di + d):
                spk = self.subtitles[k].get("speaker", "") if 0 <= k < n else ""
                if spk and spk != cur and spk not in out and len(out) < count:
                    out.append(spk)
            if len(out) >= count:
                break
        for spk in self.speakers:
            if len(out) >= count:
                break
            if spk != cur and spk not in out:
                out.append(spk)
        return sorted(out, key=self.speakers.index) if set(out) <= set(self.speakers) else out

    def _update_slot_pills(self, slot_idx, di, pos, dim):
        """화자 버튼 상태(값·이름·폭·색)만 기록. 그리기는 _layout_pills가 바뀐 경우에만.
        모두 들어가면 화자 목록 순서대로, 넘치면 [지정된 화자] [가까운 화자들] [+N]."""
        wi = self._slot_widgets[slot_idx]
        cur = self.subtitles[di].get("speaker", "")
        gap = self._PILL_GAP
        room = pos["speaker"][1] - 14
        values = list(self.speakers)
        labels = values
        compact = sum(self._pill_width(v, True) + gap for v in values) - gap > room
        if compact:
            head = cur or "미지정"
            left = room - self._pill_width(head, True) - gap - self._pill_width("+99")
            near = []
            for v in self._near_speakers(di, 8):
                left -= self._pill_width(v) + gap
                if left < 0:
                    break
                near.append(v)
            rest = len(self.speakers) - len(near) - (1 if cur else 0)
            values = [cur, *near, _MORE]
            labels = [head, *near, f"+{rest}"]
        wi["pill_values"], wi["pill_labels"], wi["pill_compact"] = values, labels, compact
        wi["pill_w"] = [self._pill_width(lb, v == cur) for v, lb in zip(values, labels)]
        wi["_pill_n"] = len(values)
        wi["_pill_look"] = (cur, dim, self._speaker_color(cur) if cur else "")

    def _pill_gap_text(self):
        """이름 사이에 넣을 공백: 글자 폭이 '여백+간격+여백'과 같게 (이름들을 글자 하나로 그릴 때)."""
        cache = self.__dict__.setdefault("_pill_gap_cache", {})
        if theme.FONT_FAMILY not in cache:
            font, target = self._pill_font(False), 2 * self._PILL_PADX + self._PILL_GAP
            best = " " * 4
            for ns in range(8):
                for nt in range(4):
                    for nh in range(4):
                        s = " " * ns + " " * nt + " " * nh
                        if abs(font.measure(s) - target) < abs(font.measure(best) - target):
                            best = s
            cache[theme.FONT_FAMILY] = (best, font.measure(best) - 2 * self._PILL_PADX)
        return cache[theme.FONT_FAMILY]

    def _set_canvas_cursor(self, cur):
        if self.__dict__.get("_canvas_cursor") != cur:
            self._canvas_cursor = cur
            self.canvas.configure(cursor=cur)

    def _canvas_motion(self, e):
        """화자 버튼 위에서만 손가락 커서."""
        s = self._slot_at(e)
        on = s >= 0 and self._slot_data[s] >= 0 and self._pill_at(s, self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)) is not None
        self._set_canvas_cursor("hand2" if on else "")

    def _pill_at(self, slot_idx, x, y):
        """슬롯의 (x, y)에 있는 화자 버튼 번호 (없으면 None)."""
        wi = self._slot_widgets[slot_idx]
        cy = slot_idx * self.ROW_H + self.ROW_H / 2
        if abs(y - cy) > self._PILL_H / 2:
            return None
        for pi, (bx, bw) in enumerate(wi.get("pill_x", ())):
            if bx <= x <= bx + bw:
                return pi
        return None

    def _layout_pills(self, slot_idx, pos):
        """화자 버튼을 화자 칸 안에 왼쪽부터 배치 (칸을 넘는 버튼은 안 그림).
        선택 안 된 이름은 앞뒤 글자 2개로 그려 항목 수를 줄인다."""
        wi = self._slot_widgets[slot_idx]
        c, t, ic = self.canvas, wi["tag"], self._slot_ic
        gap_s, gap = self._pill_gap_text()
        sx, sw = pos["speaker"]
        x, right = sx + 8, sx + sw - 6
        cy = slot_idx * self.ROW_H + self.ROW_H / 2
        y0 = cy - self._PILL_H / 2
        cur, dim, color = wi.get("_pill_look", ("", FG_DIM, ""))
        boxes = []
        for w in wi["pill_w"][:wi.get("_pill_n", 0)]:
            if x + w > right:
                break
            boxes.append((x, w))
            x += w + gap
        wi["pill_x"] = boxes
        vals = wi["pill_values"][:len(boxes)]
        names_all = wi["pill_labels"][:len(boxes)]
        si = vals.index(cur) if cur in vals else None
        if si is not None:
            bx, bw = boxes[si]
            c.coords(t + "psel", bx, y0)
            ic(wi, t + "psel", image=rounded_rect_image(bw, self._PILL_H, self._PILL_R, color,
                                                        None if color else "#8C8C8C"), state="normal")
            c.coords(t + "pselt", bx + bw / 2, cy)
            ic(wi, t + "pselt", text=names_all[si], fill=_on_color(color) if color else FG, font=self._pill_font(True), state="normal")
        else:
            ic(wi, t + "psel", state="hidden")
            ic(wi, t + "pselt", state="hidden")
        before = names_all if si is None else names_all[:si]
        after = [] if si is None else names_all[si + 1:]
        for key, names, start in (("ptA", before, 0), ("ptB", after, (si or 0) + 1)):
            if names:
                c.coords(t + key, boxes[start][0] + self._PILL_PADX, cy)
                ic(wi, t + key, text=gap_s.join(names), fill=dim, font=self._pill_font(False), state="normal")
            else:
                ic(wi, t + key, state="hidden")

    def _fit_slot_text(self, slot_idx, pos):
        """자막 칸 폭에 맞춰 글자 자르기, 선택 테두리·입력칸 폭 (바뀐 것만)."""
        wi, c = self._slot_widgets[slot_idx], self.canvas
        t, paint = wi["tag"], wi["_paint"]
        cx, cw_ = pos["content"]
        ew_txt = max(20, cw_ - 12)
        shown = wi.get("_txt_shown")
        fit = (shown if shown is not None else wi["txt_var"].get(), ew_txt - 6)
        if paint.get("text") != fit:
            text = self._fit_text(*fit)
            if paint.get("text_fit") != text:
                c.itemconfigure(t + "txt", text=text)
                paint["text_fit"] = text
            paint["text"] = fit
        if self._slot_data_idx(slot_idx) == getattr(self, "_selected_row_idx", None) or wi.get("_txt_editing"):
            box = (cx, ew_txt)
            if paint.get("box") != box:
                y0, y1 = slot_idx * self.ROW_H, (slot_idx + 1) * self.ROW_H - 1
                c.coords(t + "box", cx + 2, y0 + 4, cx + 6 + ew_txt, y1 - 3)
                c.itemconfigure(wi["content_win"], width=ew_txt, height=y1 - y0 - 10)
                paint["box"] = box

    def _apply_col_to_slot(self, slot_idx, pos, cw):
        """단일 슬롯의 카드 테두리·구분선·글자·입력칸 위치를 pos에 맞게 재배치."""
        wi  = self._slot_widgets[slot_idx]
        c   = self.canvas
        t   = wi["tag"]
        paint = wi["_paint"]
        top = slot_idx * self.ROW_H
        y0, y1 = top, top + self.ROW_H - 1
        ch  = y1 - y0
        cy  = top + self.ROW_H / 2
        tx, tw = pos["time"]
        cx, cw_ = pos["content"]
        ew_txt = max(20, cw_ - 12)
        ew = self._TS_EDIT_W
        geom = tuple(pos.values())
        if paint.get("geom") != geom:   # 칸 위치가 바뀔 때만 카드·구분선·입력칸을 옮긴다
            x0 = pos["num"][0]
            x1 = 10000   # 창 폭이 바뀌어도 다시 배치하지 않게 넉넉히
            c.coords(t + "card", x0, y0, x1, y1)
            c.coords(t + "bar", x0, y0, x0 + 4, y1)
            c.coords(t + "div", x0, y1, x1, y1)
            c.coords(t + "num", tx - 5, cy + 1)
            c.coords(t + "chk", x0 + 9, cy)
            c.coords(t + "tlbl", tx + 11, cy)
            c.coords(t + "txt", cx + 8, cy)
            c.coords(wi["content_win"], cx + 6, y0 + 5)
            c.coords(wi["ts_s_win"], tx + 4, y0 + 5)
            c.coords(wi["ts_e_win"], tx + 8 + ew, y0 + 5)
            for key in ("ts_s_win", "ts_e_win"):
                c.itemconfigure(wi[key], width=ew, height=ch - 10)
            paint["geom"] = geom
            paint["pills"] = paint["tlbl_w"] = None
        tlbl = wi["_ic"].get(t + "tlbl", {}).get("text") or c.itemcget(t + "tlbl", "text")
        if paint.get("tlbl_w") != len(tlbl):   # 시간 글자 길이가 바뀔 때만 길이 표시를 옮긴다
            bb = c.bbox(t + "tlbl")
            c.coords(t + "dur", (bb[2] if bb else tx + 11) + 5, cy + 1)
            paint["tlbl_w"] = len(tlbl)
        pills = (tuple(wi["pill_labels"]), tuple(wi["pill_w"]), wi.get("_pill_look"))
        if paint.get("pills") != pills:
            self._layout_pills(slot_idx, pos)
            paint["pills"] = pills
        self._fit_slot_text(slot_idx, pos)
        txt_st = "normal" if wi.get("_txt_editing") else "hidden"
        ts_st = "normal" if wi.get("_ts_editing") else "hidden"
        if paint.get("edit") != (txt_st, ts_st):
            c.itemconfigure(wi["content_win"], state=txt_st)
            for key in ("ts_s_win", "ts_e_win"):
                c.itemconfigure(wi[key], state=ts_st)
            paint["edit"] = (txt_st, ts_st)

    # ── Canvas 크기 변경 ──────────────────────

    def _on_canvas_configure(self, event):
        size = (event.width, event.height)
        if size == self._last_canvas_w:
            return
        self._last_canvas_w = size
        if not self._layout_debounce_job:   # 크기 변경이 몰려도 한 번만 처리
            self._layout_debounce_job = self.after_idle(self._relayout)

    def _relayout(self):
        """크기 변경 반영: 줄 수가 늘면 다시 채우고, 너비만 바뀌면 위치만 옮긴다."""
        self._layout_debounce_job = None
        self._layout_header()
        self._ensure_slots()
        cw = max(self.canvas.winfo_width(), 100)
        if self._needed_slots() != self.__dict__.get("_filled_slots"):
            self._fill_slots(self._vscroll_top)
        elif cw != getattr(self, "_laid_out_w", None):
            pos = self._get_col_positions()
            if not self._shift_speaker_col(pos):
                for s, di in enumerate(self._slot_data):
                    if 0 <= di < len(self.subtitles):
                        self._apply_col_to_slot(s, pos, cw)
        self._laid_out_w = cw
        self._update_vsb()

    def _shift_speaker_col(self, pos):
        """창 폭만 바뀌었으면 화자 버튼을 한꺼번에 옮긴다 (줄마다 다시 배치하면 느림). 못 하면 False."""
        geom = tuple(pos.values())
        shown = [(s, wi) for s, wi in enumerate(self._slot_widgets) if not wi["_paint"].get("hidden", True)]
        olds = {wi["_paint"].get("geom") for _, wi in shown}
        if len(olds) != 1 or None in olds or any(wi["_paint"].get("pills") is None for _, wi in shown):
            return False
        old = dict(zip(pos, olds.pop()))
        if old["num"] != pos["num"] or old["time"] != pos["time"] or old["speaker"][1] != pos["speaker"][1]:
            return False
        dx = pos["speaker"][0] - old["speaker"][0]
        self.canvas.move("pill", dx, 0)
        for s, wi in shown:
            wi["pill_x"] = [(x + dx, w) for x, w in wi.get("pill_x", ())]
            wi["_paint"]["geom"] = geom
            self._fit_slot_text(s, pos)
        return True

    def _update_vsb(self):
        n = len(self.subtitles)
        if n == 0:
            self.vsb.set(0, 1)
            return
        total_h = n * self.ROW_H
        top = self._vscroll_top * self.ROW_H / total_h
        self.vsb.set(top, min(1.0, top + max(1, self.canvas.winfo_height()) / total_h))

    # ── 컬럼 레이아웃 계산 ────────────────────
    def _get_col_positions(self):
        total = self.canvas.winfo_width()
        if total <= 1:
            total = self.winfo_width() - self._col_w.get("__sidebar__", 230)
        if total <= 1:
            total = 900
        # 카드 좌우 여백만 제외 (스크롤바 폭은 캔버스 밖)
        total = max(total - 2 * self._CARD_X, 200)
        fixed = sum(self._col_w[c] for c in self._COL_IDS)
        content_w = max(60, total - fixed)

        pos = {}
        x = self._CARD_X
        extra = self.__dict__.get("_num_extra", 0)
        content_w = max(60, content_w - extra)
        for cid in ["num", "time"]:
            w = self._col_w[cid] + (extra if cid == "num" else 0)
            pos[cid] = (x, w); x += w
        pos["content"] = (x, content_w);     x += content_w
        pos["speaker"] = (x, self._col_w["speaker"]); x += self._col_w["speaker"]
        return pos

    # ── 헤더 ──────────────────────────────────
    def _layout_header(self):
        c   = self._hdr_canvas
        cw  = c.winfo_width()
        if cw <= 1:
            return
        pos = self._get_col_positions()
        c.delete("div")
        for cid, (lbl, win_id) in self._hdr_wins.items():
            x, w = pos[cid]
            c.coords(win_id, x + {"time": 10, "content": 7, "speaker": 7}.get(cid, 4), 14)
            c.itemconfigure(win_id, width=max(4, w - 8))
        for cid in ["time", "content", "speaker"]:
            x, w = pos[cid]
            dx = x + w
            c.create_line(dx, 3, dx, 25, fill=BORDER, width=1,
                          tags="div", activefill=ACCENT)

    def _hdr_divider_at(self, mx):
        pos = self._get_col_positions()
        for cid in ["content", "speaker"]:   # 시간 칸 너비는 고정
            x, w = pos[cid]
            if abs(mx - (x + w)) <= 5:
                return cid
        return None

    def _hdr_motion(self, e):
        hit = self._hdr_divider_at(e.x)
        self._hdr_canvas.configure(
            cursor="sb_h_double_arrow" if hit else "arrow")

    def _hdr_press(self, e):
        hit = self._hdr_divider_at(e.x)
        if hit:
            self._drag_col = hit
            self._drag_x0  = e.x

    def _hdr_b1motion(self, e):
        if not self._drag_col:
            return
        delta = e.x - self._drag_x0
        if delta == 0:
            return
        self._drag_x0 = e.x
        cid = self._drag_col
        if cid == "content":
            self._col_w["speaker"] = max(60, self._col_w["speaker"] - delta)
        else:
            self._col_w[cid] = max(40, self._col_w[cid] + delta)
        self._layout_header()
        pos = self._get_col_positions()
        cw  = max(self.canvas.winfo_width(), 100)
        for slot_idx in range(len(self._slot_widgets)):
            if self._slot_data[slot_idx] >= 0:
                self._apply_col_to_slot(slot_idx, pos, cw)

    def _hdr_release(self, e):
        if self._drag_col:
            self._drag_col = None
            self._relayout()   # 여기서 _fill_slots → pill 완전 복원

    # ── 가상 스크롤 scrollregion 갱신 ────────
    def _update_scrollregion(self):
        # 캔버스 화면은 고정하고 스크롤바만 실제 위치로 갱신
        self.canvas.configure(scrollregion=(0, 0, 1, 1))
        self.canvas.yview_moveto(0)
        self._update_vsb()

    # ── 타임스탬프 유효성 패턴 ───────────────
    _TS_RE    = re.compile(r"^\d{2}:\d{2}:\d{2}[,\.]\d{3}$")
    _TS_ERR_BG = "#3A1010"

    def _ts_valid(self, val):
        return bool(self._TS_RE.match(val.strip()))

    def _ts_style(self, entry, val):
        ok = self._ts_valid(val)
        entry.configure(bg=BG3 if ok else self._TS_ERR_BG,
                        highlightbackground=BORDER if ok else "#8B1A1A")

    # ── 전체 테이블 재렌더 ───────────────────
    def _render_rows(self):
        self._selected_row_idx = None
        self._vscroll_top = 0
        self._update_scrollregion()
        self._layout_header()
        self._auto_resize_speaker_col()
        self._ensure_slots()
        self._fill_slots(0)
        self._update_count()

    # ── 단일 행 갱신 (화자 pill 재빌드) ──────
    def _refresh_row(self, idx):
        """해당 인덱스가 현재 뷰포트에 있으면 해당 슬롯만 재렌더."""
        self._redraw_slot_for(idx)
        self._update_count()

    def _find_slot(self, data_idx):
        """data_idx를 표시 중인 슬롯 번호 반환. 없으면 -1."""
        for s, di in enumerate(self._slot_data):
            if di == data_idx:
                return s
        return -1

    def _redraw_slot_for(self, data_idx):
        """data_idx가 뷰포트에 있으면 해당 슬롯 갱신 (타임라인 선택 표시도 함께)."""
        self._schedule_tl_redraw()
        slot = self._find_slot(data_idx)
        if slot < 0:
            return
        # fill_slots의 부분 적용: 해당 슬롯 하나만
        self._paint_slot(slot, data_idx, self._get_col_positions(),
                         max(self.canvas.winfo_width(), 100))

    def _schedule_tl_redraw(self):
        """타임라인을 한 번만 다시 그리도록 예약 (여러 줄이 바뀌어도 한 번)."""
        if getattr(self, "_tl_redraw_job", None):
            return

        def run():
            self._tl_redraw_job = None
            self._pb_redraw()
        self._tl_redraw_job = self.after_idle(run)

    # ── 행 선택 / 하이라이트 ─────────────────
    def _on_global_click(self, event):
        clicked = event.widget
        tl = getattr(self, "_pb_canvas", None)
        if tl is not None and clicked is not tl and self.focus_get() is tl:
            self.focus_set()   # 타임라인 밖을 누르면 타임라인 키보드 포커스 해제
        # 클릭한 위젯이 어떤 Entry든 포커스 이동만 허용, 나머지는 blur
        if isinstance(clicked, tk.Entry) or getattr(self, "_txt_drag", None):
            return
        self._blur_all_entries()

    def _blur_all_entries(self):
        """모든 슬롯의 Entry에서 포커스를 제거하고 selection을 즉시 지움.
        when=\"now\"로 즉시(동기) 처리해야, 바로 이어지는 드래그/스크롤이
        커밋이 끝나기 전에 진행되어 편집 중이던 행이 화면에 '고정'되어
        보이는 문제가 생기지 않는다."""
        cur = self.focus_get()
        bar = getattr(self, "_search_bar", None)
        if (not isinstance(cur, tk.Entry) or cur.winfo_toplevel() is not self
                or (bar is not None and str(cur).startswith(str(bar) + "."))):
            return   # 다른 창의 입력칸과 검색·바꾸기 칸은 그대로 둠
        # selection 즉시 제거
        try:
            cur.selection_clear()
        except Exception:
            pass
        # FocusOut을 즉시(동기) 발생시켜 변경사항을 그 자리에서 바로 저장
        try:
            cur.event_generate("<FocusOut>", when="now")
        except Exception:
            pass
        self.focus_set()

    def _select_row(self, idx, seek=True, defer_seek=False):
        """단독 선택 — 다중 선택 해제 후 idx만 선택. defer_seek: 재생 위치 이동을 잠시 미룸 (키 연타용)."""
        prev       = getattr(self, "_selected_row_idx", None)
        old_multi  = set(getattr(self, "_selected_rows", set()))
        if not (0 <= idx < len(self.subtitles)) or self.subtitles[idx] is not getattr(self, "_just_split", None):
            self._just_split = None
        self._selected_row_idx = idx
        self._last_focused_idx = idx
        self._selected_rows    = {idx}
        self._selection_anchor = idx   # Shift+방향키 확장의 새 기준점
        # 이전 선택들 재렌더
        for old_idx in old_multi:
            if old_idx != idx:
                self._redraw_slot_for(old_idx)
        if prev is not None and prev != idx and prev not in old_multi:
            self._redraw_slot_for(prev)
        self._redraw_slot_for(idx)
        job = getattr(self, "_nav_seek_job", None)
        if job:
            self.after_cancel(job)
            self._nav_seek_job = None
        if defer_seek:
            self._nav_seek_job = self.after(120, lambda: self._finish_select(idx, seek))
        else:
            self._finish_select(idx, seek)

    def _finish_select(self, idx, seek):
        """선택한 자막으로 재생 위치·파형 이동."""
        self._nav_seek_job = None
        if idx >= len(self.subtitles):
            return
        if seek and self._opt("click_seek"):
            self._seek_to_subtitle(idx)
        self._wf_reveal_subtitle(idx)

    def _wf_reveal_subtitle(self, idx):
        """선택한 자막이 현재 파형 뷰포트 밖에 있으면 해당 구간이 보이도록 오프셋 이동."""
        dur = getattr(self.player, "duration", 0)
        if dur <= 0 or self._wf_zoom <= 1.0:
            return
        cache = getattr(self, "_ts_cache", [])
        if idx >= len(cache):
            return
        t_s, t_e = cache[idx]
        if t_s is None or t_e is None:
            return
        r_s = t_s / dur
        r_e = t_e / dur
        start, end = self._wf_view_range()
        # 이미 뷰 안에 있으면 이동 안 함
        if start <= r_s and r_e <= end:
            return
        # 자막 시작점이 뷰 좌측 20% 지점에 오도록
        span = end - start
        new_offset = max(0.0, min(r_s - span * 0.2, 1.0 - span))
        self._wf_offset = new_offset
        self._pb_redraw()

    # ── 화자 칸 ──────────────────────────────
    _SPK_COL_MAX = 300   # 자막 칸이 좁아지지 않게 (약 6명까지 모두 보임)

    def _auto_resize_speaker_col(self):
        # 모든 버튼이 굵게 표시돼도 들어가는 폭 + 오른쪽 여유
        labels = list(self.speakers)
        pills = sum(self._pill_text_w(l, True) + 2 * self._PILL_PADX + self._PILL_GAP for l in labels)
        needed = min(max(8 + pills + 6 + 30, 80), self._SPK_COL_MAX)   # 넘치면 가까운 화자만 보임
        if self._col_w["speaker"] != needed:
            self._col_w["speaker"] = needed
            self._layout_header()

    # ── seek ──────────────────────────────────
    def _seek_to_subtitle(self, idx):
        if not self.media_path or idx >= len(self.subtitles):
            return
        ts = self.subtitles[idx]["timestamp"]
        m = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)", ts)
        if not m:
            return
        h, mi, s, ms = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
        pos = h * 3600 + mi * 60 + s + ms / 1000.0
        was_playing = self.player.is_playing or self.player._paused
        self.player.seek_to(pos)
        self.media_progress_var.set(pos)
        self.lbl_pos.configure(text=self._fmt_time(pos))
        self._pb_redraw()
        if was_playing:
            self.btn_play.configure(text="⏸")
            self._start_progress_poll()

    def _pill_select(self, sub_idx, val):
        self._push_undo()
        self._set_line_speaker(sub_idx, val)
        self._unsaved = True
        self._refresh_row(sub_idx)
        self._refresh_speaker_counts()
        self._update_check_count()
        # 재생바(타임라인)의 자막 색상도 즉시 반영
        self._wf_img_cache = None
        self._pb_redraw()

    def _renumber_rows(self, from_idx=0):
        """데이터 변경 후 현재 뷰포트 갱신."""
        self._update_scrollregion()
        self._fill_slots(self._vscroll_top)

    def _scroll_to_row(self, idx):
        """idx 행이 보이도록 가상 스크롤 이동 (중앙 정렬 — 수동 이동용)."""
        n = len(self.subtitles)
        if n == 0 or idx >= n:
            return
        ch = max(1, self.canvas.winfo_height())
        visible_rows = ch // self.ROW_H
        cur_top = self._vscroll_top
        if cur_top <= idx < cur_top + visible_rows:
            return
        new_top = max(0, min(idx - visible_rows // 2, n - 1))
        self._vscroll_to(new_top)

    # ── _apply_col_layout_to_rows 하위호환 ───
    def _apply_col_layout_to_rows(self, visible_only=False):
        """가상 스크롤에서는 _relayout으로 위임."""
        self._layout_header()
        self._fill_slots(self._vscroll_top)

def _on_color(hex_color):
    """배경색 위에서 잘 읽히는 글자색 (밝은 배경 → 어두운 글자)."""
    try:
        r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    except (ValueError, TypeError):
        return "#FFFFFF"
    return "#16161A" if 0.299 * r + 0.587 * g + 0.114 * b > 150 else "#FFFFFF"
