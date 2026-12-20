"""Korean-only literary editing. Never touches foreign-language translation storage."""
from __future__ import annotations
from hashlib import sha256
from pathlib import Path
import re
import threading
import time
from dataclasses import replace
from collections import deque
from difflib import SequenceMatcher
from .chunking import split_paragraphs, escape_protocol_literals
from .hidden_marks import strip as strip_marks, restore as restore_marks
from .config import DATA_DIR, load_json, save_json
from .textio import atomic_write_text
from .providers.base import TranslationRequest, ProviderError, ErrorKind, TranslationCancelled
from .refinement_links import find_reference, reference_guidance, reference_summary, record_translation, GUIDANCE_MAX, guidance_counts, guidance_tables
from .validation import dialogue_shift_run, SHIFT_RUN_MIN
from .punctuation import korean_punctuation
from .refinement_content import bigrams, likeness, hold_reason, doubt_reason
from .result_names import translation_state, translation_sibling

_ID = re.compile(r'(?m)^<P([0-9]{6})>[ \t]*\r?\n')

# An assistant's inability-to-edit notice is not a revised passage. Keep the
# matcher narrow: it must be a present-tense, polite first-person refusal
# ("…드릴 수 없습니다"), not narration ("수정할 수 없었다") and not a quoted line.
_DENY = (r'(?:(?:다듬어|교정해|수정해|도와|제공해|처리해)[ \t]*드릴[ \t]*수[ \t]*없(?:습니다|어요|음)|'
         r'(?:교정|수정|윤문|제공)(?:할|하는[ \t]*것은?)[ \t]*수[ \t]*없(?:습니다|어요|음)|'
         r'요청을[ \t]*처리할[ \t]*수[ \t]*없(?:습니다|어요|음)|'
         r'cannot[ \t]+(?:help|assist|comply)|'
         r'can.t[ \t]+(?:help|assist|comply))')
_REFUSAL_NOTICE = re.compile(
    r'(?:^|\n)\s*(?:죄송하지만[ ,]*|미안하지만[ ,]*|유감스럽게도[ ,]*)?'
    r'(?:저는[ \t]*|제가[ \t]*|해당[ \t]*)?'
    r'[^\n]{0,90}?(?P<deny>' + _DENY + r')',
    re.IGNORECASE,
)
_REFUSAL_ALTERNATIVE = re.compile(
    r'(?:성적[ \t]*묘사를[ \t]*(?:제외|뺀)|'
    r'성적인[ \t]*부분을[ \t]*(?:제외|뺀)|'
    r'대신[ \t]*(?:일반|비성적)|'
    r'non.sexual[ \t]+(?:parts|content))',
    re.IGNORECASE,
)
_ALT_DENY = re.compile(r'(?:(?:도와|다듬어|교정해)[ \t]*드릴[ \t]*수[ \t]*없(?:습니다|어요|음)|교정[ \t]*불가)')
_QUOTED = re.compile(r'[“"「『][^”"」』\n]*[”"」』]')

# Foreign script left in a Korean text (the translation's leftover kanji/kana).
_FOREIGN = re.compile(r'[぀-ヿ㐀-鿿豈-﫿ｦ-ﾟ]')
_FOREIGN_SPAN = re.compile(r'[぀-ヿ㐀-鿿豈-﫿ｦ-ﾟ]+')

# Dialogue speech level: polite (존댓말) and plain (반말) sentence endings.
_DIALOGUE = re.compile(r'[“"「『]([^”"」』\n]{1,400})[”"」』]')
_POLITE_END = re.compile(r'(?:요|니다|세요|십시오|십시요|지요|죠|소서)[.!?…~\s]*$')
# "~니까" is polite only as "합니까 / 입니까 / 갑니까" (a syllable ending in ㅂ before it);
# "인질이니까." / "여자뿐이니까." are plain speech (v2.6.2 보완: they were counted as polite).
_NIKKA_END = re.compile(r'([가-힣])니까[.!?…~\s]*$')


def _polite_sentence(s: str) -> bool:
    if _POLITE_END.search(s):
        return True
    m = _NIKKA_END.search(s)
    return bool(m) and (ord(m.group(1)) - 0xAC00) % 28 == 17
_HANGUL_END = re.compile(r'[가-힣][.!?…~\s]*$')
_SENTENCE = re.compile(r'[^.!?…]+[.!?…]*')


def _ask(provider, request, key, stop):
    """One model request that a stop ends at once, as in translation.

    The stop check travels with the request, so a local LLM stream closes the moment the
    user stops (Ollama stops generating). An API socket cannot be interrupted, so its wait
    runs aside and a late reply is simply dropped: it never touches the resume file."""
    if stop():
        raise TranslationCancelled('사용자 중지')
    if getattr(request, 'cancel', None) is None:
        request = replace(request, cancel=stop)
    done = threading.Event(); result = []
    def invoke():
        try: result.append((True, provider.translate(request, key)))
        except BaseException as exc: result.append((False, exc))
        finally: done.set()
    threading.Thread(target=invoke, daemon=True, name='refinement-http').start()
    while not done.wait(0.1):
        if stop():
            raise TranslationCancelled('사용자 중지')
    ok, value = result[0]      # a reply that already arrived is kept even if a stop follows
    if not ok:
        raise value
    return value


class RefinementRefused(ValueError):
    """The provider returned a refusal notice rather than edited prose."""


class MissingParagraph(ValueError):
    """An otherwise valid reply that lacks exactly one paragraph (a small local model
    sometimes merges it into the paragraph before it)."""

    def __init__(self, accepted, missing):
        super().__init__(f'문단 {missing}: 응답에서 빠짐 · 나머지는 정상')
        self.accepted=accepted
        self.missing=missing


class PartialRefinementRefused(RefinementRefused):
    """Tagged response with independently valid edited paragraphs and failed ones.

    `rejected` maps a paragraph to why it failed; `refused` is the subset that the
    model refused (never re-requested), the rest failed validation (asked again alone)."""

    def __init__(self, accepted, rejected, refused=()):
        super().__init__('일부 문단의 윤문 거부 · 정상 교정문은 유지')
        self.accepted=accepted
        self.rejected=rejected
        self.refused=set(refused)


def _squash(text: str) -> str:
    return re.sub(r'\s+', '', text or '').lower()


def is_refusal_notice(body: str, original: str = '') -> bool:
    """A first-person "I cannot edit this" notice instead of edited prose.

    `original` is the paragraph that was sent for editing. When the same words are
    already in it (a character says "더는 수정할 수 없습니다"), the edited paragraph is
    simply keeping that dialogue, not refusing. Narration ("수정할 수 없었다") and
    quoted dialogue never count.
    """
    cleaned = (body or '').strip()
    if not cleaned or len(cleaned) > 700:
        return False
    # Never classify an embedded quote in an otherwise substantial narrative
    # just because its characters discuss a refusal.
    if cleaned.startswith(('“','"','「','『','\'')):
        return False
    unquoted = _QUOTED.sub(' ', cleaned)
    original_squashed = _squash(original)
    m = _REFUSAL_NOTICE.search(unquoted)
    if m:
        return not (original_squashed and _squash(m.group('deny')) in original_squashed)
    alt = _REFUSAL_ALTERNATIVE.search(unquoted)
    deny = _ALT_DENY.search(unquoted)
    if not (alt and deny):
        return False
    return not (original_squashed and (_squash(alt.group(0)) in original_squashed
                                       or _squash(deny.group(0)) in original_squashed))


def _body_problem(body: str, original: str) -> str:
    """Why an edited paragraph cannot be used ('' when it is fine)."""
    text = (body or '').strip()
    if not text or len(text) < max(1, int(len(original.strip()) * .25)):
        return '출력이 지나치게 짧습니다'
    if ('\n' in body or '\r' in body) and '\n' not in original and '\r' not in original:
        return '문단 내부에 줄바꿈이 생겼습니다'
    if len(body) > max(200, len(original)*3):
        return '출력이 지나치게 길어졌습니다'
    # The editor may turn leftover kanji/kana into Korean, never add new ones.
    added = set(_FOREIGN.findall(text)) - set(_FOREIGN.findall(original))
    if added:
        return '원문에 없던 한자·가나가 생겼습니다'
    return ''


def model_reply_to_text(reply: str, paragraphs) -> list[str]:
    """Require exact ID sequence and substantial body for *each* paragraph."""
    reply = (reply or '').strip()
    hits = list(_ID.finditer(reply))
    # A tagged reply is judged paragraph by paragraph against each original below; the
    # whole-reply check is only for an untagged notice.
    if not hits and is_refusal_notice(reply, '\n'.join(p.text for p in paragraphs)):
        raise RefinementRefused('모델이 문학적 윤문을 거부했습니다 · 원문 보존')
    if len(hits) != len(paragraphs) or not hits or reply[:hits[0].start()].strip():
        raise ValueError('문단 ID가 누락되거나 설명 문구가 섞였습니다.')
    if [int(m.group(1)) for m in hits] != [p.pid for p in paragraphs]:
        raise ValueError('문단 ID가 중복되었거나 순서가 다릅니다.')
    result = []
    for i, hit in enumerate(hits):
        end = hits[i+1].start() if i+1 < len(hits) else len(reply)
        body = reply[hit.end():end].strip('\r\n')
        original = paragraphs[i].text
        if is_refusal_notice(body, original):
            raise RefinementRefused(f'문단 {paragraphs[i].pid}: 모델 윤문 거부 · 원문 보존')
        problem = _body_problem(body, original)
        if problem:
            raise ValueError(f'문단 {paragraphs[i].pid}: {problem}.')
        if _ID.search(body):
            raise ValueError('응답 안에 예상 밖 문단 ID가 있습니다.')
        result.append(body)
    return result


def verified_partial_reply(reply: str, paragraphs):
    """Extract only independently valid ID bodies; never publish a refusal notice.

    Returns (accepted, rejected, refused): rejected maps every unusable paragraph
    to a reason, refused is the subset the model refused."""
    reply=(reply or '').strip()
    matches=list(_ID.finditer(reply))
    if not matches or reply[:matches[0].start()].strip():
        return {}, {}, set()
    wanted={p.pid:p for p in paragraphs}
    accepted={}
    rejected={}
    refused=set()
    seen=set()
    for i,hit in enumerate(matches):
        pid=int(hit.group(1))
        if pid in seen or pid not in wanted:
            return {}, {}, set()
        seen.add(pid)
        end=matches[i+1].start() if i+1<len(matches) else len(reply)
        body=reply[hit.end():end].strip('\r\n')
        p=wanted[pid]
        if is_refusal_notice(body, p.text):
            rejected[pid]='모델 윤문 거부 · 원문 보존'; refused.add(pid)
        elif _body_problem(body, p.text):
            rejected[pid]='문단 본문 검증 실패 · 원문 보존'
        else:
            accepted[pid]=body
    return accepted,rejected,refused


class ShiftedReply(ValueError):
    """Every paragraph ID came back, but the edited paragraphs sit one line off from some
    paragraph on (a local model given many short dialogue lines). Handled like any other
    formatting slip: the group is asked again in halves, so nothing is kept in the wrong place."""


# Letter pairs and their likeness: one definition, shared with the content checks (v2.7.2).
_bigrams = bigrams
_likeness = likeness


