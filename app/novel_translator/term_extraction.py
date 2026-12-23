"""Proper-name / recurring-term extraction for the confirmed glossary.

Only a frequency-ranked CANDIDATE LIST is sent to the model, never the novel's
prose. That keeps the request tiny and free of scene content (so it is not
blocked), while the model only has to decide which candidates are names,
places, organizations or recurring fictional terms and how to write them in
Korean. The user reviews the result before it is used.
"""
from __future__ import annotations
import json
import re
from collections import Counter
from .zh_variants import is_traditional_book, to_simplified

# Very common Chinese function/content characters that rarely start or end a name.
_ZH_STOP = set('的了是在我你他她它们这那不一有和就也都而着过说道很没吗呢吧啊么要会能可去来到上下中大小个对把被让给从向又还只再已与及或但却并就所以因为如果虽然自己什么怎么这么那么时候现在今天一个没有知道看到出来起来已经')
# Particles that never occur inside a name.
_ZH_PARTICLE = set('的了着过吗呢吧啊么地得和把被让给')
# A name before an honorific: 2+ kanji (佐藤さん) or 2+ katakana (アリスさん). One kanji is
# almost always an ordinary word (お兄さん, 皆さん, 同様, 異様, 彼氏, 王様, 神様).
_JA_HONORIFIC = re.compile(r'((?<![一-龥々])[一-龥々]{2,8}|(?<![ァ-ヴー])[ァ-ヴ][ァ-ヴー]{1,15})(?:さん|くん|君|ちゃん|様|さま|先輩|先生|殿|氏)')
# Katakana names may be long and joined with ・ or ＝ (アリシア・フォン・ローゼンベルク).
_KATAKANA = re.compile(r'[ァ-ヴ][ァ-ヴー・＝]{1,31}')
# Capitalized name words, incl. McGonagall, MacLeod, O'Brien, D'Artagnan, accented letters
# (Zoë, Renée, José, Łukasz, Søren) and an inner capital (DeShawn, LeBron, DiCaprio); up to
# three in a row. Before v2.5.4 only A-Z/a-z counted, so Zoë came out as "Zo" and DeShawn as "De".
_EN_U = "A-Z\u00C0-\u00D6\u00D8-\u00DE\u0100-\u017F"
_EN_L = "a-z\u00DF-\u00F6\u00F8-\u00FF\u0100-\u017F"
_EN_AP = "'\u2019"
_EN_WORD = (rf"(?:(?:Mc|Mac|O[{_EN_AP}]|D[{_EN_AP}])?[{_EN_U}][{_EN_L}]+(?:[{_EN_U}][{_EN_L}]+)?"
            rf"(?:[-{_EN_AP}][{_EN_U}]?[{_EN_L}]+)?)")
_EN_NAME_SEQ = re.compile(rf"(?<![{_EN_U}{_EN_L}{_EN_AP}])(?:{_EN_WORD})(?:[ ](?:{_EN_WORD})){{0,2}}")
# A proper name with "of (the)" inside: Order of the Silver Hand, Bank of England.
_EN_OF_NAME = re.compile(rf"(?<![{_EN_U}{_EN_L}{_EN_AP}])(?:{_EN_WORD})(?:[ ](?:{_EN_WORD})){{0,2}}"
                         rf" of(?: the)? (?:{_EN_WORD})(?:[ ](?:{_EN_WORD})){{0,2}}")
_EN_CAPS = re.compile(rf"(?<![{_EN_U}{_EN_L}{_EN_AP}])[{_EN_U}]{{2,}}(?![{_EN_U}{_EN_L}{_EN_AP}])")
_EN_LOWER_WORD = re.compile(rf"(?<![{_EN_U}{_EN_L}{_EN_AP}-])[{_EN_L}][{_EN_L}{_EN_AP}-]*")
_EN_TITLE_BEFORE = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|St|Prof|Capt|Col|Gen|Lt|Sgt)\.$")
_EN_TITLES = {'Mr','Mrs','Ms','Dr','St','Prof','Capt','Col','Gen','Lt','Sgt','Lord','Lady','Sir','Dame','Miss','Mister','Master','Madam','Madame','King','Queen','Prince','Princess','Duke','Duchess',
              'Count','Countess','Baron','Captain','Professor','Doctor','Father','Mother','Uncle','Aunt','Saint','General','Colonel'}
_EN_CALENDAR = {'January','February','March','April','May','June','July','August','September','October','November','December',
                'Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday','Christmas','Easter'}
_EN_CAP = re.compile(r"(?<![.!?\"“]\s)(?<!^)\b([A-Z][a-z]{2,}(?:\s[A-Z][a-z]{2,}){0,2})\b", re.M)
_EN_COMMON = {'The','This','That','There','Then','They','Their','What','When','Where','Which','While','With','Will','Would',
              'Could','Should','Have','Has','Had','His','Her','Him','She','And','But','For','Not','You','Your','Yes','Well',
              'Now','Just','Even','Still','After','Before','Because','Maybe','Perhaps','Chapter','Mister','Miss','Mrs','Lord','Lady','Sir'}


# Ordinary vocabulary that frequency counting picks up but that is never a name.
# (A glossary entry forces one Korean rendering everywhere, so a common word there
# would make every occurrence wooden: 公司 -> 회사 even where 직장/업체 fits better.)
COMMON_WORDS = set('''
公司 学校 医院 老师 先生 小姐 同学 朋友 妈妈 爸爸 父亲 母亲 哥哥 姐姐 弟弟 妹妹 儿子 女儿 丈夫 妻子 老公 老婆 孩子 男人 女人
东西 时间 事情 问题 地方 声音 眼睛 身体 手机 电话 房间 门口 外面 里面 晚上 早上 今天 明天 昨天 现在 以后 以前 一下 一点 一直
已经 还是 可是 但是 因为 所以 如果 虽然 然后 突然 终于 似乎 好像 应该 可能 知道 觉得 看见 听到 开始 回来 出来 进来 起来 下来
山庄 别墅 小区 庄园 学院 大学 中学 公司里 酒吧 会所 宾馆 卧室 客厅 浴室 厨房 阳台
工作 生活 世界 社会 国家 城市 学生 老板 经理 总裁 警察 医生 护士 司机 客人 大家 自己 别人 他们 她们 我们 你们 什么 怎么 这样
那样 这里 那里 这个 那个 一个 两个 没有 不是 就是 还有 只是 心里 脸上 嘴里 手上 床上 桌上 车上 办公室 电梯 酒店 饭店 公寓
先輩 先生 学校 会社 部屋 時間 今日 明日 昨日 自分 彼女 彼氏 友達 家族 仕事 世界 本当 大丈夫 気持ち 毎日
'''.split())
# English words that are never a name or a term, in any book: pronouns, their contractions
# (He's, We're, That's) and exclamations built on God/Lord/Jesus (Oh God, My God). A small
# analysis model may still answer them as terms; a glossary entry would then force "He's ->
# \uadf8\ub294" or "My God -> \ub9c8\uc774 \uac13" into every sentence. They are dropped from the extraction.
_EN_PRONOUNS = frozenset('''i me my mine myself he him his himself she her hers herself it its itself
we us our ours ourselves they them their theirs themselves you your yours yourself yourselves
this that these those there here who whom whose what which'''.split())
# Closed-class words (articles, prepositions, conjunctions, auxiliaries, question words,
# number words) and one-word interjections. Capitalized at the start of a sentence or a
# line of dialogue they turned up as "names" in real novels (If, In, As, To, Why, Oh).
# Words that can also be a name (Will, May, Grace, Rose) are NOT here.
_EN_CLOSED = frozenset('''a an the some any every each all both either neither none another such
of in on at to for by with from into onto upon about above below over under after before since until till
through throughout during without within among amongst between against toward towards across behind beyond near
off out up down around along beside besides inside outside
and or nor but so yet if though although because unless while whilst whereas whether than as
how why when where whatever whenever wherever however whoever whichever then thus hence
also only just even still too very not never always often once twice again soon later almost already ever
is are was were be been being am do does did done doing have has having had can could shall should would might must
let lets one two three four five six seven eight nine ten first second third
oh ohh ooh ah ahh aah uh uhh er erm hmm hm hmph huh eh heh haha hah wow whoa woah ugh urgh ow ouch oops whoops
shh psst hey yeah yep yup nope yes okay ok alright damn dammit dang darn shit fuck fucking gosh geez jeez gee
yay hooray alas aw aww mm mmm mhm aha ahem bah pfft tsk well please thanks
duh argh arrgh aargh arg eww ew gah meh yikes phew whew ugh blah nah yeh ya geez oops
hello hi goodbye bye amen hark aye nay except moreover furthermore nevertheless nonetheless meanwhile anyway
indeed therefore otherwise instead rather perhaps maybe suddenly finally certainly surely probably actually really
everyone everybody everything nobody nothing nowhere someone somebody something somewhere anyone anybody anything anywhere'''.split())
_EN_CONTRACTION = re.compile(r"(?:i|he|she|it|we|they|you|that|there|here|who|what|where|when|why|how|this|let)"
                             r"['\u2019](?:s|d|ll|re|ve|m)|[a-z]+n['\u2019]t", re.I)
