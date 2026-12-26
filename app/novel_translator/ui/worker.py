from __future__ import annotations
import hashlib, json, re, time
from pathlib import Path
from PySide6.QtCore import QThread, Signal
from ..storage import Database, TRANSLATION_DB_NAME
from ..config import DATA_DIR, CONFIG_DIR, load_json
from ..providers.gemini import GeminiProvider
from ..providers.openai import OpenAIProvider
from ..providers.local_llm import LocalLLMProvider, local_provider_args
from ..providers.base import TranslationCancelled, ProviderError, ErrorKind, is_loop_error
from ..orchestrator import TranslationOrchestrator, KeyState
from ..api_keys import normalize_key_records
from ..chunking import split_chunk_for_retry, Chunk, Paragraph, estimate_tokens as _estimate_tokens, escape_protocol_literals
from ..translation_settings import canonical_kind
from ..prompting import PROMPT_VERSION, build_system_prompt, build_user_prompt
from ..user_guidelines import load_user_guidelines
from ..validation import parse_tagged_translation, has_meta_leak, meta_leak, untranslated_residue, leftover_script, leftover_needs_fix, LOCAL_SAFE_PARAGRAPHS, stray_latin, strip_id_residue, tidy_saved, length_shift_suspect, skipped_paragraph_ids, repeated_across, allowed_terms, structure_shift_suspect, structure_targets, _without_allowed, structure_issues, narration_dropped, STRUCTURE_FIX_MAX
from ..validation import draft_left_in, draft_pids, small_residue, same_places
from ..rendering import render_snapshot, html_line_breaks
from ..narrator_kinship import worker_enabled as narrator_sister_enabled, correct as correct_narrator_sister
from ..punctuation import korean_punctuation
from ..hidden_marks import strip as strip_marks, restore as restore_marks
from ..protected_literals import stale_bracket_prose
from ..dynamic_requests import plan_prefix, make_work, tagged_subset, split_exclusions, DynamicRecoveryGate
from ..phase8_integrity import (paragraph_issues, explicit_missing_note, note_output,
    latin_fragments, local_repair_better, full_retry_better)

_TAG = re.compile(r'(?m)^<P\d{6}>\s*\n?')

def _extra_note(count: int) -> str:
    """Requests whose answer was not used as the final translation (a retry after a
    format problem, a check that found nothing to fix). Normal, so never called a failure."""
    return f'(재시도·확인 {count}회 포함)' if count else ''


