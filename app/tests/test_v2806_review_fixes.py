"""전체 검토(2026-12-22)에서 확인한 다섯 가지 보완."""
from __future__ import annotations
import os
import pytest
import novel_translator.textio as textio
from novel_translator.name_rename import apply_counted, renames_between
from novel_translator.providers.base import ProviderError, ErrorKind, TranslationCancelled
from novel_translator.validation import has_unsourced_omission_note
from test_alpha16 import _engine_worker
from test_refusal_recovery import ScriptedProvider
from test_v258_folder_terms_speech import (  # noqa: F401 (fixtures)
    ui, qt_app, sandbox, world, book, _new_window, _open_folder, _run, _log, _jobs)


# 1. 이름 바꾸기
def test_swapped_and_chained_names_are_renamed_once():
    r = renames_between({'甲': '임우', '乙': '소청'}, {'甲': '소청', '乙': '임우'})
    assert apply_counted('임우가 소청을 보았다. 소청은 임우를 보았다.', r)[:2] == ('소청이 임우를 보았다. 임우는 소청을 보았다.', 4)
    r = renames_between({'甲': '임우', '乙': '소청'}, {'甲': '소청', '乙': '한설'})
    assert apply_counted('임우가 소청에게 말했다.', r)[0] == '소청이 한설에게 말했다.'


def test_rename_backs_up_the_old_result_and_ordinary_saves_do_not(tmp_path):
    text = '\n\n'.join(['林雨は苏晴を見た。静かな夜だった。', '苏晴は林雨に話した。静かな朝だった。'])
    rule = lambda p, s, b: '임우가 소청을 보았다. 고요한 밤이었다.' if b.startswith('林雨') else '소청이 임우에게 말했다. 고요한 아침이었다.'
    out = tmp_path / 'out'
    def run(terms):
        g = ScriptedProvider(rule); w, _, _ = _engine_worker(tmp_path, text, g); w.terms = terms; w.run(); return len(g.requests)
    run({'林雨': '임우', '苏晴': '소청'}); run({'林雨': '임우', '苏晴': '소청'})
    assert not list(out.glob('*.bak'))
    before = (out / 'novel.ko.txt').read_bytes()
    assert run({'林雨': '소청', '苏晴': '임우'}) == 0
    assert '소청이 임우를 보았다' in (out / 'novel.ko.txt').read_text(encoding='utf-8-sig')
    baks = list(out.glob('novel.ko.txt.before_*.bak'))
    assert len(baks) == 1 and baks[0].read_bytes() == before


# 2. 폴더 [처음부터 다시] + 자동 재개
def _books(world, n):
    d = world.root / 'books'; d.mkdir()
    for i, names in enumerate((['林雨', '苏晴'], ['赵敏', '陈屿'], ['周芸', '韩冬'])[:n], 1):
        (d / f'{i}.txt').write_text(book(names, 'ABC'[i - 1]), encoding='utf-8')
    return d


def test_restart_run_still_restarts_later_files_after_an_auto_resume(qt_app, world, monkeypatch):
    d = _books(world, 3); w = _new_window(world, monkeypatch)
    try:
        _open_folder(w, d); assert _run(qt_app, w) == 'done'
        real = world.translate; state = {'fail': True, 'ok': 0}
        def tr(req, key):
            if world.current == '1.txt' and state['fail'] and state['ok'] >= 1:
                raise ProviderError(ErrorKind.QUOTA, 'daily quota', 429, 0.01)
            state['ok'] += 1; return real(req, key)
        world.translate = tr
        pause = w._handle_unattended_pause
        monkeypatch.setattr(w, '_handle_unattended_pause', lambda k: (state.update(fail=False), pause(k)))
        assert _run(qt_app, w, force=True) == 'done'
        assert not state['fail']
        assert [len(world.requests_for(f'{i}.txt', 2)) for i in (1, 2, 3)] == [72, 72, 72]   # 1: 끝난 청크는 다시 안 함
        assert not world.asked
    finally:
        w.close()


# 3. 용어 추출 · 말투표의 일시 오류
@pytest.mark.parametrize('purpose', ['json', 'analysis'])
@pytest.mark.parametrize('kind', [ErrorKind.TRANSIENT, ErrorKind.RATE_LIMIT])
def test_analysis_asks_again_after_a_temporary_error(qt_app, world, monkeypatch, kind, purpose):
    monkeypatch.setattr(ui, 'ANALYSIS_RETRY_WAITS', (0, 0))
    d = _books(world, 1); w = _new_window(world, monkeypatch); real = world.analysis; n = {'n': 0}
    def an(req):
        if req.purpose == purpose:
            n['n'] += 1
            if n['n'] == 1: raise ProviderError(kind, 'overloaded', 503)
        return real(req)
    world.analysis = an
    try:
        _open_folder(w, d); assert _run(qt_app, w) == 'done'
        assert _jobs(world, d / '1.txt')[-1] == {'林雨': '린위', '苏晴': '쑤칭'}
        assert world.speech_calls and '다시 요청' in _log(w)
    finally:
        w.close()


