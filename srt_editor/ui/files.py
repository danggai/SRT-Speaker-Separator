"""SRT/미디어 열기·저장·내보내기."""
import os
import re
import tempfile
import threading
from collections import defaultdict
from tkinter import filedialog
from .. import dialogs as messagebox

from .. import srt_io
from ..config import _load_config, _save_config
from ..media import MEDIA_EXTS, MEDIA_PATTERN
from ..widgets import show_toast
from ..srt_io import (
    DEFAULT_DISPLAY_PATTERN,
    display_to_regex,
    parse_srt,
    read_srt_meta,
    write_srt,
    write_srt_tagged,
)

_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}


def _safe_filename(name):
    """파일 이름에 쓸 수 없는 문자를 뺀 이름."""
    name = _BAD_CHARS.sub("", name).strip().rstrip(".")
    if name.upper() in _RESERVED:
        name = f"_{name}"
    return name


class FileMixin:
    """SRT/미디어 열기·저장·내보내기."""

    # ── 파일 열기 ─────────────────────────────
    def _close_to_home(self):
        """현재 파일을 닫고 초기 상태(홈)로 돌아감. 미저장 시 확인."""
        if self._unsaved:
            ans = messagebox.askyesnocancel("저장 안 됨", "저장하지 않은 변경이 있어요. 저장하고 닫을까요?", parent=self, yes="저장", no="저장 안 함")
            if ans is None:   # 취소
                return
            if not ans:       # 아니오 → 변경을 버리므로 백업도 지움
                self._clear_backup()
            if ans:           # 예 → 저장
                self.save_file()
                if self._unsaved:  # 저장 실패(경로 없음 등)
                    self.save_file_as()
                    if self._unsaved:
                        return

        self._remember_view()
        # 초기 상태로 리셋
        self._push_undo()
        self.subtitles     = []
        self.speakers      = []
        self.speaker_colors = {}
        self._auto_kept    = {}
        self.save_path     = None
        self.media_path    = None
        self._unsaved      = False
        self._undo_stack   = []
        self._redo_stack   = []

        self.player.stop()
        self._set_doc_title(None)

        self._rebuild_ts_cache()
        self._update_scrollregion()
        self._fill_slots(0)
        self._render_speakers()
        self._update_count()
        self._pb_redraw()
        # 파형 초기화
        self._waveform = None
        self._wf_loading   = False
        try:
            self._set_media_label(None)
        except Exception:
            pass

        # 진짜 홈 화면(드래그앤드롭 안내 오버레이)을 다시 표시
        self._show_overlay()

    def open_file(self):
        """자막(.srt) 또는 음성/영상 파일을 선택해 연다 (드래그 앤 드롭과 같은 처리)."""
        paths = filedialog.askopenfilenames(
            title="자막(.srt) 또는 음성/영상 파일 선택",
            filetypes=[
                ("자막 및 미디어 파일", "*.srt " + MEDIA_PATTERN),
                ("SRT 자막 파일", "*.srt"),
                ("음성/영상 파일", MEDIA_PATTERN),
                ("모든 파일", "*.*"),
            ],
            parent=self)
        if paths:
            self._open_paths(list(paths))

    _MAX_RECENT_FILES = 5

    def _add_recent_file(self, path):
        """최근 파일 목록 맨 앞에 추가 (임시 폴더의 파일은 제외)."""
        import tempfile
        path = os.path.abspath(path)
        if os.path.dirname(path) == os.path.abspath(tempfile.gettempdir()):
            return
        cfg = _load_config()
        recent = [p for p in cfg.get("recent_files", []) if p != path]
        cfg["recent_files"] = [path] + recent[:self._MAX_RECENT_FILES - 1]
        _save_config(cfg)

    _MAX_VIEW_STATES = 30

    def _remember_view(self):
        """지금 파일의 스크롤 위치와 선택한 줄을 기억 (다음에 열 때 복원)."""
        path = getattr(self, "save_path", None) or getattr(self, "filepath", None)
        if not path or not self.subtitles:
            return
        import tempfile
        path = os.path.abspath(path)
        if os.path.dirname(path) == os.path.abspath(tempfile.gettempdir()):
            return   # 튜토리얼 예제 등 임시 파일은 기억하지 않음
        cfg = _load_config()
        views = cfg.get("view_states", {})
        views.pop(path, None)
        views[path] = {"top": self._vscroll_top, "sel": getattr(self, "_selected_row_idx", None)}
        while len(views) > self._MAX_VIEW_STATES:   # 오래된 것부터 지움
            views.pop(next(iter(views)))
        cfg["view_states"] = views
        _save_config(cfg)

    def _restore_view(self, path):
        view = _load_config().get("view_states", {}).get(os.path.abspath(path))
        if not view or not self.subtitles:
            return
        n = len(self.subtitles)
        top = view.get("top") or 0
        if 0 < top < n:
            self._vscroll_to(top)
        sel = view.get("sel")
        if isinstance(sel, int) and 0 <= sel < n:
            self._select_row(sel, seek=False)

    def _recent_files(self):
        """존재하는 최근 파일 목록 (사라진 파일은 설정에서도 지움)."""
        cfg = _load_config()
        old = cfg.get("recent_files", [])
        alive = [p for p in old if os.path.isfile(p)]
        if alive != old:
            cfg["recent_files"] = alive
            _save_config(cfg)
        return alive

    @staticmethod
    def _media_without_srt(media_paths):
        """같은 이름의 SRT가 없는 미디어 (이름이 같고 확장자만 다르면 첫 파일만)."""
        out = {}
        for p in media_paths:
            base = os.path.splitext(p)[0]
            if not os.path.isfile(base + ".srt"):
                out.setdefault(os.path.normcase(os.path.abspath(base)), p)
        return list(out.values())

    def _open_paths(self, paths):
        """열기·드래그 앤 드롭 공용: SRT는 바로, 미디어만이면 동명 SRT 또는 자동 생성 (여러 개면 차례로)."""
        srt_paths   = [p for p in paths if p.lower().endswith(".srt")]
        media_paths = [p for p in paths
                       if os.path.splitext(p.lower())[1] in MEDIA_EXTS]

        def stem(p):
            return os.path.normcase(os.path.splitext(p)[0])
        todo = self._media_without_srt(media_paths)
        if len(todo) > 1 and {stem(p) for p in srt_paths} <= {stem(p) for p in media_paths}:
            self._ask_auto_transcribe(todo[0], batch=todo, skipped=len(media_paths) - len(todo))
        elif srt_paths:
            self._load_srt(srt_paths[0])
            if media_paths:
                self._load_media(media_paths[0])
        elif media_paths:
            mp = (todo or media_paths)[0]
            srt_candidate = os.path.splitext(mp)[0] + ".srt"
            if os.path.isfile(srt_candidate):
                # 동명 SRT 있으면 바로 로드
                self._load_srt(srt_candidate)
                self._load_media(mp)
            else:
                self._load_media(mp)
                self._ask_auto_transcribe(mp)
        elif paths:
            self._load_srt(paths[0])

    def _load_srt(self, path):
        self._remember_view()   # 열려 있던 파일의 위치부터 기억
        try:
            self.subtitles = parse_srt(path)
        except Exception as e:
            messagebox.showerror("열기 실패", f"파일을 읽지 못했어요.\n{e}", parent=self)
            return

        self.filepath  = path
        self.save_path = path
        self._add_recent_file(path)
        # 다른 파일의 편집 기록으로 실행 취소되지 않도록 기록을 비운다
        self._undo_stack = []
        self._redo_stack = []
        _fname = os.path.splitext(os.path.basename(path))[0]
        self._set_doc_title(_fname)

        self.speaker_colors = {}
        # ── 파일 끝 메타 복원 ──────────────────
        meta = read_srt_meta(path)
        # 저장된 화자 순서를 먼저 따르고, 없는 화자는 등장 순서로 뒤에 추가
        self.speakers = list(dict.fromkeys(
            sp for sp in meta.get("speakers", []) if isinstance(sp, str) and sp))
        for sub in self.subtitles:
            sp = sub.get("speaker", "")
            if sp and sp not in self.speakers:
                self.speakers.append(sp)

        self._restore_speaker_colors(meta.get("speaker_colors"))
        self._restore_auto_colors(meta.get("auto_colors"))
        if "display_pattern" in meta:
            srt_io.g_display_pattern = meta["display_pattern"]
            try:
                srt_io.g_speaker_pattern = display_to_regex(srt_io.g_display_pattern)
            except Exception:
                pass

        self._restore_lanes(meta)

        self._hide_overlay()
        self._unsaved = False
        self._rebuild_ts_cache()
        self._render_speakers()
        self._render_rows()
        self.after_idle(lambda p=path: self._restore_view(p))   # 마지막으로 보던 위치로
        self._schedule_ctx_keys()

        # 동명 미디어 파일 자동 로드
        self._try_load_sibling_media(path)

    def _add_lane_meta(self, meta):
        """직접 옮긴 자막의 타임라인 줄을 메타에 기록 (자동 배치는 None)."""
        lanes = [s["_lane"] if isinstance(s.get("_lane"), int) else None for s in self.subtitles]
        if any(ln is not None for ln in lanes):
            meta["lanes"] = getattr(self, "_wf_num_lanes", 2)
            meta["sub_lanes"] = lanes
        # 화자 분석이 자동으로 정한 줄·확인 필요 줄 (다시 분석할 때 직접 지정한 줄만 기준으로 쓰도록)
        if len(getattr(self, "_wf_tracks", ())) > 1:   # 파형 줄별 트랙
            meta["wave_tracks"] = self._wf_row_tracks()
        if any(s.get("_gaps") for s in self.subtitles):   # 단어 사이 틈 (1/100초)
            meta["word_gaps"] = [[round(g * 100) for g in s.get("_gaps") or ()] for s in self.subtitles]
        auto = [i for i, s in enumerate(self.subtitles) if s.get("_auto")]
        if auto:
            meta["auto_lines"] = auto
            meta["check_lines"] = [i for i, s in enumerate(self.subtitles) if s.get("_check")]

    def _restore_lanes(self, meta):
        """메타의 자막별 타임라인 줄을 복원."""
        self._wf_num_lanes = 0   # 이 파일에 필요한 줄 수로 다시 계산
        wt = meta.get("wave_tracks")
        self._wf_rows_saved = [t for t in wt if isinstance(t, int)] if isinstance(wt, list) else None
        tracks = getattr(self, "_wf_tracks", ())
        if self._wf_rows_saved and len(tracks) > 1:   # 미디어를 먼저 열었으면 바로 적용
            rows = [t for t in self._wf_rows_saved if t < len(tracks)][:self._WF_MAX_ROWS]
            if rows:
                self._wf_set_rows(rows)
        sub_lanes = meta.get("sub_lanes")
        if isinstance(sub_lanes, list) and len(sub_lanes) == len(self.subtitles):
            old = None not in sub_lanes   # 1.7 이전 파일은 자동 배치도 숫자로 저장돼 있어 0은 자동으로 봄
            for sub, ln in zip(self.subtitles, sub_lanes):
                if isinstance(ln, int) and not (old and ln == 0):
                    sub["_lane"] = ln
        n_sub = len(self.subtitles)
        wg = meta.get("word_gaps")
        if isinstance(wg, list) and len(wg) == n_sub:
            for sub, g in zip(self.subtitles, wg):
                if isinstance(g, list) and g and all(isinstance(v, int) for v in g):
                    sub["_gaps"] = [v / 100 for v in g]
        for key, flag in (("auto_lines", "_auto"), ("check_lines", "_check")):
            idx = meta.get(key)
            if isinstance(idx, list):
                for i in idx:
                    if isinstance(i, int) and 0 <= i < n_sub:
                        self.subtitles[i][flag] = True
        self._wf_lanes_src = None
        self._wf_img_cache = None

    def _try_load_sibling_media(self, srt_path):
        """SRT와 같은 폴더, 같은 이름의 미디어 파일이 있으면 자동 로드"""
        base = os.path.splitext(srt_path)[0]
        for ext in MEDIA_EXTS:
            candidate = base + ext
            if os.path.isfile(candidate):
                self._load_media(candidate)
                return

    def _load_media(self, path):
        if not self.player._init_pygame():
            messagebox.showwarning("미디어 재생", "소리 재생 부품을 불러오지 못했어요.", parent=self)
            return

        self.player.stop()
        self.player._filepath = path
        self.player._position = 0.0
        self.player._duration = 0.0
        self._reset_play_speed()
        self.media_path = path

        name = os.path.basename(path)
        self._set_media_label(name)
        self.media_progress_var.set(0)
        self.lbl_dur.configure(text="…")   # 조회 중 표시
        self.lbl_pos.configure(text="0:00:00")
        self.btn_play.configure(text="▶")
        self.after(100, self._pb_redraw)

        # duration 조회를 백그라운드에서 수행 → UI 블로킹 없음
        def _fetch():
            dur = self.player._get_duration(path)
            # 여전히 같은 파일이 로드된 경우에만 반영
            def _apply():
                if self.media_path == path:
                    self.player._duration = dur
                    self.lbl_dur.configure(text=self._fmt_time(dur))
                    # 진행바 현재 위치가 0이면 비율 재계산을 위해 명시적으로 0 재설정
                    if self.media_progress_var.get() == 0:
                        self.media_progress_var.set(0)
                    self._pb_redraw()
            self.after(0, _apply)

        threading.Thread(target=_fetch, daemon=True).start()

        # 파형 추출 시작 (영상은 소리를 뽑은 뒤)
        self._waveform = None
        self._pb_redraw()
        if self._is_video():
            self._prepare_video_audio(path)
        else:
            self._extract_waveform(path)
            self._prepare_play_audio(path)

    # ── 전체 저장 ─────────────────────────────
    def _do_write_srt(self, path):
        """실제 SRT 파일 쓰기 + 타이틀/상태 갱신. 성공 시 True 반환."""
        try:
            meta = {}
            if self.speakers:
                meta["speakers"] = list(self.speakers)
            if self.speaker_colors:
                meta["speaker_colors"] = self.speaker_colors
            auto = self._auto_color_meta()
            if auto:
                meta["auto_colors"] = auto
            if srt_io.g_display_pattern != DEFAULT_DISPLAY_PATTERN:
                meta["display_pattern"] = srt_io.g_display_pattern
            self._add_lane_meta(meta)
            write_srt_tagged(self.subtitles, path, meta or None, sidecar=True)
            self._clear_backup()   # 저장했으니 백업은 필요 없음 (경로가 바뀌기 전 이름으로 지움)
            self._unsaved = False
            self.save_path = path
            self._add_recent_file(path)
            self._remember_view()
            _fn = os.path.splitext(os.path.basename(path))[0]
            self._set_doc_title(_fn)
            self._update_title("  ✓")
            self.after(800, self._update_title)
            show_toast(self, f"저장했습니다  ·  {os.path.basename(path)}")
            return True
        except Exception as e:
            messagebox.showerror("저장 실패", str(e), parent=self)
            return False

    def save_file(self):
        """저장 — 경로 있으면 바로 덮어쓰기, 없으면 처음 한 번만 경로 묻기."""
        if not self.subtitles:
            messagebox.showwarning("저장", "저장할 자막이 없어요.", parent=self)
            return
        if self.save_path:
            # 경로 확정 → 바로 덮어쓰기
            self._do_write_srt(self.save_path)
        else:
            # 처음 저장 → 경로 선택
            self.save_file_as()

    def save_file_as(self):
        """다른 이름으로 저장 — 항상 파일 선택 창 표시."""
        if not self.subtitles:
            messagebox.showwarning("저장", "저장할 자막이 없어요.", parent=self)
            return

        # 기본 디렉터리/파일명 결정
        # 우선순위: 마지막 저장 경로 > 원본 SRT 경로 > 현재 디렉터리
        if self.save_path:
            init_dir  = os.path.dirname(self.save_path)
            init_file = os.path.basename(self.save_path)
        elif hasattr(self, "filepath") and self.filepath:
            base      = os.path.splitext(os.path.basename(self.filepath))[0]
            init_dir  = os.path.dirname(self.filepath)
            init_file = f"{base}_tagged.srt"
        else:
            init_dir  = ""
            init_file = "output.srt"

        path = filedialog.asksaveasfilename(
            title="다른 이름으로 저장",
            initialfile=init_file,
            initialdir=init_dir,
            defaultextension=".srt",
            filetypes=[("SRT 파일", "*.srt"), ("모든 파일", "*.*")],
            confirmoverwrite=False,   # OS 다이얼로그 덮어쓰기 확인 비활성
            parent=self)
        if not path:
            return

        # 파일 존재 시 간단한 확인만
        if os.path.exists(path):
            if not messagebox.askyesno("덮어쓰기", f"'{os.path.basename(path)}' 파일이 이미 있어요. 덮어쓸까요?", parent=self, yes="덮어쓰기", no="취소"):
                return

        self._do_write_srt(path)

    def _update_count(self):
        total      = len(self.subtitles)
        unassigned = sum(1 for s in self.subtitles if not s["speaker"])
        if total == 0:
            self.lbl_count.set_todo("", False)
        elif unassigned == 0:
            self.lbl_count.set_todo("미지정 없음", False)
        else:
            self.lbl_count.set_todo(f"미지정 {unassigned}줄", True)
        self._update_check_count()

    def _update_check_count(self):
        """화자 분석이 확신하지 못한 줄 수 (없으면 숨김)."""
        lbl = getattr(self, "lbl_check", None)
        if lbl is None:
            return
        n = sum(1 for s in self.subtitles if s.get("_check"))
        if n:
            lbl.set_todo(f"확인 필요 {n}줄", True)
            if not lbl.winfo_ismapped():
                lbl.pack(side="right", padx=(0, 6), pady=8, after=self.lbl_count)
        elif lbl.winfo_ismapped():
            lbl.pack_forget()
        self._fit_toolbar()   # 카운터가 생기거나 사라지면 툴바 폭이 바뀜
        extra = self._CHECK_NUM_EXTRA if n else 0
        if extra != self.__dict__.get("_num_extra", 0):   # ? 표시 자리만큼 번호 칸을 넓히거나 되돌림
            self._num_extra = extra
            self._relayout()
        self._update_diarize_button()

    def _goto_next_check(self):
        self._goto_next_line(lambda s: s.get("_check"))

    def _goto_next_unassigned(self):
        self._goto_next_line(lambda s: not s["speaker"])

    def _goto_next_line(self, want):
        """현재 선택/스크롤 위치 이후 조건에 맞는 첫 줄로 순환 이동."""
        if not self.subtitles:
            return

        # 현재 선택 줄 다음부터 (선택 없으면 화면 맨 위 줄부터) 순환 탐색
        start = getattr(self, "_selected_row_idx", None)
        if start is None or start >= len(self.subtitles):
            start = self._vscroll_top - 1

        n = len(self.subtitles)
        for offset in range(1, n + 1):
            idx = (start + offset) % n
            if want(self.subtitles[idx]):
                self._scroll_to_row(idx)
                self._select_row(idx)   # 숫자 키가 이 줄에 적용되도록 선택도 옮김
                self.focus_set()
                return

    # ── 내보내기 ──────────────────────────────
    def export(self):
        if not self.subtitles:
            messagebox.showwarning("내보내기", "내보낼 자막이 없어요.", parent=self)
            return
        unassigned = sum(1 for s in self.subtitles if not s["speaker"])
        if unassigned:
            go = messagebox.askyesnocancel(
                "내보내기", f"화자가 없는 자막이 {unassigned}줄 있어요.\n그대로 내보내면 _untagged.srt 파일로 따로 저장돼요.",
                parent=self, yes="그 줄로 가기", no="그대로 내보내기")
            if go:
                self._goto_next_unassigned()
            if go or go is None:
                return
        src = getattr(self, "save_path", None) or self.filepath
        init_dir = os.path.dirname(os.path.abspath(src)) if src else ""
        if init_dir and os.path.normcase(init_dir) == os.path.normcase(
                os.path.abspath(tempfile.gettempdir())):
            init_dir = ""   # 임시 폴더면 같은 폴더로 내보내지 않음
        mode = self._opt("export_dir_mode")
        if mode == "same" and init_dir:
            out_dir = init_dir
        elif mode == "fixed" and os.path.isdir(self._opt("export_dir")):
            out_dir = self._opt("export_dir")
        else:
            out_dir = filedialog.askdirectory(title="저장할 폴더 선택",
                                              initialdir=init_dir,
                                              parent=self)
        if not out_dir:
            return
        if self._opt("export_subfolder"):
            out_dir = os.path.join(out_dir, "srts")
            os.makedirs(out_dir, exist_ok=True)

        speaker_subs  = defaultdict(list)
        untagged_subs = []
        for sub in self.subtitles:
            entry = {"timestamp": sub["timestamp"], "text": sub["text"]}
            if sub["speaker"]:
                speaker_subs[sub["speaker"]].append(entry)
            else:
                untagged_subs.append(entry)

        saved, used = [], set()
        for speaker, subs in sorted(speaker_subs.items()):
            name = _safe_filename(speaker) or "화자"
            base_name, n = name, 2
            while name.lower() in used:   # 문자를 빼서 이름이 겹치면 번호 붙임
                name = f"{base_name} ({n})"
                n += 1
            used.add(name.lower())
            path = os.path.join(out_dir, f"{name}.srt")
            write_srt(subs, path)   # 내보내기는 태그 없는 순수 자막
            saved.append(f"{name}.srt  ({len(subs)}개)")

        if untagged_subs:
            base = os.path.splitext(os.path.basename(src or "output"))[0]
            path = os.path.join(out_dir, f"{base}_untagged.srt")
            write_srt(untagged_subs, path)
            saved.append(f"{base}_untagged.srt  ({len(untagged_subs)}개)")

        if saved:
            messagebox.showinfo("내보내기 완료", f"{len(saved)}개 파일을 저장했어요.\n{out_dir}", parent=self)
        else:
            messagebox.showwarning("내보내기", "내보낼 자막이 없어요.", parent=self)
