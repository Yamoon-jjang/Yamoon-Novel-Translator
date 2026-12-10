"""v2.7.6.2: 말투 적용 (고정 / 기본 / 모델에 맡김) and the 기본 mode's flow detection."""
from novel_translator.speech_levels import render_instruction, speech_mode
from novel_translator.speech_check import update_flow, flow_off, FLOW_PASSAGES
from novel_translator.language_options import prompt_instructions
from novel_translator.speech_levels import SPEECH_KEY, SPEECH_MODE_KEY

ROWS = [{'speaker': '송청서', 'listener': '빙설아', 'level': '해요체', 'address': '누님', 'note': ''},
        {'speaker': '빙설아', 'listener': '송청서', 'level': '반말', 'address': '', 'note': ''}]


def test_modes_change_the_instruction():
    base = render_instruction(ROWS)
    assert '해요체' in base and 'Keep it even in quarrels' not in base
    assert 'Keep it even in quarrels' in render_instruction(ROWS, None, 'fixed')
    model = render_instruction(ROWS, None, 'model')
    assert '해요체' not in model and '반말' not in model.split('\n', 1)[1].split('(')[0]
    assert "호칭 '누님'" in model and '빙설아 → 송청서' not in model, 'only the 호칭 rows stay'
    assert speech_mode('x') == 'default' and speech_mode('fixed') == 'fixed'
    sent = '\n'.join(prompt_instructions({SPEECH_KEY: ROWS, SPEECH_MODE_KEY: 'model'}))
    assert 'CHARACTER FORMS OF ADDRESS' in sent and 'CHARACTER SPEECH LEVELS' not in sent


def test_flow_stops_after_a_lasting_change_and_comes_back():
    pair = ('송청서', '빙설아')
    st = {}
    update_flow(st, {pair: (3, 0)}); update_flow(st, {pair: (1, 2)})
    assert pair not in flow_off(st)
    changed = []
    for _ in range(FLOW_PASSAGES - 1):
        changed += update_flow(st, {pair: (0, 3)})
    assert pair in changed and pair in flow_off(st), 'three strayed passages in a row: stop'
    update_flow(st, {pair: (1, 1)})            # mixed passage: no change
    assert pair in flow_off(st)
    for _ in range(FLOW_PASSAGES):
        update_flow(st, {pair: (3, 0)})
    assert pair not in flow_off(st), 'back to the table level: corrected again'
    # one heated passage between kept ones never stops it
    st = {}
    for t in ((0, 3), (3, 0), (0, 3), (3, 0)):
        update_flow(st, {pair: t})
    assert not flow_off(st)
