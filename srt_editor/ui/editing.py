"""실행 취소/다시 실행, 잘라내기/복사/붙여넣기, 자막 추가·분할·삭제."""
import copy
import tkinter as tk

from ..srt_io import format_srt_time
from ..widgets import show_toast


def split_text_by_ratio(text, ratio):
    """글자 수 비율(ratio)에 가장 가까운 단어 경계에서 둘로 나눈다. 나눌 곳이 없으면 None."""
    bounds = [i for i in range(1, len(text)) if text[i].isspace() and not text[i - 1].isspace()]
    total = sum(1 for c in text if not c.isspace())
    if not bounds or not total:
        return None
    target = total * ratio
    best = min(bounds, key=lambda b: abs(sum(1 for c in text[:b] if not c.isspace()) - target))
    front, back = text[:best].rstrip(), text[best:].lstrip()
    return (front, back) if front and back else None


def split_text_by_gaps(text, gaps, pos):
    """단어 사이 틈 시각(gaps) 중 pos에 가장 가까운 곳에서 나눔. (앞, 뒤, 앞 틈, 뒤 틈) 또는 None."""
    toks = text.split()
    if not gaps or len(toks) != len(gaps) + 1:
        return None
    j = min(range(len(gaps)), key=lambda k: abs(pos - gaps[k]))
    return " ".join(toks[:j + 1]), " ".join(toks[j + 1:]), gaps[:j], gaps[j + 1:]


def valid_gaps(sub):
    g = sub.get("_gaps")
    return g if g is not None and len(sub.get("text", "").split()) == len(g) + 1 else None


