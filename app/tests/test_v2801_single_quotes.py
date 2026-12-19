"""v2.8.0.1: English books that write dialogue (and thoughts) in single quotation marks.

The dropped-narration check counted every letter of a ‘…’ paragraph as narration, so a
paragraph of pure dialogue translated as dialogue was taken for one whose narration was
lost, and the chunk was asked again (6 needless requests in 22 chunks of Casino Royale).
"""
from novel_translator.validation import (source_narration, narration_dropped, structure_issues,
                                         _without_quotes)
from novel_translator.speech_levels import rank_names


def _tag(paras):
    return '\n'.join(f'<P{i:06d}>\n{p}' for i, p in enumerate(paras, 1))


# Paragraphs of the kind the log flagged (pure dialogue with apostrophes and nested quotes)
PURE = [
    "‘Sorry, sir.’",
    "‘One of the Double Os – I guess 007. He’s tough and M. thinks there may be trouble with "
    "those gunmen of Le Chiffre’s. He must be pretty good with the cards or he wouldn’t have sat "
    "in the Casino for two months.’",
    "‘It’s very kind of you, sir, I’d like to do it. But I can’t promise to win. The odds at "
    "baccarat are the best after ‘trente-et-quarante’ – evens except for the tiny ‘cagnotte’ – "
    "but I might get a bad run against me and get cleaned out.’",
    "‘Well, we’ll see. Try and bring it off. We’re going to look pretty foolish if you don’t. "
    "And watch out. Le Chiffre is a good man. Well, best of luck.’",
    "'There are disused chimneys behind these fires. The wires run up to behind the Muntzes' "
    "electric fire where there is an amplifier, and they listen in turn all day and night.'",
]


def test_pure_single_quote_dialogue_has_no_narration():
    for p in PURE:
        assert source_narration(p, 'en') == 0, p
        assert not narration_dropped(p, '“죄송합니다.”', 'en')


def test_apostrophes_and_possessives_do_not_close_the_speech():
    p = "‘This is the boys’ money and I mean to keep it, and nothin’ doing,’ said Bond quietly to the man beside him."
    assert _without_quotes(p).strip().startswith('said Bond quietly')


def test_narration_beside_single_quote_dialogue_is_still_checked():
    p = "‘Thank you, sir,’ said Bond and went to the door, closing it quietly behind him as M. returned to his papers."
    assert source_narration(p, 'en') >= 40
    assert narration_dropped(p, '“감사합니다.”', 'en')                   # narration left out: still found
    assert not narration_dropped(p, '“감사합니다.” 본드는 문으로 가서 조용히 닫았다.', 'en')


def test_thoughts_in_single_quotes():
    # Inner speech is quoted like dialogue; narration after it still counts.
    thought = "‘Odd,’ Bond thought, and he lit another cigarette and looked out over the dark harbour for a long while."
    assert source_narration(thought, 'en') >= 40
    assert narration_dropped(thought, '‘이상하군.’', 'en')
    assert not narration_dropped(thought, '‘이상하군.’ 본드는 생각하며 담배에 다시 불을 붙이고 어두운 항구를 오래 바라보았다.', 'en')
    # A thought alone: nothing to drop, whether the Korean keeps the marks or not.
    assert not narration_dropped("‘I must not lose this one, not tonight, not with everything that rides on it.’",
                                 '이번 판은 절대 지면 안 된다.', 'en')


def test_nested_double_quote_right_after_opening_mark():
    p = "‘ “Merde”, but you were lucky,’ he said when Bond had finished telling the whole story of the bomb."
    assert _without_quotes(p).strip().startswith('he said')


def test_chunk_of_pure_dialogue_is_not_flagged():
    src = _tag(PURE)
    out = _tag(['“죄송합니다.”', '“더블 오 중 하나 – 007이겠지.”', '“친절하시군요.”', '“두고 보지.”', '“굴뚝이 있습니다.”'])
    found = structure_issues(src, out, 'en')
    assert found == {'drift': [], 'names': [], 'dropped': [], 'mixed': []}