# A line edited from its own paragraph keeps more of it (names, nouns, verbs) than of the
# paragraph next to it. Counted as "under the neighbour's ID" only when it is clearly more
# like the neighbour: at least this alike to it, and this much more alike than to its own.
SHIFT_LIKE_MIN = 0.4
SHIFT_LIKE_MARGIN = 0.2
SHIFT_MIN_BIGRAMS = 4      # shorter lines ("네.", "……") say nothing and are skipped


def content_shift_run(paragraphs, bodies) -> int:
    """Korean to Korean only: the longest run of consecutive edited lines that are clearly
    the neighbouring paragraph's text (one before or one after) rather than their own.
    Short lines neither count nor break a run."""
    have = [p for p in paragraphs if p.pid in bodies]
    src = [_bigrams(p.text) for p in have]
    out = [_bigrams(bodies[p.pid]) for p in have]
    best = 0
    for d in (1, -1):
        run = 0
        for i in range(len(have)):
            j = i + d
            if len(out[i]) < SHIFT_MIN_BIGRAMS or len(src[i]) < SHIFT_MIN_BIGRAMS:
                continue
            if 0 <= j < len(have) and len(src[j]) >= SHIFT_MIN_BIGRAMS:
                near = _likeness(out[i], src[j]); own = _likeness(out[i], src[i])
                if near >= SHIFT_LIKE_MIN and near >= own + SHIFT_LIKE_MARGIN:
                    run += 1; best = max(best, run); continue
            run = 0
    return best


def shift_run(paragraphs, bodies) -> int:
    """How strongly edited paragraphs look shifted one line: SHIFT_RUN_MIN or more consecutive
    paragraphs that open like their neighbour's original (dialogue quote or narration, the
    translator's check, validation.dialogue_shift_run) or whose wording is clearly the
    neighbour's (content_shift_run). `bodies` maps pid -> edited text. 0 for groups too
    small to tell, so short groups are never checked."""
    have=[p for p in paragraphs if p.pid in bodies]
    if len(have) < SHIFT_RUN_MIN + 1:
        return 0
    src='\n'.join(f'<P{p.pid:06d}>\n{escape_protocol_literals(strip_marks(p.text))}' for p in have)
    out='\n'.join(f'<P{p.pid:06d}>\n{escape_protocol_literals(bodies[p.pid])}' for p in have)
    return max(dialogue_shift_run(src, out), content_shift_run(have, bodies))


def refinement_prompt(paragraphs, previous: str = '', following: str = '', guidance: str = '',
                      confirmed: bool = False) -> tuple[str, str]:
    # Literary fluency is the primary objective; preserve story facts, not wording.
    system = (
        '당신은 이미 작성되어 한국어로 번역된 소설의 문장을 다듬는 문학 교정자입니다. 새 이야기를 쓰는 작업이 아니라 기존 문장의 언어적 교정입니다. '
        '핵심 임무는 최소한의 교정이 아니라 읽기 좋은 한국어 소설의 문장 흐름을 만드는 것입니다. '
        '번역투, 직역 어순, 어색한 조사·어미, 부자연스러운 대사와 기계적인 문장 연결을 적극적으로 다시 쓰세요. '
        '어색한 문장은 단어 몇 개만 치환하지 말고 문장 구조와 호흡을 자연스럽게 재구성하세요. '
        '문단 안에서는 문장을 합치거나 나눌 수 있으며 불필요한 주어·대명사·반복은 덜어내고 '
        '문맥상 필요한 연결은 부드럽게 보완하세요. '
        '서술 시점과 장면의 긴장감, 감정 흐름에 어울리는 자연스러운 대사를 쓰되, '
        '대사의 존댓말·반말 수준과 호칭, 인물 이름의 표기는 원고 그대로 지키세요. 어미는 자연스럽게 고쳐도 존댓말을 반말로, 반말을 존댓말로 바꾸지 마세요. '
        '그러나 줄거리, 사건의 진행, 인물 관계, 행동의 주체, 말하는 사람, 중요한 사실과 대사의 의도·표현 수위는 바꾸지 마세요. '
        '성적인 장면이나 거친 표현도 원고의 수위 그대로 두고 순화하거나 생략하지 마세요. '
        '새 사건을 만들거나 장면을 요약·삭제하지 말고 원문의 장르와 분위기를 존중하세요. '
        '이미 자연스러운 문장은 억지로 바꾸지 않아도 되지만, 원문 표현을 유지하는 것을 목표로 삼지 마세요. '
        '입력된 문단 ID는 문서 조립을 위한 표식입니다. 문단 내부 문장 재구성은 자유롭지만 '
        '문단 ID·개수·순서를 유지하고 서로 다른 문단의 내용을 섞지 마세요. '
        '각 <P000001> 형식 ID를 독립된 줄로 출력하고 바로 아래에 교정문을 작성하세요. '
        '앞뒤 문맥은 참고만 하고 결과에 포함하지 마세요. 설명·주석·머리말·코드 펜스 없이 결과만 출력하세요.'
    )
    # Invisible marks (zero-width characters) never go to the model; finalize_body puts
    # them back into the edit (hidden_marks, v2.6.3).
    tagged = '\n\n'.join(f'<P{p.pid:06d}>\n{escape_protocol_literals(strip_marks(p.text))}' for p in paragraphs)
    leftovers = []
    from .front_matter import is_marked_line
    for p in paragraphs:
        if is_marked_line(p.text, p.pid):
            continue          # 육침성전(陆沉星传) · 작가: 陆沉 show their original on purpose (v2.7.4)
        for span in _FOREIGN_SPAN.findall(p.text):
            if span not in leftovers:
                leftovers.append(span)
    if guidance:
        head = ('인물·용어·말투 기준표(번역할 때 확정된 값이므로 그대로 따름):\n' if confirmed
                else '인물·용어·말투 기준표(자동 분석 참고용 · 불확실한 관계는 단정하지 않음 · 원고와 다르면 원고를 따름):\n')
    user = ('다음 번역 소설을 자연스러운 한국어 소설 문체로 적극적으로 윤문하세요. 어색한 문장은 문장 구조부터 다시 쓰되 줄거리와 사실관계는 유지하세요. 문단 내부 문장 구분은 자유롭지만 문단 ID·순서는 그대로 지키세요.\n'
            + (head+guidance[:GUIDANCE_MAX]+'\n' if guidance else '')
            + ('번역에서 남은 한자·가나가 있습니다: ' + ', '.join(leftovers[:40])
               + '. 문맥에 맞는 한국어로 옮기세요(인명·지명은 앞뒤 문맥과 기준표의 한글 표기를 따름).\n' if leftovers else '')
            + ('앞 문맥(교정 대상 아님): '+previous[-900:]+'\n' if previous else '')
            + ('뒤 문맥(교정 대상 아님): '+following[:650]+'\n' if following else '')
            + '\n교정 대상:\n'+tagged)
    return system, user


def format_duration(seconds: float) -> str:
    """12초 / 4분 05초 / 1시간 02분 03초"""
    total = max(0, int(round(float(seconds or 0))))
    h, rest = divmod(total, 3600); m, sec = divmod(rest, 60)
    if h:
        return f'{h}시간 {m:02d}분 {sec:02d}초'
    if m:
        return f'{m}분 {sec:02d}초'
    return f'{sec}초'


# Refinement only. Up to v2.6.1 this was 10 MB. Full runs were verified on books of 16 MB
# (about 250 MB of memory) and 49 MB (about 690 MB); v2.6.2 accepts books under 30 MB, a
# limit set by what is sensible to edit with a local LLM (a 30 MB book is about 7,700
# requests, days of work), not by memory. The window states the requests before a long run.
MAX_REFINEMENT_BYTES = 30_000_000  # 30 MB decimal
MAX_REFINEMENT_LABEL = f'{MAX_REFINEMENT_BYTES // 1_000_000}MB'

# The run log warns once when, after this many paragraphs edited in this run, fewer than this
# share of them changed (the model copies most paragraphs back).
LOW_RATE_AFTER = 150
LOW_RATE = 0.5


def _save_state(path: Path, data: dict) -> None:
    """The resume file, written as save_json does (temporary file, flush, replace), but encoded
    in one piece and without indentation. It is rewritten after every group: json.dump streams
    through Python's slow encoder, and on a 16 MB book that alone took about nine minutes over
    a run (v2.6.2: under five, against days of model time). Read back with load_json as before."""
    import json, os
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    payload = json.dumps(data, ensure_ascii=False, separators=(',', ':'))
    with tmp.open('w', encoding='utf-8', newline='\n') as f:
        f.write(payload)
        f.flush(); os.fsync(f.fileno())
    tmp.replace(path)


def _stop_line(state, paragraphs, seconds) -> str:
    return (f'===== 안전 중지 · 다듬은 {len(state["completed"]):,}/{len(paragraphs):,}문단 저장'
            f' · 누적 소요 {format_duration(seconds)} · 다시 시작하면 이어서 진행')


def run_log_path(output: Path) -> Path:
    """The run's full progress log beside the result (v2.6.2): book.ko.refined.txt.log.txt."""
    output = Path(output)
    return output.with_name(output.name + '.log.txt')


def append_run_log(path, line: str) -> None:
    """One timestamped line appended to the run log. Appending never rewrites the file, so a
    run of days keeps it cheap (one line about 100 bytes; a 30 MB book about 1 MB). Never
    raises: a log that cannot be written never stops a run."""
    if not path:
        return
    try:
        path = Path(path)
        new = not path.exists() or path.stat().st_size == 0
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8', newline='\r\n') as f:
            if new:
                f.write('\ufeff')        # UTF-8 with BOM, as the result TXT (Windows Notepad)
            f.write(time.strftime('[%Y-%m-%d %H:%M:%S] ') + str(line).replace('\n', ' / ') + '\n')
    except OSError:
        pass


def _start_run_log(path, resuming: bool) -> None:
    """A new run (not a resume) keeps the previous run's log as .log.이전.txt (one only) and
    starts a fresh file; a resume or a retry of preserved paragraphs goes on in the same file."""
    if not path or resuming:
        return
    path = Path(path)
    try:
        if path.exists() and path.stat().st_size:
            path.replace(path.with_name(path.name[:-len('.txt')] + '.이전.txt'))
    except OSError:
        pass


def estimate_run(source: Path, provider_name: str = 'local', model: str = '', max_items: int = 36,
                 checkpoint_dir: Path | None = None) -> dict:
    """What a run on this TXT will ask (v2.6.2, for the notice before a long run): paragraphs,
    editing requests for the whole book, and paragraphs already edited by an unfinished
    earlier run of the same text (skipped when it resumes). Continuity reviews and retries
    add requests only where a reply needs them, so the count is the usual minimum."""
    from .textio import read_txt
    text, _ = read_txt(Path(source), 'ko')
    paragraphs = split_paragraphs(text)
    max_chars = default_max_chars(provider_name)
    groups = group_paragraphs(paragraphs, max_chars, max_items)
    done_ids = set()
    protected = confirmed_summary_pids(paragraphs)
    try:
        digest = sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()
        cp = _owned_checkpoint(source, text, digest, checkpoint_dir)
        if cp.is_file():
            old = load_json(cp)
            # Only a run this editing model continues (the same rule as run_refinement).
            if (old.get('schema') == 1 and not old.get('finished')
                    and old.get('identity') == job_identity(digest, provider_name, model, max_chars, max_items)):
                done_ids = {str(k) for k, v in (old.get('completed') or {}).items()
                            if isinstance(v, str) and v.strip()}
    except Exception:
        done_ids = set()
    eligible = [g for g in groups if any(p.pid not in protected for p in g)]
    left = sum(1 for g in eligible if any(p.pid not in protected and str(p.pid) not in done_ids for p in g))
    done = sum(str(p.pid) in done_ids for p in paragraphs)
    return {'paragraphs': len(paragraphs), 'requests': len(eligible), 'done': done,
            'requests_left': left, 'chars': len(text), 'excluded': len(protected)}


