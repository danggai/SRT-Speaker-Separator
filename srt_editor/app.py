"""SRTEditor 메인 창과 실행 진입점. 기능별 메서드는 ui/ 믹스인에 나뉘어 있다."""
import re
import tkinter as tk
from . import dialogs as messagebox
from tkinter import ttk

from .ui.ai_setup import AISetupMixin
from .ui.transcribe import TranscribeMixin
from .ui.diarize import DiarizeMixin
from .ui.settings import SettingsMixin
from .ui.timeline import TimelineMixin
from .ui.speakers import SHIFT_DIGITS, SpeakerMixin
from .ui.table import SubtitleTableMixin
from .ui.editing import EditingMixin
from .ui.playback import PlaybackMixin
from .ui.files import FileMixin
from .ui.correct import CorrectionMixin
from .ui.names import NameReviewMixin
from .ui.tutorial import TutorialMixin
from .ui.shortcuts import ShortcutsMixin
from .ui.options import OptionsMixin
from .ui.video_win import VideoMixin
from .ui.search import SearchMixin
from .ui.updater import UpdateMixin
from .ui.tips import TipsMixin
from . import theme
from .config import _load_config, _save_config
from .ime import ImeCompositionOverlay
from .app_icon import apply_icon, set_app_id
from .media import MediaPlayer
from .speech import _DEFAULT_ASR_MODE
from .transcript_post import DEFAULT_MAX_CHARS, saved_length, saved_punct
from .theme import (
    ACCENT,
    BG,
    BG2,
    BG3,
    BORDER,
    FG,
    FG_DIM,
    MEDIA_BG,
    ON_BG,
    ON_BG_HOVER,
    ON_BORDER,
    ON_FG,
    ON_RADIUS,
    ROW_EVEN,
    ROW_SEL,
    _apply_dark_titlebar,
    _pick_font,
)
from .version import APP_VERSION, GITHUB_TAGS_URL, fetch_latest_version, is_newer
from .widgets import Tooltip, flat_button, line_icon, rounded_rect_image


_BADGE_BG = "#3E3A48"   # 단축키 배지 배경
_BADGE_FG = "#E4DEEF"   # 단축키 배지 글자


