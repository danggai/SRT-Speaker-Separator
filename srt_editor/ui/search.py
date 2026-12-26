"""자막 검색 창 (Ctrl+F). 자막 목록 위에 떠 있는 형태."""
import tkinter as tk

from .. import theme
from ..srt_io import trim_text
from ..theme import ACCENT, BG2, BG3, BORDER, FG, FG_DIM
from .. import widgets
from ..widgets import Tooltip, flat_button, show_toast


class SearchMixin:
    """자막 목록 위에 떠 있는 검색 창."""

    def _build_search_bar(self, parent, before):
        bar = tk.Frame(parent, bg=BG2, highlightthickness=1, highlightbackground="#4A4A4A")
        self._search_bar, self._search_before = bar, before
        self._search_var = tk.StringVar()
        self._search_hits, self._search_starts = [], []
        self._search_pos = -1

        tk.Label(bar, text="⌕", bg=BG2, fg=FG_DIM,
                 font=(theme.FONT_FAMILY, 11)).pack(side="left", padx=(12, 4), pady=6)
        ent = tk.Entry(bar, textvariable=self._search_var, bg=BG3, fg=FG, insertbackground=FG,
                       relief="flat", highlightthickness=1, highlightbackground=BORDER,
                       highlightcolor=ACCENT, font=(theme.FONT_FAMILY, 10), width=28)
        ent.pack(side="left", ipady=3, pady=6)
        self._search_entry = ent
        self._search_count = tk.Label(bar, text="", bg=BG2, fg=FG_DIM,
                                      font=(theme.FONT_FAMILY, 9), width=9, anchor="w")
        self._search_count.pack(side="left", padx=(8, 0))
        for text, cmd, tip in (("↑", lambda: self._search_step(-1), "이전  [Shift+Enter]"),
                               ("↓", lambda: self._search_step(1), "다음  [Enter]")):
            b = flat_button(bar, text, cmd, bg=BG2, padx=8, pady=2)
            b.pack(side="left", padx=1)
            Tooltip(b, tip, delay=400)
        close = flat_button(bar, "✕", self._close_search, bg=BG2, padx=8, pady=2)
        close.pack(side="right", padx=8)
        Tooltip(close, "닫기  [Esc]", delay=400)

        # 바꾸기 (Ctrl+H)
        tk.Label(bar, text="→", bg=BG2, fg=FG_DIM,
                 font=(theme.FONT_FAMILY, 10)).pack(side="left", padx=(14, 4))
        self._replace_var = tk.StringVar()
        rep = tk.Entry(bar, textvariable=self._replace_var, bg=BG3, fg=FG, insertbackground=FG,
                       relief="flat", highlightthickness=1, highlightbackground=BORDER,
                       highlightcolor=ACCENT, font=(theme.FONT_FAMILY, 10), width=20)
        rep.pack(side="left", ipady=3, pady=6)
        self._replace_entry = rep
        for text, cmd, tip in (("바꾸기", self._replace_one, "이 줄만 바꾸고 다음으로  [Enter]"),
                               ("모두 바꾸기", self._replace_all, "일치하는 곳 모두  [Shift+Enter]")):
            b = flat_button(bar, text, cmd, bg=BG3, hover="#404040", padx=10, pady=2)
            b.pack(side="left", padx=(6, 0))
            Tooltip(b, tip, delay=400)

        parent.bind("<Configure>", lambda e: self._fit_search(e.width) if e.widget is parent else None, add="+")
        self._search_var.trace_add("write", lambda *_: self._search_update())
        ent.bind("<Return>", lambda e: (self._search_step(1), "break")[1])
        ent.bind("<KP_Enter>", lambda e: (self._search_step(1), "break")[1])
        ent.bind("<Shift-Return>", lambda e: (self._search_step(-1), "break")[1])
        rep.bind("<Return>", lambda e: (self._replace_one(), "break")[1])
        for seq in ("<Control-Return>", "<Shift-Return>"):
            rep.bind(seq, lambda e: (self._replace_all(), "break")[1])
        for w in (ent, rep):
            w.bind("<Escape>", lambda e: (self._close_search(), "break")[1])

    def _fit_search(self, room):
        """창이 좁으면 입력칸을 줄여 검색 창이 잘리지 않게."""
        from tkinter import font as tkfont
        ent, rep = self._search_entry, self._replace_entry
        ch = tkfont.Font(font=ent.cget("font")).measure("0")
        now = int(ent.cget("width")) + int(rep.cget("width"))
        fit = now + (room - 34 - self._search_bar.winfo_reqwidth()) // ch
        total = max(16, min(48, fit))
        if total != now:
            ent.configure(width=round(total * 28 / 48))
            rep.configure(width=total - round(total * 28 / 48))
            self.update_idletasks()

    def _open_search(self, event=None, replace=False):
        if not self._search_bar.winfo_ismapped() or getattr(self, "_search_closing", False):
            self._search_anim(True)
        ent = self._replace_entry if replace and self._search_var.get() else self._search_entry
        ent.focus_set()
        ent.select_range(0, "end")
        self._search_update()
        return "break"

    def _open_replace(self, event=None):
        return self._open_search(replace=True)

    def _replace_pattern(self):
        import re
        q = self._search_var.get().strip()
        return re.compile(re.escape(q), re.IGNORECASE) if q else None

    def _after_replace(self, changed_rows):
        self._unsaved = True
        for i in changed_rows:
            self._redraw_slot_for(i)
        self._search_update()

    def _replace_one(self):
        """지금 찾은 줄의 일치하는 말을 바꾸고 다음 일치로."""
        rx = self._replace_pattern()
        if rx is None or not self._search_hits or self._search_pos < 0:
            return
        idx = self._search_hits[self._search_pos]
        at = self._search_starts[self._search_pos] if self._search_pos < len(self._search_starts) else None
        sub = self.subtitles[idx]
        text = sub.get("text", "")
        m = rx.match(text, at) if at is not None else None
        new = trim_text(text[:m.start()] + self._replace_var.get() + text[m.end():]) if m else text   # 찾은 곳 하나만
        if new != sub.get("text", ""):
            self._push_undo()
            self._learn_fixes([(sub.get("text", ""), new)])
            sub["text"] = new
            self._after_replace([idx])
        else:
            self._search_step(1)

    def _replace_all(self):
        """일치하는 곳을 모두 바꾼다 (실행 취소 한 번에 되돌림)."""
        rx = self._replace_pattern()
        if rx is None:
            return
        rep = self._replace_var.get()
        changed, count, pairs = [], 0, []
        for i, s in enumerate(self.subtitles):
            new, n = rx.subn(lambda m: rep, s.get("text", ""))
            new = trim_text(new)
            if n:
                if not changed:
                    self._push_undo()
                pairs.append((s.get("text", ""), new))
                s["text"] = new
                changed.append(i)
                count += n
        if changed:
            self._learn_fixes(pairs)
            self._after_replace(changed)
        show_toast(self, f"{count}곳을 바꿨어요" if count else "바꿀 곳이 없어요")

    def _close_search(self):
        self._search_anim(False)
        self.focus_set()

    def _search_anim(self, show):
        """검색 창을 위에서 아래로 펼치거나 접는다 (헤더 바로 아래 오른쪽, 목록을 밀어내지 않음)."""
        bar = self._search_bar
        job = getattr(self, "_search_anim_job", None)
        if job:
            self.after_cancel(job)
            self._search_anim_job = None
        self._search_closing = not show
        full = bar.winfo_reqheight()
        y = self._search_before.winfo_height() + 6
        cur = bar.winfo_height() if bar.winfo_ismapped() else 0
        steps = widgets._ANIM_STEPS if widgets.ANIMATE else 1

        def step(k):
            t = widgets._ease(k / steps)
            h = cur + ((full if show else 0) - cur) * t
            if h < 1 and not show:
                bar.place_forget()
                self._search_closing = False
                self._search_anim_job = None
                return
            bar.place(relx=1.0, x=-22, y=y, anchor="ne", height=max(1, int(h)))
            bar.lift()
            if k < steps:
                self._search_anim_job = self.after(widgets._ANIM_MS, lambda: step(k + 1))
            else:
                self._search_anim_job = None
                if show:
                    bar.place_configure(height="")   # 끝나면 원래 높이로
                else:
                    bar.place_forget()
                    self._search_closing = False
        step(1)

    def _search_update(self):
        """검색어가 바뀌면 일치하는 자막을 다시 찾고 선택 줄 이후 첫 일치로 이동."""
        q = self._search_var.get().strip().lower()
        if not q:
            self._search_hits, self._search_pos = [], -1
            self._search_count.configure(text="", fg=FG_DIM)
            return
        hits, starts = [], []   # 일치한 곳마다 (줄, 글자 위치) — 한 줄에 두 번이면 두 개
        for i, s in enumerate(self.subtitles):
            text = s.get("text", "").lower()
            at, k = [], text.find(q)
            while k >= 0:   # 겹치지 않게 (ㅋㅋㅋ에서 ㅋㅋ는 한 번)
                at.append(k)
                k = text.find(q, k + len(q))
            if not at and q in s.get("speaker", "").lower():
                at = [None]   # 화자 이름 일치
            hits += [i] * len(at)
            starts += at
        self._search_hits, self._search_starts = hits, starts
        if not self._search_hits:
            self._search_pos = -1
            self._search_count.configure(text="없음", fg="#FF6B8A")
            return
        cur = getattr(self, "_selected_row_idx", None) or 0
        self._search_pos = next((k for k, i in enumerate(self._search_hits) if i >= cur), 0)
        self._search_go()

    def _search_step(self, d):
        if not self._search_hits:
            self._search_update()
            if not self._search_hits:
                return
        self._search_pos = (self._search_pos + d) % len(self._search_hits)
        self._search_go()

    def _search_go(self):
        idx = self._search_hits[self._search_pos]
        self._search_count.configure(text=f"{self._search_pos + 1} / {len(self._search_hits)}",
                                     fg=FG_DIM)
        self._scroll_to_row(idx)
        self._select_row(idx, defer_seek=True)
