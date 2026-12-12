"""Profile-only changes: preserve analysis cues, contracts and document mode."""
import json
from pathlib import Path
import pytest
from novel_translator.profiles import ProfileManager
from novel_translator.prompting import build_system_prompt
from novel_translator.lexical_guidance import relevant_guidance
from novel_translator.providers.local_llm import LocalLLMProvider
from dataclasses import asdict
import hashlib
from test_v252_resume_speed import _legacy_profile

@pytest.mark.parametrize('lang', ['zh-ko', 'ja-ko', 'en-ko'])
def test_profile_contract(lang):
    old = _legacy_profile(lang)
    new = ProfileManager().set_active(lang)
    assert list(old.lexical_guidance) == list(new.lexical_guidance)
    compat = json.loads((Path(__file__).parents[1] / 'config' / 'profile_upgrade_v2791.json').read_text(encoding='utf-8'))
    raw = json.dumps(asdict(new), ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    assert hashlib.sha256(raw).hexdigest() == compat['target_sha256'][lang]
    for field in ('id','source_language','display_name','system_prompt','ambiguity_rules','default_terms','chunk','validation','ui'):
        assert getattr(old, field) == getattr(new, field)
    for field in ('language_rules','style_rules','term_rules'):
        assert len(getattr(old, field)) == len(getattr(new, field))
    assert build_system_prompt(old, 'document') == build_system_prompt(new, 'document')
    for mode in ('normal', 'natural'):
        assert LocalLLMProvider.estimate_tokens(build_system_prompt(new, 'novel', mode)) <= LocalLLMProvider.estimate_tokens(build_system_prompt(old, 'novel', mode))
    text = ' '.join(old.lexical_guidance)
    assert list(relevant_guidance(old,text)) == list(relevant_guidance(new,text))
