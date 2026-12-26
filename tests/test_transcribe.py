"""자동 자막: 인식 결과를 자막 줄로 나누기·다듬기와 불러오기."""
import os

from harness import steps, ctx, eq, expect, fresh_dir, load_sample, near, test, wait_until


def _tp():
    from srt_editor import transcript_post
    return transcript_post


def split_uses_word_times_and_interpolates_missing_ones():
    T = _tp()
    seg = {"start": 10.0, "end": 16.0, "text": "오늘은 새로 나온 게임을 같이 해 볼 거예요 정말 재밌을 것 같아요",
           "words": [{"word": "오늘은", "start": 10.0, "end": 10.5}, {"word": "새로", "start": 10.6, "end": 10.9},
                     {"word": "나온", "start": 11.0, "end": 11.3}, {"word": "게임을", "start": 11.4, "end": 11.9},
                     {"word": "같이", "start": 12.0, "end": 12.3}, {"word": "해"},   # 정렬 실패 단어
                     {"word": "볼", "start": 12.6, "end": 12.8}, {"word": "거예요", "start": 12.9, "end": 13.5},
                     {"word": "정말", "start": 14.0, "end": 14.4}, {"word": "재밌을", "start": 14.5, "end": 15.0},
                     {"word": "것", "start": 15.1, "end": 15.2}, {"word": "같아요", "start": 15.3, "end": 15.9}]}
    lines = T.split_segment(seg, 16)
    expect(len(lines) >= 2, f"나뉘어야 함: {lines}")
    eq(lines[0]["start"], 10.0, "첫 줄은 첫 단어 시작")
    eq(lines[-1]["end"], 15.9, "끝 줄은 마지막 단어 끝")
    for a, b in zip(lines, lines[1:]):
        expect(a["end"] <= b["start"] + 1e-6, f"줄끼리 겹치지 않음: {a} {b}")
        expect(a["end"] < 16.0, "단어 시간을 못 찾아도 문장 전체 시간을 받지 않음")


def char_split_leaves_no_short_tail_and_balances_lines():
    T = _tp()
    eq(T.split_by_chars("자 얘들아 내가 또 꿈에서 우리의 사업체를", 20), ["자 얘들아 내가 또 꿈에서 우리의 사업체를"],
       "몇 글자 넘치는 건 꼬리('사업체를')를 떼지 않고 한 줄")
    eq(T.split_by_chars("자 얘들아 내가 또 꿈에서 우리의 사업체를 어떻게 이끌어가면 좋을지 생각을 해왔거든", 20),
       ["자 얘들아 내가 또 꿈에서 우리의 사업체를", "어떻게 이끌어가면 좋을지 생각을 해왔거든"], "넘으면 고르게 나눔")
    lines = T.split_by_chars("모르겠어요 저 근데 엄청 무서운 사람이 갑자기 나타나서 막 쫓아왔어요", 20)
    expect(not any(T.dangling_word(l.split()[-1]) == 2 for l in lines[:-1]), f"꾸미는 말로 줄이 끝나지 않음: {lines}")
    lines = T.split_by_chars("가나다 " * 20, 20)
    expect(all(len(l) <= 25 for l in lines) and max(map(len, lines)) - min(map(len, lines)) <= 4, f"{lines}")


def short_segment_splits_at_pause_or_sentence_end_but_keeps_tiny_pieces():
    T = _tp()
    seg = {"start": 0.0, "end": 4.0, "text": "아 그냥 딱 봤는데! 이쁘다 진짜",
           "words": [{"word": "아", "start": 0.0, "end": 0.2}, {"word": "그냥", "start": 0.6, "end": 0.9},
                     {"word": "딱", "start": 1.0, "end": 1.1}, {"word": "봤는데!", "start": 1.2, "end": 1.7},
                     {"word": "이쁘다", "start": 1.8, "end": 2.3}, {"word": "진짜", "start": 2.9, "end": 3.3}]}
    lines = T.build_lines([seg], 20)
    eq([l["text"] for l in lines], ["아 그냥 딱 봤는데!", "이쁘다 진짜"],
       "20자 안이어도 문장부호에서 나누고, 4자 미만 조각('아', '이쁘다')은 쉼이 있어도 붙여 둠")
    near(lines[1]["start"], 1.75, 1e-6, "단어 시작보다 0.05초 일찍 시작")
    near(lines[0]["start"], 0.0, 1e-6, "0초보다 앞으로는 안 감")
    lines = T.lead_in([{"start": 1.0, "end": 2.0}, {"start": 2.02, "end": 3.0}, {"start": 3.0, "end": 4.0}])
    eq([round(l["start"], 3) for l in lines], [0.95, 2.0, 3.0], "앞 줄 끝보다 앞으로는 안 감, 붙은 줄은 그대로")
    seg2 = dict(seg, words=[dict(w) for w in seg["words"]])
    seg2["words"][4]["word"] = "정말이쁘다"
    eq([l["text"] for l in T.build_lines([seg2], 20)], ["아 그냥 딱 봤는데!", "정말이쁘다", "진짜"],
       "4자 이상이면 0.25초 넘는 쉼에서 나눔")
    seg3 = {"start": 0.0, "end": 2.0, "text": "예? 울지마!",
            "words": [{"word": "예?", "start": 0.0, "end": 0.3}, {"word": "울지마!", "start": 0.4, "end": 1.0}]}
    eq([l["text"] for l in T.build_lines([seg3], 20)], ["예?", "울지마!"], "짧아도 문장 끝(?!)이면 나눔 — 말 주고받는 곳")
    eq([l.get("gaps") for l in T.build_lines([seg2], 20)], [[0.4, 0.95, 1.15], [], []],
       "줄마다 단어 사이 틈 시각 (S로 나눌 때 씀)")
    w4 = ["순위에", "없습니다", "아니", "왔다", "갔다", "해요"]
    seg4 = {"start": 0.0, "end": 3.0, "text": " ".join(w4),
            "words": [{"word": w, "start": i * 0.5, "end": i * 0.5 + 0.4} for i, w in enumerate(w4)]}
    eq([l["text"] for l in T.build_lines([seg4], 20)], ["순위에 없습니다", "아니 왔다 갔다 해요"],
       "부호 없어도 두 글자 이상 종결어미에서 나눔, '아니'·한 글자 '다'는 안 나눔")


