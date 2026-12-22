"""교정 후보를 실제 음성으로 다시 확인 (해당 자막 구간만 다시 인식). GUI 없음."""
import re

try:
    from .speech import _ASR_MODES, _DEFAULT_ASR_MODE
except ImportError:   # AI 부품에서 단독 모듈로 불릴 때
    from speech import _ASR_MODES, _DEFAULT_ASR_MODE

_SR = 16000
_PAD = 0.3   # 자막 앞뒤로 더 잘라 들을 초
_FILL_PAD = 0.1   # 빈 줄 받아 적기: 옆 줄 말이 섞이지 않게 조금만


def _norm(text):
    return re.sub(r"\s+", "", text or "")


def judge(heard, wrong, right):
    """다시 들은 문장에 어느 표기가 나왔는지: 'right' | 'wrong' | None."""
    h = _norm(heard)
    has_right, has_wrong = right in h, wrong in h
    if has_right and not has_wrong:
        return "right"
    if has_wrong and not has_right:
        return "wrong"
    return None


def _load_model(mode, device):
    from faster_whisper import WhisperModel

    if device == "auto":
        try:
            import torch
            device = "cuda" if torch.cuda.is_available() else "cpu"
        except Exception:
            device = "cpu"
    model_name, beam = _ASR_MODES.get(mode, _ASR_MODES[_DEFAULT_ASR_MODE])[:2]
    model = WhisperModel(model_name, device=device,
                         compute_type="float16" if device == "cuda" else "int8")
    return model, beam


def _load(media_path, mode, device):
    from faster_whisper import decode_audio
    model, beam = _load_model(mode, device)
    try:   # faster_whisper의 decode_audio는 새 PyAV와 안 맞아 자동 자막과 같은 ffmpeg 읽기를 씀
        import whisperx
        audio = whisperx.load_audio(media_path)
    except ImportError:
        audio = decode_audio(media_path, sampling_rate=_SR)
    return model, beam, audio


def transcribe_spans(media_path, spans, mode=_DEFAULT_ASR_MODE, device="auto", language="ko", hotwords=None,
                     on_progress=None, cancelled=lambda: False):
    """spans: [(시작초, 끝초)] → 구간마다 받아 적은 글 (못 알아들으면 '')."""
    model, beam, audio = _load(media_path, mode, device)
    out = []
    for n, (start, end) in enumerate(spans):
        if cancelled():
            break
        a = max(0, int((start - _FILL_PAD) * _SR))
        b = min(len(audio), int((end + _FILL_PAD) * _SR))
        text = ""
        if b > a:
            segs, _ = model.transcribe(audio[a:b], language=language, beam_size=max(beam, 5), hotwords=hotwords,
                                       vad_filter=False, condition_on_previous_text=False, without_timestamps=True)
            text = " ".join(s.text.strip() for s in segs).strip()
        out.append(text)
        if on_progress:
            on_progress(n + 1, len(spans))
    return out


MIN_VOICE = 1.0        # 말소리가 이보다 짧은 빈 구간은 건너뜀 (초)
MIN_CONFIDENCE = -0.8  # 평균 로그 확률이 이보다 낮으면 지어낸 말로 봄 (실측: 진짜 -0.3~-0.65, 지어낸 말 -1.1)


def voice_spans(audio, gaps):
    """빈 구간에서 실제로 말소리가 나는 부분만 [(시작초, 끝초)]."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    out = []
    for a, b in gaps:
        found = get_speech_timestamps(audio[int(a * _SR):int(b * _SR)], VadOptions(min_silence_duration_ms=1500))
        if sum(v["end"] - v["start"] for v in found) >= MIN_VOICE * _SR:
            out += [(a + v["start"] / _SR, a + v["end"] / _SR) for v in found]
    return out


def hear_spans(audio, spans, mode=_DEFAULT_ASR_MODE, device="auto", language=None, hotwords=None, on_progress=None,
               model=None):
    """구간만 다시 인식 → segments [{start, end, text}]. 확신이 낮은 말은 버림."""
    beam = 5
    if model is None:
        model, beam = _load_model(mode, device)
    out = []
    for n, (a, b) in enumerate(spans):
        segs, _ = model.transcribe(audio[int(a * _SR):int(b * _SR)], language=language, beam_size=max(beam, 5),
                                   hotwords=hotwords, vad_filter=False, condition_on_previous_text=False,
                                   temperature=0.0)   # 애매하면 버리므로 다시 시도하지 않음
        for s in segs:
            text, start, end = s.text.strip(), a + s.start, min(b, a + s.end)
            if text and s.avg_logprob >= MIN_CONFIDENCE and end > start:
                out.append({"start": start, "end": end, "text": text})
        if on_progress:
            on_progress(n + 1, len(spans))
    return out


def verify(media_path, items, mode=_DEFAULT_ASR_MODE, device="auto",
           on_progress=None, cancelled=lambda: False):
    """items: [(시작초, 끝초, 바꿀 표기, 바른 표기)] → 항목별 'right' | 'wrong' | None."""
    model, beam, audio = _load(media_path, mode, device)

    results = []
    for n, (start, end, wrong, right) in enumerate(items):
        if cancelled():
            break
        a = max(0, int((start - _PAD) * _SR))
        b = min(len(audio), int((end + _PAD) * _SR))
        heard = ""
        if b > a:
            # 두 표기를 똑같이 힌트로 줘서 소리에 가까운 쪽을 고르게 함
            segs, _ = model.transcribe(audio[a:b], language="ko", beam_size=max(beam, 5),
                                       initial_prompt=f"{right}, {wrong}",
                                       vad_filter=False, condition_on_previous_text=False,
                                       without_timestamps=True)
            heard = "".join(s.text for s in segs)
        results.append(judge(heard, wrong, right))
        if on_progress:
            on_progress(n + 1, len(items))
    return results
