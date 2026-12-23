"""Ordinary words and sentence pieces do not become glossary terms (Traditional books too)."""
from novel_translator.lexical_guidance import extra_pack
from novel_translator.term_checks import filter_terms, ordinary_terms, ordinary_words
from novel_translator.term_extraction import candidates

ORDINARY = {'當初': '당초', '關係': '관계', '背後': '배후', '差點': '하마터면', '興奮': '흥분', '臉紅紅': '얼굴이 발그레한',
            '讓沙彩': '사채가 되게 하다', '簡直': '그야말로', '開心': '즐겁다', '大門': '대문'}
PEOPLE = {'明月': '명월', '小雪': '소설', '影子': '그림자', '石頭': '석두', '沙彩': '사채', '林雨晴': '임우청', '雨晴': '우청'}
TERMS = {'系統': '시스템', '魔獸': '마수', '武當': '무당', '斗氣': '투기', '青雲門': '청운문', '天機閣': '천기각', '元嬰': '원영', '飛劍': '비검'}


def book():
    lines = [f'{w}很好，那天{w}又來了。他想起{w}。大家喜歡{w}，因為{w}有用。' for w in (*ORDINARY, *TERMS)] * 8
    lines += [f'{p}說：「好。」\n「{p}，你來了？」\n有人看見{p}出門。' for p in PEOPLE] * 12
    return '\n'.join(lines)


def test_ordinary_words_left_out_names_and_genre_terms_kept():
    kept, frag, _ = filter_terms({**ORDINARY, **PEOPLE, **TERMS}, book(), 'zh', extra_pack('zh'))
    assert not set(ORDINARY) & set(kept)
    assert set(PEOPLE) <= set(kept)
    assert set(TERMS) <= set(kept)


def test_entries_the_user_already_has_are_never_removed():
    assert '關係' not in filter_terms({'關係': '관계'}, book(), 'zh', {})[0]
    assert filter_terms({'關係': '관계'}, book(), 'zh', {}, {'關係': '관계'})[0] == {'關係': '관계'}


def test_other_languages_unchanged():
    assert ordinary_terms({'關係': '관계'}, book(), 'ja') == {}


def test_simplified_book_keeps_the_published_behaviour():
    from novel_translator.zh_variants import is_traditional_book, to_simplified
    simple = to_simplified(book())
    assert is_traditional_book(book()) and not is_traditional_book(simple)
    assert not is_traditional_book(simple + '他說這個關係。')            # a few Traditional characters
    assert not is_traditional_book('')
    assert ordinary_terms({to_simplified(k): v for k, v in ORDINARY.items()}, simple, 'zh') == {}


def test_kept_traditional_ordinary_words_are_worth_a_look():
    from novel_translator.term_checks import looks_ordinary
    assert looks_ordinary('關係') and not looks_ordinary('关系') and not looks_ordinary('林雨晴')


def test_word_file_is_bundled():
    assert len(ordinary_words()) > 100_000


def test_traditional_book_gets_the_same_candidates_as_simplified():
    simp = '林雨晴低头说：“我们以后再说，这个问题没有关系。”\n他们来到青云门，周明轩从房间里走出来。\n' * 30
    trad = '林雨晴低頭說：“我們以後再說，這個問題沒有關係。”\n他們來到青雲門，周明軒從房間裡走出來。\n' * 30
    from novel_translator.zh_variants import to_simplified
    a, b = candidates(simp, 'zh'), candidates(trad, 'zh')
    assert [(to_simplified(k), v) for k, v in b] == a
    assert '林雨晴' in dict(b)
    assert all(k in trad for k, _ in b)
