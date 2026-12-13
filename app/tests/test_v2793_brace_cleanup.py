"""Formatting only: no extra model call or deletion of uncertain prose."""
import pytest
from novel_translator.brace_cleanup import clean_extra_braces
from novel_translator.validation import tidy_saved
from novel_translator.refinement_runtime import finalize_body


@pytest.mark.parametrize('before,after',[
    ('그는 {창문을 열었다.}', '그는 창문을 열었다.'),
    ('그는 ｛창문을 열었다.｝', '그는 창문을 열었다.'),
    ('“문을 열어.”}', '“문을 열어.”'),
    ('그는 {고개를 들었다.', '그는 고개를 들었다.'),
    ('그는 고개를 들었다. {혹은 고개를 들었다.}', '그는 고개를 들었다. '),
    ('그는 웃었다. {혹은 한숨을 내쉬었다.}', '그는 웃었다. (혹은 한숨을 내쉬었다.)'),
    ('그는 웃었다. {번역자 메모: 의미 불확실}', '그는 웃었다. (번역자 메모: 의미 불확실)'),
    ('{P000042}그는 웃었다.', '그는 웃었다.'),
    ('그는{P000042}웃었다.', '그는 웃었다.'),
    ('그는 {P000099} 웃었다.', '그는 {P000099} 웃었다.'),
])
def test_known_artifacts(before,after):
    assert clean_extra_braces('他推开窗户。',before,42)==after
    assert tidy_saved(before,42,'他推开窗户。')==after
    assert clean_extra_braces('他推开窗户。',after,42)==after


@pytest.mark.parametrize('source,body',[
    ('{系统提示：任务完成}', '{시스템 알림: 임무 완료}'),
    ('｛技能｝', '{기술}'),
    ('Use {name} here.', '{name}을 여기에 입력하세요.'),
    ('Formula', '수식 {x+1}을 계산한다.'),
    ('Code', '코드는 {"name": "값"}이다.'),
    ('Code', '코드 {변수: 값}을 확인한다.'),
    ('Read', '변수 \x24{name}을 확인한다.'),
    ('Read', '그는 {1}을 읽었다.'),
    ('Read', '그는 \\{문자\\}를 읽었다.'),
    ('Read', '그는 {{중첩}}이라고 썼다.'),
    ('Read', '그는 {name}을 읽었다.'),
    ('Read', '그는 {정상}과 } 기호를 읽었다.'),
    ('', '그는 {웃었다.}'),
    ('Read', '{P000042}'),
])
def test_preserve_source_and_ambiguous_syntax(source,body):
    assert clean_extra_braces(source,body)==body


def test_refinement_uses_same_formatter_without_removing_input_braces():
    assert finalize_body('  그는 창문을 열었다.  ','{그는 창문을 열었다.}',False)=='  그는 창문을 열었다.  '
    assert finalize_body('{시스템 안내}', '{시스템 안내}',False)=='{시스템 안내}'
    assert finalize_body('그는 웃었다.', '그는 {웃었다.}',False)=='그는 웃었다.'
