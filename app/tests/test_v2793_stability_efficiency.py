"""Pre-release regression tests; no network or GPU required."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import pytest
from novel_translator.dynamic_requests import make_work, plan_prefix
from novel_translator.providers.local_llm import LocalLLMProvider
from novel_translator.providers.base import TranslationCancelled
from novel_translator.storage import Database, TRANSLATION_DB_NAME
from novel_translator.batch import preserve_file_order, move_pending_file
from test_v2793_dynamic_requests import pair, restore_worker_globals
from test_local_paragraph_cap import QuoteLocal, dialogue_novel, assert_aligned
from test_v20_review_fixes import build, Gemini, _output
from test_alpha17 import _window, qt_app, sandbox


def with_gap(a,b,cut):
    rows=[replace(p,pid=p.pid+(p.pid>=cut)) for p in a.paragraphs+b.paragraphs]
    return make_work(0,rows[:len(a.paragraphs)],'zh'),make_work(1,rows[len(a.paragraphs):],'zh')


@pytest.mark.parametrize('cut',[11,66])
def test_gap_outside_borrowed_prefix_is_allowed(cut):
    a,b=with_gap(*pair(40,40),cut)
    plan=plan_prefix(a,b,30,'zh',3500)
    assert plan and plan[1:]==(10,2,2,1)
    assert [p.pid for p in plan[0].paragraphs+b.paragraphs[10:]]==[p.pid for p in a.paragraphs+b.paragraphs]


@pytest.mark.parametrize('cut',[41,46])
def test_gap_at_boundary_or_before_required_prefix_is_blocked(cut):
    a,b=with_gap(*pair(40,40),cut)
    assert plan_prefix(a,b,30,'zh',3500) is None


def test_gap_after_borrowed_prefix_is_allowed():
    a,b=with_gap(*pair(40,40),51)
    assert plan_prefix(a,b,30,'zh',3500)[1]==10


@pytest.mark.parametrize('bad_id',[49,48])
def test_duplicate_or_reverse_even_in_unborrowed_tail_is_blocked(bad_id):
    a,b=pair(40,40)
    b.paragraphs[19]=replace(b.paragraphs[19],pid=bad_id)
    assert plan_prefix(a,b,30,'zh',3500) is None


def gap_worker(tmp_path,loc):
    lines=dialogue_novel(80)
    lines.insert(10,'……')
    lines.insert(65,'……')
    w,chunks,events=build(tmp_path,lines,Gemini(),loc)
    rows=[p for c in chunks for p in c.paragraphs]
    assert len(rows)==80
    w.chunks=[make_work(0,rows[:40],'zh'),make_work(1,rows[40:],'zh')]
    w._engine_order_setting=['local']
    return w,events,lines,rows


@pytest.mark.parametrize('stop',[False,True])
def test_preserved_gap_rendering_and_resume(tmp_path,stop):
    class Local(QuoteLocal):
        def translate(self,request,api_key):
            if stop and len(self.sizes)==2:
                self.worker.stop()
                raise TranslationCancelled()
            return super().translate(request,api_key)
    loc=Local()
    w,events,lines,rows=gap_worker(tmp_path,loc); loc.worker=w
    w.run()
    db=Database(tmp_path/'data'/TRANSLATION_DB_NAME)
    if stop:
        with db.connect() as con:
            records=con.execute('SELECT chunk_index,status,kept_pids FROM chunks ORDER BY chunk_index').fetchall()
            assert [(r['chunk_index'],r['status']) for r in records]==[(0,'COMPLETED'),(1,'PARTIAL')]
            assert records[1]['kept_pids']==','.join(str(p.pid) for p in rows[50:])
        next_local=QuoteLocal()
        resumed,_,_,_=gap_worker(tmp_path,next_local)
        resumed.run()
        assert loc.sizes==[25,25] and next_local.sizes==[30]
    else:
        assert loc.sizes==[25,25,30],events
    with db.connect() as con:
        assert [r[0] for r in con.execute('SELECT status FROM chunks ORDER BY chunk_index')]==['COMPLETED','COMPLETED']
    assert assert_aligned(tmp_path)==[p.pid for p in rows]
    assert [i for i,line in enumerate(_output(tmp_path).splitlines()) if line.strip()=='……']==[10,65]


def test_default_context_and_explicit_previous_context():
    assert LocalLLMProvider.DEFAULT_NUM_CTX==14336
    assert LocalLLMProvider().num_ctx==14336
    assert LocalLLMProvider(num_ctx=12288).num_ctx==12288
    assert LocalLLMProvider(num_ctx=4096).num_ctx==4096


def test_pending_queue_reorder_and_rescan(tmp_path):
    files=[tmp_path/f'{i}.txt' for i in range(5)]
    assert move_pending_file(files,1,1,2) is None
    assert move_pending_file(files,2,-1,2) is None
    assert move_pending_file(files,4,1,2) is None
    moved=move_pending_file(files,3,-1,2)
    assert moved==files[:2]+[files[3],files[2],files[4]]
    assert files==[tmp_path/f'{i}.txt' for i in range(5)]
    assert preserve_file_order(files,moved)==moved
    added=tmp_path/'5.txt'
    assert preserve_file_order(files[1:]+[added],moved)==moved[1:]+[added]


def test_queue_ui_only_moves_waiting_rows(qt_app,sandbox,monkeypatch):
    root,_=sandbox
    folder=root/'ordered'; folder.mkdir()
    for i in range(4):
        (folder/f'{i}.txt').write_text('原文。',encoding='utf-8')
    w=_window(monkeypatch)
    try:
        w._open_folder_path(str(folder))
        w.batch_index=0
        w.job_table.selectRow(1)
        assert not w.batch_up_btn.isEnabled() and w.batch_down_btn.isEnabled()
        w._move_batch_file(-1)
        assert [p.name for p in w.batch_files]==['0.txt','1.txt','2.txt','3.txt']
        w._move_batch_file(1)
        assert [p.name for p in w.batch_files]==['0.txt','2.txt','1.txt','3.txt']
        w._scan_batch_files()
        assert [p.name for p in w.batch_files]==['0.txt','2.txt','1.txt','3.txt']
    finally:
        w.close()


def test_refinement_stop_confirmation_and_finished_race(qt_app,monkeypatch,tmp_path):
    from test_v26_shutdown_prompt import _Host,_refine_dialog,_done
    import novel_translator.ui.refinement_run_dialog as rd
    d,_=_refine_dialog(monkeypatch,tmp_path,_Host(False),_done(tmp_path/'out.txt'))
    calls=[]; answers=[]; active=[True]
    worker=SimpleNamespace(isRunning=lambda:active[0],stop=lambda:calls.append('stop'))
    d.worker=worker
    def question(*args):
        assert args[-1]==rd.QMessageBox.No
        return answers.pop(0)
    monkeypatch.setattr(rd.QMessageBox,'question',question)
    try:
        answers.append(rd.QMessageBox.No); d._close_or_stop()
        assert not calls
        answers.append(rd.QMessageBox.No); d.reject()
        assert not calls
        answers.append(rd.QMessageBox.No); d.close()
        assert not calls
        answers.append(rd.QMessageBox.Yes); d._close_or_stop()
        assert calls==['stop']
        d._close_or_stop()
        assert calls==['stop']
        d._stop_requested=False
        def completes(*args):
            active[0]=False
            return rd.QMessageBox.Yes
        monkeypatch.setattr(rd.QMessageBox,'question',completes)
        d._close_or_stop()
        assert calls==['stop']
    finally:
        d.worker=None
        d.close()


@pytest.mark.parametrize('profile_id',['zh-ko','ja-ko','en-ko'])
@pytest.mark.parametrize('style',['normal','natural'])
def test_novel_prompt_only_appends_approved_text(profile_id,style):
    from novel_translator.prompting import build_system_prompt, build_translation_system_prompt, NARRATION_CONTINUITY
    from novel_translator.profiles import ProfileManager
    p=ProfileManager().set_active(profile_id)
    original=build_system_prompt(p,'novel',style)
    assert NARRATION_CONTINUITY not in original
    assert build_translation_system_prompt(p,'novel',style)==original+'\n\n'+NARRATION_CONTINUITY
    assert build_translation_system_prompt(p,'document',style)==build_system_prompt(p,'document',style)
    assert build_translation_system_prompt(p,'novel',style).count(NARRATION_CONTINUITY)==1


def test_real_orchestrator_sends_instruction_once():
    from novel_translator.orchestrator import TranslationOrchestrator, KeyState
    from novel_translator.prompting import build_translation_system_prompt
    from novel_translator.profiles import ProfileManager
    from test_refusal_recovery import ScriptedProvider
    p=ProfileManager().set_active('zh-ko')
    provider=ScriptedProvider()
    orch=TranslationOrchestrator(provider,[KeyState('T','fake','test',True)],'m',target_rpm=1e9,min_rpm=1e9,max_rpm=1e9)
    orch.translate_chunk(p,'<P000001>\n春天来了。',{})
    assert len(provider.requests)==1
    assert provider.requests[0].system_prompt==build_translation_system_prompt(p)