def lines_break_where_breath_is_and_stay_joined_when_voice_continues():
    T = _tp()

    def lines(pairs, mx=15):
        ws = [{"word": w, "start": i * 0.5, "end": i * 0.5 + 0.45, "breath": b} for i, (w, b) in enumerate(pairs)]
        seg = {"start": 0.0, "end": len(ws) * 0.5, "text": " ".join(w for w, _ in pairs), "words": ws}
        return [l["text"] for l in T.build_lines([seg], mx)]
    eq(lines([("안녕하시게", 1.0), ("제가", 0.06), ("1만팔을", 0.68), ("달성하게", 0.0), ("되었습니다", -1.0),
              ("여러분들", 0.9), ("제가", -1.0), ("1만팔을", 0.86)]),
       ["안녕하시게", "제가 1만팔을", "달성하게 되었습니다 여러분들", "제가 1만팔을"],
       "숨 쉬는 곳에서 나누고, 소리가 이어지면 '습니다' 뒤라도 안 나눔")
    eq(lines([("어때요?", 0.0), ("좋아요", 0.0)]), ["어때요?", "좋아요"], "물음표 뒤는 늘 나눔")
    eq(lines([("여러분들", 0.9), ("와", 0.35), ("이거", 0.0), ("데뷔", 0.0), ("때", 0.0), ("말고", 0.0), ("이래본", 0.1),
              ("거는", 0.0), ("진짜", 0.0), ("너무", 0.0), ("오랜만인데요", 0.2)]),
       ["여러분들", "와 이거 데뷔 때 말고", "이래본 거는 진짜 너무 오랜만인데요"], "감탄사는 다음 말에 붙이고 이음말 뒤에서 나눔")
    eq(lines([("누나가", 0.0), ("돼버렸어요", -1.0), ("누나라고", 0.9), ("허당", 1.0), ("허당입니다", 0.0), ("근데", 0.0),
              ("여러분들", 0.0), ("다", 0.15), ("아실", 0.07), ("거", 0.0), ("생각합니다", 0.4)]),
       ["누나가 돼버렸어요", "누나라고", "허당", "허당입니다", "근데 여러분들 다 아실 거 생각합니다"],
       "문장이 끝나면 소리가 이어져도 나누고, 다시 꺼낸 말·'근데' 앞에서 나눔")
    eq(lines([("갱단이", -1.0), ("만들어졌는데", -1.0), ("알보칠이라는", 0.0), ("갱단이었습니다", 0.8)]),
       ["갱단이 만들어졌는데", "알보칠이라는 갱단이었습니다"], "'~라는'은 뒷말에 붙임")
    eq(lines([("박쥐하고", 0.0), ("날개", -1.0), ("이", 0.0), ("날개가", 0.0), ("있는", -1.0), ("이유는", 0.35)]),
       ["박쥐하고 날개", "이 날개가 있는 이유는"])
    eq(lines([("너무", 0.0), ("감사합니다", 0.0), ("감사합니다", 0.0)]), ["너무 감사합니다 감사합니다"], "되풀이한 말은 붙임")
    eq(lines([("여러분들", 0.93), ("어때요?", 0.5), ("좋죠", 0.0)]), ["여러분들 어때요?", "좋죠"], "짧은 물음은 앞말에 붙임")
    ws = ["가나다" + c for c in "강낭당랑망방상앙장"]
    got = lines([(w, 0.0) for w in ws])
    expect(all(len(t) <= 20 for t in got) and " ".join(got) == " ".join(ws), "숨이 없어도 글자 수 한도는 지킴")
    eq(lines([("데뷔", 0.0), ("때", 0.0), ("말고", 0.0), ("이래본", 0.1), ("거는", 0.1), ("진짜처음인데", 0.0)]),
       ["데뷔 때 말고", "이래본 거는 진짜처음인데"], "'거·것·수·때' 앞에서는 안 나눔")
    eq(lines([("가" * 45, 0.0), ("나", 0.0)])[0], "가" * 15, "한도보다 긴 단어는 글자로 자름")


def lines_follow_habits_learned_from_edited_subtitles():
    import pathlib
    from srt_editor import transcript_post as post
    expect(len(post._habits()) > 10000, "점수표 파일을 못 읽음")
    ends = post.habit_scores("이걸 하고 있는데요 자 이제 시작해볼게요".split())
    expect(ends[2] > 0 > ends[3], f"'있는데요' 뒤는 끊고 '자' 뒤는 붙이는 편: {ends}")
    text = "제가 어제 방송을 했는데요 자 이제 오늘은 다른 걸 해보겠습니다"
    seg = {"start": 0, "end": 6, "words": [{"word": w, "start": i * 0.5, "end": i * 0.5 + 0.45, "breath": 0.1}
                                           for i, w in enumerate(text.split())]}
    got = [p["text"] for p in post.split_by_breath(seg, 15)]
    eq(" ".join(got), text, "글자는 그대로")
    expect(any(t.endswith("했는데요") for t in got), f"말이 끝난 곳에서 나눔: {got}")
    old = post.HABITS_FILE
    try:   # 점수표가 없어도 예전 규칙으로 나눔
        post.HABITS_FILE = pathlib.Path("없는파일.bin")
        post._habits.cache_clear()
        eq(post.habit_scores(["가"]), None)
        eq(" ".join(p["text"] for p in post.split_by_breath(seg, 15)), text)
    finally:
        post.HABITS_FILE = old
        post._habits.cache_clear()


def breath_is_measured_from_long_last_syllable_and_silence():
    import numpy as np
    from srt_editor import speech
    sr = 16000
    t = np.arange(int(sr * 2.0)) / sr
    x = (0.3 * np.sin(2 * np.pi * 500 * t)).astype(np.float32)
    x[int(0.9 * sr):sr] = 0   # 첫 단어 뒤만 소리가 꺼짐
    ws = [{"word": "가나", "start": 0.1, "end": 0.6, "last": 0.4}, {"word": "다라", "start": 1.0, "end": 1.3, "last": 1.1},
          {"word": "마바", "start": 1.6, "end": 1.9, "last": 1.7}, {"word": "7"}]
    speech.add_breath([{"words": ws}, {"words": []}], x)
    eq([w.get("breath") for w in ws], [1.0, -1.0, None, None], "늘이고 꺼지면 1, 이어지면 -1")
    expect(all("last" not in w for w in ws))
    eq(speech.romanize("안녕 AB"), "annyeongab")


