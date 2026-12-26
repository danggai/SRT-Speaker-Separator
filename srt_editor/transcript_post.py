"""음성 인식 결과(whisperx segments) → 자막 줄. 글자 수로 나누기, 단어 시간 맞추기, 헛소리 거르기, 시간 정리."""
import array
import functools
import pathlib
import re
import zlib

MIN_DUR = 0.3       # 이보다 짧은 줄은 늘림 (초)
DEFAULT_MAX_CHARS = 20   # 줄당 글자 수 기본값 (직접 만든 자막: 중앙값 10자, 90%가 19자 이하)
LENGTH_CHARS = {"short": 15, "long": 15}   # 자막 길이 선택 → 줄당 글자 수 (long은 나눈 뒤 이어 붙임)
LONG_MIN, LONG_MAX, LONG_HARD = 24, 30, 34   # '길게' 한 줄의 글자 수: 이보다 짧거나 길면 벌점, 넘지 않는 선
LONG_SEC, LONG_HARD_SEC = 5.5, 7.0   # '길게' 한 줄의 시간 (초)
LONG_PAUSE = 1.2    # 이만큼 쉬면 '길게'도 이어 붙이지 않음 (초)
MIN_RATIO = 0.45    # 줄이 이만큼 찼을 때만 문장 경계에서 일찍 끊음
OVERFLOW_CHARS = 5  # 이만큼 넘치는 건 한 줄로 둠 (짧은 꼬리 줄 방지, 직접 고친 자막도 10%가 20자 초과)
CLAUSE_BONUS = 8    # 고르게 나눌 때 문장 경계에서 끊는 쪽을 우대하는 정도
DANGLING_PENALTY = 30   # 조사로 줄이 끝나는 걸 피하는 정도, 꾸미는 말은 두 배 (직접 고친 자막은 1~4%만 이렇게 끝남)

# 뒤에 오는 말과 이어져야 하는 어절 (여기서 줄을 끊으면 어색함)
_DANGLING_WORDS = {
    "무슨", "어떤", "어느", "이런", "그런", "저런", "몇", "모든", "그", "이", "저", "새", "각", "한", "두", "세", "네",
    "우리", "내", "제", "막", "좀", "또", "엄청", "너무", "되게", "진짜", "완전", "그냥", "지금", "약간", "아주", "더", "잘", "안", "못", "다",
}
PAUSE_SPLIT = 0.25   # 단어 사이 쉼이 이 이상이면 글자 수와 상관없이 줄을 나눔 (초)
FILL_GAP = 1.0      # 줄 사이 빈틈이 이보다 짧으면 앞 줄을 늘려 메움 (초)
LEAD_IN = 0.05      # 줄 시작을 이만큼 앞당김 (초)
MIN_PIECE_CHARS = 4  # 이보다 짧은 조각은 쉼이 있어도 앞뒤와 붙여 둠

# 한국어 종결어미 (문장·절 경계를 대략 판단)
_KOR_SENTENCE_ENDERS = (
    "습니다", "입니다", "합니다", "됩니다", "였습니다", "했습니다",
    "였다", "했다", "이었다",
    "이에요", "예요", "이네요", "네요", "군요", "구나", "잖아요", "잖아",
    "거든요", "거예요", "을까요", "ㄹ까요", "나요", "가요", "까요",
    "아요", "어요", "해요", "돼요", "됐어요", "했어요", "이었어요", "였어요",
    "습니까", "합니까", "인가요", "인데요", "는데요", "던데요",
    "다", "죠", "네", "까", "자", "라", "니",
)

# 조용한 구간에서 Whisper가 지어내는 대표 문장 (공백·문장부호 뺀 형태)
HALLUCINATIONS = (
    "시청해주셔서감사합니다", "시청해주셔서고맙습니다", "구독과좋아요부탁드립니다", "구독좋아요알림설정",
    "구독과좋아요", "좋아요와구독", "다음영상에서만나요", "다음시간에만나요", "mbc뉴스", "kbs뉴스",
    "sbs뉴스", "자막제공", "한글자막", "자막by", "끝까지시청해주셔서감사합니다", "오늘도시청해주셔서감사합니다",
)
_NORM_RE = re.compile(r"[\s.,!?…~\"'“”‘’()\[\]-]+")


