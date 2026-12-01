"""v2.7.3: 한국어 소설 재정비를 처음부터 다시 할 수 있다.

The same TXT always resumed an unfinished run (or offered only the preserved paragraphs of a
finished one). The window now asks [이어서] / [처음부터 다시] / [취소] (이어서 by default), and
[처음부터 다시] asks once more with 아니요 by default; the earlier result is kept under a dated
name, and the reference table of the earlier run is used again."""
import re
import pytest
from novel_translator.providers.base import TranslationResponse
from novel_translator.refinement_runtime import run_refinement
from test_alpha17 import qt_app, sandbox                                  # noqa: F401 (fixtures)
from test_v262_refinement_output import cfg_dir, _host                    # noqa: F401 (fixture)

PARAS = ['롤랜드는 천천히 고개를 들어 사막 저편을 바라보았다. 바람이 거세게 불었다.',
         '"어디로 가는 거야?" 에디가 물었다.',
         '수잔나는 휠체어에 앉아 두 사람을 번갈아 보았다.',
         '그날 밤 그들은 작은 모닥불 곁에서 잠이 들었다.'] * 6


class Editor:
    name = 'local'

    def __init__(self):
        self.edits = 0; self.analysis = 0; self.stop_after = None

    def translate(self, req, key):
        hits = list(re.finditer(r'(?m)^<P(\d{6})>\n([^\n]*)', req.user_prompt))
        if not hits:
            self.analysis += 1
            return TranslationResponse('')
        self.edits += 1
        return TranslationResponse('\n\n'.join(f'<P{m.group(1)}>\n' + m.group(2).replace('바라보았다', '내다보았다')
                                               for m in hits))


def _run(tmp_path, editor, **kw):
    src = tmp_path / 'b.ko.txt'
    if not src.exists():
        src.write_text('\n\n'.join(PARAS), encoding='utf-8')
    out = kw.pop('output', tmp_path / 'b.ko.refined.txt')
    return run_refinement(src, out, editor, 'm', 'local', checkpoint_dir=tmp_path / 'cp',
                          links_root=tmp_path / 'l', max_items=4, **kw)


def _stopped_run(tmp_path, groups=3):
    """An earlier run stopped after `groups` requests (its resume file stays)."""
    stop = [False]

    class Stopping(Editor):
        def translate(self, req, key):
            r = super().translate(req, key)
            if self.edits >= groups:
                stop[0] = True
            return r
    r = _run(tmp_path, Stopping(), stop=lambda: stop[0])
    assert r['status'] == 'stopped' and 0 < r['done'] < len(PARAS)
    return r


def test_resume_skips_and_fresh_edits_every_paragraph_again(tmp_path):
    a, b = tmp_path / 'a', tmp_path / 'b'; a.mkdir(); b.mkdir()
    _stopped_run(a)
    again = Editor()
    assert _run(a, again)['status'] == 'completed' and again.edits == 6 - 3        # same TXT: resumes
    _stopped_run(b)
    fresh = Editor()
    r = _run(b, fresh, fresh=True)                                                  # [처음부터 다시]
    assert r['status'] == 'completed' and fresh.edits == 6 and r['done'] == len(PARAS)
    assert fresh.analysis == 0          # the stopped run's reference table is used again (no new analysis)


def test_fresh_never_takes_edits_of_an_earlier_text(tmp_path):
    """An edited TXT normally takes the unchanged paragraphs' edits from an unfinished earlier
    run on the same path; starting over takes none."""
    for sub, fresh, check in (('carry', False, lambda n: n < 6), ('fresh', True, lambda n: n == 6)):
        d = tmp_path / sub; d.mkdir()
        _stopped_run(d)
        (d / 'b.ko.txt').write_text('\n\n'.join(PARAS[:-1] + ['새로 고친 마지막 문단이다.']), encoding='utf-8')
        e = Editor()
        assert _run(d, e, fresh=fresh)['status'] == 'completed'
        assert check(e.edits), (sub, e.edits)


# --------------------------------------------------------------------------------- window
def _dialog(qt_app, cfg_dir, monkeypatch, tmp_path):
    import novel_translator.ui.refinement_run_dialog as rd
    root, _ = cfg_dir
    src = root / 'book.ko.txt'
    src.write_text('\n\n'.join(PARAS), encoding='utf-8')
    d = rd.RefinementRunDialog(_host(root))
    d._set_source(src)
    d._fill_engines = lambda: None
    d._routes_ready = True
    d._editing_route = ('local', 'gemma', '', {}); d._analysis_route = ('local', 'gemma', '', {})
    started = []
    monkeypatch.setattr(rd, 'RefinementWorker', lambda *a, **k: started.append(k) or (_ for _ in ()).throw(SystemExit))
    monkeypatch.setattr(rd, 'resume_conflict', lambda *a, **k: (0, ''))
    d._confirm_long_run = lambda *a, **k: True
    return rd, d, started