_EN_EXCLAMATION = re.compile(r"(?:(?:oh|o|ah|my|oh my|oh dear|oh good|good|dear|thank|thank you|for|by|great|sweet|holy|"
                             r"oh sweet|good lord|lord)\s+(?:god|gods|lord|jesus|christ|heavens|heaven|gosh|goodness)"
                             r"|jesus christ|god ?damn(?:it)?|goddammit|god almighty|good[- ]?(?:bye|by|day|night|morning|evening|afternoon))", re.I)

# English words that are usually not names: gods, family and address words, endearments
# (God, Son, Boy, Sis, Bro, Sister, Dear, Honey). Before v2.5.5 they were kept and shown
# light red; stronger models answered them as names in almost every book, and a glossary
# entry forces one Korean word (Sister -> \uc5b8\ub2c8) on every use, so the extraction now
# leaves them out (an entry the user typed in is kept and only shown light red). Never
# stored in the shared glossary on their own.
_EN_DOUBTFUL = frozenset('''god gods lord jesus christ son sons boy boys girl girls sis bro bros brother brothers sister sisters
mom mommy mum mummy mother dad daddy father papa mama ma pa baby babe honey sweetheart darling dear dearest dearie
kid kids man dude buddy sir madam ma'am lady gentleman master
aunt auntie aunty uncle grandma grandpa granny gran grandmother grandfather cousin nephew niece
wife husband hubby wifey daughter daughters sweetie sweety hon pal mate bestie lad lass laddie lassie
mister miss missus mrs mr ms
ha um no hell'''.split())   # ha / um: Korean surnames \ud558 \u00b7 \uc5c4; Dr. No; Hell as a place
# Titles on their own are address words; with a name (Mr Son, Mrs. March) they are a name.
_EN_TITLE_WORDS = frozenset('mister miss missus mrs mr ms'.split())
# Words that only add to an address (My Dear, Big Brother, Little Sis, Young Master, Old Man).
_EN_ADDRESS_MOD = frozenset('''my our dear dearest big little old young sweet oh baby elder younger eldest youngest
second third fourth fifth'''.split())


def _en_key(source: str) -> str:
    return re.sub(r'\s+', ' ', str(source or '').strip().replace('\u2019', "'")).lower()


def is_never_term(source: str) -> bool:
    """An English pronoun, contraction or God-exclamation: never a glossary term."""
    s = str(source or '').strip()
    if not s or not re.fullmatch(r"[A-Za-z'\u2019 .!,-]+", s):
        return False
    k = _en_key(s).strip(' .!,')
    return (k in _EN_PRONOUNS or k in _EN_CLOSED or bool(_EN_CONTRACTION.fullmatch(k))
            or bool(_EN_EXCLAMATION.fullmatch(k)))


# Chinese / Japanese endearments, second-person words and addresses whose Korean depends on
# who says them (娘子: 부인 · 아가씨 · 여보; 主人: 주인 · 주인님 · 남편; 旦那様: 서방님 · 나리 · 주인어른).
# Like Dear / Honey in English they are not names, and one fixed Korean word would be wrong in
# half the book. Titles with one meaning (陛下 폐하, 掌门 장문인, 师父 사부, 師匠 스승, 前辈 선배)
# stay terms. Family words (哥哥, 姐姐, お兄ちゃん) were already left out by is_address_term.
_CJK_ADDRESS = frozenset('''宝贝 宝贝儿 宝宝 亲爱的 心肝 美人 娘子 相公 夫君 官人 夫人 太太 老爷 主人 公子
あなた 貴方 あんた アンタ お前 おまえ 貴様 てめえ きみ ダーリン ハニー お嬢様 お嬢さん 坊ちゃん 坊っちゃん
ご主人様 主人様 旦那様 旦那 奥様 奥さん'''.split())


def is_doubtful_term(source: str) -> bool:
    """A family/address word or endearment that is almost never a name: English (Sister, Bro,
    Dear, Honey, alone or with words that only add to it: My Dear, Big Brother, Young Master)
    and Chinese / Japanese (宝贝, 亲爱的, 娘子, 主人, あなた, ダーリン, 旦那様)."""
    s = str(source or '').strip()
    if s in _CJK_ADDRESS:
        return True
    if not s or not re.fullmatch(r"[A-Za-z'\u2019]+(?:[ .][A-Za-z'\u2019]+){0,3}\.?", s):
        return False
    words = [w for w in _en_key(s).replace('.', ' ').split() if w]
    if len(words) == 1:
        return words[0] in _EN_DOUBTFUL
    heads = [w for w in words if w not in _EN_ADDRESS_MOD]
    if not heads:                                   # My Dear, My Dearest
        return any(w in _EN_DOUBTFUL for w in words)
    return (bool(heads) and all(w in _EN_DOUBTFUL and w not in _EN_TITLE_WORDS for w in heads)
            and len(heads) < len(words))


_EN_PREFIX_KEEP = frozenset({'the', 'a', 'an', 'of'})   # The Count, The Shire: part of the term


def function_word_prefix(source: str, names) -> bool:
    """"As Alan", "So Alan", "And Susan", "Oh Alan": a word from the start of a sentence glued
    to a name that is already in the list. Not a different person, and not a term (the window
    "한글 이름 겹침 확인" showed them as Alan · As Alan · So Alan). A name whose first word only
    looks like one (So Ji-sub) is kept unless its rest is a name of its own in the list."""
    s = str(source or '').strip()
    if ' ' not in s or not re.fullmatch(r"[A-Za-z'\u2019 .\-\u00C0-\u017F]+", s):
        return False
    first, rest = s.split(' ', 1)
    k = _en_key(first).strip('.,')
    if k in _EN_PREFIX_KEEP or not (k in _EN_CLOSED or k in _EN_PRONOUNS):
        return False
    rest = rest.strip()
    return bool(rest) and rest in set(names or ())


_CJK_IN_KOREAN = re.compile(r'[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]')
_HANGUL = re.compile(r'[가-힣]')


def _top(counter: Counter, limit: int, min_count: int) -> list[tuple[str, int]]:
    return [(k, v) for k, v in counter.most_common() if v >= min_count][:limit]


_ZH_VERB_END = set('说道问笑喊叫骂答叹哭看想走')
# v2.8.0.4: the rest of the 头 / 手 / 身 narration verbs of the same family as 点头 / 摇头 were
# missing, so a name glued to one of them (林辰低头, 许晴回头, 林辰伸手) passed as a candidate and,
# counting as often as the name itself, then replaced the name in the list.
_ZH_ACTION = ('点头', '摇头', '低头', '回头', '抬头', '转头', '扭头',
              '伸手', '挥手', '摆手', '招手', '转身', '起身',
              '低声', '大声', '皱眉', '笑着', '看着', '看向', '冷冷', '淡淡', '轻轻', '忍不住')
_ZH_ACTION_HEAD = {a[0] for a in _ZH_ACTION} - set('大')   # 白颖低(声), 老王点(头)
_ZH_NAME_PREFIX = set('小大老阿')   # 小雪, 老王, 阿强: name prefixes that are otherwise stop characters
# A name right before a speech/action verb (林雨说, 白颖笑道) is a strong signal.
_ZH_SPEECH_AFTER = re.compile(r'([一-龥]{2,4})(?=(?:笑着|冷冷|淡淡|轻轻|低声|大声|忍不住)?(?:说|道|问|笑|喊|叫|骂|答|叹|哭|看着|看向|点头|摇头|皱眉))')