def hallucinations_and_repeats_are_removed():
    T = _tp()
    segs = [{"start": 0, "end": 2, "text": "안녕하세요 여러분"},
            {"start": 3, "end": 5, "text": "시청해 주셔서 감사합니다."},
            {"start": 6, "end": 7, "text": "감사합니다"},
            {"start": 8, "end": 9, "text": "아 진짜"}, {"start": 9, "end": 10, "text": "아 진짜"},
            {"start": 10, "end": 11, "text": "아 진짜"}, {"start": 11, "end": 12, "text": "아 진짜"},
            {"start": 13, "end": 14, "text": "MBC 뉴스 김철수입니다"}]
    lines = T.build_lines(segs, 25)
    eq([l["text"] for l in lines], ["안녕하세요 여러분", "감사합니다", "아 진짜", "MBC 뉴스 김철수입니다"],
       "지어낸 문장은 빼고, 실제로 말할 법한 '감사합니다'와 긴 문장은 남김")
    eq((round(lines[2]["start"], 3), round(lines[2]["end"], 3)), (7.95, 12.95),
       "반복 줄은 하나로 합치고 시간은 이어 붙임 (시작 0.05초 앞당김, 끝은 다음 줄까지 메움)")
    words = ["마무", "루시", "헥시아", "아구", "아빠킹", "아즈", "레비안"]
    segs = [{"start": 0, "end": 3, "text": "마무 루시, 헥시아, 아구, 아빠킹, 아즈, 레비안, 마무"},
            {"start": 4, "end": 5, "text": "루시, 헥시아 왔어?"},
            {"start": 6, "end": 7, "text": "마무 루시 헥시아 아구"}]
    eq([l["text"] for l in T.build_lines(segs, 25, prompt_words=words)], ["루시 헥시아 왔어?", "마무 루시 헥시아 아구"],
       "사전 단어만 쉼표로 늘어놓은 줄(힌트가 새어 나온 것)만 뺌")


def made_up_credit_line_is_removed_but_real_words_stay():
    T = _tp()
    ws = "여러분 안녕 자막 제공 및 영상 제공 및 광고를 포함하고 있습니다. 가자".split()
    seg = {"start": 0.0, "end": 6.0, "text": " ".join(ws),
           "words": [{"word": w, "start": i * 0.5, "end": i * 0.5 + 0.45} for i, w in enumerate(ws)]}
    eq(" ".join(l["text"] for l in T.build_lines([seg], 20)), "여러분 안녕 가자", "지어낸 안내 문구만 뺌")
    eq(T.build_lines([{"start": 0.0, "end": 3.0, "text": " ".join(ws[2:11])}], 20), [], "그것뿐이면 줄도 없음")
    ad = "이 영상은 유료 광고를 포함하고 있습니다"
    eq(" ".join(l["text"] for l in T.build_lines([{"start": 0.0, "end": 3.0, "text": ad}], 30)), ad, "진짜 광고 안내는 남김")


def missed_speech_gaps_are_found_heard_again_and_inserted():
    from types import SimpleNamespace as NS
    from srt_editor import speech, correction_audio

    def w(t, a=None, b=None):
        return {"word": t} if a is None else {"word": t, "start": a, "end": b}
    segs = [{"start": 1.0, "end": 9.0, "text": "가 나", "words": [w("가", 1.0, 2.0), w("나", 8.0, 9.0)]},
            {"start": 10.0, "end": 16.0, "text": "다 7 라", "words": [w("다", 10.0, 11.0), w("7"), w("라", 15.0, 16.0)]}]
    eq(speech.find_gaps(segs, 20.0), [(2.0, 8.0), (16.0, 20.0)], "2.5초 넘게 빈 곳만, 시간 모르는 단어가 끼면 뺌")
    model = NS(transcribe=lambda audio, **k: ([NS(text=" 진짜 말", start=0.5, end=1.5, avg_logprob=-0.4),
                                               NS(text="다음 영상에서", start=2.0, end=3.0, avg_logprob=-1.1)], None))
    new = correction_audio.hear_spans([0.0] * 16000 * 20, [(3.0, 7.0)], language="ko", model=model)
    eq(new, [{"start": 3.5, "end": 4.5, "text": "진짜 말"}], "확신이 낮은 말은 버림")
    said = [{"words": [{"word": t, "start": float(i), "end": i + 0.5} for i, t in enumerate("자 힌트 하나 드리겠습니다".split())]}]
    heard = [{"start": 6.0, "end": 7.0, "text": "자, 힌트 하나 드리겠습니다."}, {"start": 7.0, "end": 8.0, "text": "정답 오리건 트레일"}]
    eq([s["text"] for s in speech.drop_heard_already(said, heard)], ["정답 오리건 트레일"], "옆에 이미 있는 말은 뺌")
    out = speech.insert_segments(segs, new + [{"start": 17.0, "end": 18.0, "text": "끝"}])
    eq([s["text"] for s in out], ["가", "진짜 말", "나", "다 7 라", "끝"], "빈자리에 시간 순서로 끼움")
    eq((out[0]["end"], out[2]["start"]), (2.0, 8.0))


def timing_fix_removes_overlap_and_stretches_tiny_lines():
    T = _tp()
    lines = T.fix_timing([{"start": 0.0, "end": 2.5, "text": "a"}, {"start": 2.0, "end": 2.05, "text": "b"},
                          {"start": 5.0, "end": 6.0, "text": "c"}])
    eq([(l["start"], l["end"]) for l in lines], [(0.0, 2.0), (2.0, 2.3), (5.0, 6.0)])