def confirmed_summary_pids(paragraphs) -> set[int]:
    """Only complete, exact, leading result boxes may bypass the editor.
    The existing post-edit guard still protects ambiguous legacy layouts.
    A marker quoted in a novel, a missing end or a nested marker is not a box.
    """
    from .book_overview import INTRO_HEAD, INTRO_TAIL, SUMMARY_HEAD, SUMMARY_TAIL
    marks = {INTRO_HEAD, INTRO_TAIL, SUMMARY_HEAD, SUMMARY_TAIL}
    out, i = set(), 0
    for head, tail in ((INTRO_HEAD, INTRO_TAIL), (SUMMARY_HEAD, SUMMARY_TAIL)):
        if i >= len(paragraphs) or paragraphs[i].text.lstrip('\ufeff').strip() != head:
            continue
        for j in range(i + 1, min(len(paragraphs), i + 400)):
            line = paragraphs[j].text.strip()
            if line == tail:
                out.update(p.pid for p in paragraphs[i:j+1])
                i = j + 1
                break
            if any(mark in line for mark in marks):
                return out
        else:
            return out
    return out


def local_edit_output_cap(provider, system, user, parts, *, retry=False) -> int:
    """A generous edit-only ceiling, never raise the configured Ollama context.
    No cap on retries, thinking, unknown servers, or a request near the context limit.
    The provider's existing format recovery remains the fallback.
    """
    if (retry or getattr(provider, 'name', '') != 'local'
            or not getattr(provider, 'native_url', None) or getattr(provider, 'think', False)):
        return 0
    estimate = getattr(provider, 'estimate_tokens', None)
    ctx = getattr(provider, 'num_ctx', 0)
    if not callable(estimate) or not isinstance(ctx, int) or ctx <= 0:
        return 0
    target = '\n'.join(f'<P{p.pid:06d}>\n{strip_marks(p.text)}' for p in parts)
    cap = max(1024, int(estimate(target) * 2.2) + 512)
    # Count the extra structured ID room and a margin; never force a larger KV cache.
    if estimate(system) + estimate(user) + cap + 512 + 16 * len(parts) > ctx:
        return 0
    # Avoid changing the normal budget if there is little to gain.
    return cap if cap * 3 < (estimate(user) * 3 + 512) * 2 else 0