def candidates(text: str, lang: str, limit: int = 300) -> list[tuple[str, int]]:
    """Frequency-ranked candidate strings (no prose) for the given source language."""
    text = text or ''
    if lang == 'zh':
        counts: Counter = Counter()
        # The lists above are written in Simplified characters. A Traditional book (關係, 們來,
        # 低頭) passed them all, and ordinary words filled the candidate list. The comparison is
        # made in Simplified characters; the candidate itself keeps the characters of the book.
        # A Simplified book takes exactly the path it always took.
        plain_text = to_simplified(text).replace('著', '着') if is_traditional_book(text) else text
        if len(plain_text) != len(text):
            plain_text = text
        for m in re.finditer(r'[一-龥]{2,}', text):
            orig, run = m.group(0), plain_text[m.start():m.end()]
            # Characters belonging to an ordinary word (公司, 老师 …) never start a name candidate:
            # this drops 公司 itself and fragments around it (公司里, 在公司, 司里).
            covered = set()
            for n in (2, 3):
                for i in range(len(run) - n + 1):
                    if run[i:i + n] in COMMON_WORDS:
                        covered.update(range(i, i + n))
            for n in (2, 3, 4):
                for i in range(len(run) - n + 1):
                    gram = run[i:i + n]
                    first_ok = gram[0] not in _ZH_STOP or (gram[0] in _ZH_NAME_PREFIX and n <= 3)
                    if not first_ok or gram[-1] in _ZH_STOP or gram[-1] in _ZH_VERB_END or any(ch in _ZH_PARTICLE for ch in gram) \
                            or any(a in gram for a in _ZH_ACTION) or gram[-1] in _ZH_ACTION_HEAD:
                        continue
                    if covered.intersection(range(i, i + n)):
                        continue
                    counts[orig[i:i + n]] += 1
        for m in _ZH_SPEECH_AFTER.finditer(plain_text):
            g = text[m.start(1):m.end(1)]
            for n in (2, 3, 4):   # the name is the tail of the run before the verb
                if len(g) >= n and g[-n:] in counts:
                    counts[g[-n:]] += 2
        top = _top(counts, limit * 4, 6)
        # Drop a shorter gram that is almost always part of one longer gram (keep the longer name).
        longer = {k: v for k, v in top if len(k) >= 3}
        out = []
        for k, v in top:
            if any(len(t) > len(k) and k in t and tv >= v * 0.8 for t, tv in longer.items()):
                continue
            out.append((k, v))
        return out[:limit]
    if lang == 'ja':
        counts = Counter()
        for m in _JA_HONORIFIC.finditer(text):
            counts[m.group(1)] += 3          # strong name signal
        for m in _KATAKANA.finditer(text):
            counts[m.group(0)] += 1
        for run in re.findall(r'[一-龥々]{2,4}', text):
            counts[run] += 1
        for w in COMMON_WORDS:
            counts.pop(w, None)
        return _top(counts, limit, 4)
    if lang == 'en':
        return _en_candidates(text, limit)
    return []


# Ordinary words that are also common first names: kept out of a name's edges as before
# ("Will you ..."), but counted as a name too when capitalized inside a sentence (Will).
_EN_NAME_ALSO_WORD = frozenset({'Will'})
_EN_EXTRA_MAX = 60   # names found only by the v2.5.4 rules, on top of the usual list


def _en_possessive(word: str) -> str:
    """Emily's / Emily’s -> Emily (the same person, counted once)."""
    for tail in ("'s", "\u2019s"):
        if word.endswith(tail) and len(word) > len(tail) + 1:
            return word[:-len(tail)]
    return word


_EN_OF_HINT = re.compile(r" of (?:the )?[A-Z]")
_EN_CAP_WORD = re.compile(rf"(?<![{_EN_U}{_EN_L}{_EN_AP}])[{_EN_U}][{_EN_L}]+(?:[{_EN_AP}][{_EN_L}]+)?(?![{_EN_U}{_EN_L}])")
_EN_CAP_AT_START = re.compile(r"(?:^|[.!?\"\u201c\u201d\u2019\u2018'\n:;\u2014\u2026*(\[])[ \t\u3000]*"
                              rf"([{_EN_U}][{_EN_L}]+(?:[{_EN_AP}][{_EN_L}]+)?)(?![{_EN_U}{_EN_L}])", re.M)
# Drawn-out interjections and sounds: Oooh, Awww, Duuuuh, Hmmm, Arrrgh (no name has a letter
# three times in a row).
_EN_DRAWN_OUT = re.compile(r'([a-z])\1\1', re.I)


_STATS_CACHE: list = [None, None]


def en_word_stats(text: str) -> tuple[Counter, Counter]:
    key = (len(text or ''), hash(text or ''))
    if _STATS_CACHE[0] == key:
        return _STATS_CACHE[1]
    stats = _en_word_stats(text)
    _STATS_CACHE[0], _STATS_CACHE[1] = key, stats
    return stats


def _en_word_stats(text: str) -> tuple[Counter, Counter]:
    """(lower-case word counts, counts of capitalized words INSIDE a sentence). A word the book
    writes in lower case at least as often as it capitalizes it inside a sentence is an ordinary
    word (People / people, Imagine / imagine, Luckily / luckily), whatever an analysis model
    answers. A sentence here also starts after a colon, a dash, an ellipsis or a quote mark, so
    chat lines ("Susan: Obviously …") do not count as inside a sentence."""
    t = (text or '').replace('\u2019', "'")
    low = Counter(_EN_LOWER_WORD.findall(t))
    total = Counter(_EN_CAP_WORD.findall(t))
    at_start = Counter(_EN_CAP_AT_START.findall(t))
    mid = Counter({w: n - at_start.get(w, 0) for w, n in total.items() if n > at_start.get(w, 0)})
    return low, mid


def en_ordinary_word(word: str, stats) -> bool:
    """One English word that is an ordinary word in THIS book (see en_word_stats), or a drawn-out
    interjection (Oooh, Awww). Names the book also uses as words keep working when the book
    capitalizes them inside sentences at least as often (Rose, Grace, Tiger); Will is always kept."""
    w = str(word or '').strip().replace('\u2019', "'")
    if not w or ' ' in w or not re.fullmatch(r"[A-Za-z\u00C0-\u017F'\-]+", w):
        return False
    if _EN_DRAWN_OUT.search(w):
        return True
    if w in _EN_NAME_ALSO_WORD or w.upper() == w:
        return False
    low, mid = stats
    n = low.get(w.lower(), 0); m = mid.get(w, 0)
    # More often in lower case than capitalized inside a sentence (a tie keeps the name: Rose
    # rose), or in lower case and almost never capitalized inside a sentence (Luckily, Most:
    # capitalized only where a sentence or a chat line starts).
    return (n >= 3 and n > m) or (n >= 1 and m < 2)