def short_gaps_between_lines_are_filled():
    T = _tp()
    lines = T.build_lines([{"start": 0.0, "end": 1.0, "text": "첫 번째 줄이에요"},
                           {"start": 1.4, "end": 2.0, "text": "두 번째 줄이에요"},
                           {"start": 4.0, "end": 5.0, "text": "한참 뒤 줄이에요"}])
    eq([(round(l["start"], 3), round(l["end"], 3)) for l in lines], [(0.0, 1.35), (1.35, 2.0), (3.95, 5.0)],
       "1초 미만 빈틈은 앞 줄을 늘려 메우고, 긴 쉼은 그대로 (시작은 0.05초 앞당김)")


def period_option_adds_or_strips_whisper_period():
    T = _tp()
    every = T.PUNCT_ALL
    eq(T.finish_text("안녕하세요."), "안녕하세요")
    eq(T.finish_text("진짜?"), "진짜?")
    eq(T.finish_text("안녕하세요", every), "안녕하세요.", "문장이 끝난 줄은 온점 채움")
    eq(T.finish_text("오늘은 다 같이", every), "오늘은 다 같이", "말 중간에서 끊긴 줄에는 안 붙임")
    eq(T.finish_text("아, 그래서 \"진짜\"라고 했어요."), "아 그래서 진짜라고 했어요", "기본은 ?!만")
    eq(T.finish_text("3.5배, 100,000원..."), "3.5배 100,000원", "숫자 안의 점·쉼표는 남김")
    s = "음... 그럼, '신작'부터 I'm 해볼까요? 좋아요! 시작합니다."
    eq(T.finish_text(s, every), s)
    for keep, want in ((",", "음 그럼, 신작부터 I'm 해볼까요 좋아요 시작합니다"),
                       ("…", "음... 그럼 신작부터 I'm 해볼까요 좋아요 시작합니다"),
                       (".", "음 그럼 신작부터 I'm 해볼까요 좋아요 시작합니다."),
                       ("'", "음 그럼 '신작'부터 I'm 해볼까요 좋아요 시작합니다"),
                       ("?", "음 그럼 신작부터 I'm 해볼까요? 좋아요 시작합니다"),
                       ("", "음 그럼 신작부터 I'm 해볼까요 좋아요 시작합니다")):
        eq(T.finish_text(s, keep), want, f"{keep!r}만 살림")
    eq([T.saved_punct(c) for c in ({}, {"transcribe_period": True}, {"transcribe_period": True, "transcribe_punct": ",?"})],
       ["?!", every, "?,"], "예전 켬/끔 설정도 이어받음")


@test
def find_and_replace_one_and_all_with_single_undo(app):
    from harness import pump
    load_sample(app, n=6)
    texts = ["마모의 방송", "오늘 마모가 왔어요", "평범한 줄", "MAMO 마모", "끝", "마모"]
    for s, t in zip(app.subtitles, texts):
        s["text"] = t
    app._fill_slots(app._vscroll_top)
    app._open_replace()
    app._search_var.set("마모")
    app._replace_var.set("마무")
    pump(0.1)
    app._select_row(0); app._search_update()
    app._replace_one()
    eq(app.subtitles[0]["text"], "마무의 방송", "바꾸기: 지금 줄만")
    eq(app.subtitles[1]["text"], "오늘 마모가 왔어요")
    eq(app._selected_row_idx, 1, "다음 일치로 이동")
    app._replace_entry.focus_force()
    pump(0.05)
    app._replace_entry.event_generate("<Shift-Return>")   # 바꿀 말 칸에서 Shift+Enter = 모두 바꾸기
    pump(0.05)
    eq([s["text"] for s in app.subtitles], ["마무의 방송", "오늘 마무가 왔어요", "평범한 줄", "MAMO 마무", "끝", "마무"])
    app._undo()
    eq([s["text"] for s in app.subtitles][:2], ["마무의 방송", "오늘 마모가 왔어요"], "모두 바꾸기는 실행 취소 한 번에")
    app._search_var.set("mamo"); app._replace_var.set("Mamu"); app._replace_all()
    eq(app.subtitles[3]["text"], "Mamu 마모", "대소문자 구분 없이 찾음")


@test
def playback_speed_renders_audio_and_keeps_media_time(app):
    import time
    from harness import pump, wait_until
    from srt_editor import stretch
    load_sample(app, n=6, with_wav=True)
    src = app.player._filepath
    app._set_play_speed(2.0)
    wait_until(lambda: app.player.speed == 2.0 and app._speed_btn.itemcget("label", "text") == "2배속", 15,
               lambda: app._speed_btn.itemcget("label", "text"))
    expect(stretch.cache_path(src, 2.0).exists(), "배속 소리를 만들어 둠")
    app._do_seek(4.0)
    app._media_play_pause()
    time.sleep(0.5)
    pos = app.player.position
    app._media_play_pause()
    expect(4.8 <= pos <= 5.6, f"2배속: 0.5초에 원본 시간으로 약 1초 진행 ({pos:.2f})")
    app._speed_step(-1)
    wait_until(lambda: app.player.speed == 1.5, 15)
    expect(abs(app.player.position - pos) < 0.01, "배속을 바꿔도 위치 유지")
    app._set_play_speed(4.0)
    wait_until(lambda: app.player.speed == 4.0, 15)
    app._set_play_speed(1.0)
    eq((app.player.speed, app.player._speed_path), (1.0, None), "1배속은 원본 그대로")
    load_sample(app, n=4, with_wav=True)
    pump(0.3)
    eq(app._speed_btn.itemcget("label", "text"), "1배속", "새 미디어는 1배속부터")
    pump(0.3)
    expect(not stretch.cache_path(src, 2.0).exists() or app.player._filepath == src, "다른 파일의 배속 소리는 지움")


def toolbar_button_asks_before_replacing_and_opens_options(app):
    from harness import toplevels, pump
    load_sample(app, n=4, with_wav=True)
    ctx.answers["askyesno"] = False
    app._open_auto_transcribe()
    pump(0.2)
    eq([m[1] for m in ctx.msgs], ["자동 자막"], "있던 자막을 바꾸기 전에 물어봄")
    expect(not [w for w in toplevels() if w.title() == "자막 자동 생성"], "취소하면 창 안 뜸")
    ctx.answers["askyesno"] = True
    app._open_auto_transcribe()
    pump(0.3)
    expect([w for w in toplevels() if w.title() == "자막 자동 생성"], "확인하면 생성 창")