def test_chinese_and_japanese_unchanged():
    zh = '「你來了。」他笑著說，轉身走進了屋裡，再也沒有回頭看她一眼。'
    ja = '「行こう」と彼は言って、静かに部屋を出ていった。'
    assert source_narration(zh, 'zh') == len('他笑著說轉身走進了屋裡再也沒有回頭看她一眼')
    assert source_narration(ja, 'ja') == len('と彼は言って静かに部屋を出ていった')
    assert source_narration('“他‘說’了。”她答道。', 'zh') == 3      # nested ‘…’ inside “…”
    assert source_narration('〝行こう〟と彼は言った。', 'ja') == len('と彼は言った')


def test_places_are_not_speech_characters():
    text = '\n'.join([
        "‘I flew in from London this morning,’ said Bond.",
        "‘And Mathis is in Paris?’ asked Vesper.",
        "‘He went to London,’ said Mathis. ‘Then to Paris.’",
        "Vesper smiled. ‘London is cold,’ she said.",
        "Bond looked at Mathis. ‘Back to London then.’",
        "‘Paris,’ said Vesper, ‘from Paris to Royale.’",
    ])
    names = {'Bond': '본드', 'Mathis': '마티스', 'Vesper': '베스퍼', 'London': '런던', 'Paris': '파리'}
    roster = rank_names(text, names, limit=10)
    assert set(roster) == {'Bond', 'Mathis', 'Vesper'}
    # CJK entries are left as they were
    assert rank_names('「北京很冷。」林雨說。\n「去北京吧。」林雨說。', {'北京': '베이징', '林雨': '임우'}) == {'林雨': '임우', '北京': '베이징'}


def test_local_server_wait(monkeypatch):
    from novel_translator.ui import main_window as mw
    from novel_translator.providers.base import ProviderError, ErrorKind

    class T:
        def __init__(self, engines):
            self.engines = engines; self.stages = []; self.logs = []; self.cancel = False
            self.stage = type('S', (), {'emit': lambda s, x: self.stages.append(x)})()
            self.attempt_failed = type('S', (), {'emit': lambda s, x: self.logs.append(x)})()
        def _cancelled(self):
            return self.cancel

    calls = {'n': 0}

    class P:
        def list_models(self, timeout=4):
            calls['n'] += 1
            if calls['n'] < 3:
                raise ProviderError(ErrorKind.TRANSIENT, '로컬 LLM 서버에 연결할 수 없습니다.')
            return ['gemma']

    monkeypatch.setattr(mw, '_make_provider', lambda *a, **k: P())
    monkeypatch.setattr(mw, 'LOCAL_WAIT_STEP', 0)
    mw._LOCAL_GAVE_UP.clear()
    t = T([('local', 'local', 'gemma', 'http://127.0.0.1:11434/v1/chat/completions', {})])
    assert mw._wait_local_server(t) is True and calls['n'] == 3 and len(t.stages) == 2
    # an API engine is never waited for
    calls['n'] = 0
    assert mw._wait_local_server(T([('gemini', 'k', 'm', '', None)])) is True and calls['n'] == 0
    # Stop works at once
    t = T([('local', 'local', 'gemma', 'http://x', {})]); t.cancel = True
    assert mw._wait_local_server(t) is None


def test_possessive_after_a_number_does_not_close_the_speech():
    """v2.8.0.2: 007’s / 1953’s inside a speech was read as its closing mark."""
    for p in ("‘It was 007’s idea, and nobody in the Section had the courage to argue with him about it at the time.’",
              "'It was 007's idea, and nobody in the Section had the courage to argue with him about it at the time.'",
              "‘We still drink 1953’s champagne here, whenever somebody from the Service pays the bill for us.’"):
        assert source_narration(p, 'en') == 0, p
        assert not narration_dropped(p, '“그건 그의 생각이었소.”', 'en')
    # a speech that ends with a number still closes, and lost narration is still found
    q = "‘Ask for 007,’ said M., and he turned his chair to the window and looked out over the park for a long time."
    r = "‘That is 007’s file. Read it to 1953’ said M., and he turned his chair to the window and looked over the park."
    for p in (q, r):
        assert narration_dropped(p, '“007을 찾게.”', 'en'), p