def _en_candidates(text: str, limit: int) -> list[tuple[str, int]]:
    """English candidates. Everything the earlier rules found is still found (in the same
    order, now with Emily's and EMILY counted as Emily); the names they missed are added
    after them: names only ever seen at the start of a sentence, Will, and names with "of
    (the)" inside. Closed-class words and interjections (If, In, Oh) are left out."""
    mid: Counter = Counter(); start: Counter = Counter()
    for m in _EN_NAME_SEQ.finditer(text):
        raw = m.group(0).split()
        owner = _en_possessive(raw[-1])
        named_title = owner != raw[-1] and len(raw) == 1 and (owner in _EN_TITLES or owner in _EN_CALENDAR)
        raw[-1] = owner
        words = list(raw)
        before = text[max(0, m.start() - 40):m.start()].rstrip()   # a short window: linear time on big files
        # A capitalized word that starts a sentence is a weak name signal ("Suddenly",
        # "Nothing"), unless a title stands before it ("Mr. Darcy", "Dr. Watson").
        at_start = (not before and m.start() < 40) or (bool(before) and before[-1] in '.!?"“”’\n')
        titled = at_start and bool(_EN_TITLE_BEFORE.search(before))   # only matters at a start
        if not at_start and raw[0] in _EN_NAME_ALSO_WORD and not any(w in _EN_CALENDAR for w in raw):
            also = list(raw)
            while len(also) > 1 and also[-1] in _EN_COMMON:
                also = also[:-1]
            mid[' '.join(also)] += 1           # "Later, Will smiled" / "Will Turner"
        if named_title:
            # "the Count's castle", "Mrs. March's house": a title or month word with a
            # possessive is used as a name (before v2.5.4 it was kept as "Count's").
            (start if at_start and not titled else mid)[owner] += 1
            continue
        while words and (words[0] in _EN_COMMON or words[0] in _EN_TITLES):
            words = words[1:]            # "Lord Voldemort" -> "Voldemort", "Miss Bennet" -> "Bennet"
        while words and words[-1] in _EN_COMMON:
            words = words[:-1]
        if not words or any(w in _EN_CALENDAR for w in words):
            continue
        if len(words) == 1 and len(raw) > 1 and is_never_term(words[0]) and raw[0] in _EN_TITLES:
            words = raw                  # "Doctor Who": the title is part of the name here
        name = ' '.join(words)
        (start if at_start and not titled and len(raw) == len(words) else mid)[name] += 1
    # Shouted forms count for the name (EMILY! -> Emily).
    caps = Counter(_EN_CAPS.findall(text))
    if caps:
        for k in list(mid):
            if ' ' not in k and k.upper() in caps and k.upper() != k:
                mid[k] += caps[k.upper()]
    stats = en_word_stats(text)
    # Sentence-start occurrences count only for names also seen inside a sentence. Ordinary
    # words of this book (People, Imagine, Luckily, Oooh) are left out: a strong analysis
    # model answered almost every candidate it was given as a term.
    counts = Counter({k: mid[k] + start.get(k, 0) for k in mid if not is_never_term(k) and not en_ordinary_word(k, stats)})
    base = _top(counts, limit, 3)
    have = {k for k, _ in base}
    extra: Counter = Counter()
    # A capitalized word met only at the start of sentences ("Harper nodded.") is a name when
    # the book never writes it in lower case: "Suddenly" also appears as "suddenly".
    lower = stats[0]
    for k, n in start.items():
        if k in counts or k in have or n < 3 or is_never_term(k) or len(k) < 3 or en_ordinary_word(k, stats):
            continue
        if any(w.lower() in lower or w in _EN_COMMON or w in _EN_TITLES for w in k.split()):
            continue
        if '-' in k and is_never_term(k.split('-', 1)[0]):
            continue                     # To-morrow, By-and-by, Good-night
        rest = k.split(' ', 1)[1] if ' ' in k else ''
        if rest and (rest in counts or rest in start):
            continue                     # "Tell DeShawn", "Ask José": a verb before a known name
        extra[k] = n
    # "Order of the Silver Hand", "Bank of England": one name, not two pieces.
    # Only paragraphs with " of " before a capital letter can hold such a name: running the
    # pattern on those alone keeps a 17 MB book fast.
    of_text = '\n'.join(ln for ln in text.split('\n') if _EN_OF_HINT.search(ln))
    for m in _EN_OF_NAME.finditer(of_text):
        words = m.group(0).split()
        while words and (words[0] in _EN_COMMON or words[0] in _EN_TITLES):
            words = words[1:]
        while words and words[-1] in _EN_TITLES:
            words = words[:-1]
        name = ' '.join(words)
        if (name and ' of ' in name and not name.startswith('of ') and not re.search(r' (?:of|the)$', name)
                and name not in have):
            extra[name] += 1
    extra = Counter({k: v for k, v in extra.items() if v >= 3})
    return base + _top(extra, _EN_EXTRA_MAX, 3)


EN_RULES = (
    ' FOR THIS ENGLISH NOVEL: a capitalized word is not a name by itself. Never select pronouns or contractions '
    '(He, It, We, He\'s, We\'re, That\'s), interjections and exclamations (Oh, Ah, Hmm, Wow, Hey, Oh God, My God), '
    'question words, conjunctions or prepositions (If, Why, How, As, At), or ordinary words capitalized at the start '
    'of a sentence (Suddenly, Nothing, Come). Do select every character name, surname, nickname, place and organization, '
    'including names that are also ordinary words when the novel uses them as names (Will, Grace, Rose, Hope). '
    'Write each name completely in Hangul by its English pronunciation: Emily -> 에밀리, never 엠ily or a mix of Hangul '
    'and Latin letters. Different source spellings are different people unless they are clearly one name: give them '
    'different Korean renderings that follow the spelling (Susan -> 수전, Suzanne -> 수잔). A first name and the full name of the same '
    'person share the first name (Emily -> 에밀리, Emily Clarke -> 에밀리 클라크).'
)
# Ask once more for names that came back half converted or with one Korean for two spellings.
EN_REPAIR_SYSTEM = (
    'You fix Korean renderings of English names in a translation glossary. Return ONLY a JSON object mapping each '
    'source name to its corrected Korean rendering. Rules: write the whole name in Hangul by its English pronunciation '
    '(Emily -> 에밀리, never 엠ily); names listed together in a GROUP are different people with different spellings and '
    'must get DIFFERENT Korean renderings that follow their spelling (Susan -> 수전, Suzanne -> 수잔). Names marked FIXED '
    'keep their Korean; give a new Korean only for the others, different from every FIXED one.'
)


def repair_prompt(half: dict[str, str], groups: list[tuple[str, list[str]]], fixed: dict[str, str]) -> tuple[str, str]:
    """(system, user) for the repair request: half-converted renderings and colliding names."""
    lines = []
    if half:
        lines.append('HALF CONVERTED (write fully in Hangul):')
        lines += [f'{k}\t{v}' for k, v in half.items()]
    for i, (ko, sources) in enumerate(groups, 1):
        lines.append(f'GROUP {i} (now all "{ko}"; must differ):')
        lines += [f'{s}\t{fixed[s]}\tFIXED' if s in fixed else f'{s}\t{ko}' for s in sources]
    return EN_REPAIR_SYSTEM, '\n'.join(lines) + '\n\nReturn the JSON object now.'


def prepare_candidates(source: str, lang: str, common: dict, current: dict, find=None):
    """(candidates for the model, shared-glossary entries found in this book, English
    glossary entries this book uses as ordinary words).

    Shared-glossary entries in this text are not copied into the book's glossary as they
    are: they go to the model as candidates too, and only those it confirms as names/terms
    of THIS book are added (with the shared rendering). `find` is the candidate finder
    (the window passes its own; defaults to candidates())."""
    from . import common_terms
    cands = (find or candidates)(source, lang)
    earlier = common_terms.hits(source, common, current)
    ordinary = set()
    if lang == 'en':
        stats = en_word_stats(source)
        earlier = {a: b for a, b in earlier.items() if not en_ordinary_word(a, stats)}   # junk stored by an older version
        ordinary = {a for a in current if en_ordinary_word(a, stats)}
    known = {k for k, _ in cands}
    # Only names already confirmed for this book count as the longer name: a frequent junk
    # candidate (小葵慢) must never hide a real shared name (小葵).
    earlier = _own_hits(source, earlier, set(current or {}))
    cands = cands + [(a, source.count(a)) for a in earlier if a not in known]
    return cands, earlier, ordinary


def _own_hits(source: str, earlier: dict, longer_names) -> dict:
    """Shared-glossary hits that occur often enough on their own (v2.7.4): a Chinese or
    Japanese entry found mostly inside a longer name of this book (雨晴 inside 林雨晴) is
    not pulled in as a candidate. Counted the way common_terms.hits counts."""
    from . import common_terms
    out = {}
    for a, b in (earlier or {}).items():
        a = str(a)
        longer = sorted((k for k in longer_names if isinstance(k, str) and len(k) > len(a) and a in k),
                        key=len, reverse=True)
        if not longer or a.isascii():
            out[a] = b
            continue
        rest = source
        for k in longer:
            rest = rest.replace(k, '\x00')
        if common_terms.present_in(rest, {a: b}):
            out[a] = b
    return out


def candidate_contexts(text: str, cands: list[tuple[str, int]], limit: int = 80, width: int = 45, stats=None) -> dict[str, str]:
    """One short line from the book for each English candidate that is also an ordinary word
    (Will, Grace, Come, Dear), so the model can tell a name from a word. Only for the local
    model: cloud engines get no prose, as before."""
    text = text or ''
    if not text:
        return {}
    lower = (stats or en_word_stats(text))[0]
    letters = re.compile(rf"[{_EN_U}{_EN_L}{_EN_AP}]")
    out: dict[str, str] = {}
    for k, _n in cands:
        if len(out) >= limit:
            break
        if ' ' in k or not (k.lower() in lower or is_doubtful_term(k)):
            continue
        # str.find instead of a regular expression over the whole book for every candidate
        # (v2.5.4 보완 2 took about 9 seconds on a 17 MB book, with the window frozen).
        best = None; pos = 0; seen = 0
        while seen <= 200:
            i = text.find(k, pos)
            if i < 0:
                break
            pos = i + 1
            j = i + len(k)
            if (i > 0 and letters.match(text, i - 1)) or (j < len(text) and (text[j].islower() or text[j] in "'\u2019")):
                continue                  # inside another word (Willow, Will's is fine as Will)
            seen += 1
            if best is None:
                best = i
            if re.match(r"[a-z,;] $", text[max(0, i - 2):i]):
                best = i; break           # a use inside a sentence says the most
        if best is None:
            continue
        a = max(0, best - width); b = min(len(text), best + len(k) + width)
        line = re.sub(r'\s+', ' ', text[a:b]).strip()
        if a > 0:
            line = line.split(' ', 1)[-1]
        if b < len(text):
            line = line.rsplit(' ', 1)[0]
        out[k] = line
    return out