class SRTEditor(
    AISetupMixin,
    TranscribeMixin,
    DiarizeMixin,
    SettingsMixin,
    TimelineMixin,
    SpeakerMixin,
    SubtitleTableMixin,
    EditingMixin,
    PlaybackMixin,
    FileMixin,
    CorrectionMixin,
    NameReviewMixin,
    TutorialMixin,
    ShortcutsMixin,
    OptionsMixin,
    VideoMixin,
    SearchMixin,
    UpdateMixin,
    TipsMixin,
    tk.Tk,
):
    """SRT 화자 편집기 메인 창. 기능별 메서드는 ui/ 믹스인에 있다."""

    def __init__(self):
        super().__init__()
        apply_icon(self)
        self._set_doc_title(None)
        self.geometry("1200x820")
        self.minsize(900, 620)
        self.configure(bg=BG)
        _apply_dark_titlebar(self)

        # 앱 창이 생성된 후 정확한 폰트 탐지 (빈 창 없음)
        theme.FONT_FAMILY = _pick_font(root=self)

        self.subtitles      = []
        self.speakers       = []
        self.speaker_colors = {}   # 화자명 → 사용자 지정 색상 (없으면 팔레트 자동 배정)
        self._auto_kept = {}       # 화자명 → 자동 배정된 색 (순서를 바꿔도 유지)
        self.filepath   = None
        self.save_path  = None
        self.edited_row = None
        self._last_focused_idx = None
        self._selection_anchor = None   # Shift+방향키 다중선택 앵커
        self._unsaved   = False   # 미저장 변경사항 추적

        # Undo / Redo 스택  (각 항목: (subtitles_deepcopy, speakers_copy))
        self._undo_stack = []
        self._redo_stack = []
        self._clipboard  = None   # 잘라내기/복사한 자막 dict

        # 미디어 플레이어
        self.player      = MediaPlayer()
        self.media_path  = None
        self._seek_job   = None   # after job for progress polling
        self._playing_rows: set = set()
        self._ts_cache: list = []
        self._last_polled_pos: float = -1.0
        self._wf_zoom:   float = 1.0
        self._wf_offset: float = 0.0
        self._selected_rows: set = set()   # 다중 선택 인덱스 집합

        # 설정 불러오기
        _cfg = _load_config()
        self._hf_token             = _cfg.get("hf_token", "")
        self._diarize_num_spk_val  = _cfg.get("num_speakers", 0)
        self._transcribe_max_chars  = _cfg.get("transcribe_max_chars", DEFAULT_MAX_CHARS)
        self._transcribe_length     = saved_length(_cfg)
        self._transcribe_punct      = saved_punct(_cfg)
        self._transcribe_language   = _cfg.get("transcribe_language", "ko")   # "ko" | "auto"
        self._diarize_mode_init    = _cfg.get("diarize_mode", _DEFAULT_ASR_MODE)
        self._diarize_device_init  = _cfg.get("diarize_device", "auto")
        self._diarize_spk_exact_init = _cfg.get("diarize_spk_exact", False)
        # 민감도 눈금 v2: 50 = 모델 기본 임계값. 이전 눈금으로 저장된 값은 50으로 초기화.
        if _cfg.get("diarize_sens_scale") == 2:
            self._diarize_sensitivity_init = _cfg.get("diarize_sensitivity", 50)
        else:
            self._diarize_sensitivity_init = 50
        _pn_raw = _cfg.get("proper_nouns", [])
        if isinstance(_pn_raw, dict):
            self._proper_nouns = list(_pn_raw.keys())     # 이전 버전(빈도 dict) 호환
        else:
            self._proper_nouns = list(dict.fromkeys(_pn_raw))   # 중복 제거, 순서 유지
        self._proper_nouns_enabled = _cfg.get("proper_nouns_enabled", True)
        self._global_speaker_colors = dict(_cfg.get("speaker_colors", {}))
        self._recent_tokens        = _cfg.get("recent_tokens", [])

        self._build_styles()
        self._build_ui()
        self._apply_key_hints(_cfg.get("show_key_hints", False))
        self._setup_dnd()        # 드래그 앤 드롭
        # Windows에서 한글 조합 중인 글자가 입력창에 바로 보이도록
        self._ime_overlay = ImeCompositionOverlay(self)

        # 업데이트 체크 (백그라운드, 앱 시작 3초 후)
        if self._opt("update_check"):
            self.after(3000, self._check_update_async)
        # 첫 실행이면 튜토리얼 안내 → 남은 백업 복구 → 마지막 파일 열기
        self.after(500, self._tutorial_maybe_ask)
        self.after(700, self._offer_backup_restore)
        self.after(900, self._open_last_file)
        self._start_backup_timer()

        # 단축키
        # Caps Lock이 켜져도 같게: 대소문자가 아니라 Shift를 눌렀는지로 나눔
        _by_shift = lambda plain, shifted: (lambda e: shifted(e) if e.state & 0x0001 else plain(e))
        for _k in "sS":
            self.bind(f"<Control-{_k}>", _by_shift(lambda e: self.save_file(), lambda e: self.save_file_as()))
        self.bind("<Return>",    self._edit_selected_text)
        self.bind("<KP_Enter>",  self._edit_selected_text)
        self.bind("<question>",  self._show_shortcuts)
        self.bind("<F1>",        self._show_shortcuts)
        self.bind("<space>",     self._on_space_key)
        self.bind("<Left>",       self._on_left_key)
        self.bind("<Right>",      self._on_right_key)
        self.bind("<Shift-Left>",  self._on_left_key)
        self.bind("<Shift-Right>", self._on_right_key)
        for _k in "zZ":
            self.bind(f"<Control-{_k}>", _by_shift(lambda e: self._undo(), lambda e: self._redo()))
        self.bind("<Control-y>", lambda e: self._redo())   # 다시 실행 버튼 툴팁의 단축키
        self.bind("<Control-Y>", lambda e: self._redo())
        for _k, _fn in (("x", self._on_cut), ("c", self._on_copy), ("v", self._on_paste), ("d", self._on_delete),
                        ("o", lambda e: self.open_file())):
            self.bind(f"<Control-{_k}>", _fn)
            self.bind(f"<Control-{_k.upper()}>", _fn)   # Caps Lock
        self.bind("<Delete>",    self._on_delete)
        self.bind("<Up>",        self._on_arrow_up)
        self.bind("<Down>",      self._on_arrow_down)
        self.bind("<Shift-Up>",  self._on_shift_arrow_up)
        self.bind("<Shift-Down>", self._on_shift_arrow_down)
        # 재생바에서 자막을 드래그하는 도중, 마우스를 움직이지 않고 Shift만
        # 눌렀다 떼도 미리보기(흰 박스)가 그 즉시 갱신되도록 감지
        self.bind("<KeyPress-Shift_L>",
                 lambda e: self._on_shift_key_change(e, pressed=True))
        self.bind("<KeyPress-Shift_R>",
                 lambda e: self._on_shift_key_change(e, pressed=True))
        self.bind("<KeyRelease-Shift_L>",
                 lambda e: self._on_shift_key_change(e, pressed=False))
        self.bind("<KeyRelease-Shift_R>",
                 lambda e: self._on_shift_key_change(e, pressed=False))
        for side in ("L", "R"):   # Ctrl만 눌러도 타임라인 붙은 경계 연결 표시 + 아래 단축키 줄
            self.bind(f"<KeyPress-Control_{side}>", lambda e: self._on_ctrl_key_change(True), add="+")
            self.bind(f"<KeyRelease-Control_{side}>", lambda e: self._on_ctrl_key_change(False), add="+")
            for mod, key in (("ctrl", "Control"), ("shift", "Shift"), ("alt", "Alt")):
                self.bind(f"<KeyPress-{key}_{side}>", lambda e, m=mod: self._ctx_mod_key(m, True), add="+")
                self.bind(f"<KeyRelease-{key}_{side}>", lambda e, m=mod: self._ctx_mod_key(m, False), add="+")
        self.bind("<FocusOut>", lambda e: self.after_idle(self._ctx_mods_clear), add="+")
        self.bind("<Control-f>", self._open_search)
        self.bind("<Control-F>", self._open_search)
        self.bind("<bracketleft>", lambda e: self._speed_step(-1, e))
        self.bind("<bracketright>", lambda e: self._speed_step(1, e))
        self.bind("<Control-h>", self._open_replace)
        self.bind("<Control-H>", self._open_replace)
        self.bind("<Control-m>", self._mute_shortcut)
        self.bind("<Control-M>", self._mute_shortcut)
        self.bind("<Home>",      self._on_home_key)
        self.bind("<End>",       self._on_end_key)
        for _k in "aA":   # Ctrl+A 자막 추가, Ctrl+Shift+A 전체 선택
            self.bind(f"<Control-{_k}>", _by_shift(self._add_subtitle_shortcut, self._on_select_all))
        self.bind("<Escape>",    self._on_escape_key)
        self.bind("<F2>",        self._edit_selected_text)
        for _k in "eE":
            self.bind(f"<Control-{_k}>", lambda e: self.export())
        self.bind("<Control-comma>", lambda e: self._open_settings())
        for _k in "wW":
            self.bind(f"<Control-{_k}>", lambda e: self._close_to_home())
        self.bind("<Control-plus>",  lambda e: self._on_zoom_key(e, True))
        self.bind("<Control-equal>", lambda e: self._on_zoom_key(e, True))
        self.bind("<Control-minus>", lambda e: self._on_zoom_key(e, False))
        self.bind("<Prior>",     self._on_page_up)     # Page Up
        self.bind("<Next>",      self._on_page_down)   # Page Down
        self.bind("<grave>",     self._on_speaker_key)
        for _k in "1234567890":
            self.bind(_k, self._on_speaker_key)
        for _k in SHIFT_DIGITS:   # Shift+1~0: 11~20번째 화자
            self.bind(f"<{_k}>", self._on_speaker_key)
        self.bind("m", self.merge_selected)
        self.bind("M", self.merge_selected)
        self.bind("t", self._fill_text_shortcut)
        self.bind("T", self._fill_text_shortcut)
        self.bind("s", self._split_subtitle_shortcut)
        self.bind("S", self._split_subtitle_shortcut)
        self.bind("v", self._toggle_video)
        self.bind("V", self._toggle_video)
        self.bind("f", self._review_next_check)
        self.bind("F", self._review_next_check)
        for _k, _w in (("q", "s"), ("Q", "s"), ("w", "e"), ("W", "e")):   # 재생 위치로 시작·끝 찍기
            self.bind(_k, lambda e, w=_w: self._mark_edge(w, e))
        self.bind("<Alt-Left>",        lambda e: self._nudge_edge("s", -1, e))
        self.bind("<Alt-Right>",       lambda e: self._nudge_edge("s", 1, e))
        self.bind("<Alt-Shift-Left>",  lambda e: self._nudge_edge("e", -1, e))
        self.bind("<Alt-Shift-Right>", lambda e: self._nudge_edge("e", 1, e))
        self.bind("<Alt-Up>",   lambda e: self._move_boundary_word(True))    # 윗줄과 단어 하나 주고받기
        self.bind("<Alt-Down>", lambda e: self._move_boundary_word(False))
        self.bind("<Control-Left>",  self._on_left_key)    # 재생 위치 조금씩 이동 (설정: Ctrl 간격)
        self.bind("<Control-Right>", self._on_right_key)
        try:
            # 한글 입력 상태(한영)에서 's' 키 위치에 대응하는 'ㄴ'도 동일하게 동작
            self.bind("ㄴ", self._split_subtitle_shortcut)
            self.bind("ㅡ", self.merge_selected)
            self.bind("ㅅ", self._fill_text_shortcut)
            self.bind("ㅍ", self._toggle_video)
            self.bind("ㄹ", self._review_next_check)
            self.bind("ㅂ", lambda e: self._mark_edge("s", e))
            self.bind("ㅈ", lambda e: self._mark_edge("e", e))
        except tk.TclError:
            pass
        for _ev in ("<KeyRelease>", "<ButtonRelease-1>", "<FocusIn>"):   # 상황별 단축키 줄 갱신
            self.bind_all(_ev, lambda e: self._schedule_ctx_keys(), add="+")
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ── 스타일 ────────────────────────────────
    def _build_styles(self):
        style = ttk.Style(self)
        style.theme_use("clam")

        style.configure("TFrame",       background=BG)
        style.configure("Side.TFrame",  background=BG2)
        style.configure("Top.TFrame",   background=BG3)
        style.configure("Media.TFrame", background=MEDIA_BG)

        style.configure("TLabel",
            background=BG, foreground=FG,
            font=(theme.FONT_FAMILY, 10))
        style.configure("Dim.TLabel",
            background=BG2, foreground=FG_DIM,
            font=(theme.FONT_FAMILY, 9))
        style.configure("MediaDim.TLabel",
            background=MEDIA_BG, foreground=FG_DIM,
            font=(theme.FONT_FAMILY, 9))
        style.configure("Title.TLabel",
            background=BG3, foreground=FG,
            font=(theme.FONT_FAMILY, 13, "bold"))
        style.configure("Header.TLabel",
            background=BG2, foreground=FG_DIM,
            font=(theme.FONT_FAMILY, 9, "bold"))

        style.configure("Accent.TButton",
            background=ACCENT, foreground="white",
            font=(theme.FONT_FAMILY, 10, "bold"),
            borderwidth=0, relief="flat", padding=(12, 6))
        style.map("Accent.TButton",
            background=[("active", "#6F569C"), ("pressed", "#5F4A85")])

        style.configure("Ghost.TButton",
            background=BG2, foreground=FG,
            font=(theme.FONT_FAMILY, 9),
            borderwidth=1, relief="flat", padding=(8, 4))
        style.map("Ghost.TButton",
            background=[("active", BG3), ("pressed", BORDER)])

        # 아이콘 전용 버튼 — 텍스트 없이 아이콘만, 정사각형에 가깝게
        style.configure("Icon.TButton",
            background=BG2, foreground=FG,
            font=(theme.FONT_FAMILY, 10),
            borderwidth=0, relief="flat", padding=(2, 2))
        style.map("Icon.TButton",
            background=[("active", BG3), ("pressed", BORDER)])

        style.configure("Media.TButton",
            background=BG3, foreground=FG,
            font=(theme.FONT_FAMILY, 11),
            borderwidth=0, relief="flat", padding=(10, 5))
        style.map("Media.TButton",
            background=[("active", "#333333"), ("pressed", "#111111")])

        style.configure("MediaPlay.TButton",
            background=ACCENT, foreground="white",
            font=(theme.FONT_FAMILY, 14, "bold"),
            borderwidth=0, relief="flat", padding=(12, 6))
        style.map("MediaPlay.TButton",
            background=[("active", "#6F569C")])

        style.configure("Danger.TButton",
            background="#2A1A2A", foreground="#FF6B8A",
            font=(theme.FONT_FAMILY, 9),
            borderwidth=0, relief="flat", padding=(8, 4))
        style.map("Danger.TButton",
            background=[("active", "#3A1A2A")])

        style.configure("Subs.Treeview",
            background=ROW_EVEN, fieldbackground=ROW_EVEN,
            foreground=FG, rowheight=36,
            font=(theme.FONT_FAMILY, 10), borderwidth=0)
        style.configure("Subs.Treeview.Heading",
            background=BG2, foreground=FG_DIM,
            font=(theme.FONT_FAMILY, 9, "bold"),
            relief="flat", borderwidth=0)
        style.map("Subs.Treeview",
            background=[("selected", ROW_SEL)],
            foreground=[("selected", FG)])

        style.configure("TEntry",
            fieldbackground=BG3, foreground=FG,
            insertcolor=FG, borderwidth=1)

        style.configure("TScrollbar",
            background=BG2, troughcolor=BG,
            arrowcolor=FG_DIM, borderwidth=0)

        style.configure("Media.Horizontal.TProgressbar",
            troughcolor=BG3, background=ACCENT,
            borderwidth=0, lightcolor=ACCENT, darkcolor=ACCENT)

    # ── UI 구성 ───────────────────────────────
    def _build_ui(self):
        # 상단 툴바 — Vrew처럼 아이콘(위) + 이름(아래) 버튼, 기능 묶음 사이 구분선
        TB_BG, TB_HOVER = "#2B2B2B", "#3A3A3A"
        # 창 내용 전체를 담는 칸: 창 크기를 끄는 동안 배치를 미루려고 따로 둠
        root = self._root_box = tk.Frame(self, bg=BG)
        root.pack_propagate(False)
        root.place(x=0, y=0)
        self.bind("<Configure>", self._on_window_resize, add=True)

        top = tk.Frame(self, bg=TB_BG)
        top.pack(in_=root, fill="x")
        tk.Frame(self, bg=BORDER, height=1).pack(in_=root, fill="x")
        self._top_bar = top   # 업데이트 배지 삽입용
        self._tb_btns = {}    # 이름 → 툴바 버튼 (튜토리얼 강조용)
        self._tb_icons = {}   # 이름 → 툴바 아이콘 캔버스 (단축키·저장 표시)

        def _defocus(fn):
            """버튼 실행 후 포커스를 루트로 돌려 스페이스바 재실행 방지."""
            def wrapper(*a, **k):
                fn(*a, **k)
                self.focus_set()
            return wrapper

        import tkinter.font as tkfont
        _ifont = tkfont.Font(self, family=theme.FONT_FAMILY, size=15)
        _lfont = tkfont.Font(self, family=theme.FONT_FAMILY, size=8)
        _hfont = tkfont.Font(self, family=theme.FONT_FAMILY, size=7)
        _ICON = round(_ifont.metrics("linespace") * 0.75)   # 선 아이콘 크기
        _ICON_H = _ifont.metrics("linespace") + 10   # 위쪽 얇은 줄은 단축키 배지 자리
        _TB_H = _ICON_H + _lfont.metrics("linespace") + 9

        def _tool(icon, label, cmd, tip, side="left", bg=TB_BG, hover=TB_HOVER,
                  fg=FG_DIM, fg_hover=FG):
            """아이콘 + 이름을 세로로 둔 툴바 버튼 (둥근 모서리 배경, set_on으로 켜짐 표시)."""
            w = max(_ICON + 24, _lfont.measure(label) + 16)
            cv = tk.Canvas(top, width=w, height=_TB_H, bg=TB_BG, highlightthickness=0,
                           cursor="hand2")
            cv.pack(side=side, padx=1, pady=5)
            cv.create_image(0, 0, anchor="nw", tags="box")
            cv.create_image(0, 0, image=line_icon(icon, _ICON, fg_hover if bg == TB_BG else fg), tags="icon")
            cv.create_text(0, 0, text=label, fill=fg, font=_lfont, tags="label")
            cv.create_rectangle(0, 0, 0, 0, fill=_BADGE_BG, outline="", state="hidden",
                                tags="hintbg")
            cv.create_text(0, 0, text="", fill=_BADGE_FG, anchor="ne", font=_hfont, tags="hint")
            state = {"on": False, "lit": False, "hover": False, "glow": None}

            def _paint():
                on, hv = state["on"], state["hover"]
                if state["glow"] and not hv:   # 은은한 점등 (배경색을 바꿔 가며 깜빡임)
                    fill, outline, lfg = state["glow"], ON_BORDER, ON_FG
                elif on:
                    fill, outline, lfg = (ON_BG_HOVER if hv else ON_BG), ON_BORDER, ON_FG
                elif state["lit"]:   # 점등 (예: 저장할 변경이 있을 때)
                    fill, outline, lfg = (ON_BG_HOVER if hv else ON_BG), None, ON_FG
                else:
                    fill = hover if hv else bg
                    outline, lfg = None, (fg_hover if hv else fg)
                # 안티앨리어싱된 둥근 배경 (툴바와 같은 색이면 그리지 않음)
                img = "" if (fill == TB_BG and not outline) else \
                    rounded_rect_image(w, _TB_H, ON_RADIUS, fill, outline)
                cv.itemconfigure("box", image=img)
                cv.itemconfigure("label", fill=lfg)

            def _layout():
                # 아이콘+이름 묶음을 실제로 그려진 범위 기준으로 세로 가운데에
                il, ll = _ifont.metrics("linespace"), _lfont.metrics("linespace")
                top = (_TB_H - (il + ll)) / 2
                cv.coords("icon", w / 2, top + il / 2)
                cv.coords("label", w / 2, top + il + ll / 2)
                bb = cv.bbox("icon", "label")
                if bb:
                    dy = (_TB_H - (bb[3] - bb[1])) / 2 - bb[1]
                    cv.move("icon", 0, dy)
                    cv.move("label", 0, dy)
                cv.coords("hint", w - 5, 2)
                bb = cv.bbox("hint") if cv.itemcget("hint", "text") else None
                if bb and bb[0] < 3:   # 버튼 폭을 넘으면 가운데 정렬해 잘리지 않게
                    cv.coords("hint", (w + bb[2] - bb[0]) / 2, 2)
                    bb = cv.bbox("hint")
                if bb:
                    cv.coords("hintbg", bb[0] - 3, bb[1], bb[2] + 2, bb[3])

            def _set_on(on):
                state["on"] = on
                _paint()

            def _set_lit(lit):
                state["lit"] = lit
                _paint()

            def _set_glow(fill):
                if fill != state["glow"]:
                    state["glow"] = fill
                    _paint()

            def _set_label(new_icon, new_label, new_tip, icon_fg=None):
                nonlocal w
                w = max(_ICON + 24, _lfont.measure(new_label) + 16)
                cv.configure(width=w)
                cv.itemconfigure("icon", image=line_icon(new_icon, _ICON, icon_fg or (fg_hover if bg == TB_BG else fg)))
                cv.itemconfigure("label", text=new_label)
                tt._text = new_tip
                _layout()
                _paint()

            cv.relayout = _layout
            cv.set_on = _set_on
            cv.set_lit = _set_lit
            cv.set_label = _set_label
            cv.set_glow = _set_glow
            _layout()
            _paint()
            run = _defocus(cmd)
            cv.bind("<Enter>", lambda e: (state.update(hover=True), _paint()))
            cv.bind("<Leave>", lambda e: (state.update(hover=False), _paint()))
            cv.bind("<Button-1>", lambda e: run())
            tt = Tooltip(cv, tip, delay=500)
            self._tb_btns[label] = cv
            self._tb_icons[label] = cv
            return cv

        def _sep(side="left"):
            f = tk.Frame(top, bg="#414141", width=1)
            f.pack(side=side, fill="y", padx=6, pady=12)
            return f

        tk.Frame(top, bg=TB_BG, width=6).pack(side="left")
        _tool("open", "열기", self.open_file, "자막 또는 음성/영상 열기  [Ctrl+O]")
        _tool("save", "저장", self.save_file, "저장  [Ctrl+S]")
        save_as = _tool("save_as", "다른 이름으로", self.save_file_as, "다른 이름으로 저장  [Ctrl+Shift+S]")
        sep_undo = _sep()
        undo = _tool("undo", "실행 취소", self._undo, "실행 취소  [Ctrl+Z]")
        redo = _tool("redo", "다시 실행", self._redo, "다시 실행  [Ctrl+Y]")
        # 창이 좁으면 단축키가 있는 버튼부터 숨김 (앞 묶음부터)
        self._tb_collapse = [[save_as], [sep_undo, undo, redo]]
        self._tb_hidden = []
        _sep()
        _tool("caption", "자동 자막", self._open_auto_transcribe, "음성을 인식해 자막 새로 만들기")
        _tool("speakers", "화자 분석", self._on_diarize_button, "화자 자동 분석")
        self._tb_btns["화자 분석"].bind("<Button-3>", lambda e: self._open_diarize_dialog())
        _tool("pen", "자막 교정", self._open_correction_dialog, "잘못 인식된 표기 찾아서 고치기")
        _tool("video", "영상", self._toggle_video, "영상 창 열기/닫기  [V]")
        _sep()
        _tool("home", "홈으로", self._close_to_home, "파일 닫고 처음 화면으로")

        # 오른쪽 끝부터: 내보내기(강조) → 설정 → 미지정 카운터
        tk.Frame(top, bg=TB_BG, width=6).pack(side="right")
        # 내보내기는 포인트 색으로 강조
        self._export_btn = _tool("export", "내보내기", self.export, "화자별 자막 내보내기",
                                 side="right", bg=theme.ACCENT, hover=theme.ACCENT_HOVER,
                                 fg="#FFFFFF", fg_hover="#FFFFFF")
        _tool("settings", "설정", self._open_settings, "설정", side="right")
        _tool("keys", "단축키", self._toggle_key_hints, "버튼에 단축키 표시 켜기/끄기", side="right")
        _sep(side="right")

        # 남은 작업: 확인 필요·미지정 줄 (누르면 그 줄로)
        def _todo_button(cmd):
            lb = tk.Label(top, text="", bg=TB_BG, fg=FG, cursor="hand2", padx=10, pady=4, bd=0,
                          highlightthickness=1, highlightbackground=TB_BG, font=(theme.FONT_FAMILY, 9))
            lb.bind("<Button-1>", lambda e: cmd())
            lb.bind("<Enter>", lambda e: lb.todo and lb.configure(bg="#454545"))
            lb.bind("<Leave>", lambda e: lb.todo and lb.configure(bg="#353535"))
            lb.todo = False

            def set_todo(text, todo):
                """남은 줄이 있으면 버튼 모양, 없으면 흐린 글자."""
                lb.todo = todo
                lb.configure(text=text, bg="#353535" if todo else TB_BG, fg=FG if todo else FG_DIM,
                             highlightbackground="#5A5A5A" if todo else TB_BG)
            lb.set_todo = set_todo
            return lb
        self.lbl_count = _todo_button(self._goto_next_unassigned)
        self.lbl_count.pack(side="right", padx=(0, 4), pady=8)
        self.lbl_check = _todo_button(self._review_next_check)   # 확신하지 못한 줄이 있을 때만 보임
        self._tb_frame = top
        self._tb_order = top.pack_slaves()
        top.bind("<Configure>", lambda e: self._fit_toolbar(), add=True)

        # 업데이트 배지 — 처음엔 숨겨둠, 신버전 감지 시 pack으로 표시
        self._update_btn = tk.Button(
            top, text="🆕  새로운 버전!",
            bg="#1E3A1E", fg="#4CAF50",
            relief="flat", bd=0, cursor="hand2",
            font=(theme.FONT_FAMILY, 9, "bold"),
            padx=10, pady=4,
            activebackground="#162E16", activeforeground="#6FCF6F"
        )
        # 처음엔 숨김 — 신버전 감지 시 command 설정 후 pack
        self._update_badge_anchor = top
        self._update_badge_latest = None

        # 하단 타임라인: 창 전체 폭 (본문보다 먼저 배치)
        self._build_media_panel(self)
        self._media_panel.pack(in_=root, fill="x", side="bottom")

        # 본문 영역 (사이드바 + 테이블)
        body = ttk.Frame(self)
        body.pack(in_=root, fill="both", expand=True)

        self._build_sidebar(body)
        right_col = ttk.Frame(body)
        right_col.pack(side="left", fill="both", expand=True)

        self._build_table(right_col)
        self.after(200, self._attach_tooltips)
        # 시작 후 잠시 뒤 업데이트 확인 (백그라운드, UI 렌더링을 막지 않음)
        self.after(1500, self._check_update_async)

        # 파일 없을 때 드롭 오버레이
        self._build_drop_overlay()

        # 어디를 클릭해도 content Entry 포커스/하이라이트 해제
        # (단, Entry 자체 클릭은 제외 — tkinter가 자동으로 포커스를 줌)
        self.bind_all("<Button-1>",  self._on_global_click, add=True)
        # 드래그가 진행되는 동안(B1-Motion)에도 한 번 더 검사 — Entry가 아닌
        # 위젯 위로 드래그가 넘어가는 첫 순간 확실하게 blur/커밋되도록 하는
        # 이중 안전장치 (예: 편집 중이던 Entry에서 시작된 드래그가 아니라도
        # 어떤 경로로든 Entry가 포커스를 유지한 채 드래그가 진행되는 것을 방지)
        self.bind_all("<B1-Motion>", self._on_global_click, add=True)

    # ── 드롭 존 오버레이 ─────────────────────
    def _build_drop_overlay(self):
        """파일 미로드 상태에서 보이는 홈 화면 (열기 카드 + 최근 파일)."""
        self.overlay = tk.Frame(self, bg=BG)
        self.overlay.place(relx=0, rely=0, relwidth=1, relheight=1)

        wrap = tk.Frame(self.overlay, bg=BG)
        wrap.place(relx=0.5, rely=0.45, anchor="center")

        # 열기 카드
        card = tk.Frame(wrap, bg=BG2, padx=70, pady=36,
                        highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="x")
        tk.Label(card, image=line_icon("caption", 44, FG), bg=BG2).pack(pady=(0, 6))
        tk.Label(card, text="파일을 여기에 끌어다 놓으세요",
                 bg=BG2, fg=FG, font=(theme.FONT_FAMILY, 15, "bold")).pack()
        tk.Label(card, text="SRT 자막 또는 음성·영상 파일",
                 bg=BG2, fg=FG_DIM, font=(theme.FONT_FAMILY, 10)).pack(pady=(6, 18))
        flat_button(card, "파일 열기", self.open_file, icon="open",
                    bg=ACCENT, fg="white", hover="#9A80C8",
                    font=(theme.FONT_FAMILY, 11, "bold"), padx=22, pady=9).pack()

        # 최근 파일 (홈 화면이 보일 때마다 갱신)
        self._recent_box = tk.Frame(wrap, bg=BG)

        tut = tk.Label(wrap, text="튜토리얼 다시 보기", bg=BG, fg=theme.FG_HINT,
                       cursor="hand2", font=(theme.FONT_FAMILY, 9))
        tut.pack(pady=(18, 0))
        tut.bind("<Enter>", lambda e: tut.configure(fg=FG_DIM))
        tut.bind("<Leave>", lambda e: tut.configure(fg=theme.FG_HINT))
        tut.bind("<Button-1>", lambda e: self._tutorial_start())
        self._tut_link = tut
        self._render_recent_files()

    @property
    def _unsaved(self):
        return self.__dict__.get("_unsaved_flag", False)

    @_unsaved.setter
    def _unsaved(self, value):
        value = bool(value)
        if value == self.__dict__.get("_unsaved_flag"):
            return
        self.__dict__["_unsaved_flag"] = value
        self._update_title()
        ic = getattr(self, "_tb_icons", {}).get("저장")
        if ic is not None:   # 저장 안 된 변경이 있으면 저장 버튼을 점등
            ic.set_lit(value)

    # 버튼 우상단에 표시할 단축키
    _TB_KEY_HINTS = {"열기": "Ctrl+O", "저장": "Ctrl+S", "다른 이름으로": "Ctrl+Shift+S",
                     "실행 취소": "Ctrl+Z", "다시 실행": "Ctrl+Y",
                     "영상": "V",
                     "내보내기": "Ctrl+E", "설정": "Ctrl+,", "홈으로": "Ctrl+W"}

    def _toolbar_need(self):
        """툴바에 놓인 것들이 차지하는 폭."""
        total = 0
        for w in self._tb_frame.pack_slaves():
            px = w.pack_info().get("padx", 0)
            px = sum(map(int, px)) if isinstance(px, tuple) else int(px) * 2
            total += w.winfo_reqwidth() + px
        return total

    _RESIZE_WAIT = 120   # 창 크기를 끌다가 이만큼(ms) 멈추면 내용을 맞춤

    @staticmethod
    def _mouse_held():
        """마우스 왼쪽 버튼이 눌려 있는지 (창 테두리를 끄는 중에는 Tk 이벤트가 안 옴)."""
        try:
            import ctypes
            u = ctypes.windll.user32
            return bool(u.GetAsyncKeyState(0x02 if u.GetSystemMetrics(23) else 0x01) & 0x8000)
        except Exception:
            return False

    def _on_window_resize(self, e):
        """창 크기를 끄는 동안은 내용을 매번 다시 배치하지 않고, 멈추면 한 번에 맞춘다."""
        if e.widget is not self or self.__dict__.get("_root_size") == (e.width, e.height):
            return
        self._root_size = (e.width, e.height)
        job = self.__dict__.get("_resize_job")
        if job:
            self.after_cancel(job)
            self._resize_job = None
        if self._mouse_held():
            self._resize_job = self.after(self._RESIZE_WAIT, self._fit_root)
        else:
            self._fit_root()

    def _fit_root(self):
        self._resize_job = None
        w, h = self._root_size
        self._root_box.place_configure(width=w, height=h)

    def _fit_toolbar(self):
        """창 폭에 맞춰 덜 쓰는 툴바 버튼을 숨기거나 되살린다."""
        top = getattr(self, "_tb_frame", None)
        if top is None:
            return
        avail = top.winfo_width()
        if avail <= 1:
            return
        while self._toolbar_need() > avail and len(self._tb_hidden) < len(self._tb_collapse):
            group = self._tb_collapse[len(self._tb_hidden)]
            self._tb_hidden.append([(w, w.pack_info()) for w in group])
            for w in group:
                w.pack_forget()
        while self._tb_hidden:
            group = self._tb_hidden[-1]
            extra = sum(w.winfo_reqwidth() + 14 for w, _ in group)
            if self._toolbar_need() + extra > avail:
                break
            self._tb_hidden.pop()
            for w, info in group:
                packed = set(top.pack_slaves())
                order = self._tb_order[self._tb_order.index(w) + 1:]
                nxt = next((o for o in order if o in packed), None)
                info = {k: v for k, v in info.items() if k != "in"}
                w.pack(**info, **({"before": nxt} if nxt is not None else {}))

    def _toggle_key_hints(self):
        on = not getattr(self, "_key_hints_on", False)
        self._apply_key_hints(on)
        cfg = _load_config()
        cfg["show_key_hints"] = on
        _save_config(cfg)

    def _apply_key_hints(self, on):
        """주요 버튼 우상단에 단축키 배지를 띄우거나 숨긴다 (버튼 크기는 그대로)."""
        self._key_hints_on = on
        for label, ic in self._tb_icons.items():
            key = self._TB_KEY_HINTS.get(label, "")
            ic.itemconfigure("hint", text=key if on else "")
            ic.itemconfigure("hintbg", state="normal" if on and key else "hidden")
            ic.relayout()
        for badge in getattr(self, "_key_badges", []):
            badge.destroy()
        self._key_badges = []
        if on:
            for widget, key in ((self._split_btn, "S"), (self._merge_btn, "M"), (self._add_btn, "Ctrl+A"), (self._del_btn, "Ctrl+D"),
                                (self._vol_icon, "Ctrl+M"), (self.btn_play, "Space"), (self.lbl_check, "F"),
                                (self.btn_prev, "←"), (self.btn_next, "→")):
                badge = tk.Label(self, text=key, bg=_BADGE_BG, fg=_BADGE_FG,
                                 font=(theme.FONT_FAMILY, 7), padx=3, pady=0)
                # 버튼 우상단 바로 위에 띄움 (레이아웃에 영향 없음)
                badge.place(in_=widget, relx=1.0, x=2, y=4, anchor="se")
                badge.lower(self.overlay)   # 홈 화면이 떠 있으면 가려지게
                badge.bind("<Button-1>", lambda e, w=widget: w.event_generate("<Button-1>"))
                badge.bind("<ButtonRelease-1>",
                           lambda e, w=widget: w.event_generate("<ButtonRelease-1>", x=1, y=1))
                self._key_badges.append(badge)
        toggle = self._tb_btns.get("단축키")
        if toggle is not None:   # 켜짐: 둥근 테두리 + 연한 배경
            toggle.set_on(on)

    def _set_doc_title(self, name):
        """창 제목에 표시할 파일 이름을 바꾼다 (None이면 앱 이름만)."""
        self._doc_name = name
        self._update_title()

    def _update_title(self, suffix=""):
        base = f"SRT Speaker Editor v{APP_VERSION}"
        name = getattr(self, "_doc_name", None)
        mark = "● " if self._unsaved and name else ""   # 저장 안 된 변경 표시
        self.title(mark + (f"{name} - {base}" if name else base) + suffix)

    def _hide_overlay(self):
        self.overlay.place_forget()

    def _render_recent_files(self):
        """홈 화면의 최근 파일 목록을 다시 그린다."""
        import os
        box = self._recent_box
        for w in box.winfo_children():
            w.destroy()
        paths = self._recent_files()
        if not paths:
            box.pack_forget()
            return
        box.pack(fill="x", pady=(22, 0), before=self._tut_link)
        tk.Label(box, text="최근 파일", bg=BG, fg=FG_DIM,
                 font=(theme.FONT_FAMILY, 9, "bold")).pack(anchor="w", padx=2, pady=(0, 6))
        for p in paths:
            row = tk.Frame(box, bg=BG2, cursor="hand2")
            row.pack(fill="x", pady=2)
            icon = tk.Label(row, image=line_icon("caption", 20, FG_DIM), bg=BG2, cursor="hand2")
            icon.pack(side="left", padx=(12, 8), pady=6)
            text = tk.Frame(row, bg=BG2, cursor="hand2")
            text.pack(side="left", fill="x", expand=True, pady=6)
            name = tk.Label(text, text=os.path.basename(p), bg=BG2, fg=FG, cursor="hand2",
                            font=(theme.FONT_FAMILY, 10, "bold"), anchor="w")
            name.pack(fill="x")
            folder = tk.Label(text, text=os.path.dirname(p), bg=BG2, fg="#9A9A9A",
                              cursor="hand2", font=(theme.FONT_FAMILY, 8), anchor="w")
            folder.pack(fill="x")
            parts = (row, icon, text, name, folder)
            for w in parts:
                w.bind("<Enter>", lambda e, ps=parts: [x.configure(bg=BG3) for x in ps])
                w.bind("<Leave>", lambda e, ps=parts: [x.configure(bg=BG2) for x in ps])
                w.bind("<Button-1>", lambda e, path=p: self._open_paths([path]))
            Tooltip(name, p, delay=500)

    def _show_overlay(self):
        self._render_recent_files()
        self.overlay.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.overlay.lift()

    # ── 드래그 앤 드롭 설정 ──────────────────
    def _attach_tooltips(self):
        """주요 위젯에 마우스오버 툴팁을 붙임."""
        T = Tooltip

        # ── 재생 컨트롤 ──────────────────────
        T(self.btn_stop, "처음으로 이동")
        T(self.btn_prev, "뒤로 이동  [←]  (Shift: 크게)")
        T(self.btn_play, "재생 / 일시정지  [Space]")
        T(self.btn_next, "앞으로 이동  [→]  (Shift: 크게)")
        T(self._vol_icon,   "음소거 켜기/끄기  [Ctrl+M]")
        T(self._vol_canvas, "볼륨 조절  (드래그)\n현재: " + str(self._vol_var) + "%")
        T(self._pb_canvas,  "재생 위치 이동  (클릭/드래그)")
        T(self.lbl_dur, "총 재생 시간")

        # ── 헤더 / 카운터 ─────────────────────
        T(self._hdr_canvas, "컬럼 경계를 좌우로 드래그해 너비 조절")
        T(self.lbl_count,   "화자가 없는 줄\n클릭 → 다음 미지정 줄로 이동")
        T(self.lbl_check,   "확신이 낮은 줄\n클릭·F → 다음 ? 줄 듣기\n숫자키로 정하면 다음 ? 줄로")

    def _setup_dnd(self):
        """tkinterdnd2가 있으면 DnD, 없으면 조용히 무시"""
        try:
            from tkinterdnd2 import DND_FILES
            self._dnd_enabled = True
            self._dnd_register(DND_FILES)
        except Exception:
            self._dnd_enabled = False
            self._setup_dnd_fallback()

    def _dnd_register(self, DND_FILES):
        """tkinterdnd2 방식으로 등록 - 가능한 모든 위젯에"""
        targets = [self, self.overlay, self.canvas, self.media_panel]
        for widget in targets:
            try:
                widget.drop_target_register(DND_FILES)
                widget.dnd_bind("<<Drop>>", self._on_dnd_drop)
            except Exception:
                pass

    def _setup_dnd_fallback(self):
        """tkinterdnd2 없는 환경: overlay 클릭으로 파일 선택"""
        # overlay가 이미 파일 열기 버튼을 갖고 있으므로 추가 안내만
        pass

    def _on_dnd_drop(self, event):
        """드롭된 파일 경로 처리"""
        raw = event.data.strip()
        paths = re.findall(r'\{([^}]+)\}|(\S+)', raw)
        self._open_paths([p[0] or p[1] for p in paths])


    def _check_update_async(self):
        import threading as _threading
        _threading.Thread(target=self._fetch_latest_version, daemon=True).start()

    def _fetch_latest_version(self):
        latest = fetch_latest_version()
        if not latest:
            return
        self._latest_version_cache = latest
        if is_newer(latest, APP_VERSION):
            try:
                self.after(0, lambda v=latest: self._show_update_badge(v))
            except (RuntimeError, tk.TclError):   # 그 사이 앱이 닫힘
                pass

    def _show_update_badge(self, latest_ver):
        try:
            btn = self._update_btn
            btn.configure(command=lambda v=latest_ver: self._on_update_click(v))
            if not btn.winfo_ismapped():
                # 우측 버튼 그룹들(설정/내보내기/화자분석)이 이미 side="right"로
                # 채워진 뒤에 마지막으로 packing되므로, 그 왼쪽(화자 분석 버튼
                # 바로 왼쪽 빈 공간)에 자연스럽게 자리잡는다.
                btn.pack(side="right", padx=(0, 6), pady=10)
                btn.lift()
        except Exception as e:
            import traceback; traceback.print_exc()

    # ── 종료 처리 ─────────────────────────────
    def _on_close(self, before_exit=None):
        """종료 (저장 확인). 실제로 닫게 되면 before_exit()을 먼저 부른다 (업데이트 후 새 버전 실행 등)."""
        if self._unsaved and self.subtitles:
            ans = messagebox.askyesnocancel("저장 안 됨", "저장하지 않은 변경이 있어요. 저장하고 종료할까요?", parent=self, yes="저장", no="저장 안 함")
            if ans is None:    # 취소
                return
            if ans:            # 예 → 저장 후 종료 (저장 실패·취소면 종료하지 않음)
                self.save_file()
                if self._unsaved:
                    self.save_file_as()
                    if self._unsaved:
                        return
            else:             # 아니오 → 변경을 버리므로 백업도 지움
                self._clear_backup()
        self._remember_view()
        if getattr(self, "_vol_save_job", None):
            self._save_volume()
        self._stop_progress_poll()
        self.player.stop()
        if before_exit:
            before_exit()
        self.destroy()

    def destroy(self):
        self._stop_progress_poll()
        self.player.stop()
        ime = getattr(self, "_ime_overlay", None)
        if ime is not None:
            ime.unhook_all()
        try:   # 배속용으로 만든 소리 파일 정리
            from . import stretch
            self.player.release()
            stretch.clear()
        except Exception:
            pass
        try:   # 남은 예약 작업이 앱이 닫힌 뒤 실행되며 오류를 내지 않게
            for job in self.tk.splitlist(self.tk.call("after", "info")):
                self.tk.call("after", "cancel", job)
        except tk.TclError:
            pass
        super().destroy()