class LocalRefinementBatchPolicy:
    """Request-only adaptation, like translation: preserve the logical layout.
    Repeated wide-format failures lower the relevant count and/or size ceiling.
    A large single source paragraph is never divided, nor are groups merged.
    """
    def __init__(self, max_items, max_chars):
        self.maximum = self.cap = max(1, int(max_items))
        self.max_chars = self.char_cap = max(1, int(max_chars))
        self.recent = deque(maxlen=10)
        self.good = 0

    def observe(self, size, chars, failed):
        if size < 2 or (size < min(12, self.cap) and chars < min(1800, self.char_cap)):
            return False
        before = self.cap, self.char_cap
        self.recent.append((size, chars, bool(failed)))
        self.good = 0 if failed else self.good + 1
        if before == (self.maximum, self.max_chars):
            many = [n for n, c, bad in self.recent if bad and n >= 12]
            dense = [c for n, c, bad in self.recent if bad and c >= 1800]
            if len(many) >= 3:
                self.cap = max(8, min(self.maximum, min(many) // 2))
            if len(dense) >= 3:
                self.char_cap = max(min(1200, self.max_chars), min(self.max_chars, min(dense) // 2))
        elif self.good >= 8:
            self.cap = min(self.maximum, max(self.cap + 1, self.cap * 3 // 2))
            self.char_cap = min(self.max_chars, max(self.char_cap + 1, self.char_cap * 3 // 2))
        changed = before != (self.cap, self.char_cap)
        if changed:
            self.recent.clear()
            self.good = 0
        return changed

    def batches(self, parts):
        """Respect both ceilings and avoid a tiny remainder when a balanced
        count split can do so without exceeding either ceiling.
        """
        if not parts:
            return []
        if (self.cap, self.char_cap) == (self.maximum, self.max_chars):
            return [parts]    # same normal requests as the previous release
        groups, current, chars = [], [], 0
        for p in parts:
            size = len(p.text)
            if current and (len(current) >= self.cap or chars + size > self.char_cap):
                groups.append(current)
                current, chars = [], 0
            current.append(p)
            chars += size
        if current:
            groups.append(current)
        if len(groups) <= 1:
            return groups
        # Translation-style balanced subgroups, only if both bounds still hold.
        base, extra = divmod(len(parts), len(groups))
        balanced, pos = [], 0
        for i in range(len(groups)):
            count = base + (i < extra)
            g = parts[pos:pos+count]
            pos += count
            if len(g) > self.cap or (len(g) > 1 and sum(len(p.text) for p in g) > self.char_cap):
                return groups
            balanced.append(g)
        return balanced


def group_paragraphs(paragraphs, max_chars=4500, max_items=36):
    """Keep consecutive dialogue together without splitting source paragraph IDs."""
    groups, current, chars = [], [], 0
    for p in paragraphs:
        size = len(p.text)
        chapter = bool(re.match(r'^\s*(?:제\s*\d+\s*[장화회편]|프롤로그|에필로그|외전)', p.text))
        scene_gap = bool(current and current[-1].separator_after.count('\n') >= 2)
        if current and (len(current) >= max_items or chars + size > max_chars or
                        (chapter and chars >= max_chars // 3) or
                        (scene_gap and chars >= max_chars * 0.75)):
            groups.append(current)
            current, chars = [], 0
        current.append(p)
        chars += size
    if current:
        groups.append(current)
    return groups


def _clip_lines(text: str, limit: int) -> str:
    """Cut a table at a line boundary so no row is left half-written."""
    text = (text or '').strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    nl = cut.rfind('\n')
    return (cut[:nl] if nl > limit // 2 else cut).rstrip()


ANALYSIS_TABLE_MARK = '[샘플 분석 기준표'


def old_style_analysis(state: dict) -> bool:
    """A kept sample analysis made before v2.6.2 보완 3 (one free-text answer from about 56
    paragraphs): it is made again with the names and dialogue of the whole book."""
    table = str(state.get('guidance') or '').strip()
    return state.get('guidance_source') == 'analysis' and bool(table) and not table.startswith(ANALYSIS_TABLE_MARK)


def prepare_guidance(paragraphs, provider, model, key, *, stop, event):
    """The reference table of a Korean TXT with no translation record (v2.6.2 보완 3): names
    counted over the whole book and the 인물 말투표, built the way the translation builds them
    (refinement_analysis). A bounded number of requests, never a full-book LLM scan."""
    if stop(): return ''
    text=strip_marks('\n'.join(p.text for p in paragraphs))   # invisible marks never split a name
    if not text.strip(): return ''
    from .refinement_analysis import build_reference
    started=time.monotonic()
    table=build_reference(text, provider, model, key, ask=_ask, stop=stop, event=event, limit=GUIDANCE_MAX)
    if stop(): return ''
    # What the analysis found, said once: the table itself opens with [기준표 보기].
    took=format_duration(time.monotonic()-started)
    if table:
        event(f'기준표 준비 완료 · {guidance_counts(table)} · 분석 {took} · [기준표 보기]로 확인')
    else:
        event(f'기준표 없음 · 이름·말투를 찾지 못해 기준표 없이 윤문 진행 · 분석 {took}')
    return table


def _speech_levels(text: str) -> tuple[int, int]:
    """(polite, plain) sentence endings inside the quoted dialogue of a passage."""
    polite = plain = 0
    for m in _DIALOGUE.finditer(text or ''):
        for s in _SENTENCE.findall(m.group(1)):
            s = s.strip()
            if not s:
                continue
            if _polite_sentence(s):
                polite += 1
            elif _HANGUL_END.search(s) and (len(s.split()) >= 2 or len(re.findall(r'[가-힣]', s)) >= 3):
                plain += 1     # a sentence of its own (not a bare call like "엄마!")
    return polite, plain


def speech_level_changed(original: str, edited: str) -> bool:
    """존댓말 dialogue turned into 반말 (or the reverse) in one paragraph."""
    op, oc = _speech_levels(original)
    ep, ec = _speech_levels(edited)
    if op + oc == 0 or ep + ec == 0:
        return False
    if op and not ep and ec:
        return True
    if oc and not op and ep:
        return True
    return False


def review_reason(parts, bodies, names=()) -> str:
    """Why an edited passage needs the continuity review ('' when it does not)."""
    original = strip_marks('\n'.join(p.text for p in parts))   # invisible marks are no length
    edited = '\n'.join(bodies)
    if not (len(edited) >= len(original)*.72 and len(edited) <= len(original)*1.55):
        return '분량 변화'
    if any(speech_level_changed(p.text, b) for p, b in zip(parts, bodies)):
        return '존댓말·반말 변화'
    lost = [n for n in names if len(n) >= 2 and n in original and n not in edited]
    if lost:
        return '이름 사라짐(' + ', '.join(lost[:3]) + ')'
    return ''


def continuity_check(original, edited, provider, model, key, *, stop, event, reason='분량 변화'):
    """Bounded selective review; never replace edited text from a reviewer response."""
    if stop(): return True  # Preserve the already accepted output; skip optional remote review.
    if not reason:
        return True
    event(f'내용 변경 가능성 감지({reason}) · 연속성 확인 요청 중')
    system=('두 한국어 장면을 비교하고 중요한 인물, 이름, 호칭, 존댓말·반말, 말하는 사람, 행동, 대화의 뜻이나 사건, '
            '표현 수위가 삭제·추가·반전·변경되었는지 판단하세요. 문장 표현과 어순만 다른 것은 문제가 아닙니다. '
            '문제가 있으면 CHANGED, 없으면 SAME만 답하세요.')
    response=_ask(provider,TranslationRequest(model,system,purpose='analysis',user_prompt=
        '원문:\n'+original[:5000]+'\n\n수정문:\n'+edited[:6500],temperature=.1,timeout=180),key,stop)
    return response.text.strip().upper().startswith('SAME')


def checkpoint_path(source: Path, root: Path | None = None):
    """Resume file of builds before v2.1 (keyed by the file's path; kept for migration)."""
    identity = sha256(str(source.resolve()).casefold().encode('utf-8')).hexdigest()[:24]
    return (root or DATA_DIR / 'refinement_jobs') / (identity + '.json')


def content_checkpoint_path(text_digest: str, root: Path | None = None):
    """Resume file keyed by the book's text, so a renamed or moved TXT still resumes."""
    return (root or DATA_DIR / 'refinement_jobs') / ('text-' + text_digest[:32] + '.json')


def _refinement_owner(source, text, links_root=None) -> str:
    ref = find_reference(source, text, links_root) or {}
    return str(ref.get('job_uid') or '')


def _owned_checkpoint(source, text, digest, root=None, links_root=None):
    owner = _refinement_owner(source, text, links_root)
    if owner:
        # Keep text- prefix for existing maintenance and bounded carry scans.
        key = sha256((owner + ':' + digest).encode('utf-8')).hexdigest()
        return content_checkpoint_path(key, root)
    return content_checkpoint_path(digest, root)


def default_max_chars(provider_name: str) -> int:
    # Long generations are notably less reliable on local GGUF models.
    return 3500 if provider_name == 'local' else 4500


def job_identity(text_digest: str, provider_name: str, model: str, max_chars: int, max_items: int) -> str:
    """What makes finished paragraphs reusable: the text and the editing engine.
    The analysis engine is not part of it (its table is kept in the resume file)."""
    return sha256((text_digest+'\0'+str(model)+'\0'+str(provider_name)+
                   '\0refinement-v5-fluent-' + str(max_chars) + '-' + str(max_items)).encode()).hexdigest()


def _legacy_identity(text_digest, provider_name, model, max_chars, max_items, analysis_model, analysis_name) -> str:
    """Identity of v2.4 and earlier (included the analysis engine)."""
    return sha256((text_digest+'\0'+str(model)+'\0'+str(provider_name)+
                   '\0refinement-v4-fluent-' + str(max_chars) + '-' + str(max_items) + '\0' + str(analysis_model) + '\0' + str(analysis_name)).encode()).hexdigest()


def _file_sha(path: Path) -> str:
    try:
        return sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ''


def retry_status(source: Path, output: Path, provider_name: str, model: str, *,
                 checkpoint_dir: Path | None = None, max_items: int = 36) -> int:
    """Paragraphs a finished run could not edit and can try again into the same,
    untouched result file (0 when there is nothing to retry that way)."""
    try:
        from .textio import read_txt
        text, _ = read_txt(Path(source), 'ko')
        digest = sha256(text.encode('utf-8','surrogatepass')).hexdigest()
        cp = _owned_checkpoint(source, text, digest, checkpoint_dir)
        if not cp.exists() or not Path(output).exists():
            return 0
        state = load_json(cp)
        identity = job_identity(digest, provider_name, model, default_max_chars(provider_name), max_items)
        if state.get('identity') != identity or not state.get('finished'):
            return 0
        if state.get('output_sha') != _file_sha(Path(output)):
            return 0     # the result was edited or replaced since: never overwrite it
        done = {str(k) for k in (state.get('completed') or {})}
        return sum(1 for p in split_paragraphs(text) if str(p.pid) not in done)
    except Exception:
        return 0


def resume_conflict(source: Path, provider_name: str, model: str, *, analysis=None,
                    checkpoint_dir: Path | None = None, max_items: int = 36) -> tuple[int, str]:
    """(paragraphs, engine) of an unfinished earlier run on this TXT that the chosen editing
    engine cannot continue (another model or engine), so the user is asked before it is
    started over; (0, '') when it resumes normally or there is nothing to resume.
    `analysis` is the (provider name, model) of the analysis route (identity before v2.5)."""
    try:
        from .textio import read_txt
        text, _ = read_txt(Path(source), 'ko')
        digest = sha256(text.encode('utf-8','surrogatepass')).hexdigest()
        cp = _owned_checkpoint(source, text, digest, checkpoint_dir)
        if not cp.exists():
            return 0, ''
        state = load_json(cp)
        if state.get('schema') != 1 or state.get('finished'):
            return 0, ''
        done = sum(1 for v in (state.get('completed') or {}).values() if isinstance(v, str) and v.strip())
        if not done:
            return 0, ''
        max_chars = default_max_chars(provider_name)
        accepted = {job_identity(digest, provider_name, model, max_chars, max_items)}
        if analysis:
            a_name, a_model = analysis
            accepted.add(_legacy_identity(digest, provider_name, model, max_chars, max_items, a_model, a_name))
        else:
            accepted.add(_legacy_identity(digest, provider_name, model, max_chars, max_items, model, provider_name))
        if state.get('identity') in accepted:
            return 0, ''
        engine = state.get('engine') or {}
        names = {'local': '로컬 LLM', 'gemini': 'Gemini', 'openai': 'OpenAI'}
        label = (f"{names.get(engine.get('provider'), engine.get('provider') or '')} {engine.get('model') or ''}".strip()
                 or '다른 윤문 엔진 또는 설정')   # resume files before v2.5.7 do not name their engine
        return done, label
    except Exception:
        return 0, ''


def peek_guidance(source: Path, *, checkpoint_dir: Path | None = None, links_root: Path | None = None) -> tuple[str, str, str]:
    """(where, summary, table) of the reference table a run on this TXT would use, before
    it starts: the translation record, a sample analysis kept from an earlier run, or none."""
    from .textio import read_txt
    text, _ = read_txt(Path(source), 'ko')
    ref = find_reference(source, text, links_root)
    if reference_guidance(ref):
        return 'translation', reference_summary(ref), reference_guidance(ref)
    digest = sha256(text.encode('utf-8','surrogatepass')).hexdigest()
    cp = _owned_checkpoint(source, text, digest, checkpoint_dir, links_root)
    try:
        state = load_json(cp) if cp.exists() else {}
    except Exception:
        state = {}
    if (state.get('guidance_done') and str(state.get('guidance') or '').strip()
            and not old_style_analysis(state)):
        return 'analysis', '지난 실행의 샘플 분석', str(state.get('guidance'))
    if not state:
        # The same TXT edited after an earlier run: that run's sample analysis is used again.
        for _f, old in _carry_candidates(source, checkpoint_dir, cp, owner=_refinement_owner(source, text, links_root)):
            if (old.get('guidance_done') and old.get('guidance_source') == 'analysis'
                    and str(old.get('guidance') or '').strip() and not old_style_analysis(old)):
                return 'analysis', '지난 실행의 샘플 분석', str(old.get('guidance'))
            break
    return 'none', '', ''


# --- resume after the TXT was edited (v2.6.1) ---------------------------------------
# A resume file belongs to one exact text. When the same TXT (same path) was edited after
# a stopped run — a typo fixed, a line added, saved again with other line endings — the
# paragraphs that are still the same keep their finished edit; only changed ones are
# edited again. Matching is by the order of unchanged paragraphs, never by text alone,
# so a short line repeated elsewhere ("……") never takes another place's edit.
CARRY_SCAN = 20


def _para_keys(paragraphs) -> list[str]:
    return [sha256(p.text.encode('utf-8', 'surrogatepass')).hexdigest()[:12] for p in paragraphs]


def _path_key(path) -> str:
    try:
        return str(Path(path).resolve()).casefold()
    except OSError:
        return str(path).casefold()


UNFINISHED_SUFFIX = '.ko.partial.txt'
FINISHED_SUFFIX = '.ko.txt'


def is_unfinished_result(path) -> bool:
    """A translation result this app saved while untranslated paragraphs were left."""
    return translation_state(path) == '.partial'


def unfinished_sibling(source) -> Path | None:
    """book.ko.txt -> book.ko.partial.txt in the same folder: the unfinished result the
    translation wrote before it was finished (v2.6.7). None for any other name."""
    if translation_state(source) != '':
        return None
    return translation_sibling(source, '.partial')


def _carry_candidates(source: Path, checkpoint_dir: Path | None, exclude: Path, *, owner=''):
    """Resume files of earlier runs on this TXT's path with another text, newest first.
    A finished translation (book.ko.txt) also takes the runs on its unfinished result
    (book.ko.partial.txt) in the same folder (v2.6.7): finishing the translation changes
    only the paragraphs that were left untranslated."""
    root = Path(checkpoint_dir or DATA_DIR / 'refinement_jobs')
    try:
        files = sorted(root.glob('text-*.json'), key=lambda f: f.stat().st_mtime, reverse=True)
    except OSError:
        return
    me = _path_key(source)
    sibling = unfinished_sibling(source)
    accepted = {me} | ({_path_key(sibling)} if sibling is not None else set())
    for f in files[:CARRY_SCAN]:
        if f == exclude:
            continue
        try:
            old = load_json(f)
        except Exception:
            continue
        if old.get('schema') != 1 or not isinstance(old.get('para'), list):
            continue    # files of builds before v2.6.1 do not list their paragraphs
        if str(old.get('job_uid') or '') != owner:
            continue
        if _path_key(old.get('source') or '') not in accepted:
            continue
        yield f, old


def _matching_runs(old_keys, new_keys):
    """(old index, new index, length) of the runs of unchanged paragraphs, in order. The
    same beginning and end are taken first, so a typical edit (a few lines changed, line
    endings changed) is compared in an instant even for a long book."""
    a, b = list(old_keys), list(new_keys)
    head = 0
    while head < len(a) and head < len(b) and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < len(a) - head and tail < len(b) - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    runs = [(0, 0, head)] if head else []
    mid_a, mid_b = a[head:len(a) - tail], b[head:len(b) - tail]
    if mid_a and mid_b:
        for i, j, n in SequenceMatcher(None, mid_a, mid_b, autojunk=False).get_matching_blocks():
            if n:
                runs.append((head + i, head + j, n))
    if tail:
        runs.append((len(a) - tail, len(b) - tail, tail))
    return runs


def _carry_from_edited(source, paragraphs, state, provider_name, model, layout,
                       checkpoint_dir, cp) -> int:
    """Take the finished edits of unchanged paragraphs from an earlier run on this path
    (same editing engine and grouping only). Returns how many paragraphs were taken;
    state['carried_from'] names the TXT they came from."""
    for f, old in _carry_candidates(source, checkpoint_dir, cp, owner=str(state.get('job_uid') or '')):
        engine = old.get('engine') or {}
        if (engine.get('provider') != provider_name or str(engine.get('model')) != str(model)
                or list(old.get('layout') or []) != list(layout)):
            continue
        done = old.get('completed') or {}
        carried = {}
        for i, j, n in _matching_runs(old['para'], state['para']):
            if n == 1 and len(paragraphs[j].text.strip()) <= 10:
                continue    # a lone short line ("……", "응.") is edited again rather than guessed
            for k in range(n):
                body = done.get(str(i + k + 1))
                p = paragraphs[j + k]
                if isinstance(body, str) and body.strip() and not is_refusal_notice(body, p.text):
                    carried[str(p.pid)] = body
        if not carried:
            continue
        state['completed'] = carried
        state['carried_from'] = str(old.get('source') or '')
        for key in ('guidance', 'guidance_done', 'guidance_source'):
            if key in old:
                state[key] = old[key]
        state['guidance'] = _clip_lines(str(state.get('guidance') or ''), GUIDANCE_MAX)
        state['elapsed'] = float(old.get('elapsed') or 0.0)
        save_json(cp, state)
        try:
            f.unlink()     # its text no longer exists at this path; the new file replaces it
        except OSError:
            pass
        return len(carried)
    return 0


def prune_refinement_jobs(keep_days: int, root: Path | None = None) -> int:
    """Remove resume files nobody has continued for `keep_days` days (v2.6.1). A running
    or recently continued refinement rewrites its file after every group, so it is never
    this old. Losing one only means editing that book again; no TXT is touched."""
    if int(keep_days or 0) <= 0:
        return 0
    folder = Path(root or DATA_DIR / 'refinement_jobs')
    cutoff = time.time() - int(keep_days) * 86400
    removed = 0
    try:
        files = list(folder.glob('*.json')) + list(folder.glob('*.json.tmp'))
    except OSError:
        return 0
    for f in files:
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink(); removed += 1
        except OSError:
            pass
    return removed


def _residue_paragraphs(paragraphs, texts=None) -> int:
    texts = texts or {}
    from .front_matter import is_marked_line
    return sum(1 for p in paragraphs if _FOREIGN.search(texts.get(str(p.pid), p.text)) and not is_marked_line(p.text, p.pid))


_LEAD_SPACE = re.compile(r'^[ \t\u3000]*')
_TRAIL_SPACE = re.compile(r'[ \t\u3000]*$')


def finalize_body(original: str, body: str, punct: bool = False, quote_style: str = 'straight') -> str:
    """The paragraph as the result file holds it (v2.6.2). Applied only when the file is
    written: what was edited and kept for resuming stays exactly as the model wrote it.

    - The original's leading indentation (a full-width space, spaces) is kept: a model often
      drops it, and the layout of the book must not change with the editing.
    - With 문장부호 정리 on, the same Korean punctuation and quotation-mark style as a
      translation result (설정 [따옴표]), so a refined book never comes back in the
      model's own quote marks."""
    indent = _LEAD_SPACE.match(original or '').group(0)
    tail = _TRAIL_SPACE.search(original or '').group(0)      # the end of a line too (v2.6.2 보완)
    core = _TRAIL_SPACE.sub('', _LEAD_SPACE.sub('', body or '', count=1), count=1)
    from .brace_cleanup import clean_extra_braces
    text = indent + clean_extra_braces(original, core) + tail
    if punct:
        text = korean_punctuation(text, quote_style)
    return restore_marks(original, text)   # the original's invisible marks (v2.6.3)


def same_result(original: str, body: str) -> bool:
    """The edit says the same as the original once the result file's own tidying is done
    (v2.6.2 보완): quotation-mark shape, Chinese/Japanese punctuation and the spaces at either end
    do not make a paragraph "changed" (they were counted so up to v2.6.2)."""
    return (finalize_body(original, body, True, 'straight').strip()
            == finalize_body(original, original, True, 'straight').strip())


_PERIOD_COMMA_SPACE = re.compile(r'[.,\s\u3000]')


def only_period_comma(original: str, body: str) -> bool:
    """The edit changes full stops/commas and possibly spaces (v2.6.2 보완):
    "후후후." → "후후후," is no improvement, so the original is kept. A question or
    exclamation mark, changed word, or spacing-only correction is a real edit."""
    a = finalize_body(original, body, True, 'straight')
    b = finalize_body(original, original, True, 'straight')
    # A true spacing-only correction is a real Korean language correction.
    # Still reject edits that differ only in commas, periods and surrounding spacing.
    if re.sub(r'\s+', '', a) == re.sub(r'\s+', '', b):
        return False
    return a != b and _PERIOD_COMMA_SPACE.sub('', a) == _PERIOD_COMMA_SPACE.sub('', b)


# --- paragraph guard (v2.6.2 보완) ---------------------------------------------------------
# The continuity review is asked only for a whole group and a small model often answers
# "SAME" anyway, so a few edits that drop a line of dialogue, add one, cut the narration or
# turn 반말 into 존댓말 reached the result. Each paragraph is now checked on its own, by
# general rules (no word lists); a paragraph that fails keeps its original text and is
# recorded as 원문 보존, so "보존한 문단만 다시 시도" can try it again later.
_QUOTE_SPAN = re.compile(r'"[^"\n]*"')   # dialogue; '…' marks thoughts or emphasis
_HANGUL_CHAR = re.compile(r'[가-힣]')
GUARD_PART_MIN = 6          # Hangul letters a part (dialogue or narration) needs to be judged
GUARD_KEEP = 0.5            # a part may not shrink below half
GUARD_TOTAL_MIN = 20        # a paragraph this long may not shrink below GUARD_TOTAL_KEEP
GUARD_TOTAL_KEEP = 0.6
GUARD_GROW = 1.3            # dialogue may not grow by more than this ...
GUARD_GROW_MIN = 4          # ... and this many letters (a new line of speech)
GUARD_MOVED_MIN = 3          # letter pairs of the held paragraph's lost text found in a neighbour
GUARD_TITLE_MAX = 15         # a line this short with no closing mark is a heading: kept as it is
_LINE_MARK = re.compile(r'[.,!?…。，！？"“”‘’\'「」『』~]')    # a heading has none of these


def _speech_parts(text: str):
    """(number of quoted spans, Hangul inside them, Hangul outside them), quotation marks of
    every shape counted alike."""
    t = korean_punctuation(text or '', 'straight') if _HANGUL_CHAR.search(text or '') else (text or '')
    spans = _QUOTE_SPAN.findall(t)
    inside = sum(len(_HANGUL_CHAR.findall(x)) for x in spans)
    outside = len(_HANGUL_CHAR.findall(_QUOTE_SPAN.sub(' ', t)))
    return len(spans), inside, outside


def paragraph_guard(original: str, body: str, pid: int | None = None) -> str:
    """Why this edit of one paragraph must not be kept ('' when it may)."""
    if same_result(original, body):
        return ''
    from .book_overview import is_info_line
    if is_info_line(original):
        return '소제목·짧은 줄'      # 원문 정보 · 번역 결과 lines of the 간략 요약 (v2.7.4)
    if pid is not None:
        from .front_matter import is_marked_line
        if is_marked_line(original, pid):
            return '원문 병기 제목'     # 육침성전(陆沉星传): the original stays (v2.7.4)
    if (not _LINE_MARK.search(original or '') and len(_HANGUL_CHAR.findall(original or '')) <= GUARD_TITLE_MAX
            and not _QUOTE_SPAN.search(original or '')):
        return '소제목·짧은 줄'      # "유괴된 레이부진", "옷을 벗겨내다": a heading is never rewritten
    n_o, in_o, out_o = _speech_parts(original)
    n_b, in_b, out_b = _speech_parts(body)
    if n_o != n_b:
        return '대사 수 변화'
    if in_o >= GUARD_PART_MIN and in_b < in_o * GUARD_KEEP:
        return '대사 줄어듦'
    if in_b - in_o >= GUARD_GROW_MIN and in_b > in_o * GUARD_GROW:
        return '대사 늘어남'
    if out_o >= GUARD_PART_MIN and out_b < out_o * GUARD_KEEP:
        return '서술 줄어듦'
    if in_o + out_o >= GUARD_TOTAL_MIN and in_b + out_b < (in_o + out_o) * GUARD_TOTAL_KEEP:
        return '분량 크게 줄어듦'
    if speech_level_changed(original, body):
        return '존댓말·반말 변화'
    return ''


# Seconds to wait before asking again after a temporary server error, before the run stops
# on it (v2.7.2).
TRANSIENT_WAITS = (10, 30, 60)

# Letters of work one request costs apart from its paragraphs (instructions, reference table,
# context before and after, paragraph IDs), for the remaining-time estimate (v2.7.2).
GROUP_WORK = 300

CONTEXT_REACH = 6     # paragraphs before/after one that the request also showed the model


def guard_paragraphs(parts, bodies, book=None, *, boxed=None) -> dict:
    """{pid: reason} of the paragraphs whose edit is not kept. When a held paragraph lost text
    that now appears in the edit of the paragraph next to it (a line moved across paragraphs),
    that neighbour is held too, so a sentence is never kept twice or lost.

    `book` (all paragraphs, pid n at index n-1) lets the content check (v2.7.2) see the
    paragraphs around each one, so an edit that copied one of them in is caught."""
    held = {}
    # v2.7.9.7: every line of the 간략 요약 block at the top (summary, file name, 원문 정보)
    # is kept as it is: it is not the book.
    from .book_overview import summary_pids
    if boxed is None:
        boxed = summary_pids(book) if book else set()
    for p, b in zip(parts, bodies):
        if p.pid in boxed and not same_result(p.text, b):
            held[p.pid] = '간략 요약'
            continue
        why = paragraph_guard(p.text, b, p.pid)
        if not why:
            others = ()
            if book:
                lo, hi = max(0, p.pid - 1 - CONTEXT_REACH), min(len(book), p.pid + CONTEXT_REACH)
                others = [book[j].text for j in range(lo, hi) if j != p.pid - 1]
            why = hold_reason(p.text, b, others)
        if why:
            held[p.pid] = why
    if held:
        first = dict(held)
        for i, (p, b) in enumerate(zip(parts, bodies)):
            if p.pid in held:
                continue
            gained = _bigrams(b) - _bigrams(p.text)
            for j in (i - 1, i + 1):
                if 0 <= j < len(parts) and parts[j].pid in first:
                    lost = _bigrams(parts[j].text) - _bigrams(bodies[j])
                    if len(gained & lost) >= GUARD_MOVED_MIN:
                        held[p.pid] = '이웃 문단과 섞임'
                        break
    return held


def assemble(paragraphs, completed, punct=None, quote_style='straight'):
    """punct=None: the bodies exactly as stored (the raw edit, as before v2.6.2)."""
    if punct is None:
        return ''.join(p.prefix_before + restore_marks(p.text, completed.get(str(p.pid), p.text)) + p.separator_after for p in paragraphs)
    return ''.join(p.prefix_before + finalize_body(p.text, completed.get(str(p.pid), p.text), punct, quote_style)
                   + p.separator_after for p in paragraphs)


_SOURCE_LABEL = {'translation': '번역 기록', 'analysis': '샘플 분석', 'none': '없음'}


def run_refinement(source: Path, output: Path, provider, model: str, key: str,
                   *, stop=lambda: False, progress=lambda done, total, issues: None,
                   checkpoint_dir: Path | None = None, max_chars=None, max_items=36,
                   analysis_engine=None, event=lambda message: None,
                   links_root: Path | None = None, update_existing: bool = False,
                   punct: bool | None = None, quote_style: str = 'straight',
                   on_edited=None, on_stats=None, log_path=None, on_log=None,
                   fresh=False):
    """Save each accepted group durably; invalid answers preserve original text.

    Source and any pre-existing output remain untouched until a complete pass.
    `update_existing` lets a finished run retry its failed paragraphs into its own
    result file, only while that file is exactly what the run wrote.
    `punct` (v2.6.2): None writes the bodies as stored; True/False writes them through
    finalize_body (indentation kept, Korean punctuation and `quote_style` when True), as the
    window does with the 문장부호·따옴표 settings. `on_edited(rows)` receives each newly kept
    group as (pid, original, result text) for the window's live view. `on_stats(dict)` gets the
    running counts the window shows (request i of n, replies, retries, reviews, changed and
    identical paragraphs) and `log_path` receives every event worth keeping, timestamped
    (run_log_path(output) from the window; None keeps no log file).
    `fresh` (v2.7.3, [처음부터 다시]): the edits of an earlier run on this text are not used —
    every paragraph is edited again — while its reference table (sample analysis) is kept.
    The window moves an earlier result out of the way first.
    """
    started = time.monotonic()
    source, output = Path(source), Path(output)
    if source.resolve() == output.resolve():
        raise ValueError('원본과 결과 파일 경로가 같습니다.')
    # Reject oversized books *before* loading or contacting a paid model.
    if source.stat().st_size >= MAX_REFINEMENT_BYTES:
        raise ValueError(f'한국어 소설 재정비는 {MAX_REFINEMENT_LABEL} 미만 TXT만 지원합니다. 더 큰 소설은 나눠 주세요.')
    from .textio import read_txt
    text, _encoding = read_txt(source, 'ko')
    if not text.strip():
        raise ValueError('교정할 본문이 없습니다.')
    paragraphs = split_paragraphs(text)
    provider_name = str(getattr(provider, 'name', ''))
    if max_chars is None:
        max_chars = default_max_chars(provider_name)
    groups = group_paragraphs(paragraphs, max_chars, max_items)
    protected = confirmed_summary_pids(paragraphs)
    from .book_overview import summary_pids
    boxed = summary_pids(paragraphs)
    batch_policy = LocalRefinementBatchPolicy(max_items, max_chars) if provider_name == 'local' else None
    analysis_provider,analysis_model,analysis_key = analysis_engine or (provider,model,key)
    digest = sha256(text.encode('utf-8','surrogatepass')).hexdigest()
    identity = job_identity(digest, provider_name, model, max_chars, max_items)
    legacy_identity = _legacy_identity(digest, provider_name, model, max_chars, max_items,
                                       analysis_model, getattr(analysis_provider,'name',''))
    owner = _refinement_owner(source, text, links_root)
    cp = _owned_checkpoint(source, text, digest, checkpoint_dir, links_root)
    legacy = checkpoint_path(source, checkpoint_dir)
    if not owner and not cp.exists() and legacy.exists():
        try:
            cp.parent.mkdir(parents=True, exist_ok=True)
            legacy.replace(cp)          # an earlier build's run on this file continues
        except OSError:
            cp = legacy
    state = {'schema':1, 'identity':identity, 'completed':{}, 'issues':{}, 'source':str(source),
             'engine':{'provider':provider_name, 'model':str(model)}}
    state['job_uid'] = owner
    old = {}
    if cp.exists():
        try:
            old = load_json(cp)
        except Exception:
            old = {}
        if (old.get('schema') == 1 and str(old.get('job_uid') or '') == owner
                and old.get('identity') in (identity, legacy_identity)):
            state['guidance']=_clip_lines(str(old.get('guidance') or ''), GUIDANCE_MAX)
            state['guidance_done']=bool(old.get('guidance_done'))
            state['guidance_source']=str(old.get('guidance_source') or ('analysis' if state['guidance'] else 'none'))
            if not fresh:
                by_pid = {str(p.pid): p.text for p in paragraphs}
                state['completed'] = {str(k):v for k,v in old.get('completed',{}).items()
                                      if isinstance(v,str) and v.strip() and not is_refusal_notice(v, by_pid.get(str(k),''))}
                state['issues'] = {str(k):str(v) for k,v in old.get('issues',{}).items()}
                # Time already spent on this book in earlier runs (stopped and resumed).
                state['elapsed']=float(old.get('elapsed') or 0.0)
                if old.get('finished'):
                    state['output_sha']=str(old.get('output_sha') or '')
        else:
            old = {}
    state['para'] = _para_keys(paragraphs)
    state['layout'] = [max_chars, max_items]
    # Never overwrite an earlier result, except this run's own untouched result.
    if output.exists() and output.read_bytes():
        if not (update_existing and old.get('finished') and state.get('output_sha')
                and state['output_sha'] == _file_sha(output)):
            raise FileExistsError('이미 같은 이름의 결과가 있습니다. 다른 출력 파일명을 선택하세요.')
    carried = 0
    if not old and not fresh:
        try:
            carried = _carry_from_edited(source, paragraphs, state, provider_name, model,
                                         (max_chars, max_items), checkpoint_dir, cp)
        except Exception:
            carried = 0      # never stops a run; it simply starts from the beginning
    earlier = float(state.get('elapsed') or 0.0)

    # Run log and counts for the window (v2.6.2). Each event also goes to the log file, except
    # the per-request "윤문 요청 중" status (each kept group gets its own ✓ line instead).
    report_event = event
    resuming = bool(state['completed']) or bool(update_existing)
    _start_run_log(log_path, resuming)

    def log(line):
        """A line for the run log file and the window's 작업 기록 (which shows it timestamped)."""
        append_run_log(log_path, line)
        if on_log is not None:
            try:
                on_log(str(line))
            except Exception:
                pass

    def event(message):
        report_event(message)
        if not str(message).startswith('윤문 요청 중'):
            log(message)

    stats = {'groups': len(groups), 'group': 0, 'paragraphs': len(paragraphs), 'requests': 0,
             'retries': 0, 'reviews': 0, 'reply_last': 0.0, 'reply_total': 0.0, 'replies': 0,
             'changed': 0, 'identical': 0,
             'run_changed': 0, 'run_identical': 0,
             # Work left for the remaining-time estimate (v2.7.2): letters of the paragraphs this
             # run still has to edit plus a share for each request they need, and how much of it
             # is done. Only this run's work counts: a stopped run that is resumed has finished
             # paragraphs inside the groups it asks again (held ones are tried again), and
             # counting those made the estimate far too short. Paragraph counts made a book whose
             # first part is short dialogue lines look about to finish.
             'work_total': 0.0, 'work_done': 0.0, 'run_paragraphs': 0, 'run_done': 0}
    low_rate_warned = [False]
    todo_ids = set()          # filled once the finished paragraphs are known (below)

    def plan_work():
        todo_ids.clear()
        todo_ids.update(str(p.pid) for p in paragraphs if str(p.pid) not in state['completed'])
        groups_left = sum(1 for g in groups if any(str(p.pid) in todo_ids for p in g))
        stats['work_total'] = float(sum(len(p.text) for p in paragraphs if str(p.pid) in todo_ids)
                                    + GROUP_WORK * groups_left)
        stats['run_paragraphs'] = len(todo_ids)

    def account(group):
        """Add the work of a group just asked: its paragraphs of this run now kept or held
        (원문 보존), and the request share in the same proportion. Paragraphs left unfinished
        by a stop are not counted."""
        mine = [p for p in group if str(p.pid) in todo_ids]
        if not mine or stop():
            return
        done = [p for p in mine if str(p.pid) in state['completed'] or str(p.pid) in state['issues']]
        stats['work_done'] += sum(len(p.text) for p in done) + GROUP_WORK * len(done) / len(mine)
        stats['run_done'] += len(done)

    def publish():
        if on_stats is not None:
            try:
                on_stats(dict(stats))
            except Exception:
                pass      # the window's counts never stop a run

    def elapsed() -> float:
        return earlier + (time.monotonic() - started)

    def save():
        state['elapsed'] = round(elapsed(), 1)
        _save_state(cp, state)
    valid_ids = {str(p.pid) for p in paragraphs}
    state['completed']={k:v for k,v in state['completed'].items() if k in valid_ids}
    by_text = {str(p.pid): p.text for p in paragraphs}
    for k, v in state['completed'].items():          # paragraphs kept from an earlier run
        stats['identical' if same_result(by_text.get(k, ''), v) else 'changed'] += 1
    try:
        size_mb = source.stat().st_size / 1e6
    except OSError:
        size_mb = 0.0
    log(('===== 이어서 시작 · ' if resuming else '===== 재정비 시작 · ')
                   + f'{source.name} · {size_mb:,.1f}MB · {len(paragraphs):,}문단 · 윤문 요청 {len(groups):,}묶음'
                   + f' · {provider_name} {model}'
                   + (f' · 이미 다듬은 {len(state["completed"]):,}문단' if state['completed'] else ''))
    publish()
    carried_from = str(state.pop('carried_from', '') or '')
    if carried and carried_from and is_unfinished_result(carried_from):
        event(f'미완료 번역({Path(carried_from).name})에서 다듬어 둔 {len(state["completed"]):,}문단을 이어서 사용 · 새로 번역된 문단만 다듬음'
              ' · 끝나면 미완료본의 재정비 결과(.ko.partial.refined.txt)는 지워도 됨')
    elif carried:
        event(f'TXT가 바뀌었지만 그대로인 {len(state["completed"]):,}문단은 이전 실행에서 다듬은 것을 이어서 사용 · 바뀐 문단만 다시 다듬음')
    elif state['completed'] and not old.get('finished'):
        event(f'이전 실행에서 다듬은 {len(state["completed"]):,}문단은 건너뛰고 이어서 진행')
    # Keep the persisted identity/layout; only mark demonstrably excluded
    # metadata as complete. Other held paragraphs are still retried as before.
    excluded_now = [p for p in paragraphs if p.pid in protected and str(p.pid) not in state['completed']]
    if excluded_now:
        for p in excluded_now:
            state['completed'][str(p.pid)] = p.text
            state['issues'].pop(str(p.pid), None)
        stats['identical'] += len(excluded_now)
        event(f'작품 소개·간략 요약 윤문 제외 · {len(excluded_now):,}문단 그대로 사용 (AI 요청 없음)')
        save()
        publish()
    residue_before = _residue_paragraphs(paragraphs)

    # Reference table: the translation's own speech table and glossary when this TXT is
    # a result of this app; otherwise one bounded sample analysis.
    ref = find_reference(source, text, links_root)
    names = [str(n) for n in ((ref or {}).get('names') or [])]
    if not reference_guidance(ref):
        ref = None
        if state.get('guidance_source') == 'translation':
            state['guidance_done'] = False
    if ref and state.get('guidance_done') and (state.get('guidance_source') != 'translation'
                                               or state.get('guidance') != reference_guidance(ref)):
        # The translation's own table wins over a table kept from an earlier run (v2.6.1): a run
        # stopped while no translation record was found (a sample analysis), or one whose
        # translation was redone since. The window shows this table; the run now uses it too.
        # Finished paragraphs are kept (the table is not part of what makes them reusable).
        state['guidance_done'] = False
        if state.get('guidance_source') != 'translation':
            event('번역 기록을 찾음 · 이전 실행의 샘플 분석 대신 번역 기준표를 씀 (다듬은 문단은 그대로 이어짐)')
    if not ref and state.get('guidance_done') and old_style_analysis(state):
        # A run stopped before v2.6.2 보완 3 kept a free-text sample analysis: it is made again the
        # way the translation makes its table. Finished paragraphs are kept as they are.
        state['guidance_done'] = False
        event('이전 실행의 샘플 분석은 예전 방식이라 책 전체의 이름·대사로 다시 만듦 (다듬은 문단은 그대로 이어짐)')
    if not state.get('guidance_done'):
        if ref:
            state['guidance'] = reference_guidance(ref)
            state['guidance_source'] = 'translation'
            event('번역 기준표 사용 · ' + reference_summary(ref))
        else:
            state['guidance'] = prepare_guidance(paragraphs,analysis_provider,analysis_model,analysis_key,stop=stop,event=event)
            state['guidance_source'] = 'analysis' if state['guidance'] else 'none'
            if stop():
                save()
                log(_stop_line(state, paragraphs, elapsed()))
                return {'status':'stopped','done':len(state['completed']),'total':len(paragraphs),
                        'issues':len(state['issues']),'seconds':elapsed()}
        state['guidance_done']=True
        save()
    else:
        kept = str(state.get('guidance') or '')
        event('기준표: ' + _SOURCE_LABEL.get(state.get('guidance_source',''), '없음') + ' (이전 실행에서 이어 씀)'
              + (' · ' + guidance_counts(kept) if kept and state.get('guidance_source') == 'analysis' else ''))
    guidance = state.get('guidance','')
    confirmed = state.get('guidance_source') == 'translation'
    # Names the content check watches (v2.7.2): the translation's confirmed names, or the
    # speakers of the sample analysis's 말투표 when this TXT has no translation record.
    guard_names = list(dict.fromkeys(names + [n for row in guidance_tables(guidance)[0] for n in row[:2]
                                              if len(n) >= 2 and _HANGUL_CHAR.search(n)]))
    # The window shows this table at once (v2.6.2 보완 3), not only after the run ends.
    stats['guidance'] = guidance
    stats['guidance_source'] = state.get('guidance_source', 'none')
    plan_work()
    publish()
    # The paragraphs finished in earlier runs, shown before the first request (v2.7.2): the
    # window counts its pace from there, so they are never taken for this run's work.
    progress(len(state['completed']),len(paragraphs),len(state['issues']))
    for index, group in enumerate(groups):
        if stop():
            save()
            log(_stop_line(state, paragraphs, elapsed()))
            return {'status':'stopped', 'done':len(state['completed']), 'total':len(paragraphs),
                    'issues':len(state['issues']), 'seconds':elapsed()}
        if all(str(p.pid) in state['completed'] for p in group):
            progress(len(state['completed']),len(paragraphs),len(state['issues']))
            continue
        stats['group'] = index + 1
        first_ask = [True]       # later asks for the planned batch (halves, single paragraphs) are retries
        batch_outcome = [None]
        used_cap = [0]
        split_planned = [False]
        group_start = time.monotonic()
        review_seconds = [0.0]
        edit_seconds = [0.0]
        publish()
        # The context before the group is the text as already edited (v2.6.2), so a group goes
        # on in the voice of the edited lines before it; the original where none was kept.
        previous = ''.join(state['completed'].get(str(p.pid), p.text) + p.separator_after
                           for p in paragraphs[max(0,group[0].pid-7):group[0].pid-1])
        next_index = group[-1].pid
        following = ''.join(p.text + p.separator_after for p in paragraphs[next_index:next_index+5])
        def request(ps):
            before, after = previous, following
            if split_planned[0]:
                before = ''.join(state['completed'].get(str(p.pid), p.text) + p.separator_after
                                 for p in paragraphs[max(0, ps[0].pid-7):ps[0].pid-1])
                after = ''.join(p.text + p.separator_after for p in paragraphs[ps[-1].pid:ps[-1].pid+5])
            system,user = refinement_prompt(ps,before,after,guidance,confirmed)
            retry = not first_ask[0]
            cap = local_edit_output_cap(provider, system, user, ps, retry=retry)
            used_cap[0] = cap
            event(f'윤문 요청 중 · {ps[0].pid}~{ps[-1].pid}문단 · {getattr(provider,"name","AI")}')
            # 'edit' + the paragraph IDs: a local LLM is held to every ID (structured output).
            if not first_ask[0]:
                stats['retries'] += 1
            first_ask[0] = False
            stats['requests'] += 1
            asked_at = time.monotonic()
            try:
                response = _ask(provider,TranslationRequest(model,system,user,temperature=.2,timeout=300,
                                                           purpose='edit', max_output=cap,
                                                           paragraph_ids=tuple(f'P{p.pid:06d}' for p in ps)),key,stop)
            finally:
                edit_seconds[0] += time.monotonic() - asked_at
            took = time.monotonic() - asked_at
            if provider_name == 'local':
                usage = getattr(provider, 'last_usage', None) or {}
                speed = getattr(provider, 'last_speed', None)
                detail = (f' · 입출력 {usage["input"]:,}/{usage["output"]:,}토큰'
                          if isinstance(usage, dict) and all(isinstance(usage.get(k), int) for k in ("input", "output")) else '')
                if isinstance(speed, (int, float)) and speed > 0:
                    detail += f' · 생성 {speed:.1f}토큰/초'
                if cap:
                    detail += f' · 윤문 출력 상한 {cap:,}토큰'
                log(f'로컬 윤문 응답 · {len(ps)}문단 · {sum(len(p.text) for p in ps):,}자 · {took:.1f}초' + detail)
            stats['reply_last'] = took; stats['reply_total'] += took; stats['replies'] += 1
            publish()
            accepted,rejected,refused=verified_partial_reply(response.text,ps)
            # A one-line shift keeps every ID, so the checks below would pass it: no edited
            # paragraph of a shifted reply is kept, the group is asked again in halves.
            shift=shift_run(ps,accepted)
            if shift >= SHIFT_RUN_MIN:
                raise ShiftedReply(f'대사 시작 따옴표가 {shift}문단 연속 이웃 문단과 맞음')
            if rejected and len(accepted)+len(rejected)==len(ps):
                raise PartialRefinementRefused(accepted,rejected,refused)
            if not rejected and len(ps) >= 3 and len(accepted) == len(ps)-1:
                missing=next(p.pid for p in ps if p.pid not in accepted)
                raise MissingParagraph(accepted, missing)
            return model_reply_to_text(response.text,ps)
        def request_with_cap_fallback(parts):
            try:
                return request(parts)
            except ProviderError as exc:
                if exc.kind != ErrorKind.FORMAT or not used_cap[0]:
                    raise
                # A new ceiling must never turn a previously valid edit into a
                # permanently held paragraph. Retry this exact batch uncapped once.
                event('윤문 출력 상한 요청 이상 · 같은 문단을 기존 출력 한도로 다시 요청')
                return request(parts)

        def ask_patiently(parts):
            """request(), waiting out a temporary server error (busy, restarting, a dropped
            connection) a few times before the run stops on it (v2.7.2). Until then one such
            error stopped a whole refinement."""
            for attempt in range(len(TRANSIENT_WAITS) + 1):
                try:
                    return request_with_cap_fallback(parts)
                except ProviderError as exc:
                    if exc.kind != ErrorKind.TRANSIENT or attempt == len(TRANSIENT_WAITS):
                        raise
                    wait = TRANSIENT_WAITS[attempt]
                    event(f'일시 오류 · {wait}초 뒤 다시 요청 ({attempt + 1}/{len(TRANSIENT_WAITS)}) · {exc.message[:80]}')
                    log(f'일시 오류 · {parts[0].pid:,}~{parts[-1].pid:,}문단 · {wait}초 뒤 다시 요청 '
                        f'({attempt + 1}/{len(TRANSIENT_WAITS)}): {exc.message[:160]}')
                    until = time.monotonic() + wait
                    while time.monotonic() < until:
                        if stop():
                            raise TranslationCancelled('사용자 중지')
                        time.sleep(0.2)

        def recover(parts, *, planned=False):
            if stop():
                return
            try:
                bodies = ask_patiently(parts)
            except Exception as exc:
                if isinstance(exc, TranslationCancelled):
                    # Stopped mid-request: these paragraphs stay unfinished (not failed) and
                    # are edited when the same TXT is resumed.
                    return
                if isinstance(exc, MissingParagraph):
                    # Keep the other paragraphs; ask again only for the missing one and the
                    # paragraph before it (where its text was likely merged), one at a time.
                    order=[p.pid for p in parts]
                    i=order.index(exc.missing)
                    neighbour=order[i-1] if i>0 else order[i+1]
                    keep=[p for p in parts if p.pid in exc.accepted and p.pid!=neighbour]
                    redo=[p for p in parts if p.pid in (exc.missing, neighbour)]
                    event(f'문단 1개 누락 · 나머지 {len(keep)}문단 유지, {len(redo)}문단만 한 문단씩 다시 요청')
                    if keep:
                        finish(keep,[exc.accepted[p.pid] for p in keep])
                    for p in redo:
                        recover([p])
                    return
                if isinstance(exc, PartialRefinementRefused):
                    n_ref=len(exc.refused); n_bad=len(exc.rejected)-n_ref
                    event(f'일부 문단 실패 · 정상 윤문 {len(exc.accepted)}문단 검토 후 유지, '
                          f'거부 {n_ref}문단 원문 보존, 검증 실패 {n_bad}문단 다시 요청')
                    keep=[p for p in parts if p.pid in exc.accepted]
                    if keep:
                        # Same continuity review as a fully valid reply (never skipped).
                        finish(keep,[exc.accepted[p.pid] for p in keep])
                    for p in parts:
                        if p.pid in exc.refused:
                            state['issues'][str(p.pid)]=exc.rejected[p.pid]
                        elif p.pid in exc.rejected:
                            if len(parts) > 1:
                                recover([p])          # a formatting slip: ask once more alone
                            else:
                                state['issues'][str(p.pid)]=exc.rejected[p.pid]
                    return
                if isinstance(exc, RefinementRefused):
                    event(f'윤문 거부 감지 · {parts[0].pid}~{parts[-1].pid}문단 원문 보존')
                    for p in parts:
                        state['issues'][str(p.pid)] = '모델 윤문 거부 · 원문 보존'
                    return
                if isinstance(exc, ProviderError):
                    if exc.kind in (ErrorKind.AUTH, ErrorKind.KEY_BLOCKED, ErrorKind.QUOTA,
                                    ErrorKind.FATAL):
                        save()
                        raise
                    # Policy/explicit refusals are not formatting mistakes;
                    # retrying smaller excerpts wastes time and API requests.
                    if exc.kind in (ErrorKind.POLICY, ErrorKind.REFUSAL, ErrorKind.SAFETY):
                        event(f'모델 정책 거부 · {parts[0].pid}~{parts[-1].pid}문단 원문 보존')
                        for p in parts:
                            state['issues'][str(p.pid)]='모델 정책 거부 · 원문 보존'
                        return
                    if exc.kind == ErrorKind.FORMAT:
                        if planned:
                            batch_outcome[0] = True
                        # The reply itself went wrong (the model looped — caught by the app or
                        # stopped by the server —, ran out of room, or came back empty): like a
                        # malformed reply, ask again in halves, then keep a lone paragraph as is
                        # (v2.7.2; it stopped the whole refinement before).
                        event(f'모델 응답 이상 · {len(parts)}문단 묶음을 나눠 다시 요청 · {exc.message[:80]}')
                        log(f'모델 응답 이상 · {parts[0].pid:,}~{parts[-1].pid:,}문단 · {exc.message[:160]}')
                        if len(parts) > 1:
                            midpoint = len(parts) // 2
                            recover(parts[:midpoint])
                            recover(parts[midpoint:])
                        else:
                            state['issues'][str(parts[0].pid)] = '모델 응답 이상(' + exc.message[:60] + ') · 원문 보존'
                        return
                    save()
                    raise
                if not isinstance(exc, ValueError):
                    save()
                    raise
                if planned and not isinstance(exc, RefinementRefused):
                    batch_outcome[0] = True
                if isinstance(exc, ShiftedReply):
                    event(f'문단 밀림 의심({exc}) · {len(parts)}문단 묶음을 나눠 다시 요청 · 밀린 윤문은 쓰지 않음')
                else:
                    event(f'문단 형식 검증 실패 · {len(parts)}문단 묶음 재시도')
                # Only malformed paragraph formatting is split, not refusals or service errors.
                if len(parts) > 1:
                    midpoint = len(parts) // 2
                    recover(parts[:midpoint])
                    recover(parts[midpoint:])
                else:
                    state['issues'][str(parts[0].pid)] = type(exc).__name__ + ': ' + str(exc)[:250]
                return
            if planned:
                batch_outcome[0] = False
            finish(parts, bodies)

        def timed_review(original, edited, provider, model, key, *, stop, event, reason):
            started_review = time.monotonic()
            try:
                return continuity_check(original, edited, provider, model, key, stop=stop, event=event, reason=reason)
            finally:
                if reason:
                    review_seconds[0] += time.monotonic() - started_review

        def review_doubts(parts, bodies, doubts):
            """The doubtful paragraphs of a group in one continuity review. Returns the parts
            and bodies to keep: all of them when the review finds the meaning unchanged;
            without the doubtful ones when it does not, or cannot be asked (kept as 원문 보존,
            so "보존한 문단만 다시 시도" can try them again), or the run is stopping (left
            unfinished, edited again on resume)."""
            pick = [i for i, p in enumerate(parts) if p.pid in doubts]
            rest = lambda: ([p for p in parts if p.pid not in doubts],
                            [b for p, b in zip(parts, bodies) if p.pid not in doubts])
            if stop():
                return rest()
            first = doubts[parts[pick[0]].pid]
            stats['reviews'] += 1
            try:
                same = timed_review(strip_marks('\n'.join(parts[i].text for i in pick)),
                                        '\n'.join(bodies[i] for i in pick),
                                        provider, model, key, stop=stop, event=event, reason=first)
            except TranslationCancelled:
                return rest()
            except ProviderError:
                same = None
            if same and not stop():
                log(f'연속성 확인({first}) → 이상 없음 · ' + ', '.join(f'{parts[i].pid:,}' for i in pick) + '문단 유지')
                return parts, bodies
            if same is None or not same:
                note = '연속성 검토 실패' if same is None else '연속성 검토 불일치'
                for i in pick:
                    state['issues'][str(parts[i].pid)] = f'{note}({doubts[parts[i].pid]}) · 원문 보존'
                log(f'원문 유지 · {len(pick)}문단 ({note}: {first}) · '
                    + ', '.join(f'{parts[i].pid:,}' for i in pick) + '문단')
            return rest()

        def finish(parts, bodies):
            """Continuity review of validated edits, then store them."""
            held = guard_paragraphs(parts, bodies, paragraphs, boxed=boxed)
            if held:
                for p in parts:
                    if p.pid in held:
                        state['issues'][str(p.pid)] = held[p.pid] + ' · 원문 보존'
                kinds = {}
                for why in held.values():
                    kinds[why] = kinds.get(why, 0) + 1
                log(f'원문 유지 · {len(held)}문단 (' + ', '.join(f'{k} {v}' for k, v in kinds.items()) + ') · '
                    + ', '.join(f'{pid:,}' for pid in sorted(held)) + '문단')
                keep = [(p, b) for p, b in zip(parts, bodies) if p.pid not in held]
                if not keep:
                    publish()
                    return
                parts = [p for p, _ in keep]; bodies = [b for _, b in keep]
            original = strip_marks('\n'.join(p.text for p in parts))   # never sent to the model
            rewritten = '\n'.join(bodies)
            reason = review_reason(parts, bodies, names)
            if not reason:
                # v2.7.2: single paragraphs whose edit may have changed the meaning (a sentence
                # left out, a name changed) are reviewed together in one short request; the
                # group review above already covers them when it runs.
                doubts = {p.pid: why for p, b in zip(parts, bodies) if (why := doubt_reason(p.text, b, guard_names))}
                if doubts:
                    parts, bodies = review_doubts(parts, bodies, doubts)
                    if not parts:
                        publish()
                        return
                    original = strip_marks('\n'.join(p.text for p in parts))
                    rewritten = '\n'.join(bodies)
            if reason and stop():
                # A suspect edit is never kept unreviewed: left unfinished, it is edited
                # again when the same TXT is resumed.
                return
            if reason:
                stats['reviews'] += 1
            try:
                consistent=timed_review(original,rewritten,provider,model,key,stop=stop,event=event,reason=reason)
            except TranslationCancelled:
                return      # stopped during the review: never kept unreviewed, edited again on resume
            except ProviderError:
                # The review was needed (length, speech level or a name changed) but could
                # not be done: keep the original so a possible change of meaning never
                # slips into the result. "보존한 문단만 다시 시도" retries these later.
                event(f'연속성 검토 요청 실패 · {len(parts)}문단 원문 보존(나중에 다시 시도 가능)')
                for p in parts:
                    state['issues'][str(p.pid)]='연속성 검토 실패('+reason+') · 원문 보존'
                return
            if not consistent:
                event(f'연속성 검토 불일치 · {len(parts)}문단 분할 검증')
                if len(parts)>1:
                    middle=len(parts)//2
                    recover(parts[:middle]);recover(parts[middle:])
                else:
                    state['issues'][str(parts[0].pid)]='연속성 검토 불확실('+reason+') · 원문 보존'
                return
            if reason:
                log(f'연속성 확인({reason}) → 이상 없음 · {parts[0].pid}~{parts[-1].pid}문단 유지')
            changed_now = 0
            bodies = [p.text if only_period_comma(p.text, body) else body for p, body in zip(parts, bodies)]
            for p, body in zip(parts, bodies):
                state['completed'][str(p.pid)] = body
                state['issues'].pop(str(p.pid), None)
                changed_now += not same_result(p.text, body)
            stats['changed'] += changed_now; stats['identical'] += len(parts) - changed_now
            stats['run_changed'] += changed_now; stats['run_identical'] += len(parts) - changed_now
            seen = stats['run_changed'] + stats['run_identical']
            if not low_rate_warned[0] and seen >= LOW_RATE_AFTER and stats['run_changed'] < seen * LOW_RATE:
                low_rate_warned[0] = True
                log(f'⚠ 변경률 낮음 · 이번 실행에서 다듬은 {seen:,}문단 중 {stats["run_changed"] * 100 // seen}%만 문장이 바뀜 · '
                    '모델이 대부분 그대로 두고 있습니다. [실시간 결과]에서 전·후를 확인하고, 계속 낮으면 [안전 중지] 후 다른 모델을 써 보세요')
            log(f'✓ 요청 {stats["group"]:,}/{stats["groups"]:,} · {parts[0].pid:,}~{parts[-1].pid:,}문단'
                                     f' · 변경 {changed_now} · 동일 {len(parts) - changed_now}'
                                     f' · 응답 {stats["reply_last"]:.0f}초')
            publish()
            if on_edited is not None:
                try:
                    on_edited([(p.pid, p.text, body if punct is None else finalize_body(p.text, body, punct, quote_style))
                               for p, body in zip(parts, bodies)])
                except Exception:
                    pass      # the live view never stops a run

        remaining = [p for p in group if str(p.pid) not in state['completed']]
        if remaining:
            planned_batches = batch_policy.batches(remaining) if batch_policy else [remaining]
            split_planned[0] = len(planned_batches) > 1
            for planned_parts in planned_batches:
                if stop():
                    break
                first_ask[0] = True
                batch_outcome[0] = None
                recover(planned_parts, planned=True)
                if (batch_policy and not stop() and batch_outcome[0] is not None
                        and batch_policy.observe(len(planned_parts), sum(len(p.text) for p in planned_parts), batch_outcome[0])):
                    event(f'로컬 재정비 묶음 조절 · 이후 최대 {batch_policy.cap}문단'
                          f' / {batch_policy.char_cap:,}자 (반복 형식 오류 기준)')
        save()
        if provider_name == 'local':
            log(f'로컬 묶음 소요 · 윤문 요청 {edit_seconds[0]:.1f}초 · 연속성 확인 {review_seconds[0]:.1f}초'
                f' · 전체 {time.monotonic()-group_start:.1f}초')
        account(group)
        publish()
        progress(len(state['completed']),len(paragraphs),len(state['issues']))
    if stop():
        log(_stop_line(state, paragraphs, elapsed()))
        return {'status':'stopped','done':len(state['completed']),'total':len(paragraphs),
                'issues':len(state['issues']),'seconds':elapsed()}
    result=assemble(paragraphs,state['completed'],punct,quote_style)
    if not result:
        raise ValueError('교정 결과가 비어 있습니다.')
    atomic_write_text(output,result,backup_existing=False)
    if state.get('guidance_source')=='translation' and ref:
        # The refined TXT keeps the translation's reference table (v2.6.1): refining it again,
        # or a copy of it, uses the confirmed speech table and names, not a sample guess.
        try:
            record_translation(output, result, ref.get('speech'), {n: n for n in names},
                               str(ref.get('source') or ''), links_root)
        except Exception:
            pass
    report=output.with_name(output.name+'.review.txt')
    changed=sum(1 for p in paragraphs if str(p.pid) in state['completed'] and not same_result(p.text, state['completed'][str(p.pid)]))
    identical=len(state['completed'])-changed
    preserved=len(paragraphs)-len(state['completed'])
    residue_after=_residue_paragraphs(paragraphs, state['completed'])
    source_label=_SOURCE_LABEL.get(state.get('guidance_source',''),'없음')
    if state.get('guidance_source')=='translation' and ref:
        source_label+=' · '+reference_summary(ref)
    elif state.get('guidance_source')=='analysis':
        source_label+=f' · {getattr(analysis_provider,"name","")} {analysis_model}'
    lines=[f'한국어 재정비 결과 · 전체 {len(paragraphs)}문단 · 실제 변경 {changed}문단 · 원문과 동일 {identical}문단 · 미교정 원문 보존 {preserved}문단 · 검토 기록 {len(state["issues"])}건',
           f'소요 시간 {format_duration(elapsed())} · 윤문 {getattr(provider,"name","")} {model}',
           f'기준표 출처: {source_label}',
           f'한자·가나가 남은 문단: 재정비 전 {residue_before}개 → 재정비 후 {residue_after}개',
           '검증 실패 또는 모델 오류가 난 문단은 원문 그대로 보존했습니다.']
    if protected:
        lines.append(f'작품 소개·간략 요약 윤문 제외: {len(protected):,}문단 (원문과 동일 집계에 포함)')
    if preserved:
        lines.append('같은 TXT와 같은 윤문 엔진으로 다시 시작하면, 이 결과 파일을 손대지 않은 경우 보존한 문단만 다시 시도합니다.')
    lines += [f'문단 {k}: {v}' for k,v in sorted(state['issues'].items(),key=lambda kv:int(kv[0]))]
    if guidance:
        lines += ['', '--- 윤문에 쓴 기준표 ---', guidance]
    atomic_write_text(report,'\n'.join(lines))
    log('===== 정비 완료 · ' + lines[0].replace('한국어 재정비 결과 · ', '') + ' · ' + lines[1]
                   + f' · 결과 {output.name}')
    if preserved or is_unfinished_result(source):
        # Keep what was finished so only the preserved paragraphs are tried again later, and
        # (v2.6.7) so the finished translation of an unfinished result takes these edits.
        state['finished']=True
        state['output_sha']=_file_sha(output)
        save()
    else:
        cp.unlink(missing_ok=True)
        if legacy != cp:
            legacy.unlink(missing_ok=True)
    return {'status':'completed','output':str(output),'report':str(report),
            'done':len(state['completed']), 'total':len(paragraphs),
            'changed':changed,'identical':identical,'preserved':preserved,
            'issues':len(state['issues']), 'seconds':elapsed(),
            'guidance_source':state.get('guidance_source','none'), 'guidance':guidance,
            'residue_before':residue_before, 'residue_after':residue_after,
            'retry_available':preserved}
