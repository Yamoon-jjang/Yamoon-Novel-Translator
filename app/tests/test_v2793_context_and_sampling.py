"""Focused v2.7.9.3 contracts. No local LLM or remote service is needed."""
import pytest
from novel_translator.address_evidence import attach_calls,source_calls
from novel_translator.speech_levels import add_genders,add_analysis_background,clean_rows,render_instruction
from novel_translator.phase3_detection import (address_only_merge,build_scene_prompt,
    settle_scene_votes,NameMatcher,Scene,_sample_evidence,_improve_address_samples,quote_evidence)
from novel_translator.book_overview import analysis_background

def row(**kw):
    return dict(dict(speaker='이매',listener='장명',level='문맥대로',note='',address=''),**kw)

def test_scene_genders_and_background_are_advisory():
    _,prompt=build_scene_prompt('原文',{'李梅':'이매','張明':'장명'},'zh',True)
    p=add_analysis_background(add_genders(prompt,{'이매':'female'}),'현대와 과거를 오가는 세계다. 신분과 관계가 달라진다.')
    assert '이매: female' in p and '현대와 과거' in p
    assert 'Actual dialogue takes priority' in p
    assert p.count('[EXCERPTS')==1 and '原文' in p
    assert add_genders(prompt,{})==prompt
    assert add_analysis_background(prompt,'')==prompt
    assert len(analysis_background('가'*1000))<650

def test_address_metadata_roundtrip_and_conflicts():
    old=row(note='관계 참고')
    r=attach_calls(old,[('張大哥','장 오라버니'),('張公子','장 공자'),('先生','선생님'),('先生','여보')])
    assert old['address']==''
    assert r['level']==old['level'] and '관계 참고' in r['note'] and len(r['note'])<=40
    assert dict(source_calls(r['note'],r['address']))=={'張大哥':'장 오라버니','張公子':'장 공자'}
    assert clean_rows([r])==[r]
    for mode in ('model','fixed'):
        p=render_instruction([r],{},mode)
        assert '원문호칭:張大哥' in p and '원문호칭:張公子' in p
        assert '여보' not in p
    assert attach_calls(row(address='선생님'),[('張大哥','장 오라버니')])==row(address='선생님')
    assert attach_calls(row(note='가'*40),[('張大哥','장 오라버니')])==row(note='가'*40)
    assert source_calls(r['note'],'')==[]

def test_address_only_retains_original_source_and_frozen_level():
    a=dict(speaker='이매',listener='장명',gender='female',inlaw=False,source='張大哥',address='장 오라버니')
    b=dict(a,source='張公子',address='장 공자')
    frozen=[row(note='친근함'),row(speaker='장명',listener='이매',address='아가씨')]
    merged=address_only_merge(frozen,[a,b])
    assert frozen[0]['address']=='' and merged[1]==frozen[1]
    assert merged[0]['level']==frozen[0]['level']
    assert dict(source_calls(merged[0]['note'],merged[0]['address']))=={'張大哥':'장 오라버니','張公子':'장 공자'}
    assert address_only_merge([row()],[a,dict(a,address='장 오빠')])==[row()]

def test_primary_votes_keep_different_literal_calls_and_defer_same_call():
    def ob(o,a,scene):
        return dict(row(address=a,level='해요체'),_source_address=o,_supported=True,_normal=True,
                    _scene=scene,_exchange_count=2)
    first=ob('張大哥','장 오라버니','S0000001')
    second=ob('張公子','장 공자','S0000002')
    r,_,_=settle_scene_votes([[first],[second]],['이매','장명'],{'이매':'female','장명':'male'})
    assert len(r)==1 and r[0]['level']=='해요체'
    assert dict(source_calls(r[0]['note'],r[0]['address']))=={'張大哥':'장 오라버니','張公子':'장 공자'}
    r,_,_=settle_scene_votes([[first],[ob('張大哥','장 오빠','S0000002')]],['이매','장명'],{'이매':'female','장명':'male'})
    assert not r[0]['address']

def test_bounded_sample_exchange_preserves_existing_evidence():
    matcher=NameMatcher({'李梅':'이매','張明':'장명'})
    names=frozenset(('이매','장명'))
    plain='李梅對張明說道：「你今天終於回來了，這幾天一直都沒有見到你。」\n張明對李梅說道：「是啊。」'
    called='李梅對張明說道：「張大哥，你回來了。」\n張明對李梅說道：「是啊。」'
    base=[Scene(i*10+1,i*10+2,plain,names,12) for i in range(10)]
    candidate=Scene(111,112,called,names,12)
    qc={s.ident:quote_evidence(s.text,matcher,True) for s in base+[candidate]}
    protected={s.ident for s in base[1:]}
    improved=_improve_address_samples(base,[base+[candidate]],{candidate.ident:candidate},qc,matcher,6000,protected)
    assert candidate in improved and len(improved)==len(base)
    assert all(s in improved for s in base[1:])
    old=_sample_evidence(base[0],matcher,qc[base[0].ident])
    new=_sample_evidence(candidate,matcher,qc[candidate.ident])
    assert all(new[k]>=n for k,n in old.items())
    assert ('call','이매','장명','張大哥') in new
    assert sum(len(s.display())+2 for s in improved)<=sum(len(s.display())+2 for s in base)

def test_lexical_context_hints_and_profile_not_modified():
    from novel_translator.profiles import ProfileManager
    from novel_translator.lexical_guidance import relevant_guidance
    zh=ProfileManager().set_active('zh-ko')
    hints=relevant_guidance(zh,'大哥，你好。叔叔，請坐。哥哥，請說。')
    assert '오라버니' in hints['大哥'] and '도련님' in hints['叔叔']
    assert '大哥' not in relevant_guidance(zh,'大哥大')
    en=ProfileManager().set_active('en-ko')
    assert 'master' not in relevant_guidance(en,'mastery')
    assert 'master' in relevant_guidance(en,'master')
