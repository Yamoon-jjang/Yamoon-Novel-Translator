"""v2.9.0.2: 태그 줄, 겹친 따옴표 · 깨진 기호, 초안이 섞인 답, 미완료 목록에는 손볼 곳만."""
import re
from pathlib import Path
import pytest
from novel_translator import book_digest as bd
from novel_translator import validation as v
from novel_translator.book_overview import summary_block, strip_summary, is_info_line
from novel_translator.providers.base import TranslationResponse
from test_refusal_recovery import make_worker, ScriptedProvider


# ---------------------------------------------------------------- 원문 판별
def test_broken_marks_do_not_make_two_copies_of_a_line_different():
    a = '＆quot；你终于来了。＆quot；他笑着说，＆quot；我等你很久了。＆quot；'
    assert v._same_source_text(a, a.replace('＆quot；', '＂'))
    assert not v._same_source_text(a, '＂我们走吧。＂她哭着喊，＂再也不回来了。＂')


def test_nested_quotes_are_dialogue_and_real_narration_still_counts():
    n = v.source_narration
    assert n('“现在“驻颜丹”在你手里，你打算怎么处置它呢？快点告诉我吧。”', 'zh') == 0
    assert n('「彼は「はい」と言った。それだけだよ、本当に何もなかったんだ」', 'ja') == 0
    assert n('“现在“驻颜丹”在你手里。”他笑着说完转身走进了屋里再也没有回头看她一眼。', 'zh') >= 20
    # a missing closing mark: judged exactly as before
    assert n('“现在你走吧。他笑着说完转身走进了屋里“好”再也没有回头看她一眼就走了。', 'zh') == 13


# ---------------------------------------------------------------- 초안 · 혼잣말
SRC = '“你要去哪里啊？”她站在门口轻声问道，手里还拿着那把旧伞。'
A = '"어디 가려고?" 그녀가 문 앞에 서서 나직이 물었다. 손에는 낡은 우산이 들려 있었다.'
B = '"어디 가려는 거니?" 그녀가 문 앞에 서서 나직이 물었다. 손에는 그 낡은 우산이 들려 있었다.'


@pytest.mark.parametrize('out', [
    A + ' (P006421은 어머니의 대사이며, P006422는 대답입니다.) -> (수정) ' + B,
    A + ' (어머니의 대사이므로 말투를 다듬습니다.) ' + B,
    A + ' ' + B,
    A + '\n수정본: ' + B,
    A + ' (어머니의 대사이므로 말투를 부드럽게 수정했습니다.)'])
def test_a_draft_or_a_remark_is_found_whatever_its_shape(out):
    assert v.draft_left_in(SRC, out, 6421)


@pytest.mark.parametrize('src,out', [
    (SRC, A),
    ('“走吧。”（其实他早就知道了。）', '"가자." (사실 그는 진작 알고 있었다. 말투만 그랬을 뿐 수정할 생각은 없었다.)'),
    ('不要走，求求你不要走！不要走，求求你不要走！', '가지 마, 제발 부탁이니 가지 마! 가지 마, 제발 부탁이니 가지 마! 가지 마, 제발 부탁이니!'),
    ('他想起父亲说过的话，又想起母亲说过的话，心里很难过。', '그는 아버지가 했던 말을 떠올렸고, 또 어머니가 했던 말을 떠올리며 마음이 몹시 아팠다.'),
    ('啊啊啊啊啊啊！', '아' * 60),
    ('第三章 归来', '제3장 귀환')])
def test_ordinary_translations_are_left_alone(src, out):
    assert v.draft_left_in(src, out, 1) == ''


def test_the_job_asks_only_that_paragraph_again_once(tmp_path):
    text = '\n\n'.join(f'彼女は戸口に立って、古い傘を手にしたまま静かに{w}を見つめていた。' for w in ('空', '海', '山', '川', '森', '町'))
    good = {w: f'그녀는 문가에 서서 낡은 우산을 손에 든 채 조용히 {w} 쪽을 바라보고 있었다.' for w in ('하늘', '바다', '산', '강', '숲', '마을')}
    names = dict(zip('空海山川森町', good))

    class Engine:
        name = 'gemini'

        def __init__(self): self.asked = []

        def translate(self, request, api_key):
            ids = re.findall(r'(?m)^<P(\d{6})>\s*\n([^\n]+)', request.user_prompt)
            ids = [(i, b) for i, b in ids if '静かに' in b]
            self.asked.append([i for i, _ in ids]); out = []
            for i, b in ids:
                ko = good[names[re.search(r'静かに(.)を', b).group(1)]]
                if '山' in b and len(ids) > 1:
                    ko = ko + ' (앞 문장을 다듬었습니다.) ' + ko.replace('조용히', '말없이')
                out.append(f'<P{i}>\n{ko}')
            return TranslationResponse('\n\n'.join(out), 'STOP', {})

        def __getattr__(self, name): return getattr(ScriptedProvider(), name)
    eng = Engine()
    w, _, events = make_worker(tmp_path, text, eng, chunk_limits=(2000, 100, 4000))
    done = []; w.finished_ok.connect(done.append); w.run()
    out = Path(done[0].split('\n')[0]).read_text(encoding='utf-8-sig')
    assert '다듬었습니다' not in out and out.count('산 쪽을') == 1, (out, events)
    assert [len(x) for x in eng.asked] == [6, 1] and w.leftover_count == 0


