"""v2.7.9.8: 장 제목 판별 보강 (반복 회차 · 클린리더 목차 형태) · 실시간 결과 창 줄 간격 ·
완료 안내 창의 간략 요약 결과 · 완료 뒤 결과 창 갱신."""
import json, shutil, time
from unittest.mock import patch
import pytest

from novel_translator.chapter_series import detect, line_shape, end_marker, read_number
from novel_translator.front_matter import is_heading, heading_set, front_labels, apply, is_marked_line
from novel_translator.chunking import Paragraph


# 클린리더 tests/check_toc_lines.py 의 SERIES · NOW_NOT 줄 (같은 결과가 나와야 함)
SERIES = []
for arc, cnt in (('古代', 16), ('現代', 15)):
    for k in range(1, cnt + 1):
        SERIES += ['【%s】%02d' % (arc, k), '', '%02d｜제목%d' % (k, k), '', '【叮——系統提示。】', '', '【當前進度：%d%%】' % (k * 10), '',
                   '본문이 이어진다.', '', '「三」', '']
SERIES += ['- 12 -', '', '1. 사과', '2. 배', '3. 감', '']
SERIES_WANT = {'【古代】%02d' % k for k in range(1, 17)} | {'【現代】%02d' % k for k in range(1, 16)} | \
    {'%02d｜제목%d' % (k, k) for k in range(1, 17)}
NOW_NOT = ['第一卷今天全部發完了～～', '第三卷也完成啦！希望大家看得開心盡興。', '第二節下課的大課間鈴聲響起，高三學生紛紛湧出教室透氣。',
           '（第一卷【古代修真】・完）', '——【第二卷《權臣折腰》・完】——']


def test_series_same_as_cleanreader():
    got = {SERIES[i] for i in heading_set(SERIES)}
    assert got == SERIES_WANT
    for s in NOW_NOT:
        assert not is_heading(s), s
    assert end_marker('（第一卷【古代修真】・完）') and not end_marker('【古代修真】01')


def test_numbers_read_alike():
    assert read_number('01', 0)[0] == read_number('1', 0)[0] == read_number('０１', 0)[0] == 1
    assert read_number('十二', 0)[0] == 12 and read_number('二十三', 0)[0] == 23 and read_number('一百零三', 0)[0] == 103
    assert read_number('兩', 0)[0] == 2 and read_number('〇', 0)[0] == 0 and read_number('壹', 0)[0] == 1
    # 감싸기 기호는 정해 두지 않음: 같은 모양이면 같은 이름
    assert line_shape('【古代修真】01')[0] == line_shape('【古代修真】 2')[0]
    assert line_shape('-古代-十二') and line_shape('《外傳》3') and line_shape('［番外］3')
    assert line_shape('【當前道心碎裂度：0%】') is None and line_shape('他說了三句話。') is None


def test_book_like_yutapojie_fast_and_exact():
    arcs = [('古代修真', 28), ('古代宅鬥', 32), ('現代校園', 30), ('深宮暗潮', 32), ('現代戀綜', 30), ('民國舊夢', 29)]
    lines, want = [], set()
    for a, c in arcs:
        for k in range(1, c + 1):
            want.add(len(lines)); lines += [f'【{a}】{k:02d}', '']
            want.add(len(lines)); lines += [f'{k:02d}｜雪落他肩頭', '']
            for b in range(25):
                lines += ['【叮——位面傳送完成。】' if b == 3 else f'【當前道心碎裂度：{b}%】' if b == 5 else
                          '第二節下課的大課間鈴聲響起，高三學生紛紛湧出教室透氣。' if b == 7 else '「三」' if b == 9 else
                          '他看著她，沒有說話，只是輕輕地嘆了一口氣。', '']
        lines += [f'（第一卷【{a}】・完）', '']
    t = time.perf_counter()
    got = heading_set(lines)
    assert got == want
    assert time.perf_counter() - t < 2.0


def test_reset_subheads_and_lists_are_not_chapters():
    # 회차마다 1, 2, 3 으로 다시 세는 소제목 · 줄마다 이어진 번호 목록
    lines = []
    for k in range(1, 11):
        lines += [f'第{k}章 出發', '']
        for j in (1, 2, 3):
            lines += [f'{j}、小節', '', '正文。' * 5, '']
    lines += ['1. 甲', '2. 乙', '3. 丙', '4. 丁']
    got = {lines[i] for i in heading_set(lines)}
    assert got == {f'第{k}章 出發' for k in range(1, 11)}


def test_cleanreader_toc_forms():
    for t in ['尾聲', '後記', '后记', 'あとがき', '幕間', '間章', '1話 はじまり', '12話', '3章 再会', '【第三章】', '◆第3章 夜',
              '# Chapter 1', 'Ch. 12', 'Episode 3', 'Chapter Twenty-One', 'Interlude', 'Afterword', 'Side Story', '［番外］一眼萬年',
              # 예전부터 되던 것
              '第一章 归来', '第0041章 天下第三', '楔子', 'プロローグ', 'Chapter 3', 'Part 1', 'Book One', '12']:
        assert is_heading(t), t
    for t in ['後記得他說過', '尾聲音很輕', '3章節的內容', 'Part 2 of the plan failed.', 'Book I bought yesterday was good.',
              'Interludes are fun', 'Part of me wanted to run.', '第二天早上', '他翻到第兩卷。', '第一部電影',
              '【叮——位面傳送完成。】', '「三」', '十二', '1. 사과', '三年后', 'The party started at nine.']:
        assert not is_heading(t), t


