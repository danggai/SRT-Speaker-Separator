"""음성 인식(whisperx)·화자 분리(pyannote) 로직. GUI 의존성이 없어 평가 도구에서도 쓴다."""
import re


def _friendly_transcribe_error(err_text: str) -> str:
    """whisperx/pyannote/torch에서 올라오는 원시 예외 메시지를 사용자가
    바로 대응할 수 있는 한국어 안내로 변환한다. 알려진 패턴이 아니면
    원본 메시지를 그대로 보여준다."""
    low = (err_text or "").lower()

    if "out of memory" in low or "cuda oom" in low:
        return ("GPU 메모리가 부족합니다 (CUDA out of memory).\n\n"
                "다음을 시도해 보세요:\n"
                "  • 다른 GPU 사용 프로그램(게임, 다른 AI 도구 등)을 끄고 재시도\n"
                "  • 설정 → 자동 자막에서 처리 장치를 CPU로 변경\n"
                "  • 자동 자막을 '초안용'으로 만들기(더 작은 모델 사용)\n\n"
                f"(원본 오류: {err_text[:200]})")
    if "cudnn" in low or "cublas" in low or "cuda error" in low:
        return ("GPU(CUDA) 드라이버/라이브러리 오류가 발생했습니다.\n\n"
                "그래픽 드라이버를 최신으로 업데이트하거나, 설정에서 처리\n"
                "장치를 CPU로 변경한 뒤 다시 시도해 보세요.\n\n"
                f"(원본 오류: {err_text[:200]})")
    if ("401" in err_text or "gated" in low or
            ("access" in low and "token" in low) or "unauthorized" in low):
        return ("HuggingFace 토큰 인증에 실패했습니다.\n\n"
                "화자 분리 모델(pyannote)은 HuggingFace에서 별도 이용 약관\n"
                "동의가 필요합니다. 토큰이 올바른지, 그리고 아래 모델 페이지에서\n"
                "'Access repository'를 눌러 약관에 동의했는지 확인해 주세요:\n"
                "  huggingface.co/pyannote/speaker-diarization-community-1\n\n"
                f"(원본 오류: {err_text[:200]})")
    return err_text


# ── 음성 인식 / 화자 분리 공통 설정 ─────────────────────────────────
# 모드별 Whisper 프로필: (모델, beam_size, VAD onset, VAD offset). GPU는 '정확', CPU는 '균형' 권장
_ASR_MODES = {
    "fast":     ("large-v3-turbo", 1, 0.500, 0.363),
    "balanced": ("large-v3-turbo", 3, 0.500, 0.363),
    "accurate": ("large-v3",       5, 0.500, 0.363),
    # VAD 감도를 높여 짧은 추임새까지 인식
    "best":     ("large-v3",       5, 0.350, 0.250),
}
_DEFAULT_ASR_MODE = "best"   # 평가: '정확'과 오류율·속도는 같고 놓친 줄은 더 적음
_CPU_RECOMMENDED_ASR_MODE = "balanced"
_GPU_BATCHES = (16, 8, 4, 2, 1)   # 한 번에 처리하는 양: 권장값부터, GPU 메모리가 모자라면 다음 값으로


def run_with_smaller_batch(run, batches, on_shrink=None):
    """run(batch)를 하되 메모리가 모자라면 더 작은 batch로 다시. (결과, 성공한 batch) 반환."""
    for i, b in enumerate(batches):
        try:
            return run(b), b
        except Exception as e:   # noqa: BLE001
            if "out of memory" not in str(e).lower() or i == len(batches) - 1:
                raise
        if on_shrink:   # except 밖에서 불러야 실패한 작업의 메모리가 풀림
            on_shrink(batches[i + 1])


def _load_asr_model(whisperx, mode, device, language=None, asr_hint=None):
    """모드 프로필대로 whisperx 모델 로드. (model, 모델명) 반환."""
    wmodel, beam, onset, offset = _ASR_MODES.get(mode, _ASR_MODES[_DEFAULT_ASR_MODE])
    # CPU는 int8이 float32 대비 2~3배 빠르고 정확도 차이는 미미하다
    compute = "float16" if device == "cuda" else "int8"
    model = whisperx.load_model(
        wmodel, device,
        compute_type=compute,
        language=language or None,
        asr_options={"beam_size": beam, **(asr_hint or {})},
        vad_options={"vad_onset": onset, "vad_offset": offset},
    )
    return model, wmodel


_DIGITS = "영일이삼사오육칠팔구"
_LETTERS = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ",
                    "에이 비 씨 디 이 에프 지 에이치 아이 제이 케이 엘 엠 엔 오 피 큐 알 에스 티 유 브이 더블유 엑스 와이 지".split()))