# ---------------------------------------------------------------- 미완료 목록
def test_only_what_a_person_must_look_at_is_listed():
    small = v.small_residue
    assert small('', '', ('한자·가나 잔존',), ['钳'], [])
    assert small('', '', ('영문 조각',), [], ['ber'])
    assert not small('', '', ('한자·가나 잔존',), list('他笑着说'), [])
    for issue in ('문단 누락', '원문 잔존', '모델 설명 혼입', '명시적 작가 주석 누락'):
        assert not small('', '', (issue,), [], [])


def _one_left(tmp, state):
    text = '\n\n'.join(f'彼は{i}番目の鉄を静かに見ていた。長い夜だった。' for i in range(1, 7))

    class Engine:
        name = 'gemini'

        def translate(self, request, api_key):
            ids = [i for i, b in re.findall(r'(?m)^<P(\d{6})>\s*\n([^\n]+)', request.user_prompt) if '番目' in b or '철' in b]
            body = lambda i: f'그는 {int(i)}번째 {"철钳처럼" if int(i) == 3 else "철을"} 조용히 바라보고 있었다. 긴 밤이었다.'
            return TranslationResponse('\n\n'.join(f'<P{i}>\n{body(i)}' for i in ids), 'STOP', {})

        def __getattr__(self, name): return getattr(ScriptedProvider(), name)
    w, _, events = make_worker(tmp, text, Engine(), chunk_limits=(2000, 100, 4000))
    w.retry_state = state
    done = []; w.finished_ok.connect(done.append); w.run()
    return w, done[0], events


def test_a_single_character_is_retried_first_and_then_not_listed(tmp_path):
    (tmp_path / 'a').mkdir(); (tmp_path / 'b').mkdir()
    w, _, _ = _one_left(tmp_path / 'a', (0, None, 2))            # a retry follows: counted in full
    assert w.leftover_count == 1 and w.retry_left == 1
    w, msg, events = _one_left(tmp_path / 'b', (2, 1, 2))        # no retry left: the list stays empty
    assert w.retry_left == 1 and w.leftover_count == 0 and w.leftover_report == ''
    assert '정비 미해결' not in msg and '모든 청크 번역 완료' in msg
    assert any('미완료 목록에 넣지 않음' in e for e in events)


def test_same_places_needs_every_paragraph_to_match_its_own():
    old = {1: '그는 문을 열고 밖으로 나갔다.', 2: '비가 세차게 내리고 있었다.', 3: '그녀는 우산을 들고 서 있었다.'}
    alone = {1: '그가 문을 열고 바깥으로 나갔다.', 2: '비가 거세게 내리고 있었다.', 3: '그녀가 우산을 든 채 서 있었다.'}
    assert v.same_places(old, alone, [1, 2, 3])
    shifted = {1: old[2], 2: old[3], 3: old[1]}
    assert not v.same_places(shifted, alone, [1, 2, 3])
    assert not v.same_places({**old, 2: old[1]}, alone, [1, 2, 3])


# ---------------------------------------------------------------- 태그
def test_tags_keep_list_names_and_never_tell_the_ending():
    assert bd.parse_tags('#선협 #하렘물 #네토리 #해피엔딩 #무사귀환 #HE #복수') == ['선협', '하렘', 'NTL', '복수', '성인']
    assert bd.parse_tags('태그: 모험, 생존, 좀비, SF') == ['모험', '생존', '좀비', 'SF']
    assert bd.parse_tags('#현대 #모자 #근친 #군대 #금단 #성인') == ['현대', '모자', '근친', '군대', '금단', '성인']
    assert bd.parse_tags('#현대 #로맨스 #새드엔딩 #주인공사망') == ['현대', '로맨스']
    for bad in ('', '죄송하지만 도와드릴 수 없습니다.', "I can't help with that.", '이 소설은 선협 소설입니다.\n재미있습니다.'):
        assert bd.parse_tags(bad) == []
    many = bd.parse_tags(' '.join('#' + t for t in list(bd._TAG_GROUP)[:30]))
    assert len(many) == bd.TAG_MAX
    assert not [t for t in bd._TAG_GROUP if bd._ENDING_TAG.search(t) or bd._MINOR_TAG.search(t)]