def slide_opens_and_closes_sections_smoothly(app):
    import tkinter as tk
    import srt_editor.widgets as W
    from harness import pump
    win = tk.Toplevel(app)
    win.geometry("300x400+10+10")
    tk.Label(win, text="위").pack()
    box = tk.Frame(win)
    for k in range(4):
        tk.Label(box, text=f"줄 {k}").pack()
    tk.Label(win, text="아래").pack()
    pump(0.3)
    W.ANIMATE = True

    def overlay():
        return [w for w in win.winfo_children() if isinstance(w, tk.Canvas)]
    try:
        W.slide(box, True)
        expect(box.winfo_manager() == "pack", "실제 칸은 바로 펼친 상태로 배치")
        ov = overlay()
        expect(ov, "그림 덮개로 움직임")
        y1 = ov[0].coords("move")[1]
        pump(0.08)
        y2 = ov[0].coords("move")[1] if overlay() else None
        pump(0.4)
        expect(y2 is not None and y2 > y1 and not overlay(), f"아래 내용이 내려감 {y1} → {y2}, 끝나면 덮개 없음")
        W.slide(box, False)
        expect(box.winfo_manager() == "" and overlay(), "접을 때도 실제 칸은 바로 숨기고 그림으로 움직임")
        pump(0.4)
        expect(not overlay())
    finally:
        W.ANIMATE = False
        win.destroy()

def opened_section_scrolls_into_view(app):
    import tkinter as tk
    import srt_editor.widgets as W
    from harness import pump
    win = tk.Toplevel(app)
    win.geometry("400x300+10+10")
    outer, inner = app._make_scrollable(win)
    outer.pack(fill="both", expand=True)
    tk.Frame(inner, height=240, width=50).pack()
    row = tk.Label(inner, text="누르는 줄")
    row.pack()
    box, tall = tk.Frame(inner, height=150, width=50, bg="#446"), tk.Frame(inner, height=900, width=50)
    pump(0.3)
    view = W._scroll_view(box)

    def y(w):
        return w.winfo_rooty() - view.winfo_rooty()
    try:
        for W.ANIMATE in (False, True):
            W.slide(box, True, fill="x")
            pump(0.1)
            half = view.canvasy(0)
            pump(0.5)
            end = view.canvasy(0)
            expect(0 < half < end if W.ANIMATE else half == end > 0, f"부드럽게 스크롤됨 {half} → {end}")
            expect(y(row) >= 0 and y(box) + 150 <= view.winfo_height(), f"펼친 칸이 다 보임 {y(row)} {y(box)}")
            expect(not [w for w in win.winfo_children() if isinstance(w, tk.Canvas)], "덮개는 치움")
            W.slide(box, False)
            pump(0.5)
            eq((view.canvasy(0), box.winfo_manager()), (0, ""), "접으면 제자리로")
        W.slide(tall, True, fill="x")
        pump(0.5)
        expect(0 <= y(row) and y(tall) <= 75, f"화면보다 긴 칸은 누른 줄까지만 올림 {y(row)} {y(tall)}")
    finally:
        W.ANIMATE = False
        win.destroy()


def narrow_window_hides_shortcut_buttons_and_restores_them(app):
    from harness import pump
    load_sample(app, n=4)
    names = lambda: [w.itemcget("label", "text") for w in app._tb_frame.pack_slaves() if hasattr(w, "set_on")]
    app.geometry("1280x800"); pump(0.5)
    expect("실행 취소" in names() and "다른 이름으로" in names(), names())
    expect("잘라내기" not in names() and "붙여넣기" not in names(), "우클릭 메뉴·단축키로만")
    app.subtitles[0]["_check"], app.subtitles[1]["speaker"] = True, ""   # 남은 작업 버튼까지 보일 때
    app._update_count()
    app.geometry("900x700"); pump(0.5)
    expect(app._toolbar_need() <= app._tb_frame.winfo_width(), "좁아도 툴바가 넘치지 않음")
    expect("다른 이름으로" not in names() and "설정" in names() and "내보내기" in names(), names())
    app.geometry("1280x800"); pump(0.5)
    expect("실행 취소" in names() and "다른 이름으로" in names(), f"넓히면 되살아남: {names()}")
    order = names()
    expect(order.index("다시 실행") < order.index("자동 자막") and order.index("저장") < order.index("다른 이름으로")
           < order.index("실행 취소"), f"원래 자리로: {order}")


@test
def t_key_fills_empty_selected_lines_from_audio(app):
    from harness import app_key
    load_sample(app, with_wav=True)
    for i in (2, 3):
        app.subtitles[i]["text"] = ""
    keep = app.subtitles[4]["text"]
    app._selected_rows = {2, 3, 4}
    app._selected_row_idx = 2
    jobs = []
    app._ensure_ai = lambda then: then()

    def fake(job, **k):
        jobs.append(job)
        return {"texts": ["새로 들은 말", ""]}
    app._run_ai_job = fake
    app_key("t")
    wait_until(lambda: app.subtitles[2]["text"] == "새로 들은 말", 5, "받아 적은 글 채움")
    eq(jobs[0]["type"], "fill")
    eq(len(jobs[0]["spans"]), 2, "선택 중 빈 줄만 보냄")
    near(jobs[0]["spans"][0][0], app._ts_cache[2][0], 0.001)
    eq(app.subtitles[3]["text"], "", "못 알아들은 줄은 그대로")
    eq(app.subtitles[4]["text"], keep, "글이 있던 줄은 그대로")
    app._undo()
    eq(app.subtitles[2]["text"], "", "실행 취소 한 번에 되돌림")