@pytest.mark.parametrize('choice,confirm,want', [
    ('resume', None, {'fresh': False}),
    ('fresh', True, {'fresh': True}),
    ('fresh', False, None),                          # 아니요 on the second question: nothing starts
    (None, None, None),                              # 취소
])
def test_unfinished_run_asks_resume_or_start_over(qt_app, cfg_dir, monkeypatch, tmp_path, choice, confirm, want):
    rd, d, started = _dialog(qt_app, cfg_dir, monkeypatch, tmp_path)
    monkeypatch.setattr(rd, 'estimate_run', lambda *a, **k: {'done': 120})
    asked = []
    d._ask_choice = lambda title, text, choices, default: asked.append((title, [c[0] for c in choices], default)) or choice
    d._confirm_fresh = lambda done=0: asked.append(('confirm', done)) or confirm
    if want is None:
        d._start()
        assert not started
    else:
        with pytest.raises(SystemExit):
            d._start()
        assert started[-1].get('fresh') is want['fresh'] and not started[-1].get('update_existing')
    assert asked[0] == ('이전 진행', ['이어서', '처음부터 다시', '취소'], 'resume')
    if choice == 'fresh':
        assert asked[1] == ('confirm', 120)


def test_no_question_without_an_earlier_run(qt_app, cfg_dir, monkeypatch, tmp_path):
    rd, d, started = _dialog(qt_app, cfg_dir, monkeypatch, tmp_path)
    monkeypatch.setattr(rd, 'estimate_run', lambda *a, **k: {'done': 0})
    d._ask_choice = lambda *a: pytest.fail('asked without an earlier run')
    with pytest.raises(SystemExit):
        d._start()
    assert started[-1].get('fresh') is False


def test_finished_result_start_over_keeps_the_old_result(qt_app, cfg_dir, monkeypatch, tmp_path):
    rd, d, started = _dialog(qt_app, cfg_dir, monkeypatch, tmp_path)
    d.output.write_text('이전 결과', encoding='utf-8')
    review = d.output.with_name(d.output.name + '.review.txt'); review.write_text('검토', encoding='utf-8')
    monkeypatch.setattr(rd, 'retry_status', lambda *a, **k: 3)
    seen = []
    d._ask_choice = lambda title, text, choices, default: seen.append(([c[1] for c in choices], default)) or 'fresh'
    d._confirm_fresh = lambda done=0: True
    with pytest.raises(SystemExit):
        d._start()
    assert seen == [(['retry', 'fresh', None], 'retry')]
    assert started[-1].get('fresh') is True and not started[-1].get('update_existing')
    assert not d.output.exists() and not review.exists()
    kept = sorted(p.name for p in d.output.parent.iterdir() if '.이전-' in p.name)
    assert len(kept) == 2 and all(re.search(r'\.이전-\d{8}-\d{6}\.txt$', n) for n in kept)
    assert any(p.read_text(encoding='utf-8') == '이전 결과' for p in d.output.parent.iterdir() if '.이전-' in p.name)


def test_result_without_retry_can_start_over_or_cancel(qt_app, cfg_dir, monkeypatch, tmp_path):
    rd, d, started = _dialog(qt_app, cfg_dir, monkeypatch, tmp_path)
    d.output.write_text('이전 결과', encoding='utf-8')
    monkeypatch.setattr(rd, 'retry_status', lambda *a, **k: 0)
    d._ask_choice = lambda title, text, choices, default: None          # 취소
    d._start()
    assert not started and d.output.read_text(encoding='utf-8') == '이전 결과'
    d._ask_choice = lambda title, text, choices, default: 'fresh'
    d._confirm_fresh = lambda done=0: True
    with pytest.raises(SystemExit):
        d._start()
    assert started[-1].get('fresh') is True and not d.output.exists()


def test_confirm_fresh_defaults_to_no(qt_app, cfg_dir, monkeypatch, tmp_path):
    rd, d, started = _dialog(qt_app, cfg_dir, monkeypatch, tmp_path)
    defaults = []

    class Box(rd.QMessageBox):
        def setDefaultButton(self, b):
            defaults.append(b); super().setDefaultButton(b)
        def exec(self):
            return rd.QMessageBox.No
    monkeypatch.setattr(rd, 'QMessageBox', Box)
    assert d._confirm_fresh(5) is False and defaults == [rd.QMessageBox.No]


def test_auto_start_never_asks_and_never_starts_over(qt_app, cfg_dir, monkeypatch, tmp_path):
    """The automatic refinement after a translation resumes as before (no question)."""
    import inspect
    import novel_translator.ui.refinement_run_dialog as rd
    src = inspect.getsource(rd.RefinementRunDialog._start)
    assert "elif not auto:" in src and "'resume'" in src