def _norm(text):
    return _NORM_RE.sub("", text).lower()


def is_hallucination(text):
    n = _norm(text)
    return bool(n) and any(n == h or (h in n and len(n) <= len(h) + 4) for h in HALLUCINATIONS)


_CREDIT = "자막제공및영상제공및광고를포함하고있습니다"   # Whisper가 통째로 지어내는 안내 문구


def strip_credit(seg):
    """지어낸 안내 문구만 빼고 돌려줌 (같은 조각의 진짜 말은 남김). 없으면 그대로."""
    if _CREDIT not in _norm(seg.get("text") or ""):
        return seg
    words = list(seg.get("words") or [{"word": w} for w in seg["text"].split()])
    for i in range(len(words)):
        joined = ""
        for j in range(i, len(words)):
            joined += _norm(words[j].get("word") or "")
            if joined == _CREDIT:
                left = words[:i] + words[j + 1:]
                timed = [w for w in left if "start" in w and "end" in w]
                out = dict(seg, text=" ".join((w.get("word") or "").strip() for w in left))
                if seg.get("words"):
                    out["words"] = left
                if timed:
                    out.update(start=timed[0]["start"], end=timed[-1]["end"])
                return strip_credit(out)
            if not _CREDIT.startswith(joined):
                break
    return seg


def clause_break_score(word):
    """어절이 문장·절 경계로 알맞은가: 2=문장부호, 1=종결어미, 0=아님."""
    if not word:
        return 0
    core = word.rstrip("\"'”’」』)]")
    if core and core[-1] in ".!?…":
        return 2
    return 1 if any(core.endswith(e) for e in _KOR_SENTENCE_ENDERS) else 0


_LONG_ENDERS = tuple(sorted((e for e in _KOR_SENTENCE_ENDERS if len(e) >= 2), key=len, reverse=True))
_NOT_ENDS = {"아니", "그러니까", "니까", "아니라", "그러니"}


def sentence_end_word(word):
    """두 글자 이상 종결어미로 끝나는 어절인가 (한 글자 '다·죠·까'는 실측 오탐이 많아 뺌)."""
    core = word.strip().rstrip("\"'”’」』)].,!?…~;")
    return len(core) >= 2 and core not in _NOT_ENDS and core.endswith(_LONG_ENDERS)


def dangling_word(word):
    """다음 어절과 붙어야 하는 정도: 2=꾸미는 말(무슨·무서운·우리의), 1=조사(~을·를·가·에·는), 0=아님."""
    w = word.rstrip("\"'”’)],")
    if w.endswith(("다가", "면은", "서는", "고는")):   # 이어 주는 말이라 끊기 좋음
        return 0
    if w in _DANGLING_WORDS or (len(w) > 1 and w[-1] in "의운한된던할될") or w.endswith("라는"):
        return 2
    return 1 if len(w) > 1 and w[-1] in "을는은를가에이" else 0


