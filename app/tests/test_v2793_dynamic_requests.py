"""Request-only lookahead: no network, preserve original logical chunks."""
import pytest
from novel_translator.chunking import Paragraph
from novel_translator.dynamic_requests import make_work, plan_prefix, count_groups, split_exclusions
from novel_translator.storage import Database, TRANSLATION_DB_NAME
from novel_translator.providers.base import TranslationCancelled
import novel_translator.ui.worker as worker_mod
from test_local_paragraph_cap import QuoteLocal, dialogue_novel, assert_aligned
from test_v20_review_fixes import build, Gemini
from test_refusal_recovery import TAG_BLOCK, _source
from test_alpha17 import _window, qt_app, sandbox


def pair(a,b,lang='zh'):
    rows=[Paragraph(i+1,'春风吹过树梢。') for i in range(a+b)]
    return make_work(0,rows[:a],lang),make_work(1,rows[a:],lang)


def test_40_40_reduces_four_requests_to_three_without_new_cap():
    a,b=pair(40,40)
    work,n,ga,gb,after=plan_prefix(a,b,30,'zh',3500)
    assert (n,ga,gb,after)==(10,2,2,1)
    assert len(work.paragraphs)==50
    assert [p.pid for p in work.paragraphs+b.paragraphs[n:]]==list(range(1,81))
    assert len(a.paragraphs)==len(b.paragraphs)==40


@pytest.mark.parametrize('cap',[20,22,24,26,28,30])
def test_exhaustive_planner_never_increases_normal_requests(cap):
    for a in range(1,91):
        for b in range(1,91):
            c,d=pair(a,b); plan=plan_prefix(c,d,cap,'zh',3500)
            if plan is None: continue
            work,n,ga,gb,after=plan
            assert ga+after < count_groups(a,cap)+count_groups(b,cap)
            assert ga==count_groups(a,cap)
            assert count_groups(len(work.paragraphs),cap)==ga
            assert [p.pid for p in work.paragraphs+d.paragraphs[n:]]==list(range(1,a+b+1))
            assert max((len(work.paragraphs)+ga-1)//ga, (b-n+after-1)//after)<=cap


def test_no_reflow_at_safety_cap_or_long_chunks_or_chapter_boundary():
    a,b=pair(40,40)
    assert plan_prefix(a,b,12,'zh',3500) is None
    assert plan_prefix(a,b,0,'zh',3500) is None
    assert plan_prefix(*pair(12,12),30,'zh',3500) is None
    assert plan_prefix(a,b,30,'zh',100) is None
    b.paragraphs[0]=Paragraph(41,'第十二章 山谷')
    assert plan_prefix(a,b,30,'zh',3500) is None
    assert split_exclusions([([39,41],'EXCLUDED','scope',['甲','乙'])],{41})==[([41],'EXCLUDED','scope',['乙'])]


@pytest.fixture(autouse=True)
def restore_worker_globals():
    keys=('DATA_DIR','GeminiProvider','LocalLLMProvider','load_json')
    saved={k:getattr(worker_mod,k) for k in keys}
    yield
    for k,v in saved.items():
        setattr(worker_mod,k,v)


def make_worker(tmp_path,loc):
    w,chunks,events=build(tmp_path,dialogue_novel(80),Gemini(),loc)
    rows=[p for c in chunks for p in c.paragraphs]
    assert len(rows)==80
    w.chunks=[make_work(0,rows[:40],'zh'),make_work(1,rows[40:],'zh')]
    w._engine_order_setting=['local']
    return w,events


def test_local_only_worker_preserves_database_chunk_ids(tmp_path):
    loc=QuoteLocal()
    w,events=make_worker(tmp_path,loc)
    w.run()
    assert loc.sizes==[25,25,30], (loc.sizes,events)
    assert len(assert_aligned(tmp_path))==80
    assert any('유동 묶음' in e and '4→3회' in e for e in events)
    with Database(tmp_path/'data'/TRANSLATION_DB_NAME).connect() as con:
        saved=con.execute('SELECT chunk_index,status,source_text,translation FROM chunks ORDER BY chunk_index').fetchall()
        assert [(r['chunk_index'],r['status']) for r in saved]==[(0,'COMPLETED'),(1,'COMPLETED')]
        for r in saved:
            assert len(TAG_BLOCK.findall(r['source_text']))==len(TAG_BLOCK.findall(r['translation']))==40


def test_stop_and_resume_keeps_the_borrowed_prefix(tmp_path):
    class StopAfterPairPrefix(QuoteLocal):
        def translate(self,request,api_key):
            if len(self.sizes)==2:
                self.worker.stop()
                raise TranslationCancelled()
            return super().translate(request,api_key)
    loc=StopAfterPairPrefix()
    w,events=make_worker(tmp_path,loc); loc.worker=w
    w.run()
    db=Database(tmp_path/'data'/TRANSLATION_DB_NAME)
    with db.connect() as con:
        saved=con.execute('SELECT chunk_index,status,translation,kept_pids FROM chunks ORDER BY chunk_index').fetchall()
        assert [(r['chunk_index'],r['status']) for r in saved]==[(0,'COMPLETED'),(1,'PARTIAL')]
        assert saved[1]['kept_pids']==','.join(map(str,range(51,81)))
        assert '번역000041' in saved[1]['translation'] and '번역000050' in saved[1]['translation']
    next_local=QuoteLocal()
    resumed,_=make_worker(tmp_path,next_local)
    resumed.run()
    assert next_local.sizes==[30],next_local.sizes
    assert len(assert_aligned(tmp_path))==80
    with db.connect() as con:
        assert [r[0] for r in con.execute('SELECT status FROM chunks ORDER BY chunk_index')]==['COMPLETED','COMPLETED']


def test_bottom_row_remains_horizontal_with_long_eta(qt_app,sandbox,monkeypatch):
    w=_window(monkeypatch)
    try:
        w.show()
        w.status.setText('8,123/12,345 청크 · 완료 · local')
        w.time_label.setText('경과 12:34:56 · 남은 예상 약 123:45:56')
        for width in (1450,1200,1100,960,850,1450):
            w.resize(width,850); qt_app.processEvents(); qt_app.processEvents()
            buttons=(w.open_result,w.cleanreader_btn,w.restart_btn,w.pause_btn,w.start)
            assert len({b.geometry().y() for b in buttons})==1
            assert all(b.height()==36 for b in buttons)
            assert w.progress.width()>=115
            assert w.progress.width()<=190
            assert w.status.geometry().right()<w.progress.geometry().left()
            assert w.progress.geometry().right()<w.time_label.geometry().left()
            assert w.time_label.geometry().right()<w.open_result.geometry().left()
            assert w.start.geometry().right()<w.bottom_bar.width()
            assert w.time_label.toolTip()=='경과 12:34:56 · 남은 예상 약 123:45:56'
    finally:
        w.close()


@pytest.mark.parametrize('heading', ['第貳章 歸來', '第陸回 山谷', '第 兩 卷 雨夜',
                                    '第3話 出会い', 'Chapter IV', '番外 夜雨', '序章'])
@pytest.mark.parametrize('offset', [0, 5])
def test_heading_recognizer_also_protects_dynamic_prefix(heading,offset):
    a,b=pair(40,40)
    b.paragraphs[offset]=Paragraph(41+offset,heading)
    assert plan_prefix(a,b,30,'zh',3500) is None
    # A heading outside the borrowed prefix does not prevent the safe optimization.
    a,b=pair(40,40)
    b.paragraphs[10]=Paragraph(51,heading)
    assert plan_prefix(a,b,30,'zh',3500)[1]==10
