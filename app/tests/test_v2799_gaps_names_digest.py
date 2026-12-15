"""v2.7.9.9: 장 제목 앞뒤 간격(위 빈 줄 2 · 아래 1) · 간략 요약은 자동 재시도가 끝난 뒤에."""
import re
from types import SimpleNamespace

from novel_translator.chunking import split_paragraphs
from novel_translator.front_matter import front_labels, chapter_gaps


def _render(text):
    paras = split_paragraphs(text)
    g = chapter_gaps(paras, front_labels(paras))
    return ''.join(p.prefix_before + p.text + g.get(p.pid, p.separator_after) for p in paras)


def test_heading_gaps_whatever_the_source_had():
    for sep in ('\n', '\n\n', '\n\n\n\n'):
        src = ('第一章 归来' + sep + '他走了。\n她哭了。' + sep + '第二章 重逢' + sep + '他回来了。\n')
        out = _render(src)
        assert '她哭了。\n\n\n第二章 重逢\n\n他回来了。' in out, repr(out)
        assert re.sub(r'\s', '', out) == re.sub(r'\s', '', src)


def test_two_line_series_heading_keeps_its_inner_gap():
    body = ''.join(f'【古代修真】0{i}\n\n0{i}｜第{i}回\n\n正文第{i}段。\n他说话了。\n\n' for i in range(1, 5))
    out = _render('作者的話。\n\n' + body)
    assert '他说话了。\n\n\n【古代修真】02\n\n02｜第2回\n\n正文第2段。' in out


def test_no_headings_no_change():
    src = '他走了。\n\n她哭了。\n\n\n他回来了。\n'
    assert _render(src) == src


def _worker(state):
    from novel_translator.ui.worker import TranslationWorker
    return SimpleNamespace(retry_state=state, _retry_follows=lambda n: TranslationWorker._retry_follows(SimpleNamespace(retry_state=state), n))


def test_retry_follows_same_rule_as_window():
    assert _worker((0, None, 2))._retry_follows(11)          # main run, something left: retry follows
    assert _worker((1, 11, 2))._retry_follows(2)            # round 1, fewer left: retry follows
    assert not _worker((2, 2, 2))._retry_follows(2)         # last round: digest now
    assert not _worker((1, 2, 2))._retry_follows(2)         # not fewer than before: window stops
    assert not _worker((0, None, 2))._retry_follows(0)      # nothing left
    assert not _worker(None)._retry_follows(5)              # no automatic retry known