# ─────────────────────────────────────────────
#  tkinterdnd2 지원 여부에 따라 루트 클래스 선택
# ─────────────────────────────────────────────
def main():
    set_app_id()
    try:
        from tkinterdnd2 import TkinterDnD

        # SRTEditor.__init__ → super()로 TkinterDnD.Tk 초기화
        class SRTEditorDnD(SRTEditor, TkinterDnD.Tk):
            """tkinterdnd2 기반 드래그앤드롭 지원 버전"""

        app = SRTEditorDnD()
        app.mainloop()

    except ImportError:
        # tkinterdnd2 없는 경우: 기본 Tk (드래그앤드롭 비활성)
        app = SRTEditor()
        app.mainloop()
    except Exception as e:
        # tkinterdnd2 관련 에러면 기본 Tk로 재시도, 그 외 에러는 보여줌
        import traceback, tkinter as _tk, tkinter.messagebox as _mb
        err_msg = traceback.format_exc()
        try:
            root = _tk.Tk()
            root.withdraw()
            _mb.showerror("시작 오류", f"앱 초기화 중 오류가 발생했습니다:\n\n{err_msg[:800]}")
            root.destroy()
        except Exception:
            print(err_msg)
        try:
            app = SRTEditor()
            app.mainloop()
        except Exception:
            print(traceback.format_exc())