def cjk_candidate_contexts(text: str, cands: list[tuple[str, int]], limit: int = 70, width: int = 16) -> dict[str, str]:
    """One short line from the book for each of the most frequent Chinese / Japanese
    candidates (v2.7.4), so the local model can tell a name from an ordinary word or a
    broken piece of a longer name. Like the English lines: for the local model only."""
    text = text or ''
    out: dict[str, str] = {}
    if not text:
        return out
    for k, _n in cands:
        if len(out) >= limit:
            break
        i = text.find(k)
        if i < 0:
            continue
        # prefer a use inside dialogue or narration with text on both sides
        a = max(0, i - width); b = min(len(text), i + len(k) + width)
        line = re.sub(r'\s+', ' ', text[a:b]).strip()
        if line:
            out[k] = line
    return out


def build_prompts(cands: list[tuple[str, int]], lang: str, name_policy: str = '', existing: dict | None = None,
                  earlier: dict | None = None, contexts: dict | None = None) -> tuple[str, str]:
    lang_name = {'zh': 'Chinese', 'ja': 'Japanese', 'en': 'English'}.get(lang, lang)
    system = (
        'You build a translation glossary for a professional Korean translator. '
        'You receive only a frequency-ranked list of strings extracted from a ' + lang_name + ' novel, not the novel itself. '
        'Select only personal names, nicknames, place names, organizations/sects/guilds, titles used as names, and terms '
        'particular to this novel (its named skills, items, ranks). Be complete: include EVERY character name in the list, main and minor, '
        'even common-sounding ones, given-name-only forms and nicknames (小雪, 阿强) as separate entries; a full novel usually has dozens. '
        'Real sects and places that recur (少林, 武当, 华山) may be selected so their Korean stays fixed. '
        'Do not select generic genre vocabulary that any reader of the genre knows (内功 internal energy, 丹田, 长老 elder, 弟子 disciple, '
        '剑气 sword energy, 江湖, 武林), nor descriptive phrases, idioms, adjectives or verbs. '
        'If a candidate is a broken piece of a longer name (阳明 from 欧阳明月), return the full name as it appears instead. '
        'Ignore ordinary vocabulary, grammar fragments, and broken substrings. '
        'Never select ordinary words even if frequent (e.g. 公司 company, 学校 school, 老师 teacher, 手机 phone, 会社, 先輩). '
        'Do not select forms of address or kinship words, alone or with a surname, a birth-order or a familiar prefix '
        '(哥哥, 姐姐, 阿姨, 嫂子, 二哥, 二姐, 老二, 老李, 郝叔, 王总, 李老师, お姉さん): their Korean depends on who speaks. '
        'These are examples; treat every similar word the same way. '
        'Give one natural Korean rendering for each selected string, consistent across related names (same surname, same reading system). '
        'Write every rendering entirely in Hangul: no Chinese characters or kana may remain, and render every character of the name '
        '(郝江化 -> 학강화 or 하오장화, never 郝장화). '
        'Missing a real name is worse than including a doubtful one: when unsure whether a string is a character\'s '
        'name, include it (address words and ordinary words are filtered out afterwards anyway). '
        'Return ONLY a JSON object mapping each selected source string to its Korean rendering. No commentary.'
    )
    rows = '\n'.join(f'{k}\t{v}' for k, v in cands)
    keep = ''
    if existing:
        keep = '\n\nALREADY CONFIRMED (do not change; stay consistent with these):\n' + '\n'.join(f'{a} => {b}' for a, b in list(existing.items())[:80])
    seen = ''
    if earlier:
        # Shared-glossary entries found in this text: the model decides whether each is a
        # name/term HERE (another book's 慢慢 "Manman" is the word "slowly" in most novels).
        seen = ('\n\nSEEN AS NAMES/TERMS IN THE USER\'S EARLIER BOOKS (also in the candidate list above). '
                'Select one only if, in this novel too, it is a name or recurring term by the usual meaning of the string; '
                'a string that is an ordinary word here (慢慢 slowly, 微微 slightly, 老太太 old lady, 小妹 little sister) is NOT selected. '
                'If selected, use exactly this Korean:\n' + '\n'.join(f'{a} => {b}' for a, b in list(earlier.items())[:200]))
    if lang == 'zh':
        system += ' Never select a single-character string.'
    if lang == 'en':
        system += EN_RULES
    ctx = ''
    if contexts and lang == 'en':
        ctx = ('\n\nEXAMPLE USE (one line from the novel, only for candidates that are also ordinary English words; '
               'use it to tell a name from a word):\n' + '\n'.join(f'{k}\t{v}' for k, v in contexts.items()))
    elif contexts:
        ctx = ('\n\nEXAMPLE USE (one short piece of the novel around each frequent candidate; use it to tell a name from an '
               'ordinary word or phrase, and to see the whole name when a candidate is only part of it):\n'
               + '\n'.join(f'{k}\t{v}' for k, v in contexts.items()))
    policy = f'\n\nNAME POLICY: {name_policy}' if name_policy else ''
    user = f'CANDIDATES (string<TAB>count):\n{rows}{keep}{seen}{ctx}{policy}\n\nReturn the JSON object now.'
    return system, user


# Hangul and Latin letters inside one word: a half-converted name (Emily -> 엠ily).
# Separate words are fine (Dr. 왓슨, J.K. 롤링).
_HALF_CONVERTED = re.compile(r'[가-힣][A-Za-z]|[A-Za-z][가-힣]')


def half_converted(korean: str) -> bool:
    return bool(_HALF_CONVERTED.search(korean or ''))


def _latin_from_source(source: str, korean: str) -> bool:
    """Latin letters a Chinese/Japanese source itself has (阿Q -> 아Q, A君 -> A군): written
    as in the source, not a half-converted name."""
    src = source or ''
    if not re.search(r'[\u3040-\u30ff\u3400-\u9fff]', src):
        return False
    runs = re.findall(r'[A-Za-z]+', korean or '')
    return bool(runs) and all(r.lower() in src.lower() for r in runs)


def _half_bad(source: str, korean: str) -> bool:
    return half_converted(korean) and not _latin_from_source(source, korean)


def valid_rendering(source: str, korean: str) -> bool:
    """A usable glossary rendering: Hangul (or a Latin name), no leftover Chinese/kana,
    no half-converted word (엠ily)."""
    k = (korean or '').strip()
    if not k or k == (source or '').strip() or _CJK_IN_KOREAN.search(k) or _half_bad(source, k):
        return False
    return bool(_HANGUL.search(k) or re.fullmatch(r"[A-Za-z][A-Za-z .'\-]*", k))


class GlossaryParseError(ValueError):
    """The model answered, but no JSON object could be read from the answer."""


_SRC_KEYS = ('source', 'original', 'term', 'name', 'src', 'chinese', 'japanese', 'english', '원문', '중국어', '일본어', '영어', '이름')
_KO_KEYS = ('korean', 'ko', 'translation', 'rendering', 'target', 'hangul', '한국어', '번역', '표기', '한글')
_PAREN = re.compile(r'\s*[(（\[［]([^)）\]］]*)[)）\]］]')


def _clean_rendering(v: str) -> str:
    """진란(秦岚) -> 진란 · Qin Lan (진란) -> 진란: a note in brackets is not part of the rendering."""
    v = str(v or '').strip()
    inner = [m.group(1).strip() for m in _PAREN.finditer(v)]
    outside = _PAREN.sub('', v).strip()
    if _HANGUL.search(outside) or not inner:
        return outside
    hangul = [x for x in inner if _HANGUL.search(x) and not _CJK_IN_KOREAN.search(x)]
    return hangul[0] if hangul else outside