def test_analysis_retry_limits(monkeypatch):
    monkeypatch.setattr(ui, 'ANALYSIS_RETRY_WAITS', (0, 0))
    class P:
        def __init__(self, name, err): self.name = name; self.err = err; self.n = 0
        def translate(self, r, k): self.n += 1; raise self.err
    def calls(name, kind, msg, last=True):
        p = P(name, ProviderError(kind, msg))
        with pytest.raises(ProviderError): ui._call_analysis(p, None, '', lambda: False, last=last, notify=lambda t: None)
        return p.n
    assert calls('gemini', ErrorKind.TRANSIENT, 'x') == 3
    assert calls('gemini', ErrorKind.TRANSIENT, 'x', last=False) == 1      # 다음 엔진이 바로 맡음
    assert calls('gemini', ErrorKind.QUOTA, 'x') == calls('gemini', ErrorKind.AUTH, 'x') == 1
    assert calls('local', ErrorKind.TRANSIENT, '로컬 LLM 서버에 연결할 수 없습니다.') == 1
    monkeypatch.setattr(ui, 'ANALYSIS_RETRY_WAITS', (30,)); stop = []
    with pytest.raises(TranslationCancelled):
        ui._call_analysis(P('gemini', ProviderError(ErrorKind.TRANSIENT, 'x')), None, '', lambda: bool(stop), last=True, notify=stop.append)


# 4. 원문에 있는 삭제·편집 알림
@pytest.mark.parametrize('src,ko', [
    ('【データは削除されました】', '【데이터가 삭제되었습니다】'), ('「データが削除されました」', '[데이터가 삭제되었습니다]'),
    ('[Message deleted]', '[메시지 삭제됨]'), ('【该账号已注销】', '【해당 계정은 삭제되었습니다】'),
    ('【内容已屏蔽】', '【내용이 검열되었습니다】'), ('[Edited: 3:15 PM]', '[편집됨: 오후 3:15]')])
def test_the_sources_own_notice_is_a_translation(src, ko):
    assert not has_unsourced_omission_note('<P000001>\n' + src, '<P000001>\n' + ko)


@pytest.mark.parametrize('src,ko', [
    ('She removed her coat and kissed him.', '그녀는 코트를 벗었다. (이하 생략)'),
    ('【データは削除されました】彼女は彼を抱いた。', '【데이터가 삭제되었습니다】 (성적인 묘사 생략)'),
    ('彼は彼女のデータを削除した。', '그는 그녀의 자료를 지웠다. [삭제됨]'),
    ('他抱住了她。', '[검열됨]')])
def test_an_omission_the_model_slipped_in_is_still_caught(src, ko):
    assert has_unsourced_omission_note('<P000001>\n' + src, '<P000001>\n' + ko)


# 5. 잠깐 잠긴 결과 파일
def test_a_briefly_locked_result_is_saved(tmp_path, monkeypatch):
    import hashlib
    monkeypatch.setattr(textio, 'LOCKED_WAITS', (0, 0))
    install = 'rename' if os.name == 'nt' else 'link'
    p = tmp_path / 'a.ko.txt'
    for name, text in ((install, '하나'), ('replace', '둘')):
        real = getattr(os, name); left = [2]
        def flaky(a, b, _r=real, _l=left):
            if _l[0]: _l[0] -= 1; raise PermissionError(13, 'locked')
            return _r(a, b)
        monkeypatch.setattr(os, name, flaky)
        textio.atomic_write_owned_text(p, text, hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None)
        assert p.read_text(encoding='utf-8-sig') == text
    before = p.read_bytes(); monkeypatch.setattr(os, 'replace', lambda a, b: (_ for _ in ()).throw(PermissionError(13, 'locked')))
    with pytest.raises(PermissionError): textio.atomic_write_owned_text(p, '셋', hashlib.sha256(before).hexdigest())
    assert p.read_bytes() == before and not list(tmp_path.glob('.nt-result-*'))
    with pytest.raises(FileExistsError): textio.atomic_write_owned_text(p, '넷', None)


# 6. 이름 앞뒤에 문장의 말이 붙은 조각 (번체·간체)
@pytest.mark.parametrize('simplified', [False, True])
def test_a_name_with_a_word_glued_to_it_is_no_term(simplified):
    from novel_translator.term_checks import filter_terms
    from novel_translator.zh_variants import to_simplified
    conv = to_simplified if simplified else (lambda t: t)
    text = conv('沙彩笑了。沙央來了。' * 150 + '他對沙彩說。大家為沙彩高興。看著沙央，跟沙央走。沙央點頭。沙央低聲道。' * 8
                + '向南天來了。南天笑了。和珅來了。沙彩雲笑了。' * 30)
    names = {'沙彩': '사채', '沙央': '사앙', '向南天': '향남천', '南天': '남천', '和珅': '화신', '沙彩雲': '사채운'}
    glued = {'對沙': '사채', '為沙彩': '사채', '對沙彩說': '사채', '著沙央': '사앙', '看著沙央': '사앙', '跟沙央': '사앙',
             '沙央點頭': '사앙', '沙央低聲': '사앙', '沙央點': '사앙'}
    names = {conv(k): v for k, v in names.items()}; glued = {conv(k): v for k, v in glued.items()}
    kept, dropped, _ = filter_terms({**names, **glued}, text, 'zh', {}, {})
    assert kept == names and set(dropped) == set(glued)
    # 이미 용어집에 있던 이름도 기준이 되고, 이미 있던(직접 넣은) 항목은 지우지 않는다.
    k = conv('跟沙央'); v = '사앙'
    assert filter_terms({k: v}, text, 'zh', {}, names)[0] == {}
    assert filter_terms({k: v}, text, 'zh', {}, {**names, k: v})[0] == {k: v}
    # 한글이 다르면 다른 인물일 수 있으므로 둔다.
    other = conv('跟沙央'); assert other in filter_terms({**names, other: '근사앙'}, text, 'zh', {}, {})[0]