def test_front_labels_show_original_and_refinement_keeps_it():
    texts = ['誘他破戒', '作者：某某']
    for k in range(1, 8):
        texts += [f'【古代修真】{k:02d}', f'{k:02d}｜雪落他肩頭', '正文。' * 3, '正文二。', '正文三。', '正文四。']
    paras = [Paragraph(i, t, '\n\n') for i, t in enumerate(texts)]
    labels = front_labels(paras)
    assert labels[0] == 'title' and labels[1] == 'author'
    heads = {texts[pid] for pid, v in labels.items() if v == 'heading'}
    assert '【古代修真】01' in heads and '07｜雪落他肩頭' in heads and '正文。正文。正文。' not in heads
    line = apply('heading', '【古代修真】05', '【고대수진】05')
    assert line == '【고대수진】05(【古代修真】05)'
    assert is_marked_line(line, 500) and is_marked_line(apply('heading', '05｜雪落他肩頭', '05｜눈이 그의 어깨에'), 500)
    assert not is_marked_line('그는 말했다(他說)', 500)


# ---- 화면 (③ ⑤ ⑥) -------------------------------------------------------------

from PySide6.QtWidgets import QApplication


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def w(app, tmp_path):
    from novel_translator import translation_settings as settings
    from novel_translator.ui import main_window as ui, advanced_dialog as advanced
    cfg = tmp_path / 'config'; shutil.copytree(ui.CONFIG_DIR, cfg)
    c = json.loads((cfg / 'app.json').read_text(encoding='utf-8')); c['auto_extract_terms'] = False
    (cfg / 'app.json').write_text(json.dumps(c, ensure_ascii=False), encoding='utf-8')
    with patch.object(ui, 'CONFIG_DIR', cfg), patch.object(settings, 'CONFIG_DIR', cfg), \
            patch.object(advanced, 'CONFIG_DIR', cfg), patch.object(ui, 'DATA_DIR', tmp_path / 'data'):
        win = ui.MainWindow(); win.show(); yield win; win.close()


def test_live_view_keeps_two_blank_lines_between_chapters(w, app):
    from novel_translator.ui.worker import TranslationWorker as W
    paras = [Paragraph(1, '第一章', '\n\n'), Paragraph(2, '甲', '\n\n\n'), Paragraph(3, '第二章', '\n\n'), Paragraph(4, '乙', '\n\n\n\n')]
    obj = W.__new__(W); obj._front = {}
    txt = W._live_lines(obj, paras, {1: '제1장', 2: '가', 3: '제2장', 4: '나'})
    assert txt == '제1장\n\n가\n\n\n제2장\n\n나\n\n\n'
    w._preview_mode = 'result'; w._live_started = False
    w.on_chunk_translated(1, 2, txt); w.on_chunk_translated(2, 2, '제3장\n\n')
    assert w._result_text.endswith('제1장\n\n가\n\n\n제2장\n\n나\n\n\n제3장')
    assert w.preview.toPlainText().endswith('제1장\n\n가\n\n\n제2장\n\n나\n\n\n제3장')


def test_result_view_is_refreshed_after_finish(w, app, tmp_path):
    w._preview_mode = 'result'
    w._set_result('[작품 소개]\n개요\n※ 번역이 끝나면 …\n[소개 끝]\n\n본문')
    w.preview.setPlainText(w._result_text)
    final = '[작품 소개]\n개요\n번역 결과 · 파일 크기 1 KB\n[소개 끝]\n\n[간략 요약]\n줄거리\n[요약 끝]\n\n본문'
    w._set_result(final)
    assert w.preview.toPlainText() == final


def test_folder_head_is_replaced_by_saved_boxes(w, app, tmp_path):
    from pathlib import Path
    src = tmp_path / 'b.txt'; src.write_text('x', encoding='utf-8')
    w.source_path = Path(src)
    live = ('앞 파일 결과\n\n[진행 중]\n── b.txt ──\n\n[작품 소개]\n개요\n※ 번역 중\n[소개 끝]\n\n본문 가\n\n본문 나')
    w._result_text = live
    saved = tmp_path / 'b.ko.txt'
    saved.write_text('[작품 소개]\n개요\n번역 결과 · 파일 크기 2 KB\n[소개 끝]\n\n[간략 요약]\n줄거리\n[요약 끝]\n\n본문 가\n\n본문 나', encoding='utf-8')
    assert w._folder_result_head(saved)
    assert w._result_text == ('앞 파일 결과\n\n[진행 중]\n── b.txt ──\n\n[작품 소개]\n개요\n번역 결과 · 파일 크기 2 KB\n[소개 끝]\n\n'
                              '[간략 요약]\n줄거리\n[요약 끝]\n\n본문 가\n\n본문 나')
    # 두 번 해도 같음 (이미 바뀐 [간략 요약]까지 바꿈)
    assert w._folder_result_head(saved) and w._result_text.count('[간략 요약]') == 1


def test_finish_message_has_digest_line():
    import inspect
    from novel_translator.ui.worker import TranslationWorker as W
    src = inspect.getsource(W)
    assert "{state}{digest_line}" in src and "간략 요약: 추출 완료" in src and "간략 요약: 건너뜀" in src