def _answer_pairs(node, out: list):
    """Every (source, Korean) pair in a JSON answer, whatever its shape: a mapping, a list of
    {"source": .., "korean": ..} items, mappings grouped by kind, or {"林雨": {"korean": ..}}."""
    if isinstance(node, list):
        for x in node:
            _answer_pairs(x, out)
        return
    if not isinstance(node, dict):
        return
    low = {str(k).strip().lower(): v for k, v in node.items()}
    src = next((low[k] for k in _SRC_KEYS if isinstance(low.get(k), str)), None)
    ko = next((low[k] for k in _KO_KEYS if isinstance(low.get(k), str)), None)
    if src and ko:
        out.append((src, ko)); return
    for k, v in node.items():
        if isinstance(v, str):
            out.append((str(k), v))
        elif isinstance(v, dict):
            inner = {str(a).strip().lower(): b for a, b in v.items()}
            ko2 = next((inner[a] for a in _KO_KEYS if isinstance(inner.get(a), str)), None)
            if ko2 is not None:
                out.append((str(k), ko2))
            else:
                _answer_pairs(v, out)
        elif isinstance(v, list):
            _answer_pairs(v, out)


def _top_json(raw: str):
    """The outermost JSON values in the text (object or list)."""
    dec = json.JSONDecoder(); i = 0; found = []
    while i < len(raw):
        j = min([x for x in (raw.find('{', i), raw.find('[', i)) if x >= 0], default=-1)
        if j < 0:
            break
        for candidate in (raw[j:], re.sub(r',\s*([}\]])', r'\1', raw[j:])):
            try:
                obj, end = dec.raw_decode(candidate)
            except ValueError:
                continue
            found.append(obj); i = j + end; break
        else:
            i = j + 1
    return found


# Kinship addresses after a name depend on who speaks: 丹丹姐 is "단단 누나" from a man and
# "단단 언니" from a woman (哥 형/오빠 likewise). A glossary entry is a fixed rendering for
# every speaker, so such an entry keeps only the name; the address is left to the context.
_ZH_ADDRESS = ('姐姐', '哥哥', '妹妹', '弟弟', '姐', '哥', '妹', '弟')
_JA_ADDRESS = ('お姉ちゃん', 'お兄ちゃん', '姉ちゃん', '兄ちゃん', '姉さん', '兄さん', '姉様', '兄様', '姉', '兄')
_KO_ADDRESS_END = re.compile(r'^(?P<name>.*?[가-힣A-Za-z])\s*(?:언니|누나|누님|오빠|오라버니|형님|형|여동생|남동생|동생|아우)$')


# Address words alone (老姨, 姨姐, 李哥, 小妹, 阿姨, 二舅妈, お姉さん) are not names: who says them
# decides the Korean (이모 · 처제 · 언니 …), and as a fixed entry they become pseudo-names
# read out in hanja sounds (노이, 이저, 이가). The extraction leaves them to the context.
# Strong kinship characters make an address on their own; weak ones also end real names
# (杜十娘, 红娘, 周公, compound surnames 公孙 · 长孙) and count only next to a strong one (伯母, 叔父).
_ZH_KIN_STRONG = set('姐哥妹弟姨姑舅叔伯婶嫂爷奶妈爸爹兄')
_ZH_KIN_WEAK = set('娘公母父夫妻婆孙婿侄甥')
_ZH_KIN = _ZH_KIN_STRONG | _ZH_KIN_WEAK
_ZH_ADDRESS_WORDS = {'大娘', '婆婆', '公公', '岳父', '岳母', '娘亲', '老娘', '妈咪', '爹地', '媳妇', '闺女', '老幺'}
_ZH_KIN_PREFIX = set('老小大阿二三四五六七八九十表堂亲干后继')
_JA_KIN = {'姉', '兄', '妹', '弟', '母', '父', '叔母', '叔父', '伯母', '伯父', '祖母', '祖父', '婆', '爺', '義姉', '義兄', '義母', '義父'}
_JA_KIN_KANA = {'ママ', 'パパ', 'おばさん', 'おじさん', 'おばあさん', 'おじいさん', 'おばあちゃん', 'おじいちゃん', 'ねえさん', 'にいさん'}


def is_address_term(source: str) -> bool:
    """A source that is only a kinship/address word, optionally after an order or
    familiarity prefix (老 · 小 · 二 · 表 …) and/or a one-character surname (李哥, 王小妹)."""
    s = str(source or '').strip()
    if not s or len(s) > 6:
        return False
    if s in _JA_KIN_KANA or s in _ZH_ADDRESS_WORDS:
        return True
    if len(s) >= 2 and s.endswith('子') and s[-2] in _ZH_KIN and is_address_term(s[:-1]):
        return True       # 嫂子 · 婶子 · 舅子 · 小姑子: a kinship word with the familiar 子
    if re.fullmatch(r'老[一-龥]', s):
        return True       # 老二 · 老大 (birth order), 老李 · 老王 (surname): who calls decides 둘째 · 이 씨 · 여보
    core = s[1:] if s.startswith('お') else s
    for suffix in ('さん', 'ちゃん', 'さま', '様', 'くん'):
        if core.endswith(suffix) and len(core) > len(suffix):
            core = core[:-len(suffix)]
            break
    if core in _JA_KIN or core in _JA_KIN_KANA:
        return True
    if not re.fullmatch(r'[一-龥]+', s):
        return False
    i = len(s)
    while i > 0 and s[i - 1] in _ZH_KIN:
        i -= 1
    if i == len(s) or not any(c in _ZH_KIN_STRONG for c in s[i:]):
        return False                      # no kinship word at the end (杜十娘, 周公, 公孙 are names)
    rest = [c for c in s[:i] if c not in _ZH_KIN_PREFIX]
    return len(rest) <= 1                 # nothing, a prefix, or a bare surname before it


def split_address(source: str, korean: str, bases=None) -> tuple[str, str] | None:
    """(name, Korean name) when an entry is a name plus a kinship address that the
    Korean also renders (丹丹姐 = 단단 언니 -> 丹丹 = 단단); None otherwise.
    A transliterated name that only ends in such a character (李小妹 = 이소매) is kept."""
    src = str(source or '').strip(); ko = str(korean or '').strip()
    suffix = next((x for x in _ZH_ADDRESS + _JA_ADDRESS if src.endswith(x)), '')
    if not suffix:
        return None
    base = src[:-len(suffix)].rstrip('・ ')
    if len(suffix) == 1 and re.fullmatch(r'[一-龥]+', src) and base[-1:] in _ZH_KIN_PREFIX:
        # 宋大哥 · 林二姐 · 王小妹: the address is 大哥 / 二姐 / 小妹 and only the surname is left
        # (v2.7.53: 宋大哥 had become the name "宋大 = 송대").
        base = base[:-1]
    if len(base) < 2:
        return None          # 姐姐 itself, or a bare surname (林姐): nothing safe to keep
    m = _KO_ADDRESS_END.match(ko)
    if m:
        name = m.group('name').strip()
        spaced = ko[len(m.group('name')):][:1].isspace()
        if not spaced and len(re.findall(r'[가-힣]', name)) < 2:
            return None          # 이형: one syllable left, more likely a name than name+address
        return base, name
    # The address read out instead of translated: 丹丹姐 = 단단저 (hanja) or 단단지에 (Chinese
    # sound). Either the Korean has one syllable per character, or it ends in a known reading.
    flat = ko.replace(' ', '')
    # 李小妹 / 王小妹: the suffix belongs to 小妹 (a kinship word), not to a name before it.
    # 妹 / 弟 also end real given names (招弟, 春妹): read out, they are split only when the
    # bare name is known on its own (`bases`, e.g. the candidate list). 姐 / 哥 almost never are.
    if bases is not None and suffix[0] in '妹弟' and base not in bases:
        return None
    if re.fullmatch(r'[가-힣]+', flat) and base[-1] not in _ZH_KIN_PREFIX and base[-1] not in _ZH_KIN:
        # One Hangul syllable per Chinese character (hanja reading); Japanese is not 1:1.
        if re.fullmatch(r'[一-龥]+', src) and len(flat) == len(src):
            name = flat[:len(flat) - len(suffix)]
            return (base, name) if len(name) >= 1 else None
        for reading in _ADDRESS_READINGS.get(suffix, ()):
            if flat.endswith(reading) and len(flat) - len(reading) >= 2:
                return base, ko.rstrip()[:len(ko.rstrip()) - len(reading)].rstrip()
    return None