class TranslationWorker(QThread):
    progress = Signal(int, int, str)
    failed = Signal(str)
    paused = Signal(str, bool)  # reason, user_requested
    finished_ok = Signal(str)
    result_ready = Signal(str, str, int)  # status, output path, failed chunk count
    key_disabled = Signal(str, str, str)  # provider_id, key_id, reason
    issue = Signal(str)                  # live user-facing error/recovery event
    api_state = Signal(str)              # compact provider/request state
    chunk_translated = Signal(int, int, str)   # chunk position, total, readable Korean (live view)
    job_bound = Signal(str, str, str)  # durable UID, exact source digest, source path

    def __init__(self, source_path: Path, source_bytes: bytes, profile, chunks, model: str,
                 api_keys, terms: dict[str, str], mode_id: str = 'balanced', output_dir: Path | None = None,
                 book_memory: str = '', language_options: dict | None = None, initial_context: str = '', restart_existing: bool = False,
                 openai_settings: dict | None = None, all_paragraphs=None, parent=None, local_settings: dict | None = None,
                 engine_order: list[str] | None = None, speech_table=None, common_terms=None, sentence_style: str = 'normal', book_overview: str = '',
                 digest_engines=None):
        super().__init__(parent)
        if common_terms:
            # Shared-glossary hints ride on a copy of the profile; the job identity reads only
            # profile.lexical_guidance, so they never restart a book.
            import copy as _copy
            profile=_copy.copy(profile); object.__setattr__(profile,'lexical_extra',dict(common_terms))
        from ..speech_levels import clean_rows
        self.speech_table = clean_rows(speech_table)   # per book; like the guidelines, NOT part of the job identity
        self.book_overview = str(book_overview or '').strip()   # 작품 개요 (v2.7.4): reference only, NOT part of the job identity
        # 간략 요약 요약집 (v2.7.9.7): the 용어·말투 분석 engines for the result file's summary, made
        # once the whole book is translated. Never part of a translation request or the job.
        self.digest_engines = list(digest_engines or [])
        self._digest_text = ''
        self._tags_text = ''       # 태그 줄 (v2.9.0.2)
        self._digest_note = ''      # 간략 요약 결과 한 줄 (완료 안내 창, v2.7.9.8)
        # 문장 스타일: like the guidelines, NOT part of the job identity (switching it does not restart a book),
        # but part of the translation-memory key so the two styles are never mixed by reuse.
        self.sentence_style = 'natural' if sentence_style == 'natural' else 'normal'
        self._pending_style: str | None = None   # set from the window while running (set_sentence_style)
        self.style_changes: list[tuple[int, str]] = []   # (chunk number, style) changed during the run
        self.source_path = source_path; self.source_bytes = source_bytes; self.profile = profile; self.chunks = chunks
        self.model = model; self.api_keys = api_keys; self.terms = terms; self.mode_id = mode_id; self.output_dir = Path(output_dir) if output_dir else None
        self.all_paragraphs=list(all_paragraphs) if all_paragraphs is not None else [p for c in chunks for p in c.paragraphs]
        self.book_memory=(book_memory or '').strip(); self.language_options=dict(language_options or {}); self.user_guidelines=load_user_guidelines(getattr(profile,'id',''), DATA_DIR); self.initial_context=(initial_context or '').strip(); self.restart_existing=bool(restart_existing); self.final_context=''; self._stop = False; self._paused = False; self._paused_seconds = 0.0; self._in_second_opinion = False; self._waiting_in_pause = False
        self.openai_settings=dict(openai_settings or {})
        self.local_settings=dict(local_settings or {})
        # engine -> chunks since it was marked unavailable for this file
        self._down: dict[str,int] = {}
        # Backups that failed for infrastructure reasons while taking ONE blocked part: not
        # asked for parts for a few chunks, but still available for whole-chunk failover.
        self._benched: dict[str,int] = {}
        self.pause_kind=''
        self._local_warned=False
        self._chunk_label=''; self._pending_traces=[]; self._chunk_prev=''
        self._timing={'chunks':0,'seconds':0.0,'recovered_chunks':0,'recovered_seconds':0.0,'started':time.monotonic()}
        self.eta_left=None; self.eta_samples=[]; self.eta_all=[]; self.eta_trouble_only=False; self.leftover_report=''; self.eta_paras={}; self.eta_paras_done=0   # remaining-time estimate
        # Observability only. These counters never influence translation decisions.
        self.recovery_metrics={'reframe_attempts':0,'reframe_successes':0,'split_attempts':0,'split_successes':0}
        self._para_text={p.pid:p.text for p in self.all_paragraphs}
        self._engine_order_setting=list(engine_order or [])
        # Accumulated API usage of this file, failed/rejected calls included.
        self.usage_totals: dict[str,dict] = {}
        self.gemini_project_usage: dict[tuple[str,str],dict] = {}
        self.provider_chunks: dict[str,int] = {}
        self._perf_engines = {}
        self._chunk_requests=0; self._chunk_loops=0
        self._prices: dict[str,tuple[float,float]] = {}
        try:
            for row in load_json(CONFIG_DIR/'models.json').get('models',[]):
                if 'price_input_per_m' in row and 'price_output_per_m' in row:
                    self._prices[str(row.get('id'))]=(float(row['price_input_per_m']),float(row['price_output_per_m']))
        except Exception:
            pass
        try:
            app_cfg=load_json(CONFIG_DIR/'app.json')
            self.content_kind=canonical_kind(app_cfg.get('content_kind'))
            self._mode_cfg=dict((app_cfg.get('modes') or {}).get(self.mode_id) or {})
            self._refusal_cfg=dict(app_cfg.get('refusal_recovery') or {})
        except Exception:
            self.content_kind='novel'
            self._mode_cfg={}
            self._refusal_cfg={}
        self.allow_reframe=bool(self._refusal_cfg.get('reframe_once',True))
        self.allow_split_recovery=bool(self._refusal_cfg.get('split_chunk',True))
        self.allow_provider_fallback=bool(self._refusal_cfg.get('fallback_provider',True))
        # Gemini PROHIBITED_CONTENT/BLOCKLIST is a non-adjustable input/output filter.
        # It is never reframed into a different request. After the block has been
        # isolated to one paragraph, that paragraph may go to the user-configured
        # backup provider, which applies its own policy independently.
        self.allow_policy_fallback=bool(self._refusal_cfg.get('fallback_on_policy',True))
        self._chunk_exclusions=[]   # (pids, kind, message, source bodies) kept as source inside a chunk
        self._chunk_fallback_used=False
        self._fallback_chain=[]     # [(provider_id, orchestrator)] tried in order for an isolated part
        # Hard cap on provider requests spent on one chunk (all retries/splits/backups).
        self.max_requests_per_chunk=max(4,int(self._refusal_cfg.get('max_requests_per_chunk',16) or 16))
        # While a provider-level Gemini failure keeps the file on OpenAI, retry Gemini
        # every N chunks so a temporary outage does not move a whole book to OpenAI.
        self.gemini_probe_every=max(0,int(self._refusal_cfg.get('gemini_probe_every_chunks',10) or 0))
        # Local LLM only (cloud engines are unaffected): paragraph IDs per request
        # (0 = no limit), structured output (JSON with every paragraph ID required) and
        # the model's own recommended sampling.
        try:
            local_cfg=dict(app_cfg.get('local_llm') or {})
        except Exception:
            local_cfg={}
        try:
            self.local_max_paragraphs=max(0,int(local_cfg.get('max_paragraphs_per_request',self.LOCAL_DEFAULT_PARAGRAPHS)))
            if self.local_max_paragraphs in self.LOCAL_OLD_DEFAULTS:
                self.local_max_paragraphs=self.LOCAL_DEFAULT_PARAGRAPHS   # an older build's config (v2.7.41)
        except (TypeError, ValueError):
            self.local_max_paragraphs=self.LOCAL_DEFAULT_PARAGRAPHS
        # Requests larger than the long-standing 12 paragraphs: counted per file, and
        # if the model keeps misplacing paragraph IDs in them, the rest of the file goes back
        # to 12 (see _note_wide_request).
        self._wide_requests=0; self._wide_misfits=0; self._wide_stepped_down=False
        self._safe_trial=False; self._safe_clean=0      # the way back from 12 (_note_safe_mode)
        # Requests above LOCAL_ADAPT_FLOOR (21~30 paragraphs): the cap moves within that
        # range by itself (see _adapt_wide).
        self._adapt_cap=self.local_max_paragraphs; self._adapt_clean=0
        self.local_structured=bool(local_cfg.get('structured_output', True))
        self.local_sampling=str(local_cfg.get('sampling') or 'recommended')
        self.thinking_level=str(self._mode_cfg.get('thinking_level') or '').strip().lower() or None
        self.context_chars=max(500,int(self._mode_cfg.get('context_chars', {'quality':5000,'balanced':3000,'speed':1800}.get(self.mode_id,3000))))
        factor=float(self._mode_cfg.get('chunk_factor', {'quality':0.78,'balanced':1.0,'speed':1.35}.get(self.mode_id,1.0)))
        self.max_chunk_tokens=max(500,int(self.profile.chunk.get('max_tokens',3500)*max(0.25,min(3.0,factor))))

    def stop(self):
        self._stop = True
        self._paused = False

    # Pause: the request already in flight finishes and is saved; no new request is
    # sent until resume(). Stop while paused ends the job normally (completed parts saved).
    def pause(self):
        self._paused = True

    def resume(self):
        self._paused = False

    def set_sentence_style(self, style: str) -> None:
        """문장 스타일 changed in the window while this job runs: used from the next chunk
        (the one in flight finishes with the style it started with)."""
        self._pending_style = 'natural' if style == 'natural' else 'normal'

    def _wait_if_paused(self, raise_on_stop: bool = True):
        if not self._paused or self._stop:
            return
        started = time.monotonic(); self._waiting_in_pause = True
        self.api_state.emit('⏸ 일시정지됨 · 진행 중이던 요청은 마무리해 저장했습니다 · [다시 진행]을 누르면 이어서 번역합니다')
        try:
            while self._paused and not self._stop:
                time.sleep(0.1)
        finally:
            self._waiting_in_pause = False
        self._paused_seconds += time.monotonic() - started
        if self._stop:
            if raise_on_stop:
                raise TranslationCancelled()
            return
        self.api_state.emit('▶ 다시 진행 · 번역을 이어 갑니다')

    def _model_for(self, provider_id: str) -> str:
        pid=provider_id.lower()
        if pid=='gemini': return self.model
        if pid=='local': return str(self.local_settings.get('model') or '')
        return str(self.openai_settings.get('model') or '')

    def _provider_event(self, provider_id: str, message: str):
        # Diagnostics belong to development, not the user-facing job log.
        # Do not alter provider error handling, retries, recovery, or accounting.
        if message.startswith(('원본 응답 태그 ', '문단 위치 진단 · ', 'FORMAT 상세 · ', 'ID 형태 · ')):
            self._write_diagnostic(provider_id, message)
            return
        model=self._model_for(provider_id)
        self.issue.emit(f'{provider_id} · {model} · {message}')
        self.api_state.emit(f'{provider_id} · {model} · {message}')

    DIAGNOSTIC_FILE = 'format_diagnostics.log'
    DIAGNOSTIC_MAX_BYTES = 1_000_000

    def _write_diagnostic(self, provider_id: str, message: str) -> None:
        """Keep FORMAT diagnostics (ID counts and positions only, never prose or keys) in
        a separate file under the data folder's logs, out of the user-facing job log.
        Writing never affects translation; one older file is kept when it grows large."""
        try:
            log_dir=Path(DATA_DIR)/'logs'; log_dir.mkdir(parents=True, exist_ok=True)
            path=log_dir/self.DIAGNOSTIC_FILE
            if path.exists() and path.stat().st_size > self.DIAGNOSTIC_MAX_BYTES:
                path.replace(path.with_name(path.name+'.1'))
            stamp=time.strftime('%Y-%m-%d %H:%M:%S')
            line=f'{stamp}\t{self.source_path.name}\t{getattr(self,"_chunk_label","")}\t{provider_id}\t{self._model_for(provider_id.lower())}\t{message}\n'
            with path.open('a', encoding='utf-8') as f:
                f.write(line)
        except Exception:
            pass

    def _emit_new_disabled_keys(self, provider_id: str, keys, already: set[str]):
        for k in keys:
            token=f'{provider_id}:{k.key_id}'
            if not k.enabled and token not in already and k.disabled_reason:
                already.add(token)
                self.key_disabled.emit(provider_id, k.key_id, k.disabled_reason)

    def _request_language_options(self, chunk=None) -> dict:
        """Options sent with every request: the job's language options plus the reader's own
        guidelines. The guidelines are NOT part of the job identity, so editing them never
        restarts a half-translated book; they apply from the next request on."""
        from ..language_options import USER_GUIDELINES_KEY
        from ..user_guidelines import GUIDELINES_FILE
        try:   # edits made while the job runs apply from the next request
            m=(DATA_DIR/GUIDELINES_FILE).stat().st_mtime
            if m!=getattr(self,'_guide_mtime',None):
                self._guide_mtime=m; self.user_guidelines=load_user_guidelines(getattr(self.profile,'id',''), DATA_DIR)
        except OSError:
            pass
        from ..speech_levels import SPEECH_KEY, SPEECH_MODE_KEY
        extra={}
        if getattr(self,'content_kind','novel')=='novel' or getattr(self,'speech_table',None):
            extra[SPEECH_MODE_KEY]=self._speech_mode()
        if self.user_guidelines: extra[USER_GUIDELINES_KEY]=self.user_guidelines
        from ..book_overview import OVERVIEW_KEY
        from ..language_options import CHINA_NAMES_KEY
        if getattr(self.profile,'source_language','')=='zh': extra[CHINA_NAMES_KEY]=True
        if getattr(self,'book_overview',''): extra[OVERVIEW_KEY]=self.book_overview
        override=getattr(self,'_speech_override',None)
        if override:
            extra[SPEECH_KEY]=override          # explicit paragraph override
            extra[SPEECH_MODE_KEY]='fixed'
        elif getattr(self,'speech_table',None):
            rows=self.speech_table
            if chunk is not None:
                # v2.7.6.1: a large table sends the rows of this passage's characters only.
                try:
                    from ..speech_check import scene_rows
                    rows=scene_rows(rows, self.terms, chunk.source_text, getattr(self,'_chunk_prev','') or '')
                except Exception:
                    rows=self.speech_table
            if rows:
                extra[SPEECH_KEY]=rows

        if not override and chunk is not None:
            memory=getattr(self,'_dialogue_continuity',None)
            if memory is not None:
                try:
                    hints=memory.hints(chunk,getattr(self,'speech_table',None),extra.get(SPEECH_MODE_KEY,'model'))
                    if hints:
                        extra[SPEECH_KEY]=list(extra.get(SPEECH_KEY) or [])+hints
                        if not getattr(self,'_dialogue_hint_logged',False):
                            self._dialogue_hint_logged=True
                            self.issue.emit('말투 연속성 참고 사용 · 검증된 반복 관찰을 현재 장면에 참고 (강제 재번역 없음)')
                except Exception:
                    pass  # advisory context must never stop translation
        if not extra:
            return self.language_options
        return dict(self.language_options, **extra)

    def _remember_dialogue(self, chunk, text):
        if getattr(self,'content_kind','novel')!='novel' or getattr(self.profile,'source_language','')!='zh':
            return
        try:
            from ..phase3_detection import DialogueContinuity
            memory=getattr(self,'_dialogue_continuity',None)
            if memory is None:
                memory=DialogueContinuity(self.terms)
                self._dialogue_continuity=memory
            fixed_pairs={(r['speaker'],r['listener']) for r in self.speech_table
                         if r.get('level') not in ('','문맥대로')} if self._speech_mode()=='fixed' else set()
            memory.observe(chunk,parse_tagged_translation(text),fixed_pairs)
        except Exception:
            pass  # only optional reference memory; never alter saved output

    def _settings_key(self) -> str:
        """What makes two translations of the same chunk interchangeable."""
        payload = {
            'profile': self.profile.id, 'content_kind': self.content_kind,
            'system': build_system_prompt(self.profile,self.content_kind,self.sentence_style),
            'lexical_guidance': self.profile.lexical_guidance,
            'terms': sorted(self.terms.items()), 'book_memory': self.book_memory,
            'language_options': self.language_options, 'prompt_version': PROMPT_VERSION,
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
        return hashlib.sha256(raw).hexdigest()

    def _fingerprint(self) -> str:
        # Model, thinking level and backup-provider settings are deliberately NOT part
        # of the job identity: switching the model and pressing "계속" retries only the
        # unfinished/partial chunks instead of re-translating the whole book.
        raw = json.dumps(self._fingerprint_payload(), ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
        return hashlib.sha256(raw).hexdigest()

    def identity_parts(self) -> dict[str, str]:
        """A short hash of each part of the job identity, stored with the job so a later
        run can tell the user which setting changed."""
        out = {}
        for k, v in self._fingerprint_payload().items():
            raw = json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
            out[k] = hashlib.sha256(raw).hexdigest()[:16]
        return out

    def _fingerprint_payload(self) -> dict:
        prompt_contract=build_user_prompt('<P000001>\n__SOURCE__',{'__TERM__':'__TARGET__'},'__CONTEXT__',False,'__BOOK_MEMORY__',self.language_options)
        payload = {
            'profile': self.profile.id,
            'source_language': self.profile.source_language,
            'content_kind':self.content_kind,
            'system': build_system_prompt(self.profile,self.content_kind),
            'lexical_guidance': self.profile.lexical_guidance,
            'chunk': self.profile.chunk,
            'terms': sorted(self.terms.items()),
            'prompt_version': PROMPT_VERSION,
            'user_prompt_contract_sha256': hashlib.sha256(prompt_contract.encode('utf-8')).hexdigest(),
            'mode_id': self.mode_id,
            'book_memory': self.book_memory,
            'language_options': self.language_options,
            'context_chars': self.context_chars,
            'max_chunk_tokens': self.max_chunk_tokens,
            'initial_context_sha256': hashlib.sha256(self.initial_context.encode('utf-8')).hexdigest() if self.initial_context else '',
            'chunks': [hashlib.sha256(c.source_text.encode('utf-8')).hexdigest() for c in self.chunks],
        }
        return payload

    _CONTENT_KINDS = frozenset({ErrorKind.SAFETY, ErrorKind.REFUSAL, ErrorKind.POLICY})
    # Failures that may leave one isolated part as source while its siblings keep
    # their successful translations. Infrastructure errors still fail the chunk
    # so the whole chunk is retried later instead of half-written.
    _KEEPABLE_PART_KINDS = frozenset({ErrorKind.SAFETY, ErrorKind.REFUSAL, ErrorKind.POLICY, ErrorKind.FORMAT})

    def _policy_floor_chars(self) -> int:
        return 800 if self.profile.source_language == 'en' else 300

    def _on_usage(self, provider_id: str, model: str, usage, ok: bool, key=None):
        if provider_id!='local':
            self._chunk_requests += 1   # the per-chunk cap protects paid APIs; the local LLM is free
        row=self.usage_totals.setdefault(provider_id,{'model':model,'requests':0,'failed':0,'input':0,'output':0,'failed_input':0,'failed_output':0})
        row['model']=model; row['requests']+=1
        u=usage or {}
        row['input']+=int(u.get('input') or 0); row['output']+=int(u.get('output') or 0)
        if not ok:
            row['failed']+=1; row['failed_input']+=int(u.get('input') or 0); row['failed_output']+=int(u.get('output') or 0)
        if provider_id=='gemini' and key is not None:
            project=(key.project_group or 'default', key.tier if key.tier in ('free','paid') else 'unknown')
            pro=self.gemini_project_usage.setdefault(project,{'model':model,'requests':0,'failed':0,'input':0,'output':0,'failed_input':0,'failed_output':0})
            pro['model']=model; pro['requests']+=1
            pro['input']+=int(u.get('input') or 0); pro['output']+=int(u.get('output') or 0)
            if not ok:
                pro['failed']+=1; pro['failed_input']+=int(u.get('input') or 0); pro['failed_output']+=int(u.get('output') or 0)

    @staticmethod
    def _key_tier_text(key):
        tier=getattr(key,'tier','unknown')
        return '무료' if tier=='free' else ('유료' if tier=='paid' else '등급 미지정')

    def _gemini_key_description(self, key_id: str) -> str:
        key=next((k for k in getattr(self,'_gemini_live_keys',[]) if k.key_id==key_id),None)
        if key is None: return '등급 확인 불가'
        return f'{self._key_tier_text(key)} · 프로젝트 {key.project_group or "default"}'

    def _cost(self, row, failed_only=False):
        if row.get('provider')=='local':
            return 0.0
        price=self._prices.get(str(row.get('model') or ''))
        if not price:
            return None
        i=row['failed_input'] if failed_only else row['input']; o=row['failed_output'] if failed_only else row['output']
        return (i*price[0]+o*price[1])/1_000_000

    def usage_summary(self) -> str:
        if not self.usage_totals:
            return ''
        parts=[]; total=0.0; wasted=0.0; known=True
        for pid,row in self.usage_totals.items():
            row=dict(row,provider=pid); cost=self._cost(row); fail=self._cost(row,True)
            if pid=='gemini' and self.gemini_project_usage and any(tier!='unknown' for _,tier in self.gemini_project_usage):
                known_cost=0.0; known_fail=0.0; unknown=False; descriptions=[]
                for (group,tier),project_row in self.gemini_project_usage.items():
                    project_cost=self._cost(dict(project_row,provider='gemini'))
                    project_fail=self._cost(dict(project_row,provider='gemini'),True)
                    label=('무료' if tier=='free' else ('유료' if tier=='paid' else '등급 미지정'))
                    if tier=='free':
                        descriptions.append(f'{group}({label}) {project_row["requests"]}회 · $0')
                    elif tier=='paid' and project_cost is not None:
                        known_cost+=project_cost; known_fail+=(project_fail or 0.0)
                        descriptions.append(f'{group}({label}) {project_row["requests"]}회 · 약 ${project_cost:.3f}')
                    else:
                        unknown=True
                        descriptions.append(f'{group}({label}) {project_row["requests"]}회 · 청구액 미확정')
                total+=known_cost; wasted+=known_fail
                if unknown: known=False
                parts.append('Gemini 프로젝트별 '+', '.join(descriptions))
                continue
            label={'gemini':'Gemini','openai':'OpenAI','local':'로컬 LLM'}.get(pid,pid)
            tok=f"입력 {row['input']:,} · 출력 {row['output']:,} 토큰"
            if pid=='local':
                parts.append(f"{label} 요청 {row['requests']}회{_extra_note(row['failed'])} · {tok} · 무료")
            elif cost is None:
                known=False; parts.append(f"{label} 요청 {row['requests']}회{_extra_note(row['failed'])} · {tok} · 요금표 없음")
            else:
                total+=cost; wasted+=fail or 0.0
                parts.append(f"{label} 요청 {row['requests']}회{_extra_note(row['failed'])} · {tok} · 약 ${cost:.3f}")
        head=f'추정 비용 약 ${total:.3f}' + (f' (그중 재시도·확인 요청 ${wasted:.3f})' if wasted else '') + ('' if known else ' + 등급 미지정/요금표 미확인 사용량 별도')
        return head+' · '+' / '.join(parts)

    @staticmethod
    def _roll_context(prev: str, new: str, limit: int) -> str:
        """Previous Korean context = the tail of the last several chunks, not only the
        last one, so names introduced a few chunks ago stay visible to the model."""
        joined=(prev.rstrip()+'\n\n'+new.lstrip()) if prev else new
        return joined[-limit:]

    def _note_chunk_time(self, started: float):
        paused=self._paused_seconds-getattr(self,'_chunk_paused_base',self._paused_seconds)
        took=max(0.0,time.monotonic()-started-paused); t=self._timing
        t['chunks']+=1; t['seconds']+=took
        if self._chunk_requests>1:
            t['recovered_chunks']+=1; t['recovered_seconds']+=took
        return took

    def _eta_note(self, index: int, seconds: float, ordinary: bool):
        """One chunk of this run is done: it leaves the remaining set, and an ordinary new
        chunk's time becomes a speed sample for the remaining-time estimate."""
        left=getattr(self,'eta_left',None)
        if left is None:
            return
        left.discard(index)
        self.eta_all.append(float(seconds))
        if ordinary:
            self.eta_samples.append(float(seconds))
        paras=getattr(self,'eta_paras',None)
        if paras:
            self.eta_paras_done=getattr(self,'eta_paras_done',0)+paras.get(index,1)

    def _eta_paragraphs(self, partial_map: dict, kept_map: dict) -> dict:
        """Chunks of a retry run -> about how many paragraphs each sends again."""
        out={}
        for c in self.chunks:
            if c.index not in self.eta_left:
                continue
            n=len([p for p in c.paragraphs if getattr(p,'translatable',True)])
            if c.index in partial_map:
                kept=kept_map.get(c.index) or ()
                if kept:
                    n=len(kept)
                else:
                    try:
                        w=self._partial_retry_chunk(c, partial_map[c.index], (), ())
                        n=len(w.paragraphs) if w is not None else 1
                    except Exception:
                        pass
            out[c.index]=max(1,n)
        return out

    def timing_summary(self) -> str:
        t=self._timing
        if not t['chunks']:
            return ''
        total=time.monotonic()-t['started']; avg=t['seconds']/t['chunks']
        line=f"소요 시간 {total/60:.1f}분 · 청크당 평균 {avg:.0f}초"
        if t['recovered_chunks']:
            share=t['recovered_seconds']/max(1e-9,t['seconds'])
            line+=f" · 재시도·복구가 필요했던 청크 {t['recovered_chunks']}개가 {t['recovered_seconds']/60:.1f}분({share:.0%}) 사용"
        return line

    def run_summary(self) -> str:
        names={'gemini':'Gemini','openai':'OpenAI','local':'로컬 LLM'}
        chunks=' · '.join(f'{names.get(k,k)} {v}청크' for k,v in self.provider_chunks.items() if not k.endswith('_paragraphs') and v)
        paras=' · '.join(f'{names.get(k[:-11],k)} {v}문단' for k,v in self.provider_chunks.items() if k.endswith('_paragraphs') and v)
        lines=[]
        if chunks: lines.append('처리 공급자: '+chunks+(f' (보조로 처리한 막힌 문단: {paras})' if paras else ''))
        timing=self.timing_summary()
        if timing: lines.append(timing)
        rm=getattr(self,'recovery_metrics',None)
        if rm and (rm['reframe_attempts'] or rm['split_attempts']):
            lines.append('복구 단계 효율 · 문맥 제외 재시도 '+f'{rm["reframe_successes"]}/{rm["reframe_attempts"]}회 성공'
                         +' · 분할 복구 '+f'{rm["split_successes"]}/{rm["split_attempts"]}회 성공'
                         +' (분할 성공은 로컬 LLM 보조 문단을 포함할 수 있음)')
        for name, orch in getattr(self, '_perf_engines', {}).items():
            metrics=getattr(orch, 'perf', {})
            if not metrics or not metrics.get('requests'): continue
            reasons=', '.join(f'{k} {v}건' for k,v in sorted(metrics.get('errors', {}).items())) or '없음'
            lines.append(f'성능 {self._label(name)} · 실제 요청 {metrics["requests"]}회 · 응답 대기 {metrics["provider_seconds"]:.1f}초'
                         f' · RPM 조절 {metrics["pace_seconds"]:.1f}초 · 프로젝트 냉각 대기 {metrics["cooldown_seconds"]:.1f}초'
                         f' · 재시도 대기 {metrics["backoff_seconds"]:.1f}초 · 오류 {reasons}')
        usage=self.usage_summary()
        if usage: lines.append(usage)
        return '\n'.join(lines)

    _KIND_KO = {'POLICY':'정책 관련 응답 실패','SAFETY':'안전 차단','REFUSAL':'거부','FORMAT':'응답 이상','TRANSIENT':'연결 실패',
                'FATAL':'설정 오류','QUOTA':'한도 소진','RATE_LIMIT':'속도 제한','AUTH':'키 오류','KEY_BLOCKED':'키 차단'}

    def _label(self, name: str) -> str:
        return self.ENGINE_LABELS.get(name, name or '?')

    def _announce(self, name: str, what: str):
        """Show in the status line which engine is working right now."""
        self.api_state.emit(f'{self._label(name)} · {self._model_for(name)} · {getattr(self,"_chunk_label","")} · {what}')

    # A rejected answer is not always a refusal: say what actually happened.
    _REFUSAL_REASONS = (('청크당 요청 상한','요청 상한 도달(보내지 않음)'),('제외 표식','범위 제외 표시'),
                        ('생략/검열 표기','생략 표기 삽입'),('번역되지 않고 남아','원문 일부 미번역'))

    def _kind_ko(self, error) -> str:
        kind=getattr(getattr(error,'kind',None),'value',str(error))
        if is_loop_error(error):
            return '반복 루프'
        if kind=='REFUSAL':
            msg=str(getattr(error,'message','') or '')
            for needle,label in self._REFUSAL_REASONS:
                if needle in msg:
                    return label
        return self._KIND_KO.get(kind, kind)

    def _part_label(self, part) -> str:
        pids=sorted({p.pid for p in part.paragraphs})
        label=', '.join(f'P{x:06d}' for x in pids[:3])+(' …' if len(pids)>3 else '')
        if len(part.paragraphs)==1 and self._para_text.get(part.paragraphs[0].pid,part.paragraphs[0].text)!=part.paragraphs[0].text:
            full=self._para_text.get(part.paragraphs[0].pid,'')
            pos=full.find(part.paragraphs[0].text.strip()[:20])
            nth=len(re.findall(r'[。！？!?.]+(?=\s*\S)',full[:pos]))+1 if pos>0 else 1
            label+=f' (일부 문장 · {nth}번째 문장부터)'
        return label

    def _trace(self, part, trail, ok: bool):
        self.issue.emit(f'{self._chunk_label} · {self._part_label(part)} · '+' → '.join(trail)+(' ✓' if ok else ' ✗'))

    # A local model that loops on a passage tends to loop on its pieces too. After this
    # many loops in one chunk the local engine is not asked again for that chunk: the
    # rest goes to the next engine, or stays as source (retried by a later 번역 계속).
    MAX_LOOPS_PER_CHUNK = 3
    # Paragraph IDs per local request (config local_llm.max_paragraphs_per_request). 12 until
    # v2.5.8; 20 sends short-line novels in about a third fewer requests. Groups are evenly
    # sized, so a 27~40 paragraph chunk becomes two requests of 14~20 instead of three or four.
    # 30 since v2.7.5 (24 in v2.7.41, 20 before): chunks of 21~30 paragraphs are common in dialogue-heavy novels and
    # each extra request re-reads the whole prompt (3~4 s with a 26B model). The adaptive
    # cap below (never under 20) and the step back to LOCAL_SAFE_PARAGRAPHS still guard a
    # model that misplaces IDs in them.
    LOCAL_DEFAULT_PARAGRAPHS = 30
    # Shipped defaults of earlier builds (20 until v2.7.4, 24 in v2.7.41);
    # a config still holding one follows the new default.
    LOCAL_OLD_DEFAULTS = frozenset({20, 24})
    # Step back to LOCAL_SAFE_PARAGRAPHS for the rest of a file once requests above it have
    # had at least this many ID/shift failures and they are at least this share of them.
    WIDE_MISFIT_MIN = 3
    WIDE_MISFIT_SHARE = 0.05
    # v2.8.0.5: the way back from there. Early in a file three failures already are 5% of the
    # requests, and the rest of a long book then stayed in twelves. After this many clean
    # requests in a row the file tries LOCAL_ADAPT_FLOOR paragraphs again; one misplaced request
    # during the trial ends it (only that chunk is split and asked again), and each failure doubles the wait.
    SAFE_RETURN_AFTER = 10
    SAFE_RETURN_MAX = 40

    # Above LOCAL_ADAPT_FLOOR the cap adjusts itself within one file. v2.8.0.2: one paragraph
    # position error in a request of 21~30 paragraphs only costs that chunk its own split retry.
    # The cap goes down to the floor (20, the size used since v2.5.9) when LOCAL_ADAPT_MISFITS
    # of the last LOCAL_ADAPT_WINDOW such requests were misplaced, and back to the configured
    # cap after LOCAL_ADAPT_RAISE_AFTER clean local requests in a row (twice as many after each
    # further drop, up to LOCAL_ADAPT_RAISE_MAX, so a weak model does not swing back and forth).
    LOCAL_ADAPT_FLOOR = 20
    LOCAL_ADAPT_WINDOW = 10
    LOCAL_ADAPT_MISFITS = 3
    LOCAL_ADAPT_RAISE_AFTER = 10
    LOCAL_ADAPT_RAISE_MAX = 40

    def _local_request_detail(self):
        """Explain counted worker calls; provider-internal retries are separate.
        No translation or planning behavior is changed by this log."""
        if getattr(self,'_chunk_local_requests',0)<=1: return ''
        plans=getattr(self,'_chunk_local_plans',[])
        sizes=getattr(self,'_chunk_local_sizes',[])
        items=[f'사전 분할 {n}문단/{cap}상한 → {groups}묶음' for n,cap,groups in plans[:3]]
        if len(plans)>3: items.append(f'외 {len(plans)-3}건')
        if sizes:
            normal=sum(not recovery for _,recovery in sizes)
            retry=len(sizes)-normal
            items.append(f'일반 {normal}회'+(f'·복구 {retry}회' if retry else ''))
            items.append('요청 문단 '+','.join(str(n) for n,_ in sizes[:8])+('…' if len(sizes)>8 else ''))
        return ' · '+' / '.join(items) if items else ''

    def _local_cap(self) -> int:
        cap=self.local_max_paragraphs
        if getattr(self,'_wide_stepped_down',False) and cap > LOCAL_SAFE_PARAGRAPHS:
            return min(cap,self.LOCAL_ADAPT_FLOOR) if getattr(self,'_safe_trial',False) else LOCAL_SAFE_PARAGRAPHS
        adapt=getattr(self,'_adapt_cap',cap)
        if cap > self.LOCAL_ADAPT_FLOOR and adapt < cap:
            return max(self.LOCAL_ADAPT_FLOOR, adapt)
        return cap

    @staticmethod
    def _is_misfit(error) -> bool:
        return (error is not None and getattr(error,'kind',None)==ErrorKind.FORMAT and
                str(getattr(error,'message','') or '').startswith(('문단 ID 불일치','문단 밀림')))

    def _adapt_wide(self, size: int, misfit: bool) -> None:
        """Move the 21~30 paragraph cap after a first local request of `size` paragraphs."""
        top=self.local_max_paragraphs; floor=self.LOCAL_ADAPT_FLOOR
        if top <= floor or getattr(self,'_wide_stepped_down',False):
            return
        if not hasattr(self,'_adapt_cap'):
            self._adapt_cap=top; self._adapt_clean=0
        recent=self.__dict__.setdefault('_adapt_recent',[])
        if size > floor:
            recent.append(bool(misfit)); del recent[:-self.LOCAL_ADAPT_WINDOW]
        if misfit:
            self._adapt_clean=0
            if size > floor and self._adapt_cap > floor and sum(recent) >= self.LOCAL_ADAPT_MISFITS:
                before=self._adapt_cap; bad=sum(recent); seen=len(recent)
                self._adapt_cap=floor; recent.clear()
                self._adapt_drops=getattr(self,'_adapt_drops',0)+1
                self.issue.emit(f'로컬 LLM 문단 묶음 · {floor}문단 넘는 요청 최근 {seen}번 중 {bad}번 문단 위치 오류 · 묶음 상한 {before}→{floor}문단 '
                                f'(오류 없이 {self._adapt_raise_after()}번 이어지면 {top}문단으로 되돌림 · {floor}문단 아래로는 내리지 않음)')
            return
        if self._adapt_cap >= top:
            return
        self._adapt_clean+=1
        if self._adapt_clean >= self._adapt_raise_after():
            before=self._adapt_cap; clean=self._adapt_clean
            self._adapt_cap=top; self._adapt_clean=0
            self.issue.emit(f'로컬 LLM 문단 묶음 · 오류 없이 {clean}번 이어짐 · 묶음 상한 {before}→{top}문단으로 되돌림')

    def _adapt_raise_after(self) -> int:
        drops=max(1,getattr(self,'_adapt_drops',0))
        return min(self.LOCAL_ADAPT_RAISE_MAX, self.LOCAL_ADAPT_RAISE_AFTER*2**(min(drops,8)-1))

    def _safe_return_after(self) -> int:
        return min(self.SAFE_RETURN_MAX, self.SAFE_RETURN_AFTER*2**min(getattr(self,'_safe_fails',0),8))

    def _note_safe_mode(self, size: int, misfit: bool, clean: bool) -> None:
        """An ordinary local request finished while this file is in groups of
        LOCAL_SAFE_PARAGRAPHS (v2.8.0.5): count toward trying larger groups again, or judge
        the trial. How a misplaced request is found and recovered is not changed."""
        floor=min(self.local_max_paragraphs,self.LOCAL_ADAPT_FLOOR)
        if self._safe_trial:
            if size <= LOCAL_SAFE_PARAGRAPHS and not misfit:
                return                  # says nothing about the larger size
            if misfit and size > LOCAL_SAFE_PARAGRAPHS:
                self._safe_trial=False; self._safe_clean=0; self._safe_fails+=1
                self.issue.emit(f'로컬 LLM 문단 묶음 · 되돌려 보던 중 문단 위치 오류 · 묶음 상한 {floor}→{LOCAL_SAFE_PARAGRAPHS}문단 '
                                f'(오류 없이 {self._safe_return_after()}번 이어지면 다시 시도)')
                return
            self._safe_clean=self._safe_clean+1 if clean else 0
            if self._safe_clean >= self.SAFE_RETURN_AFTER:
                # Back to the ordinary rules, from the floor: _adapt_wide raises the cap from here.
                self._wide_stepped_down=False; self._safe_trial=False; self._safe_clean=0
                self._wide_requests=0; self._wide_misfits=0
                self._adapt_cap=floor; self._adapt_clean=0
                self.__dict__.setdefault('_adapt_recent',[]).clear()
                self.issue.emit(f'로컬 LLM 문단 묶음 · {floor}문단 묶음 {self.SAFE_RETURN_AFTER}번 정상 · {LOCAL_SAFE_PARAGRAPHS}문단 제한 해제')
            return
        if misfit or not clean:
            self._safe_clean=0
            return
        if size*2 <= LOCAL_SAFE_PARAGRAPHS:
            return                      # a paragraph or two asked again is no evidence
        self._safe_clean+=1
        if self._safe_clean >= self._safe_return_after():
            n=self._safe_clean; self._safe_trial=True; self._safe_clean=0
            self.issue.emit(f'로컬 LLM 문단 묶음 · 오류 없이 {n}번 이어짐 · 묶음 상한 {LOCAL_SAFE_PARAGRAPHS}→{floor}문단으로 되돌려 봄 '
                            f'(문단 위치 오류가 나면 바로 {LOCAL_SAFE_PARAGRAPHS}문단으로)')

    def _note_wide_request(self, chunk, error=None) -> None:
        """A first local request of more than LOCAL_SAFE_PARAGRAPHS paragraphs finished (error
        None) or failed. Paragraph-ID failures (missing/extra/duplicated IDs, or translations
        shifted one line) count against the larger size; once they are frequent, this file is
        sent in groups of LOCAL_SAFE_PARAGRAPHS until they stay in place (_note_safe_mode).

        v2.7.41: requests of 21~30 paragraphs only move the adaptive cap (_adapt_wide);
        the step back to LOCAL_SAFE_PARAGRAPHS counts 13~20 paragraph requests exactly as
        before, so a 30 cap never makes it come sooner."""
        size=len(chunk.paragraphs)
        if getattr(self,'local_max_paragraphs',0) > LOCAL_SAFE_PARAGRAPHS and getattr(self,'_wide_stepped_down',False):
            self._note_safe_mode(size,self._is_misfit(error),error is None)
            return
        if getattr(self,'local_max_paragraphs',0) <= LOCAL_SAFE_PARAGRAPHS or size <= LOCAL_SAFE_PARAGRAPHS:
            return
        misfit=self._is_misfit(error)
        if error is None or misfit:
            self._adapt_wide(size, misfit)
        else:
            # A transport/other failure is not evidence of clean paragraph positions.
            self._adapt_clean=0
        if size > self.LOCAL_ADAPT_FLOOR:
            return
        if not hasattr(self,'_wide_requests'):
            self._wide_requests=0; self._wide_misfits=0; self._wide_stepped_down=False
        self._wide_requests+=1
        if not misfit:
            return
        self._wide_misfits+=1
        if (not self._wide_stepped_down and self._wide_misfits >= self.WIDE_MISFIT_MIN
                and self._wide_misfits >= self._wide_requests*self.WIDE_MISFIT_SHARE):
            self._wide_stepped_down=True; self._safe_trial=False; self._safe_clean=0
            self._safe_fails=getattr(self,'_safe_fails',-1)+1      # 0 the first time
            self.issue.emit(f'로컬 LLM 문단 묶음 · {LOCAL_SAFE_PARAGRAPHS}문단 넘는 요청에서 문단 위치 오류 '
                            f'{self._wide_misfits}회/{self._wide_requests}회 · '
                            f'{LOCAL_SAFE_PARAGRAPHS}문단씩 나눠 요청 (오류 없이 {self._safe_return_after()}번 이어지면 '
                            f'되돌려 봄 · 번역 결과는 그대로 유지)')

    def _suspend_dynamic(self, unresolved=False):
        # In groups of 12 the cap comes back by itself (v2.8.0.5), so a recovered position error
        # waits for it like at 20 instead of ending lookahead for the whole run.
        cap=self.LOCAL_ADAPT_FLOOR if getattr(self,'_wide_stepped_down',False) else self._local_cap()
        state=self._dynamic_gate.suspend(cap,self.local_max_paragraphs,unresolved)
        if state=='waiting':
            self.issue.emit(f'{self._chunk_label} · 유동 묶음 일시 중지 · 문단 위치 오류 복구 후 기존 최대 상한과 정상 요청 확인 시 자동 재개')
        elif state=='blocked':
            self.issue.emit(f'{self._chunk_label} · 유동 묶음 중지 · 안전 조건 미충족 (이 실행에서는 일반 묶음 유지)')

    def _call_orch(self, orch, chunk, prev: str, recovery: bool, reason: str = 'format'):
        self._wait_if_paused()
        local=getattr(orch,'provider_id','')=='local'
        gate=getattr(self,'_dynamic_gate',None) if local else None
        if local and self._chunk_loops >= self.MAX_LOOPS_PER_CHUNK:
            if gate is not None:
                gate.note(len(chunk.paragraphs),recovery,'other')
            raise ProviderError(ErrorKind.FORMAT, f'로컬 LLM 반복 루프 {self._chunk_loops}회 · 이 청크에는 더 요청하지 않음')
        wide=local and not recovery
        if local:
            self._chunk_local_requests=getattr(self,'_chunk_local_requests',0)+1   # shown on the chunk's log line (v2.7.41)
            # Diagnostic only: distinguish ordinary groups from recovery requests.
            self.__dict__.setdefault('_chunk_local_sizes',[]).append((len(chunk.paragraphs),bool(recovery)))
        try:
            result=self._call_orch_once(orch, chunk, prev, recovery, reason)
        except ProviderError as e:
            if gate is not None:
                gate.note(len(chunk.paragraphs),recovery,'misfit' if self._is_misfit(e) else 'other')
            if wide:
                self._note_wide_request(chunk, e)
            if local and is_loop_error(e):
                self._chunk_loops += 1
                self.issue.emit(f'{self._chunk_label} · {self._part_label(chunk)} · 로컬 LLM이 같은 말을 반복해 끊음 '
                                f'({self._chunk_loops}/{self.MAX_LOOPS_PER_CHUNK}회 · 넘으면 이 청크는 다음 엔진 또는 원문 유지)')
            raise
        if gate is not None:
            gate.note(len(chunk.paragraphs),recovery)
        if wide:
            self._note_wide_request(chunk)
        return result

    def _call_orch_once(self, orch, chunk, prev: str, recovery: bool, reason: str = 'format'):
        if self._chunk_requests >= self.max_requests_per_chunk and getattr(orch,'provider_id','')!='local':
            raise ProviderError(ErrorKind.REFUSAL, f'청크당 요청 상한({self.max_requests_per_chunk}회) 도달 · 비용 보호를 위해 원문 유지')
        # Invisible marks (zero-width characters) never go to the model; the chunk keeps them
        # (its identity) and the result file gets them back (hidden_marks, v2.6.3).
        result=orch.translate_chunk(self.profile, strip_marks(chunk.source_text), self.terms, prev, recovery_mode=recovery,
                                    book_memory=self.book_memory, language_options=self._request_language_options(chunk),
                                    recovery_reason=reason)
        excluded=list(getattr(orch,'last_excluded',[]) or [])
        if excluded and not self._in_second_opinion:
            result,excluded=self._second_opinion(orch, chunk, prev, result, excluded)
        if excluded:
            self._chunk_exclusions.append(([pid for pid,_ in excluded],'EXCLUDED',
                                           '범위 제외 표식(미성년자 성적 내용)',[body for _,body in excluded]))
        return result

    def _second_opinion(self, orch, chunk, prev: str, result, excluded):
        """A paragraph the engine marked with the narrow scope-exclusion marker gets one
        check by the next engine (same instructions, same exclusion rule). A wrong
        exclusion of ordinary adult content is then translated instead of being left
        as source; if the next engine also excludes it, the exclusion stands."""
        backups=[(n,o) for n,o in self._fallback_chain if o is not orch and n not in self._down]
        if not backups:
            return result, excluded
        text,key_id,retries=result
        parsed=parse_tagged_translation(text)
        remaining=[]
        self._in_second_opinion=True
        try:
            for pid,body in excluded:
                para=next((x for x in chunk.paragraphs if x.pid==pid),None)
                if para is None:
                    remaining.append((pid,body)); continue
                sub=Chunk(chunk.index,[para],_estimate_tokens(para.text,self.profile.source_language),len(para.text))
                trail=[f'{self._label(getattr(orch,"provider_id",""))} 범위 제외 표시']; fixed=False
                for fb_id,fb in backups:
                    self._announce(fb_id, f'범위 제외 표시 문단 재확인 (P{pid:06d})')
                    try:
                        t,_,_=self._call_orch(fb, sub, prev, True, 'content')
                    except ProviderError as e:
                        if e.kind==ErrorKind.REFUSAL and '제외 표식' in e.message:
                            trail.append(f'{self._label(fb_id)}도 범위 제외'); break   # a one-paragraph request came back fully excluded
                        trail.append(f'{self._label(fb_id)} {self._kind_ko(e)}'); continue
                    if getattr(fb,'last_excluded',None):
                        trail.append(f'{self._label(fb_id)}도 범위 제외'); break
                    body2=parse_tagged_translation(t).get(pid)
                    if body2:
                        parsed[pid]=body2; fixed=True; self._chunk_fallback_used=True
                        self.provider_chunks[fb_id+'_paragraphs']=self.provider_chunks.get(fb_id+'_paragraphs',0)+1
                        trail.append(f'{self._label(fb_id)} 재확인 후 번역 성공'); break
                self.issue.emit(f'{self._chunk_label} · P{pid:06d} · '+' → '.join(trail)+(' ✓' if fixed else ' → 원문 유지(범위 제외)'))
                if not fixed:
                    remaining.append((pid,body))
        finally:
            self._in_second_opinion=False
        if len(remaining)==len(excluded):
            return result, excluded
        order=[x.pid for x in chunk.paragraphs]
        rebuilt='\n\n'.join(f'<P{k:06d}>\n{parsed[k]}' for k in order if k in parsed)
        return (rebuilt,key_id,retries), remaining

    @staticmethod
    def _shift_digest(text: str) -> str:
        return hashlib.sha256((text or '').encode('utf-8')).hexdigest()[:20]

    def _shifted_chunks(self, by_index: dict, done_map: dict, exclude: set) -> dict:
        """Saved chunks whose translations are shifted (v2.7.52), {index: reason}."""
        out = {}
        lang = self.profile.source_language
        for i, t in done_map.items():
            c = by_index.get(i)
            if c is None or i in exclude or len(c.paragraphs) < 3:
                continue
            try:
                why = length_shift_suspect(c.source_text, t, lang, skipped_paragraph_ids(t))
                if not why:   # v2.7.53: split paragraph · names one place off · dropped narration
                    why = structure_shift_suspect(c.source_text, t, lang, getattr(self, 'terms', None), skipped_paragraph_ids(t))
            except Exception:
                self._phase8_check_incomplete=True
                why = ''
            if why:
                out[i] = why
        # A line translated twice across a chunk boundary: the later chunk goes again.
        order = sorted(i for i in by_index if i in done_map)
        for a, b in zip(order, order[1:]):
            if b in out or b in exclude or b != a + 1:
                continue
            try:
                if repeated_across(by_index[a].source_text, done_map[a], by_index[b].source_text, done_map[b]):
                    out[b] = '앞 청크 마지막 문단과 같은 번역'
            except Exception:
                self._phase8_check_incomplete=True
        return out

    def _leftover_pids(self, chunk, text: str) -> set[int]:
        """Translated paragraphs that still hold 2+ Chinese characters / kana, or one glued to a
        Hangul syllable inside a word (v2.6.4; characters of the confirmed glossary renderings
        are allowed)."""
        allowed=allowed_terms(self.terms)
        out=parse_tagged_translation(text or '')
        bad=set()
        for para in chunk.paragraphs:
            body=out.get(para.pid)
            if body and re.sub(r'\s+','',body)!=re.sub(r'\s+','',para.text) and leftover_needs_fix(body, allowed):
                bad.add(para.pid)
        return bad | self._stray_pids(chunk, text, out)

    @staticmethod
    def _leftover_text(left, shifts) -> str:
        """Unresolved paragraphs and suspect chunks, counted apart and with their numbers (v2.8.0.2)."""
        def some(names):
            return ' ('+', '.join(names[:6])+(' …' if len(names)>6 else '')+')'
        parts=[]
        pids=sorted(set(left)); chunks=sorted(shifts)
        if pids: parts.append(f'문단 {len(pids):,}개'+some([f'P{p:06d}' for p in pids]))
        if chunks: parts.append(f'문단 자리 의심 청크 {len(chunks):,}개'+some([f'청크 {i+1}' for i in chunks]))
        return ' · '.join(parts) or '없음'

    def _small_pids(self, translations: dict, pids: set) -> set[int]:
        """Of the unresolved paragraphs, those no one has to correct by hand (v2.9.0.2)."""
        lang=self.profile.source_language; allowed=allowed_terms(self.terms); small=set()
        for c in self.chunks:
            here=[p for p in c.paragraphs if p.pid in pids] if c.index in translations else []
            if not here: continue
            out=parse_tagged_translation(translations[c.index])
            for p in here:
                raw=out.get(p.pid,''); body=tidy_saved(raw,p.pid,p.text) if raw else ''
                if not re.search(r'[가-힣]',body): continue
                issues=paragraph_issues(p.text,raw,lang,allowed)
                if small_residue(p.text,body,issues,leftover_script(body,allowed),latin_fragments(p.text,body,lang,allowed)):
                    small.add(p.pid)
        return small

    def _leftover_report(self, translations: dict, pids: set, limit: int = 300) -> str:
        """Lines for the 미완료 목록 tab (v2.6.11): which paragraph, what is left in it and the
        Korean around it, so it can be found in the result file. Before, a book whose chunks were
        all finished showed an empty list while the log said untranslated parts were left."""
        allowed=allowed_terms(self.terms) if getattr(self,'terms',None) else ''
        lang=getattr(getattr(self,'profile',None),'source_language','')
        rows=[]
        for c in self.chunks:
            if c.index not in translations: continue
            out=parse_tagged_translation(translations[c.index])
            for p in c.paragraphs:
                if p.pid not in pids: continue
                raw=out.get(p.pid,'')
                body=tidy_saved(raw, p.pid, p.text) if raw else ''
                found=list(dict.fromkeys(leftover_script(body, allowed)))+latin_fragments(p.text, body, lang, allowed)
                reasons=paragraph_issues(p.text,raw,lang,allowed) if lang in ('zh','ja') else ()
                found=list(reasons)+found
                draft=draft_left_in(p.text,raw,p.pid) if raw and p.pid in getattr(self,'_draft_seen',()) else ''
                if draft: found.insert(0,'모델 설명이 본문에 남음('+draft+')')
                if raw.strip() and not body.strip():
                    found.insert(0,'번역 본문 없음 · 원문 유지'); body=p.text
                key=found[0] if found else ''
                at=body.find(key) if key else 0
                snip=re.sub(r'\s+',' ',body[max(0,at-25):at+25]).strip()
                rows.append(f'청크 {c.index+1}\tP{p.pid:06d}\t정비 사유: '+' '.join(dict.fromkeys(found))[:40]+f'\t…{snip}…'+self._result_line_suffix([p.pid]))
                if len(rows)>=limit: break
            if len(rows)>=limit: break
        more=len(pids)-len(rows)
        head=['번역 정비 미해결 문단 (원문 잔존·문단 누락·주석 누락 의심·한자·가나·영문 조각)',
              '※ 결과 파일에서 "…" 사이의 글을 찾아 확인하세요. 문맥상 맞는 표기면 그대로 두어도 됩니다.','']
        return '\n'.join(head+rows+([f'… 외 {more:,}곳'] if more>0 else []))+'\n'

    def _quality_pids(self, chunk, text: str) -> set[int]:
        """Unresolved integrity defects, not literary style or uncertain word choices."""
        lang=self.profile.source_language
        out=parse_tagged_translation(text or '')
        # A response consisting only of discarded IDs has no translated prose.
        # The renderer preserves the original; flag just that exceptional case.
        empty_id={p.pid for p in chunk.paragraphs if getattr(p,'translatable',True)
                  and 'P' in out.get(p.pid,'') and not tidy_saved(out[p.pid],p.pid,p.text).strip()}
        if lang not in ('zh','ja'):
            return self._leftover_pids(chunk,text) | self._bracket_pids(chunk,text) | empty_id
        allowed=allowed_terms(self.terms)
        return empty_id | {p.pid for p in chunk.paragraphs if getattr(p,'translatable',True)
                and paragraph_issues(p.text,out.get(p.pid,''),lang,allowed)}

    def _quality_retry_merge(self, chunk, base: str, result: str) -> str:
        # Guard only repaired saved Korean. Entirely untranslated source and normal new
        # chunks still follow the established translation path.
        lang=self.profile.source_language
        if lang not in ('zh','ja') or not base:
            return result
        old=parse_tagged_translation(base); new=parse_tagged_translation(result)
        allowed=allowed_terms(self.terms); kept=[]
        for p in chunk.paragraphs:
            before=old.get(p.pid,''); after=new.get(p.pid,'')
            if not getattr(p,'translatable',True) or before==after or not re.search(r'[가-힣]',before):
                continue
            if paragraph_issues(p.text,before,lang,allowed) and not full_retry_better(p.text,before,after,lang,allowed):
                new[p.pid]=before; kept.append(p.pid)
        if not kept:
            return result
        self.issue.emit(f'{self._chunk_label} · 정비 결과 불충분 · 기존 번역 유지 {len(kept)}문단 · '+', '.join(f'P{x:06d}' for x in kept[:6]))
        return '\n\n'.join(f'<P{p.pid:06d}>\n{new[p.pid]}' for p in chunk.paragraphs if p.pid in new)

    def _stray_pids(self, chunk, text: str, parsed=None) -> set[int]:
        """Translated paragraphs with a meaningless Latin fragment ("ber", "ing") that is not in
        their source (v2.6.11): translated again like a paragraph with leftover Han characters."""
        lang=getattr(getattr(self,'profile',None),'source_language','')
        if lang not in ('zh','ja'):
            return set()
        allowed=allowed_terms(self.terms) if getattr(self,'terms',None) else ''
        out=parsed if parsed is not None else parse_tagged_translation(text or '')
        return {p.pid for p in chunk.paragraphs
                if out.get(p.pid) and getattr(p,'translatable',True) and latin_fragments(p.text, out[p.pid], lang, allowed)}

    @staticmethod
    def _bracket_pids(chunk, text: str) -> set[int]:
        """Paragraphs whose saved Korean still holds <WHACK> / [System] in English (saved by a
        build before v2.5.6, which kept those words untranslated): translated again (v2.5.7)."""
        out=parse_tagged_translation(text or '')
        return {p.pid for p in chunk.paragraphs if stale_bracket_prose(p.text, out.get(p.pid, ''))}

    def _partial_retry_chunk(self, chunk, stored: str, kept=(), handled=()):
        """A PARTIAL chunk from an earlier run: keep its translated paragraphs and
        return a chunk of only the paragraphs still left as source (or None)."""
        parsed=parse_tagged_translation(stored or '')
        if not parsed:
            return chunk
        norm=lambda t: re.sub(r'\s+','',t or '')
        left=[]
        for para in chunk.paragraphs:
            body=parsed.get(para.pid)
            if not para.translatable or para.pid in handled:
                continue
            # Kept paragraphs are re-sent even when half Korean (one refused sentence kept
            # as source inside a translated paragraph), as are paragraphs with chatter or
            # a long verbatim source run (rows saved before kept paragraphs were recorded).
            if body is None or para.pid in kept or norm(body) in {norm(para.text), norm(escape_protocol_literals(para.text))} \
                    or meta_leak(para.text, body) or untranslated_residue(para.text, body, self.profile.source_language):
                left.append(para)
        if not left:
            return None
        if len(left)==len(chunk.paragraphs):
            return chunk
        lang=self.profile.source_language
        return Chunk(chunk.index,left,sum(_estimate_tokens(x.text,lang) for x in left),sum(len(x.text) for x in left))

    _SENT_CJK = re.compile(r'[^。！？!?…\n]*(?:[。！？!?…]+[」』”’"\')）]*|$)')
    _SENT_EN = re.compile(r'[^.!?\n]*(?:[.!?]+["”’\')]*|$)')

    def _untranslated_runs(self, src: str, body: str) -> list[str]:
        """Source sentences still present verbatim inside a mostly Korean paragraph
        (a piece kept as source when one sentence was refused), grouped into runs of
        neighbouring sentences."""
        rx=self._SENT_EN if self.profile.source_language=='en' else self._SENT_CJK
        allowed=allowed_terms(self.terms)
        def foreign(t):
            if self.profile.source_language=='en':
                return len(re.findall(r'[A-Za-z]+', t))>=3
            # confirmed renderings the user kept in Han (a name) do not count, as whole words (v2.7.53)
            return bool(re.search(r'[一-龥ぁ-ゟ゠-ヿ]', _without_allowed(t, allowed)))
        flagged=[m for m in rx.finditer(src) if m.group(0).strip() and len(m.group(0).strip())>=2
                 and foreign(m.group(0)) and m.group(0).strip() in body]
        runs=[]
        for m in flagged:
            if runs:
                start,end=runs[-1]
                joined=src[start:m.end()].strip()
                if not src[end:m.start()].strip() and joined in body:
                    runs[-1]=(start,m.end()); continue   # neighbouring sentence, kept together in the body
            runs.append((m.start(),m.end()))
        return [src[x:y].strip() for x,y in runs]

    def _targeted_fixes(self, chunk, base: str, kept, engines, prev: str):
        """Fix a stored chunk without re-translating whole (possibly huge) paragraphs:
        - sentences still in the source language inside a translated paragraph: only those
          sentences are sent, all of the chunk's in ONE request (the Korean around them is kept);
        - a few leftover Chinese characters / kana: one repair request per engine, in order.
        Returns (base, kept for full re-translation, handled pids, pids still partly source)."""
        out=parse_tagged_translation(base or ''); kept=set(kept or ()); handled=set(); still=set()
        leftover=self._leftover_pids(chunk, base)
        stray=self._stray_pids(chunk, base, out)
        norm=lambda t: re.sub(r'\s+','',t or '')
        pieces=[]   # (pid, run)
        append_notes=set()
        for para in chunk.paragraphs:
            body=out.get(para.pid)
            if not body or not para.translatable or not re.search(r'[가-힣]', body):
                continue
            src=escape_protocol_literals(para.text)
            if norm(body)==norm(src):
                continue
            runs=self._untranslated_runs(src, body) if (para.pid in kept or untranslated_residue(para.text, body, self.profile.source_language)) else []
            note=explicit_missing_note(src,body,self.profile.source_language)
            if note and not runs:
                runs=[note]; append_notes.add((para.pid,note))
            if runs:
                handled.add(para.pid); kept.discard(para.pid)
                pieces.extend((para.pid, r) for r in runs)
        if pieces:
            temp=[Paragraph(k+1, run, '\n\n', '', True) for k,(_,run) in enumerate(pieces)]
            work=Chunk(chunk.index, temp, sum(_estimate_tokens(x.text,self.profile.source_language) for x in temp), sum(len(x.text) for x in temp))
            saved=(self._chunk_exclusions,self._pending_traces,self._para_text)
            down_before=dict(self._down); bench_before=dict(self._benched)
            self._chunk_exclusions=[]; self._pending_traces=[]; self._para_text={**self._para_text, **{p.pid:p.text for p in temp}}
            failed_ids=set(); got={}
            try:
                text,*_=self._translate_with_engines(engines, work, prev)
                got=parse_tagged_translation(text)
                failed_ids={x for ids,_,_,_ in self._chunk_exclusions for x in ids}
            except ProviderError as e:
                failed_ids={p.pid for p in temp}
                self.issue.emit(f'{self._chunk_label} · 원문으로 남은 문장 {len(temp)}곳 다시 번역 실패 ({self._kind_ko(e)}) · 원문 유지')
            finally:
                self._chunk_exclusions,self._pending_traces,self._para_text=saved
                # the pieces belong to this chunk: engine re-check counters advance once per chunk
                for n,v in down_before.items():
                    if n in self._down: self._down[n]=v
                for n,v in bench_before.items():
                    if n in self._benched: self._benched[n]=v
            done={}
            for k,(pid_,run) in enumerate(pieces, start=1):
                ko=(got.get(k) or '').strip()
                lang=self.profile.source_language; allowed=allowed_terms(self.terms)
                if k in failed_ids or not ko or norm(ko)==norm(run):
                    still.add(pid_); continue
                if lang in ('zh','ja') and (not re.search(r'[가-힣]',ko) or paragraph_issues(run,ko,lang,allowed)):
                    still.add(pid_); continue
                if (pid_,run) in append_notes:
                    # Explicit source annotation, not an inferred missing sentence.
                    out[pid_]=out[pid_].rstrip()+' '+note_output(ko)
                elif run in out[pid_]:
                    out[pid_]=out[pid_].replace(run,ko,1)
                else:
                    still.add(pid_); continue
                done[pid_]=done.get(pid_,0)+1
            # Failed first-stage pieces get the normal full-paragraph fallback once.
            # Don't let a handled flag prevent the fallback, or a stale failure flag
            # mark a later successful full-paragraph repair as still partial.
            handled.difference_update(still); kept.update(still); still.clear()
            if done:
                self.issue.emit(f'{self._chunk_label} · 원문 잔존 문장·명시적 주석 {sum(done.values())}곳만 다시 번역 ✓ (번역된 부분은 유지 · '
                                +', '.join(f'P{x:06d}' for x in sorted(done)[:6])+')')
        for para in chunk.paragraphs:
            if para.pid in handled or para.pid not in leftover:
                continue
            body=out.get(para.pid,''); src=escape_protocol_literals(strip_marks(para.text))
            allowed=allowed_terms(self.terms)
            lang=self.profile.source_language
            if lang not in ('zh','ja') and para.pid in stray and not leftover_needs_fix(body,allowed):
                kept.add(para.pid); continue
            tried=False
            for name,orch in (engines if getattr(self,'_repair_enabled',True) else []):
                if name in self._down: continue
                try:
                    self._wait_if_paused()
                    key=orch._pick_key()
                    fixed=orch._repair_leftover(f'<P{para.pid:06d}>\n{src}', f'<P{para.pid:06d}>\n{body}', self.terms, key, set(), repair_language=lang)
                    tried=True
                except TranslationCancelled:
                    raise
                except Exception:
                    continue
                new=parse_tagged_translation(fixed).get(para.pid, body)
                if local_repair_better(src,body,new,lang,allowed):
                    body=new
                if tried:
                    break  # one returned local repair; next attempt uses a different approach
            out[para.pid]=body
            if not leftover_needs_fix(body,allowed) and not latin_fragments(src,body,lang,allowed):
                handled.add(para.pid); kept.discard(para.pid)
            else:
                kept.add(para.pid)  # full-paragraph fallback, even for a long paragraph
        new_base='\n\n'.join(f'<P{p.pid:06d}>\n{out[p.pid]}' for p in chunk.paragraphs if p.pid in out)
        # A first-stage response can fix some issues without fixing all. Never skip
        # the paragraph merely because one piece was successfully translated.
        pending=self._quality_pids(chunk,new_base)
        handled.difference_update(pending); kept.update(pending)
        return new_base, kept, handled, still

    @staticmethod
    def _norm_para(text: str) -> str:
        return re.sub(r'\s+','',text or '')

    def _paragraph_memory(self, rows) -> dict[str,str]:
        memory={}
        for r in rows:
            if r['status'] not in ('COMPLETED','PARTIAL') or not r['translation']:
                continue
            src=parse_tagged_translation(r['source_text'] or ''); out=parse_tagged_translation(r['translation'])
            kept=Database.kept_pid_set(r)
            for k,body in src.items():
                t=out.get(k)
                if k in kept:
                    continue
                if t and self._norm_para(t)!=self._norm_para(body) and not meta_leak(body,t) and not untranslated_residue(body,t,self.profile.source_language) \
                        and not leftover_needs_fix(t, allowed_terms(self.terms)) and not stale_bracket_prose(body,t) \
                        and not stray_latin(body, t, self.profile.source_language, allowed_terms(self.terms)) \
                        and not (self.profile.source_language in ('zh','ja') and paragraph_issues(body,t,self.profile.source_language,allowed_terms(self.terms))):
                    # Keyed by the paragraph's place AND its text: the same book keeps its paragraph
                    # numbers (they come from the source text alone), so a resumed or re-chunked job
                    # finds every paragraph it translated. A short line repeated elsewhere in the book
                    # (“好。”, “……”) is not taken from another place: there the speaker and the speech
                    # level may differ, and the line is translated with its own context (v2.5.3).
                    memory[(int(k), self._norm_para(body))]=t
        return memory

    def _base_from_memory(self, chunk, memory: dict) -> str | None:
        """Tagged text for the chunk: remembered translations, source for the rest."""
        known=0; rows=[]
        for p in chunk.paragraphs:
            src=escape_protocol_literals(p.text); t=memory.get((int(p.pid), self._norm_para(src)))
            if t: known+=1
            rows.append(f'<P{p.pid:06d}>\n{t if t else src}')
        return '\n\n'.join(rows) if known else None

    @staticmethod
    def _merge_partial(chunk, stored: str, new_text: str) -> str:
        merged=parse_tagged_translation(stored or ''); merged.update(parse_tagged_translation(new_text or ''))
        return '\n\n'.join(f'<P{p.pid:06d}>\n{merged[p.pid]}' for p in chunk.paragraphs if p.pid in merged)

    def _final_check(self, db, pid, translations: dict, engines, context_chars: int) -> None:
        """v2.7.54: before the job is reported finished, every saved chunk is checked once
        more for paragraphs in the wrong place (a chunk whose paragraph fix kept an old line,
        one saved by an earlier build, or one still odd after a whole redo). Those paragraphs
        - every paragraph of a chunk that was already translated again whole - are translated
        one by one, each alone. A chunk is done this way only once ever (a 'p:' mark with the
        digest of the result; v2.7.6: also when older builds used up both whole redos), so the
        check cannot go round in a loop; a clean book costs no request (only the check)."""
        self._phase8_shift_pending={}
        self._phase8_check_incomplete=False
        if not translations:
            return
        try:
            done = {int(r['chunk_index']): r['translation'] for r in db.completed_translations(pid)}
            digests = db.shift_redone_digests(pid)
        except Exception:
            self._phase8_check_incomplete=True
            self.issue.emit('최종 점검 · 저장된 청크 확인 실패 · 검증 미완료')
            return
        by_index = {c.index: c for c in self.chunks}
        skip = set()
        for i, t in done.items():
            marks = digests.get(i, ())
            # v2.7.6: the one paragraph-by-paragraph pass is what is counted here. A chunk whose
            # two whole redos were used up by an older build still gets it once; after it the
            # chunk is never asked again.
            if any(str(m).startswith('p:2:') for m in marks):
                skip.add(i)
        self.api_state.emit('최종 점검 중 · 저장된 청크의 문단 자리 확인')
        try:
            all_found=self._shifted_chunks(by_index,done,set())
        except Exception:
            self._phase8_check_incomplete=True
            self.issue.emit('최종 점검 · 문단 자리 검사 실패 · 이상 없음으로 확정하지 않음')
            return
        # v2.9.0.2: chunks whose every paragraph, asked alone, said the same thing in the same
        # place are in order; the rule only finds their shape unusual.
        for i in [i for i in all_found if 'p:ok:'+self._shift_digest(done[i]) in digests.get(i,())]:
            all_found.pop(i)
        self._phase8_shift_pending=dict(all_found)
        found={i:why for i,why in all_found.items() if i not in skip}
        if not found:
            self.issue.emit(f'최종 점검 · 저장된 청크 {len(done)}개 확인 · 미해결 문단 자리 의심 {len(all_found)}청크'+(' · 검증 미완료' if self._phase8_check_incomplete else ''))
            return
        total = len(self.chunks); n = len(found); lang = self.profile.source_language
        self.issue.emit(f'최종 점검 · 문단이 어긋난 청크 {n}개 · 그 문단만 하나씩 다시 번역합니다')
        fixed = 0; confirmed = 0
        for k, i in enumerate(sorted(found), 1):
            if self._stop:
                raise TranslationCancelled()
            c = by_index[i]; old = done[i]
            whole_redone = any(not str(m).startswith('p:') for m in digests.get(i, ()))
            try:
                targets, why = structure_targets(c.source_text, old, lang, self.terms, set(skipped_paragraph_ids(old)))
            except Exception:
                targets, why = [], ''
            if whole_redone or not targets:   # still odd after a whole redo, or no paragraph named
                targets = [p.pid for p in c.paragraphs if getattr(p, 'translatable', True)][:STRUCTURE_FIX_MAX]
                why = found[i] if not whole_redone else '다시 번역한 뒤에도 어긋남 · 모든 문단'
            self._chunk_label = f'최종 점검 {k}/{n} · 청크 {i+1}/{total}'
            self.api_state.emit(f'최종 점검 중 · 다시 번역 {k}/{n} · 청크 {i+1}/{total}')
            prev = self._roll_context('', done.get(i-1, '') or '', context_chars) if done.get(i-1) else ''
            try:
                new = self._structure_fix(c, old, engines, prev, force=targets, force_why=why)
            except TranslationCancelled:
                raise
            except Exception:
                new = old     # an engine problem here never stops the job: the saved text stays
            asked=dict(getattr(self,'_structure_new',None) or {}); saved_text=done[i]; self._structure_new={}
            try:
                second=any(str(m).startswith('p:') for m in digests.get(i,()))
                stage='p:2:' if second else 'p:'
                # The candidate must actually clear the known shift, including its
                # boundary, without introducing another suspect neighbouring chunk.
                local={j:done[j] for j in (i-1,i,i+1) if j in done}
                old_bad=self._shifted_chunks(by_index,local,set())
                if new and new!=old:
                    local[i]=new
                    new_bad=self._shifted_chunks(by_index,local,set())
                    if i not in new_bad and not (set(new_bad)-set(old_bad)) and not (self._quality_pids(c,new)-self._quality_pids(c,old)):
                        db.set_chunk_status(pid,i,'COMPLETED',translation=new,prompt_version=PROMPT_VERSION)
                        translations[i]=new; done[i]=new; fixed+=1
                        self._phase8_shift_pending.pop(i,None)
                db.mark_shift_redone(pid,[i],stage+self._shift_digest(done[i]))
                if (i in self._phase8_shift_pending and done[i]==saved_text and '앞 청크' not in found[i]
                        and set(targets)<=set(asked) and same_places(parse_tagged_translation(saved_text),asked,targets)):
                    db.mark_shift_redone(pid,[i],'p:ok:'+self._shift_digest(saved_text))
                    self._phase8_shift_pending.pop(i,None); confirmed+=1
            except Exception:
                self._phase8_check_incomplete=True
        self.issue.emit(f'최종 점검 · 청크 {n}개 중 {fixed}개 복구 확인'+(f' · {confirmed}개 제자리 확인' if confirmed else '')+f' · 문단 자리 미해결 {len(self._phase8_shift_pending)}청크')

    def _speech_mode(self) -> str:
        """인물 말투 tab's 말투 적용 (v2.7.6.2): read again when app.json changes, so a change
        made while the job runs applies from the next request."""
        from ..speech_levels import speech_mode
        try:
            m=(CONFIG_DIR/'app.json').stat().st_mtime
            if m!=getattr(self,'_speech_mode_mtime',None):
                self._speech_mode_mtime=m
                self._speech_mode_value=speech_mode(load_json(CONFIG_DIR/'app.json').get('speech_mode'))
        except Exception:
            pass
        return getattr(self,'_speech_mode_value','model')

    def _speech_fix(self, chunk, text: str, engines, prev: str) -> str:
        """v2.7.6.1: a line between two characters in another speech level than the table
        gives them, while the rest of the same scene keeps it, is translated again with that
        pair's level named (one paragraph per request, at most 4 in a chunk). Finding them is
        a computation only; a chunk without such a line costs nothing. The new answer is used
        only when its dialogue is in the expected level; otherwise the old one stays."""
        rows=getattr(self,'speech_table',None)
        if not rows:
            return text
        mode=self._speech_mode()
        if mode=='model':
            return text      # 모델에 맡김: the level is the model's call; nothing is corrected
        try:
            from ..speech_check import outliers, keeps_level
            out=parse_tagged_translation(text)
            src={p.pid:p.text for p in chunk.paragraphs}
            # v2.7.7.0: 말투표대로 — a line that strays is translated again even when the scene
            # has more such lines (a model's repeated mistake is not taken for a change in the
            # story any more). 문맥대로 rows and rows whose note writes a change are not checked.
            found=outliers(src, out, rows, strict=True)
            # v2.7.7.1: a pair whose lines the model kept in its own level twice in a row even
            # when told the table's level is left alone for the rest of this run: the table
            # does not fit this part of the story (주지약 ↔ 송청서 polite early on, 반말 in the
            # table). A model's slip (빙설아 → 송청서) is corrected when asked, so it never stops.
            held=self.__dict__.setdefault('_speech_held',set())
            found=[(q,r) for q,r in found if (r['speaker'],r['listener']) not in held]
        except Exception:
            return text
        if not found:
            return text
        by_pid={p.pid:p for p in chunk.paragraphs}
        lang=self.profile.source_language
        pairs=sorted({f"{r['speaker']}→{r['listener']} {r['level']}" for _,r in found})
        self.issue.emit(f'{self._chunk_label} · 말투 확인 · '+', '.join(pairs)+f' · 다른 말투로 튄 대사 {len(found)}문단만 다시 번역')
        fixed=0
        tried={}; took={}
        saved=(self._chunk_exclusions,self._pending_traces,self._para_text)
        down_before=dict(self._down); bench_before=dict(self._benched)
        try:
            for pid_,row in found:
                para=by_pid.get(pid_)
                if para is None or not getattr(para,'translatable',True):
                    continue
                before=[out[q.pid] for q in chunk.paragraphs if q.pid<pid_ and q.pid in out]
                ctx=self._roll_context(prev, '\n\n'.join(before), getattr(self,'context_chars',3000)) if before else prev
                work=Chunk(chunk.index,[para],_estimate_tokens(para.text,lang),len(para.text))
                self._chunk_exclusions=[]; self._pending_traces=[]
                key=(row['speaker'],row['listener']); tried[key]=tried.get(key,0)+1
                self._speech_override=[dict(row, note=('이 문단의 대사는 이 말투로 · '+(row.get('note') or ''))[:40])]
                try:
                    new_text,*_=self._translate_with_engines(engines, work, ctx)
                except ProviderError:
                    continue
                finally:
                    self._speech_override=None
                if self._chunk_exclusions:
                    continue
                new=(parse_tagged_translation(new_text).get(pid_) or '').strip()
                old=out.get(pid_,'')
                if (not new or not re.search(r'[가-힣]',new) or not keeps_level(new,row['speaker'],row['family'])
                        or not (0.6*len(old.strip()) <= len(new) <= 1.6*len(old.strip())+20)):
                    continue
                indent=re.match(r'[ \t\u3000]*', old).group(0)
                out[pid_]=new if (not indent or new.startswith(indent)) else indent+new
                fixed+=1; took[key]=took.get(key,0)+1
        finally:
            self._speech_override=None
            self._chunk_exclusions,self._pending_traces,self._para_text=saved
            for n,v in down_before.items():
                if n in self._down: self._down[n]=v
            for n,v in bench_before.items():
                if n in self._benched: self._benched[n]=v
        self.issue.emit(f'{self._chunk_label} · 말투 확인 · {fixed}문단 고침 ✓'+(f' · {len(found)-fixed}문단은 이전 번역 유지' if len(found)>fixed else ''))
        try:
            refused=self.__dict__.setdefault('_speech_refused',{})
            held=self.__dict__.setdefault('_speech_held',set())
            for key in tried:
                refused[key]=0 if took.get(key) else refused.get(key,0)+1
                if refused[key]>=2 and key not in held:
                    held.add(key)
                    self.issue.emit(f'{self._chunk_label} · 말투 확인 · {key[0]}→{key[1]} · 말투를 알려 줘도 두 번 이어서 장면 말투를 지킴 '
                                    '· 말투표가 이 대목과 맞지 않는 것으로 보고 이번 번역에서는 다시 번역하지 않음')
        except Exception:
            pass
        if not fixed:
            return text
        return '\n\n'.join(f'<P{p.pid:06d}>\n{out[p.pid]}' for p in chunk.paragraphs if p.pid in out)

    def _structure_fix(self, chunk, text: str, engines, prev: str, force=None, force_why: str = '') -> str:
        """v2.7.53: after a chunk is finished (whole, in parts, or only its untranslated
        paragraphs), paragraphs that lost their own sentences - the narration after a line of
        dialogue moved to the next paragraph or left out, names that belong to the neighbour,
        or (when the chunk fails the length rule) far off in length - are translated again,
        each paragraph alone so it cannot land in another's place. Paragraphs of 8 or fewer
        from split recovery were never judged before; now every finished chunk is. Only the
        flagged paragraphs cost a request (computing the check takes no time); a paragraph
        whose new answer is no better keeps the old one, and nothing is asked twice."""
        try:
            skip=set(skipped_paragraph_ids(text))
            if force is not None:   # v2.7.54 final check: the paragraphs chosen by the caller
                targets,why=[p for p in force if p not in skip],force_why
            else:
                targets,why=structure_targets(chunk.source_text, text, self.profile.source_language, self.terms, skip)
                # v2.9.0.2: a paragraph that holds the model's draft or remark too
                drafts=[p for p in draft_pids(chunk.source_text, text, skip) if p not in targets]
                if drafts:
                    targets=list(targets)+drafts
                    why=' · '.join(x for x in (why,f'초안·설명 섞임 {len(drafts)}곳') if x)
        except Exception:
            return text
        if not targets:
            return text
        out=parse_tagged_translation(text)
        by_pid={p.pid:p for p in chunk.paragraphs}
        targets=[t for t in targets if t in by_pid and getattr(by_pid[t],'translatable',True)]
        if not targets:
            return text
        dropped_only=set()
        try:
            found=structure_issues(chunk.source_text, text, self.profile.source_language, self.terms, skip)
            dropped_only=set(found.get('dropped') or ())
        except Exception:
            pass
        shown=targets[:STRUCTURE_FIX_MAX]
        self._structure_new={}      # what each paragraph said when asked alone (v2.9.0.2)
        lang=self.profile.source_language
        self.issue.emit(f'{self._chunk_label} · 문단 확인 · {why} · '+', '.join(f'P{x:06d}' for x in shown[:6])
                        +(' …' if len(shown)>6 else '')+f' · 그 문단만 하나씩 다시 번역')
        fixed=0; kept_old=0
        saved=(self._chunk_exclusions,self._pending_traces,self._para_text)
        down_before=dict(self._down); bench_before=dict(self._benched)
        try:
            for pid_ in shown:
                para=by_pid[pid_]
                before=[out[q.pid] for q in chunk.paragraphs if q.pid<pid_ and q.pid in out and q.pid not in shown]
                ctx=self._roll_context(prev, '\n\n'.join(before), getattr(self,'context_chars',3000)) if before else prev
                work=Chunk(chunk.index,[para],_estimate_tokens(para.text,lang),len(para.text))
                self._chunk_exclusions=[]; self._pending_traces=[]
                try:
                    new_text,*_=self._translate_with_engines(engines, work, ctx)
                except ProviderError:
                    kept_old+=1; continue
                if any(pid_ in ids for ids,_,_,_ in self._chunk_exclusions):
                    kept_old+=1; continue   # the engine kept it as source: the old Korean stays
                new=(parse_tagged_translation(new_text).get(pid_) or '').strip()
                old=out.get(pid_,'')
                if not new or not re.search(r'[가-힣]',new) or re.sub(r'\s+','',new)==re.sub(r'\s+','',para.text):
                    kept_old+=1; continue
                if draft_left_in(para.text,new,pid_):
                    self.__dict__.setdefault('_draft_seen',set()).add(pid_)
                    kept_old+=1; continue   # still a draft or a remark in it (v2.9.0.2)
                self._structure_new[pid_]=new
                if pid_ in dropped_only and narration_dropped(para.text,new,lang):
                    kept_old+=1; continue   # more words alone do not prove the missing narration returned
                if lang in ('zh','ja'):
                    allowed=allowed_terms(self.terms)
                    if set(paragraph_issues(para.text,new,lang,allowed))-set(paragraph_issues(para.text,old,lang,allowed)):
                        kept_old+=1; continue  # do not introduce a new integrity defect
                indent=re.match(r'[ \t\u3000]*', old).group(0)
                out[pid_]=new if (not indent or new.startswith(indent)) else indent+new
                fixed+=1
        finally:
            self._chunk_exclusions,self._pending_traces,self._para_text=saved
            for n,v in down_before.items():
                if n in self._down: self._down[n]=v
            for n,v in bench_before.items():
                if n in self._benched: self._benched[n]=v
        self.issue.emit(f'{self._chunk_label} · 문단 확인 · {fixed}문단 다시 번역 ✓'+(f' · {kept_old}문단은 이전 번역 유지' if kept_old else ''))
        return '\n\n'.join(f'<P{p.pid:06d}>\n{out[p.pid]}' for p in chunk.paragraphs if p.pid in out)

    def _translate_parts(self, orch, parts, prev: str, depth: int):
        results=[]; total_retry=0; key_id=''; child_prev=prev
        same_pid = len({p.pid for part in parts for p in part.paragraphs}) == 1
        mark=len(self._chunk_exclusions); tmark=len(self._pending_traces); failures=0; last_error=None
        for part in parts:
            try:
                text,key_id,retries=self._translate_recover(orch,part,child_prev,depth+1)
                total_retry += retries; child_prev=text[-3000:]
            except ProviderError as e:
                if e.kind not in self._KEEPABLE_PART_KINDS:
                    raise
                text=None
                trail=[f'{self._label(getattr(orch,"provider_id",""))} {self._kind_ko(e)}']
                for fb_id,fb in self._fallback_chain:
                    if fb is orch or not self._fallback_allowed(e, self.allow_policy_fallback):
                        continue
                    if fb_id in self._down or fb_id in self._benched:
                        # Say why the backup was not asked, so "→ 원문 유지" is never unexplained.
                        trail.append(f'{self._label(fb_id)} 쉬는 중(앞서 사용 불가)'); continue
                    before=len(self._chunk_exclusions)
                    # The main engine's split retries ran without the previous chunk's
                    # context (to stop input-filter cascades). A backup engine gets that
                    # context back so names, setting and flow stay continuous.
                    fb_prev=(self._chunk_prev+'\n'+child_prev).strip()[-self.context_chars:] if self._chunk_prev else child_prev
                    self._announce(fb_id, f'보조 번역 중 ({self._part_label(part)} · 앞 엔진 {trail[-1]})')
                    try:
                        text,key_id,retries=self._translate_recover(fb,part,fb_prev,depth+1)
                        total_retry += retries; child_prev=text[-3000:]; self._chunk_fallback_used=True
                        self.provider_chunks[fb_id+'_paragraphs']=self.provider_chunks.get(fb_id+'_paragraphs',0)+len(part.paragraphs)
                        partial=len(self._chunk_exclusions)>before
                        trail.append(f'{self._label(fb_id)} {"부분 성공(일부 문장 원문 유지)" if partial else "성공"}')
                        self._trace(part, trail, ok=not partial)
                        break
                    except ProviderError as e2:
                        backup_down = e2.kind in self._INFRA_KINDS or e2.kind in {ErrorKind.RATE_LIMIT, ErrorKind.KEY_BLOCKED, ErrorKind.FATAL}
                        if e2.kind not in self._KEEPABLE_PART_KINDS and not backup_down:
                            raise
                        trail.append(f'{self._label(fb_id)} {self._kind_ko(e2)}')
                        if fb_id!='local' and backup_down:
                            # The BACKUP failed (quota, key, outage). That says nothing about the
                            # main engine or this chunk: keep the main engine's translations and
                            # keep this part as source if no other backup can take it. A lasting
                            # failure benches the backup for blocked parts for a few chunks; it
                            # stays available if the main engine itself goes down.
                            if e2.kind in {ErrorKind.QUOTA, ErrorKind.KEY_BLOCKED, ErrorKind.AUTH, ErrorKind.FATAL} and fb_id not in self._benched:
                                self._benched[fb_id]=max(1,int(self.gemini_probe_every or 10))
                                self.issue.emit(f'⚠ 보조 엔진 {self._label(fb_id)} 사용 불가 ({self._kind_ko(e2)}: {e2.message[:120]}) · 막힌 문단은 다른 보조 엔진이 맡거나 원문으로 남습니다')
                            text=None
                            continue
                        if fb_id=='local' and e2.kind in {ErrorKind.TRANSIENT, ErrorKind.FATAL}:
                            # Local server off / wrong model: stop using it for this file
                            # (re-checked every N chunks) instead of waiting on every part.
                            self._down.setdefault('local',0)
                            if not self._local_warned:
                                self._local_warned=True
                                self.issue.emit(f'⚠ 로컬 LLM 사용 불가 · {e2.message[:200]}')
                            e=ProviderError(e.kind, e.message, e.status_code)
                        elif e2.kind in {ErrorKind.TRANSIENT, ErrorKind.FATAL}:
                            e=ProviderError(e.kind, e2.message, e2.status_code)
                        else:
                            e=e2
                        text=None
                if text is None:
                    # Keep this isolated part as source; siblings keep their translations.
                    failures += 1; last_error=e
                    trail.append('원문 유지')
                    bodies=list(parse_tagged_translation(part.source_text).values())
                    self._chunk_exclusions.append(([p.pid for p in part.paragraphs],e.kind.value,' → '.join(trail)[:200],bodies))
                    self._pending_traces.append((part,trail))
                    text=part.source_text
            results.append(text)
        if failures == len(parts):
            # Nothing in this group translated: report it as one failure upward
            # instead of a partial made only of source text.
            del self._chunk_exclusions[mark:]
            del self._pending_traces[tmark:]
            raise last_error
        if same_pid:
            pid=parts[0].paragraphs[0].pid
            bodies=[_TAG.sub('',x).strip() for x in results]
            joiner='' if self.profile.source_language in {'ja','zh'} else ' '
            combined=f'<P{pid:06d}>\n'+joiner.join(bodies)
        else:
            combined='\n\n'.join(x.strip() for x in results)
        return combined,key_id,total_retry

    def _paragraph_groups(self, chunk, cap: int) -> list:
        """Consecutive, evenly sized groups of at most `cap` paragraphs."""
        paras=list(chunk.paragraphs); n=len(paras)
        groups=-(-n//cap)
        # Sizes differ by at most one (85 at 24 -> 22+21+21+21, not 22+22+22+19).
        base,extra=divmod(n,groups)
        lang=self.profile.source_language
        out=[]; i=0
        for g in range(groups):
            part=paras[i:i+base+(1 if g<extra else 0)]; i+=len(part)
            out.append(Chunk(chunk.index,part,sum(_estimate_tokens(p.text,lang) for p in part),sum(len(p.text) for p in part)))
        return out

    def _salvage_missing_paragraph(self, orch, chunk, prev: str, depth: int, error):
        """A local answer that dropped exactly one paragraph (often merged into the one
        before it) keeps every other paragraph. Only the missing paragraph and its
        neighbour are asked again, each as its own request so they cannot be merged.
        Returns None when this does not apply; a failure here falls back to the normal
        recovery of the whole chunk."""
        salvage=getattr(error,'salvage',None)
        if not salvage or getattr(orch,'provider_id','')!='local':
            return None
        text,missing=salvage
        order=[p.pid for p in chunk.paragraphs]
        if missing not in order:
            return None
        i=order.index(missing)
        neighbour=order[i-1] if i>0 else order[i+1]   # merged text sits under the paragraph before it
        kept=parse_tagged_translation(text)
        kept.pop(neighbour,None)
        lang=self.profile.source_language
        redo=[]
        for pid in sorted({neighbour,missing}, key=order.index):
            para=chunk.paragraphs[order.index(pid)]
            redo.append(Chunk(chunk.index,[para],_estimate_tokens(para.text,lang),len(para.text)))
        self._announce('local', f'문단 1개 누락 · 나머지 {len(kept)}문단은 유지하고 {len(redo)}문단만 한 문단씩 다시 요청')
        mark=len(self._chunk_exclusions); tmark=len(self._pending_traces)
        try:
            part_text,key_id,retries=self._translate_parts(orch,redo,prev,depth)
        except ProviderError:
            del self._chunk_exclusions[mark:]; del self._pending_traces[tmark:]
            return None
        kept.update(parse_tagged_translation(part_text))
        if any(pid not in kept for pid in order):
            return None
        rebuilt='\n\n'.join(f'<P{pid:06d}>\n{kept[pid]}' for pid in order)
        return rebuilt,key_id,retries

    _FINE_RETRY_KINDS = frozenset({'POLICY','SAFETY','REFUSAL','FORMAT'})

    @classmethod
    def _fine_retry_reason(cls, error_type) -> str:
        """'content' / 'format' when an earlier run of this chunk failed for that reason, else ''."""
        kinds={k.strip() for k in str(error_type or '').split('/') if k.strip()} & cls._FINE_RETRY_KINDS
        if not kinds: return ''
        return 'format' if kinds=={'FORMAT'} else 'content'

    def _translate_recover(self, orch, chunk, prev: str, depth: int = 0):
        # Pathological single paragraphs can exceed the configured maximum all by
        # themselves. Split them before any HTTP call so an avoidable 400/413 does
        # not trip the fatal configuration circuit breaker.
        if chunk.estimated_tokens > self.max_chunk_tokens and depth < 4:
            parts=split_chunk_for_retry(chunk,self.profile.source_language)
            if len(parts)>1:
                if depth == 0:
                    self.issue.emit(f'{self._chunk_label} · 긴 청크 {len(parts)}부분 분할 · 원문 변경 없이 번역')
                return self._translate_parts(orch,parts,prev,depth)
        # Retry of a chunk that already went down the whole ladder last time for a
        # content/format reason: the same whole-chunk request would very likely fail
        # the same way. Start at the fine end instead: no earlier scene as context,
        # the stricter recovery instructions, and paragraph-sized pieces. The source
        # text itself is never altered.
        fine = depth == 0 and getattr(self,'_retry_pass','') in ('content','format')
        if fine:
            prev=''
            if len(chunk.paragraphs) > 1:
                parts=split_chunk_for_retry(chunk,self.profile.source_language)
                if len(parts) > 1:
                    self.issue.emit(f'{self._chunk_label} · 이전 실패 문단 {len(parts)}부분 분할 재시도 · 앞 문맥 제외')
                    return self._translate_parts(orch,parts,'',depth)
        # A local model copies every paragraph ID of a request exactly; with short-line
        # novels one chunk holds 50+ IDs and the model drops or merges some. Send it in
        # consecutive groups of at most N paragraphs from the start instead of finding
        # the limit by failing. Chunk boundaries (and so resume/memory) are unchanged, and the
        # groups are ordinary requests (same depth), not recovery retries.
        cap=self._local_cap()
        if getattr(orch,'provider_id','')=='local' and cap and len(chunk.paragraphs) > cap and depth < 4:
            parts=self._paragraph_groups(chunk, cap)
            self._announce('local', f'문단 {len(chunk.paragraphs)}개를 {len(parts)}묶음(묶음당 최대 {cap}문단)으로 나눠 요청')
            self.__dict__.setdefault('_chunk_local_plans',[]).append((len(chunk.paragraphs),cap,len(parts)))
            return self._translate_parts(orch,parts,prev,depth-1)   # same depth: not a recovery request
        try:
            return self._call_orch(orch, chunk, prev, depth > 0 or fine, self._retry_pass if fine else 'format')
        except ProviderError as first:
            salvaged=self._salvage_missing_paragraph(orch, chunk, prev, depth, first)
            if salvaged is not None:
                return salvaged
            # An explicit provider content refusal is definitive for this request.
            # Do not pay for reframe/split calls to the SAME provider: the caller
            # can move the intact chunk to the next configured engine instead.
            # FORMAT errors (including missing paragraph IDs) retain recovery.
            direct_backup = (self.allow_provider_fallback
                             and self._fallback_allowed(first, self.allow_policy_fallback)
                             and any(fb is not orch and name not in self._down
                                     and name not in self._benched
                                     for name,fb in self._fallback_chain))
            if first.kind in self._CONTENT_KINDS and direct_backup:
                # One exception: an input filter judges the whole prompt, so a heated
                # previous scene in the context can block an ordinary chunk. When there
                # was such context, one request without it comes first (one request, the
                # cheapest step); only a block that remains moves the chunk to the backup.
                if self.allow_reframe and depth == 0 and not fine and prev.strip():
                    self.issue.emit(f'{self._chunk_label} · {self._label(getattr(orch,"provider_id",""))} {self._kind_ko(first)} · 앞 문맥 없이 1회 재시도')
                    self.recovery_metrics['reframe_attempts']+=1
                    try:
                        result=self._call_orch(orch, chunk, '', True, 'content')
                        self.recovery_metrics['reframe_successes']+=1
                        return result
                    except ProviderError as second:
                        if second.kind not in self._CONTENT_KINDS:
                            raise
                        first = second
                self.issue.emit(f'{self._chunk_label} · {self._label(getattr(orch,"provider_id",""))} '
                                f'{self._kind_ko(first)} · 동일 엔진 재시도 생략 · 다음 엔진으로 전환')
                raise first
            content_failure = first.kind in self._CONTENT_KINDS
            # Provider input filters judge the whole prompt, including the previous
            # Korean context. A heated earlier scene can therefore block an innocent
            # next chunk. Retry once with the context removed and clearer translation
            # framing; the source text itself is never altered.
            if self.allow_reframe and depth == 0 and content_failure and not fine:
                self.issue.emit(f'{self._chunk_label} · {self._label(getattr(orch,"provider_id",""))} {self._kind_ko(first)} · 앞 문맥 없이 1회 재시도')
                self.recovery_metrics['reframe_attempts']+=1
                try:
                    result=self._call_orch(orch, chunk, '', True, 'content')
                    self.recovery_metrics['reframe_successes']+=1
                    return result
                except ProviderError as second:
                    first = second
            if first.kind not in (self._CONTENT_KINDS | {ErrorKind.FORMAT}) or depth >= 3 or not self.allow_split_recovery:
                raise first
            # Core policy blocks are isolated only down to an ordinary paragraph-sized
            # window. A huge "paragraph" (a chapter with no line breaks) may be narrowed
            # to that size, but never cut into single sentences: each request keeps
            # enough surrounding context for the provider to judge it as written.
            if first.kind == ErrorKind.POLICY and len(chunk.paragraphs) <= 1 and \
                    sum(len(p.text) for p in chunk.paragraphs) <= 2*self._policy_floor_chars():
                raise first
            parts = split_chunk_for_retry(chunk, self.profile.source_language)
            if (getattr(orch,'provider_id','')=='local' and len(chunk.paragraphs) > LOCAL_SAFE_PARAGRAPHS
                    and any(len(pt.paragraphs) > LOCAL_SAFE_PARAGRAPHS for pt in parts)):
                # Recovery requests are not checked for a one-line shift, which is safe only
                # while each piece holds 12 paragraphs or fewer. Halves of a 25~30 paragraph
                # request (v2.7.5 cap) would hold 13~15, so the retry goes in pieces of at
                # most 12 instead. Requests of 24 or fewer split exactly as before.
                parts = self._paragraph_groups(chunk, LOCAL_SAFE_PARAGRAPHS)
            if len(parts) <= 1 or (len(parts) == 1 and parts[0].source_text == chunk.source_text):
                raise first
            if depth == 0:
                what=self._kind_ko(first)
                msg=str(getattr(first,'message','') or '')
                if msg.startswith('문단 밀림 의심'):
                    # Say what was found (v2.7.52): "응답 이상" alone hid a shifted answer.
                    what=' · '.join(msg.split(' · ')[:2])
                self.issue.emit(f'{self._chunk_label} · {self._label(getattr(orch,"provider_id",""))} {what} · {len(parts)}부분 분할 재시도 (문단별 복구)')
            self.recovery_metrics['split_attempts']+=1
            result=self._translate_parts(orch,parts,'' if content_failure else prev,depth)
            self.recovery_metrics['split_successes']+=1
            return result

    @staticmethod
    def _fallback_allowed(error: ProviderError, policy_ok: bool = False) -> bool:
        if error.kind == ErrorKind.POLICY:
            # Confirmed policy blocks can move intact to an explicitly enabled backup.
            # policy_ok is the user's fallback_on_policy option, not a size check.
            return bool(policy_ok)
        if error.kind == ErrorKind.FATAL:
            # A generic provider/project 403 can make Gemini unavailable, while a
            # bad model/request 400 should be corrected instead of silently hidden.
            return error.status_code == 403
        return error.kind in {ErrorKind.AUTH, ErrorKind.KEY_BLOCKED, ErrorKind.QUOTA, ErrorKind.RATE_LIMIT,
                              ErrorKind.TRANSIENT, ErrorKind.FORMAT, ErrorKind.SAFETY, ErrorKind.REFUSAL}

    _INFRA_KINDS = frozenset({ErrorKind.AUTH, ErrorKind.KEY_BLOCKED, ErrorKind.QUOTA, ErrorKind.TRANSIENT})

    ENGINE_LABELS = {'gemini':'Gemini','openai':'OpenAI','local':'로컬 LLM'}

    def engine_order(self) -> list[str]:
        """User-chosen engine order; the first one is the main translator.

        Older settings (no explicit order) keep their meaning: Gemini first, then the
        enabled backups in the chosen backup order.
        """
        raw=self._engine_order_setting
        if raw:
            out=[]
            for name in raw:
                if name in self.ENGINE_LABELS and name not in out: out.append(name)
            if out: return out
        backups=['openai','local'] if str(self.local_settings.get('order') or 'local_first')=='openai_first' else ['local','openai']
        return ['gemini']+[b for b in backups if (self.openai_settings if b=='openai' else self.local_settings).get('enabled')]

    def _engines(self, orchs: dict) -> list[tuple[str,object]]:
        return [(n,orchs[n]) for n in self.engine_order() if orchs.get(n) is not None]

    def _ready_now(self, orch) -> bool:
        now=orch.clock_fn()
        return any(orch._effective_ready_at(k) <= now for k in orch._enabled())

    def _mark_down(self, name: str, error: ProviderError, next_name: str | None):
        if name in self._down:
            return
        self._down[name]=0
        every=f' · {self.gemini_probe_every}청크마다 복구 여부를 다시 확인합니다' if self.gemini_probe_every else ''
        target=f'{self.ENGINE_LABELS.get(next_name,next_name)}로 계속합니다' if next_name else '다른 엔진이 없습니다'
        self.issue.emit(f'⚠ {self.ENGINE_LABELS.get(name,name)} 사용 불가 ({self._kind_ko(error)}: {error.message[:100]}) → 이 파일의 남은 청크는 {target}{every}')

    def _translate_with_engines(self, engines, chunk, prev: str):
        """Translate one chunk with the ordered engines.

        engines[0] is the main translator. Later engines receive (a) isolated parts
        the earlier engine could not translate for content reasons and (b) whole
        chunks when an earlier engine is unavailable (quota, keys, outage). An
        unavailable engine is re-tried every N chunks and resumes when healthy.
        """
        if not engines:
            raise ProviderError(ErrorKind.AUTH,'사용 가능한 번역 엔진이 없습니다. API 설정에서 엔진과 키를 확인하세요.')
        for name in list(self._benched):
            self._benched[name]-=1
            if self._benched[name]<=0: del self._benched[name]
        # Probe engines that went down, earliest first, every N chunks.
        for name in list(self._down):
            self._down[name]+=1
        active=[(n,o) for n,o in engines if n not in self._down]
        first_active=engines.index(active[0]) if active else len(engines)
        for rank,(name,orch) in enumerate(engines):
            if rank > first_active and name in self._down and self.gemini_probe_every and self._down[name] >= self.gemini_probe_every:
                # A backup that was unavailable is simply allowed again after N chunks;
                # it is never handed a whole chunk while a higher engine is healthy.
                del self._down[name]
        for rank,(name,orch) in enumerate(engines):
            if rank > first_active:
                break
            if name not in self._down or not self.gemini_probe_every:
                continue
            if self._down[name] % self.gemini_probe_every == 0 and self._ready_now(orch):
                rest=[(n,o) for n,o in active if n!=name]
                self._fallback_chain=rest if self.allow_provider_fallback else []
                self._announce(name, '복구 확인 요청 중')
                try:
                    text,key_id,retries=self._translate_recover(orch,chunk,prev)
                    del self._down[name]
                    self.issue.emit(f'↩ {self.ENGINE_LABELS.get(name,name)} 복귀 · 정상 응답 확인, 다시 이 엔진으로 번역합니다')
                    return text,key_id,retries,name,self._model_for(name),(1 if (self._chunk_fallback_used or name!=engines[0][0]) else 0)
                except ProviderError:
                    self._chunk_exclusions=[]; self._chunk_requests=0; self._chunk_loops=0
            break   # probe only the highest-priority down engine
        if not active:
            # Everything is marked down: try again in order rather than giving up.
            self._down.clear(); active=list(engines)
        primary_index=engines.index(active[0])
        last=None; trail=[]
        for pos,(name,orch) in enumerate(active):
            later=[(n,o) for n,o in active[pos+1:]]
            self._fallback_chain=later if self.allow_provider_fallback else []
            if pos>0:
                # A failed earlier attempt may have recorded exclusions; start clean.
                self._chunk_exclusions=[]
                self._announce(name, f'청크 전체 보조 번역 중 (앞 엔진: {trail[-1] if trail else "사용 불가"})')
            try:
                text,key_id,retries=self._translate_recover(orch,chunk,prev)
                is_backup = pos>0 or primary_index>0 or self._chunk_fallback_used
                if pos>0:
                    trail.append(f'{self._label(name)} 성공')
                    self.issue.emit(f'{self._chunk_label} · 청크 전체 · '+' → '.join(trail)+' ✓')
                return text,key_id,retries,name,self._model_for(name),(1 if is_backup else 0)
            except ProviderError as e:
                setattr(e,'provider_id',name)
                trail.append(f'{self._label(name)} {self._kind_ko(e)}'); setattr(e,'trail',list(trail))
                if last is not None:
                    setattr(e,'primary_kind',getattr(last,'primary_kind',last.kind))
                    setattr(e,'primary_status_code',getattr(last,'primary_status_code',last.status_code))
                infra = e.kind in self._INFRA_KINDS or (e.kind==ErrorKind.FATAL and e.status_code==403)
                if name=='local' and e.kind in {ErrorKind.TRANSIENT, ErrorKind.FATAL}:
                    # Local server off / wrong model name: report and move on.
                    self.issue.emit(f'로컬 LLM 사용 불가 · {e.message[:200]}')
                    infra=True
                nxt=later[0][0] if later else None
                if infra:
                    if nxt is None or not self.allow_provider_fallback:
                        # A content-blocked main engine may still translate the
                        # unaffected paragraphs. If the backup is out of quota,
                        # restore the former isolated recovery instead of losing
                        # the whole chapter as FAILED.
                        if (pos > 0 and last is not None
                                and last.kind in self._CONTENT_KINDS
                                and active[0][0] != name):
                            primary_name,primary_orch=active[0]
                            previous_chain=self._fallback_chain
                            try:
                                self._fallback_chain=[]
                                self._chunk_exclusions=[]
                                self.issue.emit(f'{self._chunk_label} · 보조 엔진 {self._label(name)} 사용 불가 '
                                                f'({self._kind_ko(e)}) · 기존 엔진에서 문단별 복구 시도')
                                text,key_id,retries=self._translate_recover(primary_orch,chunk,prev)
                                return text,key_id,retries,primary_name,self._model_for(primary_name),1
                            finally:
                                self._fallback_chain=previous_chain
                        raise (last if (last is not None and name=='local') else e)
                    self._mark_down(name,e,nxt)
                    last=last or e
                    continue
                # Content-type failure of this engine for this chunk.
                if last is None: last=e
                if nxt is None or not self.allow_provider_fallback or \
                        not self._fallback_allowed(e, self.allow_policy_fallback):
                    raise e
                continue
        if last is not None:
            setattr(last,'trail',list(trail))
            raise last
        raise ProviderError(ErrorKind.AUTH,'사용 가능한 번역 엔진이 없습니다.')

    @staticmethod
    def _punct_settings():
        """(문장부호 정리 on/off, 따옴표 style) as the result file uses them, read when used so a
        change made during a run applies from then on."""
        try:
            cfg=load_json(CONFIG_DIR/'app.json'); return bool(cfg.get('korean_punctuation',True)), str(cfg.get('quote_style') or 'straight')
        except Exception:
            return True, 'straight'

    def _live_lines(self, paragraphs, parsed) -> str:
        """One chunk's Korean for the live 번역 결과 (진행 중) view, made exactly like the result
        file's paragraphs (rendering.render_snapshot): line breaks, then 문장부호 · 따옴표 정리,
        then the source's invisible marks. Only what is shown changes, not what is stored (v2.6.6)."""
        punct,quotes=self._punct_settings()
        out=[]
        front=self._front_labels()
        narrator_sister=narrator_sister_enabled(self)
        for p in paragraphs:
            if p.pid not in parsed: continue
            body=html_line_breaks(tidy_saved(parsed[p.pid],p.pid,p.text).strip())
            if narrator_sister and p.pid not in front:
                body=correct_narrator_sister(p.text,body,True)
            if punct: body=korean_punctuation(body,quotes)
            body=restore_marks(p.text,body)
            if p.pid in front:
                from ..front_matter import apply as front_apply
                body=front_apply(front[p.pid],p.text,body)
            # v2.7.9.6: keep the source's own gap after each paragraph (one line break, or a
            # blank line) like the saved file, instead of one line break for everything.
            # v2.7.9.8: up to two blank lines (between chapters), as in the saved file.
            sep=self._chapter_gaps().get(p.pid,p.separator_after)   # v2.7.9.9: as the saved file
            gap='\n'*max(1,min(3,(sep or '').count('\n'))) if sep else '\n'
            out.append(body+gap)
        return ''.join(out)

    def _chapter_gaps(self) -> dict:
        """Gaps around chapter headings, the same as the saved file (v2.7.9.9), worked out once."""
        if getattr(self,'_gaps',None) is None:
            try:
                from ..front_matter import chapter_gaps
                paras=list(self.all_paragraphs) if getattr(self,'all_paragraphs',None) is not None else [p for c in self.chunks for p in c.paragraphs]
                self._gaps=chapter_gaps(paras,self._front_labels())
            except Exception:
                self._gaps={}
        return self._gaps

    def _front_labels(self) -> dict:
        """The book's title / author lines shown with their original (v2.7.4): novels only,
        worked out once per job from the whole book's paragraphs."""
        if getattr(self,'_front',None) is None:
            self._front={}
            if getattr(self,'content_kind','novel')=='novel':
                try:
                    from ..front_matter import front_labels
                    paras=list(self.all_paragraphs) if getattr(self,'all_paragraphs',None) is not None else [p for c in self.chunks for p in c.paragraphs]
                    self._front=front_labels(paras)
                except Exception:
                    self._front={}
        return self._front

    def source_info(self) -> str:
        """원문 정보 under the 간략 요약 (file size · characters · words · paragraphs), kept once."""
        if getattr(self,'_source_info',None) is None:
            try:
                from ..book_overview import source_info
                size=len(self.source_bytes or b'')
                try:
                    if self.source_path and Path(self.source_path).is_file(): size=Path(self.source_path).stat().st_size
                except Exception: pass
                self._source_info=source_info(size,[getattr(p,'text','') for p in (self.all_paragraphs or [])])
            except Exception:
                self._source_info=''
        return self._source_info

    # (retry rounds already started, what was left before this round, most rounds) — set by the
    # window before the job starts; None when no automatic retry can follow (v2.7.9.9).
    retry_state = None

    def _retry_follows(self, remaining: int) -> bool:
        """True when the window will start another automatic retry round after this job,
        by its own rule: something left, rounds remaining, and fewer left than last time."""
        st=self.retry_state
        if not st or not remaining: return False
        rounds,prev,most=st
        return rounds<most and (prev is None or remaining<prev)

    def _make_digest(self) -> bool:
        """간략 요약 요약집 (v2.7.9.7): one request to the 용어·말투 분석 engine after the whole book is
        translated, for the result file only. True when a summary is ready to be written.
        Never stops or pauses the job: a failure, a time-out or a stop keeps the result that
        is already saved with the 작품 개요."""
        self._digest_note=''
        if getattr(self,'content_kind','novel')!='novel' or not self.book_overview:
            return False          # a document, or 작품 개요 off / not made: no boxes at all
        if not self.digest_engines:
            self._digest_note='간략 요약: 건너뜀 (한 작품의 연속 파일이거나 분석 엔진이 없음)'
            self.issue.emit('간략 요약 건너뜀 · 한 작품의 연속 파일이거나 분석 엔진이 없음 · 결과 맨 위에는 [작품 소개]만')
            return False
        try:
            import hashlib, time as _time
            from .. import book_digest as bd
            lang=str(getattr(self.profile,'source_language','') or '')
            store=bd.DigestStore(DATA_DIR)
            key=hashlib.sha256(self.source_bytes or b'').hexdigest() if self.source_bytes else ''
            if not key:
                return False
            saved=store.get(key)
            if saved:
                self._digest_text=saved
                self._digest_note=f'간략 요약: 추출 완료 (이 원문으로 만들어 둔 줄거리 {len(saved):,}자 사용)'
                self.issue.emit(f'간략 요약 · 이 원문으로 만들어 둔 줄거리 사용 ({len(saved):,}자) · 새로 요청하지 않음')
                return True
            text='\n'.join(str(getattr(p,'text','') or '') for p in (self.all_paragraphs or []))
            plan=bd.plan(text,lang)
            if plan is None:
                # short book or another language: [작품 소개] alone
                size=sum(len(str(getattr(p,'text','') or '').strip()) for p in (self.all_paragraphs or []))
                lang_name={'zh':'중국어','ja':'일본어','en':'영어'}.get(lang,lang)
                why=(f'원문이 {lang_name} 기준 {bd.MIN_CHARS.get(lang,0):,}자보다 짧음 ({size:,}자 · 단편)' if lang in bd.SAMPLE_CHARS
                     else '중국어·일본어·영어 원문에서만 만듦')
                self._digest_note=f'간략 요약: 건너뜀 ({why})'
                self.issue.emit(f'간략 요약 건너뜀 · {why} · 결과 맨 위에는 [작품 소개]만')
                return False
            total=len(self.chunks) or 1
            self.progress.emit(total,total,'간략 요약(줄거리) 만드는 중… (번역은 끝남 · 결과 맨 위에만 넣음)')
            self.api_state.emit('간략 요약 만드는 중 (번역은 끝남)')
            self.issue.emit('간략 요약(줄거리) 만드는 중 · 번역은 모두 끝남 · 결말 직전까지 읽어 결과 파일 [간략 요약] 칸에 넣음'
                            +(f' · 결말 시작으로 본 장: {plan["cut_title"][:30]}' if plan.get('cut_title') else ' · 결말 표시 장이 없어 마지막 5%는 읽지 않음')
                            +' · 엔진 '+', '.join(str(e[0]) for e in self.digest_engines))
            from ..providers.base import TranslationRequest
            from .main_window import _make_provider, _call_until_cancelled
            from ..providers.local_llm import LocalLLMProvider
            deadline=_time.monotonic()+bd.TIME_LIMIT
            cancelled=lambda: bool(self._stop) or _time.monotonic()>deadline
            names=dict(list((self.terms or {}).items())[:60])
            why=''
            for provider_id,secret,model,endpoint,opts in self.digest_engines:
                if cancelled():
                    why='중지' if self._stop else '시간 초과'; break
                try:
                    provider=_make_provider(provider_id,endpoint,opts)
                    num_ctx=int(getattr(provider,'num_ctx',0) or 0) if provider_id=='local' else 0
                    from ..book_overview import split as _split_overview
                    system,user=bd.fit_samples(plan,names,lang,LocalLLMProvider.estimate_tokens,num_ctx,_split_overview(self.book_overview)[0])
                    resp=_call_until_cancelled(provider,TranslationRequest(model,system,user,timeout=120,purpose='analysis',
                                               cancel=cancelled,max_output=bd.ANSWER_TOKENS,partial_ok=True),secret,cancelled)
                    body=bd.parse_answer(resp.text)
                except Exception as e:
                    why=('중지' if self._stop else '시간 초과') if cancelled() else (getattr(getattr(e,'kind',None),'value','') or type(e).__name__)
                    continue
                if body:
                    store.put(key,body)
                    self._digest_text=body
                    self._digest_note=f'간략 요약: 추출 완료 (줄거리 {len(body):,}자)'
                    self.issue.emit(f'간략 요약 완료 · 줄거리 {len(body):,}자 · 결과 파일 [작품 소개] 아래 [간략 요약] 칸에 넣음 (번역 내용은 그대로)')
                    return True
                why='쓸 수 있는 답 없음'
            self._digest_note=f'간략 요약: 만들지 못함 ({why or "엔진 없음"}) · 결과 맨 위에는 [작품 소개]만'
            self.issue.emit(f'간략 요약을 만들지 못함 · {why or "엔진 없음"} · 결과 맨 위에는 [작품 소개]만 (번역 내용은 그대로)')
        except Exception as e:
            self._digest_note=f'간략 요약: 만들지 못함 ({type(e).__name__}) · 결과 맨 위에는 [작품 소개]만'
            self.issue.emit(f'간략 요약을 만들지 못함 · {type(e).__name__} · 결과 맨 위에는 [작품 소개]만'[:200])
        return False

    def _make_tags(self) -> bool:
        """태그 (v2.9.0.2): one short request after the whole book is translated, for the first line
        of [작품 소개] only. Same rules as the 간략 요약: never part of a translation request,
        never stops the job; without an answer the result simply has no tag line."""
        if getattr(self,'content_kind','novel')!='novel' or not self.book_overview or not self.digest_engines:
            return False
        def note(text):
            self._digest_note=(self._digest_note+'\n' if self._digest_note else '')+text
        try:
            import hashlib, time as _time
            from .. import book_digest as bd
            lang=str(getattr(self.profile,'source_language','') or '')
            key=hashlib.sha256(self.source_bytes).hexdigest() if self.source_bytes else ''
            if not key or lang not in bd.SAMPLE_CHARS:
                return False
            store=bd.TagStore(DATA_DIR)
            saved=bd.parse_tags(store.get(key))
            if saved:
                self._tags_text=bd.tag_line(saved)
                note(f'태그: {self._tags_text}')
                self.issue.emit(f'태그 · 이 원문으로 만들어 둔 태그 사용 · {self._tags_text}')
                return True
            total=len(self.chunks) or 1
            self.progress.emit(total,total,'태그 고르는 중… (번역은 끝남 · 결과 맨 위에만 넣음)')
            self.api_state.emit('태그 고르는 중 (번역은 끝남)')
            plan=bd.tag_plan('\n'.join(str(getattr(p,'text','') or '') for p in (self.all_paragraphs or [])),lang)
            from ..providers.base import TranslationRequest
            from .main_window import _make_provider, _call_until_cancelled
            from ..providers.local_llm import LocalLLMProvider
            from ..book_overview import split as _split_overview
            deadline=_time.monotonic()+bd.TAG_TIME_LIMIT
            cancelled=lambda: bool(self._stop) or _time.monotonic()>deadline
            why=''
            for provider_id,secret,model,endpoint,opts in self.digest_engines:
                if cancelled():
                    why='중지' if self._stop else '시간 초과'; break
                try:
                    provider=_make_provider(provider_id,endpoint,opts)
                    num_ctx=int(getattr(provider,'num_ctx',0) or 0) if provider_id=='local' else 0
                    system,user=bd.fit_tags(plan,_split_overview(self.book_overview)[0],self._digest_text,LocalLLMProvider.estimate_tokens,num_ctx)
                    resp=_call_until_cancelled(provider,TranslationRequest(model,system,user,timeout=60,purpose='analysis',
                                               cancel=cancelled,max_output=bd.TAG_ANSWER_TOKENS,partial_ok=True),secret,cancelled)
                    tags=bd.parse_tags(resp.text)
                except Exception as e:
                    why=('중지' if self._stop else '시간 초과') if cancelled() else (getattr(getattr(e,'kind',None),'value','') or type(e).__name__)
                    continue
                if tags:
                    self._tags_text=bd.tag_line(tags)
                    store.put(key,self._tags_text)
                    note(f'태그: {self._tags_text}')
                    self.issue.emit(f'태그 완료 · {self._tags_text} · 결과 파일 [작품 소개] 첫 줄에 넣음 (번역 내용은 그대로)')
                    return True
                why='쓸 수 있는 답 없음'
            self.issue.emit(f'태그를 만들지 못함 · {why or "엔진 없음"} · 결과에는 태그 줄 없음 (번역 내용은 그대로)')
        except Exception as e:
            self.issue.emit(f'태그를 만들지 못함 · {type(e).__name__} · 결과에는 태그 줄 없음'[:200])
        return False

    def _result_line_suffix(self, pids):
        positions=getattr(self,'_result_lines',{})
        spans=[positions[p] for p in pids if p in positions]
        if not spans: return ''
        start=min(a for a,b in spans); end=max(b for a,b in spans)
        return f'\t결과 TXT {start:,}줄' if start==end else f'\t결과 TXT {start:,}~{end:,}줄'

    def _chunk_line_suffix(self, index):
        chunk=next((c for c in self.chunks if c.index==index),None)
        return self._result_line_suffix([p.pid for p in chunk.paragraphs]) if chunk else ''

    def _write_snapshot(self, db, project_id: int):
        rows=db.all_chunks(project_id)
        preferred_dir=self.output_dir or self.source_path.parent
        punct,quotes=self._punct_settings()
        positions={}
        out,failed,report,output_dir=render_snapshot(self.chunks,rows,self.source_path,preferred_dir,DATA_DIR/'exports',self.all_paragraphs,korean_punct=punct,quote_style=quotes,front=self._front_labels(),summary=self.book_overview if getattr(self,'content_kind','novel')=='novel' else '',source_info=self.source_info(),job_db=db,job_id=project_id,digest=self._digest_text if getattr(self,'content_kind','novel')=='novel' else '',tags=self._tags_text if getattr(self,'content_kind','novel')=='novel' else '',line_map=positions,narrator_sister=narrator_sister_enabled(self))
        self._result_lines=positions
        if report and failed:
            by_index={c.index:c for c in self.chunks}
            details=[]; unreached=[]
            from ..rendering import not_started
            for row in failed:
                index=int(row['chunk_index']); chunk=by_index.get(index)
                if chunk is None: continue
                if not_started(row):
                    unreached.extend(p.pid for p in chunk.paragraphs)
                    continue
                kept=Database.kept_pid_set(row) if row['status']=='PARTIAL' else set()
                if kept:
                    for p in chunk.paragraphs:
                        if p.pid in kept:
                            details.append(f'청크 {index+1}\tP{p.pid:06d}\t원문 유지'+self._result_line_suffix([p.pid]))
                else:
                    details.append(f'청크 {index+1}\t확인 구간 (청크 범위)'+self._result_line_suffix([p.pid for p in chunk.paragraphs]))
            if unreached:
                # Keep the existing single-line summary for a stopped job; adding a
                # second chunk row would make unreached work look like a failed attempt.
                suffix=self._result_line_suffix(unreached)
                if suffix:
                    report='\n'.join(line+suffix if line.startswith('아직 번역 전 ') else line
                                     for line in report.split('\n'))
            if details: report=report.rstrip('\n')+'\n'+ '\n'.join(details)+'\n'
        self.pending_report=report or ''   # shown in the window's 미완료 목록 tab
        from ..rendering import not_started
        unstarted=sum(1 for r in failed if not_started(r))
        self.pending_breakdown=(unstarted, len(failed)-unstarted)   # (not reached yet, failed/partial)
        return out,failed,report,output_dir,preferred_dir

    def _pause_with_snapshot(self, db, project_id: int, reason: str, user_requested: bool=False, kind: str='STOPPED'):
        # Why the job paused, for unattended auto-resume in the main window:
        # 'STOPPED' (user), 'RATE_LIMIT' / 'QUOTA' / 'TRANSIENT' (waiting helps),
        # 'FATAL' / 'AUTH' (settings problem; waiting does not help).
        self.pause_kind = 'STOPPED' if user_requested else kind
        out,failed,report,_,_=self._write_snapshot(db,project_id)
        self.result_ready.emit('stopped' if user_requested else 'paused',str(out),len(failed))
        extra=f'\n현재 부분 결과: {out}' + (f'\n{self.pending_text(len(failed))} · 자세한 목록은 미완료 목록 탭' if failed else '')
        summary=self.run_summary()
        if summary: extra += '\n'+summary
        self.paused.emit(reason+extra,user_requested)

    def pending_text(self, count: int) -> str:
        """'미완료 N청크', split into chunks not reached yet and chunks that were tried."""
        unstarted, tried = getattr(self, 'pending_breakdown', (0, count))
        if unstarted and tried:
            return f'미완료 {count:,}청크 (아직 번역 전 {unstarted:,} · 실패·부분 완료 {tried:,})'
        if unstarted:
            return f'미완료 {count:,}청크 (아직 번역 전)'
        return f'미완료 {count:,}청크'

    @staticmethod
    def _backup_results(db, project_id: int) -> int:
        """Names were just renamed in the saved translation: keep a dated copy of this job's
        result files before they are written again (only then, never on ordinary saves)."""
        import shutil
        made = 0
        try:
            stamp = time.strftime('%Y%m%d_%H%M%S')
            for path in db.owned_output_paths(project_id):
                backup = path.with_name(path.name+f'.before_{stamp}.bak')
                try:
                    if path.is_file() and not backup.exists():
                        shutil.copy2(path, backup); made += 1
                except OSError:
                    pass
        except Exception:
            pass      # a copy that cannot be made never stops the job
        return made

    def _carry_renamed_terms(self, db, sha: str, fingerprint: str, settings_key: str) -> None:
        """Only the Korean side of confirmed terms changed since this book was translated
        (좌경 → 쭤징): rename it in the stored translations and keep the book, instead of
        translating it all again. Any other change keeps the normal behaviour."""
        try:
            if db.find_project(str(self.source_path), self.profile.source_language, self.profile.id, sha, fingerprint):
                return
            row = db.latest_project_for_source(sha, self.profile.source_language, self.profile.id, source_path=self.source_path)
            if not row:
                return
            from ..name_rename import renames_between
            old_terms = db.project_terms(int(row['id']))
            renames = renames_between(old_terms, self.terms)
            if not renames:
                return
            current = self.terms
            try:
                self.terms = old_terms; old_fp = self._fingerprint()
            finally:
                self.terms = current
            if old_fp != row['job_fingerprint']:
                return            # other settings changed too: not a pure rename
            n = db.rename_in_translations(int(row['id']), renames)
            saved = self._backup_results(db, int(row['id'])) if n else 0
            db.rekey_project(int(row['id']), fingerprint, settings_key)
            pairs = ', '.join(f'{a}→{b}' for a, b in list(renames.items())[:6]) + (' …' if len(renames) > 6 else '')
            skipped = int(getattr(db, 'last_rename_skipped', 0) or 0)
            kept = f' · 다른 낱말의 일부로 보이는 {skipped:,}곳(예: 하늘색)은 그대로 둠' if skipped else ''
            self.issue.emit(f'확정 용어 이름 변경 · 다시 번역하지 않고 저장된 번역에 반영: {pairs} ({n:,}곳){kept}'+(' · 이전 결과 파일은 .bak으로 백업함' if saved else ''))
            self._rename_common_terms(old_terms)
        except Exception as e:
            self.issue.emit(f'이름 변경 반영 생략 · {type(e).__name__}: {e}')

    # Parts of the job identity, in the words the user knows (several parts share a label).
    IDENTITY_LABELS = (
        ('terms', '확정 용어집'), ('book_memory', '작품 메모'), ('language_options', '이름 표기·언어 옵션'),
        ('mode_id', '번역 모드(빠르게·균형·품질)'), ('context_chars', '번역 모드(빠르게·균형·품질)'),
        ('max_chunk_tokens', '번역 모드(빠르게·균형·품질)'),
        ('chunks', '원문 나누기(인코딩·번역 모드·원문 내용)'), ('chunk', '원문 나누기(인코딩·번역 모드·원문 내용)'),
        ('initial_context_sha256', '앞 파일에서 이어지는 문맥'), ('content_kind', '소설·문서 종류'),
        ('system', '프로그램의 번역 지침(새 버전)'), ('user_prompt_contract_sha256', '프로그램의 번역 지침(새 버전)'),
        ('prompt_version', '프로그램의 번역 지침(새 버전)'), ('lexical_guidance', '프로그램의 번역 지침(새 버전)'),
    )

    def identity_change(self, db, sha: str) -> dict | None:
        """Before a single-file start: an earlier job on this exact source holds saved
        translation, but the current settings make a different job (glossary, 작품 메모,
        mode, encoding, a new program version ...). Without asking, everything would be
        translated again from the first chunk. Returns what to tell the user, or None when
        nothing would be lost (normal resume, new book, or a pure rename of terms that the
        job applies to the saved translation by itself)."""
        lang = self.profile.source_language; prof = self.profile.id
        fingerprint = self._fingerprint()
        current = db.find_project(str(self.source_path), lang, prof, sha, fingerprint)
        if current is not None:
            return None
        row = db.best_project_for_source(sha, lang, prof, source_path=self.source_path)
        if row is None:
            return None
        done_now = 0
        old_terms = db.project_terms(int(row['id']))
        from ..name_rename import renames_between
        if current is None:
            renames = renames_between(old_terms, self.terms)
            if renames:
                held = self.terms
                try:
                    self.terms = old_terms; old_fp = self._fingerprint()
                finally:
                    self.terms = held
                if old_fp == row['job_fingerprint'] and row['id'] == (db.latest_project_for_source(sha, lang, prof, source_path=self.source_path) or {'id': None})['id']:
                    return None   # only the Korean side of terms changed: renamed in place, as before
        new_parts = self.identity_parts()
        try:
            old_parts = json.loads(row['identity_json'] or '{}') if 'identity_json' in row.keys() else {}
        except Exception:
            old_parts = {}
        labels: list[str] = []
        def add(label):
            if label not in labels: labels.append(label)
        if old_parts:
            for key, label in self.IDENTITY_LABELS:
                if key in old_parts and old_parts.get(key) != new_parts.get(key):
                    add(label)
            unknown = not labels
        else:
            held = self.terms
            try:
                self.terms = old_terms; only_terms = self._fingerprint() == row['job_fingerprint']
            finally:
                self.terms = held
            if old_terms != self.terms: add('확정 용어집')
            unknown = not only_terms
        added = [k for k in self.terms if k not in old_terms]
        removed = [k for k in old_terms if k not in self.terms]
        changed = [k for k in self.terms if k in old_terms and old_terms[k] != self.terms[k]]
        common = {k for k in self.terms if k in old_terms}
        renames = renames_between({k: old_terms[k] for k in common}, {k: self.terms[k] for k in common}) if changed else {}
        done_old = int(row['done'] or 0)
        _, total = db.progress_counts(int(row['id']))
        return {'project_id': int(row['id']), 'current_project_id': int(current['id']) if current is not None else None,
                'done': done_old, 'done_now': done_now, 'total': max(total, len(self.chunks)), 'labels': labels,
                'unknown_other': bool(unknown), 'added': added, 'removed': removed, 'changed': changed, 'renames': renames}

    def is_v2791_profile_upgrade(self, db, info: dict) -> bool:
        """Only the exact shipped v2.7.9.1 -> v2.7.9.2 profile change may
        auto-adopt an unbound folder job. All other settings and the source
        revision must match the latest job's full fingerprint."""
        if self.restart_existing or not info or info.get('unknown_other'):
            return False
        if set(info.get('labels') or []) != {'프로그램의 번역 지침(새 버전)'}:
            return False
        if any(info.get(k) for k in ('added', 'removed', 'changed', 'renames')):
            return False
        try:
            from dataclasses import asdict
            from ..profiles import LanguageProfile
            compat = load_json(CONFIG_DIR / 'profile_upgrade_v2791.json')
            def digest(value):
                raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
                return hashlib.sha256(raw).hexdigest()
            if digest(asdict(self.profile)) != compat['target_sha256'][self.profile.id]:
                return False
            old = LanguageProfile(**compat['legacy'][self.profile.id])
            payload = self._fingerprint_payload()
            payload['system'] = build_system_prompt(old, self.content_kind)
            payload['lexical_guidance'] = old.lexical_guidance
            sha = hashlib.sha256(self.source_bytes).hexdigest()
            row = db.latest_project_for_source(sha, self.profile.source_language, self.profile.id, source_path=self.source_path)
            return bool(row is not None and int(row['id']) == int(info['project_id'])
                        and row['job_fingerprint'] == digest(payload))
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return False

    def adopt_previous(self, db, info: dict) -> None:
        """Keep the earlier job's translation: it becomes this job (new settings apply to the
        chunks not translated yet). Name renderings that only changed on the Korean side are
        renamed in the saved translation, as a pure rename always was."""
        old_id = int(info['project_id'])
        latest = db.latest_project_for_source(hashlib.sha256(self.source_bytes).hexdigest(),
                                              self.profile.source_language, self.profile.id, source_path=self.source_path)
        if latest is None or int(latest['id']) != old_id:
            raise ValueError('selected job no longer belongs to this source revision')
        if info.get('renames'):
            if db.rename_in_translations(old_id, dict(info['renames'])):
                self._backup_results(db, old_id)
        db.rekey_project(old_id, self._fingerprint(), self._settings_key())

    def _rename_common_terms(self, old_terms: dict) -> None:
        """The shared glossary follows a rename the user made, where it still holds the old rendering."""
        if getattr(self.profile, 'lexical_extra', None) is None:
            return            # the shared glossary is switched off for this job
        try:
            from .. import common_terms
            lang = self.profile.source_language
            shared = common_terms.load(lang, DATA_DIR)
            changed = {src: self.terms[src] for src, old in old_terms.items()
                       if src in self.terms and shared.get(src) == old and self.terms[src] != old}
            if changed:
                shared.update(changed); common_terms.replace(lang, shared, DATA_DIR)
        except Exception:
            pass

    def _make_engines(self, keys, openai_keys, mode_retry, mode_timeout, rate_cfg, repair):
        """(Gemini, OpenAI, local LLM) engines of this job; None for an engine that is off
        or has no key/model. All three share the same stop/pause/repair/usage hooks."""
        shared = dict(cancel_check=lambda: self._stop, pause_fn=self._wait_if_paused,
                      repair_script=repair, content_kind=self.content_kind)
        cloud = dict(retries=mode_retry, timeout=mode_timeout,
                     target_rpm=float(rate_cfg.get('start_rpm', 12)), min_rpm=float(rate_cfg.get('min_rpm', 2)),
                     max_rpm=float(rate_cfg.get('max_rpm', 30)),
                     successes_before_step_up=int(rate_cfg.get('successes_before_step_up', 5)))
        orch = None
        if keys:
            orch = TranslationOrchestrator(GeminiProvider(), keys, self.model, thinking_level=self.thinking_level,
                wait_fn=lambda msg: self.api_state.emit(f'{self._chunk_label} · Gemini · {msg}'),
                event_fn=lambda msg: self._provider_event('Gemini', msg),
                usage_fn=lambda p, m, u, ok: self._on_usage(p, m, u, ok, getattr(orch, '_usage_key', None)), provider_id='gemini',
                key_selected_fn=lambda key: self.api_state.emit(f'{self._chunk_label} · Gemini · {self.model} · {self._key_tier_text(key)} · 프로젝트 {key.project_group or "default"} · 요청 중'),
                **cloud, **shared)
        openai_orch = None
        openai_model = str(self.openai_settings.get('model') or '').strip()
        if bool(self.openai_settings.get('enabled')) and openai_keys and openai_model:
            openai_orch = TranslationOrchestrator(OpenAIProvider(str(self.openai_settings.get('endpoint') or '').strip() or None),
                openai_keys, openai_model,
                wait_fn=lambda msg: self.api_state.emit(f'{self._chunk_label} · OpenAI · {msg}'),
                event_fn=lambda msg: self._provider_event('OpenAI', msg),
                usage_fn=self._on_usage, provider_id='openai', **cloud, **shared)
        local_orch = None
        local_model = str(self.local_settings.get('model') or '').strip()
        if bool(self.local_settings.get('enabled')) and local_model:
            local_timeout = int(self.local_settings.get('timeout_seconds') or 300)
            local_args, local_kw = local_provider_args(self.local_settings, timeout=local_timeout)
            local_orch = TranslationOrchestrator(
                LocalLLMProvider(*local_args, **local_kw, structured=self.local_structured, sampling=self.local_sampling),
                [KeyState('LOCAL', 'local', 'local', True)], local_model,
                retries=min(mode_retry, 1), timeout=local_timeout, target_rpm=600.0, min_rpm=60.0, max_rpm=600.0,
                event_fn=lambda msg: self._provider_event('Local', msg),
                usage_fn=self._on_usage, provider_id='local', **shared)
        return orch, openai_orch, local_orch

    def run(self):
        try:
            self.api_state.emit('번역 준비 중 · 저장된 번역 확인')
            db = Database(DATA_DIR/TRANSLATION_DB_NAME, recover_inflight=True)   # nothing is in flight at a start
            sha = hashlib.sha256(self.source_bytes).hexdigest()
            fingerprint = self._fingerprint()
            settings_key = self._settings_key()
            expected_uid = str(getattr(self,'expected_job_uid','') or '')
            if not self.restart_existing and expected_uid:
                row = db.latest_project_for_source(sha, self.profile.source_language, self.profile.id, source_path=self.source_path)
                if row is None or row['job_uid'] != expected_uid:
                    raise ValueError('이어 번역 작업 ID가 현재 원문과 일치하지 않습니다.')
            if not self.restart_existing:
                self._carry_renamed_terms(db, sha, fingerprint, settings_key)
            # Rechunking with identical translation settings is a continuation of the
            # latest job on this exact path and source revision, not another generation.
            # Never search an older generation or another path for reusable paragraphs.
            if not self.restart_existing and not expected_uid:
                candidate = db.latest_project_for_source(sha, self.profile.source_language, self.profile.id, source_path=self.source_path)
                if candidate is not None and candidate['settings_key'] == settings_key:
                    try:
                        previous = json.loads(candidate['identity_json'] or '{}')
                        current = self.identity_parts()
                        changed = {k for k in set(previous) | set(current) if previous.get(k) != current.get(k)}
                    except (ValueError, TypeError, AttributeError):
                        changed = {'unknown'}
                    if changed and changed <= {'chunks', 'chunk'}:
                        row = candidate
                        expected_uid = str(candidate['job_uid'])
            if not self.restart_existing and expected_uid:
                pid = int(row['id'])
                db.rekey_project(pid, fingerprint, settings_key)
                db.touch_project(pid, settings_key)
            else:
                pid = db.get_or_create_project(str(self.source_path), self.profile.source_language, self.profile.id, sha, fingerprint, settings_key, fresh=self.restart_existing)
            self.project_id = pid
            db.store_source_snapshot(pid, self.source_bytes)
            self.job_uid = str(db.project_by_id(pid)['job_uid'])
            self.job_bound.emit(self.job_uid, sha, str(self.source_path))
            db.replace_terms(pid, self.terms)
            try:
                db.set_identity(pid, json.dumps(self.identity_parts(), sort_keys=True))
            except Exception:
                pass
            # Paragraph memory: when chunk boundaries change (e.g. lines that used to be
            # kept as source are now translated), earlier translations are reused paragraph
            # by paragraph so only the new/untranslated lines are requested.
            para_rows = [] if self.restart_existing else db.translated_rows_for_project(pid)
            para_memory = self._paragraph_memory(para_rows)
            # One transaction for all chunks (a long book has thousands).
            db.upsert_chunks(pid, self.chunks)
            # Rows of an older chunk layout (a continued job whose chunking changed) go;
            # their paragraphs were read into the paragraph memory above.
            db.prune_chunks(pid, [c.index for c in self.chunks])
            if self.restart_existing and self.chunks:
                db.reset_chunks_from(pid,0)
            # Keep every successfully translated chunk, even if an earlier chunk failed.
            # The product goal is lossless forward progress: retry only incomplete chunks.
            # Context is rebuilt from the nearest completed translations as the loop advances.
            done_map = {int(r['chunk_index']): r['translation'] for r in db.completed_translations(pid)}
            # Results saved before the reasoning-leak check (</think>, "The user provided…")
            # are translated again instead of being kept.
            by_index = {c.index: c for c in self.chunks}
            leaked = {i: t for i, t in done_map.items() if i in by_index and has_meta_leak(by_index[i].source_text, t)}
            for i in leaked:
                done_map.pop(i, None)
            if leaked:
                self.issue.emit(f'모델의 생각·설명이 섞인 이전 번역 {len(leaked)}개 청크 · 해당 문단만 다시 번역합니다')
            # Paragraphs a model translated but left Chinese characters / kana in (the one
            # repair request did not fix them): a new run translates just those again.
            leftover_retry = {} if self.restart_existing else \
                {i: (t, bad) for i, t in done_map.items() if i in by_index and (bad := self._quality_pids(by_index[i], t))}
            for i in leftover_retry:
                done_map.pop(i, None)
            if leftover_retry:
                n = sum(len(b) for _, b in leftover_retry.values())
                self.issue.emit(f'이어 번역 · 정비가 필요한 문단 {n}개(청크 {len(leftover_retry)}개) · 문제 부분 우선 복구')
            bracket_retry = {} if self.restart_existing else \
                {i: (t, bad) for i, t in done_map.items() if i in by_index and (bad := self._bracket_pids(by_index[i], t))}
            for i, (t, bad) in bracket_retry.items():
                done_map.pop(i, None)
                old_t, old_bad = leftover_retry.get(i, (t, set()))
                leftover_retry[i] = (old_t, set(old_bad) | bad)
            if bracket_retry:
                n = sum(len(b) for _, b in bracket_retry.values())
                self.issue.emit(f'이어 번역 · <WHACK>·[System] 같은 영어 효과음이 그대로 남은 문단 {n}개(청크 {len(bracket_retry)}개)를 다시 번역합니다')
            # Saved chunks whose translations sit under the wrong source lines (a shift the
            # checks of the build that saved them let through, v2.7.52): the whole chunk is
            # translated again, and its paragraphs are not taken from the paragraph memory.
            shifted = {}
            self._shift_pending = set()
            if not self.restart_existing:
                try:
                    digests = db.shift_redone_digests(pid)
                except Exception:
                    digests = {}
                # A chunk is sent again for this at most once per job: one that still looks odd
                # after that (an unusual passage) is not translated again on every resume. Only a
                # chunk that still holds the translation made by that redo counts (v2.7.53 보완):
                # a run stopped before the chunk was reached leaves it to the next resume.
                # Never more than twice for one chunk, whatever changed its text since (no loop).
                redone = {i for i, t in done_map.items()
                          if self._shift_digest(t) in {d.split(':')[-1] for d in digests.get(i, ())}
                          or len(digests.get(i, ())) >= 2}
                shifted = self._shifted_chunks(by_index, done_map, set(leftover_retry) | redone)
            for i in shifted:
                done_map.pop(i, None)
            if shifted:
                self._shift_pending = set(shifted)
                bad_keys = {(int(p.pid), self._norm_para(escape_protocol_literals(p.text))) for i in shifted for p in by_index[i].paragraphs}
                para_memory = {k: v for k, v in para_memory.items() if k not in bad_keys}
                where = ', '.join(str(i + 1) for i in sorted(shifted)[:12]) + (' …' if len(shifted) > 12 else '')
                self.issue.emit(f'이어 번역 · 문단이 밀려 저장된 청크 {len(shifted)}개(청크 {where})를 처음부터 다시 번역합니다'
                                f' — 번역이 이웃 문단 자리에 들어가 있거나 문단이 빠지고 겹침')
            # Do not implicitly import whole chunks from other jobs. The selected job's
            # saved rows and its own paragraph memory are the only resume sources.
            records = [r for r in normalize_key_records(self.api_keys,'GEM') if r.enabled]
            keys = [KeyState(r.id, r.secret, r.project_group, True, tier=r.tier) for r in records]
            self._gemini_live_keys=keys
            openai_records=[r for r in normalize_key_records(self.openai_settings.get('keys',[]),'OAI') if r.enabled]
            openai_keys=[KeyState(r.id,r.secret,r.project_group,True) for r in openai_records]
            mode_retry = max(0,int(self._mode_cfg.get('max_retries', {'quality':4,'balanced':3,'speed':2}.get(self.mode_id,3))))
            mode_timeout = max(15,int(self._mode_cfg.get('timeout_seconds', {'quality':120,'balanced':90,'speed':75}.get(self.mode_id,90))))
            context_chars = self.context_chars
            try:
                app_cfg=load_json(CONFIG_DIR/'app.json'); rate_cfg=(app_cfg.get('rate_limiter') or {})
            except Exception:
                app_cfg={}; rate_cfg={}
            repair=bool(app_cfg.get('repair_leftover_script', True))
            self._repair_enabled=repair
            orch, openai_orch, local_orch = self._make_engines(keys, openai_keys, mode_retry, mode_timeout, rate_cfg, repair)
            for _o in (orch,openai_orch,local_orch):
                if _o is not None: _o.sentence_style=self.sentence_style
            engines=self._engines({'gemini':orch,'openai':openai_orch,'local':local_orch})
            self._perf_engines={name:engine for name,engine in (('gemini',orch),('openai',openai_orch),('local',local_orch)) if engine is not None}
            if not engines:
                raise ProviderError(ErrorKind.AUTH,'사용 가능한 번역 엔진이 없습니다. API 설정에서 엔진 순서와 키를 확인하세요.')
            if engines[0][0]!='gemini' or len(engines)>1:
                self.issue.emit('번역 엔진 순서 · '+' → '.join(self.ENGINE_LABELS.get(n,n) for n,_ in engines)+' (첫 번째가 주 엔진)')
            self.issue.emit('실제 번역 모델 · '+' / '.join(f'{self._label(n)}: {self._model_for(n)}' for n,_ in engines)+' · 현재 작업에 적용됨')
            disabled_emitted: set[str] = set()
            translations = dict(done_map)
            # Earlier PARTIAL chunks: only their untranslated paragraphs are sent again.
            partial_rows = [] if self.restart_existing else db.partial_translations(pid)
            partial_map = {int(r['chunk_index']): r['translation'] for r in partial_rows}
            kept_map = {int(r['chunk_index']): Database.kept_pid_set(r) for r in partial_rows}
            if not self.restart_existing:
                partial_map.update(leaked)   # only the paragraphs with chatter are sent again
                for i, (t, bad) in leftover_retry.items():
                    partial_map[i] = t; kept_map[i] = set(kept_map.get(i, set())) | bad
            if para_memory:
                self.issue.emit(f'이어 번역 · 이전에 번역한 문단 {len(para_memory):,}개를 문단 단위로 재사용합니다 (청크 구성이 바뀌어도 새 문단만 요청)')
            if partial_map:
                self.issue.emit(f'이어 번역 · 부분 완료 청크 {len(partial_map)}개는 원문으로 남은 문단만 다시 요청합니다 (이미 번역된 문단은 유지)')
            earlier_trouble = [] if self.restart_existing else \
                [r for r in db.pending_chunks(pid) if r['status'] in ('FAILED','PARTIAL')]
            prior_fail = {int(r['chunk_index']): self._fine_retry_reason(r['error_type']) for r in earlier_trouble}
            prior_fail = {i: k for i, k in prior_fail.items() if k}
            # Chunks an earlier run already had trouble with (failed, partial, or sent again for
            # leftover source text). A FORMAT failure there again is about that text, not the
            # server, so it must not count toward the consecutive-failure pause: on resume these
            # chunks come back to back, and three of them kept pausing the whole book before any
            # new chunk was reached.
            known_trouble = {int(r['chunk_index']) for r in earlier_trouble} | set(partial_map)
            if prior_fail:
                self.issue.emit(f'이어 번역 · 지난번 막힌 청크 {len(prior_fail)}개는 앞 문맥 없이, 문단 단위로 나눠 더 세밀하게 다시 요청합니다')
            prev = self.initial_context[-context_chars:] if self.initial_context else ''
            consecutive_infra_failures = 0
            total = len(self.chunks)
            # Remaining-time estimate (read by the window): only the chunks this run still has
            # to translate count, and only ordinary new chunks give the speed - saved chunks,
            # ones filled from translation memory and earlier trouble chunks would skew it.
            self.eta_left = {c.index for c in self.chunks if c.index not in translations}
            self.eta_trouble_only = bool(self.eta_left) and self.eta_left <= known_trouble
            self.eta_samples = []; self.eta_all = []
            # A run of only the untranslated parts sends a few paragraphs per chunk, not whole
            # chunks: its remaining time is counted in paragraphs (v2.6.11).
            self.eta_paras = self._eta_paragraphs(partial_map, kept_map) if self.eta_trouble_only else {}
            self.eta_paras_done = 0
            saved_view: list[str] = []
            # At most one adjacent prefix is in flight; its saved PARTIAL row is durable.
            dynamic_carry={}
            self._dynamic_gate=DynamicRecoveryGate(self.LOCAL_ADAPT_RAISE_AFTER,LOCAL_SAFE_PARAGRAPHS)
            gate=self._dynamic_gate
            # Restore only an unambiguously clean saved prefix. Excluded/failed
            # paragraphs still use the original partial recovery path.
            dynamic_pending={int(r['chunk_index']) for r in earlier_trouble
                             if r['error_type']=='DYNAMIC_PENDING'}
            if dynamic_pending:
                for original in self.chunks:
                    idx=original.index
                    if idx not in dynamic_pending or idx not in partial_map:
                        continue
                    pids=[p.pid for p in original.paragraphs]
                    remaining=set(kept_map.get(idx,()))
                    n=len(pids)-len(remaining)
                    if not (0<n<len(pids) and remaining==set(pids[n:])):
                        continue
                    prefix=make_work(idx,original.paragraphs[:n],self.profile.source_language)
                    parsed=parse_tagged_translation(partial_map[idx])
                    if any(not parsed.get(p.pid) for p in prefix.paragraphs):
                        continue
                    context=tagged_subset(prefix.paragraphs,parsed)
                    if self._quality_pids(prefix,context):
                        continue
                    dynamic_carry[idx]={'text':partial_map[idx],'context':context,'n':n,
                                        'exclusions':[],'traces':[]}
            for i, c in enumerate(self.chunks):
                if c.index not in translations:
                    self._wait_if_paused(raise_on_stop=False)
                if self._stop:
                    self._pause_with_snapshot(db,pid,'사용자가 번역을 중지했습니다. 완료된 청크는 저장되어 있습니다.',True)
                    return
                if c.index in translations:
                    self._remember_dialogue(c, translations[c.index])
                    prev = self._roll_context(prev, translations[c.index], context_chars); self.final_context=prev
                    self.progress.emit(i+1, total, '저장된 번역 사용')
                    try:   # resumed job: the live view shows the saved part too (sent in one block below)
                        _parsed=parse_tagged_translation(translations[c.index])
                        saved_view.append(self._live_lines(c.paragraphs,_parsed))
                    except Exception:
                        pass
                    continue
                if saved_view:
                    self.chunk_translated.emit(i, total, ''.join(x for x in saved_view if x.strip()))
                    saved_view=[]
                pending_style=self._pending_style
                if pending_style and pending_style!=self.sentence_style and c.index not in dynamic_carry:
                    # A borrowed prefix already used the earlier style; finish that logical
                    # chunk before applying a style change.
                    # 문장 스타일 changed during the run: from this chunk on (a chunk is never
                    # mixed). It is not part of the job identity, so nothing is translated again.
                    self._pending_style=None
                    self.sentence_style=pending_style
                    for _o in self._perf_engines.values():
                        _o.sentence_style=pending_style
                    try:   # the translation memory label follows the style now in use
                        db.touch_project(pid, self._settings_key())
                    except Exception:
                        pass
                    self.style_changes.append((i+1, pending_style))
                    self.issue.emit(f'문장 스타일 변경 · 청크 {i+1}/{total}부터 '+('자연스럽게' if pending_style=='natural' else '보통')
                                    +' 적용 (이미 번역한 앞부분은 다시 번역하지 않음)')
                gate.begin_chunk()
                carry=dynamic_carry.pop(c.index,None)
                partial_base=carry['text'] if carry is not None else partial_map.get(c.index); work=c
                if carry is not None:
                    work=make_work(c.index,c.paragraphs[carry['n']:],self.profile.source_language)
                    self.issue.emit(f'청크 {i+1}/{total} · 유동 묶음으로 앞 {carry["n"]}문단 저장됨 · 남은 {len(work.paragraphs)}문단 요청')
                if partial_base is None and para_memory:
                    partial_base=self._base_from_memory(c, para_memory)
                    if partial_base is not None:
                        self._memory_chunks=getattr(self,'_memory_chunks',0)+1
                self._extra_kept=set(); self._retry_pass=''
                if partial_base is not None and carry is None:
                    self._chunk_label=f'청크 {i+1}/{total}'; self._chunk_prev=prev
                    self._chunk_requests=0; self._chunk_loops=0; self._fallback_chain=[]
                    kept_now=kept_map.get(c.index, ())
                    kept_now=set(kept_now)|self._quality_pids(c,partial_base)
                    if kept_now or self._leftover_pids(c, partial_base) or any(untranslated_residue(p.text, b, self.profile.source_language) for p in c.paragraphs
                                                                              for b in [parse_tagged_translation(partial_base).get(p.pid,'')] if b):
                        try:
                            partial_base, kept_now, handled, self._extra_kept = self._targeted_fixes(c, partial_base, kept_now, engines, prev)
                        except TranslationCancelled:
                            self._pause_with_snapshot(db,pid,'사용자가 번역을 중지했습니다. 완료된 번역을 저장했습니다. 진행 중이던 API 요청의 늦은 응답은 사용하지 않습니다.',True)
                            return
                    else:
                        handled=set()
                    work=self._partial_retry_chunk(c, partial_base, kept_now, handled)
                    if work is None:
                        if gate.state=='waiting' and (self._extra_kept or self._quality_pids(c,partial_base)):
                            self._suspend_dynamic(unresolved=True)
                        if self._extra_kept:
                            still=sorted(self._extra_kept)
                            db.set_chunk_status(pid, c.index, 'PARTIAL', translation=partial_base, kept_pids=','.join(map(str,still)), error_type='REFUSAL',
                                                error_message=f'일부 문장 원문 유지 ({len(still)}개 문단: '+', '.join(f'P{x:06d}' for x in still[:6])+')', prompt_version=PROMPT_VERSION)
                        else:
                            db.set_chunk_status(pid, c.index, 'COMPLETED', translation=partial_base, error_type=None, error_message=None, prompt_version=PROMPT_VERSION)
                            self._remember_dialogue(c, partial_base)
                        translations[c.index]=partial_base; prev=self._roll_context(prev, partial_base, context_chars); self.final_context=prev
                        try:   # the live view shows this saved chunk too
                            _parsed=parse_tagged_translation(partial_base)
                            saved_view.append(self._live_lines(c.paragraphs,_parsed))
                        except Exception:
                            pass
                        self.eta_left.discard(c.index)
                        self.progress.emit(i+1, total, '저장된 번역 사용'); continue
                self._chunk_exclusions=[]; self._chunk_fallback_used=False; self._fallback_chain=[]; self._chunk_requests=0; self._chunk_loops=0
                self._chunk_local_requests=0; self._chunk_local_plans=[]; self._chunk_local_sizes=[]
                self._pending_traces=[]; self._chunk_label=f'청크 {i+1}/{total}'; self._chunk_prev=prev
                chunk_started=time.monotonic(); self._chunk_paused_base=self._paused_seconds
                # Label the engine that will actually be asked first (engine order, skipping one that is down).
                request_provider=next((n for n,o in engines if n not in getattr(self,'_down',{}) and self._ready_now(o)), engines[0][0]); request_model=self._model_for(request_provider)
                if partial_base is None:   # a partial chunk stays PARTIAL (its translated paragraphs survive a crash)
                    db.set_chunk_status(pid, c.index, 'REQUESTING', provider=request_provider, model=request_model, prompt_version=PROMPT_VERSION)
                self.api_state.emit(f'{self._label(request_provider)} · {request_model} · 청크 {i+1}/{total} 요청 중')
                self._retry_pass = prior_fail.get(c.index, '')
                plan=None; following=None; prepared_carry=None; request_prev=prev
                carry_expected=-(-len(work.paragraphs)//max(1,self._local_cap())) if carry is not None else 0
                if carry is not None:
                    request_prev=self._roll_context(prev,carry['context'],context_chars)
                    self._chunk_prev=request_prev
                # Local-only ordinary work. No change to fallback/retry or completed rows.
                if (carry is None and partial_base is None
                        and not self._retry_pass and c.index not in known_trouble
                        and c.index not in self._shift_pending and not self._down and not self._benched
                        and len(engines)==1 and engines[0][0]=='local'
                        and getattr(self,'content_kind','novel')=='novel'
                        and i+1<total and not self._pending_style):
                    following=self.chunks[i+1]
                    if (following.index not in translations and following.index not in partial_map
                            and following.index not in known_trouble and following.index not in self._shift_pending
                            and not (para_memory and self._base_from_memory(following,para_memory) is not None)):
                        if gate.resume(self._local_cap(),self.local_max_paragraphs,getattr(self,'_wide_stepped_down',False)):
                            self.issue.emit(f'청크 {i+1}/{total} · 유동 묶음 재개 · 최대 상한 {self._local_cap()}문단 회복 및 정상 요청 확인')
                        if not gate.disabled:
                            plan=plan_prefix(c,following,self._local_cap(),self.profile.source_language,self.max_chunk_tokens)
                        if plan:
                            work,n,ga,gb,after=plan
                            self.issue.emit(f'청크 {i+1}/{total} · 유동 묶음 · 다음 청크 앞 {n}문단 포함 · 예상 일반 요청 {ga+gb}→{ga+after}회')
                try:
                    text, key_id, retries, used_provider, used_model, fallback_used = self._translate_with_engines(engines, work, request_prev)
                    if plan:
                        _,n,ga,gb,after=plan
                        prefix=following.paragraphs[:n]
                        ids={p.pid for p in prefix}; own={p.pid for p in c.paragraphs}
                        parsed=parse_tagged_translation(text)
                        all_exclusions=list(self._chunk_exclusions)
                        for rows in (c.paragraphs,prefix):
                            missing=[p for p in rows if not parsed.get(p.pid)]
                            if missing:
                                all_exclusions.append(([p.pid for p in missing],'FORMAT','문단 누락',[p.text for p in missing]))
                        prefix_exclusions=split_exclusions(all_exclusions,ids)
                        self._chunk_exclusions=split_exclusions(all_exclusions,own)
                        # Each original chunk keeps its own traces and source-retention state.
                        prefix_traces=[]; own_traces=[]
                        for part,trail in self._pending_traces:
                            for wanted,target,idx in ((ids,prefix_traces,following.index),(own,own_traces,c.index)):
                                selected=[p for p in part.paragraphs if p.pid in wanted]
                                if selected:
                                    target.append((make_work(idx,selected,self.profile.source_language),trail))
                        self._pending_traces=own_traces
                        prefix_text=tagged_subset(prefix,parsed)
                        prefix_context=prefix_text
                        for _,_,_,bodies in prefix_exclusions:
                            for body in bodies:
                                if body: prefix_context=prefix_context.replace(body,'')
                        prepared_carry={'text':tagged_subset(following.paragraphs,{p:parsed[p] for p in ids if p in parsed}),
                                        'context':prefix_context,'n':n,'exclusions':prefix_exclusions,'traces':prefix_traces}
                        text=tagged_subset(c.paragraphs,parsed)
                        if all_exclusions or self._chunk_local_requests>ga:
                            self._suspend_dynamic(unresolved=bool(all_exclusions))
                    if carry is not None:
                        text=self._merge_partial(c,partial_base,text)
                        self._chunk_exclusions=carry['exclusions']+self._chunk_exclusions
                        self._pending_traces=carry['traces']+self._pending_traces
                    elif partial_base is not None and work is not c:
                        text=self._merge_partial(c, partial_base, text)
                        self.issue.emit(f'청크 {i+1}/{total} · 이전 번역은 그대로 쓰고 아직 번역되지 않은 {len(work.paragraphs)}문단만 요청')
                    if partial_base is not None and carry is None:
                        text=self._quality_retry_merge(c,partial_base,text)
                    chunk_exclusions_now=(list(self._chunk_exclusions), getattr(self,'_extra_kept',set()))
                    text=self._structure_fix(c, text, engines, prev)
                    # v2.7.8.0: no re-translation of lines in another speech level (v2.7.6.1~):
                    # it cost time and did not make the speech steadier. The table and 호칭 go in
                    # every request as before.
                    self._chunk_exclusions, self._extra_kept = chunk_exclusions_now
                    if prepared_carry is not None:
                        # Save the borrowed prefix as a normal PARTIAL record before moving on.
                        # An interrupted job can recover it through the existing paragraph memory.
                        n=prepared_carry['n']; tail=following.paragraphs[n:]
                        pending={p.pid for p in tail}
                        pending.update(p for ids,_,_,_ in prepared_carry['exclusions'] for p in ids)
                        kinds={'DYNAMIC_PENDING'}|{k for _,k,_,_ in prepared_carry['exclusions']}
                        db.set_chunk_status(pid,following.index,'PARTIAL',translation=prepared_carry['text'],
                                            provider=used_provider,model=used_model,kept_pids=','.join(map(str,sorted(pending))),
                                            error_type='/'.join(sorted(kinds)),error_message=f'유동 묶음 · 앞 {n}문단 처리 · 남은 문단 대기',
                                            prompt_version=PROMPT_VERSION)
                        kept_map[following.index]=pending
                        dynamic_carry[following.index]=prepared_carry
                        if self._chunk_local_requests>plan[2]:
                            self._suspend_dynamic(unresolved=bool(prepared_carry['exclusions']))
                    if carry is not None and (self._chunk_exclusions or self._chunk_local_requests>carry_expected):
                        self._suspend_dynamic(unresolved=bool(self._chunk_exclusions))
                except TranslationCancelled:
                    if partial_base is None:
                        db.set_chunk_status(pid,c.index,'PENDING',error_type=None,error_message=None)
                    self._pause_with_snapshot(db,pid,'사용자가 번역을 중지했습니다. 완료된 번역을 저장했습니다. 진행 중이던 API 요청의 늦은 응답은 사용하지 않습니다.',True)
                    return
                except ProviderError as e:
                    if plan or carry is not None or gate.state=='waiting':
                        self._suspend_dynamic(unresolved=True)
                    self._emit_new_disabled_keys('gemini',keys,disabled_emitted); self._emit_new_disabled_keys('openai',openai_keys,disabled_emitted)
                    failed_provider=getattr(e,'provider_id','gemini'); failed_model=self._model_for(failed_provider)
                    if partial_base is not None:
                        # Keep the earlier partial result; never throw away translated paragraphs.
                        still=sorted(set(kept_map.get(c.index, ())) | {p.pid for p in work.paragraphs})
                        db.set_chunk_status(pid, c.index, 'PARTIAL', translation=partial_base, kept_pids=','.join(map(str,still)),
                                            error_type='/'.join(sorted({e.kind.value}|({k for _,k,_,_ in carry['exclusions']} if carry is not None else set()))), error_message=str(e)[:900], prompt_version=PROMPT_VERSION)
                    else:
                        db.set_chunk_status(pid, c.index, 'FAILED', provider=failed_provider, model=failed_model,
                                            error_type=e.kind.value, error_message=str(e), prompt_version=PROMPT_VERSION)
                    detail=str(e).replace('\n',' ')[:500]
                    elapsed=self._note_chunk_time(chunk_started)
                    self._eta_note(c.index, elapsed, (partial_base is None or carry is not None) and c.index not in known_trouble)
                    self.issue.emit(f'청크 {i+1}/{total} · 실패 · {elapsed:.1f}초')
                    trail=getattr(e,'trail',None)
                    if trail and len(trail)>1:
                        self.issue.emit(f'청크 {i+1}/{total} · 청크 전체 · '+' → '.join(trail)+' → 원문 유지 ✗ · '+detail[:200])
                    else:
                        self.issue.emit(f'청크 {i+1}/{total} · {self._label(failed_provider)} {self._kind_ko(e)} · {failed_model} · {detail} · 원문 유지 후 계속 ✗')
                    self.api_state.emit(f'{failed_provider} · {failed_model} · {e.kind.value} · {detail[:120]}')
                    self.progress.emit(i+1, total, f'실패: {e.kind.value} · 원문 유지')
                    if e.kind in {ErrorKind.AUTH, ErrorKind.KEY_BLOCKED}:
                        failed_provider=getattr(e,'provider_id','gemini')
                        if failed_provider=='gemini' and not any(k.enabled for k in keys) and openai_orch is None:
                            self._pause_with_snapshot(db,pid,'사용 가능한 Gemini API 키가 모두 인증 실패/차단 상태입니다. 키를 수정하거나 OpenAI fallback을 설정한 뒤 이어서 번역할 수 있습니다.',kind='AUTH')
                            return
                        if failed_provider=='openai' and not any(k.enabled for k in openai_keys):
                            primary_kind=getattr(e,'primary_kind',None)
                            if orch is None or primary_kind in {ErrorKind.AUTH,ErrorKind.KEY_BLOCKED,ErrorKind.QUOTA,ErrorKind.RATE_LIMIT,ErrorKind.TRANSIENT}:
                                self._pause_with_snapshot(db,pid,'OpenAI 사용 가능 키가 모두 인증 실패/차단되었습니다. API 설정을 확인한 뒤 이어서 번역하세요.',kind='AUTH')
                                return
                    if e.kind in {ErrorKind.QUOTA, ErrorKind.RATE_LIMIT}:
                        self._pause_with_snapshot(db,pid,f'{e.kind.value} 상태가 재시도 후에도 계속되어 작업을 안전 일시정지했습니다. 제한이 풀린 뒤 이어서 번역할 수 있습니다.',kind=e.kind.value)
                        return
                    if e.kind == ErrorKind.FATAL:
                        self._pause_with_snapshot(db,pid,'모델 ID·API 요청 형식·프로젝트 접근 권한처럼 다음 청크에서도 반복될 가능성이 높은 오류가 발생해 작업을 즉시 안전 일시정지했습니다. API/모델/프로젝트 설정을 확인한 뒤 이어서 번역하세요.',kind='FATAL')
                        return
                    if e.kind == ErrorKind.FORMAT and c.index in known_trouble:
                        # Same text failed before: content-specific. Neither counts nor resets.
                        pass
                    elif e.kind in {ErrorKind.TRANSIENT, ErrorKind.FORMAT}:
                        consecutive_infra_failures += 1
                        if consecutive_infra_failures >= 3:
                            self._pause_with_snapshot(db,pid,'연속적인 네트워크/응답 형식 오류가 발생해 대량 실패를 막기 위해 작업을 안전 일시정지했습니다.',kind='TRANSIENT')
                            return
                    else:
                        # Content-specific refusal does not trip the infrastructure circuit breaker.
                        consecutive_infra_failures = 0
                    continue
                self._emit_new_disabled_keys('gemini',keys,disabled_emitted); self._emit_new_disabled_keys('openai',openai_keys,disabled_emitted)
                exclusions=list(self._chunk_exclusions)
                if getattr(self,'_extra_kept',None) and not exclusions:
                    exclusions=[(sorted(self._extra_kept),'REFUSAL','일부 문장 원문 유지',[])]
                elif getattr(self,'_extra_kept',None):
                    exclusions.append((sorted(self._extra_kept),'REFUSAL','일부 문장 원문 유지',[]))
                context_text=text
                if exclusions:
                    # Partial chunk: translated paragraphs are kept, isolated paragraphs
                    # stay as source. Status PARTIAL keeps it out of the completed set so
                    # the next run retries only this chunk (e.g. with another model).
                    kinds=sorted({k for _,k,_,_ in exclusions})
                    pids=[x for ids,_,_,_ in exclusions for x in ids]
                    upids=sorted(set(pids))
                    summary=f'일부 문단 원문 유지 ({len(upids)}개: '+', '.join(f'P{x:06d}' for x in upids[:6])+(' …' if len(upids)>6 else '')+') · '+' / '.join(m for _,_,m,_ in exclusions[:3])
                    db.set_chunk_status(pid, c.index, 'PARTIAL', translation=text, provider=used_provider, model=used_model, kept_pids=','.join(map(str,upids)),
                                        error_type='/'.join(kinds), error_message=summary[:900], retry_count=retries, fallback_used=fallback_used, prompt_version=PROMPT_VERSION)
                    for part,trail in self._pending_traces:
                        self._trace(part, trail, ok=False)
                    uniq=sorted(set(pids))
                    self.issue.emit(f'청크 {i+1}/{total} · 부분 완료 · 원문 유지 {len(uniq)}문단('+', '.join(f'P{x:06d}' for x in uniq[:6])+(' …' if len(uniq)>6 else '')+') · 나머지 번역 완료')
                    # Never carry untranslated/blocked source into the next request's
                    # "previous Korean context"; it would re-trigger the same block.
                    for _,_,_,bodies in exclusions:
                        for body in bodies:
                            if body: context_text=context_text.replace(body,'')
                else:
                    db.set_chunk_status(pid, c.index, 'COMPLETED', translation=text, provider=used_provider, model=used_model,
                                        error_type=None, error_message=None, retry_count=retries, fallback_used=fallback_used, prompt_version=PROMPT_VERSION)
                    self._remember_dialogue(c, text)
                translations[c.index] = text; prev = self._roll_context(prev, context_text, context_chars); self.final_context=prev; consecutive_infra_failures = 0
                if c.index in getattr(self, '_shift_pending', ()):
                    self._shift_pending.discard(c.index)
                    try:   # redone and saved: from now on it is not sent again for a shift
                        db.mark_shift_redone(pid, [c.index], self._shift_digest(text))
                    except Exception:
                        pass
                try:   # live view: just this chunk's Korean, in paragraph order
                    _parsed=parse_tagged_translation(text)
                    self.chunk_translated.emit(i+1, total, self._live_lines(c.paragraphs,_parsed))
                except Exception:
                    pass
                self.provider_chunks[used_provider]=self.provider_chunks.get(used_provider,0)+1
                elapsed=self._note_chunk_time(chunk_started)
                self._eta_note(c.index, elapsed, (partial_base is None or carry is not None) and c.index not in known_trouble)
                local_n=getattr(self,'_chunk_local_requests',0)
                quality_left=self._quality_pids(c,text)
                if (quality_left or exclusions) and (plan or carry is not None or gate.state=='waiting'):
                    self._suspend_dynamic(unresolved=True)
                if quality_left:
                    self.issue.emit(f'청크 {i+1}/{total} · 정비 미해결 {len(quality_left)}문단 · '+', '.join(f'P{x:06d}' for x in sorted(quality_left)[:6]))
                self.issue.emit(f'청크 {i+1}/{total} · '+('부분 완료' if exclusions else ('번역 저장 · 정비 대기' if quality_left else '완료'))+f' · {elapsed:.1f}초'
                                +(f' · 로컬 요청 {local_n}회' if local_n>1 else '')+self._local_request_detail())
                usage=self.usage_summary()
                backup_note=' · 막힌 문단은 보조 엔진이 처리' if self._chunk_fallback_used else ''
                self.api_state.emit(f'{self._label(used_provider)} · {used_model} · {(self._gemini_key_description(key_id) if used_provider=="gemini" else key_id)} · 정상{backup_note}' + (f' · {usage.split(" · ")[0]}' if usage else ''))
                self.progress.emit(i+1, total, (f'부분 완료 · {used_provider} · {key_id}' if exclusions else f'정비 대기 · {used_provider} · {key_id}' if quality_left else f'완료 · {used_provider} · {key_id}'))

            if self._stop:
                self._pause_with_snapshot(db,pid,'사용자가 번역을 중지했습니다. 완료된 번역을 저장했습니다.',True)
                return
            try:
                self._final_check(db, pid, translations, engines, context_chars)
            except TranslationCancelled:
                self._pause_with_snapshot(db,pid,'사용자가 번역을 중지했습니다. 완료된 번역을 저장했습니다.',True)
                return
            if saved_view:   # saved chunks after the last new one: shown before the full result replaces the view
                self.chunk_translated.emit(total, total, ''.join(x for x in saved_view if x.strip()))
                saved_view=[]
            out,failed,report,output_dir,preferred_dir=self._write_snapshot(db,pid)
            self._digest_note=''
            if failed and getattr(self,'content_kind','novel')=='novel' and self.book_overview and self.digest_engines:
                self._digest_note='간략 요약: 미완료 청크가 모두 번역된 뒤에 만듦'
                self.issue.emit(f'간략 요약은 미완료 청크 {len(failed):,}개가 모두 번역된 뒤에 만듦 (이어 번역 · 자동 재시도로 끝나면 만들어짐)')
            # v2.7.9.9: what is still left decides whether an automatic retry round follows
            # (the window's rule, handed over as retry_state); the 간략 요약 waits for the last round.
            left=[p for c in self.chunks if c.index in translations for p in sorted(self._quality_pids(c,translations[c.index]))]
            shifts=getattr(self,'_phase8_shift_pending',{})
            # What decides an automatic retry stays the full count. Once no retry follows, only
            # what a person has to look at is reported (v2.9.0.2).
            self.retry_left=len(set(left))+len(shifts)
            if not self._retry_follows(self.retry_left+len(failed)):
                small=self._small_pids(translations,set(left))
                if small:
                    left=[p for p in left if p not in small]
                    self.issue.emit(f'글자 두세 개만 남은 문단 {len(small):,}개 · 읽는 데 지장이 없어 미완료 목록에 넣지 않음 · '
                                    +', '.join(f'P{p:06d}' for p in sorted(small)[:12])+(' …' if len(small)>12 else ''))
                # A paragraph that still holds the model's draft after it was asked again alone.
                seen=getattr(self,'_draft_seen',set())
                left+=[p.pid for c in self.chunks if seen and c.index in translations for p in c.paragraphs if p.pid in seen and p.pid not in left
                       and draft_left_in(p.text,parse_tagged_translation(translations[c.index]).get(p.pid,''),p.pid)]
            self.leftover_detail=self._leftover_text(left,shifts)
            self.leftover_count=len(set(left))+len(shifts)  # bounded UI automatic retry contract
            if not failed and self.leftover_count and self._retry_follows(self.leftover_count) \
                    and getattr(self,'content_kind','novel')=='novel' and self.book_overview and self.digest_engines:
                self._digest_note='간략 요약: 자동 재시도가 모두 끝난 뒤에 만듦'
                self.issue.emit(f'간략 요약은 자동 재시도가 모두 끝난 뒤에 만듦 (정비 미해결 {self.leftover_count}항목을 먼저 다시 번역)')
            elif not failed and any([self._make_digest(),self._make_tags()]):
                # The finished file is already saved with the 작품 개요; it is written once
                # more with the 요약집 at its top (v2.7.9.7).
                try:
                    out,failed,report,output_dir,preferred_dir=self._write_snapshot(db,pid)
                except Exception as e:
                    self._digest_note='간략 요약: 결과에 넣지 못함 (작품 개요로 저장된 결과 유지)'
                    self.issue.emit(f'간략 요약 요약집을 결과에 넣지 못함 · 작품 개요로 저장된 결과 유지 · {e}'[:200])
            fallback_note='' if output_dir==preferred_dir else f'\n원본 폴더에 쓸 수 없어 안전 저장 폴더를 사용했습니다: {output_dir}'
            summary=self.run_summary()
            if summary:
                self.issue.emit('작업 요약 · '+summary.replace('\n',' · '))
            self.leftover_report=self._leftover_report(translations,set(left)) if left else ''
            if shifts:
                self.leftover_report+='\n문단 자리 정비 미해결 청크 (추정 위치 · 정상 번역 보존)\n'+'\n'.join(f'청크 {i+1}\t{why}'+self._chunk_line_suffix(i) for i,why in sorted(shifts.items())[:300])+'\n'
            if self.leftover_count:
                self.issue.emit(f'번역 정비 미해결 · {self._leftover_text(left,shifts)} · 목록은 미완료 목록 탭')
                fallback_note += '\n'+summary
            # v2.7.9.8: the 간략 요약 result goes into the completion window too.
            digest_line=('\n'+self._digest_note) if getattr(self,'_digest_note','') else ''
            if getattr(self,'_phase8_check_incomplete',False):
                digest_line+='\n최종 문단 자리 검증 미완료 · 이상 없음으로 확정하지 않음'
                self.issue.emit('최종 문단 자리 검증 미완료 · 이상 없음으로 확정하지 않음')
            detail_rows=[ln for ln in (self.pending_report+'\n'+self.leftover_report).splitlines() if '결과 TXT ' in ln]
            if detail_rows:
                digest_line+='\n\n결과 TXT 확인 위치 (빈 줄 포함):\n'+'\n'.join(detail_rows[:8])
                if len(detail_rows)>8: digest_line+=f'\n… 외 {len(detail_rows)-8}곳 · 전체 위치는 미완료 목록 탭'

            if failed:
                self.result_ready.emit('partial',str(out),len(failed))
                self.finished_ok.emit(f'{out}\n미완료 청크: {len(failed)} · 자세한 목록은 미완료 목록 탭{digest_line}{fallback_note}')
            else:
                self.result_ready.emit('completed',str(out),0)
                state='모든 청크 번역 완료' if not self.leftover_count else f'모든 청크 번역 저장 · 정비 미해결 {self._leftover_text(left,shifts)}'
                self.finished_ok.emit(f'{out}\n{state}{digest_line}{fallback_note}')
        except Exception as e:
            self.failed.emit(str(e))
