"""편집한 자막(SRT)에서 줄을 바꾸는 습관을 배워 srt_editor/split_habits.bin을 만든다.

사용: python tools/train_split_habits.py <자막 폴더> [--skip 뺄이름 ...] [--out 파일]
자막 글자는 저장하지 않고 말끝·말머리의 숫자 코드와 점수만 남긴다. scikit-learn 필요."""
import argparse
import array
import collections
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from srt_editor import transcript_post as post  # noqa: E402

RAW_NAMES = re.compile(r"vrew|기본|자동|auto|origin|untagged|숨반영|습관", re.I)   # 손으로 나눈 자막이 아닌 파일
MIN_FILES = 3   # 이보다 적은 파일에만 나온 말은 버림
TAG_RE = re.compile(r"^\[([^\]]+)\]\s*")


def read_lines(path):
    """자막 줄 글자와 화자 이름들."""
    lines, names = [], set()
    text = path.read_text(encoding="utf-8-sig", errors="replace").replace("\r", "")
    for block in re.split(r"\n\s*\n", text):
        parts = block.strip().split("\n", 2)
        if len(parts) == 3 and "-->" in parts[1]:
            line = parts[2].replace("\n", " ").strip()
            tag = TAG_RE.match(line)
            if tag:
                names.add(tag.group(1))
            lines.append(TAG_RE.sub("", line))
    return lines, names


def line_words(line):
    words = [post.habit_word(w) for w in re.sub(r"\([^)]*\)", "", line).split()]
    return [w for w in words if w and not re.fullmatch(r"[ㄱ-ㅎㅏ-ㅣ]+", w)]


def load(folder, skip):
    """[(단어들, 단어마다 줄 끝인가)] 파일별. 이미 읽은 파일의 복사본은 뺀다."""
    out, names, seen = [], set(), set()
    files = sorted(folder.rglob("*.srt"), key=lambda p: -p.stat().st_size)
    for path in files:
        if RAW_NAMES.search(path.name) or any(s in str(path) for s in skip):
            continue
        lines, tags = read_lines(path)
        names |= tags
        if len(lines) < 20:
            continue
        pairs = [k for k in (post.habit_word(a + b) for a, b in zip(lines, lines[1:])) if len(k) >= 12]
        copied = sum(k in seen for k in pairs)
        seen.update(pairs)
        if copied > 0.4 * max(1, len(pairs)):
            continue
        words, ends = [], []
        for ws in map(line_words, lines):
            words += ws
            ends += [0] * (len(ws) - 1) + [1] if ws else []
        out.append((words, ends))
    return out, names


def main():
    import numpy as np
    from scipy.sparse import csr_matrix
    from sklearn.linear_model import LogisticRegression
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=pathlib.Path)
    ap.add_argument("--skip", nargs="*", default=[])
    ap.add_argument("--out", type=pathlib.Path, default=post.HABITS_FILE)
    a = ap.parse_args()
    files, names = load(a.folder, a.skip)
    names = {post.habit_word(n) for n in names} - {""}
    files = [([re.sub("|".join(map(re.escape, sorted(names, key=len, reverse=True))), "○", w) if names else w for w in ws], e)
             for ws, e in files]   # 화자 이름은 가림
    rows, y, count = [], [], collections.Counter()
    for words, ends in files:
        found = [post.habit_keys(words, i) for i in range(len(words) - 1)]
        rows += found
        y += ends[:-1]
        count.update(set().union(*found))
    col = {k: i for i, k in enumerate(k for k, n in count.items() if n >= MIN_FILES)}
    idx, ptr = [], [0]
    for r in rows:
        idx += [col[k] for k in r if k in col]
        ptr.append(len(idx))
    x = csr_matrix((np.ones(len(idx)), np.array(idx, np.int32), np.array(ptr, np.int32)), shape=(len(rows), len(col)))
    m = LogisticRegression(C=0.2, max_iter=200, solver="liblinear").fit(x, y)
    score = {k: int(np.clip(round(m.coef_[0][i] * post.HABIT_SCALE), -127, 127)) for k, i in col.items()}
    score = {k: v for k, v in score.items() if v}
    score[0] = int(np.clip(round(m.intercept_[0] * post.HABIT_SCALE), -127, 127))
    keys = sorted(score)
    a.out.write_bytes(array.array("I", keys).tobytes() + array.array("b", [score[k] for k in keys]).tobytes())
    print(f"파일 {len(files)}개, 단어 틈 {len(y)}개 → 항목 {len(keys)}개, {a.out.stat().st_size // 1024}KB ({a.out})")


if __name__ == "__main__":
    main()