# How an address suffix comes out when it is read rather than translated (hanja / Chinese / Japanese sound).
_ADDRESS_READINGS = {
    '姐': ('지에', '저', '자', '제', '쩨'), '姐姐': ('지에지에', '저저', '제제'),
    '哥': ('거', '가', '꺼'), '哥哥': ('거거', '가가'),
    '妹': ('메이', '매', '메'), '妹妹': ('메이메이', '매매'),
    '弟': ('디', '제', '띠'), '弟弟': ('디디', '제제'),
    '姉さん': ('네상', '네에상', '자상'), '兄さん': ('니상', '니이상', '형상'),
    '姉': ('네', '자'), '兄': ('니', '형'),
}


# ---------------------------------------------------------------- one place for "is it a term?"
# Every part of the program that judges a glossary entry (the extraction, the light-red
# marks, the speech table roster, the shared glossary) uses these instead of its own mix
# of checks, so a rule changed here changes everywhere at once.

def is_ordinary_word(source: str) -> bool:
    """Never a term in any book: listed ordinary words (公司, 时候) and pronouns,
    exclamations, contractions (He's, My God)."""
    return source in COMMON_WORDS or is_never_term(source)


def is_not_name(source: str) -> bool:
    """An ordinary word, or a word that is usually not a name (Son, God, Sister)."""
    return is_ordinary_word(source) or is_doubtful_term(source)


def is_address_only(source: str, korean: str, bases=None) -> bool:
    """A form of address on its own (哥哥, 二姐, 老姨): the Korean depends on who speaks.
    A name with an address (丹丹姐) is not this; it is split into the name instead."""
    return split_address(source, korean, bases) is None and is_address_term(source)


# Why a glossary row is shown light red (needs a look), most specific first.
REVIEW_TIPS = {
    'glued': "확인 필요: 문장 첫머리 낱말이 이름 '{name}'에 붙어 잡힌 것입니다(As Alan → Alan). 다른 인물이 아니니 지우세요.",
    'ordinary': '확인 필요: 이름이 아닌 일반 단어입니다. 용어집에 두면 책 전체에서 항상 같은 말로만 번역되니 지우는 것을 권합니다.',
    'doubtful': '확인 필요: 보통은 이름이 아닌 일반 단어(신·가족·부르는 말)입니다. 이 책에서 인물 이름이나 고유한 호칭으로 쓰일 때만 두고, 아니면 지우세요. 용어집에 두면 책 전체에서 항상 같은 말로만 번역됩니다.',
    'address': '확인 필요: 부르는 사람에 따라 한국어가 달라지는 호칭입니다(哥哥 · 二姐 · 老姨 등). 용어집에 두면 책 전체에서 항상 같은 말로만 번역되니, 일부러 넣은 것이 아니면 지우세요.',
    'rendering': '확인 필요: 한국어 표기에 한자·가나가 남아 있거나, 한글과 영문이 한 낱말에 섞였거나(엠ily), 원문과 같습니다. 고치거나 지우세요.',
}


def review_reason(source: str, korean: str, names=()) -> str:
    """'' when a glossary row looks fine; otherwise the REVIEW_TIPS key for it.
    `names` are the other sources in the glossary (for "As Alan" next to "Alan")."""
    names = set(names or ())
    if not (source and korean):
        return ''
    bad = (not valid_rendering(source, korean) or is_not_name(source)
           or function_word_prefix(source, names) or is_address_only(source, korean, names))
    if not bad:
        return ''
    glued = ' ' in source and source.split(' ', 1)[1].strip() in names
    ordinary = is_ordinary_word(source)
    if glued and not ordinary:
        return 'glued'
    if ordinary:
        return 'ordinary'
    if is_doubtful_term(source):
        return 'doubtful'
    if valid_rendering(source, korean) and not function_word_prefix(source, names) and is_address_only(source, korean, names):
        return 'address'
    return 'rendering'


def review_tip(source: str, reason: str) -> str:
    name = source.split(' ', 1)[1].strip() if ' ' in source else source
    return REVIEW_TIPS.get(reason, '').format(name=name)


def parse_glossary(text: str, cands: list[tuple[str, int]] | None = None, strict: bool = False,
                   known: dict[str, str] | None = None, report: dict | None = None, lang: str = '') -> dict[str, str]:
    """Parse the model's JSON answer; keep only candidates that really exist.
    strict=True raises GlossaryParseError when the answer holds no JSON at all.
    `report` (optional) receives how many entries the answer held and why some were left out."""
    raw = re.sub(r'<(think|thinking|reasoning)>.*?</\1>', '', (text or ''), flags=re.S | re.I)
    raw = re.split(r'</(?:think|thinking|reasoning)>', raw, flags=re.I)[-1].strip()
    pairs: list[tuple[str, str]] = []
    for obj in _top_json(raw):
        _answer_pairs(obj, pairs)
    if not pairs:
        # A cut-off answer ({"林雨": "린위", "苏晴": "쑤…): keep its complete "key": "value" pairs.
        for k, v in re.findall(r'"((?:[^"\\]|\\.){1,40})"\s*:\s*"((?:[^"\\]|\\.){1,60})"', raw):
            try:
                pairs.append((json.loads(f'"{k}"'), json.loads(f'"{v}"')))
            except ValueError:
                continue
    if not pairs:
        if strict and not re.search(r'[{\[]\s*[}\]]', raw):
            raise GlossaryParseError('모델 답에서 용어 목록(JSON)을 찾지 못했습니다')
        if report is not None:
            report.update(answer=0)
        return {}
    allowed = {k for k, _ in (cands or [])}
    bases = allowed | set(known or {})
    why = {'not_candidate': 0, 'bad_rendering': 0, 'common_word': 0, 'phrase': 0, 'address': 0, 'address_only': 0, 'single': 0,
           'half': 0}
    half: dict[str, str] = {}
    out: dict[str, str] = {}
    keys = set()
    for k, v in pairs:
        k = str(k).strip(); v = _clean_rendering(v)
        if not k or k.lower() in _SRC_KEYS or k.lower() in _KO_KEYS or k in keys:
            continue
        keys.add(k)
        if not v or len(k) > 40 or len(v) > 40:
            why['bad_rendering'] += 1; continue
        # The full name may be returned for a broken candidate (欧阳明月 for 阳明月).
        if allowed and k not in allowed and not (len(k) <= 8 and any(len(c) >= 2 and c in k for c in allowed)):
            why['not_candidate'] += 1; continue
        # A Korean rendering must be Korean (or a deliberate Latin name) with no Chinese/kana
        # left in it (郝장화), and never an ordinary word (公司 -> 회사).
        if is_not_name(k):
            why['common_word'] += 1; continue       # Sister, Bro, Dear: an address, not a name
        if function_word_prefix(k, bases | {str(a).strip() for a, _ in pairs}):
            why['common_word'] += 1; continue       # As Alan, So Alan: Alan with a word before it
        # One Chinese character alone is a surname or a word (李, 剑), almost never a name used
        # by itself. Japanese is left alone: one-kanji given names (誠, 翼, 薫) are common.
        if lang == 'zh' and len(k) == 1:
            why['single'] += 1; continue
        if is_address_only(k, v, bases):
            why['address_only'] += 1; continue      # name + address (阿强哥) is split below instead
        if _half_bad(k, v) and not _CJK_IN_KOREAN.search(v):
            half[k] = v; why['half'] += 1; continue   # 엠ily: asked again by the extraction
        if not valid_rendering(k, v):
            why['bad_rendering'] += 1; continue
        out[k] = v
    for k, v in list(out.items()):
        split = split_address(k, v, bases)
        if split:
            del out[k]
            why['address'] += 1
            name, name_ko = split
            if name not in out and name not in (known or {}):
                out[name] = name_ko
    kept = drop_name_phrases(out, known)
    why['phrase'] = len(out) - len(kept)
    if report is not None:
        if not half:
            why.pop('half', None)          # the report stays as before when nothing was half converted
        report.update(answer=len(keys), kept=len(kept), **({'half_entries': half} if half else {}), **why)
    return kept


# Korean particles that follow a name inside a phrase (진서가 놓다, 심소영의 몸, 진서를 보다).
_KO_PARTICLES = ('가', '이', '의', '는', '은', '을', '를', '에', '와', '과', '도', '만', '께', '한테', '에게')