class EditingMixin:
    """실행 취소/다시 실행, 잘라내기/복사/붙여넣기, 자막 추가·분할·삭제."""

    # ── Undo / Redo ───────────────────────────
    _UNDO_MAX = 50

    def _snapshot(self):
        # _col_w도 함께 저장해 undo/redo 시 컬럼 너비가 되돌아가지 않도록 함
        return ([dict(s) for s in self.subtitles], list(self.speakers),   # 값이 모두 문자열·숫자라 얕은 복사로 충분
                dict(self.speaker_colors), dict(self._col_w))

    def _push_undo(self):
        self._commit_undo(self._snapshot())

    def _commit_undo(self, snapshot):
        """미리 찍어둔 스냅샷을 실행 취소 기록으로 확정."""
        self._undo_stack.append(snapshot)
        if len(self._undo_stack) > self._UNDO_MAX:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def _undo(self):
        # 입력 중인 내용부터 확정 → 그 입력을 되돌림
        self._blur_all_entries()
        if not self._undo_stack:
            return
        self._redo_stack.append(self._snapshot())
        subs, spks, colors, col_w = self._undo_stack.pop()
        self._apply_snapshot(subs, spks, colors, col_w)

    def _redo(self):
        self._blur_all_entries()
        if not self._redo_stack:
            return
        self._undo_stack.append(self._snapshot())
        subs, spks, colors, col_w = self._redo_stack.pop()
        self._apply_snapshot(subs, spks, colors, col_w)

    def _apply_snapshot(self, new_subs, new_spks, new_colors=None, new_col_w=None):
        """스냅샷 복원: 가상 스크롤에서는 데이터 교체 후 전체 재렌더."""
        self.subtitles      = new_subs
        self.speakers       = new_spks
        if new_colors is not None:
            self.speaker_colors = new_colors
        # 컬럼 너비 복원 — 저장된 값이 있으면 그대로, 없으면 speaker 컬럼만 재계산
        if new_col_w is not None:
            self._col_w.update(new_col_w)
        else:
            self._auto_resize_speaker_col()
        self._unsaved = True
        self._rebuild_ts_cache()
        self._update_scrollregion()
        self._layout_header()
        self._fill_slots(min(self._vscroll_top, max(0, len(new_subs) - 1)))
        self._render_speakers()
        self._update_count()
        # 파형 타임라인 갱신
        self._wf_img_cache = None
        self._pb_redraw()

    # ── 클립보드 (자막 행 단위) ───────────────
    def _focused_idx(self):
        idx = getattr(self, "_last_focused_idx", None)
        if idx is not None and 0 <= idx < len(self.subtitles):
            return idx
        return None

    def _selected_targets(self):
        """현재 선택된 인덱스 목록 (정렬). 없으면 _last_focused_idx 단독."""
        sel = getattr(self, "_selected_rows", set())
        if sel:
            return sorted(sel)
        focused = self._focused_idx()
        return [focused] if focused is not None else []

    def _on_delete(self, event=None):
        """Del / Ctrl+D: 선택된 행 일괄 삭제."""
        if isinstance(self.focus_get(), tk.Entry):
            return
        if event is not None:
            self._tip_learned("delete")
        targets = self._selected_targets()
        if not targets:
            return
        self._push_undo()
        # 뒤에서부터 삭제해야 인덱스 안 밀림
        for idx in sorted(targets, reverse=True):
            if 0 <= idx < len(self.subtitles):
                self.subtitles.pop(idx)
        self._selected_rows.clear()
        self._selected_row_idx = None
        self._rebuild_ts_cache()
        self._renumber_rows(0)
        self._update_count()
        self._render_speakers()
        self._unsaved = True
        self._wf_img_cache = None
        self._select_after_remove(min(targets))
        return "break"

    def _select_after_remove(self, idx):
        """지운 자리의 다음 줄을 선택 (↓가 한 줄 건너뛰지 않게)."""
        if self.subtitles:
            self._select_row(max(0, min(idx, len(self.subtitles) - 1)), seek=False)
        else:
            self._last_focused_idx = None
        self._pb_redraw()

    def _on_cut(self, event):
        if isinstance(self.focus_get(), tk.Entry):
            return
        targets = self._selected_targets()
        if not targets:
            return
        self._clipboard = [copy.deepcopy(self.subtitles[i])
                           for i in targets if i < len(self.subtitles)]
        self._push_undo()
        for idx in sorted(targets, reverse=True):
            if 0 <= idx < len(self.subtitles):
                self.subtitles.pop(idx)
        self._selected_rows.clear()
        self._selected_row_idx = None
        self._rebuild_ts_cache()
        self._renumber_rows(0)
        self._update_count()
        self._render_speakers()
        self._unsaved = True
        self._wf_img_cache = None
        self._select_after_remove(min(targets))
        return "break"

    def _on_copy(self, event):
        if isinstance(self.focus_get(), tk.Entry):
            return
        targets = self._selected_targets()
        if not targets:
            return
        self._clipboard = [copy.deepcopy(self.subtitles[i])
                           for i in targets if i < len(self.subtitles)]
        return "break"

    def _clip_times(self, sub):
        """복사한 자막의 (시작, 끝) 초. 읽을 수 없으면 None."""
        parts = sub.get("timestamp", "").split("-->")
        if len(parts) != 2:
            return None
        t_s, t_e = self._ts_to_sec(parts[0].strip()), self._ts_to_sec(parts[1].strip())
        return (t_s, t_e) if t_s is not None and t_e is not None else None

    def _on_paste(self, event):
        if isinstance(self.focus_get(), tk.Entry):
            return
        if not self._clipboard:
            return
        # clipboard가 단일 dict(구버전)이면 리스트로 감쌈
        clips = self._clipboard if isinstance(self._clipboard, list) else [self._clipboard]
        times = [self._clip_times(sub) for sub in clips]
        self._push_undo()
        if self.media_path and all(times):
            # 재생 위치에 첫 자막이 오도록 시간을 옮겨 시간 순서 자리에 넣음 (서로 간격은 그대로)
            shift = self._video_pos() - min(t_s for t_s, _ in times)
            new_idx = []
            for sub, (t_s, t_e) in zip(clips, times):
                new = copy.deepcopy(sub)
                n_s, n_e = max(0.0, t_s + shift), max(0.0, t_e + shift)
                new["timestamp"] = f"{format_srt_time(n_s)} --> {format_srt_time(n_e)}"
                at = next((i for i, (c_s, _) in enumerate(self._ts_cache)
                           if c_s is not None and c_s > n_s), len(self.subtitles))
                self.subtitles.insert(at, new)
                self._rebuild_ts_cache()
                new_idx = [j + 1 if j >= at else j for j in new_idx] + [at]
            insert_at = min(new_idx)
            new_range = set(new_idx)
        else:
            focused = self._focused_idx()
            insert_at = (focused + 1) if focused is not None else len(self.subtitles)
            for i, sub in enumerate(clips):
                self.subtitles.insert(insert_at + i, copy.deepcopy(sub))
            new_range = set(range(insert_at, insert_at + len(clips)))
        self._rebuild_ts_cache()
        self._renumber_rows(insert_at)
        self._update_count()
        self._render_speakers()
        self._unsaved = True
        # 붙여넣은 자막 선택
        self._selected_rows = new_range
        self._selected_row_idx = insert_at
        for idx in new_range:
            self._redraw_slot_for(idx)
        self.after(50, lambda: self._scroll_to_row(insert_at))
        self._wf_img_cache = None
        self._pb_redraw()
        return "break"

    # ── 자막 추가 ─────────────────────────────
    def add_row_at_time(self, t_sec, duration=2.0):
        """지정한 시간(t_sec)을 시작점으로 하는 새 자막을 시간 순서에 맞는
        위치에 삽입한다. 재생바의 빈 영역 우클릭, '자막 추가' 버튼(현재
        재생 위치 기준) 모두에서 재사용된다."""
        t_sec = max(0.0, t_sec)
        cache = getattr(self, "_ts_cache", [])

        # 시간 순서상 삽입될 위치 계산 (시작 시간이 t_sec보다 뒤인 첫 자막 앞)
        insert_at = len(self.subtitles)
        for i, (s, _e) in enumerate(cache):
            if s is not None and s > t_sec:
                insert_at = i
                break

        # 길이는 duration만큼, 단 다음 자막 시작 전까지만 (겹침 방지용 기본값일 뿐,
        # 사용자가 이후 자유롭게 드래그해 길이를 조절/겹칠 수 있음)
        t_end = t_sec + duration
        if insert_at < len(cache) and cache[insert_at][0] is not None:
            t_end = min(t_end, cache[insert_at][0])
        if t_end <= t_sec:
            t_end = t_sec + 0.5

        new_sub = {"timestamp": f"{format_srt_time(t_sec)} --> {format_srt_time(t_end)}",
                   "text": "", "speaker": ""}
        self._push_undo()
        self.subtitles.insert(insert_at, new_sub)
        self._rebuild_ts_cache()
        self._renumber_rows(insert_at)
        self._update_count()
        self._render_speakers()
        self._unsaved = True
        self._select_row(insert_at)
        self.after(50, lambda: self._scroll_to_row(insert_at))
        self._wf_img_cache = None
        self._pb_redraw()

    def split_subtitle_at(self, idx, pos):
        """idx번 자막을 현재 재생 위치(pos, 초)를 기준으로 앞/뒤 두 개로 나눈다.
        설정이 켜져 있으면 내용도 재생 위치에 해당하는 단어 경계에서 나눈다."""
        if idx < 0 or idx >= len(self.subtitles):
            return False
        cache = getattr(self, "_ts_cache", [])
        if idx >= len(cache):
            return False
        t_s, t_e = cache[idx]
        if t_s is None or t_e is None:
            return False
        # 양쪽 다 최소 길이는 넘어야 분리 가능
        if not (t_s + self._MIN_SUB_DURATION <= pos <= t_e - self._MIN_SUB_DURATION):
            return False

        self._push_undo()
        sub     = self.subtitles[idx]
        text    = sub.get("text", "")
        speaker = sub.get("speaker", "")

        front, back = text, text
        g_front = g_back = None
        if self._opt("split_text"):
            by_word = split_text_by_gaps(text, valid_gaps(sub), pos)   # 자동 자막 단어 시간이 있으면 그 경계
            parts = by_word[:2] if by_word else split_text_by_ratio(text, (pos - t_s) / (t_e - t_s))
            if parts:
                front, back = parts
            if by_word:
                g_front, g_back = by_word[2:]
        sub["timestamp"] = f"{format_srt_time(t_s)} --> {format_srt_time(pos)}"
        sub["text"] = front
        new_sub = {"timestamp": f"{format_srt_time(pos)} --> {format_srt_time(t_e)}",
                   "text": back, "speaker": speaker}
        sub.pop("_gaps", None)
        if g_front is not None:
            sub["_gaps"], new_sub["_gaps"] = g_front, g_back
        # 뒷부분도 원본과 같은 타임라인 줄을 유지하도록 _lane을 그대로 물려준다.
        # (안 그러면 새 자막은 _lane이 없어 매번 새로 자동 배치되면서
        #  원본과 다른 줄로 튀어버리는 버그가 있었다)
        if "_lane" in sub:
            new_sub["_lane"] = sub["_lane"]
        self.subtitles.insert(idx + 1, new_sub)
        self._just_split = new_sub   # 아래 단축키 줄에 단어 옮기기 안내

        self._rebuild_ts_cache()
        self._renumber_rows(idx)
        self._update_count()
        self._render_speakers()
        self._unsaved = True
        self._select_row(idx + 1)
        self.after(50, lambda: self._scroll_to_row(idx))
        self._wf_img_cache = None
        self._pb_redraw()
        return True

    def _move_boundary_word(self, up):
        """Alt+↑: 이 줄 첫 단어를 윗줄 끝으로, Alt+↓: 윗줄 마지막 단어를 이 줄 앞으로 (나누기가 한 단어 어긋났을 때)."""
        if isinstance(self.focus_get(), tk.Entry):
            return
        idx = getattr(self, "_selected_row_idx", None)
        if idx is None or not (1 <= idx < len(self.subtitles)):
            return "break"
        prev, cur = self.subtitles[idx - 1], self.subtitles[idx]
        a, b = prev.get("text", "").split(" "), cur.get("text", "").split(" ")
        src, dst = (b, a) if up else (a, b)
        if len([w for w in src if w]) < 2:   # 한 줄을 비우지는 않음
            return "break"
        self._push_undo()
        if up:
            a.append(b.pop(0))
        else:
            b.insert(0, a.pop())
        prev["text"], cur["text"] = " ".join(a).strip(), " ".join(b).strip()
        self._unsaved = True
        for j in (idx - 1, idx):
            self._redraw_slot_for(j)
        self._wf_img_cache = None
        self._pb_redraw()
        return "break"

    # ── 키보드로 시간 맞추기 ───────────────────
    _NUDGE_SEC = 0.05

    def _linked_edge(self, idx, which):
        """idx번 줄의 시작('s')·끝('e')에 딱 붙은 옆 줄 번호. 없거나 설정이 꺼져 있으면 None."""
        cache = getattr(self, "_ts_cache", [])
        if not self._opt("link_edges") or not (0 <= idx < len(cache)):
            return None
        t = cache[idx][0 if which == "s" else 1]
        if t is None:
            return None
        k = 1 if which == "s" else 0   # 시작이면 옆 줄의 끝, 끝이면 옆 줄의 시작
        lanes = getattr(self, "_wf_lanes", {}) or {}
        lane = lambda i: lanes.get(i, self.subtitles[i].get("_lane", 0) if i < len(self.subtitles) else 0)
        for j in sorted(range(max(0, idx - 3), min(len(cache), idx + 4)), key=lambda j: abs(j - idx)):
            if j != idx and cache[j][k] is not None and abs(cache[j][k] - t) < 0.0015 and lane(j) == lane(idx):   # 같은 타임라인 줄만
                return j
        return None

    def _set_sub_edge(self, idx, which, t, group=False):
        """idx번 자막의 시작('s') 또는 끝('e')을 t초로 (붙은 옆 줄 경계도 함께). 최소 길이를 못 지키면 False.
        group: 같은 경계를 연달아 조금씩 옮기면(Alt) 실행 취소를 하나로 묶음."""
        cache = getattr(self, "_ts_cache", [])
        if not (0 <= idx < len(cache)) or cache[idx][0] is None or cache[idx][1] is None:
            return False
        t_s, t_e = cache[idx]
        t = max(0.0, round(t, 3))
        if which == "s":
            t_s = t
        else:
            t_e = t
        if t_e - t_s < self._MIN_SUB_DURATION:
            return False
        if (t_s, t_e) == cache[idx]:
            return True   # 그대로면 실행 취소 기록도 남기지 않음
        link = self._linked_edge(idx, which)
        if link is not None:
            l_s, l_e = cache[link]
            l_s, l_e = (l_s, t) if which == "s" else (t, l_e)
            if l_e - l_s < self._MIN_SUB_DURATION:   # 옆 줄이 너무 짧아지면 함께 옮기지 않음
                link = None
        ref = getattr(self, "_edge_undo_ref", None)
        if not (group and ref and ref[0] == (idx, which) and self._undo_stack and self._undo_stack[-1] is ref[1]):
            self._push_undo()
            self._edge_undo_ref = ((idx, which), self._undo_stack[-1]) if group else None
        self.subtitles[idx]["timestamp"] = f"{format_srt_time(t_s)} --> {format_srt_time(t_e)}"
        self._ts_cache[idx] = (t_s, t_e)
        self._wf_lanes_src = None   # 겹침이 바뀌었을 수 있음
        if link is not None:
            self.subtitles[link]["timestamp"] = f"{format_srt_time(l_s)} --> {format_srt_time(l_e)}"
            self._ts_cache[link] = (l_s, l_e)
            self._redraw_slot_for(link)
        self._unsaved = True
        self._redraw_slot_for(idx)
        self._wf_img_cache = None
        self._pb_redraw()
        return True

    def _edge_key_target(self):
        idx = getattr(self, "_selected_row_idx", None)
        if isinstance(self.focus_get(), tk.Entry) or not self.media_path or idx is None:
            return None
        return idx

    def _mark_edge(self, which, event=None):
        """Q·W: 선택한 줄의 시작·끝을 지금 재생 위치로 (재생 중 W면 다음 줄로 넘어가 이어서 찍기)."""
        idx = self._edge_key_target()
        if idx is None:
            return
        self._tip_learned("edge")
        if not self._set_sub_edge(idx, which, self.media_progress_var.get()):
            show_toast(self, "시작이 끝보다 뒤예요" if which == "s" else "끝이 시작보다 앞이에요")
        elif which == "e" and self.player.is_playing and idx + 1 < len(self.subtitles):
            self._select_row(idx + 1, seek=False)
            self._scroll_to_row(idx + 1)
        return "break"

    def _nudge_edge(self, which, delta, event=None):
        """Alt+←/→: 시작을, Alt+Shift+←/→: 끝을 0.05초씩 옮김."""
        idx = self._edge_key_target()
        if idx is None:
            return
        self._tip_learned("nudge")
        t_s, t_e = self._ts_cache[idx]
        if t_s is not None:
            self._set_sub_edge(idx, which, (t_s if which == "s" else t_e) + delta * self._NUDGE_SEC, group=True)
        return "break"

    def merge_selected(self, event=None):
        """선택한 자막을 하나로 병합 (하나만 선택했으면 다음 자막과).
        시간은 처음~끝, 화자는 가장 오래 말한 화자, 내용은 띄어쓰기로 이어 붙인다."""
        if event is not None and isinstance(self.focus_get(), tk.Entry):
            return
        if event is not None:
            self._tip_learned("merge")
        self._blur_all_entries()
        targets = [i for i in self._selected_targets() if 0 <= i < len(self.subtitles)]
        if len(targets) == 1 and targets[0] + 1 < len(self.subtitles):
            targets.append(targets[0] + 1)
        if len(targets) < 2:
            return "break"
        cache = self._ts_cache
        times = [cache[i] for i in targets if i < len(cache)
                 and cache[i][0] is not None and cache[i][1] is not None]
        if len(times) != len(targets):
            return "break"

        share = {}   # 화자 → 말한 시간 합
        for i, (t_s, t_e) in zip(targets, times):
            spk = self.subtitles[i].get("speaker", "")
            if spk:
                share[spk] = share.get(spk, 0.0) + max(0.0, t_e - t_s)
        speaker = max(share, key=share.get) if share else ""
        text = " ".join(t for t in (self.subtitles[i].get("text", "").strip() for i in targets) if t)
        gaps = []   # 이어 붙인 줄의 단어 틈 (모든 줄에 있고 시간 순일 때만)
        for k, (i, (t_s, t_e)) in enumerate(zip(targets, times)):
            g = valid_gaps(self.subtitles[i])
            if g is None or (k and t_s < times[k - 1][0]):
                gaps = None
                break
            gaps += ([(times[k - 1][1] + t_s) / 2] if k else []) + g

        self._push_undo()
        first = targets[0]
        merged = self.subtitles[first]
        merged["timestamp"] = (f"{format_srt_time(min(t for t, _ in times))} --> "
                               f"{format_srt_time(max(t for _, t in times))}")
        merged["text"] = text
        merged["speaker"] = speaker
        merged.pop("_gaps", None)
        if gaps is not None:
            merged["_gaps"] = gaps
        for i in sorted(targets[1:], reverse=True):
            self.subtitles.pop(i)
        self._selected_rows = set()
        self._rebuild_ts_cache()
        self._renumber_rows(first)
        self._update_count()
        self._render_speakers()
        self._unsaved = True
        self._select_row(first, seek=False)
        self._scroll_to_row(first)
        self._wf_img_cache = None
        self._pb_redraw()
        return "break"

    def _subtitle_idx_at_playhead(self):
        """현재 재생 위치를 포함하는 자막 인덱스 하나를 고른다.
        여러 개가 겹쳐 있으면 선택된 행 → 선택 행과 같은 화자 → 가까운 행 순으로 고른다."""
        if not self.media_path:
            return None, None
        pos = self.media_progress_var.get()
        rows = self._get_rows_at(pos)
        if not rows:
            return None, pos
        sel = getattr(self, "_selected_row_idx", None)
        if sel in rows:
            return sel, pos
        if len(rows) > 1 and sel is not None and 0 <= sel < len(self.subtitles):
            # 겹친 자막 중 선택한 줄과 같은 화자 → 선택한 줄과 가까운 줄 순으로 고름
            spk = self.subtitles[sel].get("speaker", "")
            same = [i for i in rows if self.subtitles[i].get("speaker", "") == spk]
            return min(same or rows, key=lambda i: abs(i - sel)), pos
        return max(rows), pos

    def _add_subtitle_here(self):
        """재생 위치(미디어 없으면 선택한 줄 다음)에 자막 추가."""
        if self.media_path:
            # 재생 위치부터, 5초 안에 다음 자막이 있으면 그 시작점까지 (없으면 5초)
            self.add_row_at_time(self.media_progress_var.get(), duration=float(self._opt("new_sub_len")))
        else:
            self.add_row(getattr(self, "_last_focused_idx", None))

    def _add_subtitle_shortcut(self, event=None):
        """단축키 Ctrl+A: 재생 위치에 자막 추가."""
        if isinstance(self.focus_get(), tk.Entry) or not self.subtitles:
            return
        self._tip_learned("add")
        self._add_subtitle_here()
        return "break"

    def _split_subtitle_shortcut(self, event=None):
        """단축키 S: 현재 재생 위치를 포함하는 자막을 그 위치 기준으로
        둘로 나눈다."""
        if isinstance(self.focus_get(), tk.Entry):
            return
        self._tip_learned("split")
        idx, pos = self._subtitle_idx_at_playhead()
        if idx is None:
            return "break"
        self.split_subtitle_at(idx, pos)
        return "break"

    def add_row(self, after_idx=None):
        if after_idx is None:
            after_idx = len(self.subtitles) - 1
        prev_ts_end = "00:00:00,000"
        if 0 <= after_idx < len(self.subtitles):
            ts = self.subtitles[after_idx]["timestamp"]
            parts = ts.split("-->")
            if len(parts) == 2:
                prev_ts_end = parts[1].strip()
        new_sub = {"timestamp": f"{prev_ts_end} --> {prev_ts_end}",
                   "text": "", "speaker": ""}
        insert_at = after_idx + 1
        self._push_undo()
        self.subtitles.insert(insert_at, new_sub)
        self._rebuild_ts_cache()
        self._renumber_rows(insert_at)
        self._update_count()
        self._render_speakers()
        self._unsaved = True
        self._select_row(insert_at)
        self.after(50, lambda: self._scroll_to_row(insert_at))

    # ── 자막 삭제 ─────────────────────────────
    def delete_row(self, idx):
        self._push_undo()
        self.subtitles.pop(idx)
        self._rebuild_ts_cache()
        self._renumber_rows(idx)
        self._update_count()
        self._render_speakers()
        self._unsaved = True
