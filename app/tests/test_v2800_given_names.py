"""v2.8.0.0: a person the book mostly calls by the given name (薛知曉 -> 知曉).

The term extraction adds the given name as its own entry (read like the full name), and the
speech table treats glossary entries of one person as that person. Titles, places, ordinary
words and shared given names are never joined."""
from novel_translator.term_checks import given_name_entries, given_name_owners, name_calls, same_person_names
from novel_translator.phase3_detection import parse_scene_answer


BOOK = '\n'.join([
    '王大力看著她說：「知曉，妳今天要去哪裡？」',
    '「我要去圖書館。」知曉笑道。',
    '「大力，等等我。」薛知曉回頭。',
    '「知曉，別走那麼快。」',
    '知曉說：「你快點。」',
    '他明白了，自然地點頭。明白說不出口。',
]) * 2


def test_given_name_entry_is_added_with_the_full_names_reading():
    assert given_name_entries({'薛知曉': '설지효'}, BOOK, 'zh') == {'知曉': '지효'}
    # Also when the full name was in the glossary before this extraction.
    assert given_name_entries({}, BOOK, 'zh', known={'薛知曉': '설지효'}) == {'知曉': '지효'}


def test_existing_entries_are_never_changed():
    assert given_name_entries({'薛知曉': '설지효'}, BOOK, 'zh', known={'知曉': '지효야'}) == {}


def test_only_chinese():
    assert given_name_entries({'薛知曉': '설지효'}, BOOK, 'ja') == {}
    assert given_name_entries({'薛知曉': '설지효'}, '', 'zh') == {}


def test_ordinary_word_given_name_needs_name_positions():
    # 張明白: 明白 (to understand) appears, but never where a name stands.
    assert name_calls('明白', BOOK) == 0
    assert given_name_entries({'張明白': '장명백'}, BOOK, 'zh') == {}
    assert name_calls('知曉', BOOK) >= 3


def test_titles_places_and_transliterations_are_not_split():
    names = {'郭老師': '곽선생', '蘇經理': '소경리', '言將軍': '언장군', '汝陽府': '여양부',
             '普斐德': '푸페이드', '太微仙尊': '태미선존', '薛老師': '설선생님'}
    assert given_name_owners(names) == {}


def test_shared_given_name_is_never_guessed():
    assert given_name_owners({'薛知曉': '설지효', '王知曉': '왕지효'}) == {}


def test_speech_table_reads_glossary_entries_of_one_person_as_that_person():
    names = {'薛知曉': '설지효', '知曉': '지효', '蘇硯白': '소언백', '硯白': '연백', '王大力': '왕대력'}
    linked = same_person_names(names)
    assert linked['知曉'] == '설지효' and linked['硯白'] == '소언백'
    assert linked['薛知曉'] == '설지효' and linked['王大力'] == '왕대력'
    # Not in the glossary: nothing is guessed for the speech table.
    assert '大力' not in linked
    assert names['知曉'] == '지효'          # the glossary itself is untouched


def test_scene_that_only_says_the_given_name_is_kept():
    batch = ('[[S0000010 lines=10-12]]\n王大力看著她說：「知曉，妳今天要去哪裡？」\n'
             '「我要去圖書館。」知曉笑道。\n王大力點頭。')
    raw = '{"pairs":[{"e":"S0000010","s":"왕대력","l":"설지효","v":"반말","r":"","o":"","a":""}]}'
    glossary = {'薛知曉': '설지효', '王大力': '왕대력'}
    assert parse_scene_answer(raw, glossary, batch) == []
    with_given = same_person_names({**glossary, **given_name_entries({}, BOOK, 'zh', glossary)})
    rows = parse_scene_answer(raw, with_given, batch)
    assert [(r['speaker'], r['listener'], r['level']) for r in rows] == [('왕대력', '설지효', '반말')]
