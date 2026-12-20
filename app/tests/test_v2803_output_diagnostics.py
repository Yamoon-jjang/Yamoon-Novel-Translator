"""Candidate regression tests: only affected paths, no live provider calls."""
from pathlib import Path
from types import SimpleNamespace
from novel_translator.validation import tidy_saved, source_narration, narration_dropped
from novel_translator.chunking import Paragraph, Chunk
from novel_translator.rendering import render_snapshot

def test_numeric_dialogue_opening_is_not_narration():
    for mark,end in [('‘','’'),("'", "'")]:
        text=mark+'007 is here, and we need to get out of this building before anyone sees what happened.'+end
        assert source_narration(text,'en')==0
        assert not narration_dropped(text,'“007이 여기 있어.”','en')
        real=mark+'007 is here,'+end+' he said, and turned his chair slowly to face the window overlooking the park.'
        assert narration_dropped(real,'“007이 여기 있어.”','en')
    assert source_narration("'90s music was very popular in this city.",'en')>0

def test_id_cleanup_is_output_only_and_source_aware():
    for marker in ['$P010221$', '**(P016637)**', 'P123456', '[P010221]', '（P012345）']:
        assert tidy_saved('그는 '+marker+' 웃었다.',1,'他笑了。')=='그는 웃었다.'
        assert tidy_saved(marker+'\n그는 웃었다.',1,'他笑了。')=='그는 웃었다.'
    for body,src in [
        ('그는 P010221을 보았다.','P010221'),
        ('**P000001**','P000001'),
        ('https://example.com/P123456','原文'),
        ('AP123456B P1234567 P12345','原文'),
        ('그는 {P000099} 웃었다.','他笑了。'),
        ('그는 `P123456`을 입력했다.','原文'),
        ('그는 P123456: 번호를 보았다.','原文'),
    ]:
        assert tidy_saved(body,1,src)==body

def test_output_line_map_matches_final_file_with_header_and_html(tmp_path):
    p=[Paragraph(1,'한국어 소개','\n\n','',False),Paragraph(2,'原文','\n\n'),Paragraph(3,'原文2','\n')]
    c=Chunk(0,p[1:],8)
    rows=[dict(status='COMPLETED',source_text=c.source_text,
               translation='<P000002>\n첫째 줄<br>둘째 줄 $P010221$\n\n<P000003>\n마지막 줄',
               chunk_index=0,error_type='',error_message='')]
    src=tmp_path/'book.txt'; src.write_text('原文',encoding='utf-8')
    outdir=tmp_path/'out'; outdir.mkdir(); positions={}
    out,*_=render_snapshot([c],rows,src,outdir,outdir,p,summary='테스트 소개입니다.',
                            digest='테스트 줄거리입니다.',owners_root=tmp_path,line_map=positions)
    lines=out.read_text(encoding='utf-8-sig').split('\n')
    assert lines[positions[1][0]-1]=='한국어 소개'
    assert lines[positions[2][0]-1]=='첫째 줄'
    assert lines[positions[2][1]-1].rstrip()=='둘째 줄'
    assert lines[positions[3][0]-1]=='마지막 줄'
    assert 'P010221' not in '\n'.join(lines)
    # Without a mapping sink, the exact same output bytes must be written.
    old=out.read_bytes()
    out2,*_=render_snapshot([c],rows,src,outdir,outdir,p,summary='테스트 소개입니다.',
                            digest='테스트 줄거리입니다.',owners_root=tmp_path)
    assert out2.read_bytes()==old

def test_local_adaptation_does_not_count_timeouts_as_success():
    from novel_translator.ui.worker import TranslationWorker as W
    from novel_translator.providers.base import ProviderError, ErrorKind
    w=W.__new__(W); w.local_max_paragraphs=30; w._adapt_cap=30; w._adapt_clean=0
    w.issue=SimpleNamespace(emit=lambda *a:None)
    def note(n,error=None):
        w._note_wide_request(SimpleNamespace(paragraphs=[0]*n),error)
    for _ in range(3):
        note(25,ProviderError(ErrorKind.FORMAT,'문단 밀림 의심'))
    assert w._local_cap()==20
    for _ in range(10): note(16,ProviderError(ErrorKind.TRANSIENT,'timeout'))
    assert w._local_cap()==20
    for _ in range(9): note(16)
    assert w._local_cap()==20
    note(16,ProviderError(ErrorKind.TRANSIENT,'timeout'))
    for _ in range(9): note(16)
    assert w._local_cap()==20
    note(16)
    assert w._local_cap()==30

def test_final_check_db_error_is_not_clean():
    from novel_translator.ui.worker import TranslationWorker as W
    w=W.__new__(W); events=[]
    w.issue=SimpleNamespace(emit=events.append)
    def broken(pid): raise RuntimeError('test')
    w._final_check(SimpleNamespace(completed_translations=broken),1,{0:'old'},[],3000)
    assert w._phase8_check_incomplete
    assert w._phase8_shift_pending=={}
    assert any('검증 미완료' in s for s in events)