def test_a_theme_in_the_middle_is_sent_and_the_ending_is_not():
    body = []
    for n in range(1, 101):
        body += [f'第{n}章 山路{n}', '他沿着山路慢慢往前走，风吹过树林，天色渐渐暗了下来。' * 12]
        if 48 <= n <= 52:
            body.append('她被催眠了，催眠的声音在耳边回响。')
    body += ['第101章 大结局', '最后他死了，催眠也结束了。秘密结局。']
    p = bd.tag_plan('内容标签：仙侠 HE\n' + '\n'.join(body), 'zh')
    assert '仙侠' in p['own'] and '최면' in p['counts'] and '催眠' in p['places'] and '催眠' not in p['samples']
    assert '秘密结局' not in p['samples'] + p['places']
    for size in (4096, 8192):
        system, user = bd.fit_tags(p, '개요 ' * 300, '줄거리 ' * 300, lambda t: len(t) // 2, size)
        assert (len(system) + len(user)) // 2 + bd.TAG_ANSWER_TOKENS + 512 <= size
    assert bd.tag_plan('短い話。', 'ja')['samples'] == '短い話。'


def test_the_tag_line_is_the_first_line_of_the_box_and_not_part_of_the_book():
    box = summary_block('개요다.', '원문 정보 · 총 1자', source_name='a.txt', tags='#현대 #모험')
    assert box.startswith('[작품 소개]\n태그 · #현대 #모험\n\n개요다.')
    assert strip_summary(box + '\n\n제1장') == '제1장' and is_info_line('태그 · #현대 #모험')
    assert summary_block('개요다.') == summary_block('개요다.', tags='') and '태그' not in summary_block('개요다.')


JA = '\n\n'.join(f'第{n}章 はじまり{n}\n\n彼は静かに窓の外を見ていた。雨が降り続いている。番号{n}の話。' for n in range(1, 31))


def _job(tmp, monkeypatch, answer, engines=True):
    from novel_translator.ui import main_window as mw

    class Analysis:
        name, num_ctx, calls = 'local', 14336, []

        def translate(self, request, api_key):
            self.calls.append(request)
            if isinstance(answer, Exception): raise answer
            return TranslationResponse(answer, 'STOP', {})
    a = Analysis(); a.calls = []
    monkeypatch.setattr(mw, '_make_provider', lambda *x, **k: a)
    tmp.mkdir(); p = ScriptedProvider()
    w, _, events = make_worker(tmp, JA, p, chunk_limits=(200, 20, 400))
    w.book_overview = '비 오는 날의 소설이다.'
    w.digest_engines = [('local', 'local', 'm', 'http://x', {})] if engines else []
    done = []; w.finished_ok.connect(done.append); w.run()
    return p, a, done[0], Path(done[0].split('\n')[0]).read_text(encoding='utf-8-sig').replace('\r\n', '\n'), w, events


def test_a_short_book_gets_tags_and_translation_requests_do_not_change(tmp_path, monkeypatch):
    p0, a0, _, plain, _, _ = _job(tmp_path / 'a', monkeypatch, '', engines=False)
    p1, a1, msg, text, w, events = _job(tmp_path / 'b', monkeypatch, '#현대 #일상 #잔잔 #해피엔딩')
    assert [(r.system_prompt, r.user_prompt) for r in p0.requests] == [(r.system_prompt, r.user_prompt) for r in p1.requests]
    assert not a0.calls and len(a1.calls) == 1
    assert text.startswith('[작품 소개]\n태그 · #현대 #일상 #잔잔\n\n비 오는 날의 소설이다.') and '태그: #현대 #일상 #잔잔' in msg
    assert strip_summary(text) == strip_summary(plain) and '태그 ·' not in plain
    assert w._make_tags() and len(a1.calls) == 1                 # kept: not asked again


@pytest.mark.parametrize('answer', ['죄송합니다. 도와드릴 수 없습니다.', RuntimeError('down')])
def test_no_tags_never_stops_the_job(tmp_path, monkeypatch, answer):
    _, a, msg, text, _, events = _job(tmp_path / 'a', monkeypatch, answer)
    assert text.startswith('[작품 소개]\n비 오는 날의') and '모든 청크 번역 완료' in msg
    assert any('태그를 만들지 못함' in e for e in events)