def _sino(n):
    """정수 → 한자어 읽기 (7030 → 칠천삼십, 120000 → 십이만)."""
    if n == 0:
        return "영"
    out = ""
    for unit, size in (("억", 10 ** 8), ("만", 10 ** 4), ("", 1)):
        part, n = divmod(n, size)
        if not part:
            continue
        s = ""
        for d, u in ((part // 1000 % 10, "천"), (part // 100 % 10, "백"), (part // 10 % 10, "십"), (part % 10, "")):
            if d:
                s += ("" if d == 1 and u else _DIGITS[d]) + u
        out += ("" if s == "일" and unit in ("만",) else s) + unit
    return out


def spoken_form(word):
    """정렬용 읽는 소리: 숫자는 한자어로, 대문자 줄임말은 알파벳 이름으로 (자막 글자는 그대로 둠)."""
    def num(m):
        digits = m.group(0).replace(",", "")
        return _sino(int(digits)) if len(digits) <= 12 else "".join(_DIGITS[int(c)] for c in digits)
    w = re.sub(r"\d[\d,]*", num, word)
    return re.sub(r"[A-Z]{2,}", lambda m: "".join(_LETTERS[c] for c in m.group(0)), w)


_CHO = "g kk n d tt r m b pp s ss  j jj ch k t p h".split(" ")
_JUNG = "a ae ya yae eo e yeo ye o wa wae oe yo u wo we wi yu eu ui i".split()
_JONG = " g kk gs n nj nh d l lg lm lb ls lt lp lh m b bs s ss ng j ch k t p h".split(" ")


def romanize(text):
    """한글·영문 → 정렬용 로마자 (uroman이 없을 때)."""
    out = ""
    for c in text.lower():
        k = ord(c) - 0xAC00
        if 0 <= k < 11172:
            out += _CHO[k // 588] + _JUNG[k % 588 // 28] + _JONG[k % 28]
        elif "a" <= c <= "z":
            out += c
    return out


def add_breath(segments, audio, sr=16000):
    """단어마다 뒤에서 숨을 쉬는 정도 breath(0~1, 소리가 이어지면 -1): 끝음절이 길고 소리가 꺼질수록 큼.
    단어의 last(끝음절 시작 시각)는 쓰고 지운다."""
    import numpy as np
    hop, size = sr // 100, sr // 25
    win = np.hanning(size)
    freq = np.fft.rfftfreq(size, 1 / sr)
    band = (freq > 200) & (freq < 4000)   # 말소리 대역
    for seg in segments:
        words = [w for w in seg.get("words") or [] if "last" in w]
        if len(words) > 1:
            t0 = max(0.0, words[0]["start"] - 0.1)
            x = audio[int(t0 * sr):int((words[-1]["end"] + 0.2) * sr)]
            idx = np.arange(0, len(x) - size, hop)
            if len(idx):
                spec = np.abs(np.fft.rfft(x[idx[:, None] + np.arange(size)] * win))[:, band]
                db = 20 * np.log10(np.sqrt((spec ** 2).mean(1)) + 1e-6)

                def at(t):
                    return int(min(len(db) - 1, max(0, (t - t0 - 0.02) * 100)))
                for a, b in zip(words, words[1:]):
                    valley = db[at(max(a["last"], b["start"] - 0.15)):at(b["start"]) + 7].min()
                    dip = float(np.percentile(db[at(a["start"]):at(b["end"]) + 1], 80) - valley)
                    length = min(1.0, max(0.0, (b["start"] - a["last"] - 0.12) / 0.28))
                    a["breath"] = -1.0 if dip < 10 else round(length * min(1.0, (dip - 10) / 20), 3)
        for w in words:
            del w["last"]
    return segments


GAP_MIN = 2.5   # 단어 사이가 이만큼 비면 빠진 말이 있는지 다시 들어 봄 (초)


def find_gaps(segments, total, min_gap=GAP_MIN):
    """받아 적은 말이 없는 구간 [(시작, 끝)]. 시간을 모르는 단어가 낀 곳은 뺀다."""
    out, last, unsure = [], 0.0, False
    for w in (w for s in segments for w in (s.get("words") or [s])):
        if "start" not in w or "end" not in w:
            unsure = True
            continue
        if w["start"] - last >= min_gap and not unsure:
            out.append((last, w["start"]))
        last, unsure = max(last, w["end"]), False
    if total - last >= min_gap and not unsure:
        out.append((last, total))
    return out


def drop_heard_already(segments, new):
    """새 조각 중 바로 옆(앞뒤 8단어)에 이미 받아 적은 말과 거의 같은 것을 뺀다 (시간만 밀린 경우)."""
    import difflib
    words = [w for s in segments for w in s.get("words") or [] if "start" in w]

    def norm(t):
        return re.sub(r"[\W_]+", "", t)
    out = []
    for n in new:
        t = norm(n["text"])
        near = ([w["word"] for w in words if w["start"] < n["start"]][-8:],
                [w["word"] for w in words if w["start"] >= n["start"]][:8])
        same = any(sum(b.size for b in difflib.SequenceMatcher(None, t, norm("".join(side)), autojunk=False)
                       .get_matching_blocks() if b.size > 1) >= 0.7 * len(t) for side in near)
        if len(t) < 5 or not same:
            out.append(n)
    return out


def insert_segments(segments, new):
    """새 조각을 시간 자리에 끼움 (자리가 조각 가운데면 단어 사이에서 둘로 나눔)."""
    out = [dict(s) for s in segments]
    for n in new:
        mid = (n["start"] + n["end"]) / 2
        for i, s in enumerate(out):
            ws = s.get("words") or []
            k = next((k for k, w in enumerate(ws) if w.get("start", -1) > mid), None)
            if s["start"] < mid < s["end"] and k:
                parts = []
                for p in (ws[:k], ws[k:]):
                    timed = [w for w in p if "start" in w and "end" in w]
                    parts.append(dict(s, words=p, text=" ".join((w.get("word") or "").strip() for w in p),
                                      start=timed[0]["start"] if timed else s["start"],
                                      end=timed[-1]["end"] if timed else s["end"]))
                out[i:i + 1] = [parts[0], n, parts[1]]
                break
        else:
            out.append(n)
            out.sort(key=lambda s: s["start"])
    return out


LOOP_MIN = 4        # 같은 문장이 이만큼 이어지면 Whisper 반복 오류로 봄
LOOP_RETRY_CHUNK = 8   # 반복 구간을 다시 인식할 때 조각 길이 (초, 기본 30초보다 짧아야 반복에 덜 빠짐)


def find_loops(segments, min_run=LOOP_MIN):
    """Whisper가 같은 말을 되풀이한 구간 [(시작 번호, 끝 번호)]: 같은 문장이 min_run번 이상 이어지거나,
    한 줄 안에서 1~4글자가 8번('아니이이이…') 또는 5~15글자가 4번 이상 이어짐."""
    import re

    def norm(t):
        return re.sub(r"[\s\.,\?\!~…]+", "", t or "")

    def stutters(t):   # 정렬 전에는 되풀이한 문장들이 한 줄에 붙어 있음
        return bool(re.search(r"(.{1,4})\1{7,}|(.{5,15})\2{3,}", norm(t)))
    out, i = [], 0
    while i < len(segments):
        j = i
        key = norm(segments[i].get("text"))
        while key and j + 1 < len(segments) and norm(segments[j + 1].get("text")) == key:
            j += 1
        if j - i + 1 >= min_run:
            out.append((i, j))
        elif stutters(segments[i].get("text")):
            while j + 1 < len(segments) and stutters(segments[j + 1].get("text")):
                j += 1
            out.append((i, j))
        i = j + 1
    return out


def _diarize_exclusive(diar_model, audio, num_speakers=0, exact=False):
    """pyannote 화자 분리 → DataFrame(start, end, speaker). 겹침 구간은 우세 화자 하나만."""
    import torch
    import pandas as pd
    kw = {}
    if num_speakers and int(num_speakers) > 0:
        kw["num_speakers" if exact else "max_speakers"] = int(num_speakers)
    audio_data = {"waveform": torch.from_numpy(audio[None, :]), "sample_rate": 16000}
    out = diar_model.model(audio_data, **kw)
    ann = getattr(out, "exclusive_speaker_diarization", None)
    if ann is None:
        ann = getattr(out, "speaker_diarization", out)   # 구버전 pyannote 호환
    rows = [(float(seg.start), float(seg.end), spk)
            for seg, _, spk in ann.itertracks(yield_label=True)]
    return pd.DataFrame(rows, columns=["start", "end", "speaker"])


def _apply_diarize_sensitivity(diarize_model, sensitivity):
    """민감도(0~100, 50=기본)를 클러스터링에 반영. VBx면 Fa, 구버전이면 threshold 조절."""
    try:
        sensitivity = max(0, min(100, int(sensitivity)))
        if sensitivity == 50:
            return
        pipeline = getattr(diarize_model, "model", None)
        if pipeline is None or not hasattr(pipeline, "parameters"):
            return
        params = pipeline.parameters(instantiated=True)
        clustering = params.get("clustering") if isinstance(params, dict) else None
        if not isinstance(clustering, dict):
            return
        if "Fa" in clustering:
            clustering["Fa"] = float(clustering["Fa"]) * 8 ** ((sensitivity - 50) / 50.0)
        elif "threshold" in clustering:
            base = float(clustering["threshold"])
            thr = base + (50 - sensitivity) / 50.0 * 0.2
            clustering["threshold"] = max(0.05, min(0.95, thr))
        else:
            return
        pipeline.instantiate(params)
    except Exception:
        pass



def _assign_speakers_by_overlap(intervals, turns):
    """자막 구간마다 겹친 시간이 가장 긴 화자 ID (없으면 가장 가까운 화자)."""
    import bisect
    diar_sorted = sorted(turns, key=lambda x: x[0])
    diar_starts = [d[0] for d in diar_sorted]
    # 화자 구간 최대 길이 — 이 값만큼 앞쪽까지만 후보로 본다
    max_len = max((d_e - d_s for d_s, d_e, _ in diar_sorted), default=0.0)

    out = []
    for t_s, t_e in intervals:
        if t_s is None or t_e is None or t_e - t_s <= 0 or not diar_sorted:
            out.append(None)
            continue
        edge = (t_e - t_s) * 0.10
        core_s, core_e = t_s + edge, t_e - edge
        scores = {}
        lo = bisect.bisect_left(diar_starts, t_s - max_len)
        hi = bisect.bisect_left(diar_starts, t_e)
        for d_s, d_e, d_spk in diar_sorted[lo:hi]:
            ov = min(d_e, t_e) - max(d_s, t_s)
            if ov <= 0:
                continue
            core_ov = max(0.0, min(d_e, core_e) - max(d_s, core_s))
            # 핵심 구간 겹침은 1.0, 양 끝 구간 겹침은 0.5 가중치
            scores[d_spk] = scores.get(d_spk, 0.0) + core_ov + (ov - core_ov) * 0.5
        if scores:
            out.append(max(scores, key=scores.__getitem__))
        else:
            t_mid = (t_s + t_e) / 2
            out.append(min(diar_sorted, key=lambda d: abs(t_mid - (d[0] + d[1]) / 2))[2])
    return out


def _split_segments_by_speaker(segments, min_run_sec=0.6):
    """단어별 화자가 바뀌는 지점에서 세그먼트 분할 (짧게 튄 화자는 이웃에 흡수)."""
    out = []
    for seg in segments:
        words = seg.get("words") or []
        seg_spk = seg.get("speaker", "")
        if not words:
            out.append(seg)
            continue

        # 화자가 없는 단어(숫자 등 정렬 실패)는 앞 단어의 화자를 이어받는다
        spks, prev = [], None
        for w in words:
            s = w.get("speaker") or prev
            spks.append(s)
            prev = s
        first = next((s for s in spks if s), seg_spk)
        spks = [s or first for s in spks]

        runs = []   # [speaker, 시작 단어 idx, 끝 단어 idx]
        for i, s in enumerate(spks):
            if runs and runs[-1][0] == s:
                runs[-1][2] = i
            else:
                runs.append([s, i, i])

        def _run_dur(r):
            ws = words[r[1]:r[2] + 1]
            st = next((w["start"] for w in ws if "start" in w), None)
            en = next((w["end"] for w in reversed(ws) if "end" in w), None)
            return (en - st) if st is not None and en is not None else 0.0

        while len(runs) > 1:
            # 가장 짧게 튄 구간부터 흡수해야 정상 구간이 먼저 먹히지 않는다
            short = [(_run_dur(r), k) for k, r in enumerate(runs)
                     if r[2] - r[1] < 2 and _run_dur(r) < min_run_sec]
            if not short:
                break
            k = min(short)[1]
            nbrs = [runs[j] for j in (k - 1, k + 1) if 0 <= j < len(runs)]
            runs[k][0] = max(nbrs, key=lambda r: r[2] - r[1])[0]
            merged = []
            for r in runs:
                if merged and merged[-1][0] == r[0]:
                    merged[-1][2] = r[2]
                else:
                    merged.append(r)
            runs = merged

        if len(runs) == 1:
            seg = dict(seg)
            seg["speaker"] = runs[0][0] or seg_spk
            out.append(seg)
            continue

        cursor = seg.get("start", 0.0)
        for spk, i0, i1 in runs:
            ws = words[i0:i1 + 1]
            st = next((w["start"] for w in ws if "start" in w), cursor)
            en = next((w["end"] for w in reversed(ws) if "end" in w), st)
            cursor = en
            out.append({"start": st, "end": en,
                        "text": " ".join(w.get("word", "").strip() for w in ws).strip(),
                        "words": ws, "speaker": spk or ""})
    return out
