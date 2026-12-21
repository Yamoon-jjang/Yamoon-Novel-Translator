"""v2.8.0.4: 중국어 인명에 동작 표현이 붙은 덩어리가 인명을 밀어내지 않는지, 그리고
공용 용어집 사용이 기본 해제이고 사용자의 선택이 유지되는지."""
from __future__ import annotations
import json

import pytest

from novel_translator.term_extraction import candidates
from novel_translator.ui import main_window as ui
from test_alpha17 import _window, qt_app, sandbox  # noqa: F401 (pytest fixtures)


# 인명 + 동작 표현이 반복되는 본문: 실제 소설에서 나온 형태(林辰低头 / 许晴回头).
_ZH = ('林辰低头看了一眼许晴。许晴低头不语。海城分局的人来了。'
       '沈助理把文件给了周父。许晴回头看向沈院长。'
       '宏达医疗的人在江城市第一人民医院等着。许医生来了。') * 8


def test_name_glued_to_an_action_is_no_candidate_and_the_name_stays():
    got = dict(candidates(_ZH, 'zh', 300))
    # 동작이 붙은 덩어리는 후보에서 빠지고,
    for glued in ('林辰低头', '许晴低头', '许晴回头'):
        assert glued not in got, glued
    # 인명 자체는 남는다 (전에는 덩어리에 밀려 사라졌음).
    assert got.get('林辰', 0) >= 6 and got.get('许晴', 0) >= 6
    # 기관명·직책 호칭의 추출은 그대로.
    for kept in ('海城分局', '沈院长', '沈助理', '宏达医疗'):
        assert kept in got, kept


def test_the_same_holds_for_the_hand_and_body_verbs():
    got = dict(candidates('林辰伸手拿起杯子。许晴伸手指了指。白颖转身走开。林辰说道。许晴笑道。白颖问。' * 8,
                          'zh', 300))
    for glued in ('林辰伸手', '许晴伸手', '白颖转身'):
        assert glued not in got, glued
    assert got.get('林辰', 0) >= 6 and got.get('许晴', 0) >= 6 and got.get('白颖', 0) >= 6


def test_an_institution_keeps_its_own_full_name():
    """이름이 접미어에 묶인 기관·지명은 전과 같이 긴 이름만 남는다(조각이 생기면 안 됨)."""
    got = dict(candidates('海城分局的张队长说道。宏达医疗的赵经理问。林雨在海城车站等候。' * 8, 'zh', 300))
    for kept in ('海城分局', '宏达医疗', '海城车站'):
        assert kept in got, kept
    for fragment in ('海城分', '宏达医', '海城车'):
        assert fragment not in got, fragment


def test_a_name_right_before_a_speech_verb_is_still_boosted():
    """화자 보정(말하기 동사 앞의 이름에 가산)은 그대로 작동해야 한다."""
    got = dict(candidates('林雨说道。白颖笑道。小雪点头。老王摇头。林雨问。白颖叫了一声。' * 8, 'zh', 300))
    for name in ('林雨', '白颖', '小雪', '老王'):
        assert got.get(name, 0) >= 6, name


def _common_terms_setting(cfg_dir) -> bool:
    return bool(json.loads((cfg_dir / 'app.json').read_text(encoding='utf-8')).get('common_terms'))


def test_common_glossary_starts_off_and_keeps_the_users_choice(qt_app, sandbox, monkeypatch):
    root, cfg = sandbox
    w = _window(monkeypatch)
    try:
        assert not w.use_common.isChecked()          # 새 설치: 꺼진 상태로 시작
        w.use_common.setChecked(True)
        assert _common_terms_setting(cfg) is True    # 선택이 저장된다
    finally:
        w.close()
    w2 = _window(monkeypatch)                        # 앱을 다시 열어도 켜진 채로
    try:
        assert w2.use_common.isChecked()
        w2._reset_settings()                         # 설정 초기화는 다시 꺼진 상태로
        assert not w2.use_common.isChecked() and _common_terms_setting(cfg) is False
    finally:
        w2.close()