@test
def auto_transcribe_loads_lines_and_removes_temp_file(app):
    import tempfile
    p = load_sample(app, n=4, with_wav=True)
    before = set(os.listdir(tempfile.gettempdir()))
    segs = [{"start": 0.5, "end": 2.0, "text": "안녕하세요 여러분."},
            {"start": 2.5, "end": 4.0, "text": "시청해주셔서 감사합니다"},
            {"start": 4.5, "end": 6.0, "text": "오늘 방송 시작할게요"}]
    app._run_ai_job = lambda job, on_event=None, cancelled=None: {"segments": segs, "language": "ko"}
    app._auto_transcribe(str(p["wav"]))
    wait_until(lambda: len(app.subtitles) == 2 and app.subtitles[0]["text"] == "안녕하세요 여러분", 10,
               lambda: f"{[s['text'] for s in app.subtitles]} {ctx.msgs}")
    eq([s["text"] for s in app.subtitles], ["안녕하세요 여러분", "오늘 방송 시작할게요"])
    left = [f for f in set(os.listdir(tempfile.gettempdir())) - before if f.endswith(".srt")]
    eq(left, [], "임시 SRT는 지움")
    expect(app.save_path.endswith(".srt") and app._unsaved, "미디어 이름으로 저장 대기")
    # 직접 두 번 고친 말은 다음 자동 자막에 바로 반영
    app.subtitles[0]["text"], app.subtitles[1]["text"] = "지아야 안녕", "지아씨 방송"
    app._open_replace()
    app._search_var.set("지아"); app._replace_var.set("지하")
    app._replace_all()
    segs[2]["text"] = "지아야 방송 끝"
    app._auto_transcribe(str(p["wav"]))
    wait_until(lambda: app.subtitles[-1]["text"] == "지하야 방송 끝", 10, lambda: [s["text"] for s in app.subtitles])

def learned_fixes_need_two_same_fixes_and_skip_kept_words():
    from srt_editor import learned_fixes as LF
    store = {}
    LF.learn(store, "야 지아야 너 뭐해", "야 지하야 너 뭐해")
    eq(LF.rules(store), {}, "한 번 고친 건 아직 적용 안 함")
    LF.learn(store, "지아씨가 다 불었어", "지하씨가 다 불었어")
    eq(LF.rules(store), {"지아": "지하"}, "두 번 똑같이 고치면 적용")
    eq(LF.apply("고맙다 지아야 지아씨는?", LF.rules(store)), ("고맙다 지하야 지하씨는?", 2), "조사·호칭은 그대로")
    LF.learn(store, "손해를 봤어", "순해를 봤어")
    LF.learn(store, "손해야 왔어", "순해야 왔어")
    LF.learn(store, "그건 손해가 크다 진짜", "그건 손해가 크다 정말")
    expect("손해" not in LF.rules(store), "고친 줄에서 그대로 둔 적 있는 말(진짜 단어)은 적용 안 함")


def numbers_and_acronyms_read_aloud_for_alignment():
    from srt_editor.speech import spoken_form
    eq([spoken_form(w) for w in ("7030이야", "40만원인데", "100,000원", "1억", "EMS에선", "ATM기", "그냥")],
       ["칠천삼십이야", "사십만원인데", "십만원", "일억", "이엠에스에선", "에이티엠기", "그냥"], "정렬할 때만 읽는 소리로")


def whisper_repeat_loops_are_found_and_retried():
    from srt_editor import speech, ai_worker

    def seg(t, s, e):
        return {"text": t, "start": s, "end": e}
    segs = [seg("시작", 0, 1)] + [seg(" 정지해주세요.", 1 + k, 2 + k) for k in range(6)] + [seg("끝", 8, 9)]
    eq(speech.find_loops(segs), [(1, 6)], "같은 문장 4번 이상 이어지면 반복 오류")
    eq(speech.find_loops(segs[:4]), [], "3번까지는 그대로")
    stut = [seg("보스", 0, 1), seg("아니이이이이이이이이이이이이", 1, 3), seg("이이이이이이이이이이", 3, 5), seg("가자", 5, 6)]
    eq(speech.find_loops(stut), [(1, 2)], "한 문장 안 글자 반복도 (이어진 줄은 묶어서)")
    eq(speech.find_loops([seg("오지마 오지마 오지마", 0, 2)]), [], "몇 번 반복은 실제 말일 수 있어 그대로")
    glued = [seg("정지해주세요. " * 12, 0, 20)]
    eq(speech.find_loops(glued), [(0, 0)], "정렬 전처럼 한 줄에 붙은 문장 반복도")

    class Model:
        def __init__(self, result):
            self.result, self.calls = result, []

        def transcribe(self, audio, **kw):
            self.calls.append((len(audio), kw.get("chunk_size")))
            return {"segments": self.result}
    status, ai_worker.status = ai_worker.status, lambda *a, **k: None
    try:
        good = Model([seg("나 돈이 없어", 0.5, 1.5), seg("그냥 가라", 3.0, 4.0)])
        out = ai_worker._retry_loops(good, [0.0] * (16000 * 10), segs, 8, "ko")
        eq([s["text"] for s in out], ["시작", "나 돈이 없어", "그냥 가라", "끝"], "반복 구간을 다시 인식한 결과로 바꿈")
        eq((out[1]["start"], out[2]["end"]), (1.5, 5.0), "다시 인식한 시간은 구간 시작 기준으로 옮김")
        eq(good.calls[0], (16000 * 6, speech.LOOP_RETRY_CHUNK), "그 구간만 짧은 조각으로")
        bad = Model([seg("정지", 0, 1)] * 5)
        eq(len(ai_worker._retry_loops(bad, [0.0] * 160000, segs, 8, "ko")), len(segs), "다시 해도 반복이면 원래대로")
    finally:
        ai_worker.status = status


@test
def line_building():
    steps(long_lines_hold_one_sentence, lines_break_where_breath_is_and_stay_joined_when_voice_continues,
          lines_follow_habits_learned_from_edited_subtitles,
          breath_is_measured_from_long_last_syllable_and_silence,
          made_up_credit_line_is_removed_but_real_words_stay,
          missed_speech_gaps_are_found_heard_again_and_inserted, split_uses_word_times_and_interpolates_missing_ones, char_split_leaves_no_short_tail_and_balances_lines, short_segment_splits_at_pause_or_sentence_end_but_keeps_tiny_pieces, hallucinations_and_repeats_are_removed, timing_fix_removes_overlap_and_stretches_tiny_lines, short_gaps_between_lines_are_filled, period_option_adds_or_strips_whisper_period, whisper_repeat_loops_are_found_and_retried, learned_fixes_need_two_same_fixes_and_skip_kept_words, numbers_and_acronyms_read_aloud_for_alignment)