def split_by_chars(text, max_chars, overflow=None):
    """몇 글자만 넘치면 한 줄로, 넘으면 줄 수는 최소·길이는 고르게 (문장 경계 우대)."""
    overflow = OVERFLOW_CHARS if overflow is None else overflow
    limit = max_chars + overflow
    if len(text) <= limit:
        return [text]
    words = text.split()
    if not words:
        return [text]
    if max(len(w) for w in words) <= limit:
        n, inf = len(words), float("inf")
        for k in range(max(2, -(-len(text) // limit)), n + 1):
            target = len(text) / k
            cost = [[inf] * (n + 1) for _ in range(k + 1)]
            back = [[0] * (n + 1) for _ in range(k + 1)]
            cost[0][0] = 0
            for j in range(1, k + 1):
                for e in range(1, n + 1):
                    width = -1
                    for s in range(e - 1, -1, -1):
                        width += len(words[s]) + 1
                        if width > limit:
                            break
                        if cost[j - 1][s] == inf:
                            continue
                        c = cost[j - 1][s] + (width - target) ** 2
                        if e < n and clause_break_score(words[e - 1]):
                            c -= CLAUSE_BONUS
                        elif e < n:
                            c += DANGLING_PENALTY * dangling_word(words[e - 1])
                        if c < cost[j][e]:
                            cost[j][e], back[j][e] = c, s
            if cost[k][n] < inf:
                lines, e = [], n
                for j in range(k, 0, -1):
                    s = back[j][e]
                    lines.append(" ".join(words[s:e]))
                    e = s
                return lines[::-1]
    lines, start, n = [], 0, len(words)
    while start < n:
        cur_len, end, last_good = 0, -1, -1
        i = start
        while i < n:
            add = len(words[i]) + (1 if i > start else 0)
            if cur_len + add > max_chars:
                break
            cur_len += add
            end = i
            if clause_break_score(words[i]) > 0 and cur_len >= max_chars * MIN_RATIO:
                last_good = i
            i += 1
        if end < start:   # 한 어절이 max_chars보다 김: 글자로 자름
            w = words[start]
            lines.extend(w[k:k + max_chars] for k in range(0, len(w), max_chars))
            start += 1
            continue
        cut = last_good if 0 <= last_good < end and end + 1 < n else end
        lines.append(" ".join(words[start:cut + 1]))
        start = cut + 1
    return lines or [text]


def _time_at(anchors):
    """(글자 위치, 시각) 기준점으로 글자 위치 → 시각 (사이는 직선 보간)."""
    def at(pos):
        if pos <= anchors[0][0]:
            return anchors[0][1]
        for (p0, t0), (p1, t1) in zip(anchors, anchors[1:]):
            if pos <= p1:
                return t0 if p1 == p0 else t0 + (t1 - t0) * (pos - p0) / (p1 - p0)
        return anchors[-1][1]
    return at


def split_segment(seg, max_chars):
    """segment 하나를 줄로 나누고, 단어 시간(없으면 글자 비례)으로 각 줄의 시간을 정한다."""
    t_s = float(seg.get("start", 0.0))
    t_e = float(seg.get("end", t_s + 1.0))
    text = (seg.get("text") or "").strip()
    lines = split_by_chars(text, max_chars)
    total = sum(len(l.replace(" ", "")) for l in lines) or 1
    # 단어 시간 기준점: 공백을 뺀 글자 위치 기준
    anchors, pos = [(0, t_s)], 0
    for w in seg.get("words") or []:
        wl = len((w.get("word") or "").replace(" ", ""))
        if "start" in w and "end" in w:
            anchors.append((pos, float(w["start"])))
            anchors.append((pos + wl, float(w["end"])))
        pos += wl
    anchors.append((max(total, pos), t_e))
    anchors.sort(key=lambda a: a[0])
    fixed, last = [], t_s   # 시각이 거꾸로 가지 않게
    for p, t in anchors:
        last = max(last, min(t, t_e))
        fixed.append((p, last))
    at = _time_at(fixed)
    ws = seg.get("words") or []
    toks = text.split()
    timed = len(ws) == len(toks) and all("start" in w and "end" in w for w in ws)
    out, pos, ti = [], 0, 0
    for line in lines:
        n = len(line.replace(" ", ""))
        ln = {"start": at(pos), "end": at(pos + n), "text": line, "speaker": seg.get("speaker", "")}
        lt = line.split()
        if timed and toks[ti:ti + len(lt)] == lt:   # 단어 사이 틈 시각 (S로 나눌 때 단어 경계 찾기)
            ln["gaps"] = [(ws[k - 1]["end"] + ws[k]["start"]) / 2 for k in range(ti + 1, ti + len(lt))]
            ti += len(lt)
        else:
            timed = False
        out.append(ln)
        pos += n
    return out


# 앞말 없이는 못 서는 말 (앞에서 끊으면 어색함)
_BOUND_RE = re.compile(r"^(거|것|게|건|걸|말고|수|때|적|줄|분|분들)(는|은|를|을|이|가|도|만|에|의|예요|에요|고|니까|죠)?[?!.,~]*$|^같(은|이|아|습|았|긴|던)")


_CONNECT_ENDS = ("말고", "는지", "인지", "는데", "인데", "지만", "니까", "면서", "라서", "아서", "어서", "씩")   # 뒤에서 끊기 좋은 이음말
_CALLS = {"와", "아", "어", "야", "자", "오", "음", "왜", "이제"}   # 다음 말에 붙는 짧은 말


_OPENERS = {"근데", "그런데", "그리고", "그래서", "그러니까", "하지만", "그래가지고"}   # 앞에서 끊기 좋은 말


def _restarts(raw, k):
    """k번째 말을 바로 뒤에서 다시 꺼내는가 ("허당 허당입니다", "날개 이 날개가")."""
    w = raw[k].rstrip("?!.,~")
    return len(w) >= 2 and any(x.startswith(w) and x.rstrip("?!.,~") != w for x in raw[k + 1:k + 3])


def _pieces(seg, groups):
    """단어 묶음마다 segment 하나씩."""
    out = []
    for p in groups:
        timed = [w for w in p if "start" in w and "end" in w]
        out.append({"start": timed[0]["start"] if timed else seg.get("start", 0.0),
                    "end": timed[-1]["end"] if timed else seg.get("end", 0.0),
                    "text": " ".join((w.get("word") or "").strip() for w in p),
                    "words": p, "speaker": seg.get("speaker", "")})
    return out


HABITS_FILE = pathlib.Path(__file__).with_name("split_habits.bin")   # 만들기: tools/train_split_habits.py
HABIT_SCALE = 25   # 점수를 1바이트 정수로 담는 배율


def habit_keys(words, i):
    """i번째 단어 뒤에서 줄을 바꾸는 습관을 찾는 열쇠 (말끝·말머리 글자의 숫자 코드)."""
    def at(j):
        return words[j] if 0 <= j < len(words) else "∅"
    a, b, p, n = at(i), at(i + 1), at(i - 1), at(i + 2)
    la, lb = len(a), len(b)
    keys = (f"L1={a[-1:]}", f"L2={a[-2:]}", f"L3={a[-3:]}", f"R1={b[:1]}", f"R2={b[:2]}", f"Rs={b[-2:]}", f"Rs1={b[-1:]}",
            f"P={p[-1:]}_{a[-2:]}", f"LR={a[-2:]}_{b[:2]}", f"LR1={a[-1:]}_{b[:1]}", f"LRs={a[-2:]}_{b[-2:]}",
            f"RN={b[-2:]}_{n[:1]}", f"Ns={n[-2:]}", f"ll={min(la, 6)}", f"lr={min(lb, 6)}", f"ll_lr={min(la, 5)}_{min(lb, 5)}")
    return {zlib.crc32(k.encode()) for k in keys}


def habit_word(word):
    return re.sub(r"\W", "", word).lower()


@functools.lru_cache(maxsize=1)
def _habits():
    """{열쇠: 점수}. 파일이 없거나 깨졌으면 빈 dict."""
    try:
        raw = HABITS_FILE.read_bytes()
        n = len(raw) // 5
        return dict(zip(array.array("I", raw[:4 * n]), array.array("b", raw[4 * n:])))
    except (OSError, ValueError):
        return {}


def habit_scores(raw):
    """단어마다 뒤에서 줄을 바꿀 만한 정도 (편집한 자막에서 배움, 0보다 크면 끊는 편). 점수표가 없으면 None."""
    table = _habits()
    if not table:
        return None
    words = [habit_word(w) for w in raw]
    base = table.get(0, 0)   # 열쇠 0 = 기본값
    return [(base + sum(table.get(k, 0) for k in habit_keys(words, i))) / HABIT_SCALE for i in range(len(words))]


def split_by_breath(seg, max_chars):
    """숨 쉬는 곳과 평소 줄을 바꾸는 말에서 나눔: 끊는 값과 줄 길이 벌점의 합이 가장 작은 조합."""
    words = seg.get("words") or []
    n, limit, inf = len(words), max_chars + OVERFLOW_CHARS, float("inf")
    raw = [(w.get("word") or "").strip() for w in words]
    habit = habit_scores(raw)
    # 규칙 비중, 숨 비중, 소리가 이어질 때 벌점 (편집본 5편으로 맞춤)
    rule, breath, voiced = (0.4, 75, 25) if habit else (1.0, 60, 60)
    habit = habit or [0.0] * n

    def cut_cost(k):
        b, tail = words[k].get("breath", 0.0), raw[k].rstrip("\"'”’)]")
        if tail.endswith(("?", "!")):   # 말 주고받는 곳
            return -1000
        nxt = raw[k + 1]
        ends = tail.endswith((".", "…", "~") + _CONNECT_ENDS) or sentence_end_word(raw[k])
        restart, call = _restarts(raw, k), nxt.startswith("여러분")
        if b < 0:   # 소리가 이어짐: 말뜻이 끊기는 곳이 아니면 안 나눔
            if call or not (ends or restart):
                return voiced - 12 * habit[k]
            b = 0
        bonus = 30 if tail.endswith((".", "…", "~")) else 25 if ends and not call else 0
        if tail == nxt.rstrip("?!.,~"):   # 되풀이한 말은 숨이 약하면 붙임
            bonus -= max(0, 50 - 100 * b)
        elif not ends and len(nxt) <= 4 and nxt.endswith("?"):   # 짧은 물음은 앞말에 붙임
            bonus -= 50 / rule
        bonus += 30 * restart + 15 * (nxt.rstrip(",") in _OPENERS)
        if tail in _CALLS:
            bonus -= 25 - 20 * b * (tail in ("이제", "자", "음"))
        if _BOUND_RE.match(nxt):
            bonus -= 40
        return 20 - 12 * habit[k] - breath * b - rule * bonus + 12 * dangling_word(raw[k]) * (1 - b)
    best, back = [0] + [inf] * n, [0] * (n + 1)
    for e in range(1, n + 1):
        cut, width = cut_cost(e - 1) if e < n else 0, -1
        for s in range(e - 1, -1, -1):
            width += len(raw[s]) + 1
            if width > limit and s < e - 1:
                break
            c = best[s] + cut + max(0, 6 - width) ** 2 + max(0, width - max_chars) ** 2 * 0.5
            if c < best[e]:
                best[e], back[e] = c, s
    groups, e = [], n
    while e:
        groups.append(words[back[e]:e])
        e = back[e]
    return _pieces(seg, groups[::-1])


def split_at_pauses(seg, pause=None, min_chars=None):
    """단어 사이 쉼이 길거나 문장부호·종결어미로 끝나는 곳에서 segment를 먼저 나눈다 (글자 수가 적어도)."""
    pause = PAUSE_SPLIT if pause is None else pause
    min_chars = MIN_PIECE_CHARS if min_chars is None else min_chars
    words = seg.get("words") or []
    if len(words) < 2:
        return [seg]
    pieces, cur = [], []
    for k, w in enumerate(words):
        cur.append(w)
        nxt = words[k + 1] if k + 1 < len(words) else None
        if nxt is None:
            break
        chars = sum(len((x.get("word") or "").strip()) for x in cur)
        gap = (nxt["start"] - w["end"]) if "start" in nxt and "end" in w else 0.0
        raw = w.get("word") or ""
        ends = raw.rstrip("\"'”’)]").endswith(("?", "!", ".", "…", "~")) or sentence_end_word(raw)
        if ends or (chars >= min_chars and gap >= pause):   # "어?"처럼 짧아도 문장 끝이면 나눔 (말 주고받는 곳)
            pieces.append(cur)
            cur = []
    pieces.append(cur)
    if len(pieces) == 1:
        return [seg]
    return _pieces(seg, pieces)


PUNCT_ALL = "?!,.…'"      # 고를 수 있는 문장부호 (…=말줄임표, '=따옴표)
PUNCT_DEFAULT = "?!"
_ELLIPSIS = re.compile(r"[.。]{2,}|…+")
_PUNCT_DROP = {   # 안 살릴 때 지울 것 (숫자 사이 3.5·100,000과 I'm의 '는 남김)
    "?": re.compile(r"[?？]"), "!": re.compile(r"[!！]"),
    ",": re.compile(r"[,，](?!\d)|(?<!\d)[,，]"), ".": re.compile(r"[.。](?!\d)|(?<!\d)[.。]"),
}
_QUOTES = re.compile(r"[\"“”‘’「」『』]|(?<![A-Za-z])'|'(?![A-Za-z])")


def saved_punct(cfg):
    """설정에 저장된 살릴 문장부호. 예전의 켬/끔 설정도 읽음."""
    keep = cfg.get("transcribe_punct")
    if isinstance(keep, str):
        return "".join(c for c in PUNCT_ALL if c in keep)
    return PUNCT_ALL if cfg.get("transcribe_period") else PUNCT_DEFAULT


def finish_text(text, keep=PUNCT_DEFAULT):
    """keep에 든 문장부호만 남김. 온점을 살리면 문장이 끝난 줄에 빠진 온점도 채움."""
    text = _ELLIPSIS.sub("\0", text.strip())
    for c, pat in _PUNCT_DROP.items():
        if c not in keep:
            text = pat.sub(" ", text)
    if "'" not in keep:
        text = _QUOTES.sub("", text)
    text = re.sub(r"\s+([,.?!\0])", r"\1", text.replace("\0", "\0" if "…" in keep else " "))
    text = re.sub(r"\s{2,}", " ", text).strip()
    last = (text.split() or [""])[-1]
    if "." in keep and (sentence_end_word(last) or last.endswith(("요", "죠"))) and text[-1] not in ".?!\0\"'”’":
        text += "."
    return text.replace("\0", "...")


def drop_repeats(lines, keep=1, run=3):
    """같은 줄이 run번 이상 연달아 나오면 keep개만 남긴다 (Whisper 반복 오류)."""
    out, i = [], 0
    while i < len(lines):
        j = i
        while j + 1 < len(lines) and _norm(lines[j + 1]["text"]) == _norm(lines[i]["text"]):
            j += 1
        out.extend(lines[i:i + (keep if j - i + 1 >= run else j - i + 1)])
        if j - i + 1 >= run:
            out[-1] = dict(out[-1], end=lines[j]["end"])
        i = j + 1
    return out


def fix_timing(lines, min_dur=MIN_DUR):
    """시간순 정렬, 앞 줄이 다음 줄과 겹치지 않게, 너무 짧은 줄은 늘림."""
    lines = sorted(lines, key=lambda l: l["start"])
    for k, l in enumerate(lines):
        nxt = lines[k + 1]["start"] if k + 1 < len(lines) else None
        if l["end"] - l["start"] < min_dur:
            l["end"] = l["start"] + min_dur
        if nxt is not None and l["end"] > nxt:
            l["end"] = max(nxt, l["start"] + 0.05)
    return lines


def lead_in(lines, lead=None):
    """줄 시작을 조금 앞당김 (앞 줄 끝보다 앞으로는 안 감). 직접 고친 자막은 말보다 살짝 일찍 시작."""
    lead = LEAD_IN if lead is None else lead
    prev_end = 0.0
    for l in lines:
        l["start"] = max(prev_end, l["start"] - lead, 0.0) if prev_end < l["start"] else l["start"]
        prev_end = l["end"]
    return lines


def fill_gaps(lines, max_gap=None):
    """다음 줄과 사이가 max_gap초보다 짧으면 앞 줄 끝을 다음 줄 시작까지 늘린다 (자막이 깜빡이지 않게)."""
    max_gap = FILL_GAP if max_gap is None else max_gap
    for a, b in zip(lines, lines[1:]):
        if 0 < b["start"] - a["end"] < max_gap:
            a["end"] = b["start"]
    return lines


def is_prompt_leak(text, words):
    """사전 단어 나열(Whisper에 넘긴 힌트)을 그대로 받아 적은 조각인지."""
    if not words or "," not in text:
        return False
    toks = [t for t in re.split(r"[\s,.!?…]+", text) if t]
    hits = sum(t in words for t in toks)
    return hits >= 3 and hits >= 0.8 * len(toks)


def build_lines(segments, max_chars=DEFAULT_MAX_CHARS, keep=PUNCT_DEFAULT, prompt_words=None):
    """whisperx segments → 자막 줄 목록 [{start, end, text, speaker}]. prompt_words: Whisper에 넘긴 사전 단어."""
    words = set(prompt_words or ())
    lines = []
    for seg in map(strip_credit, segments):
        if is_hallucination(seg.get("text") or "") or is_prompt_leak(seg.get("text") or "", words):
            continue
        breath = any("breath" in w for w in seg.get("words") or [])
        for piece in split_by_breath(seg, max_chars) if breath else split_at_pauses(seg):
            for l in split_segment(piece, max_chars):
                l["stop"] = l["text"].rstrip("\"'”’ ").endswith((".", "?", "!", "…"))
                l["text"] = finish_text(l["text"], keep)
                if l["text"] and not is_hallucination(l["text"]):
                    lines.append(l)
    lines = fix_timing(drop_repeats(lines))
    for l in lines:
        l["said"] = l["end"]   # 말이 실제로 끝난 시각 (join_sentences가 쉼을 잴 때 씀)
    return fill_gaps(lead_in(lines))


def saved_length(cfg):
    """설정에 저장된 자막 길이. 고른 적 없으면 예전에 정한 글자 수를 그대로 살림."""
    kind = cfg.get("transcribe_length")
    if kind in LENGTH_CHARS or kind == "custom":
        return kind
    chars = cfg.get("transcribe_max_chars")
    return "short" if chars in (None, 15) else "custom"


def _join_cost(a, b):
    """'길게'에서 a와 b 사이를 끊는 값 (작을수록 끊기 좋음). 반드시 끊어야 하면 None."""
    pause = b["start"] - a.get("said", a["end"])
    if pause >= LONG_PAUSE or a.get("speaker", "") != b.get("speaker", ""):
        return None
    words, nxt = a["text"].split() or [""], (b["text"].split() or [""])[0].rstrip(",")
    last = words[-1]
    if last.startswith("여러분") and len(words) > 1 and sentence_end_word(words[-2]):   # "~습니다 여러분들"
        last = words[-2]
    if a.get("stop"):
        cost = 0
    elif sentence_end_word(last):
        cost = 3
    else:
        cost = 9 if last.endswith(_CONNECT_ENDS + ("고", "서", "면", "요", "죠", "까")) else 20
        cost += 10 * dangling_word(last)
        if nxt in _OPENERS:
            cost = min(cost, 3)
    return cost - 10 * max(0.0, min(pause, 1.0))


def join_sentences(lines):
    """짧게 나눈 줄을 한 문장쯤 되게 이어 붙임 (자막 길이 '길게'). 화자가 바뀌거나 오래 쉬면 안 붙임."""
    n, inf = len(lines), float("inf")
    cost = [_join_cost(a, b) for a, b in zip(lines, lines[1:])] + [0]
    best, back = [0] + [inf] * n, [0] * (n + 1)
    for e in range(1, n + 1):
        width, crossed = -1, 0
        for s in range(e - 1, -1, -1):
            if s < e - 1:
                if cost[s] is None:
                    break
                crossed += 7 * (cost[s] <= 3)   # 끝난 문장을 넘어 잇는 건 덜 좋음
            width += len(lines[s]["text"]) + 1
            dur = lines[e - 1].get("said", lines[e - 1]["end"]) - lines[s]["start"]
            if s < e - 1 and (width > LONG_HARD or dur > LONG_HARD_SEC):
                break
            c = (best[s] + (cost[e - 1] or 0) + crossed + 0.06 * max(0, LONG_MIN - width) ** 2
                 + 2 * max(0, width - LONG_MAX) ** 2 + 8 * max(0, dur - LONG_SEC) ** 2)
            if c < best[e]:
                best[e], back[e] = c, s
    out, e = [], n
    while e:
        group = lines[back[e]:e]
        e = back[e]
        new = dict(group[0], text=" ".join(l["text"] for l in group), end=group[-1]["end"],
                   said=group[-1].get("said", group[-1]["end"]), stop=group[-1].get("stop"))
        if "conf" in new:
            new["conf"] = min(l["conf"] for l in group)
        if all(l.get("gaps") is not None for l in group):
            gaps = list(group[0]["gaps"])
            for a, b in zip(group, group[1:]):
                gaps += [(a.get("said", a["end"]) + b["start"]) / 2] + list(b["gaps"])
            new["gaps"] = gaps
        else:
            new.pop("gaps", None)
        out.append(new)
    return out[::-1]
