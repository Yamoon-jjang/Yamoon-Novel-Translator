"""Stage 1: isolated queue, layout and lifecycle regressions."""
from pathlib import Path
from types import SimpleNamespace

from novel_translator.batch import move_pending_files, order_batch_files


def test_pending_queue_movement_and_fixed_prefix(tmp_path):
    files=[tmp_path/f'{i}.txt' for i in range(6)]
    assert move_pending_files(files,{2,3},2,-1) is None
    assert move_pending_files(files,{1,3},2,1) is None
    assert move_pending_files(files,{3,4},2,-1)==[files[i] for i in (0,1,3,4,2,5)]
    assert move_pending_files(files,{2,4},2,1)==[files[i] for i in (0,1,3,2,5,4)]
    assert move_pending_files(files,{5},2,1) is None
    assert files==[tmp_path/f'{i}.txt' for i in range(6)]
    assert order_batch_files(files,[str(files[4].resolve()),str(files[1].resolve()),'missing'])==[files[i] for i in (4,1,0,2,3,5)]


def test_heading_blank_lines_and_horizontal_spaces(tmp_path):
    from novel_translator.chunking import split_paragraphs, mark_translatable, make_chunks
    from novel_translator.front_matter import front_labels
    from novel_translator.rendering import render_snapshot
    from novel_translator.refinement_runtime import assemble
    source='\n\n　第一章 归来  \n\n\n他回来了。\n\n'
    ps=mark_translatable(split_paragraphs(source),'zh')
    cs=make_chunks(ps,'zh',800,1,4000)
    rows=[{'chunk_index':cs[0].index,'source_text':cs[0].source_text,'status':'COMPLETED',
           'translation':f'<P{ps[0].pid:06d}>\n제1장 귀환\n\n<P{ps[1].pid:06d}>\n그가 돌아왔다.',
           'error_type':None,'error_message':None}]
    path=tmp_path/'source.txt'; path.write_text(source,encoding='utf-8')
    out,failed,*_=render_snapshot(cs,rows,path,tmp_path,tmp_path,ps,front=front_labels(ps))
    expected='\n\n　제1장 귀환(第一章 归来)  \n\n\n그가 돌아왔다.\n\n'
    assert not failed
    assert Path(out).read_text(encoding='utf-8-sig')==expected
    assert assemble(split_paragraphs(expected),{},False)==expected


def test_idle_failure_releases_awake():
    import pytest
    from novel_translator.ui.main_window import MainWindow
    calls=[]
    def fail(*args,**kwargs):
        raise OSError('test')
    host=SimpleNamespace(start=SimpleNamespace(setText=lambda _:None),
                         _set_running_ui=fail,_job_active=True,
                         _apply_sleep_prevention=calls.append)
    with pytest.raises(OSError):
        MainWindow._back_to_idle(host)
    assert host._job_active is False and calls==[False]


def test_refinement_dialog_exception_releases_when_idle():
    import pytest
    from novel_translator.ui.main_window import MainWindow
    calls=[]
    def fail():
        raise OSError('test')
    host=SimpleNamespace(_refining=False,_stop_db_check=lambda:None,
                         _job_busy=lambda:False,_apply_sleep_prevention=calls.append)
    with pytest.raises(OSError):
        MainWindow._run_refinement_window(host,SimpleNamespace(exec=fail))
    assert host._refining is False and calls==[False]