def long_lines_hold_one_sentence():
    post = _tp()

    def line(text, start, end, **kw):
        return dict({"start": start, "end": end, "said": end, "text": text, "speaker": "", "stop": False, "gaps": []}, **kw)
    got = post.join_sentences([line("그 레벨 대에", 0, 1), line("할 수 있는 거를", 1.1, 2), line("왕창 즐겨 놨구나", 2.1, 3.2),
                               line("그래서 저도", 3.6, 4.4), line("한번 해보려고", 4.5, 5.3), line("준비를 했습니다", 5.4, 6.5, gaps=[6.0])])
    eq([l["text"] for l in got], ["그 레벨 대에 할 수 있는 거를 왕창 즐겨 놨구나", "그래서 저도 한번 해보려고 준비를 했습니다"])
    eq((got[0]["start"], got[0]["end"], got[1]["gaps"]), (0, 3.2, [4.45, 5.35, 6.0]))
    two = [line("네 맞아요", 0, 1, speaker="화자 1", conf=0.9), line("진짜로요", 1.1, 2, speaker="화자 1", conf=0.2),
           line("아니에요", 2.1, 3, speaker="화자 2", conf=0.8), line("한참 뒤에", 5, 6, speaker="화자 2", conf=0.7)]
    got = post.join_sentences(two)
    eq([(l["text"], l["conf"]) for l in got], [("네 맞아요 진짜로요", 0.2), ("아니에요", 0.8), ("한참 뒤에", 0.7)], "화자·긴 쉼은 안 넘음")
    eq(post.join_sentences([]), [])
    long = post.join_sentences([line("가나다라 마바사", i, i + 0.9) for i in range(40)])
    expect(all(len(l["text"]) <= post.LONG_HARD and l["end"] - l["start"] <= post.LONG_HARD_SEC for l in long), "너무 길어지지 않음")
    eq(" ".join(l["text"] for l in long), " ".join(["가나다라 마바사"] * 40), "빠지는 말 없음")
    eq([post.saved_length(c) for c in ({}, {"transcribe_max_chars": 14}, {"transcribe_max_chars": 15},
                                       {"transcribe_max_chars": 14, "transcribe_length": "long"})],
       ["short", "custom", "short", "long"], "예전에 정한 글자 수는 그대로")


def _walk(w):
    for c in w.winfo_children():
        yield c
        yield from _walk(c)


def _dialog():
    from harness import pump, toplevels
    pump(0.3)
    return [w for w in toplevels() if w.title() == "자막 자동 생성"][-1]


def _seg_button(win, label):
    return next(w for w in _walk(win) if w.winfo_class() == "Canvas" and w.find_withtag("label")
                and w.itemcget("label", "text") == label)


@test
def subtitle_dialog_keeps_choices_and_shows_examples(app):
    from harness import new_app, pump, toplevels
    from srt_editor.config import _load_config, _save_config
    media = os.path.join(fresh_dir(), "새영상.mp3")
    cfg = _load_config(); cfg["transcribe_max_chars"] = 17; _save_config(cfg)
    app = new_app()
    app._ask_auto_transcribe(media)
    win = _dialog()
    _seg_button(win, "직접 17자")
    eq(app._line_length(), (17, False), "예전에 정한 글자 수 유지")

    def shown():
        cv = next(w for w in _walk(win) if w.winfo_class() == "Canvas" and str(w.cget("height")) == "84")
        return [cv.itemcget(i, "text") for i in cv.find_all()]
    before = shown()
    _seg_button(win, "길게").event_generate("<Enter>")
    expect("오늘은 다 같이 모여서 신작 게임을 해볼 건데요" in shown(), "올리면 예시가 바뀜")
    _seg_button(win, "길게").event_generate("<Leave>")
    eq(shown(), before, "벗어나면 고른 것으로")
    eq(app._transcribe_length, "custom", "올리기만 해서는 안 바뀜")
    _seg_button(win, "길게").master._select("long")
    _seg_button(win, "초안용").master._select("draft")
    calls = []
    app._auto_transcribe = lambda p, **k: calls.append((p, k["with_diarize"]))
    # 세부 설정을 닫으면 고른 그대로 돌아옴
    more = next(w for w in _walk(win) if type(w).__name__ == "FlatButton" and w.itemcget("label", "text") == "세부 설정")
    more.event_generate("<ButtonRelease-1>", x=3, y=3)
    pump(0.3)
    eq([w.title() for w in toplevels()], ["설정"])
    sw = app._settings_win
    _seg_button(sw, "쉼표 ,").master._select(",")
    _seg_button(sw, "느낌표 !").master._select("!")
    pump(0.2)
    eq((app._transcribe_punct, _load_config()["transcribe_punct"]), ("?,", "?,"), "문장부호는 하나씩 켜고 끔")
    expect(any(w.winfo_class() == "Label" and w.cget("text") == "음 그럼, 신작부터 해볼까요? 좋아요 시작합니다" for w in _walk(sw)), "예시도 바뀜")
    lang = _seg_button(sw, "자동 감지")
    expect(not lang.winfo_viewable(), "인식 언어는 고급에 접혀 있음")
    fold = [w for w in _walk(sw) if type(w).__name__ == "FlatButton" and w.itemcget("label", "text").startswith("고급") and w.winfo_viewable()]
    eq(len(fold), 1)
    fold[0].event_generate("<ButtonRelease-1>", x=3, y=3)
    pump(0.3)
    expect(lang.winfo_viewable(), "누르면 펼쳐짐")
    app._settings_win.tk.call(app._settings_win.protocol("WM_DELETE_WINDOW"))
    win = _dialog()
    start = next(w for w in _walk(win) if type(w).__name__ == "FlatButton" and w.itemcget("label", "text") == "생성 시작")
    start.event_generate("<ButtonRelease-1>", x=3, y=3)
    pump(0.2)
    eq(calls, [(media, False)])
    cfg = _load_config()
    eq((cfg["diarize_mode"], cfg["transcribe_length"], cfg["transcribe_max_chars"]), ("balanced", "long", 17))
    app = new_app()
    eq((app._line_length(), app._diarize_mode_init), ((15, True), "balanced"), "다시 켜도 그대로")

    # 길게로 실제 생성: 화자가 다르면 안 이어짐
    p = load_sample(app, n=2, with_wav=True)
    segs = [{"start": 0.2, "end": 1.4, "text": "오늘은 다 같이"}, {"start": 1.5, "end": 2.6, "text": "게임을 해볼 건데요"},
            {"start": 2.7, "end": 3.5, "text": "좋습니다"}]
    app._run_ai_job = lambda job, on_event=None, cancelled=None: (
        {"segments": segs} if job["type"] == "transcribe" else {"labels": [0, 0, 1], "conf": [0.9, 0.8, 0.7]})
    app._auto_transcribe(str(p["wav"]), with_diarize=True, hf_token="x")
    wait_until(lambda: app.subtitles and app.subtitles[-1]["text"] == "좋습니다", 10)
    eq([(s["speaker"], s["text"]) for s in app.subtitles], [("화자 1", "오늘은 다 같이 게임을 해볼 건데요"), ("화자 2", "좋습니다")])


