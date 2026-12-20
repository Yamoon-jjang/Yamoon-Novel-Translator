"""Only high-confidence, source-aligned narration; no model calls."""
from pathlib import Path
from types import SimpleNamespace

from novel_translator.narrator_kinship import correct, enabled
from novel_translator.chunking import Paragraph, Chunk
from novel_translator.rendering import render_snapshot


def test_narrator_sister_gate():
    profile=SimpleNamespace(source_language='zh', id='zh-ko')
    rows=[dict(speaker='누나',listener='나',note='남매',address=''),
          dict(speaker='엄마',listener='나',note='모자',address='')]
    assert enabled(profile,'novel',rows,{})
    assert not enabled(profile,'novel',[],{})
    assert not enabled(profile,'nonfiction',rows,{})
    assert not enabled(SimpleNamespace(source_language='ja',id='ja-ko'),'novel',rows,{})
    assert not enabled(profile,'novel',rows,{'姐姐':'언니'})
    assert not enabled(profile,'novel',[dict(rows[0],note='남매 같은 친구')],{})
    assert not enabled(profile,'novel',rows+[dict(speaker='나',listener='오빠',note='남매')],{})
    assert not enabled(profile,'novel',rows+[dict(speaker='나',listener='누나',note='남매',address='언니')],{})


def test_narration_only_and_local_evidence():
    examples=[
        ('我的姐姐回来了。','내 언니가 돌아왔다.','내 누나가 돌아왔다.'),
        ('姐姐比我大三岁。她住在附近。','언니는 나보다 세 살 많다. 언니는 근처에 산다.',
         '누나는 나보다 세 살 많다. 누나는 근처에 산다.'),
        ('姐姐立刻将我的手合上，压低声音：“别告诉娘。”',
         '언니는 내 손을 맞잡으며 말했다. "어머니께 알리지 마렴."',
         '누나는 내 손을 맞잡으며 말했다. "어머니께 알리지 마렴."'),
        ('姐姐的丈夫是摆渡人。平时我喊他姐夫。',
         '언니의 남편은 뱃사공이다. 나는 그를 매형이라 부른다.',
         '누나의 남편은 뱃사공이다. 나는 그를 매형이라 부른다.'),
        ('姐姐给我递来饭菜。她说：“我姐姐来了。”',
         '언니가 내게 밥을 건넸다. 그녀가 말했다. "내 언니가 왔어."',
         '누나가 내게 밥을 건넸다. 그녀가 말했다. "내 언니가 왔어."'),
    ]
    for source,body,expected in examples:
        assert correct(source,body,True)==expected
        assert correct(source,expected,True)==expected
        assert correct(source,body,False)==body


def test_ambiguous_quotes_and_compounds_are_untouched():
    cases=[
        ('“你姐姐来了。”','"네 언니가 왔어."'),
        ('她说：“我的姐姐来了。”','그녀가 말했다. "내 언니가 왔어."'),
        ('她的姐姐给我送东西。','그녀의 언니가 내게 물건을 보냈다.'),
        ('姐姐来了。','언니가 왔다.'),
        ('她给我送饭。','언니가 밥을 가져왔다.'),
        ('姐姐的丈夫来了。','언니의 남편이 왔다.'),
        ('嫂子给我送饭。','새언니가 식사를 가져왔다.'),
        ('我的姐姐给我送饭。','큰언니가 내게 밥을 가져왔다.'),
        ('我的姐姐给我送饭。','내 누나가 밥을 가져왔다.'),
        ('姐姐们给我送饭。','언니들이 밥을 가져왔다.'),
        ('姐姐比我大，她和母亲住在附近。她来了。',
         '누나는 나보다 나이가 많고 어머니와 같이 산다. 언니가 왔다.'),
        ('我的姐姐来了。','"내 언니가 왔다.'),
        ('“我的姐姐来了。','내 언니가 왔다.'),
        ('我的姐姐来了。','내 언니가 왔다. 또 왔다.'),
        ('我的姐姐来了。\n她笑了。','내 언니가 왔다.\n그녀가 웃었다.'),
        ('我的姐姐来了。 언니','내 언니가 왔다.'),
        ('他问我姐姐的姐姐在哪里。','그는 내 언니가 어디 있냐고 물었다.'),
        ('她的姐姐比我大。','언니는 나보다 나이가 많다.'),
        ('她说：我的姐姐来了。','그녀가 말했다. 내 언니가 왔다.'),
        ('姐姐给我倒杯水。','언니, 물 한 잔 줘.'),
    ]
    for source,body in cases:
        assert correct(source,body,True)==body, (source,body)


def test_rendered_result_is_corrected_without_changing_rows_or_line_numbers(tmp_path):
    ps=[Paragraph(1,'我的姐姐回来了。','\n\n'),Paragraph(2,'“你姐姐来了。”','\n'),
        Paragraph(3,'我的姐姐给我送饭。','\n')]
    chunks=[Chunk(0,ps,30)]
    rows=[dict(chunk_index=0,status='COMPLETED',source_text=chunks[0].source_text,
               translation='<P000001>\n내 언니가 돌아왔다.\n\n<P000002>\n"네 언니가 왔다."\n\n<P000003>\n내 언니가 밥을 가져왔다.',error_type='',error_message='')]
    src=tmp_path/'book.txt'; src.write_text('原文',encoding='utf-8')
    old=rows[0]['translation']
    pos1={};pos2={}
    a,*_=render_snapshot(chunks,rows,src,tmp_path/'a',tmp_path/'fallback',ps,owners_root=tmp_path,line_map=pos1)
    b,*_=render_snapshot(chunks,rows,src,tmp_path/'b',tmp_path/'fallback',ps,owners_root=tmp_path,line_map=pos2,narrator_sister=True)
    assert b.read_text(encoding='utf-8-sig')==a.read_text(encoding='utf-8-sig').replace('내 언니','내 누나')
    assert pos1==pos2 and rows[0]['translation']==old


def test_live_view_uses_same_scoped_correction_and_keeps_cache():
    from novel_translator.ui.worker import TranslationWorker as W
    ps=[Paragraph(1,'我的姐姐回来了。','\n\n'),Paragraph(2,'“你姐姐来了。”','\n')]
    parsed={1:'내 언니가 돌아왔다.',2:'"네 언니가 왔다."'}
    obj=SimpleNamespace(_punct_settings=lambda:(True,'straight'),_front_labels=lambda:{},
                        _chapter_gaps=lambda:{},
                        profile=SimpleNamespace(id='zh-ko',source_language='zh'),
                        content_kind='novel',speech_table=[dict(speaker='누나',listener='나',note='남매')],
                        terms={})
    assert W._live_lines(obj,ps,parsed)=='내 누나가 돌아왔다.\n\n"네 언니가 왔다."\n'
    assert parsed[1]=='내 언니가 돌아왔다.'
    obj.speech_table=[]
    assert W._live_lines(obj,ps,parsed)=='내 언니가 돌아왔다.\n\n"네 언니가 왔다."\n'
