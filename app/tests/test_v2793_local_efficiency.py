"""Primary-local bounded request planning, independent of the model."""
import pytest
from types import SimpleNamespace
from novel_translator.chunking import Chunk, Paragraph
from novel_translator.ui.worker import TranslationWorker as T

class Signal:
    def __init__(self): self.messages=[]
    def emit(self,s): self.messages.append(s)

class Planner:
    def engine_order(self): return self.order
    for name in ('_short_group_active','_short_group_size_ok','_local_request_cap',
                 '_observe_short_group','_local_cap','_adapt_wide'):
        locals()[name]=getattr(T,name)
    for name in ('LOCAL_DEFAULT_PARAGRAPHS','LOCAL_SHORT_MAX','LOCAL_SHORT_TOKENS',
                 'LOCAL_SHORT_AVG','LOCAL_SHORT_CLEAN','LOCAL_SHORT_NEAR',
                 'LOCAL_NEAR_RAISE_AFTER','LOCAL_ADAPT_FLOOR','LOCAL_ADAPT_STEP',
                 'LOCAL_ADAPT_RAISE_AFTER'):
        locals()[name]=getattr(T,name)
    def __init__(self):
        self.order=['local']; self.local_max_paragraphs=30; self.local_structured=True
        self._short_group_enabled=True; self._adapt_cap=30; self._adapt_clean=0
        self._short_group_clean=0; self._short_group_near=0; self._adapt_near_clean=0
        self._chunk_label='청크 1/100'; self.issue=Signal()

LOCAL=SimpleNamespace(provider_id='local')
def chunk(n,tokens=None):
    return Chunk(0,[Paragraph(i+1,'他微笑。') for i in range(n)],n*5 if tokens is None else tokens,n*5)
def trained():
    p=Planner()
    for i in range(8): p._observe_short_group(chunk(28 if i<2 else 18),True)
    return p

def test_short_chunk_can_replace_two_requests_only_after_evidence():
    p=Planner()
    assert p._local_request_cap(LOCAL,chunk(34),0)==30
    for i in range(8): p._observe_short_group(chunk(18),True)
    assert p._local_request_cap(LOCAL,chunk(34),0)==30
    p._observe_short_group(chunk(28),True); p._observe_short_group(chunk(30),True)
    assert p._local_request_cap(LOCAL,chunk(34),0)==34
    assert p._local_request_cap(LOCAL,chunk(36),0)==36
    assert p._local_request_cap(LOCAL,chunk(37),0)==30
    assert p._local_request_cap(LOCAL,chunk(34,1500),0)==30
    assert p._local_request_cap(LOCAL,chunk(34,1150),0)==30

@pytest.mark.parametrize('attr,value',[('order',['gemini','local']),('local_structured',False),
    ('_short_group_enabled',False),('local_max_paragraphs',26),('_retry_pass','format'),
    ('_wide_stepped_down',True),('_adapt_cap',24)])
def test_protection_and_custom_settings(attr,value):
    p=trained(); setattr(p,attr,value)
    assert p._local_request_cap(LOCAL,chunk(34),0)==p._local_cap()
    assert p._local_request_cap(LOCAL,chunk(34),1)==p._local_cap()

def test_expanded_failure_disables_extension_for_file():
    p=trained(); assert p._local_request_cap(LOCAL,chunk(34),0)==34
    p._observe_short_group(chunk(34),False)
    for i in range(50): p._observe_short_group(chunk(30),True)
    assert p._local_request_cap(LOCAL,chunk(34),0)==30
    assert p._short_group_blocked

def test_near_cap_clean_recovery_not_tiny_requests():
    p=Planner(); p._adapt_cap=24
    for i in range(12): p._adapt_wide(16,False)
    assert p._adapt_cap==24
    for i in range(11): p._adapt_wide(24,False)
    assert p._adapt_cap==24
    p._adapt_wide(24,False)
    assert p._adapt_cap==26
    p._adapt_wide(26,True)
    assert p._adapt_cap==24 and p._adapt_near_clean==0