@test
def several_files_are_transcribed_in_turn_and_saved(app):
    from harness import pump, sample_subs, toplevels, write_srt_file, write_wav
    from srt_editor.srt_io import parse_srt, read_srt_meta
    d = fresh_dir()
    wavs = [str(write_wav(d / f"{n}.wav", seconds=3)) for n in ("가", "나", "다", "라")]
    write_srt_file(d / "라.srt", sample_subs(2))   # 자막이 이미 있는 파일
    old = (d / "라.srt").read_bytes()
    jobs = []

    def fake(job, on_event=None, cancelled=None):
        name = os.path.basename(job["media"])[0]
        jobs.append((job["type"], name))
        if name == "나":
            raise RuntimeError("소리가 깨졌어요")
        if job["type"] == "diarize":
            return {"labels": [0, 1], "conf": [0.9, 0.1]}
        return {"segments": [{"start": 0.2, "end": 1.0, "text": f"{name} 안녕하세요"},
                             {"start": 1.5, "end": 2.5, "text": "반갑습니다"}], "language": "ko"}
    app._run_ai_job = fake
    # 열기 창에서 여러 개 → 설정은 한 번만 묻고 자막 없는 것만 넘김
    ctx.paths[:] = [wavs + [str(d / "라.srt")]]
    app.open_file()
    pump(0.3)
    wins = [w for w in toplevels() if w.title() == "자막 자동 생성"]
    eq(len(wins), 1, "설정 창은 하나")
    wins[0].destroy()
    asked = []
    app._ask_auto_transcribe = lambda p, **k: asked.append((p, k))
    app._open_paths(wavs)
    app._open_paths(wavs[2:])   # 자막 없는 게 하나뿐이면 평소처럼
    del app._ask_auto_transcribe
    eq(asked, [(wavs[0], {"batch": wavs[:3], "skipped": 1}), (wavs[2], {})])

    app._auto_transcribe(wavs[0], with_diarize=True, hf_token="x", batch=wavs[:3])
    wait_until(lambda: ctx.msgs, 10, "마무리 안내")
    eq([n for t, n in jobs if t == "transcribe"], ["가", "나", "다"], "하나가 실패해도 다음 파일로")
    expect("3개 중 2개" in ctx.msgs[0][2] and "나.wav" in ctx.msgs[0][2], ctx.msgs)
    eq([(s["speaker"], s["text"]) for s in parse_srt(d / "다.srt")], [("화자 1", "다 안녕하세요"), ("화자 2", "반갑습니다")])
    eq(read_srt_meta(d / "다.srt").get("auto_lines"), [0, 1], "자동 표시도 저장")
    expect(not (d / "나.srt").exists() and (d / "라.srt").read_bytes() == old, "실패·기존 자막은 안 건드림")
    eq((app.save_path, app.media_path, app._unsaved), (str(d / "가.srt"), wavs[0], False), "첫 결과를 엶")
    eq(app._save_auto_srt(wavs[3], [], None), str(d / "라 (2).srt"), "그 사이 생긴 자막도 안 덮음")

    # 저장 안 한 작업이 있으면 그대로 두고, 중단하면 끝난 것까지만 남김
    app.subtitles[0]["text"], app._unsaved = "고치는 중", True
    app._finish_batch(1, [(wavs[2], str(d / "다.srt"))], [])
    eq((app.save_path, app.subtitles[0]["text"]), (str(d / "가.srt"), "고치는 중"))
    app._unsaved = False
    jobs.clear()
    more = [str(write_wav(d / f"{n}.wav", seconds=3)) for n in ("마", "바", "사")]

    def stop_at_second(job, on_event=None, cancelled=None):
        if len(jobs) == 1:
            jobs.append("대기")
            while not cancelled():
                import time
                time.sleep(0.02)
        return fake(job)
    app._run_ai_job = stop_at_second
    app._auto_transcribe(more[0], batch=more)
    wait_until(lambda: "대기" in jobs, 10, "두 번째 파일")
    pump(0.2)

    def walk(w):
        for c in w.winfo_children():
            yield c
            yield from walk(c)
    texts = [w.cget("text") for w in walk(app) if w.winfo_class() == "Label"]
    expect("자막 자동 생성 중 (2/3)" in texts and "바.wav" in texts, texts)
    stop = next(w for w in walk(app) if type(w).__name__ == "FlatButton" and w.itemcget("label", "text") == "중단")
    stop.event_generate("<ButtonRelease-1>", x=3, y=3)
    pump(0.4)
    eq([(d / f"{n}.srt").exists() for n in ("마", "바", "사")], [True, False, False])


@test
def toolbar_layout(app):
    steps(toolbar_button_asks_before_replacing_and_opens_options, slide_opens_and_closes_sections_smoothly, opened_section_scrolls_into_view, narrow_window_hides_shortcut_buttons_and_restores_them)