def drop_name_phrases(terms: dict[str, str], known: dict[str, str] | None = None) -> dict[str, str]:
    """Remove "name + following word" entries a model returned as if they were terms
    (陈屿放 -> 진서가 놓다, 沈疏影身 -> 심소영의 몸).

    Only the Korean decides: an entry is dropped when its source starts with another
    name's source and its Korean is that name's Korean followed by a space or by a
    particle and a space. A real name that merely begins with the same characters is
    written as one word (陈屿明 -> 진서명, 陈家村 -> 진가촌) and is always kept.
    """
    bases = dict(known or {})
    bases.update(terms)
    out = {}
    for src, ko in terms.items():
        phrase = False
        for base_src, base_ko in bases.items():
            base_ko = (base_ko or '').strip()
            if not base_ko or base_src == src or len(base_src) >= len(src) or not src.startswith(base_src):
                continue
            if not ko.startswith(base_ko):
                continue
            rest = ko[len(base_ko):]
            if rest.startswith(' ') or any(rest.startswith(p + ' ') for p in _KO_PARTICLES):
                phrase = True
                break
        if not phrase:
            out[src] = ko
    return out


def korean_collisions(terms: dict[str, str], focus=None) -> list[tuple[str, list[str]]]:
    """Different originals that got the same Korean (Susan · Suzanne -> 스잔): the
    translation would merge two characters into one. [(korean, [sources])], only groups
    that include an entry of `focus` (the entries this extraction added or changed) when
    it is given, so an earlier "keep both" choice is not asked again. Spellings of one
    word (Susan / SUSAN, full- and half-width, 陆沉星 / 陸沉星) are not a collision."""
    import unicodedata
    from .zh_variants import name_key
    groups: dict[str, list[str]] = {}
    for src, ko in (terms or {}).items():
        s = (src or '').strip(); k = re.sub(r'\s+', '', (ko or '').strip())
        if s and k:
            groups.setdefault(k, []).append(s)
    wanted = {str(x).strip() for x in focus} if focus is not None else None
    out = []
    for k, sources in groups.items():
        if len(sources) < 2:
            continue
        # Simplified and Traditional spellings of one name (陆沉星 / 陸沉星) are one character,
        # not a collision (v2.7.4).
        # Also variant forms (錢枙 / 錢梔), Japanese shinjitai (銭 / 錢) and an invisible
        # mark inside a name.
        if len({name_key(s) for s in sources}) < 2:
            continue
        if wanted is not None and not wanted.intersection(sources):
            continue
        shown = next((ko.strip() for s, ko in terms.items() if s.strip() == sources[0]), k)
        out.append((shown, sources))
    return out


# ------------------------------------------------------------ 겹침 창 제안 (v2.7.4)
# A surname + a word for a family, a house, a title or a form of address (權家 권가,
# 寒總 한총, 蘇小姐 소소저) reads like a person's name in Korean and collides with one
# (權嘉 권가). The 한글 이름 겹침 window offers the Korean way of saying it.
FORM_SUFFIXES = (
    # (source endings, Korean the model usually wrote for them, suggestion)
    (('家',), ('가',), '{b}씨 집안'),
    (('氏',), ('씨',), '{b}씨'),
    (('族', '氏族'), ('족', '씨족'), '{b}씨 일족'),
    (('府', '宅', '邸', '公館', '公馆'), ('부', '택', '저', '공관'), '{b}씨 저택'),
    (('集團', '集团', '集團公司', '集团公司'), ('집단', '그룹', '집단공사'), '{b} 그룹'),
    (('氏集團', '氏集团'), ('씨집단', '씨 집단', '씨그룹'), '{b}씨 그룹'),
    (('總', '总', '總裁', '总裁'), ('총', '총재'), '{b} 대표'),
    (('董', '董事長', '董事长'), ('동', '동사장'), '{b} 회장'),
    (('少', '少爺', '少爷'), ('소', '소야'), '{b} 도련님'),
    (('大少', '大少爺', '大少爷'), ('대소', '대소야'), '{b}씨 집안 큰도련님'),
    (('二少', '二少爺', '二少爷'), ('이소', '이소야'), '{b}씨 집안 둘째 도련님'),
    (('三少', '三少爺', '三少爷'), ('삼소', '삼소야'), '{b}씨 집안 셋째 도련님'),
    (('四少', '四少爺', '四少爷'), ('사소', '사소야'), '{b}씨 집안 넷째 도련님'),
    (('五少', '五少爺', '五少爷'), ('오소', '오소야'), '{b}씨 집안 다섯째 도련님'),
    (('小姐',), ('소저',), '{b} 아가씨'),
    (('大小姐',), ('대소저',), '{b}씨 집안 큰아가씨'),
    (('二小姐',), ('이소저',), '{b}씨 집안 둘째 아가씨'),
    (('三小姐',), ('삼소저',), '{b}씨 집안 셋째 아가씨'),
    (('夫人', '太太', '老夫人'), ('부인', '태태', '노부인'), '{b} 부인'),
    (('老爺', '老爷', '老爺子', '老爷子', '老', '老太爺', '老太爷'), ('노야', '노야자', '노', '노태야'), '{b} 어르신'),
    (('老太太', '老太君'), ('노태태', '노태군'), '{b} 노마님'),
    (('先生',), ('선생',), '{b} 선생'),
    (('老闆', '老板'), ('노판',), '{b} 사장'),
    (('教授',), ('교수',), '{b} 교수'),
    (('醫生', '医生'), ('의생',), '{b} 의사'),
    (('掌櫃', '掌柜'), ('장궤',), '{b} 주인장'),
    (('公子',), ('공자',), '{b} 공자'),
    (('姑娘',), ('고낭',), '{b} 낭자'),
    (('王爺', '王爷'), ('왕야',), '{b}왕'),
    (('將軍', '将军'), ('장군',), '{b} 장군'),
    (('大人',), ('대인',), '{b} 대인'),
    (('門', '门'), ('문',), '{b}문'),
)


def form_suggestion(src: str, ko: str) -> str:
    """The Korean way of saying surname + family/title word, or '' (權家 권가 -> 권씨 집안)."""
    src = str(src or '').strip(); ko = re.sub(r'\s+', '', str(ko or ''))
    if src in ('王府', '王爺', '王爷', '老爺', '老爷', '夫人', '小姐', '少爺', '少爷'):
        return ''                           # a title on its own, not a surname + title
    for endings, ko_endings, pattern in sorted(FORM_SUFFIXES, key=lambda f: -max(len(e) for e in f[0])):
        end = next((e for e in sorted(endings, key=len, reverse=True) if src.endswith(e) and len(src) > len(e)), '')
        if not end:
            continue
        head = len(src) - len(end)
        if head > 3:
            return ''                       # not a surname in front
        k_end = next((e for e in sorted(ko_endings, key=len, reverse=True) if ko.endswith(e) and len(ko) > len(e)), '')
        base = ko[:-len(k_end)] if k_end else (ko[:head] if len(ko) > head else '')
        if not re.fullmatch(r'[가-힣]{1,3}', base or ''):
            return ''
        out = pattern.format(b=base)
        return out if out != ko else ''
    return ''


def collision_suggestions(groups, counts=None) -> dict[str, str]:
    """{source: suggested Korean} for the 한글 이름 겹침 window: a surname + family/title
    word gets its Korean form, and when two such forms still read the same (寒家 / 韓家 ->
    한씨 집안) the less frequent one shows its surname character (한(韓)씨 집안)."""
    counts = dict(counts or {})
    out: dict[str, str] = {}
    for ko, sources in groups or []:
        made = {s: form_suggestion(s, ko) for s in sources}
        made = {s: v for s, v in made.items() if v}
        if not made:
            continue
        # every name of the group as it would read afterwards
        final = {s: made.get(s, ko) for s in sources}
        by_text: dict[str, list[str]] = {}
        for s, v in final.items():
            by_text.setdefault(re.sub(r'\s+', '', v), []).append(s)
        for _text, same in by_text.items():
            if len(same) < 2:
                continue
            same.sort(key=lambda s: -counts.get(s, 0))
            for s in same[1:]:
                v = final[s]
                han = s[0]
                m = re.match(r'^([가-힣])', v)
                if m:
                    final[s] = f'{m.group(1)}({han})' + v[1:]
        for s in sources:
            if final[s] != ko:
                out[s] = final[s]
    return out
