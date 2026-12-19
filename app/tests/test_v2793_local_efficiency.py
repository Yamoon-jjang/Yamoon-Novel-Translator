"""v2.7.9.3: explain local grouping without changing any request limits."""
from types import SimpleNamespace
from novel_translator.ui.worker import TranslationWorker as T
from test_local_paragraph_cap import QuoteLocal, dialogue_novel, assert_aligned
from test_v20_review_fixes import Gemini, build, CAP

def test_local_detail_distinguishes_planned_groups_and_recovery():
    w=SimpleNamespace(_chunk_local_requests=2,_chunk_local_plans=[(34,30,2)],
                      _chunk_local_sizes=[(17,False),(17,False)])
    detail=T._local_request_detail(w)
    assert '사전 분할 34문단/30상한 → 2묶음' in detail
    assert '일반 2회' in detail and '복구' not in detail
    assert '요청 문단 17,17' in detail
    w._chunk_local_sizes.append((8,True)); w._chunk_local_requests=3
    assert '복구 1회' in T._local_request_detail(w)
    w._chunk_local_requests=1
    assert T._local_request_detail(w)==''

def test_no_expansion_and_group_log_in_actual_worker(tmp_path):
    loc=QuoteLocal()
    w,chunks,events=build(tmp_path,dialogue_novel(90),Gemini(block=lambda p,s:True),loc)
    w.run()
    assert T.LOCAL_DEFAULT_PARAGRAPHS==CAP==30
    assert max(loc.sizes)<=CAP
    assert len(loc.sizes)==sum(-(-len(c.paragraphs)//CAP) for c in chunks)
    assert any('로컬 요청 3회' in e and '사전 분할' in e and '30상한' in e for e in events)
    assert_aligned(tmp_path)

def test_diagnostic_does_not_change_legacy_adaptive_caps():
    assert T.LOCAL_ADAPT_FLOOR==20
    assert (T.LOCAL_ADAPT_WINDOW,T.LOCAL_ADAPT_MISFITS)==(10,3)
    assert T.LOCAL_ADAPT_RAISE_AFTER==10
    assert T.WIDE_MISFIT_MIN==3
    assert T.WIDE_MISFIT_SHARE==0.05
