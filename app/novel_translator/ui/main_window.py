from __future__ import annotations
from pathlib import Path
import hashlib, os, re, subprocess, sys, html, time
from PySide6.QtCore import Qt, QTimer, QThread, Signal, QObject, QEvent
from PySide6.QtWidgets import (
    QMainWindow,QWidget,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,QComboBox,QFileDialog,
    QPlainTextEdit,QProgressBar,QFrame,QMessageBox,QTabWidget,QTableWidget,QTableWidgetItem,
    QHeaderView,QCheckBox,QFormLayout,QAbstractItemView,QGridLayout,QSizePolicy,
    QAbstractButton,QTabBar,QDialog,QBoxLayout,QLayout,QToolButton,QButtonGroup
)
from .. import theme
from ..profiles import ProfileManager
from ..textio import decode_txt_bytes, atomic_write_text, directory_writable, read_txt_sample, read_source_file, ENCODING_CHOICES, saved_encoding, damaged_text_reason
from ..source_formats import document_kind, SourceTextError, NoTextError, document_sample_text
from ..rendering import output_stem
from ..result_names import result_name, translation_state, translation_sibling
from ..hidden_marks import strip as strip_marks
from ..chunking import split_paragraphs,make_chunks,mark_translatable
from ..secure_store import SecretStore
from ..config import DATA_DIR, CONFIG_DIR, load_json, save_json
from ..storage import Database, damage_noticed, recover_database, check_integrity, note_damage, TRANSLATION_DB_NAME
from ..api_keys import normalize_key_records, normalize_secret_payload
from .api_dialog import ApiDialog, initial_engine_order, ENGINE_LABELS, LocalModelsThread, ClickModelCombo, NoWheelCombo
from .advanced_dialog import AdvancedSettingsDialog
from ..translation_settings import canonical_kind, CONTENT_LABELS, default_settings
from .worker import TranslationWorker
from ..batch import discover_txt_files, output_dir_for, should_continue_after_result, SOURCE_SUFFIXES, keep_summary_aside, preserve_file_order, move_pending_file
from ..workspace import WorkspaceStore
from .. import resume_work
from ..language_options import option_spec
from ..language_detection import detect_language, detect_language_bytes
from ..power import set_translation_awake, request_system_shutdown
from .shutdown_dialog import shutdown_offer_enabled, ask_shutdown, auto_refine_enabled, AUTO_REFINE_KEY
from .timed_message import show_timed_information
from ..protected_literals import count_protectable_literals
from ..term_extraction import candidates as term_candidates, build_prompts as term_prompts, parse_glossary
from ..language_options import prompt_instructions
from ..speech_levels import ANSWER_TOKENS as SPEECH_ANSWER_TOKENS


def _make_provider(provider_id, endpoint='', local_options=None):
    local_options=dict(local_options or {})
    if provider_id=='gemini':
        from ..providers.gemini import GeminiProvider; return GeminiProvider()
    if provider_id=='local':
        from ..providers.local_llm import LocalLLMProvider
        # Same local_llm settings as the translation worker (structured output, sampling).
        try:
            cfg=dict(load_json(CONFIG_DIR/'app.json').get('local_llm') or {})
        except Exception:
            cfg={}
        from ..providers.local_llm import local_provider_args
        args,kw=local_provider_args(dict(local_options, endpoint=endpoint))
        return LocalLLMProvider(*args, **kw, structured=bool(cfg.get('structured_output', True)),
                                sampling=str(cfg.get('sampling') or 'recommended'))
    from ..providers.openai import OpenAIProvider; return OpenAIProvider(endpoint or None)


def _answer_excerpt(text, limit: int = 160) -> str:
    """The start of a model answer for the log, so an unusable answer can be seen."""
    t=re.sub(r'\s+',' ',str(text or '')).strip()
    if not t: return ' · 답이 비어 있음'
    return f' · 답 앞부분: "{t[:limit]}'+('…' if len(t)>limit else '')+'" (전체: logs\\analysis_answers.txt)'


def _ro(word: str) -> str:
    """word + 으로/로 (형으로, 오빠로, 길로)."""
    w=str(word or '')
    if w and '가'<=w[-1]<='힣':
        jong=(ord(w[-1])-0xAC00)%28
        if jong and jong!=8:      # a final consonant other than ㄹ
            return w+'으로'
    return w+'로'


def _save_analysis_answer(kind: str, what: str, engine: str, model: str, text) -> None:
    """Keep an unusable analysis answer in logs/analysis_answers.txt (latest ~1 MB)."""
    try:
        from ..config import LOG_DIR
        p=LOG_DIR/'analysis_answers.txt'
        p.parent.mkdir(parents=True,exist_ok=True)   # the logs folder may have been deleted while running
        if p.exists() and p.stat().st_size>1_000_000:
            p.write_text(p.read_text(encoding='utf-8',errors='replace')[-500_000:],encoding='utf-8')
        with open(p,'a',encoding='utf-8') as f:
            f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} · {kind}"+(f' · {what}' if what else '')+f' · {engine} · {model}\n{text or ""}\n')
    except Exception:
        pass


def _call_until_cancelled(provider, request, secret, cancelled):
    """Run one analysis request in a helper thread so a cancel (or "skip") takes effect at
    once instead of after the request ends. The request carries the same check, so a local
    LLM stream closes and Ollama stops generating; a cloud reply that arrives later is
    simply dropped. Raises TranslationCancelled when cancelled."""
    import threading
    from ..providers.base import TranslationCancelled
    if cancelled():
        raise TranslationCancelled('사용자 취소')
    box={}
    def run():
        try: box['resp']=provider.translate(request,secret)
        except BaseException as e: box['err']=e
    t=threading.Thread(target=run,name='analysis-request',daemon=True); t.start()
    while t.is_alive():
        t.join(0.1)
        if t.is_alive() and cancelled():
            raise TranslationCancelled('사용자 취소')
    if 'err' in box:
        raise box['err']
    return box['resp']


ANALYSIS_RETRY_WAITS = (5, 20)     # seconds
ANALYSIS_RETRY_MAX_WAIT = 60


def _call_analysis(provider, request, secret, cancelled, *, last: bool, notify):
    """_call_until_cancelled for the glossary / speech table, asking again after a temporary
    server error or a per-minute limit: one such error left the whole book without them.
    Only the last engine of the list waits (an earlier one hands over at once, as before); a
    local server that is off or silent was already waited for and is not asked again."""
    from ..providers.base import ProviderError, ErrorKind, TranslationCancelled
    for wait in ANALYSIS_RETRY_WAITS+(None,):
        try:
            return _call_until_cancelled(provider,request,secret,cancelled)
        except ProviderError as e:
            local_dead=getattr(provider,'name','')=='local' and not any(x in str(e) for x in ('일시 오류','끊겼'))
            if wait is None or not last or local_dead or e.kind not in (ErrorKind.TRANSIENT,ErrorKind.RATE_LIMIT):
                raise
            wait=min(ANALYSIS_RETRY_MAX_WAIT,max(wait,float(e.retry_after or 0)))
            notify(f'일시 오류({e.kind.value}) · {wait:.0f}초 뒤 다시 요청')
            until=time.monotonic()+wait
            while time.monotonic()<until:
                if cancelled():
                    raise TranslationCancelled('사용자 취소')
                time.sleep(0.1)


def analysis_step(stage: str) -> str:
    """v2.7.7.0: the step an analysis is on, for the line beside the moving bar
    ("② 말투표 만드는 중 2/3묶음"): which part of the work, not only that something runs."""
    head=str(stage or '').split(' · ')[0].strip()
    if not head:
        return ''
    num=head[:1] if head[:1] in '①②③' else ''
    body=head[1:].strip() if num else head
    part=re.search(r'(\d+/\d+)', body)
    part=f' {part.group(1)}묶음' if part and '묶음' in body else (f' {part.group(1)}' if part else '')
    if '작품 개요' in body:
        name='작품 개요 만드는 중'
    elif '빠진 인물' in body:
        name='빠진 인물 말투 보강 중'+(' (다시)' if '다시' in body else '')
    elif '용어' in body or '인명' in body:
        name='용어 검출 중'
    elif '대사' in body or '분석' in body or '말투' in body:
        name='말투표 만드는 중'
    else:
        return ''
    return (num+' ' if num else '')+name+part


def _ask_analysis(thread, kind: str, what: str, system: str, user: str, local, parse, max_output: int, counter: dict):
    """One analysis question to the engines in order (작품 개요, v2.7.4); the first usable
    answer wins. Returns the parsed answer, a falsy value when no engine gave one, or None
    when the user cancelled. Failures are reported the way the speech table reports them."""
    from ..providers.base import TranslationRequest
    errors=counter.setdefault('errors',[])
    for provider_id,secret,model,endpoint,opts in thread.engines:
        if thread._cancelled():
            return None
        label=ENGINE_LABELS.get(provider_id,provider_id)
        try:
            counter['requests']=counter.get('requests',0)+1
            thread.stage.emit(f'{what} · {label} 요청 중')
            as_json=provider_id=='local' and local is not None
            sys_p,user_p=local if as_json else (system,user)
            resp=_call_until_cancelled(_make_provider(provider_id,endpoint,opts),
                TranslationRequest(model,sys_p,user_p,timeout=40,purpose='json' if as_json else 'analysis',cancel=thread._cancelled,
                                   max_output=max_output,partial_ok=True),
                secret,thread._cancelled)
            if thread._cancelled():
                return None
            parsed=parse(resp.text)
        except Exception as e:
            if thread._cancelled():
                return None
            k=getattr(getattr(e,'kind',None),'value','') or type(e).__name__
            errors.append(f'{label} {k}')
            detail=str(e).strip().replace('\n',' ')[:100]
            thread.attempt_failed.emit(f'{what} · {label} 실패 · {k}'+(f' · {detail}' if detail and detail!=k else ''))
            continue
        if parsed:
            _save_analysis_answer(kind, what, label, model, resp.text)
            return parsed
        errors.append(f'{label} 쓸 수 있는 답 없음')
        thread.attempt_failed.emit(f'{what} · {label} · 답은 왔지만 쓸 수 없음'+_answer_excerpt(resp.text))
        _save_analysis_answer(kind, what, label, model, resp.text)
    return {}


LOCAL_WAIT_SECONDS = 180      # v2.8.0.1: right after the PC starts, Ollama may not be up yet
LOCAL_WAIT_STEP = 5
_LOCAL_GAVE_UP = {}           # endpoint -> when the last wait ran out (the next analysis checks once)


def _wait_local_server(thread):
    """v2.8.0.1: before a pre-translation analysis on a local LLM, make sure the server answers.
    Right after the PC starts, Ollama is often not up yet and every analysis request failed at
    once ("로컬 LLM 서버에 연결할 수 없습니다"), so the book was translated without a glossary or a
    speech table. Wait for it (a check every 5 s, 3 minutes at most, shown on the status line,
    stopped at once by Stop, no dialog). True: go on, None: cancelled. A server that answers
    is asked nothing more (one model-list request); an API engine is never waited for."""
    engines=list(getattr(thread,'engines',None) or [])
    if not engines or engines[0][0]!='local':
        return True
    _pid,_secret,_model,endpoint,options=engines[0]
    from ..providers.base import ProviderError
    try:
        provider=_make_provider('local',endpoint,options)
    except Exception:
        return True
    waited=0
    limit=0 if time.monotonic()-_LOCAL_GAVE_UP.get(endpoint,-1e9)<600 else LOCAL_WAIT_SECONDS
    while True:
        if thread._cancelled():
            return None
        try:
            provider.list_models(timeout=4)
            _LOCAL_GAVE_UP.pop(endpoint,None)
            if waited:
                thread.attempt_failed.emit(f'로컬 LLM 서버 응답 확인 · {waited}초 기다린 뒤 분석을 시작합니다')
            return True
        except ProviderError as e:
            if '연결할 수 없습니다' not in str(e):
                return True                  # the server answers (a list it cannot give is not our concern here)
        except Exception:
            return True
        if waited>=limit:
            _LOCAL_GAVE_UP[endpoint]=time.monotonic()
            thread.attempt_failed.emit((f'로컬 LLM 서버가 {LOCAL_WAIT_SECONDS//60}분 동안 응답하지 않음' if limit else
                                        '로컬 LLM 서버가 여전히 응답하지 않음')+' · 그대로 진행합니다 '
                                       '(Ollama 또는 LM Studio가 실행 중인지 확인하세요)')
            return True
        thread.stage.emit(f'로컬 LLM 서버가 켜지기를 기다리는 중 · {waited}초 / 최대 {LOCAL_WAIT_SECONDS//60}분')
        for _ in range(LOCAL_WAIT_STEP*10):
            if thread._cancelled():
                return None
            time.sleep(0.1)
        waited+=LOCAL_WAIT_STEP


class OverviewThread(QThread):
    """작품 개요 only (the button on the 작품 메모 tab)."""
    done = Signal(bool, object)
    stage = Signal(str)
    attempt_failed = Signal(str)
    def __init__(self, engines, overview, parent=None):
        super().__init__(parent)
        self.engines=list(engines); self.overview=overview
    def requestInterruption(self):
        self._cancel_requested=True
        super().requestInterruption()
    def _cancelled(self):
        return getattr(self,'_cancel_requested',False) or self.isInterruptionRequested()
    def run(self):
        from ..book_overview import parse_answer, ANSWER_TOKENS
        if _wait_local_server(self) is None:
            self.done.emit(False,'사용자 취소'); return
        (system,user),local,names=self.overview
        counter={}
        res=_ask_analysis(self,'작품 개요','작품 개요 만들기',system,user,local,lambda t: parse_answer(t,names),ANSWER_TOKENS,counter)
        if res is None: self.done.emit(False,'사용자 취소')
        elif res: self.done.emit(True,res)
        else: self.done.emit(False,' · '.join(dict.fromkeys(counter.get('errors') or [])) or '쓸 수 있는 답 없음')


class SpeechExtractThread(QThread):
    """Prefer one full-context analysis; use split excerpts only if it fails.

    Conflicting proposals for the same directed pair are withheld for review,
    never silently resolved by whichever batch happened to run first.
    """
    done = Signal(bool, object)
    stage = Signal(str)   # what is being asked right now (shown with the elapsed time)
    attempt_failed = Signal(str)   # one engine's failed attempt, logged as it happens
    overview_done = Signal(object)   # 작품 개요 made before the table (v2.7.4)
    overview_failed = Signal(str)    # … or why it could not be made
    def __init__(self, engines, prompts, parse, parent=None, fallback_prompts=None, local_prompts=None, local_fallback_prompts=None, overview=None, fill=None):
        super().__init__(parent)
        self.fill=fill   # v2.7.6: rows -> extra asks for main characters the table left out
        self.overview=overview   # ((system, user), (local system, local user), names) or None
        self.engines=list(engines)
        self.prompts=list(prompts)
        self.fallback_prompts=list(fallback_prompts or [])
        # Same questions asking for a JSON answer, for a local LLM (Ollama JSON mode).
        self.local_prompts=list(local_prompts or [])
        self.local_fallback_prompts=list(local_fallback_prompts or [])
        self.parse=parse

    def requestInterruption(self):
        self._cancel_requested=True
        super().requestInterruption()

    def _cancelled(self):
        return getattr(self,'_cancel_requested',False) or self.isInterruptionRequested()

    def run(self):
        from ..providers.base import TranslationRequest
        from ..speech_levels import MAX_ROWS, add_genders, settle_votes
        if _wait_local_server(self) is None:
            self.done.emit(False,'사용자 취소'); return
        errors=[]; used=set(); requests=0
        genders=dict(getattr(self,"cached_genders",{}) or {})
        background=str(getattr(self,'cached_overview','') or '')
        scene_mode=bool(getattr(self,'phase3_samples',None))
        phase6_votes=[]
        if scene_mode:
            from ..phase3_detection import parse_scene_answer, settle_scene_votes
        if self.overview:
            # 작품 개요 first: its character genders decide 누나 / 언니 in the table below.
            from ..book_overview import parse_answer, ANSWER_TOKENS
            (o_sys,o_user),o_local,o_names=self.overview
            counter={}
            ov=_ask_analysis(self,'작품 개요','① 작품 개요(요약) 만들기',o_sys,o_user,o_local,lambda t: parse_answer(t,o_names),ANSWER_TOKENS,counter)
            if ov is None:
                self.done.emit(False,'사용자 취소'); return
            if not ov:
                self.overview_failed.emit(' · '.join(dict.fromkeys(counter.get('errors') or [])) or '쓸 수 있는 답 없음')
            if ov:
                self.overview_done.emit(ov)
                genders=ov.get('genders') or genders
                background=str(ov.get('overview') or '')
        if genders or background or getattr(self,'phase2_gender',False):
            from ..speech_levels import add_analysis_background
            def add(pairs):
                result=[]
                for sp,up in pairs:
                    up=add_analysis_background(add_genders(up,genders),background)
                    if getattr(self,'phase2_gender',False) and not scene_mode:
                        up=_phase2_speech_prompt(up)
                    result.append((sp,up))
                return result
            self.prompts=add(self.prompts); self.fallback_prompts=add(self.fallback_prompts)
            self.local_prompts=add(self.local_prompts); self.local_fallback_prompts=add(self.local_fallback_prompts)

        def analyse(system, user, what, local=None, scene=None):
            nonlocal requests
            for engine_index,(provider_id,secret,model,endpoint,opts) in enumerate(self.engines):
                if self._cancelled():
                    return None
                try:
                    requests+=1
                    label=ENGINE_LABELS.get(provider_id,provider_id)
                    self.stage.emit(f'{what} · {label} 요청 중 (AI 요청 {requests}회째)'
                                    +(' · 앞 엔진: '+errors[-1] if errors else ''))
                    as_json=provider_id=='local' and local is not None
                    sys_p,user_p=local if as_json else (system,user)
                    resp=_call_analysis(_make_provider(provider_id,endpoint,opts),
                        TranslationRequest(model,sys_p,user_p,timeout=40,purpose='json' if as_json else 'analysis',cancel=self._cancelled,
                                           max_output=SPEECH_ANSWER_TOKENS,partial_ok=True),
                        secret,self._cancelled,last=engine_index==len(self.engines)-1,
                        notify=lambda t,w=what,l=label: self.attempt_failed.emit(f'{w} · {l} · {t}'))
                    if self._cancelled():
                        return None
                    if scene_mode and scene is not None:
                        diagnostics=[]
                        parsed=parse_scene_answer(resp.text,self.phase3_names,scene,diagnostics)
                        try:
                            import json
                            _save_analysis_answer('인물 말투표 선정 원문',what,label,model,scene)
                            _save_analysis_answer('인물 말투표 채택·탈락',what,label,model,json.dumps(diagnostics,ensure_ascii=False))
                        except Exception: pass
                    else:
                        parsed=self.parse(resp.text)
                except Exception as e:
                    if self._cancelled():
                        return None
                    kind=getattr(getattr(e,'kind',None),'value','') or type(e).__name__
                    errors.append(f'{ENGINE_LABELS.get(provider_id,provider_id)} {kind}')
                    detail=str(e).strip().replace('\n',' ')[:100]
                    self.attempt_failed.emit(f'{what} · {label} (AI 요청 {requests}회째) 실패 · {kind}'+(f' · {detail}' if detail and detail!=kind else ''))
                    continue
                if parsed:
                    used.add(provider_id)
                    # The model's own answer is kept too (v2.5.5), so a table that looks wrong
                    # (every pair 반말) can be checked against what the model actually said.
                    _save_analysis_answer('인물 말투표', f'{what} · {len(parsed)}쌍 사용', label, model, resp.text)
                    return parsed
                errors.append(f'{ENGINE_LABELS.get(provider_id,provider_id)} 유효한 인물 관계 0쌍')
                self.attempt_failed.emit(f'{what} · {label} (AI 요청 {requests}회째) · 답은 왔지만 쓸 수 있는 인물 관계 0쌍 (인물 이름이 용어집과 다르거나 관계가 불분명)'
                                         +_answer_excerpt(resp.text))
                _save_analysis_answer('인물 말투표', what, label, model, resp.text)
            return []

        # One 6,000-character sample per request; a long book gets up to three samples from
        # different parts of it (v2.7.4), and a pair seen in several takes the level most
        # of them chose. A short book is still one request, as before.
        def enrich_addresses(frozen):
            nonlocal requests
            if not scene_mode or not frozen or self._cancelled(): return frozen
            from ..phase3_detection import address_only_plan, address_only_prompt, address_only_parse, address_only_merge
            import json
            try:
                plans=address_only_plan(frozen,self.phase3_samples,self.phase3_names,genders)
            except Exception as exc:
                _save_analysis_answer('호칭 보완','표본 준비 실패 · 기존 말투표 유지','local','',type(exc).__name__)
                return frozen
            engine=next((e for e in self.engines if e[0] in used),None)
            if not engine: return frozen
            provider_id,secret,model,endpoint,opts=engine
            label=ENGINE_LABELS.get(provider_id,provider_id)
            observations=[]; address_requests=0
            for n,batch in enumerate(plans,1):
                if self._cancelled(): return frozen
                what=f'③ 호칭만 보완 {n}/{len(plans)}묶음 · {len(batch)}후보'
                try:
                    sys_p,user_p=address_only_prompt(batch)
                    _save_analysis_answer('호칭 보완 선정 원문',what,label,model,user_p)
                    self.stage.emit(what+f' · {label} 요청 중 (말투 확정 후 별도 요청 {n}회째)')
                    requests+=1; address_requests+=1
                    resp=_call_until_cancelled(_make_provider(provider_id,endpoint,opts),
                        TranslationRequest(model,sys_p,user_p,timeout=40,purpose='json' if provider_id=='local' else 'analysis',cancel=self._cancelled,
                                           max_output=1400,partial_ok=True),secret,self._cancelled)
                    if self._cancelled(): return frozen
                    diagnostics=[]
                    parsed=address_only_parse(resp.text,batch,diagnostics)
                    _save_analysis_answer('호칭 보완 모델 응답',what,label,model,resp.text)
                    _save_analysis_answer('호칭 보완 채택·탈락',what,label,model,json.dumps(diagnostics,ensure_ascii=False))
                    observations.extend(parsed)
                except Exception as exc:
                    if self._cancelled(): return frozen
                    _save_analysis_answer('호칭 보완 실패',what+' · 재요청 없음',label,model,type(exc).__name__)
            try:
                diagnostics=[]
                enriched=address_only_merge(frozen,observations,diagnostics)
                _save_analysis_answer('호칭 보완 최종 근거','', 'final','',json.dumps(diagnostics,ensure_ascii=False))
                _save_analysis_answer('호칭 보완 최종 채택',f'{len(enriched)}쌍 · 호칭 {sum(bool(r.get("address")) for r in enriched)}쌍 · 별도 AI 요청 {address_requests}회','final','',json.dumps(enriched,ensure_ascii=False))
                return enriched
            except Exception as exc:
                _save_analysis_answer('호칭 보완 실패','최종 검증 실패 · 기존 말투표 유지','final','',type(exc).__name__)
                return frozen

        results=[]; failed_main=0
        for n,(system,user) in enumerate(self.prompts):
            what='전체 대사 분석' if len(self.prompts)==1 else f'대사 분석 {n+1}/{len(self.prompts)}묶음'
            if self.overview: what='② 말투 '+what.replace('대사 ','')
            result=analyse(system,user,what,self.local_prompts[n] if n<len(self.local_prompts) else None,self.phase3_samples[n] if scene_mode else None)
            if result is None:
                self.done.emit(False,'사용자 취소'); return
            if result: results.append(result)
            else: failed_main+=1
        if results:
            # v2.7.7.0: a pair the samples did not agree on is left open (문맥대로), not forced.
            rows,voted,opened=settle_scene_votes(results,self.phase3_names.values(),genders,phase6_votes) if scene_mode else settle_votes(results)
            # 호칭 as the speaker's gender says it, in the table the user sees too (v2.7.4).
            from ..speech_levels import apply_genders
            if not scene_mode: rows=(_phase2_gender_rows(rows,genders) if getattr(self,'phase2_gender',False) else apply_genders(rows,genders))[:60]
            rows,filled=self._fill_missing(rows,analyse,genders)
            if rows is None:
                self.done.emit(False,'사용자 취소'); return
            if scene_mode:
                try:
                    import json
                    _save_analysis_answer('인물 말투표 최종 판정 근거','', 'final','',json.dumps(phase6_votes,ensure_ascii=False))
                    _save_analysis_answer('인물 말투표 최종 채택',f'{len(rows)}쌍 · 호칭 {sum(bool(r.get("address")) for r in rows)}쌍 · AI 요청 {requests}회','final','',json.dumps(rows,ensure_ascii=False))
                except Exception: pass
            if scene_mode:
                rows=enrich_addresses(rows)
                if self._cancelled():
                    self.done.emit(False,'사용자 취소'); return
            self.done.emit(True,{'rows':rows, 'parts':len(self.prompts),'failed':failed_main,
                                 'errors':errors,'used':sorted(used),
                                 'requests':requests,'conflicts':0,'voted':voted,'filled':filled,'opened':opened})
            return

        # A failed/empty full sample alone is not sufficient evidence; split only now.
        if not self.fallback_prompts:
            self.done.emit(False,' · '.join(dict.fromkeys(errors)) or '유효한 인물 관계 없음')
            return
        grouped={}; conflicts=set(); failed=0; scene_results=[]
        for part_no,(system,user) in enumerate(self.fallback_prompts,1):
            if self._cancelled():
                self.done.emit(False,'사용자 취소'); return
            result=analyse(system,user,('② 말투 ' if self.overview else '')+f'나눠서 분석 {part_no}/{len(self.fallback_prompts)}묶음',
                           self.local_fallback_prompts[part_no-1] if part_no<=len(self.local_fallback_prompts) else None,
                           self.phase3_fallback_samples[part_no-1] if scene_mode else None)
            if result is None:
                self.done.emit(False,'사용자 취소'); return
            if not result:
                failed+=1
                continue
            if scene_mode:
                scene_results.append(result); continue
            for row in result:
                key=(row['speaker'],row['listener'])
                if key not in grouped:
                    grouped[key]=row
                elif (grouped[key]['level'] != row['level']
                      or grouped[key].get('note','') != row.get('note','')):
                    # A relation note can differ in wording even when the level agrees.
                    # Only conflicting speech levels are uncertain.
                    if grouped[key]['level'] != row['level']:
                        conflicts.add(key)
        from ..speech_levels import apply_genders, CONTEXT_LEVEL
        # v2.7.7.0: a pair whose levels conflicted stays in the table as 문맥대로 (호칭 kept).
        if scene_mode:
            rows,voted,opened=settle_scene_votes(scene_results,self.phase3_names.values(),genders,phase6_votes)
        else:
            rows=[dict(row,level=CONTEXT_LEVEL) if key in conflicts else row for key,row in grouped.items()][:60]
            rows=_phase2_gender_rows(rows,genders) if getattr(self,'phase2_gender',False) else apply_genders(rows,genders)
        if not rows:
            self.done.emit(False,' · '.join(dict.fromkeys(errors)) or '확실한 인물 관계 없음')
            return
        rows,filled=self._fill_missing(rows,analyse,genders)
        if rows is None:
            self.done.emit(False,'사용자 취소'); return
        if scene_mode:
            try:
                import json
                _save_analysis_answer('인물 말투표 최종 판정 근거','나눠서 분석','final','',json.dumps(phase6_votes,ensure_ascii=False))
                _save_analysis_answer('인물 말투표 최종 채택',f'{len(rows)}쌍 · 호칭 {sum(bool(r.get("address")) for r in rows)}쌍 · AI 요청 {requests}회','final','',json.dumps(rows,ensure_ascii=False))
            except Exception: pass
        if scene_mode:
            rows=enrich_addresses(rows)
            if self._cancelled():
                self.done.emit(False,'사용자 취소'); return
        self.done.emit(True,{'rows':rows,'parts':len(self.fallback_prompts),
                             'failed':failed,'errors':errors,'used':sorted(used),
                             'requests':requests,'conflicts':voted if scene_mode else len(conflicts),'filled':filled,
                             'opened':opened if scene_mode else [(k[0],k[1],[]) for k in conflicts]})

    def _fill_one(self, item, analyse, genders):
        from ..speech_levels import add_genders
        if self._cancelled():
            return None
        what,(system,user),local=item
        if genders:
            user=add_genders(user,genders)
            if local: local=(local[0],add_genders(local[1],genders))
        try:
            return analyse(system,user,what,local)
        except Exception:
            return []

    def _fill_missing(self, rows, analyse, genders):
        """v2.7.6: main characters the table left out (named often in the book, in no row) are
        asked about once more with dialogue around them only. Rows already in the table stay as
        they are; only pairs it does not have are added. Any failure here keeps the table as it
        was. (None, 0) when the user cancelled.
        v2.7.8.0: switched off - the extra requests made the table slow to build and the
        translation no steadier; a character it misses can be added with [말투 추가]."""
        return rows,0
        if not self.fill:
            return rows,0
        from ..speech_levels import merge_rows, add_genders, apply_genders
        try:
            asks=list(self.fill(rows) or [])
        except Exception:
            return rows,0
        added=0
        try:
            asks=asks+[('again',)]   # marker: the single pass is built after the groups are answered
        except Exception:
            pass
        for item in asks:
            if item==('again',):
                try:
                    more=list(self.fill(rows,True) or [])
                except Exception:
                    more=[]
                for m in more:
                    res=self._fill_one(m,analyse,genders)
                    if res is None:
                        return None,0
                    if res:
                        try:
                            rows,n=merge_rows(rows,apply_genders(res,genders)); added+=n
                        except Exception:
                            pass
                continue
            what,(system,user),local=item
            if self._cancelled():
                return None,0
            if genders:
                user=add_genders(user,genders)
                if local: local=(local[0],add_genders(local[1],genders))
            try:
                res=analyse(system,user,what,local)
            except Exception:
                res=[]
            if res is None:
                return None,0
            if res:
                try:
                    rows,n=merge_rows(rows,apply_genders(res,genders)); added+=n
                except Exception:
                    pass
        return rows,added


class TermExtractThread(QThread):
    """Try configured analysis models in order without changing translation settings."""
    done = Signal(bool, object)
    stage = Signal(str)
    attempt_failed = Signal(str)
    def __init__(self, provider_id, secret, model, endpoint, system, user, cands, parent=None, local_options=None, parse=None, engines=None):
        super().__init__(parent)
        self.engines=list(engines or [(provider_id,secret,model,endpoint,local_options)])
        self.system=system; self.user=user; self.cands=cands; self.parse=parse
        self.known={}   # current glossary (set by the window): its names are bases for the name-phrase guard
        self.lang=''    # source language (set by the window): one-character entries are dropped for Chinese
        self.user_local=''   # English: the same request plus example lines, sent to the local model only
        self.suggestions={}  # English: distinct Korean names proposed for names that got one Korean
    def requestInterruption(self):
        self._cancel_requested=True
        super().requestInterruption()

    def _cancelled(self):
        return getattr(self,'_cancel_requested',False) or self.isInterruptionRequested()

    def run(self):
        if _wait_local_server(self) is None:
            self.done.emit(False,'사용자 취소'); return
        if getattr(self,"expanded_batches",None):
            return self._run_expanded_terms()
        from ..providers.base import TranslationRequest
        errors=[]
        for engine_index,(provider_id,secret,model,endpoint,options) in enumerate(self.engines):
            if self._cancelled():
                self.done.emit(False,'사용자 취소'); return
            try:
                provider=_make_provider(provider_id,endpoint,options)
                self.stage.emit(f'{ENGINE_LABELS.get(provider_id,provider_id)} 요청 중'+(' · 앞 엔진: '+errors[-1][:60] if errors else ''))
                user=self.user_local if (provider_id=='local' and self.user_local and not self.parse) else self.user
                resp=_call_analysis(provider,
                    TranslationRequest(model,self.system,user,timeout=60,purpose='json',cancel=self._cancelled,partial_ok=True),
                    secret,self._cancelled,last=engine_index==len(self.engines)-1,
                    notify=lambda t,pid=provider_id: self.attempt_failed.emit(f'{ENGINE_LABELS.get(pid,pid)} · {t}'))
                if self._cancelled():
                    self.done.emit(False,'사용자 취소'); return
                rep={}
                result=self.parse(resp.text) if self.parse else parse_glossary(resp.text,self.cands,strict=True,known=self.known,report=rep,lang=self.lang)
                if not self.parse and isinstance(result,dict):
                    result=self._repair(provider,model,secret,result,rep)
                    if self._cancelled():
                        self.done.emit(False,'사용자 취소'); return
                if not self.parse and isinstance(result,dict): result=self._local_checks(result,rep)
                self.report=dict(rep,engine=ENGINE_LABELS.get(provider_id,provider_id))
                if rep and rep.get('kept',0)<rep.get('answer',0):
                    _save_analysis_answer('인명·용어 추출', f"모델 답 {rep.get('answer',0)}개 중 {rep.get('kept',0)}개 사용", ENGINE_LABELS.get(provider_id,provider_id), model, resp.text)
                if result:
                    self.done.emit(True,result); return
                errors.append(f'{ENGINE_LABELS.get(provider_id,provider_id)} 유효한 용어 0개')
                self.attempt_failed.emit(f'{ENGINE_LABELS.get(provider_id,provider_id)} · 답은 왔지만 쓸 수 있는 용어 0개'+_answer_excerpt(resp.text))
                _save_analysis_answer('인명·용어 추출', '', ENGINE_LABELS.get(provider_id,provider_id), model, resp.text)
            except Exception as e:
                if self._cancelled():
                    self.done.emit(False,'사용자 취소'); return
                kind=getattr(getattr(e,'kind',None),'value','')
                errors.append(f'{ENGINE_LABELS.get(provider_id,provider_id)} '+(kind+' · ' if kind else '')+str(e)[:120])
                self.attempt_failed.emit(f'{ENGINE_LABELS.get(provider_id,provider_id)} 실패 · '+(kind+' · ' if kind else '')+str(e).strip().replace('\n',' ')[:100])
        self.done.emit(False,'사용자 취소' if self._cancelled() else (' · '.join(errors) or '응답 없음'))


    def _run_expanded_terms(self):
        """Phase 2: same batches and original parser, whole-pool recognition for Chinese.
        One request per batch on success, original engine fallback on failures.
        No AI review, no repair/re-extraction stage for CJK. Keep the same provider
        instance across batches (particularly the Ollama context allocation).
        """
        from ..providers.base import TranslationRequest
        from ..term_extraction import drop_name_phrases
        batches=self.expanded_batches
        all_candidates=list(dict(kv for group,_,_,_ in batches for kv in group).items())
        aliases={}
        if self.lang=='zh':
            from ..zh_variants import to_simplified
            all_candidates,aliases=_phase2_aliases(all_candidates,to_simplified)
        out={}; totals={}; failed=[]; used=[]; providers={}; requests=0
        for number,(cands,system,user,user_local) in enumerate(batches,1):
            what=f'인명·용어 추출 {number}/{len(batches)}묶음'
            errors=[]; ok=False
            for engine_index,(provider_id,secret,model,endpoint,options) in enumerate(self.engines):
                if self._cancelled():
                    self.done.emit(False,'사용자 취소'); return
                label=ENGINE_LABELS.get(provider_id,provider_id)
                self.stage.emit(f'{what} · {label} 요청 중'+(' · 앞 엔진: '+errors[-1][:60] if errors else ''))
                try:
                    if engine_index not in providers:
                        providers[engine_index]=_make_provider(provider_id,endpoint,options)
                    provider=providers[engine_index]
                    prompt=user_local if provider_id=='local' and user_local else user
                    requests+=1
                    resp=_call_analysis(provider,
                        TranslationRequest(model,system,prompt,timeout=60,purpose='json',cancel=self._cancelled,
                                           max_output=3072,partial_ok=True),secret,self._cancelled,
                        last=engine_index==len(self.engines)-1,
                        notify=lambda t,w=what,l=label: self.attempt_failed.emit(f'{w} · {l} · {t}'))
                    if self._cancelled():
                        self.done.emit(False,'사용자 취소'); return
                    rep={}
                    # All actual candidates can be recognized even if a different batch
                    # supplies their full name. Unambiguous script aliases map to the source.
                    result=parse_glossary(resp.text,all_candidates if self.lang=='zh' else cands,strict=True,known=self.known,report=rep,lang=self.lang)
                    result=self._repair(provider,model,secret,result,rep)  # original CJK branch: no request
                    # The original parser permits full-name expansions of fragments. Only keep
                    # expansions actually present in this book (literal check, not an AI review).
                    mapped={a:b for a,b in result.items() if a not in aliases}
                    for a,b in result.items():
                        if a in aliases: mapped.setdefault(aliases[a],b)
                    absent=sum(a not in self.expanded_source for a in mapped)
                    result={a:b for a,b in mapped.items() if a in self.expanded_source}
                    rep['not_candidate']=rep.get('not_candidate',0)+absent
                    for k,v in rep.items():
                        if isinstance(v,int): totals[k]=totals.get(k,0)+v
                    for a,b in result.items(): out.setdefault(a,b)
                    if label not in used: used.append(label)
                    try:
                        _save_analysis_answer('인명·용어 추출',f'{what} · 후보 {len(cands)}개 · 응답 {rep.get("answer",0)}개 · 채택 {len(result)}개',label,model,resp.text)
                    except Exception: pass  # diagnostics must not repeat a successful request
                    ok=True  # an empty, valid JSON answer is not an error
                    break
                except Exception as e:
                    if self._cancelled():
                        self.done.emit(False,'사용자 취소'); return
                    kind=getattr(getattr(e,'kind',None),'value','') or type(e).__name__
                    detail=f'{label} {kind} · {str(e).strip()[:100]}'
                    errors.append(detail); self.attempt_failed.emit(f'{what} · {detail}')
            if not ok:
                failed.append(number)
                self.attempt_failed.emit(f'{what} · 분석 실패 · 다른 묶음의 정상 결과는 유지')
        if self._cancelled():
            self.done.emit(False,'사용자 취소'); return
        # The original phrase filter is applied to the merged result as well as each
        # individual batch, so splitting cannot hide a longer name in another batch.
        kept=drop_name_phrases(out,self.known)
        if self.lang=='zh' and len(self.expanded_source)>=200_000:
            from ..phase3_detection import drop_attached_narration
            kept=drop_attached_narration(kept,self.known,self.expanded_source)
        totals['phrase']=totals.get('phrase',0)+len(out)-len(kept)
        kept=self._local_checks(kept,totals)
        totals['kept']=len(kept)-totals.get('given',0)
        self.report=dict(totals,engine=' / '.join(used),requests=requests,failed_batches=failed,batches=len(batches))
        self.stage.emit(f'인명·용어 추출 완료 · {len(kept)}개 · AI 요청 {requests}회'+(f' · 실패 묶음 {len(failed)}개' if failed else ''))
        if kept:
            self.done.emit(True,kept)
        else:
            self.done.emit(False,'유효한 인명·용어 없음'+(f' · 실패 묶음 {len(failed)}/{len(batches)}' if failed else ''))

    def _local_checks(self, result, rep):
        """v2.7.9.6: leave out pieces of longer words (龍號 in 天龍號) and renderings that keep
        the plain reading of a word the language pack translates by meaning (喪屍領主 →
        상시령주, pack 喪屍 = 좀비). Local and fast; Chinese/Japanese only."""
        try:
            from ..term_checks import filter_terms
            kept,frag,raw=filter_terms(result,getattr(self,'check_source','') or '',self.lang,
                                       getattr(self,'check_pack',{}) or {},dict(self.known or {}))
        except Exception:
            return result
        if frag:
            rep['fragment']=rep.get('fragment',0)+len(frag)
            rep.setdefault('fragment_examples',{}).update(frag)
        if raw:
            rep['raw_reading']=rep.get('raw_reading',0)+len(raw)
            rep.setdefault('raw_examples',{}).update(raw)
        if 'kept' in rep: rep['kept']=max(0,rep['kept']-len(frag)-len(raw))
        try:
            # v2.8.0.0: a person this book mostly calls by the given name (薛知曉 -> 知曉) also
            # gets that name as an entry, read the same way (설지효 -> 지효).
            from ..term_checks import given_name_entries
            given=given_name_entries(kept,getattr(self,'check_source','') or '',self.lang,self.known)
        except Exception:
            given={}
        if given:
            kept=dict(kept); kept.update(given)
            rep['given']=rep.get('given',0)+len(given)
            rep.setdefault('given_examples',{}).update(given)
        return kept

    def _repair(self, provider, model, secret, result, rep):
        """English: one more short request for names that came back half converted (엠ily)
        or with one Korean name for two spellings (Susan · Suzanne -> 수잔). A half-converted
        name that is still wrong afterwards is left out (v2.5.5: it would force "엠ily" into
        every sentence; the translation writes the name from context instead); the proposals
        for colliding names are only offered in the 한글 이름 겹침 window.
        Other languages: half-converted renderings are left out (Latin letters the source
        itself has, 阿Q -> 아Q, are not half converted and are kept)."""
        from ..providers.base import TranslationRequest
        from ..term_extraction import korean_collisions, repair_prompt, parse_glossary, valid_rendering
        half=dict(rep.get('half_entries') or {})
        result=dict(result)
        if half: rep['half_dropped']=0
        if self.lang!='en':
            if half: rep['half_dropped']=len([k for k in half if k not in result])
            return result
        latin=lambda x: bool(re.fullmatch(r"[^\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3]+",x))
        merged={**self.known,**result}
        groups=[(k,srcs) for k,srcs in korean_collisions(merged,list(result)) if all(latin(x) for x in srcs)]
        if not half and not groups:
            return result
        fixed={x:merged[x] for _,srcs in groups for x in srcs if x in self.known}
        system,user=repair_prompt(half,groups,fixed)
        ans={}
        try:
            names=list(half)+[x for _,srcs in groups for x in srcs]
            resp=_call_until_cancelled(provider,
                TranslationRequest(model,system,user,timeout=60,purpose='json',cancel=self._cancelled,partial_ok=True),
                secret,self._cancelled)
            ans=parse_glossary(resp.text,[(x,1) for x in names],lang='en')
        except Exception:
            ans={}
        fixed_half=0
        for k,v in half.items():
            if k in ans and valid_rendering(k,ans[k]):
                result[k]=ans[k]; fixed_half+=1
            elif k not in result:
                rep['half_dropped']=rep.get('half_dropped',0)+1   # still 엠ily: left out, not shown red
        taken=set(v for k,v in {**self.known,**result}.items())
        for ko,srcs in groups:
            proposal={x:ans[x] for x in srcs if x not in fixed and x in ans and valid_rendering(x,ans[x])}
            final={x:proposal.get(x,merged[x]) for x in srcs}
            others=taken-{merged[x] for x in srcs}
            if len(set(final.values()))==len(srcs) and not (set(proposal.values()) & others):
                self.suggestions.update({x:v for x,v in proposal.items() if v!=merged[x]})
        rep['repair']={'half':len(half),'half_fixed':fixed_half,'groups':len(groups),'suggested':len(self.suggestions)}
        return result


# The main button while an automatic speech table runs before a translation (v2.7.51).
SPEECH_SKIP_CAPTION = '말투표 건너뛰기'
SPEECH_SKIP_TIP = ('누르면 말투표를 기다리지 않고 바로 번역을 시작합니다.\n'
                   '말투표는 나중에 인물 말투 탭의 [말투표 자동 생성]으로 만들 수 있습니다.')


class ElidedLabel(QLabel):
    """One line that never runs past its box: a long text gets '…' (the whole text in the
    tooltip). The width left for the text excludes the box's padding and border (v2.5.8: the
    end of a long path was cut off without '…' inside a padded card)."""
    PAD = 26   # card padding + border on both sides, with a little room
    def __init__(self,text='',parent=None,mode=Qt.ElideMiddle):
        super().__init__('',parent)
        self._full_text=text; self._mode=mode; self._tip=None
        self.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        self.setText(text)
    def setTip(self,tip):
        """A tooltip of its own (None: the whole text, as usual); kept when the label is resized."""
        self._tip=tip or None; self.setToolTip(self._tip or self._full_text)
    def setText(self,text):
        self._full_text=str(text);self.setToolTip(self._tip or self._full_text)
        room=max(1,self.width()-(self.PAD if self.styleSheet() else 4))
        super().setText(self.fontMetrics().elidedText(self._full_text,self._mode,room))
    def text(self):return self._full_text
    def resizeEvent(self,event):
        super().resizeEvent(event);self.setText(self._full_text)

class BottomWidthLabel(ElidedLabel):
    """One-line readout: prefer actual text, but never force the row to wrap."""
    PAD = 6
    def __init__(self,text='',parent=None,preferred=None,minimum=0,maximum=320):
        self._preferred_width=preferred
        self._minimum_width=minimum
        self._maximum_width=maximum
        super().__init__(text,parent,mode=Qt.ElideRight if preferred is None else Qt.ElideMiddle)
        self.setSizePolicy(QSizePolicy.Preferred,QSizePolicy.Preferred)
        self.setMinimumWidth(minimum)
        self.setMaximumWidth(maximum)

    def sizeHint(self):
        hint=super().sizeHint()
        width=self._preferred_width
        if width is None:
            width=self.fontMetrics().horizontalAdvance(getattr(self,'_full_text',''))+self.PAD+6 if getattr(self,'_full_text','') else 0
        hint.setWidth(max(self._minimum_width,min(self._maximum_width,width)))
        return hint

    def minimumSizeHint(self):
        hint=super().minimumSizeHint()
        width=self._minimum_width
        if not width and getattr(self,'_full_text',''):
            width=min(100,self.fontMetrics().horizontalAdvance(self._full_text)+self.PAD)
        hint.setWidth(width)
        return hint

    def setText(self,text):
        self._full_text=str(text); self.setToolTip(self._full_text)
        room=max(1,self.width()-self.PAD)
        shown=self._full_text
        if self.fontMetrics().horizontalAdvance(shown)>room:
            compact=shown.replace('남은 예상 약 ', '남은 약 ').replace('미번역 재시도 남은 약 ', '재시도 약 ')
            if self.fontMetrics().horizontalAdvance(compact)>room:
                compact=compact.replace(' · 남은 약 ', ' · 남은 ').replace(' 청크 · ', ' · ')
            shown=compact
        QLabel.setText(self,self.fontMetrics().elidedText(shown,self._mode,room))
        self.updateGeometry()


class StatusLabel(BottomWidthLabel):
    """The status line. While a job runs its text is shown in the roomier line above."""
    shown=None      # called after every change
    def minimumSizeHint(self):      # shortened, never a reason for the window to grow
        hint=super().minimumSizeHint(); hint.setWidth(0); return hint
    def setText(self,text):
        super().setText(text)
        if self.shown is not None: self.shown()


class TimeLabel(BottomWidthLabel):
    """경과 · 남은 예상. Where the whole line does not fit, the same figures in fewer words."""
    def minimumSizeHint(self):
        hint=super().minimumSizeHint(); hint.setWidth(0); return hint
    def _short(self) -> str:
        t=self._full_text.replace('미번역 재시도 남은 예상 약','재시도 남은').replace('남은 예상 약','남은')
        return t.removeprefix('경과 ').removeprefix('걸린 시간 ')
    def setText(self,text):
        super().setText(text)
        fits=lambda t:self.fontMetrics().horizontalAdvance(t)<=max(1,self.width()-self.PAD)
        if not fits(self._full_text): QLabel.setText(self,self._short() if fits(self._short()) else self.fontMetrics().elidedText(self._short(),Qt.ElideRight,max(1,self.width()-self.PAD)))


class StartButton(QPushButton):
    """[번역 시작 / 계속]: filled when it starts the work, red outline when it stops it."""
    STOPS=('번역 중지','자동 재개 취소')
    def __init__(self,text=''):
        super().__init__(); self.setText(text)
    def setText(self,text):
        super().setText(text)
        role='go' if text=='번역 시작 / 계속' else 'stop' if text in self.STOPS else 'other'
        if self.property('role')!=role:
            self.setProperty('role',role); self.style().unpolish(self); self.style().polish(self)


class ResponsiveBottomBar(QWidget):
    """A single horizontal row at every supported window width: [bar][42.0%] at the very left,
    texts, buttons. v2.9.0.0: nothing stands left of the bar and its length follows the window
    width only, so no caption, file name or time can push or squeeze it (it used to jump)."""
    def __init__(self,parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Fixed)
        self.left=QHBoxLayout(); self.right=QHBoxLayout()
        for group in (self.left,self.right):
            group.setContentsMargins(0,0,0,0); group.setSpacing(4)
        self.left.setSpacing(10)
        self._box=QHBoxLayout(self)
        self._box.setContentsMargins(0,0,0,0); self._box.setSpacing(8)
        self._box.addLayout(self.left,1); self._box.addLayout(self.right)
        self._box.setAlignment(self.right,Qt.AlignRight)
        self.bars=(); self.percent=None; self.time=None

    def bind(self,bars,percent,status,time_label):
        self.bars=bars; self.percent=percent; self.time=time_label
        for b in bars: self.left.addWidget(b)
        percent.setFixedWidth(50); self.left.addWidget(percent)
        self.left.addWidget(status); self.left.addWidget(time_label); self.left.addStretch(1)

    def _fit(self):
        from .busy_bar import PREFERRED_BAR_WIDTH, MIN_BAR_WIDTH
        n=max(MIN_BAR_WIDTH,min(PREFERRED_BAR_WIDTH,PREFERRED_BAR_WIDTH-(980-self.width())//3))
        for b in self.bars:
            if b.width()!=n: b.setFixedWidth(n)

    def resizeEvent(self,event):
        super().resizeEvent(event); self._fit()


class SideMenu(QWidget):
    """The pages of the window as a column of icons at the left (v2.9.0.0), in place of the tab
    row. It only mirrors the QTabWidget: names, counts and the current page all come from it."""
    ICONS=('doc','list','log','todo','lang','memo','book','talk')
    SHORT={'원문':'원문·결과','상태 / 오류 기록':'진행 기록'}
    def __init__(self,tabs):
        super().__init__(); self.tabs=tabs; self.alerts={}; self.help={}; self.setObjectName('sideMenu'); self.setAttribute(Qt.WA_StyledBackground)
        self.setFixedWidth(88); v=QVBoxLayout(self); v.setContentsMargins(6,10,6,10); v.setSpacing(4)
        self.group=QButtonGroup(self); self.items=[]
        for i,name in enumerate(self.ICONS):
            b=QToolButton(); b.setObjectName('sideItem'); b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon); b.setCheckable(True)
            b.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Fixed); b.clicked.connect(lambda _=False,n=i:tabs.setCurrentIndex(n))
            self.group.addButton(b,i); self.items.append(b); v.addWidget(b)
        v.addStretch(1); tabs.tabBar().hide(); tabs.currentChanged.connect(self._current); self.refresh(); self._current(tabs.currentIndex())
    def _current(self,i):
        if 0<=i<len(self.items): self.items[i].setChecked(True)
    def set_alert(self,page,count):
        """A red number: something is left on that page."""
        i=self.tabs.indexOf(page)
        if self.alerts.get(i,0)!=count: self.alerts[i]=count; self.refresh()
    def refresh(self):
        from PySide6.QtCore import QSize
        for i,b in enumerate(self.items):
            full=self.tabs.tabText(i); m=re.search(r' \((\d+)\)$',full); name=full[:m.start()] if m else full
            alert=self.alerts.get(i,0); n=alert or (int(m[1]) if m else 0)
            b.setText(self.SHORT.get(name,name)); note=self.help.get(self.ICONS[i])
            b.setToolTip(full+(f' · 남은 곳 {alert:,}개' if alert else '')+('\n'+note.text() if note is not None and note.text() else ''))
            ic,width=theme.counted_icon(self.ICONS[i],n,bool(alert),b.font(),max(2.0,self.devicePixelRatioF())) if n else (theme.icon(self.ICONS[i]),24)
            b.setIcon(ic); b.setIconSize(QSize(width,24))


class PageTabs(QTabWidget):
    menu=None
    def setTabText(self,index,text):
        super().setTabText(index,text)
        if self.menu is not None: self.menu.refresh()


# Phase 2: bounded source coverage and unambiguous script aliases. No additional AI calls.
def _phase2_candidates(text, lang, finder=None):
    from collections import Counter
    finder = finder or term_candidates
    base = list(dict(finder(text, lang, limit=500)).items())
    if lang != 'zh' or len(text) < 200_000:
        return base
    # Keep the original top 300, distribute the remainder over actual source windows.
    # Up to 8 x 120k characters; do not rescan the entire book once per region.
    result = dict(base[:300]); n = len(text)
    windows = []
    parts=min(8,max(2,n//120_000)); width=min(120_000,n//parts)
    for i in range(parts):
        start = (n-width)*i//(parts-1)
        end = start+width
        windows.append(text[start:end])
    # Explicit recurring speakers are proposals only, never auto-confirmed names.
    verb=r'(?:笑道|說道|说道|問道|问道|答道|回道|叫道|低聲道|低声道|冷聲道|冷声道|道)'
    before=re.compile(r'(?:^|[。！？!?；;\n\r])\s*([一-龥]{2,6}?)'+verb+r'\s*[：:]\s*[“「『"]',re.M)
    after=re.compile(r'[”」』"]\s*[，,]?\s*([一-龥]{2,6}?)'+verb+r'\s*[。！？!?；;，,\n]')
    hits=Counter(m.group(1) for w in windows for p in (before,after) for m in p.finditer(w))
    from ..term_extraction import is_not_name
    added=0
    for key,count in hits.most_common():
        if count<3 or added>=40 or len(result)>=500: break
        if key not in result and not is_not_name(key):
            result[key]=text.count(key); added+=1
    local=[list(dict(finder(w,lang,limit=60)).items()) for w in windows]
    # Round-robin by local rank: late regions cannot be crowded out by early regions.
    for rank in range(max(map(len,local),default=0)):
        for rows in local:
            if len(result)>=500: break
            if rank<len(rows):
                key,count=rows[rank]
                if key not in result: result[key]=text.count(key)
        if len(result)>=500: break
    for key,count in base:
        if len(result)>=500: break
        result.setdefault(key,count)
    return list(result.items())


def _phase2_contexts(text,cands):
    # One example per candidate as in Phase 1, but choose a better actual occurrence.
    # Do not double every input's length. No full-novel normalization or AI here.
    out={}; n=len(text)
    for key,_ in cands:
        if not key or key in out: continue
        positions=set()
        for j in range(3):
            i=text.find(key,n*j//3,n*(j+1)//3)
            if i>=0: positions.add(i)
        if not positions:
            i=text.find(key)
            if i<0: continue
            positions.add(i)
        def quality(i):
            tail=text[i+len(key):i+len(key)+8]
            sample=text[max(0,i-18):min(n,i+len(key)+18)]
            return (bool(re.match(r'(?:說|说|問|问|答|笑道|冷聲|冷声|道[：:])',tail)),
                    bool(re.search(r'[“”「」『』：:]',sample)),len(sample),-i)
        i=max(positions,key=quality)
        out[key]=re.sub(r'\s+',' ',text[max(0,i-18):min(n,i+len(key)+18)]).strip()
    return out


def _phase2_aliases(cands, normalize):
    originals=dict(cands); groups={}
    for key in originals:
        groups.setdefault(normalize(key),set()).add(key)
    aliases={key:next(iter(values)) for key,values in groups.items()
             if len(values)==1 and key not in originals}
    allowed=list(originals.items())+[(k,originals[v]) for k,v in aliases.items()]
    return allowed,aliases


def _phase2_gender_rows(rows,genders):
    # Existing speaker-based correction, plus fail-open contextual address for unknown
    # genders. Do not guess that a speaker is female just because the model wrote 언니.
    from ..speech_levels import address_for_gender, speaker_gender
    result=[]; genders=dict(genders or {})
    for row in rows:
        r=dict(row); a=str(r.get('address') or '').strip()
        sp=r.get('speaker'); li=r.get('listener')
        # Do not infer a gender from a newly guessed relationship note.
        g=speaker_gender(sp,'',genders)
        m=re.search(r'(오라버니|언니님|오빠님|누나님|언니|오빠|누나|누님|형님|형)$',a)
        if not m:
            if g!='female' and '언니' in a: r['address']=''
            result.append(r); continue
        word=m.group(1); head=a[:m.start()]
        if any(c in a for c in ('/','·','|','→')):
            r['address']=''; result.append(r); continue
        if word in ('언니님','오빠님','누나님'):
            word=word[:-1]; a=head+word
        if word in ('형','형님') and head and not head.endswith(' '):
            if g!='female' and '언니' in a: r['address']=''
            result.append(r); continue  # 사형, 의형, etc. are titles, not kinship
        listener=genders.get(li,'')
        target='female' if word in ('언니','누나','누님') else 'male'
        if listener in ('male','female') and listener!=target:
            r['address']=''
        elif g not in ('male','female'):
            r['address']=''  # no unsupported gendered fixed address
        elif g=='male' and a.endswith('새언니'):
            r['address']=''  # not the older-sister meaning; leave the source to decide
        else:
            r['address']=address_for_gender(a,g)
        if g=='male' and '언니' in r.get('address',''): r['address']=''
        result.append(r)
    return result


def _phase2_speech_prompt(user):
    # One concise clarification in the existing analysis request only.
    return user.replace('[OUTPUT]', 'Address: identify the actual speaker and listener, not a third person mentioned. '
                        'For an actual older-sister kinship or familiar address use 누나/누님 for a male speaker and 언니 for a female speaker. '
                        'For an actual older-brother address use 형/형님 for a male speaker and 오빠/오라버니 for a female speaker. '
                        'Do not invent kinship from age alone. Leave the address empty if its meaning or the speaker\'s gender is unclear.\n\n[OUTPUT]',1)


from PySide6.QtWidgets import QStyledItemDelegate
from PySide6.QtGui import QKeySequence


class _TableHistoryDelegate(theme.RowDelegate):
    def __init__(self,table):
        super().__init__(table); self.table=table

    def setModelData(self,editor,model,index):
        # v2.7.9.6: a source typed by hand that another row of the 확정 용어집 already has is
        # not committed; the user is shown the existing row and can fix that one instead.
        if self.table.kind=='terms' and index.column()==0:
            try:
                typed=(editor.text() if hasattr(editor,'text') else '').strip()
                old=(index.data() or '').strip()
                if typed and typed!=old and self.table.owner._term_source_taken(index.row(),typed): return
            except Exception:
                pass
        before=self.table.capture() if self.table.history_editable() else None
        super().setModelData(editor,model,index)
        # This replaces the original commitData->rename connection, preserving one
        # synchronous rename, so undo includes any dependent speech-table renames.
        if self.table.kind=='terms': self.table.owner._term_user_committed()
        if before is not None: self.table.record(before)


PAGE_MARGINS=(12,11,12,11)      # every page starts on the same line as the cards above and below


class HistoryTable(QTableWidget):
    """Table-local edit history; no cross-book or stale automatic-data restoration."""
    def __init__(self,owner,kind,columns):
        super().__init__(0,columns,owner)
        self.owner=owner; self.kind=kind; self._undo=[]; self._redo=[]
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setItemDelegate(_TableHistoryDelegate(self))

    def history_editable(self):
        return self.isEnabled() and self.editTriggers()!=QAbstractItemView.NoEditTriggers

    def _scope(self):
        o=self.owner
        return (getattr(o,'input_mode',None),getattr(o,'source_path',None),
                getattr(o,'batch_root',None),getattr(o,'_batch_scope',None),
                getattr(getattr(getattr(o,'pm',None),'active',None),'id',None),
                getattr(o,'source_text',None))

    def _state(self):
        rows=[]
        for r in range(self.rowCount()):
            cells=[]
            for c in range(self.columnCount()):
                combo=self.cellWidget(r,c) if self.kind=='speech' and c==2 else None
                item=self.item(r,c)
                cells.append(combo.currentText() if combo else item.text() if item else '')
            rows.append(tuple(cells))
        o=self.owner
        if self.kind=='terms':
            return (tuple(rows),tuple(sorted(getattr(o,'_term_locks',{}).items())))
        return (tuple(rows),bool(getattr(o,'_speech_done_saved',False)),frozenset(getattr(o,'_speech_tried',set())))

    def capture(self):
        other=getattr(self.owner,'speech_table',None) if self.kind=='terms' else None
        return self._scope(),self._state(),other._state() if isinstance(other,HistoryTable) else None

    def record(self,before):
        if before is None: return
        after=self.capture()
        if before[0]!=after[0] or before[1:]==after[1:]: return
        if self._undo:
            prev,expected=self._undo[-1]
            if expected[:2]!=before[:2] or (prev[2]!=expected[2] and expected[2]!=before[2]):
                self._undo.clear()
        self._undo.append((before,after)); del self._undo[:-40]; self._redo.clear()

    def _restore(self,state):
        o=self.owner; rows=state[0]
        blocked=self.blockSignals(True); updates=self.updatesEnabled(); self.setUpdatesEnabled(False)
        old_internal=getattr(o,'_term_internal_edit',False); old_mark=getattr(o,'_marking_terms',False)
        try:
            if self.kind=='terms':
                o._term_internal_edit=True; o._marking_terms=True
                self.setRowCount(0)
                for row in rows:
                    i=self.rowCount(); self.insertRow(i)
                    for c,value in enumerate(row): self.setItem(i,c,QTableWidgetItem(value))
                o._term_locks=dict(state[1]); o._term_seen=o._terms()
                o._marking_terms=old_mark; o._mark_suspicious_terms(); o._update_terms_tab_title()
            else:
                self.setRowCount(0)
                for row in rows:
                    o._add_speech_row(dict(zip(('speaker','listener','level','address','note'),row)))
                o._speech_done_saved=state[1]; o._speech_tried=set(state[2])
                o._update_speech_tab_title()
        finally:
            o._term_internal_edit=old_internal; o._marking_terms=old_mark
            self.blockSignals(blocked); self.setUpdatesEnabled(updates)

    def apply_history(self,redo=False):
        if not self.history_editable(): return
        stack=self._redo if redo else self._undo
        dest=self._undo if redo else self._redo
        if not stack: return
        before,after=stack[-1]; expected,target=(before,after) if redo else (after,before)
        now=self.capture()
        if now[:2]!=expected[:2]:
            # A new source, regeneration, import, or other automatic modification
            # invalidates stale snapshots. Never overwrite that newer information.
            self._undo.clear(); self._redo.clear(); return
        linked=before[2]!=after[2]
        if linked and now[2]!=expected[2]:
            self.owner.status.setText('연결된 인물 말투표가 변경되어 이 용어 편집은 되돌릴 수 없습니다.'); return
        self._restore(target[1])
        if linked and target[2] is not None: self.owner.speech_table._restore(target[2])
        stack.pop(); dest.append((before,after))
        self.owner._save_workspace()
        self.owner.status.setText(('다시 실행' if redo else '실행 취소')+' · '+('확정 용어집' if self.kind=='terms' else '인물 말투표'))

    def record_combo(self,combo):
        previous=combo.property('_history_level'); current=combo.currentText()
        combo.setProperty('_history_level',current)
        if not self.history_editable() or previous is None or previous==current: return
        row=next((r for r in range(self.rowCount()) if self.cellWidget(r,2) is combo),None)
        if row is None: return
        scope,state,linked=self.capture(); rows=list(state[0]); cells=list(rows[row]); cells[2]=str(previous); rows[row]=tuple(cells)
        self.record((scope,(tuple(rows),*state[1:]),linked))

    def _shortcut(self,event):
        keys=QKeySequence.StandardKey
        if event.matches(keys.SelectAll): self.selectAll(); return True
        if (event.matches(keys.Redo) or (event.key()==Qt.Key_Z and event.modifiers()==(Qt.ControlModifier|Qt.ShiftModifier))
                or (event.key()==Qt.Key_Y and event.modifiers()==Qt.ControlModifier)):
            self.apply_history(True); return True
        if event.matches(keys.Undo): self.apply_history(); return True
        if event.key()==Qt.Key_Delete and event.modifiers()==Qt.NoModifier:
            if self.history_editable():
                if self.kind=='terms': self.owner._delete_term_rows()
                else: self.owner._delete_speech_rows()
            return True
        return False

    def keyPressEvent(self,event):
        if self.state()!=QAbstractItemView.EditingState and self._shortcut(event): event.accept(); return
        super().keyPressEvent(event)

    def eventFilter(self,obj,event):
        if isinstance(obj,QComboBox) and event.type()==QEvent.KeyPress and not obj.view().isVisible():
            if event.key()==Qt.Key_Delete and event.modifiers()==Qt.NoModifier and self.history_editable() and not self.selectedIndexes():
                row=next((r for r in range(self.rowCount()) if self.cellWidget(r,2) is obj),None)
                if row is not None: self.setCurrentCell(row,2)
            if self._shortcut(event): event.accept(); return True
        return super().eventFilter(obj,event)


class FitComboBox(QComboBox):
    """A combo box that is always wide enough for its longest item. With the window's
    style sheet (QComboBox padding) Qt leaves the drop-down arrow out of the size it asks for,
    so on Windows the end of an item was cut off ("각 파일 독립 작품 (기"). The width is
    measured with the font the box really uses, plus the arrow and padding."""
    def _fit_width(self) -> int:
        fm=self.fontMetrics()
        text=max((fm.horizontalAdvance(self.itemText(i)) for i in range(self.count())),default=0)
        arrow=18
        try:
            from PySide6.QtWidgets import QStyleOptionComboBox, QStyle
            opt=QStyleOptionComboBox(); self.initStyleOption(opt)
            arrow=max(arrow,self.style().subControlRect(QStyle.CC_ComboBox,opt,QStyle.SC_ComboBoxArrow,self).width())
        except Exception:
            pass
        return text+arrow+30   # padding, frame and a little room
    def sizeHint(self):
        s=super().sizeHint(); s.setWidth(max(s.width(),self._fit_width())); return s
    def minimumSizeHint(self):
        s=super().minimumSizeHint(); s.setWidth(max(s.width(),self._fit_width())); return s

class FitNoWheelCombo(FitComboBox):
    """Wide enough for its longest item and never changed by the mouse wheel (v2.7.8.0)."""
    def wheelEvent(self, event):
        event.ignore()


class NoChainTextEdit(QPlainTextEdit):
    """A text box inside a scrolling tab: the mouse wheel scrolls only the box, never the
    whole tab when the box reaches its end (which hid the options above it)."""
    def wheelEvent(self, event):
        super().wheelEvent(event); event.accept()


class WheelGuard(QObject):
    """A combo box in a scrolling tab ignores the wheel unless it has focus, so scrolling
    the tab never changes a setting by accident (the wheel goes on to scroll the tab)."""
    def eventFilter(self, obj, event):
        if event.type()==QEvent.Wheel and isinstance(obj, QComboBox) and not obj.hasFocus():
            event.ignore(); return True
        return False



class SortableHeaderGuard(QObject):
    """v2.7.7.0: on a table header, only the sortable columns take clicks (hand cursor);
    the others ignore presses, so Qt never moves the sort arrow onto them."""
    def __init__(self, header, columns, parent=None):
        super().__init__(parent); self.header=header; self.columns=set(columns)
    def eventFilter(self, obj, event):
        try:
            t=event.type()
            if t in (QEvent.MouseMove, QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick):
                col=self.header.logicalIndexAt(event.position().toPoint())
                ok=col in self.columns
                if t==QEvent.MouseMove:
                    obj.setCursor(Qt.PointingHandCursor if ok else Qt.ArrowCursor)
                    return False
                return not ok
            if t==QEvent.Leave:
                obj.unsetCursor()
        except Exception:
            pass
        return False


class DbCheckThread(QThread):
    """Full check of the translation DB in the background (v2.7.0). Read-only, so a
    translation started meanwhile is not disturbed. done(ok, detail): (True,'') sound;
    (False, what is wrong) damaged; (False,'') not finished (closed, locked, missing)."""
    done=Signal(bool,str)

    def __init__(self, path, parent=None):
        super().__init__(parent); self.path=Path(path); self._cons=[]; self._cancelled=False

    def cancel(self):
        self._cancelled=True
        for con in list(self._cons):
            try: con.interrupt()
            except Exception: pass

    def run(self):
        try:
            ok,detail=check_integrity(self.path,self._cons)
        except Exception:
            ok,detail=False,''
        if self._cancelled:
            ok,detail=False,''
        self.done.emit(bool(ok),'' if ok else str(detail))

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        from .. import APP_NAME, VERSION_LABEL
        from .about_dialog import app_icon
        self.setWindowTitle(f'{APP_NAME} {VERSION_LABEL}'); self.setWindowIcon(app_icon())
        self.setAcceptDrops(True)   # drop a TXT file or a folder anywhere on the window
        from .tooltips import install as _install_tooltips
        _install_tooltips()   # long hover texts are shown wrapped (every window of the app)
        self.resize(1120,780)
        self.pm=ProfileManager()
        if getattr(self.pm,'load_errors',None):
            QTimer.singleShot(0,lambda: QMessageBox.warning(self,'언어 프로필 읽기 실패',
                'profiles 폴더의 다음 파일을 읽지 못해 그 언어는 이번에 쓸 수 없습니다. 고친 곳의 쉼표·따옴표·괄호를 확인하거나, '
                '내려받은 압축 파일의 원래 파일로 되돌리세요.\n\n'+'\n'.join(self.pm.load_errors)+
                '\n\n번역 방식을 바꾸고 싶다면 파일을 고치는 대신 언어별 설정 탭의 "내 번역 지침"을 쓰세요.'))
        self.content_kind=canonical_kind(load_json(CONFIG_DIR/'app.json').get('content_kind'))
        self.source_path: Path|None=None
        self.source_text=''; self.source_bytes=b''; self.paragraphs=[]; self.chunks=[]
        self.input_mode='none'              # none | single | folder
        self.batch_root: Path|None=None
        self.batch_files: list[Path]=[]
        self.batch_index=-1
        self.batch_results: dict[str,tuple[str,str,int]]={}
        self.batch_context=''
        self.batch_excluded: set[str]=set()
        self.batch_selection: list[Path]|None=None   # several TXT files dropped together (instead of a whole folder)
        # One output folder for every result of the app (not per book): saved app-wide.
        self.custom_output_dir: Path|None=self._load_output_setting()
        self._output_fallback: Path|None=None   # safe folder for one run when the output folder is not writable
        self.last_result_path: Path|None=None
        self.workspace_store=WorkspaceStore(DATA_DIR/'workspaces.json')
        self.secret_store=SecretStore(DATA_DIR/'secrets.bin')
        _loaded_secrets=self.secret_store.load()
        self.secrets=normalize_secret_payload(_loaded_secrets)
        if self.secrets != _loaded_secrets and not self.secret_store.last_error:
            try:
                self.secret_store.save(self.secrets)
            except Exception:
                pass
        self._eta_src=''; self._eta_hist=[]
        self.worker=None; self._close_after_worker=False; self._stop_batch=False; self._completion_message=''; self._last_worker_status=''; self._force_restart=False
        # Unattended run: temporary pauses are resumed automatically, hopeless files are skipped.
        self._pending_pause=''; self._auto_resumes={}; self._resume_left=0; self._resume_reason=''
        # True from a job's start to its real end (auto-resume countdowns, untranslated retries
        # and the files of a folder run included); read by _job_busy (v2.6.1).
        self._job_active=False
        self._batch_retry_pending=False; self._last_leftover=0; self._last_retry_left=0; self._last_failed=0; self._retry_rounds=0; self._main_report=''
        self._reset_batch_retry_state()
        self._resume_timer=QTimer(self); self._resume_timer.setInterval(1000); self._resume_timer.timeout.connect(self._resume_tick)
        # Translation DB health (v2.7.0): a damage error met anywhere is repaired once no job runs.
        self._db_guard_timer=QTimer(self); self._db_guard_timer.setInterval(3000); self._db_guard_timer.timeout.connect(self._db_damage_tick); self._db_guard_timer.start()
        self._db_check_thread=None
        self._term_cache={}
        from PySide6.QtWidgets import QApplication
        theme.apply(QApplication.instance())
        self._build_ui(); self._apply_interactive_cursors(); self._apply_profile(self.pm.active.id); self._update_output_label(); self._update_ready_state()
        if self.secret_store.last_error:
            backup=f'\n보존 사본: {self.secret_store.recovered_corrupt_path}' if self.secret_store.recovered_corrupt_path else ''
            QMessageBox.warning(self,'API 키 저장소 읽기 실패','기존 API 키 저장소를 읽지 못했습니다. 파일은 삭제하지 않았습니다.\nAPI 설정에서 키를 다시 확인해 주세요.'+backup)

    def _apply_interactive_cursors(self):
        """Only actual UI controls (never labels/text) receive the hand pointer.

        Qt restores the disabled appearance and suppresses clicking itself; do
        not give disabled controls a misleading clickable cursor.
        """
        for control in self.findChildren(QAbstractButton):
            control.setCursor(Qt.PointingHandCursor)
        for control in self.findChildren(QComboBox):
            control.setCursor(Qt.PointingHandCursor)
        for tabs in self.findChildren(QTabBar):
            tabs.setCursor(Qt.PointingHandCursor)

    def _build_ui(self):
        shell=QWidget(); shell.setObjectName('themeRoot'); self.setCentralWidget(shell)
        # One title row over the whole width; under it the menu and the page start at the same height.
        frame=QVBoxLayout(shell); frame.setContentsMargins(0,0,0,0); frame.setSpacing(0)
        self.top_bar=QWidget(); self.top_bar.setObjectName('topBar'); self.top_bar.setAttribute(Qt.WA_StyledBackground); frame.addWidget(self.top_bar)
        body=QWidget(); body.setObjectName('themeRoot'); frame.addWidget(body,1)
        self._shell=QHBoxLayout(body); self._shell.setContentsMargins(0,0,0,0); self._shell.setSpacing(0)
        root=QWidget(); root.setObjectName('themeRoot'); self._shell.addWidget(root,1)
        layout=QVBoxLayout(root); layout.setContentsMargins(12,10,12,10); layout.setSpacing(9)
        top=QHBoxLayout(self.top_bar); top.setContentsMargins(14,7,12,7); top.setSpacing(6); mark=QLabel(); mark.setPixmap(self.windowIcon().pixmap(24,24)); top.addWidget(mark); top.addSpacing(3)
        title=QLabel('야문 Novel Translator'); title.setStyleSheet('font-size:17px;font-weight:700;')
        sub=QLabel('중국어 · 일본어 · 영어 TXT·PDF·EPUB 소설을 한국어로 순차 번역')
        title.setToolTip(sub.text()); sub.deleteLater(); top.addWidget(title); top.addStretch(1)
        self.health_btn=QPushButton('환경 점검'); self.health_btn.setToolTip('설정·저장 폴더·SQLite와 API 키 저장소(DPAPI)를 실제 API 호출 없이 검사합니다.')
        self.settings_toggle=QPushButton('설정 접기'); self.settings_toggle.setCheckable(True); self.settings_toggle.setChecked(True); self.settings_toggle.toggled.connect(self._toggle_settings); top.addWidget(self.settings_toggle)
        self.health_btn.clicked.connect(self._run_environment_check); top.addWidget(self.health_btn)
        self.advanced_btn=QPushButton('고급 설정'); self.advanced_btn.clicked.connect(self.open_advanced); top.addWidget(self.advanced_btn)
        self.api_btn=QPushButton('API 설정'); self.api_btn.clicked.connect(self.open_api); top.addWidget(self.api_btn)
        self.refinement_run_btn=QPushButton('한국어 소설 재정비'); self.refinement_run_btn.setEnabled(True); self.refinement_run_btn.setToolTip('한국어 TXT 파일을 선택해 문학적 윤문을 실행합니다. 번역 원문 선택이나 번역 엔진 준비 상태와 무관하게 열 수 있습니다.'); self.refinement_run_btn.clicked.connect(self.open_refinement_run); top.addWidget(self.refinement_run_btn)
        self.manual_btn=QPushButton('사용 설명서'); self.manual_btn.setToolTip('사용 설명서를 웹 브라우저로 엽니다.'); self.manual_btn.clicked.connect(self.open_manual); top.addWidget(self.manual_btn)
        self.about_btn=QPushButton('정보'); self.about_btn.clicked.connect(self.open_about); top.addWidget(self.about_btn)
        for b,name in ((self.settings_toggle,''),(self.health_btn,'check'),(self.advanced_btn,'gear'),(self.api_btn,'plug'),(self.refinement_run_btn,'pen'),(self.manual_btn,'book'),(self.about_btn,'')):
            theme.style(b,theme.QUIET); b.setFocusPolicy(Qt.TabFocus)   # a click leaves no frame on it
            if name: theme.set_icon(b,name)

        # No modal wizard: show a small, actionable guide only until an engine is ready.
        self.first_use_panel=QFrame()
        self.first_use_panel.setObjectName('firstUsePanel')
        theme.style(self.first_use_panel,'QFrame#firstUsePanel{background:{sel};border:1px solid {line};border-radius:8px;}')
        first_layout=QVBoxLayout(self.first_use_panel)
        first_label=QLabel('처음 사용하시나요? AI 서비스 하나만 연결하면 바로 번역할 수 있습니다. 나머지는 필요할 때 설정하세요.')
        first_label.setWordWrap(True)
        first_layout.addWidget(first_label)
        first_row=QHBoxLayout()
        for title, provider in (('로컬 LLM 연결','local'),('Gemini 키 연결','gemini'),('OpenAI 키 연결','openai')):
            btn=QPushButton(title)
            btn.clicked.connect(lambda _checked=False, kind=provider: self.open_api(kind))
            first_row.addWidget(btn)
        first_row.addStretch(1)
        first_layout.addLayout(first_row)
        first_note=QLabel('성인 소설 등 일부 내용은 온라인 AI가 번역을 거부할 수 있습니다. Ollama 설치·모델 등록은 사용 설명서 11-1절에 순서대로 안내되어 있습니다. 로컬 LLM 설치는 선택 사항입니다.')
        first_note.setWordWrap(True)
        first_layout.addWidget(first_note)
        first_manual=QPushButton('Ollama 설치 설명서 보기')
        first_manual.clicked.connect(self.open_local_setup_manual)
        first_row.addWidget(first_manual)
        layout.addWidget(self.first_use_panel)

        self.settings_area=QWidget(); self.settings_area.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Fixed)
        settings_layout=QVBoxLayout(self.settings_area); settings_layout.setContentsMargins(0,0,0,0); settings_layout.setSpacing(0); layout.addWidget(self.settings_area)
        # v2.9.0.0: two cards side by side, [원문과 저장 위치] and [번역 설정], their rows in line.
        cards=QHBoxLayout(); cards.setContentsMargins(0,0,0,0); cards.setSpacing(10); settings_layout.addLayout(cards); self._cards=cards
        def _cap(text):
            return theme.style(QLabel(text),theme.CAPTION)
        # Row 0: where the source comes from
        row=QHBoxLayout(); row.setSpacing(6)
        self.single_btn=QPushButton('TXT·PDF·EPUB 파일 선택'); self.single_btn.clicked.connect(self.open_txt)
        self.folder_btn=QPushButton('폴더 선택'); self.folder_btn.setToolTip('폴더 안의 TXT·PDF·EPUB 파일을 한 파일씩 차례로 번역합니다.'); self.folder_btn.clicked.connect(self.open_folder)
        self.paste_hint=ElidedLabel('끌어다 놓기 · 붙여넣기',mode=Qt.ElideRight); theme.style(self.paste_hint,'color:{sub};')
        self.paste_hint.setTip('TXT·PDF·EPUB 파일이나 폴더를 창에 끌어다 놓거나, 번역할 글을 원문 창에 붙여넣어도 됩니다 (Ctrl+V).')
        theme.set_icon(self.single_btn,'doc'); theme.set_icon(self.folder_btn,'folder')
        # [파일 선택][▾]: the ▾ beside it lists the files opened before (최근 연 파일, as in 야문 클린리더).
        self.recent_btn=QPushButton('▾'); self.recent_btn.setToolTip('최근 연 파일 (최대 20개)'); self.recent_btn.setFixedWidth(26); theme.style(self.recent_btn,'QPushButton{padding:5px 0;}')
        self.recent_btn.clicked.connect(self._show_recent_menu)
        files_pair=QHBoxLayout(); files_pair.setSpacing(1); files_pair.addWidget(self.single_btn); files_pair.addWidget(self.recent_btn)
        row.addLayout(files_pair); row.addWidget(self.folder_btn); row.addSpacing(6); row.addWidget(self.paste_hint,1); row.addStretch(0); self._open_row=row
        self.reset_settings_btn=QPushButton('설정 초기화'); self.reset_settings_btn.setToolTip('API 설정(엔진·키·모델)과 원문·번역 파일을 보존하고, 앱 옵션 및 현재 작업의 메모·확정 용어를 기본값으로 되돌립니다.'); self.reset_settings_btn.clicked.connect(self._reset_settings)
        theme.style(self.reset_settings_btn,'QPushButton{background:transparent;border:0;color:{sub};padding:3px 8px;} QPushButton:hover{color:{ac};} QPushButton:disabled{color:{edge};}')
        source_card,ib=self._card('doc','원문과 저장 위치',self.reset_settings_btn); self._source_grid=ib; ib.setColumnStretch(1,1)
        ib.addWidget(_cap('열기'),0,0); ib.addLayout(row,0,1)
        # Row 1: what is selected now
        self.file_label=ElidedLabel('아직 원문을 선택하지 않았습니다.'); theme.style(self.file_label,theme.FIELD)
        ib.addWidget(_cap('원문'),1,0); ib.addWidget(self.file_label,1,1)
        # Row 2: folder options (only shown for a folder job)
        self.folder_opts_widget=QWidget(); folder_opts=QHBoxLayout(self.folder_opts_widget); folder_opts.setContentsMargins(0,0,0,0)
        self.include_sub=QCheckBox('하위 폴더 포함'); self.include_sub.stateChanged.connect(self._rescan_folder_if_needed); self.include_sub.setEnabled(False); folder_opts.addWidget(self.include_sub)
        folder_opts.addSpacing(12); folder_opts.addWidget(QLabel('파일 관계')); self.batch_relation=FitComboBox(); self.batch_relation.setSizeAdjustPolicy(QComboBox.AdjustToContents); self.batch_relation.setSizePolicy(QSizePolicy.Fixed,QSizePolicy.Fixed); self.batch_relation.addItem('각 파일 독립 작품 (기본)','independent'); self.batch_relation.addItem('한 작품의 연속 파일','continuous'); self.batch_relation.currentIndexChanged.connect(lambda _=None: (self._update_batch_memory_mode(), self._save_workspace())); self.batch_relation.setEnabled(False); folder_opts.addWidget(self.batch_relation); folder_opts.addStretch(1)
        self.folder_opts_caption=_cap('폴더')
        ib.addWidget(self.folder_opts_caption,2,0); ib.addWidget(self.folder_opts_widget,2,1)
        # Row 3: where results go
        outrow=QHBoxLayout(); outrow.setSpacing(6)
        self.output_label=ElidedLabel('원문 선택 후 자동 결정됩니다.'); theme.style(self.output_label,theme.FIELD); outrow.addWidget(self.output_label,1)
        self.out_btn=QPushButton('출력 폴더 지정'); self.out_btn.clicked.connect(self.choose_output_dir)
        self.out_reset=QPushButton('기본값'); self.out_reset.clicked.connect(self.reset_output_dir)
        outrow.addWidget(self.out_btn); outrow.addWidget(self.out_reset); self._out_row=outrow   # _place_out_button moves the first up when it fits
        ib.addWidget(_cap('저장'),3,0); ib.addLayout(outrow,3,1)
        theme.set_icon(self.out_btn,'folder')
        self.profile_hint=QLabel(''); theme.style(self.profile_hint,theme.CHIP)
        setting_card,c=self._card('lang','번역 설정',self.profile_hint); self._setting_grid=c
        cards.addWidget(source_card,1); cards.addWidget(setting_card,1)   # equal; a cut path shows whole on hover
        # 원문 언어 is chosen by clicking only: the mouse wheel passing over it while scrolling
        # changed it unnoticed, and a language changed here is remembered as this book's choice.
        # Switching it in code (the language of an opened file) is not affected.
        self.lang=NoWheelCombo()
        # Per-option help is visible in the dropdown and when the box is closed.
        language_help = {
            'zh-ko': '중국어 → 한국어\n인명·호칭·성어를 고려한 소설 번역. 확정 용어집과 말투표를 적용합니다.\n용어·말투 검출 엔진은 본문 번역 엔진과 독립적으로 지정할 수 있습니다.',
            'ja-ko': '일본어 → 한국어\n이름 읽기, 존칭·경어, 등장인물 관계를 고려해 번역합니다.\n인명 표기와 말투를 먼저 확정하면 장편의 일관성 유지에 도움이 됩니다.',
            'en-ko': '영어 → 한국어\n인명, 대명사의 지시 대상, 관용 표현을 자연스러운 한국어로 번역합니다.\n검출 엔진과 본문 번역 엔진은 별도로 선택할 수 있습니다.',
            'ko-refine': '한국어 소설 재정비\n이미 번역된 소설의 이름·용어·말투 불일치와 어색한 문장을 교정합니다.\n윤문과 용어·말투 분석은 로컬 LLM으로 실행합니다(검열 해제 모델 권장).',
        }
        for p in self.pm.all():
            self.lang.addItem(p.display_name,p.id)
            hint=language_help.get(p.id,'')
            if hint: self.lang.setItemData(self.lang.count()-1,hint,Qt.ToolTipRole)
        self.lang.setToolTip(self.lang.currentData(Qt.ToolTipRole) or '')
        def _on_lang_selected():
            self.lang.setToolTip(self.lang.currentData(Qt.ToolTipRole) or '')
            single=self.input_mode=='single' and bool(self.source_bytes)
            if single: self._lang_chosen=False   # the language left behind is no longer this book's choice
            if self.input_mode!='folder' and (not single or getattr(self,'_paste_active',False) or self._preview_edited()):
                self._paste_lang_locked=True   # chosen by hand for pasted text: not detected over
            self._apply_profile(self.lang.currentData())
            if self.input_mode=='single' and self.source_bytes:
                # Only a language the user picks here locks this book against automatic detection.
                self._lang_chosen=True; self._save_workspace()
        self.lang.currentIndexChanged.connect(_on_lang_selected)
        self.model_caption=_cap('Gemini 모델')
        self.model=ClickModelCombo(); self.model.setEditable(True)
        try:
            model_cfg=load_json(CONFIG_DIR/'models.json')
            for m in model_cfg.get('models',[]):
                if m.get('provider')=='gemini' and m.get('enabled',True): self.model.addItem(m.get('display_name') or m['id'],m['id'])
        except Exception: pass
        if self.model.count()==0: self.model.addItem('Gemini 3.1 Flash Lite','gemini-3.1-flash-lite')
        # The model box follows the main (first checked) engine: Gemini uses self.model,
        # OpenAI / local LLM use self.alt_model, whose choice is saved to that engine's settings.
        self.alt_model=ClickModelCombo(); self.alt_model.setEditable(True); self.alt_model.setInsertPolicy(QComboBox.NoInsert); self.alt_model.hide()
        self._alt_engine=''; self._local_model_names={}; self._local_models_thread=None
        self.alt_model.activated.connect(lambda _i: self._alt_model_changed())
        self.alt_model.lineEdit().editingFinished.connect(self._alt_model_changed)
        model_box=QWidget(); mbl=QHBoxLayout(model_box); mbl.setContentsMargins(0,0,0,0); mbl.setSpacing(0)
        mbl.addWidget(self.model,1); mbl.addWidget(self.alt_model,1)
        # 번역 방식 and TXT 인코딩 are chosen by clicking only, like 원문 언어 (v2.6.5): the wheel passing
        # over them while scrolling changed them unnoticed (인코딩 even read the open book again).
        self.mode=NoWheelCombo(); self.mode.addItem('균형 (권장)','balanced'); self.mode.addItem('품질 우선','quality'); self.mode.addItem('속도 우선','speed')
        self.mode.currentIndexChanged.connect(self._mode_changed); 
        self.encoding=NoWheelCombo()
        for name,value in ENCODING_CHOICES: self.encoding.addItem(name,value)
        self.encoding.currentIndexChanged.connect(self._encoding_changed)
        self._setting_cells=(_cap('언어'),self.lang,_cap('방식'),self.mode,self.model_caption,model_box,_cap('TXT 인코딩'),self.encoding)
        self._setting_rows=0; self._update_folder_opts_visibility()

        self.policy=QLabel('원문 충실 번역 · 합법적인 성인 표현/욕설/폭력 표현은 원문의 수위와 의미를 유지하며 임의로 순화·생략하지 않음')
        self.policy.setWordWrap(True); theme.style(self.policy,'padding:10px;background:{pane};border-radius:7px;'); self.policy.hide()

        self.tabs=PageTabs(); self.tabs.setMinimumHeight(260); self.tabs.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Expanding); layout.addWidget(self.tabs,1)
        preview=QWidget(); pv=QVBoxLayout(preview); pv.setContentsMargins(0,0,0,0); pv.setSpacing(0); self.preview_tab=preview
        head=QFrame(); head.setObjectName('pageHead'); theme.style(head,'QFrame#pageHead{background:{tint:list};border:0;border-bottom:1px solid {line};border-top-left-radius:7px;border-top-right-radius:7px;}')
        vrow=QHBoxLayout(head); vrow.setContentsMargins(10,5,10,5); vrow.setSpacing(6)
        self.view_source_btn=QPushButton('원문'); self.view_result_btn=QPushButton('번역 결과')
        for b in (self.view_source_btn,self.view_result_btn): b.setCheckable(True); theme.style(b,theme.TOGGLE)
        self.view_source_btn.setChecked(True); self.view_result_btn.setEnabled(False)
        self.view_source_btn.clicked.connect(lambda:self._show_preview('source'))
        self.view_result_btn.clicked.connect(lambda:self._show_preview('result'))
        self.result_copy_btn=QPushButton('결과 복사'); self.result_copy_btn.clicked.connect(self._copy_result); self.result_copy_btn.setEnabled(False)
        self.result_save_btn=QPushButton('결과 저장'); self.result_save_btn.clicked.connect(self._save_result); self.result_save_btn.setEnabled(False)
        self.preview_hint=ElidedLabel(self.PREVIEW_HINT,mode=Qt.ElideRight); theme.style(self.preview_hint,'color:{sub};padding-left:6px;')
        for w_ in (self.view_source_btn,self.view_result_btn): vrow.addWidget(w_)
        vrow.addWidget(self.preview_hint,1)
        # v2.9.0.1: shown only while another file of the folder is looked at.
        self.view_back_btn=QPushButton('번역 중인 파일로'); self.view_back_btn.clicked.connect(self._leave_job_file); self.view_back_btn.hide(); vrow.addWidget(self.view_back_btn)
        for w_ in (self.result_copy_btn,self.result_save_btn): vrow.addWidget(w_)
        pv.addWidget(head)
        self.preview=QPlainTextEdit(); theme.style(self.preview,'QPlainTextEdit{background:{paper};border:0;border-radius:7px;padding:10px 24px;font-size:14px;}')
        self.preview.setPlaceholderText('TXT·PDF·EPUB 파일을 선택하거나 이 창에 파일·폴더를 끌어다 놓으면 원문이 표시됩니다 (PDF·EPUB는 글자만 꺼내 표시). 파일 없이 번역할 글을 여기에 붙여넣어도 됩니다 (Ctrl+V).')
        self.preview.viewport().installEventFilter(self); self.preview.installEventFilter(self)
        self.preview.textChanged.connect(self._preview_changed)
        pv.addWidget(self.preview); self.tabs.addTab(preview,'원문')
        self._preview_mode='source'; self._preview_baseline=''; self._preview_loading=False
        self._result_text=''; self._paste_active=False; self._paste_origin_dir=None
        self._view_file=None; self._batch_view=None; self._live_view=False; self._opening_job_file=False
        self.tabs.currentChanged.connect(self._page_left)

        jobs=QWidget(); jv=QVBoxLayout(jobs); jv.setContentsMargins(*PAGE_MARGINS)
        help_lbl=QLabel('폴더 작업은 여러 파일을 동시에 번역하지 않습니다. 목록 순서대로 한 파일을 완전히 처리한 뒤 다음 파일로 넘어갑니다. 파일을 더블클릭하면 그 파일의 원문과 번역 결과가 보입니다.')
        self._page_note('list',help_lbl)
        self.job_table=theme.table(QTableWidget(0,4),'list'); self.job_table.setHorizontalHeaderLabels(['파일','크기','상태','결과'])
        self.job_table.setSelectionBehavior(QAbstractItemView.SelectRows); self.job_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.job_table.horizontalHeader().setSectionResizeMode(0,QHeaderView.Stretch)
        self.job_table.horizontalHeader().setSectionResizeMode(1,QHeaderView.ResizeToContents)
        self.job_table.horizontalHeader().setSectionResizeMode(2,QHeaderView.ResizeToContents)
        self.job_table.horizontalHeader().setSectionResizeMode(3,QHeaderView.Stretch); self.job_table.verticalHeader().setVisible(False)
        self.job_table.setEditTriggers(QAbstractItemView.NoEditTriggers)   # a double click opens the file, never a cell editor
        self.job_table.cellDoubleClicked.connect(lambda row,_c: self._open_job_file(row))
        jv.addWidget(self.job_table)
        job_actions=QHBoxLayout()
        self.batch_exclude_btn=QPushButton('선택 파일 제외'); self.batch_exclude_btn.setToolTip('선택한 파일을 현재 폴더 번역 큐에서만 제외합니다.')
        self.batch_exclude_btn.clicked.connect(self._exclude_selected_batch_files)
        self.batch_rescan_btn=QPushButton('폴더 다시 스캔'); self.batch_rescan_btn.setToolTip('제외 목록을 초기화하고 폴더의 TXT·PDF·EPUB 목록을 다시 만듭니다.')
        self.batch_rescan_btn.clicked.connect(self._rescan_all_batch_files)
        self.batch_exclude_btn.setEnabled(False); self.batch_rescan_btn.setEnabled(False)
        self.batch_up_btn=QPushButton('▲ 위로'); self.batch_down_btn=QPushButton('▼ 아래로')
        for button,direction in ((self.batch_up_btn,-1),(self.batch_down_btn,1)):
            button.setToolTip('선택한 대기 파일 한 개의 순서를 바꿉니다. 진행 중·완료된 파일은 이동할 수 없습니다. 연속 작품의 문맥도 이 순서를 따릅니다.')
            button.clicked.connect(lambda _=False,d=direction:self._move_batch_file(d))
            button.setEnabled(False)
            job_actions.addWidget(button)
        self.job_table.itemSelectionChanged.connect(self._update_batch_move_buttons)
        job_actions.addWidget(self.batch_exclude_btn); job_actions.addWidget(self.batch_rescan_btn); job_actions.addWidget(theme.style(ElidedLabel('파일을 더블클릭하면 원문과 번역 결과가 보입니다',mode=Qt.ElideRight),'color:{sub};padding-left:6px;'),1); jv.addLayout(job_actions)
        self.tabs.addTab(jobs,'작업 목록'); self.jobs_tab=jobs

        errors=QWidget(); ev=QVBoxLayout(errors); ev.setContentsMargins(*PAGE_MARGINS)
        err_help=QLabel('번역 중 발생한 API 키 거부, Provider 전환, 정책/안전 차단, 재시도 및 미완료 구간을 실시간으로 표시합니다. 실패 구간은 결과 TXT에서 누락하지 않고 원문 그대로 유지됩니다.')
        err_help.setWordWrap(True); err_help.setToolTip(err_help.text()); err_help.setText('번역의 진행 상황, 자동 재시도, API 응답을 차례로 적습니다. 번역되지 않은 구간은 원문으로 보존됩니다.'); self._page_note('log',err_help)
        self.error_view=QPlainTextEdit(); self.error_view.setReadOnly(True); self.error_view.setMaximumBlockCount(500); self.error_view.setPlaceholderText('아직 진행 기록이 없습니다.'); ev.addWidget(self.error_view)
        # v2.8.0.1: the last line stays in view when the box gets shorter (the API 상태 line
        # below wraps to two lines, the window is resized or moved to another screen) - but only
        # when the reader was at the bottom; a reader scrolled up keeps the place.
        _bar=self.error_view.verticalScrollBar(); self._error_view_at_end=True
        _bar.valueChanged.connect(lambda v,b=_bar: setattr(self,'_error_view_at_end',v>=b.maximum()))
        _bar.rangeChanged.connect(lambda lo,hi,b=_bar: b.setValue(hi) if getattr(self,'_error_view_at_end',True) else None)
        self.tabs.addTab(errors,'상태 / 오류 기록')
        pending=QWidget(); pending_layout=QVBoxLayout(pending); pending_layout.setContentsMargins(*PAGE_MARGINS); self._page_note('todo',QLabel('번역되지 않았거나 확인할 곳의 위치입니다. PENDING: 미처리 · FAILED: 실제 실패. 진행 중의 오류는 [진행 기록]에 남습니다.'))
        self.pending_view=QPlainTextEdit(); self.pending_view.setReadOnly(True); self.pending_view.setPlaceholderText('미완료 목록이 없습니다.'); self.pending_view.textChanged.connect(self._update_pending_count); pending_layout.addWidget(self.pending_view); self.tabs.addTab(pending,'미완료 목록')

        language=QWidget(); lv=QVBoxLayout(language); lv.setContentsMargins(*PAGE_MARGINS)
        self.lang_info=QLabel(); self.lang_info.setWordWrap(True); self.lang_info.setAlignment(Qt.AlignTop); self._page_note('lang',self.lang_info)
        form=QFormLayout(); self.lang_option_label=theme.style(QLabel('언어 옵션'),theme.CAPTION); self.lang_option=QComboBox(); self.lang_option.currentIndexChanged.connect(self._language_option_changed); form.addRow(self.lang_option_label,self.lang_option)
        self.sentence_style=QComboBox()
        self.sentence_style.addItem('보통 (지금까지와 같음)','normal')
        self.sentence_style.addItem('자연스럽게 (한국 소설 문장 우선)','natural')
        self.sentence_style.setToolTip('자연스럽게: 원문의 어순·문장 수를 따르지 않고 한국 소설처럼 읽히게 번역합니다(그녀는…, ~것이었다 같은 번역투를 피함).\n'
                                       '내용·수위·누가 무엇을 했는지는 그대로 옮기며, 추가 요청 없이 같은 번역 요청 안에서 적용됩니다.\n'
                                       '언어별로 따로 저장됩니다. 바꾸면 다음 요청부터 적용되고, 번역 중인 책을 처음부터 다시 번역하지는 않습니다.\n'
                                       '번역이 끝나면 작업 기록에 번역투 표현 수가 나오니 두 설정을 같은 장으로 비교해 보세요.')
        self.sentence_style.currentIndexChanged.connect(self._sentence_style_changed)
        form.addRow(theme.style(QLabel('문장 스타일'),theme.CAPTION),self.sentence_style)
        self.korean_punct=QCheckBox('중국·일본식 문장부호를 한국식으로 바꾸기')
        self.korean_punct.setToolTip('。→.  ，、→,  ！？：；→!?:;  ・→·  〜→~  전각 숫자·기호→3 %\n'
                                     '결과 파일을 쓸 때 적용합니다. 번역 요청에는 영향이 없어 이미 번역한 책도 다시 번역하지 않고, 다음에 결과를 저장할 때 정리됩니다. 원문으로 남은 문단은 바꾸지 않습니다.')
        try: self.korean_punct.setChecked(bool(load_json(CONFIG_DIR/'app.json').get('korean_punctuation',True)))
        except Exception: self.korean_punct.setChecked(True)
        self.korean_punct.toggled.connect(self._korean_punct_toggled)
        form.addRow(theme.style(QLabel('문장부호'),theme.CAPTION),self.korean_punct)
        self.quote_style=QComboBox()
        self.quote_style.addItem('곧은 따옴표  " "  \' \'  (기본)','straight')
        self.quote_style.addItem('둥근 따옴표  “ ”  ‘ ’','curly')
        self.quote_style.addItem('바꾸지 않음 (모델이 쓴 그대로)','keep')
        self.quote_style.setToolTip('결과 파일의 따옴표 모양입니다. 「」는 곧은/둥근 따옴표로 바뀌고, 책 제목에 쓰는 『』는 그대로 둡니다. 결과 파일을 쓸 때 적용되어 다시 번역하지 않습니다.')
        try: qs=str(load_json(CONFIG_DIR/'app.json').get('quote_style') or 'straight')
        except Exception: qs='straight'
        self.quote_style.setCurrentIndex(max(0,self.quote_style.findData(qs)))
        self.quote_style.currentIndexChanged.connect(self._quote_style_changed)
        form.addRow(theme.style(QLabel('따옴표'),theme.CAPTION),self.quote_style); lv.addLayout(form)
        guide_title=QLabel('<b>내 번역 지침</b> · 이 언어(원문)의 모든 책에 적용되는 나만의 지침입니다. 한국어로 편하게 적으세요.')
        grow=QHBoxLayout(); grow.addWidget(guide_title,1)
        self.guide_big=QPushButton('크게 편집'); self.guide_big.setToolTip('큰 창에서 지침을 편집합니다.'); self.guide_big.clicked.connect(self._edit_guide_big)
        grow.addWidget(self.guide_big); lv.addLayout(grow)
        self.user_guide=NoChainTextEdit()
        self.user_guide.setPlaceholderText('예)\n- 등장인물 이름은 한자 독음으로 (左京 → 좌경)\n- 대사는 자연스러운 구어체, 지문은 과거형\n'
                                           '- 남자 주인공은 반말, 여자 주인공은 존댓말\n- 의성어는 한국식으로 바꾸기')
        self.user_guide.setToolTip('매 번역 요청에 "독자의 지침"으로 함께 보냅니다. 원문을 빠짐없이 그대로 옮기기, 문단 번호, 미성년자 관련 성적 내용 제외 같은 기본 규칙이 우선합니다.\n'
                                   '바꾸면 다음 요청부터 적용되고, 번역 중인 책을 처음부터 다시 번역하지는 않습니다(이미 번역된 부분까지 바꾸려면 "처음부터 다시").')
        self.user_guide.setMinimumHeight(170)   # ~9 lines even on a small screen; grows with the window
        self.user_guide.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        lv.addWidget(self.user_guide,1)
        self.user_guide_note=QLabel('자동 저장 · 다음 번역 요청부터 적용 (번역 중인 책을 처음부터 다시 번역하지 않음) · 최대 3,000자')
        theme.style(self.user_guide_note,'color:{sub};'); lv.addWidget(self.user_guide_note)
        self._guide_timer=QTimer(self); self._guide_timer.setSingleShot(True); self._guide_timer.setInterval(600)
        self._guide_timer.timeout.connect(self._save_user_guide)
        self.user_guide.textChanged.connect(lambda: (not getattr(self,'_guide_loading',False)) and self._guide_timer.start())
        from PySide6.QtWidgets import QScrollArea
        lang_scroll=QScrollArea(); lang_scroll.setWidgetResizable(True); lang_scroll.setFrameShape(QFrame.NoFrame); lang_scroll.setWidget(language)
        lang_scroll.setStyleSheet('QScrollArea{background:transparent;}'); lang_scroll.viewport().setAutoFillBackground(False); language.setAutoFillBackground(False)
        self.tabs.addTab(lang_scroll,'언어별 설정'); self.lang_scroll=lang_scroll
        self._wheel_guard=WheelGuard(self)
        for combo in (self.lang_option,self.sentence_style,self.quote_style):
            combo.setFocusPolicy(Qt.StrongFocus); combo.installEventFilter(self._wheel_guard)
        # Opening the tab always shows it from the top, where the options are.
        self.tabs.currentChanged.connect(lambda i: self.tabs.widget(i) is self.lang_scroll and self.lang_scroll.verticalScrollBar().setValue(0))
        self.tabs.currentChanged.connect(lambda i: self.tabs.widget(i) is getattr(self,'_overview_page',None) and self._refresh_overview_quietly())

        memory=QWidget(); mv=QVBoxLayout(memory); mv.setContentsMargins(*PAGE_MARGINS)
        # 작품 개요 (v2.7.4): made automatically with the speech table, editable, sent as reference.
        from ..book_overview import OverviewStore
        self.overview_store=OverviewStore(DATA_DIR)
        ov_row=QHBoxLayout(); ov_title=QLabel('작품 개요 (자동 · 결말 제외)'); ov_title.setStyleSheet('font-weight:600;')
        self._overview_title=ov_title
        ov_row.addWidget(ov_title); ov_row.addStretch(1)
        self.overview_generate=QPushButton('작품 개요 자동 생성'); self.overview_generate.clicked.connect(self._generate_overview)
        self.overview_generate.setToolTip('원문 앞부분과 책 앞 70% 곳곳의 글을 엔진에 보내 어떤 소설인지(장르·배경·주요 인물·관계·분위기·문체)를\n'
                                          '약 800~1,300자로 받습니다. 결말은 넣지 않습니다. 인물 성별도 함께 받아 말투표의 호칭(누나·언니 등)에 씁니다.\n'
                                          '번역 시작 때 말투표를 자동으로 만들면 개요도 그때 함께 만들어집니다.')
        ov_row.addWidget(self.overview_generate); mv.addLayout(ov_row)
        self.overview_box=QPlainTextEdit(); self.overview_box.setMaximumHeight(210)
        self.overview_box.setPlaceholderText('번역을 시작할 때 말투표와 함께 자동으로 만들어집니다. 고쳐 써도 다시 번역하지 않고 다음 번역부터 참고합니다.\n'
                                             '마지막 줄 "인물 성별: 이름(남), 이름(여)"는 호칭(누나·언니, 형·오빠)을 고정하는 데 쓰입니다.')
        self.overview_box.setToolTip('번역할 때 참고로만 함께 보냅니다(번역문에 넣지 않음). 고쳐도 처음부터 다시 번역하지 않습니다.')
        self._overview_filling=False; self._overview_dirty=False; self._overview_shown_key=None
        self._overview_timer=QTimer(self); self._overview_timer.setSingleShot(True); self._overview_timer.setInterval(800)
        self._overview_timer.timeout.connect(self._flush_overview_save)
        self.overview_box.textChanged.connect(self._overview_edited)
        mv.addWidget(self.overview_box)
        self._overview_page=memory
        self._sync_overview_option()
        mem_help=QLabel('작품 전체에서 유지해야 할 인물 관계·말투·세계관 정보를 간단히 적으세요. 예: “A는 B에게 반말, B는 A에게 존댓말.” 너무 긴 줄거리 전체를 넣기보다는 번역 일관성에 필요한 사실만 적는 것이 좋습니다.')
        self._page_note('memo',mem_help)
        self._memo_title=QLabel('작품 메모 (직접 입력)'); self._memo_title.setStyleSheet('font-weight:600;'); mv.addWidget(self._memo_title)
        self.book_memory=QPlainTextEdit(); self.book_memory.setPlaceholderText('예) 하야토 → 미사키: 반말\n미사키 → 하야토: 존댓말\n두 사람은 연인 관계\n왕레이는 천현문의 장로')
        mv.addWidget(self.book_memory)
        self.batch_memory_common=QCheckBox('폴더의 “각 파일 독립 작품”에도 이 메모를 공통 적용')
        self.batch_memory_common.setChecked(False); self.batch_memory_common.setEnabled(False); self.batch_memory_common.stateChanged.connect(lambda _=None:self._save_workspace())
        mv.addWidget(self.batch_memory_common); self.tabs.addTab(memory,'작품 메모')

        terms=QWidget(); tv=QVBoxLayout(terms); tv.setContentsMargins(*PAGE_MARGINS); tv.setSpacing(9)
        term_help=QLabel('언어 프로필에는 자주 쓰는 장르·호칭·관계 용어의 자동 언어팩이 내장되어 있으며, 현재 청크에 실제로 등장한 항목만 참고 힌트로 전달됩니다. 아래 확정 용어는 사용자가 지정한 최우선 규칙입니다.')
        term_help.setToolTip(term_help.text()); term_help.setText('인명·지명 등 책 전체에서 같게 유지할 표기입니다. 자동 추출(번역 시작 시 자동 가능)·용어 추가·TSV 가져오기로 채우고, 틀린 항목은 고치거나 지우세요. 확정 용어는 자동 언어팩보다 우선합니다.'); self._page_note('book',term_help)
        nrow=QHBoxLayout(); self.name_option_label=theme.style(QLabel('이름 표기'),theme.CAPTION); self.name_option=QComboBox()
        self.name_option.setModel(self.lang_option.model())   # the same choices as 언어별 설정
        self.name_option.setToolTip('자동 추출과 번역 모두 이 방식을 따릅니다. 바꾸면 이미 확정 용어집에 있는 이름을 새 방식으로 다시 뽑을지 묻습니다.')
        self.name_option.currentIndexChanged.connect(self._name_option_changed)
        # The box ends on the line between the two columns (sectionResized below). Only a maximum is
        # set, so the page can still get narrower than it is now.
        self._name_half=QWidget(); half=QHBoxLayout(self._name_half); half.setContentsMargins(0,0,0,0)
        half.addWidget(self.name_option_label); half.addWidget(self.name_option,1)
        nrow.addWidget(self._name_half,1000); nrow.addSpacing(6); tv.addLayout(nrow)
        self.term_table=theme.table(HistoryTable(self,'terms',2),'book'); self.term_table.setHorizontalHeaderLabels(['원문 용어','확정 한국어'])
        self.term_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch); tv.addWidget(self.term_table,1); self.term_table.setMinimumHeight(150); self.term_table.verticalHeader().setVisible(False)
        th=self.term_table.horizontalHeader(); th.setSectionsClickable(True); th.setSortIndicatorShown(False)
        th.sectionClicked.connect(self._sort_term_rows)
        th.sectionResized.connect(lambda i,_old,new: self._name_half.setMaximumWidth(max(120,new+1)) if i==0 else None)
        self._term_header_guard=SortableHeaderGuard(th,(1,),self); th.viewport().installEventFilter(self._term_header_guard)
        th.viewport().setMouseTracking(True)
        self.term_table.horizontalHeaderItem(1).setToolTip('누르면 가나다순 정렬 · 한 번 더 누르면 반대 순서')
        self._marking_terms=False; self.term_table.itemChanged.connect(lambda _i: self._mark_suspicious_terms())
        self.term_table.itemChanged.connect(self._term_manual_edit)
        self.term_table.itemChanged.connect(lambda _i: self._update_terms_tab_title())
        self.term_table.model().rowsInserted.connect(lambda *_: self._mark_suspicious_terms())
        # The glossary as it was before the user's next cell edit, so a renamed Korean name can
        # be carried into the speech table (refreshed after every change, after the edit handler).
        self._term_seen={}; self._term_seen_due=False
        for sig in (self.term_table.model().dataChanged,self.term_table.model().rowsInserted,
                    self.term_table.model().rowsRemoved,self.term_table.model().modelReset):
            sig.connect(lambda *_: self._schedule_term_seen())
        # HistoryTable delegate commits and synchronizes a renamed name exactly once.
        ta=QHBoxLayout(); self.term_add=QPushButton('용어 추가'); self.term_add.clicked.connect(self._add_term_row); self.term_delete=QPushButton('선택 삭제'); self.term_delete.clicked.connect(self._delete_term_rows); self.term_delete.setToolTip('선택 행 삭제 · Delete · Ctrl+Z 실행 취소 · Ctrl+Y 다시 실행')
        self.term_import=QPushButton('TSV 가져오기'); self.term_import.clicked.connect(self._import_terms); self.term_export=QPushButton('TSV 내보내기'); self.term_export.clicked.connect(self._export_terms)
        self.term_extract=QPushButton('인명·용어 자동 추출'); self.term_extract.setToolTip('원문에서 자주 나오는 단어 후보만(본문 문장 없이) 모델에 보내 인명·지명·고유 용어와 한국어 표기를 제안받습니다. 결과를 확인·수정한 뒤 번역을 시작하세요. 요청 1회.')
        self.term_extract.clicked.connect(self._extract_terms)
        self.auto_terms=QCheckBox('번역 시작 시 먼저 자동 추출')
        self.auto_terms.setToolTip('파일·붙여넣은 글을 처음 번역할 때(원문이 바뀌었을 때만) 인명·용어 자동 추출을 먼저 한 번 실행하고, 새 항목만 확정 용어집에 더한 뒤 번역을 시작합니다. 이미 있는 항목은 바꾸지 않습니다. 요청 1회 · 보통 몇 초.\n폴더 번역: 각 파일 독립 작품이면 파일마다 따로, 한 작품의 연속 파일이면 새 파일마다 새 이름만 더합니다. 번역하던 파일은 그때 쓴 용어집으로 이어 가며 다시 추출하지 않습니다.')
        try: self.auto_terms.setChecked(bool(load_json(CONFIG_DIR/'app.json').get('auto_extract_terms',True)))
        except Exception: self.auto_terms.setChecked(True)
        self.auto_terms.toggled.connect(self._auto_terms_toggled)
        ta.addWidget(self.term_add); ta.addWidget(self.term_delete); ta.addWidget(self.term_import); ta.addWidget(self.term_export); ta.addWidget(self.term_extract); ta.addWidget(self.auto_terms); ta.addStretch(1); tv.addLayout(ta)
        self.use_common=QCheckBox('공용 용어집 사용')
        self.use_common.setToolTip('번역을 시작할 때 이 용어집을 쌓아 다음 책에도 적용합니다.\n번역이 끝날 때마다 이 책의 확정 용어 중 공용 용어집에 없는 것을 언어별로 쌓아 둡니다(이미 있는 항목은 바꾸지 않음).\n'
                                   '새 책은 인명·용어를 추출할 때 본문에 나오는 공용 항목을 먼저 가져오고(속편의 이름 유지), 나머지는 번역 중 참고 힌트로 씁니다.\n'
                                   '한자가 남은 표기·일반 단어·한 글자 원문은 쌓지 않습니다.')
        # v2.8.0.4: off unless the user turned it on (a new install and 설정 초기화 start off), and
        # the choice is kept, as the box next to it is. The 공용 용어집 itself is never touched.
        try: self.use_common.setChecked(bool(load_json(CONFIG_DIR/'app.json').get('common_terms',False)))
        except Exception: self.use_common.setChecked(False)
        self.use_common.toggled.connect(self._use_common_toggled)
        self.common_btn=QPushButton('공용 용어집'); self.common_btn.clicked.connect(self._open_common_terms)
        nrow.addStretch(1); nrow.addWidget(self.use_common); nrow.addWidget(self.common_btn)   # one line above the table
        self.terms_tab=self._scroll_page(terms); self.tabs.addTab(self.terms_tab,'확정 용어집'); self._common_pulled=[]
        for sig in (self.term_table.model().rowsInserted, self.term_table.model().rowsRemoved, self.term_table.model().modelReset):
            sig.connect(lambda *_: self._update_terms_tab_title())
        self._auto_terms_sha=''; self._auto_terms_passed=False; self._auto_terms_force=False
        self._auto_terms_dialog_force=False; self._auto_terms_declined=set(); self._close_after_extract=False; self._term_source_sha=''
        self._term_locks={}; self._term_internal_edit=False
        self._term_replace=False; self._loading_workspace_option=False
        self._term_thread=None
        self._build_speech_tab()

        guide=QLabel('사용 순서: ① TXT·PDF·EPUB 파일/폴더 선택 → ② 원문 언어·인코딩 확인 → ③ API 키 확인 → ④ 필요하면 작품 메모/확정 용어 추가 → ⑤ 번역 시작. 완료분은 청크마다 저장되어 중단 후 이어서 진행할 수 있습니다.')
        self.settings_toggle.setToolTip(guide.text()); guide.hide()
        # v2.9.0.0: one card for what used to be three strips: what is ready / going on, then the
        # bar, the time and the buttons. While a job runs the status stands in the upper line,
        # where a long file name has room; idle, that line says what is ready.
        dock=QFrame(); dock.setObjectName('themeCard'); theme.style(dock,theme.CARD); dv=QVBoxLayout(dock); dv.setContentsMargins(12,7,10,8); dv.setSpacing(6); self.dock=dock
        self.state_dot=QLabel(); self.state_dot.setFixedSize(9,9)
        self.ready_label=ElidedLabel('준비 상태 확인 중…',mode=Qt.ElideRight); self.busy_line=ElidedLabel('',mode=Qt.ElideRight); self.busy_line.hide()
        self.api_runtime_label=ElidedLabel('API 상태 · 아직 요청 없음',mode=Qt.ElideRight); self.api_runtime_label.setAlignment(Qt.AlignRight|Qt.AlignVCenter)
        for lab in (self.ready_label,self.busy_line,self.api_runtime_label):
            lab.PAD=6; theme.style(lab,'color:{sub};' if lab is self.api_runtime_label else 'color:{ink};font-weight:600;')
        # 번역이 끝나면 재정비 자동 시작 (v2.6.7): beside the API state, the one place it can be
        # changed while a translation runs (고급 설정 is locked then); the same app.json option.
        self.auto_refine=QCheckBox('끝나면 재정비 자동 시작')
        self.auto_refine.blockSignals(True); self.auto_refine.setChecked(auto_refine_enabled()); self.auto_refine.blockSignals(False)
        self.auto_refine.toggled.connect(self._auto_refine_toggled)
        api_row=QHBoxLayout(); api_row.setSpacing(10); api_row.addWidget(self.state_dot); api_row.addWidget(self.ready_label,3); api_row.addWidget(self.busy_line,3); api_row.addWidget(self.api_runtime_label,2); api_row.addWidget(self.auto_refine)
        dv.addLayout(api_row); rule=QFrame(); rule.setFixedHeight(1); theme.style(rule,'background:{line};border:0;'); dv.addWidget(rule)
        from .busy_bar import BottomProgressBar, BusyBar
        self.bottom_bar=ResponsiveBottomBar(); self.progress=BottomProgressBar(); self.progress.setValue(0); self.status=StatusLabel('대기 중',maximum=560)
        self.open_result=QPushButton('결과 폴더 열기'); self.open_result.setEnabled(False); self.open_result.clicked.connect(self._open_result_folder)
        self.cleanreader_btn=QPushButton('클린리더로 열기'); self.cleanreader_btn.setEnabled(False); self.cleanreader_btn.clicked.connect(self._open_in_cleanreader)
        self.cleanreader_btn.setToolTip('번역 결과를 야문 클린리더(문단 정리기)로 엽니다. 폴더 번역이면 결과 파일 전체를 일괄 변환 창으로 엽니다.\n'
                                        '처음 한 번 YamoonCleanReader.exe 위치를 고르면 기억합니다. 위치를 바꾸려면 Shift를 누른 채 클릭하세요.')
        self.restart_btn=QPushButton('처음부터 다시'); self.restart_btn.setToolTip('이미 번역한 부분을 쓰지 않고 현재 원문/설정으로 처음부터 다시 번역합니다.\n'
                                        '번역 기록이 있는 소설을 열었을 때만 누를 수 있습니다. 새 소설은 [번역 시작 / 계속]으로 시작하세요.')
        self.restart_btn.clicked.connect(self._restart_translation)
        # The width follows the caption (번역 시작 / 계속 · 번역 중지 · 작업 정리 중… …) with even
        # margins, instead of one fixed width that left 번역 중지 floating in empty space (v2.7.1).
        self.start=StartButton('번역 시작 / 계속'); self.start.setMinimumHeight(36); self.start.setObjectName('mainStart'); self.start.clicked.connect(lambda _=False: self.start_translation(False))
        self.pause_btn=QPushButton('일시정지'); self.pause_btn.setMinimumHeight(36); self.pause_btn.setEnabled(False); self._user_paused=False
        self.pause_btn.setToolTip('진행 중이던 요청 하나를 마무리한 뒤 멈춥니다. [다시 진행]을 누르면 그 자리에서 이어서 번역합니다. (폴더 작업이면 다음 파일도 멈춘 상태로 기다립니다)')
        self.pause_btn.clicked.connect(self._toggle_pause)
        self.time_label=TimeLabel('',maximum=520); theme.style(self.time_label,'color:{sub};')   # v2.7.8.0: no fixed blank space when empty
        self.time_label.setToolTip('번역에 걸린 시간 (사용자 일시정지 시간 제외)')
        self._job_t0=None; self._job_paused_total=0.0; self._job_paused_at=None; self._last_job_seconds=None; self._prog=(0,0); self._prog_start=None
        self._clock=QTimer(self); self._clock.setInterval(1000); self._clock.timeout.connect(self._tick_clock)
        self.busy_bar=BusyBar(); self.busy_bar.hide()   # analysis steps: a calm moving bar, not a stuck 0 % (v2.7.4)
        right=self.bottom_bar.right; self.percent=QLabel('0%'); theme.style(self.percent,'color:{ink};font-weight:700;'); self.progress.percent_label=self.percent
        self.bottom_bar.bind((self.progress,self.busy_bar),self.percent,self.status,self.time_label)
        right.addWidget(self.open_result); right.addWidget(self.cleanreader_btn); right.addWidget(self.restart_btn)
        # [처음부터 다시] stands apart from the run buttons [일시정지] [번역 시작 / 계속] (v2.7.1):
        # it throws the finished part away, so it is not read as the next step of a run.
        right.addSpacing(22); right.addWidget(self.pause_btn); right.addWidget(self.start); dv.addWidget(self.bottom_bar); layout.addWidget(dock)
        # One height for the whole row and a slightly firmer outline, easier on the eyes than the
        # faint default frame (v2.7.1 보완). Only these five buttons; the rest of the window is as it was.
        for b in (self.open_result,self.cleanreader_btn,self.restart_btn,self.pause_btn,self.start):
            b.setProperty('bottomBar',True); b.setFixedHeight(36)
        self.menu=SideMenu(self.tabs); self.menu.help=self._page_help; self.menu.refresh(); self.tabs.menu=self.menu; self._shell.insertWidget(0,self.menu)
        self.menu.items[0].setFocus()
        self.status.shown=self._refresh_dock; self._refresh_dock()

    def _card(self, icon: str, title: str, right: QWidget):
        """A settings card: a tinted heading (icon, title, one small thing at its right end) over a grid."""
        f=QFrame(); f.setObjectName('themeCard'); f.setProperty('settingsCard',True); theme.style(f,theme.CARD)
        v=QVBoxLayout(f); v.setContentsMargins(1,1,1,9); v.setSpacing(7)
        head=QFrame(); head.setObjectName('cardHead'); head.setFixedHeight(34)
        theme.style(head,'QFrame#cardHead{background:{head'+icon+'};border:0;border-top-left-radius:7px;border-top-right-radius:7px;}')
        h=QHBoxLayout(head); h.setContentsMargins(11,4,8,4); h.setSpacing(7)
        pic=theme.set_icon(QLabel(),icon); name=QLabel(title); name.setStyleSheet('font-weight:700;font-size:13px;')
        h.addWidget(pic); h.addWidget(name); h.addStretch(1); h.addWidget(right); v.addWidget(head)
        g=QGridLayout(); g.setContentsMargins(11,0,11,0); g.setHorizontalSpacing(8); g.setVerticalSpacing(7); v.addLayout(g)
        return f,g

    def _page_note(self, icon: str, label: QLabel):
        """The explanation of a page: read once, so it stands in the tooltip of the page's menu
        item instead of taking two lines above the table all the time."""
        self._page_help=getattr(self,'_page_help',{}); self._page_help[icon]=label; label.setParent(self); label.hide()

    def _refresh_dock(self):
        """Which text stands where in the bottom card, and the colour of its dot."""
        try: busy=self._job_busy()
        except (AttributeError,RuntimeError): busy=False
        if busy: self.busy_line.setText(self.status.text())
        self.busy_line.setVisible(busy); self.ready_label.setVisible(not busy); self.status.setVisible(not busy)
        text=self.status.text()
        bad=bool(re.search(r'오류(?! 0)|실패|일시정지 · 부분|열지 못|읽지 못',text)) or self._resume_timer.isActive()
        dot='#D4545B' if bad else theme.BAR_GREEN if busy or self.start.isEnabled() else '#D9A02B'
        if self.state_dot.property('dot')!=dot:
            self.state_dot.setProperty('dot',dot); self.state_dot.setStyleSheet(f'background:{dot};border-radius:4px;')

    def _update_pending_count(self):
        """The red number on [미완료 목록]: places listed there (one per line, else one per file)."""
        rows=self.pending_view.toPlainText().splitlines()
        n=sum(r.startswith(('청크 ','아직 번역 전 ')) for r in rows) or int(any(r.strip() for r in rows))
        menu=getattr(self,'menu',None)
        if menu is not None: menu.set_alert(self.pending_view.parentWidget(),n)

    def _apply_theme(self, name=None):
        from PySide6.QtWidgets import QApplication
        theme.apply(QApplication.instance(),name); self.menu.refresh(); self._mark_suspicious_terms(); self._refresh_dock()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,'_cards'):
            self._place_out_button()

    def _place_out_button(self):
        """[출력 폴더 지정] stands at the end of the 열기 line, so the 저장 box has its room; in a
        window too narrow for that it stands beside the box. The hint shows only where it fits."""
        gap=6; room=(self.width()-self.menu.width()-34)//2-76
        files=self.single_btn.sizeHint().width()+self.recent_btn.width()+self.folder_btn.sizeHint().width()+2*gap+1
        up=room>=files+self.out_btn.sizeHint().width()+gap
        target=self._open_row if up else self._out_row
        if target.indexOf(self.out_btn)<0:
            (self._out_row if up else self._open_row).removeWidget(self.out_btn)
            if up: target.addWidget(self.out_btn)
            else: target.insertWidget(1,self.out_btn)
        used=files+(self.out_btn.sizeHint().width()+gap if up else 0)
        self.paste_hint.setVisible(room-used>=self.paste_hint.fontMetrics().horizontalAdvance('끌어다 놓기 · 붙여넣기')+3*gap)

    def _set_analysis_busy(self, busy: bool, caption: str = '', label: str = ''):
        """An analysis button stays visible, high-contrast, and non-clickable.
        While it runs, the status line and the API state show what is being asked and for
        how long (one-second ticker), so a slow engine never looks like a frozen program."""
        self.start.setProperty('analysisBusy', bool(busy))
        if not hasattr(self,'_analysis_timer'):
            self._analysis_timer=QTimer(self); self._analysis_timer.setInterval(1000)
            self._analysis_timer.timeout.connect(self._refresh_analysis_status)
        if busy:
            self._analysis_label=label or caption; self._analysis_stage=''; self._analysis_t0=time.monotonic()
            self._analysis_timer.start()
            if hasattr(self,'busy_bar'):
                self.progress.hide(); self.busy_bar.start(); self.percent.setText('분석 중')
            # Names / speech analysis is part of the work: before a single file's translation
            # it runs while nothing else holds the PC (v2.6.8).
            self._apply_sleep_prevention(True)
        else:
            self._analysis_timer.stop(); self._analysis_t0=None; self._analysis_note=''
            if hasattr(self,'busy_bar'):
                self.busy_bar.stop(); self.progress.show(); self.percent.setText(self.progress.text())
            # Not let go here: the next step (speech table, the translation) follows at once.
            # Looked at again shortly after, when that step holds the PC or nothing does.
            auto=bool(getattr(self,'_analysis_is_auto',False))
            QTimer.singleShot(1500,lambda a=auto:self._release_awake_if_idle(a))
        if busy:
            self.start.setText(caption)
            self.start.setToolTip(SPEECH_SKIP_TIP if caption==SPEECH_SKIP_CAPTION else '')
            self.start.setEnabled(False)
            # A completed result may remain on disk, but opening it during an
            # analysis is confusing and risks mixing old/new job states.
            self.open_result.setEnabled(False)
            self.cleanreader_btn.setEnabled(False)
        else:
            self.start.setText('번역 시작 / 계속'); self.start.setToolTip('')
            self.open_result.setEnabled(bool(self.last_result_path))
            self.cleanreader_btn.setEnabled(bool(self.last_result_path))
        self.start.style().unpolish(self.start)
        self.start.style().polish(self.start)
        self.start.update(); self._refresh_dock()

    def _connect_stage(self, thread):
        stage=getattr(thread,'stage',None)
        if stage is not None: stage.connect(self._analysis_stage_changed)
        failed=getattr(thread,'attempt_failed',None)
        if failed is not None: failed.connect(self._analysis_attempt_failed)

    def _analysis_log(self, line: str, auto: bool):
        """Name/speech analysis log line. A run started by [번역 시작] keeps its lines and
        writes them after the start (which clears the log for the new job); a run started
        from its own button writes them at once."""
        if auto: self._analysis_lines.append(line)
        else: self.on_worker_issue(line)

    def _analysis_attempt_failed(self, text: str):
        label=getattr(self,'_analysis_kind','')
        self._analysis_log(f'{label} · {text}' if label else text, getattr(self,'_analysis_is_auto',False))

    def _analysis_took(self) -> str:
        t0=getattr(self,'_analysis_t0',None)
        if t0 is None: return ''
        sec=int(time.monotonic()-t0)
        return f'{sec//60}분 {sec%60:02d}초' if sec>=60 else f'{sec}초'

    def _analysis_engine_text(self, engines) -> str:
        return ' → '.join(f'{ENGINE_LABELS.get(e[0],e[0])}({e[2]})' for e in engines) or '없음'

    def _analysis_stage_changed(self, text: str):
        self._analysis_stage=str(text or ''); self._refresh_analysis_status()

    def _refresh_analysis_status(self):
        t0=getattr(self,'_analysis_t0',None)
        if t0 is None or not self._extracting():
            return
        sec=int(time.monotonic()-t0)
        took=f'{sec//60}분 {sec%60:02d}초' if sec>=60 else f'{sec}초'
        stage=getattr(self,'_analysis_stage','')
        # Short line beside the progress bar; the engine/stage detail goes to the API state.
        label=getattr(self,'_analysis_label','')
        short='말투표 만드는 중' if '말투표' in label else ('인명·용어 추출 중' if '용어' in label else label)
        step=analysis_step(stage)
        if step:
            short=step
        line=f'{short} · 경과 {took}'
        if getattr(self,'_speech_skip',False):
            line+=' · 건너뛰는 중…'
        self.status.setText(line)
        if hasattr(self,'api_runtime_label'):
            self.api_runtime_label.setText('API 상태 · '+' · '.join(x for x in (getattr(self,'_analysis_label',''),getattr(self,'_analysis_note',''),stage,f'경과 {took}') if x))

    def _speech_skippable(self) -> bool:
        """An automatic speech-table run before a translation can be skipped from the main
        button: the translation then starts at once without the table."""
        return (self._extracting() and isinstance(self._term_thread, SpeechExtractThread)
                and bool(getattr(self,'_speech_auto',False)) and not getattr(self,'_speech_skip',False))

    def _skip_auto_speech(self):
        if not self._speech_skippable():
            return
        self._speech_skip=True
        self._term_thread.requestInterruption()
        self.start.setEnabled(False)
        self._refresh_analysis_status()

    def _refresh_content_ui(self):
        kind=self.content_kind
        name=self.pm.active.display_name.split(' → ')[0]
        self.profile_hint.setText(name+(' 소설' if kind=='novel' else ' 문서'))
        if kind=='document':
            self.lang_info.setText('일반 문서: 사실·수치·단위·용어·목록을 보존하고, 소설 문체로 윤문하거나 감정·장면을 추가하지 않습니다. 언어별 표기 옵션과 확정 용어는 계속 적용됩니다.'); self.lang_info.setToolTip('')
        else:
            p=self.pm.active
            description=p.ui.get('description') or f'{p.display_name} 번역 규칙이 자동 적용됩니다.'
            self.lang_info.setText(description)
            self.lang_info.setToolTip(f'내장 규칙: 언어 {len(p.language_rules)}개 · 문체 {len(p.style_rules)}개 · 문맥 {len(p.ambiguity_rules)}개 · 용어 힌트 {len(p.lexical_guidance)}개.\n원문에 해당하는 힌트만 전달하며 확정 용어집에 자동 등록하지 않습니다. 아래 옵션은 기본값으로 준비되어 있습니다.')
        if hasattr(self,'sentence_style'):
            self.sentence_style.setEnabled(kind=='novel')   # documents always use the precise document prompt
        if hasattr(self,'book_memory'):
            self.tabs.setTabText(self.tabs.indexOf(self.book_memory.parentWidget()),'작품 메모' if kind=='novel' else '문서 메모')
            self._memo_title.setText('작품 메모 (직접 입력)' if kind=='novel' else '문서 메모 (직접 입력)')
            self.book_memory.setPlaceholderText('책 전체에서 유지할 인물 관계·말투·세계관을 간단히 적으세요.\n예: A는 B에게 반말, B는 A에게 존댓말' if kind=='novel' else '문서 목적·공식 명칭·약어·단위 표기 규칙')
        if getattr(self,'menu',None) is not None: self.menu.refresh()          # the language note in its tooltip

    def _reset_settings(self):
        if self.worker and self.worker.isRunning():return
        cfg=default_settings()
        # The API setup (engines, their order, models, keys) belongs to the API 설정 window
        # and is kept as it is. Earlier builds switched OpenAI/local LLM off here while the
        # engine list still showed them checked, so they silently became "미준비".
        try:
            save_json(CONFIG_DIR/'app.json',cfg)
        except Exception as exc:
            QMessageBox.critical(self,'초기화 실패',str(exc));return
        self.content_kind='novel'
        self._term_cache={}
        # Reset options for the current source in every language. Keep other
        # books, the original TXT, persisted translations and secrets intact.
        state=self.workspace_store.load_all()
        target=self.source_path if self.input_mode=='single' else self.batch_root
        sha=hashlib.sha256(self.source_bytes).hexdigest() if self.input_mode=='single' and self.source_bytes else ''
        for profile in self.pm.all():
            key=self.workspace_store.key(self.input_mode,target,profile.id,sha)
            state[key]={'book_memory':'','language_option':option_spec(profile.id)['choices'][0][1], 'terms':{},'encoding':'auto','mode':'balanced','model':str(self.model.itemData(0) or self.model.itemText(0)),'include_subfolders':False,'batch_relation':'independent','custom_output_dir':'','batch_memory_common':False}
        self.workspace_store.save_all(state)
        for widget in [self.lang,self.model,self.mode,self.encoding,self.lang_option,self.include_sub,self.batch_relation,self.batch_memory_common]:widget.blockSignals(True)
        try:
            detected,_,_=detect_language_bytes(self.source_bytes) if self.source_bytes else (None,0,None)
            initial_profile=(detected+'-ko') if detected in {'ja','zh','en'} else 'zh-ko'
            self.lang.setCurrentIndex(self.lang.findData(initial_profile))
            self.pm.set_active(initial_profile);self._configure_language_option(initial_profile)
            self.model.setCurrentIndex(0);self.mode.setCurrentIndex(self.mode.findData('balanced'));self.encoding.setCurrentIndex(0)
            self.lang_option.setCurrentIndex(0);self.include_sub.setChecked(False);self.batch_relation.setCurrentIndex(0);self.batch_memory_common.setChecked(False)
            self.book_memory.clear();self.term_table.setRowCount(0);self._set_speech_rows([])
            for box,key,default in ((self.korean_punct,'korean_punctuation',True),(self.auto_terms,'auto_extract_terms',True),(self.auto_speech,'auto_speech_table',True),
                                    (self.use_common,'common_terms',False)):
                box.blockSignals(True); box.setChecked(bool(cfg.get(key,default))); box.blockSignals(False)
            self.quote_style.blockSignals(True)
            qi=self.quote_style.findData(str(cfg.get('quote_style','straight'))); self.quote_style.setCurrentIndex(qi if qi>=0 else 0)
            self.quote_style.blockSignals(False)
            from ..speech_levels import speech_mode
            self.speech_mode.blockSignals(True); self.speech_mode.setCurrentIndex(max(0,self.speech_mode.findData(speech_mode(cfg.get('speech_mode'))))); self.speech_mode.blockSignals(False)
        finally:
            for widget in [self.lang,self.model,self.mode,self.encoding,self.lang_option,self.include_sub,self.batch_relation,self.batch_memory_common]:widget.blockSignals(False)
        self._refresh_content_ui();self._refresh_lang_tip();self._apply_theme(cfg.get(theme.THEME_KEY));self.settings_toggle.setChecked(True)
        if self.input_mode=='single' and self.source_bytes:self._encoding_changed()
        elif self.input_mode=='folder':self._rescan_all_batch_files()
        self._update_output_label();self._save_workspace();self._update_ready_state()
        self._sync_auto_refine_box()
        self.status.setText('설정 초기화 완료 · API 설정(엔진·키·모델) 보존')

    def _toggle_settings(self, expanded):
        self.settings_area.setVisible(expanded)
        self.settings_toggle.setText('설정 접기' if expanded else '설정 펼치기')

    def _refresh_lang_tip(self):
        """The help of the language now in the box, however it got there (chosen, detected, restored)."""
        self.lang.setToolTip(self.lang.currentData(Qt.ToolTipRole) or '')

    def _apply_profile(self, profile_id):
        if not profile_id: return
        if hasattr(self,'term_table') and self.pm.active.id!=profile_id:
            self._save_workspace(); self._term_cache[self.pm.active.id]=self._terms()
        p=self.pm.set_active(profile_id); self._configure_language_option(profile_id)
        # (The source is decoded and shown once, below, after this book's saved encoding is loaded.)
        idx=self.lang.findData(profile_id)
        if idx>=0 and self.lang.currentIndex()!=idx:
            self.lang.blockSignals(True); self.lang.setCurrentIndex(idx); self.lang.blockSignals(False)
        self._refresh_lang_tip()
        self.profile_hint.setText(p.ui.get('badge','')); self.lang_info.setText(p.ui.get('description','')); self._refresh_content_ui()
        self._term_internal_edit=True
        self._term_locks={}
        self.term_table.setRowCount(0); terms=dict(p.default_terms); terms.update(self._term_cache.get(profile_id,{}))
        if self.input_mode=='single' and self.source_bytes:
            try:
                sha=hashlib.sha256(self.source_bytes).hexdigest(); saved=Database(DATA_DIR/TRANSLATION_DB_NAME).latest_terms_for_source(sha,profile_id,source_path=self.source_path)
                if saved: terms.update(saved)
            except Exception: pass
        for a,b in terms.items():
            r=self.term_table.rowCount(); self.term_table.insertRow(r); self.term_table.setItem(r,0,QTableWidgetItem(a)); self.term_table.setItem(r,1,QTableWidgetItem(b))
        self._term_internal_edit=False
        self._term_cache[profile_id]=dict(terms)
        if self.input_mode in {'single','folder'}:
            self._load_workspace()
        if self.input_mode=='single' and self.source_bytes:
            try:
                self.source_text,enc=self._decode_source(p.source_language,self.encoding.currentData() or 'auto')
                self.file_label.setText(self._single_label(self.source_path.name,enc,self.source_text,self.source_bytes)); self._set_preview_source(self.source_text); self._rechunk()
            except Exception as e:
                self.source_text=''; self.paragraphs=[]; self.chunks=[]; self.status.setText(f'인코딩 재해석 실패: {e}')
        self._update_ready_state()


        if hasattr(self,'common_btn'): self._update_common_btn()
    def _run_environment_check(self):
        try:
            from ..runtime_audit import self_test_report, secret_store_self_test
            ok1, report1=self_test_report(); ok2, report2=secret_store_self_test()
            ok3, report3=self._db_check_report()
            ok=ok1 and ok2 and ok3
            body=report1+'\n\n'+report2+'\n\n'+report3+'\n\n※ 실제 인터넷/API 연결은 “API 설정 → 선택 키 연결 테스트”에서 확인합니다.'
            if ok:
                QMessageBox.information(self,'환경 점검 정상',body)
                self.status.setText('환경 점검 정상 · 실제 API 연결은 API 설정에서 테스트 가능')
            else:
                QMessageBox.warning(self,'환경 점검 문제 발견',body)
                self.status.setText('환경 점검에서 문제 발견 · 표시된 항목을 확인하세요.')
        except Exception as e:
            QMessageBox.critical(self,'환경 점검 실패',f'{type(e).__name__}: {e}')


    def _db_check_report(self) -> tuple[bool, str]:
        """[환경 점검]: full check of the translation DB on demand (v2.7.0). A damaged file
        is noted and repaired right after the report (no job runs while this is open)."""
        path=DATA_DIR/TRANSLATION_DB_NAME
        if not path.exists():
            return True,'TRANSLATION_DB=PASS (아직 번역 기록 없음)'
        from PySide6.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            size=path.stat().st_size
            ok,detail=check_integrity(path)
        except Exception as e:
            return True,f'TRANSLATION_DB=SKIP (검사하지 못함 · {type(e).__name__}: {e})'
        finally:
            QApplication.restoreOverrideCursor()
        if ok:
            try:
                cfg=load_json(CONFIG_DIR/'app.json') if (CONFIG_DIR/'app.json').exists() else {}
                cfg['db_checked_at']=int(time.time()); save_json(CONFIG_DIR/'app.json',cfg)
            except Exception:
                pass
            return True,f'TRANSLATION_DB=PASS (번역 기록 DB {size/1e6:,.1f}MB 정밀 검사 정상)'
        note_damage(path,detail)
        QTimer.singleShot(0,self._db_damage_tick)
        return False,f'TRANSLATION_DB=FAIL (손상 발견 · 바로 복구합니다)\n{detail[:300]}'

    def open_advanced(self):
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self,'번역 중','번역 작업이 끝나거나 중지된 뒤 고급 설정을 변경하세요.'); return
        try:
            dlg=AdvancedSettingsDialog(self)
        except Exception as e:
            QMessageBox.critical(self,'고급 설정 열기 실패',f'{type(e).__name__}: {e}'); return
        if dlg.exec():
            self._sync_auto_refine_box()
            self._sync_overview_option()
            new_kind=canonical_kind(dlg.cfg.get('content_kind'))
            if new_kind!=self.content_kind:
                self.content_kind=new_kind; self.mode.setCurrentIndex(self.mode.findData('balanced'))
                choice='mandarin_names' if new_kind=='document' and self.pm.active.id=='zh-ko' else option_spec(self.pm.active.id)['choices'][0][1]
                self.lang_option.setCurrentIndex(self.lang_option.findData(choice))
            self._refresh_content_ui()
            if self.input_mode=='single' and self.source_text:
                self._rechunk()
            self._apply_theme(theme.canonical(dlg.cfg.get(theme.THEME_KEY)))
            self.status.setText('고급 설정 저장 완료 · 다음 번역 요청부터 적용됩니다.')
            self._update_ready_state()

    def open_db_cleanup(self, owner=None):
        """[번역 기록 정리] of 고급 설정 (v2.7.51). Never while any job is alive: a run, an
        analysis, a wait to resume, a folder between files, or a 재정비 window."""
        if self._job_busy() or getattr(self,'_refining',False):
            QMessageBox.information(owner or self,'작업 중','번역·분석·재정비가 끝나거나 중지된 뒤 정리하세요.'); return
        self._stop_db_check()      # the weekly record check must not read while the file is rewritten
        from .db_cleanup_dialog import DbCleanupDialog
        from .. import resume_work
        notes={slot: resume_work.get(slot) for slot in resume_work.SLOTS}
        open_path=self.source_path if (self.input_mode=='single' and self.source_path) else None
        dlg=DbCleanupDialog(notes,open_path,owner or self)
        dlg.exec()
        if dlg.result_text:
            self.status.setText('번역 기록 정리 · '+dlg.result_text)
        self._update_ready_state()

    def open_refinement_run(self):
        if self._job_busy():
            QMessageBox.information(self, '번역 작업 중',
                '번역 작업이 끝난 뒤 한국어 재정비를 시작하세요.\n'
                '자동 재개를 기다리거나 용어·말투를 분석하는 동안도 번역 작업 중입니다.\n'
                '두 작업이 같은 로컬 LLM을 함께 쓰면 둘 다 느려지고, 절전 방지·PC 종료도 엉킬 수 있습니다.')
            return
        from .refinement_run_dialog import RefinementRunDialog
        self._run_refinement_window(RefinementRunDialog(self))

    AUTO_REFINE_TIP=('번역이 끝까지 끝나면(미번역 자동 재시도까지 마친 뒤) 한국어 소설 재정비 창을 열고\n'
                     '번역 결과 TXT를 바로 다듬기 시작합니다. 번역 때의 확정 용어집·인물 말투표를 그대로 씁니다.\n'
                     '번역 중에도 켜고 끌 수 있으며, 고급 설정의 같은 항목과 함께 바뀝니다.\n'
                     '켜 두면 번역 완료 안내 창 없이 넘어가고, PC 종료 확인은 재정비 결과를 저장한 뒤에 뜹니다.\n'
                     '폴더(연속) 번역이면 파일마다 번역 → 재정비를 마친 뒤 다음 파일로 넘어가고,\n'
                     'PC 종료 확인은 마지막 파일의 재정비까지 끝난 뒤 한 번만 뜹니다.\n'
                     '미번역이 남은 미완료 결과(.ko.partial.txt)도 재정비합니다. 나중에 번역을 마치고 다시 재정비하면\n'
                     '다듬어 둔 문단은 이어 쓰고 새로 번역된 문단만 다듬습니다.')

    def _refresh_auto_refine_box(self):
        """Usable with a refinement-ready (local LLM) API setup, for a single file and a folder
        run; otherwise greyed with the reason in the tooltip. The stored choice is kept and
        comes back when it is usable again."""
        box=getattr(self,'auto_refine',None)
        if box is None:
            return
        from .refinement_run_dialog import refinement_route_problem
        problem=refinement_route_problem(self.secrets)
        if problem:
            box.setEnabled(False); box.setToolTip('지금은 쓸 수 없습니다 · '+problem+'\n\n'+self.AUTO_REFINE_TIP); return
        box.setEnabled(True); box.setToolTip(self.AUTO_REFINE_TIP)

    def _sync_auto_refine_box(self):
        """After 고급 설정 or 설정 초기화 wrote app.json."""
        self.auto_refine.blockSignals(True); self.auto_refine.setChecked(auto_refine_enabled()); self.auto_refine.blockSignals(False)
        self._refresh_auto_refine_box()

    def _auto_refine_toggled(self, on: bool):
        try:
            cfg=load_json(CONFIG_DIR/'app.json'); cfg[AUTO_REFINE_KEY]=bool(on); save_json(CONFIG_DIR/'app.json',cfg)
        except Exception as exc:
            self.status.setText(f'재정비 자동 시작 설정 저장 실패 · 이번 실행에만 적용 ({type(exc).__name__})')
        if self._job_busy():
            self.on_worker_issue('재정비 자동 시작 · '+('켬 · 번역이 끝나면 재정비를 바로 시작합니다' if on else '끔'))
            resume_work.update('translation',{},auto_refine=bool(on))   # the running job's note follows the choice

    def _auto_refine_wanted(self) -> bool:
        box=getattr(self,'auto_refine',None)
        return bool(box is not None and box.isChecked() and box.isEnabled() and self.input_mode in ('single','folder'))

    def _auto_refine_target(self):
        """(path, '') when the finished result can be refined, else (None, why not)."""
        from .refinement_run_dialog import refinement_route_problem
        from ..refinement_runtime import MAX_REFINEMENT_BYTES, MAX_REFINEMENT_LABEL
        path=getattr(self,'last_result_path',None)
        if not path or not Path(path).is_file():
            return None,'번역 결과 TXT를 찾을 수 없습니다'
        path=Path(path)
        if not path.name.lower().endswith('.txt'):
            return None,'번역 결과가 TXT가 아닙니다'
        # An unfinished result (.ko.partial.txt) is refined too (v2.6.7): when the translation
        # is finished later, its refinement takes these edits and edits only the new paragraphs.
        problem=refinement_route_problem(self.secrets)
        if problem:
            return None,problem
        try:
            if path.stat().st_size>=MAX_REFINEMENT_BYTES:
                return None,f'결과 TXT가 {MAX_REFINEMENT_LABEL} 이상이라 재정비할 수 없습니다'
        except OSError:
            return None,'번역 결과 TXT를 읽을 수 없습니다'
        return path,''

    def _start_retry_round(self):
        """An automatic retry round of a single file (the PC was kept awake for it)."""
        try:
            self.start_translation()
        finally:
            if not self._job_busy():
                self._apply_sleep_prevention(False)     # it did not start: nothing holds the PC

    def _start_auto_refinement(self, path, note: str):
        try:
            if self.worker is not None and self.worker.isRunning():
                self.worker.wait(10000)      # the finished signal can arrive a moment before the thread ends
            if self._job_busy():
                self.on_worker_issue('재정비 자동 시작 건너뜀 · 번역 작업이 아직 진행 중입니다'); return
            from .refinement_run_dialog import RefinementRunDialog
            self._run_refinement_window(RefinementRunDialog(self, auto_source=path, auto_note=note))
        finally:
            # The window held the PC from its start and let it go at its end; this only covers a
            # window that never started (kept awake for the hand-over until now).
            if not self._job_busy():
                self._apply_sleep_prevention(False)

    def _finish_notice(self, title: str, text: str):
        """The usual completion message; with 재정비 자동 시작 on it closes by itself."""
        if self._auto_refine_wanted():
            show_timed_information(self,title,text)
        else:
            QMessageBox.information(self,title,text)

    # ------------------------------------------------------------ 이전 작업 이어 열기 (v2.6.8)
    # A job that starts leaves a note (resume_work); a job that reaches its end removes it.
    # At the next start (app.main) the user is asked once per note whether to open that work
    # again with the settings it ran with. Opening starts nothing: [번역 시작 / 계속] /
    # [재정비 시작] go on from the saved records, exactly as after opening it by hand.

    def _unfinished_entry(self):
        """The note for the job about to start, or None (pasted / edited text in the
        program's own folder is not reopened)."""
        box=getattr(self,'auto_refine',None)
        refine=bool(box is not None and box.isChecked())
        profile=self.pm.active.id
        if self.input_mode=='single':
            if getattr(self,'_paste_active',False) or not self.source_path: return None
            return {'kind':'single','path':str(self.source_path),'profile':profile,'source_sha':hashlib.sha256(self.source_bytes).hexdigest(),'auto_refine':refine,'percent':-1}
        if self.input_mode=='folder' and self.batch_root:
            return {'kind':'folder','root':str(self.batch_root),'profile':profile,'auto_refine':refine,
                    'selection':[str(p) for p in self.batch_selection] if self.batch_selection else None,
                    'excluded':sorted(self.batch_excluded),'include_sub':bool(self.include_sub.isChecked()),
                    'relation':self.batch_relation.currentData(),'relation_label':self.batch_relation.currentText(),
                    'memory_common':bool(self.batch_memory_common.isChecked()),
                    'skip_root':str(self._batch_skip_root(self.batch_root)),
                    'names':[str(p) for p in self.batch_files],'current':None,
                    'files':len(self.batch_files),'next':0}
        return None

    def _mark_unfinished(self):
        try:
            entry=self._unfinished_entry()
            if entry is None: return
            old=resume_work.get('translation') or {}
            same=(old.get('kind')==entry['kind'] and resume_work._same(old.get('path') or old.get('root'),entry.get('path') or entry.get('root')))
            if entry['kind']=='single':
                entry['fresh_start']=bool(self._force_restart)
                if not self._force_restart:
                    if same and old.get('source_sha')==entry.get('source_sha') and old.get('profile')==entry.get('profile'):
                        entry['percent']=old.get('percent',-1)
                        if old.get('job_uid'): entry['job_uid']=old['job_uid']
                    if not entry.get('job_uid'):
                        db=Database(DATA_DIR/TRANSLATION_DB_NAME)
                        row=db.latest_project_for_source(entry['source_sha'], self.pm.active.source_language, self.pm.active.id, source_path=self.source_path)
                        if row is not None: entry['job_uid']=row['job_uid']
            elif entry['kind']=='folder' and same and not self._force_restart and old.get('profile')==entry.get('profile'):
                entry['jobs']=dict(old.get('jobs') or {})
            self._resume_percent=None                       # the next progress of this job is written
            resume_work.mark('translation',entry)
        except Exception:
            pass

    def _note_unfinished_folder_progress(self):
        if self.input_mode=='folder' and self.batch_root:
            cur=self.batch_files[self.batch_index] if 0<=self.batch_index<len(self.batch_files) else None
            resume_work.update('translation',{'kind':'folder','root':str(self.batch_root)},
                               next=int(self.batch_index),files=len(self.batch_files),current=str(cur) if cur else None)

    def _clear_unfinished(self):
        path=self.source_path if self.input_mode=='single' else self.batch_root if self.input_mode=='folder' else None
        if path is None: return
        key='path' if self.input_mode=='single' else 'root'
        resume_work.clear('translation',{'kind':self.input_mode,key:str(path)})

    def offer_previous_work(self):
        """Program start: one question for each job that did not reach its end."""
        if self._job_busy() or self._extracting(): return
        asks,dropped=resume_work.review()
        if dropped:
            # Nothing left to open (files deleted or moved): no question, one line to say why.
            for why in dropped: self._log_line('이전 작업 · '+why+' · 열 것이 없어 묻지 않고 기록만 지웠습니다')
            self.status.setText('이전 작업 · '+dropped[0]+' · 열 것이 없어 묻지 않았습니다')
        self._resume_queue=asks
        self._resume_opened_main=False
        self._ask_next_previous_work()

    def _ask_next_previous_work(self):
        queue=getattr(self,'_resume_queue',None) or []
        if not queue or self._job_busy() or self._extracting(): return
        slot,entry,info=queue.pop(0)
        if entry.get('kind') in ('single','folder') and getattr(self,'_resume_opened_main',False):
            # The main window already holds the work just opened; a second one would replace it.
            # Its note stays and is asked about at the next start.
            self._log_line('이전 작업 · '+Path(str(entry.get('path') or entry.get('root'))).name+' 도 끝나지 않았습니다 · 지금 연 작업을 마친 뒤 다음에 켤 때 다시 묻습니다')
            QTimer.singleShot(0,self._ask_next_previous_work); return
        box=QMessageBox(QMessageBox.Question,'이전 작업 이어 하기',resume_work.question_text(entry,info),parent=self)
        opened=box.addButton('열기',QMessageBox.AcceptRole)
        box.addButton('열지 않음',QMessageBox.RejectRole)
        box.setDefaultButton(opened)
        self._resume_box=box
        # Not modal-blocking (open, not exec): the window works normally behind it.
        box.finished.connect(lambda _r=0,b=box,s=slot,e=entry,o=opened: self._previous_work_answered(b,s,e,o))
        box.open()

    def _previous_work_answered(self, box, slot, entry, opened):
        clicked=box.clickedButton()
        self._resume_box=None
        try: box.deleteLater()
        except Exception: pass
        if clicked is opened:
            # Looked at again: files may have gone while the question was open.
            verdict,entry,info=resume_work.inspect(entry,resume_work.get('translation'))
            if verdict=='defer':
                self._log_line('이전 작업 · '+str(info))
                self.status.setText(str(info))
            elif verdict!='ask':
                resume_work.clear(slot)
                why=str(info or '이전 작업의 파일이 없어졌습니다')
                self._log_line('이전 작업 · '+why+' · 열지 못하고 기록만 지웠습니다')
                self.status.setText('이전 작업 · '+why)
            else:
                try:
                    if entry.get('kind') in ('single','folder'): self._resume_opened_main=True
                    self._reopen_previous_work(slot,entry,info)
                except Exception as e:
                    self.status.setText(f'이전 작업을 열지 못했습니다 · {type(e).__name__}: {e}')
        elif clicked is not None:
            # "열지 않음": the note goes; the saved records stay (opening it by hand still goes on).
            resume_work.clear(slot)
        # Closed with the window's X: the note stays and is asked about next time.
        QTimer.singleShot(0,self._ask_next_previous_work)

    def _reopen_previous_work(self, slot, entry, info=None):
        info=info or {}
        kind=entry.get('kind')
        if kind=='refine':
            from .refinement_run_dialog import RefinementRunDialog
            self._run_refinement_window(RefinementRunDialog(self,preset_source=entry.get('path'),preset_output=entry.get('output')))
            return
        if kind=='single':
            entry=dict(entry)
            if info.get('recover_source'):
                reason=('원본 내용이 변경되었습니다.' if info.get('source_changed') else '원본 파일을 찾을 수 없습니다.')
                if QMessageBox.question(self,'보존 원문 복구',reason+'\nDB의 보존 원문을 별도 파일로 복구할까요?\n현재 파일은 덮어쓰지 않습니다. PDF·EPUB은 추출 텍스트로 복구합니다.',
                                        QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
                    return
                from ..job_recovery import recover_source
                original=Path(entry['path'])
                old_key=self.workspace_store.key('single',original,entry['profile'],entry['source_sha'])
                saved=self.workspace_store.get(old_key)
                recovered=recover_source(DATA_DIR,entry)
                entry['path']=str(recovered)
                if saved:
                    self.workspace_store.put(self.workspace_store.key('single',recovered,entry['profile'],entry['source_sha']),saved)
                resume_work.mark('translation',entry)
            self._open_txt_path(str(entry['path']))
            if self.input_mode!='single' or not self.source_path or not resume_work._same(str(self.source_path),str(entry['path'])):
                return
            if entry.get('source_sha') and hashlib.sha256(self.source_bytes).hexdigest()!=entry['source_sha']:
                QMessageBox.warning(self,'이전 원문 변경','열린 원문과 이전 작업의 원문이 다릅니다. 이전 작업을 자동으로 이어 쓰지 않습니다. 기존 기록은 보존됩니다.')
                self.status.setText('이전 작업의 원문이 변경됨 · 새 작업으로 열림')
                return
            self._resume_force_fresh=bool(entry.get('fresh_start') and not entry.get('job_uid'))
            self._restore_auto_refine(entry)
            if entry.get('result_gone'):
                self._log_line(f"이전 작업 열기 · 재정비하던 결과 TXT({entry['result_gone']})가 없어 원문을 열었습니다 · [번역 시작 / 계속]을 누르면 "
                               '저장된 번역으로 결과를 다시 만들고 재정비 자동 시작으로 재정비를 이어 합니다')
                self.status.setText('원문을 열었습니다 · [번역 시작 / 계속]을 누르면 결과를 다시 만들고 재정비를 이어 합니다')
                return
            self._log_line('이전 작업 열기 · 끝나지 않은 번역을 그때 설정으로 열었습니다 · [번역 시작 / 계속]을 누르면 번역한 곳부터 이어집니다')
            self.status.setText('이전 작업을 열었습니다 · [번역 시작 / 계속]을 누르면 이어서 번역합니다')
            return
        if kind=='folder':
            pid=entry.get('profile')
            idx=self.lang.findData(pid) if pid else -1
            if idx>=0 and idx!=self.lang.currentIndex():
                self.lang.setCurrentIndex(idx)          # the folder's language, before its settings are read
            sel=[p for p in (entry.get('selection') or []) if Path(str(p)).is_file()]
            self._open_folder_path(str(entry['root']),selection=sel or None)
            # The run's own folder settings (what the folder's saved settings may not have yet).
            if not sel:
                self.include_sub.blockSignals(True); self.include_sub.setChecked(bool(entry.get('include_sub'))); self.include_sub.blockSignals(False)
            ridx=self.batch_relation.findData(entry.get('relation'))
            if ridx>=0: self.batch_relation.setCurrentIndex(ridx)
            self.batch_memory_common.setChecked(bool(entry.get('memory_common')))
            self._update_batch_memory_mode()
            self.batch_excluded={str(x) for x in (entry.get('excluded') or [])}
            self._scan_batch_files()
            self.batch_files=preserve_file_order(self.batch_files,entry.get('names') or [])
            self._refresh_job_table(); self._save_workspace(); self._update_ready_state()
            self._restore_auto_refine(entry)
            gone=info.get('gone') or []
            if gone:
                names=', '.join(Path(str(x)).name for x in gone[:5])+(f' 외 {len(gone)-5:,}개' if len(gone)>5 else '')
                self._log_line(f'이전 작업 열기 · 그때 있던 파일 중 {len(gone):,}개가 지워졌거나 옮겨져 건너뜁니다: {names} · 지금 {len(self.batch_files):,}개')
            self._log_line('이전 작업 열기 · 끝나지 않은 일괄 번역을 그때 목록과 설정으로 열었습니다 · [번역 시작 / 계속]을 누르면 '
                           '끝난 파일은 건너뛰고 하던 파일(번역 · 재정비)부터 이어집니다')
            self.status.setText('이전 일괄 작업을 열었습니다 · [번역 시작 / 계속]을 누르면 이어서 진행합니다')

    def _restore_auto_refine(self, entry):
        box=getattr(self,'auto_refine',None)
        if box is not None and 'auto_refine' in entry and box.isChecked()!=bool(entry['auto_refine']):
            box.setChecked(bool(entry['auto_refine']))     # saved like a click (app.json)

    def open_api(self, first_provider=None):
        raw=(self.secrets.get('gemini') or {}).get('keys',[]); records=normalize_key_records(raw)
        oai=dict(self.secrets.get('openai') or {})
        try:
            pcfg=load_json(CONFIG_DIR/'providers.json')
            orow=next((x for x in pcfg.get('providers',[]) if x.get('id')=='openai'),{})
            oendpoint=str(orow.get('endpoint') or 'https://api.openai.com/v1/responses')
            if not oai.get('model'): oai['model']=str(orow.get('default_model') or 'gpt-6.1-sol')
        except Exception:
            oendpoint='https://api.openai.com/v1/responses'
        editing=dict(self.secrets.get('refinement_editing') or {})
        if not editing:
            try:
                from ..refinement_engines import load_routes
                editing=dict(load_routes()['editing'])
            except (OSError, ValueError):
                editing={'provider':'local','model':''}
        analysis_settings=dict(self.secrets.get('extraction_engines') or {})
        if not analysis_settings:
            try:
                from ..refinement_engines import load_routes
                legacy_analysis=load_routes()['analysis']
                if legacy_analysis.get('model'):
                    analysis_settings={'terms':legacy_analysis['provider'],'speech':legacy_analysis['provider'],
                                       'model':legacy_analysis['model']}
            except (OSError, ValueError):
                pass
        dlg=ApiDialog([r.to_dict() for r in records],self._selected_model_id(),oai,oendpoint,self,local_settings=dict(self.secrets.get('local') or {}),engines=self.secrets.get('engines'),extraction_engines=analysis_settings,refinement_editing=editing)
        if first_provider in ('gemini', 'openai', 'local') and not self._ready_engines():
            # First-use shortcut: prepare only the selected engine in this unsaved dialog.
            for i in range(dlg.engine_list.count()):
                item=dlg.engine_list.item(i)
                item.setCheckState(Qt.Checked if item.data(Qt.UserRole)==first_provider else Qt.Unchecked)
            if first_provider=='local' and not analysis_settings:
                dlg.analysis_engine.setCurrentIndex(dlg.analysis_engine.findData('local'))
            dlg.tabs.setCurrentIndex(dlg._tab_of[first_provider])
        if dlg.exec():
            try:
                names=[dlg.local_model.itemText(i) for i in range(dlg.local_model.count())]
                ep=dlg.local_endpoint.text().strip()
                if ep and names: self._local_model_names[ep]=names; self._alt_engine=''
            except Exception: pass
            payload=dlg.settings_payload(); gmodel=str(payload.pop('gemini_model','') or '').strip()
            candidate=dict(self.secrets); candidate.update(payload)
            try: self.secret_store.save(candidate)
            except Exception as e:
                QMessageBox.critical(self,'API 설정 저장 실패',f'API 설정을 안전하게 저장하지 못했습니다. 기존 저장 내용은 유지됩니다.\n{type(e).__name__}: {e}'); return
            self.secrets=candidate
            self._alt_engine=''  # explicit settings save must override stale focus guard
            if gmodel and gmodel!=self._selected_model_id():   # the Gemini model chosen in the dialog = the main-window box
                idx=self.model.findData(gmodel)
                if idx>=0: self.model.setCurrentIndex(idx)
                else: self.model.setCurrentText(gmodel)
                self._save_workspace()
            self.status.setText('API 설정 저장 완료 · 번역 엔진: '+(' → '.join(ENGINE_LABELS[n] for n in self._engine_order()) or '없음')); self._update_ready_state()


    def _prepare_new_input(self, encoding: str='auto'):
        self._resume_force_fresh=False
        self._retry_rounds=0
        """Persist the current book state, then clear all book-scoped UI/cache state."""
        self._save_workspace()
        self.encoding.blockSignals(True); self.encoding.setCurrentIndex(max(0,self.encoding.findData(encoding))); self.encoding.blockSignals(False)
        # v2.9.0.0: the bar, time and API state of the work before do not stay for the new source.
        self.progress.setRange(0,1); self.progress.setValue(0); self.time_label.setText(''); self._last_job_seconds=None; self._prog=(0,0)
        self.api_runtime_label.setText('API 상태 · 아직 요청 없음')
        self._term_cache = {}
        if hasattr(self, 'term_table'):
            self.term_table.setRowCount(0)
        if hasattr(self, 'speech_table'):
            self._set_speech_rows([])
        if hasattr(self, 'book_memory'):
            self.book_memory.clear()
        if hasattr(self, 'error_view'):
            self.error_view.clear();self.pending_view.clear()
        self.last_result_path = None
        if hasattr(self, 'open_result'):
            self.open_result.setEnabled(False); self.cleanreader_btn.setEnabled(False)
        self.batch_context = ''
        self.batch_excluded = set()
        self._output_fallback = None
        if hasattr(self, 'include_sub'):
            self.include_sub.blockSignals(True); self.include_sub.setChecked(False); self.include_sub.blockSignals(False)
        if hasattr(self, 'batch_relation'):
            self.batch_relation.blockSignals(True); self.batch_relation.setCurrentIndex(0); self.batch_relation.blockSignals(False)
        if hasattr(self,'batch_memory_common'):
            self.batch_memory_common.blockSignals(True); self.batch_memory_common.setChecked(False); self.batch_memory_common.blockSignals(False)
        self._completion_message = ''
        self._last_worker_status = ''
        self._paste_active = False
        self._paste_origin_dir = None
        self._origin_kind = ''
        self._auto_terms_sha = ''
        self._lang_chosen = False
        self._terms_declined_saved = False; self._speech_done_saved = False
        self._paste_lang_locked = False
        self._batch_marks = {}; self._batch_scope = None; self._batch_job_terms = None; self._batch_rename = None
        self._batch_auto_terms = set(); self._batch_auto_speech = set()
        if hasattr(self,'view_result_btn'): self._view_file=None; self._batch_view=None; self._set_result('')

    def open_txt(self):
        if self._extracting(): return   # the extraction finishes first (a few seconds)
        fn,_=QFileDialog.getOpenFileName(self,'번역할 TXT·PDF·EPUB 파일 선택','','TXT·PDF·EPUB (*.txt *.pdf *.epub);;Text files (*.txt);;PDF (*.pdf);;EPUB (*.epub)')
        if not fn:return
        self._open_txt_path(fn)

    def _source_doc_kind(self) -> str:
        """'PDF' / 'EPUB' when the open single source is such a book (its text was taken out), else ''."""
        if not self.source_path or getattr(self,'_paste_active',False):
            return ''
        return document_kind(self.source_path)

    def _decode_source(self, language, encoding):
        """Text of the open single source; a PDF/EPUB's text is kept as taken out (no TXT encoding)."""
        kind=self._source_doc_kind()
        if kind:
            return self.source_bytes.decode('utf-8'), getattr(self,'_doc_label','') or f'{kind} · 글자 추출'
        if getattr(self,'_paste_active',False):
            # Text from the 원문 window was saved as UTF-8: never read it with a TXT encoding setting.
            return self.source_bytes.decode('utf-8'), 'UTF-8'
        # Opening a book decodes it once: the same bytes with the same language and
        # encoding setting give the same text (a large TXT took seconds per decode).
        key=(language, encoding or 'auto')
        cache=getattr(self,'_decode_cache',None)
        if cache and cache[0] is self.source_bytes and cache[1]==key:
            return cache[2], cache[3]
        text,label=decode_txt_bytes(self.source_bytes,language,encoding)
        self._decode_cache=(self.source_bytes,key,text,label)
        return text,label

    @staticmethod
    def _no_text_reason(p: Path) -> str:
        return '문자 인식(OCR)이 필요한 PDF (글자 없는 스캔 PDF)' if document_kind(p)=='PDF' else '글자가 없는 EPUB (그림으로만 된 책)'

    def _read_source(self, p: Path, encoding: str|None=None):
        """(text, label, bytes) of a TXT, PDF or EPUB; a PDF/EPUB shows a wait cursor while its text is taken out."""
        kind=document_kind(p)
        if not kind:
            return read_source_file(p,self.pm.active.source_language,encoding or self.encoding.currentData() or 'auto')
        from PySide6.QtWidgets import QApplication
        self.status.setText(f'{kind}에서 글자를 꺼내는 중 · {p.name}')
        QApplication.setOverrideCursor(Qt.WaitCursor)
        def progress(done, total):
            if done==total or done%10==0:
                self.status.setText(f'{kind}에서 글자를 꺼내는 중 · {p.name} · {done:,}/{total:,}쪽'); QApplication.processEvents()
        try:
            QApplication.processEvents()
            return read_source_file(p,self.pm.active.source_language,progress=progress,cache_dir=DATA_DIR/'cache'/'pdf_text')
        finally:
            QApplication.restoreOverrideCursor()

    # A file at least this big gets a visible "opening" note: reading, splitting into
    # paragraphs and showing a book of tens of MB keeps the window busy for a while.
    OPEN_NOTE_BYTES = 1_000_000

    def _busy_note_show(self, text: str):
        """A clear note in the middle of the window plus a wait cursor, painted before the
        window gets busy (it cannot repaint while a big book is being prepared)."""
        from PySide6.QtWidgets import QApplication
        if getattr(self,'_busy_note',None) is not None:
            return False
        lab=QLabel(text,self); lab.setObjectName('busyNote'); lab.setAlignment(Qt.AlignCenter)
        lab.setStyleSheet('QLabel#busyNote{background:palette(base);color:palette(text);border:1px solid palette(highlight);'
                          'border-radius:10px;padding:18px 30px;font-size:15px;font-weight:600;}')
        lab.adjustSize(); lab.move(max(0,(self.width()-lab.width())//2), max(0,(self.height()-lab.height())//3))
        lab.show(); lab.raise_(); self._busy_note=lab
        self.status.setText(text.replace('\n',' · '))
        QApplication.setOverrideCursor(Qt.WaitCursor)
        for _ in range(3):
            QApplication.processEvents()
        return True

    def _busy_note_hide(self):
        from PySide6.QtWidgets import QApplication
        lab=getattr(self,'_busy_note',None)
        if lab is None:
            return
        self._busy_note=None; lab.hide(); lab.deleteLater()
        QApplication.restoreOverrideCursor()

    def _open_note_text(self, p: Path) -> str:
        try:
            size=p.stat().st_size
        except OSError:
            return ''
        if size<self.OPEN_NOTE_BYTES and not document_kind(p):
            return ''
        mb=size/1_000_000
        return f'파일을 여는 중입니다…\n{p.name} · {mb:,.1f}MB\n큰 파일은 잠시 걸립니다. 그대로 기다려 주세요.'

    def _open_txt_path(self, fn):
        note=self._open_note_text(Path(fn))
        if note:
            self._busy_note_show(note)
        try:
            self._open_txt_path_now(fn)
        finally:
            self._busy_note_hide()

    def _open_txt_path_now(self, fn):
        p=Path(fn); kind=document_kind(p)
        # v2.9.0.0: a book is opened with automatic detection, not with the 인코딩 chosen by hand
        # for the book before it (its own saved choice comes back in _load_workspace). Only a file
        # the detection cannot read is tried with the encoding now in the box.
        chosen=self.encoding.currentData() or 'auto'; used='auto'
        try:
            try:
                text,enc,raw=self._read_source(p,'auto')
            except UnicodeError:
                if kind or chosen=='auto': raise
                text,enc,raw=self._read_source(p,chosen); used=chosen
        except NoTextError as e:
            self._busy_note_hide(); reason=self._no_text_reason(p)
            QMessageBox.information(self,reason.split(' (')[0],str(e)); self.status.setText(f'{p.name} · {reason}라 열지 않았습니다'); return
        except SourceTextError as e:
            self._busy_note_hide()
            QMessageBox.warning(self,f'{kind}를 열 수 없음',str(e)); self.status.setText(f'{p.name} · {kind}를 열지 못했습니다'); return
        except Exception as e:
            self._busy_note_hide(); QMessageBox.critical(self,'파일을 열 수 없음',f'{kind or "TXT"}를 읽지 못했습니다.\n{e}'); return
        self._prepare_new_input(used)
        self.input_mode='single'; self.batch_relation.setEnabled(False); self.include_sub.setEnabled(False); self._update_batch_memory_mode(); self.batch_root=None; self.batch_files=[]; self.batch_index=-1; self.batch_results={}; self.batch_selection=None
        self.source_path=p; self.source_bytes=raw; self.source_text=text; self._doc_label=enc if kind else ''; self._origin_kind=kind
        if not kind:
            self._decode_cache=(raw,(self.pm.active.source_language,used),text,enc)
        # The 원문 window is filled once, by _apply_profile below (it decodes with the book's
        # saved encoding): filling it here too cost seconds for a large book.
        self.file_label.setText(self._single_label(p.name,enc,text,raw)); self._refresh_job_table()
        target,note=self._auto_source_profile(p,raw)
        if target!=self.pm.active.id:
            # Switch before applying so no empty settings are saved for this book under the old language.
            self.pm.set_active(target)
        self._apply_profile(target); self._update_output_label(); self._update_ready_state(); self.tabs.setCurrentWidget(self.preview_tab)
        if note: self.status.setText(note)
        self._add_recent(str(p))
        self._note_hidden_marks(text)
        damaged=self._damaged_source_reason()
        if damaged:
            self._busy_note_hide()
            self.status.setText('원문 글자가 깨진 파일로 보입니다 · 번역 전에 원본 파일을 확인하세요')
            QMessageBox.warning(self,'원문 글자가 깨져 있음',self._damaged_message(damaged))

    def _note_hidden_marks(self, text):
        """Say once in the log that the opened book holds invisible marks (zero-width
        characters, often a copyright/distributor mark) and that they are kept (v2.6.3)."""
        try:
            from ..hidden_marks import has_marks, MARK_RE
            if not has_marks(text): return
            found=list(MARK_RE.finditer(text))
            self.on_worker_issue(f'보이지 않는 표식 {len(found):,}곳(문자 {sum(len(m.group(0)) for m in found):,}개) · '
                                 '번역 요청에는 넣지 않고 번역 결과 파일의 같은 문단에 그대로 보존')
        except Exception:
            pass

    def _damaged_source_reason(self) -> str:
        """Why the open single source looks already broken ('' when it looks normal)."""
        if self.input_mode!='single' or not self.source_text:
            return ''
        try:
            return damaged_text_reason(self.source_text,self.pm.active.source_language)
        except Exception:
            return ''

    @staticmethod
    def _damaged_message(reason: str) -> str:
        return (reason+'\n\n이런 파일은 프로그램이 되돌릴 수 없고, 번역하면 본문도 확정 용어집도 엉터리로 나옵니다. '
                '처음 받은 원본 파일을 다시 구해 다른 프로그램에서 저장하지 말고 그대로 여세요.')

    def _auto_source_profile(self, path: Path, raw: bytes) -> tuple[str, str]:
        """The language profile to open a TXT/PDF/EPUB with: the detected source language when
        the detection is confident, unless the user picked the current language for this book
        in the language box before. Settings saved for other reasons (opening it under that
        language in an older build, settings reset) do not block the detection."""
        current=self.pm.active.id
        try:
            detected,confidence,_enc=detect_language_bytes(raw[:262144])   # the bytes already read; a cut character is tolerated
        except Exception:
            return current,''
        want=f'{detected}-ko' if detected in {'zh','ja','en'} and confidence>=0.70 else ''
        if not want or want==current or self.lang.findData(want)<0:
            return current,''
        try:
            sha=hashlib.sha256(raw).hexdigest()
            if self.workspace_store.get(self.workspace_store.key('single',path,current,sha)).get('language_chosen'):
                return current,''
        except Exception:
            pass
        names={'zh':'중국어','ja':'일본어','en':'영어'}
        return want,f'원문 언어를 {names[detected]}로 자동 설정했습니다 (원문 문자 분석) · 다르면 원문 언어 칸에서 바꾸세요'

    def open_folder(self):
        if self._extracting(): return   # the extraction finishes first (a few seconds)
        fn=QFileDialog.getExistingDirectory(self,'번역할 TXT·PDF·EPUB 파일이 든 폴더 선택')
        if not fn:return
        self._open_folder_path(fn)

    # ---------------------------------------------------------------- drag & drop
    @staticmethod
    def _dropped_paths(mime) -> list[Path]:
        if not mime or not mime.hasUrls():
            return []
        return [Path(u.toLocalFile()) for u in mime.urls() if u.isLocalFile() and u.toLocalFile()]

    def _drop_busy(self) -> bool:
        return bool((self.worker and self.worker.isRunning()) or self._extracting())

    def _handle_drop(self, paths: list[Path]) -> bool:
        """One TXT/PDF/EPUB file -> open it; one folder -> folder translation. Returns True when handled."""
        if not paths:
            return False
        if self._drop_busy():
            self.status.setText('번역(또는 용어 추출) 중에는 다른 파일을 열 수 없습니다 · 끝나거나 중지한 뒤 끌어다 놓으세요')
            return True
        if len(paths)==1 and paths[0].is_dir():
            self._open_folder_path(str(paths[0])); return True
        if len(paths)==1 and paths[0].is_file() and paths[0].suffix.lower() in SOURCE_SUFFIXES:
            self._open_txt_path(str(paths[0])); return True
        if len(paths)>1 and all(x.is_file() and x.suffix.lower() in SOURCE_SUFFIXES for x in paths):
            # Several files: translated one after another like a folder, but only these files.
            import os
            try:
                root=Path(os.path.commonpath([str(x.parent) for x in paths]))
            except ValueError:
                QMessageBox.information(self,'같은 드라이브의 파일만','서로 다른 드라이브에 있는 파일은 함께 열 수 없습니다. 한 드라이브의 파일만 끌어다 놓으세요.')
                return True
            self._open_folder_path(str(root), selection=paths)
            self.status.setText(f'끌어다 놓은 파일 {len(paths):,}개를 차례로 번역합니다 · 결과: {self._default_output_dir()}')
            return True
        if len(paths)>1 and any(x.is_dir() for x in paths):
            QMessageBox.information(self,'폴더는 하나씩','폴더는 한 번에 하나만 끌어다 놓을 수 있습니다. 여러 파일은 파일만 골라서 끌어다 놓으세요.')
            return True
        QMessageBox.information(self,'TXT·PDF·EPUB 파일만 열 수 있음','TXT·PDF·EPUB 파일 또는 그런 파일이 든 폴더 하나를 끌어다 놓으세요.')
        return True

    def dragEnterEvent(self, event):
        if self._dropped_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if self._dropped_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if self._handle_drop(self._dropped_paths(event.mimeData())):
            event.acceptProposedAction()
        else:
            super().dropEvent(event)

    def eventFilter(self, obj, event):
        # Files dropped on the source pane open the file instead of pasting its path as text;
        # dragging plain text into the pane still works as before.
        from PySide6.QtCore import QEvent
        if event.type() in (QEvent.DragEnter, QEvent.DragMove) and self._dropped_paths(event.mimeData()):
            event.acceptProposedAction(); return True
        if event.type()==QEvent.Drop and self._dropped_paths(event.mimeData()):
            self._handle_drop(self._dropped_paths(event.mimeData())); event.acceptProposedAction(); return True
        return super().eventFilter(obj, event)

    def _open_folder_path(self, fn, selection=None):
        self._prepare_new_input()
        self.batch_selection=[Path(x) for x in selection] if selection else None
        self.batch_files=[]   # a newly opened folder gets its own order
        self.input_mode='folder'; self.batch_relation.setEnabled(True); self.include_sub.setEnabled(True); self._update_batch_memory_mode(); self.batch_root=Path(fn); self.source_path=None; self.source_text=''; self.source_bytes=b''; self.paragraphs=[]; self.chunks=[]; self.batch_results={}; self.batch_index=-1
        if self.batch_selection:
            self.include_sub.setChecked(False); self.include_sub.setEnabled(False)   # only the dropped files
        self._apply_profile(self.pm.active.id); self._scan_batch_files(); self._set_preview_source(''); self._update_output_label(); self._update_ready_state(); self.tabs.setCurrentWidget(self.jobs_tab)

    def _rescan_folder_if_needed(self):
        if self.input_mode=='folder' and self.batch_root and not (self.worker and self.worker.isRunning()): self._scan_batch_files(); self._save_workspace(); self._update_ready_state()

    def _batch_skip_root(self, root: Path) -> Path:
        """The result folder inside the batch folder that the source list leaves out."""
        excluded=(root/'한국어_번역').resolve()
        if self.custom_output_dir:
            try:
                candidate=self.custom_output_dir.resolve()
                if candidate != root.resolve() and root.resolve() in candidate.parents:
                    excluded=candidate
            except Exception:
                pass
        return excluded

    def _scan_batch_files(self):
        root=self.batch_root
        if not root:return
        excluded=self._batch_skip_root(root)
        if self.batch_selection:
            discovered=sorted((p for p in self.batch_selection if p.is_file()), key=lambda p: str(p).lower())
        else:
            discovered=discover_txt_files(root,self.include_sub.isChecked(),excluded)
        discovered=[p for p in discovered if str(p.resolve()) not in self.batch_excluded]
        self.batch_files=preserve_file_order(discovered,self.batch_files)
        if hasattr(self,'batch_exclude_btn'):
            self.batch_exclude_btn.setEnabled(bool(self.batch_files) and not (self.worker and self.worker.isRunning()))
            self.batch_rescan_btn.setEnabled(not (self.worker and self.worker.isRunning()))
        total_bytes=0
        for f in self.batch_files:
            try: total_bytes+=f.stat().st_size
            except OSError: pass
        kind='끌어다 놓은 파일' if self.batch_selection else '폴더 작업'
        self.file_label.setText(f'{kind} · {root} · {self._count_kinds(self.batch_files)} · 합계 {self._size_text(total_bytes)} · 순차 처리' + (f' · 제외 {len(self.batch_excluded):,}개' if self.batch_excluded else ''))
        self._refresh_job_table()

    def _refresh_job_table(self):
        self.job_table.setRowCount(0)
        if self.input_mode=='single' and self.source_path:
            files=[self.source_path]; root=self.source_path.parent
        elif self.input_mode=='folder' and self.batch_root:
            files=self.batch_files; root=self.batch_root
        else:
            self._update_batch_move_buttons(); return
        for p in files:
            r=self.job_table.rowCount(); self.job_table.insertRow(r)
            try: rel=str(p.relative_to(root))
            except Exception: rel=p.name
            name_item=QTableWidgetItem(rel); name_item.setData(Qt.UserRole,str(p.resolve())); self.job_table.setItem(r,0,name_item); self.job_table.setItem(r,1,QTableWidgetItem(self._safe_size(p)))
            status,result,fail=self.batch_results.get(str(p),('대기','','0'))
            self.job_table.setItem(r,2,QTableWidgetItem(status)); self.job_table.setItem(r,3,QTableWidgetItem(result))
        self._update_batch_move_buttons()

    def _batch_move_row(self):
        if self.input_mode!='folder': return -1
        rows={i.row() for i in self.job_table.selectedIndexes()}
        return next(iter(rows)) if len(rows)==1 else -1

    def _batch_move_floor(self):
        # batch_index points at the active file, including analysis/retry/refinement,
        # or at the next file during a scheduled handoff. Never move that prefix.
        return max(0,min(len(self.batch_files),self.batch_index+1))

    def _update_batch_move_buttons(self):
        if not hasattr(self,'batch_up_btn') or not hasattr(self,'batch_down_btn'): return
        row=self._batch_move_row(); floor=self._batch_move_floor()
        self.batch_up_btn.setEnabled(move_pending_file(self.batch_files,row,-1,floor) is not None)
        self.batch_down_btn.setEnabled(move_pending_file(self.batch_files,row,1,floor) is not None)

    def _move_batch_file(self,direction):
        row=self._batch_move_row()
        moved=move_pending_file(self.batch_files,row,direction,self._batch_move_floor())
        if moved is None: return
        self.batch_files=moved
        self._refresh_job_table(); self.job_table.selectRow(row+direction)
        # The existing unfinished-work note already stores path order. Do not touch
        # translation records, per-file settings, the active index or output paths.
        if self.batch_root:
            resume_work.update('translation',{'kind':'folder','root':str(self.batch_root)},
                               names=[str(p) for p in self.batch_files])

    @staticmethod
    def _count_kinds(files) -> str:
        """'TXT 3개' or 'TXT 3개 · PDF 2개 · EPUB 1개' (PDF/EPUB shown only when there are any)."""
        kinds=[document_kind(f) or 'TXT' for f in files]
        parts=[f'{k} {kinds.count(k):,}개' for k in ('TXT','PDF','EPUB') if kinds.count(k)]
        return ' · '.join(parts) or 'TXT 0개'

    @staticmethod
    def _size_text(n:int)->str:
        if n<1024: return f'{n:,} B'
        if n<1024**2: return f'{n/1024:.2f} KB'
        return f'{n/1024**2:.2f} MB'

    def _single_label(self, name, enc, text, raw) -> str:
        size=len(raw or b'')
        if self._source_doc_kind():
            try: size=self.source_path.stat().st_size   # the PDF/EPUB file, not the text taken out of it
            except OSError: pass
        return f'단일 파일 · {name} · {self._size_text(size)} · {enc} · {self._char_count(text):,}자(줄바꿈 제외)'

    @staticmethod
    def _char_count(text) -> int:
        """Characters shown to the user: line breaks are not counted, and a Windows line
        break (CR LF) is not counted as two characters, so the same text gives the same
        number whether it was opened from a file or pasted. Invisible marks (zero-width
        characters, hidden_marks) are not letters either (v2.6.3)."""
        from ..hidden_marks import count as mark_count
        t=text or ''
        return len(t)-t.count('\n')-t.count('\r')-mark_count(t)

    @classmethod
    def _safe_size(cls,p:Path)->str:
        # A file deleted/renamed during a long folder run must not break the table refresh.
        try: return cls._format_size(p.stat().st_size)
        except OSError: return '없음'

    @staticmethod
    def _format_size(n:int)->str:
        if n<1024:return f'{n} B'
        if n<1024**2:return f'{n/1024:.1f} KB'
        return f'{n/1024**2:.1f} MB'

    def _exclude_selected_batch_files(self):
        if self.input_mode!='folder' or (self.worker and self.worker.isRunning()):
            return
        rows=sorted({i.row() for i in self.job_table.selectedIndexes()})
        if not rows:
            QMessageBox.information(self,'파일 선택','작업 목록에서 제외할 파일 행을 먼저 선택하세요.')
            return
        paths=[]
        for row in rows:
            item=self.job_table.item(row,0)
            raw=item.data(Qt.UserRole) if item else None
            if raw: paths.append(str(raw))
        if not paths:
            return
        for raw in paths: self.batch_excluded.add(str(Path(raw).resolve()))
        self._scan_batch_files(); self._update_ready_state()
        self.status.setText(f'파일 {len(paths):,}개를 현재 번역 큐에서 제외했습니다.')

    def _rescan_all_batch_files(self):
        if self.input_mode!='folder' or (self.worker and self.worker.isRunning()):
            return
        self.batch_excluded.clear(); self._scan_batch_files(); self._update_ready_state()
        self.status.setText('끌어다 놓은 파일 목록을 다시 불러왔습니다 (제외했던 파일 복원).' if self.batch_selection else '폴더의 TXT·PDF·EPUB 목록을 다시 스캔했습니다.')

    OUTPUT_SETTING_FILE='output_folder.json'

    @staticmethod
    def _load_output_setting() -> Path|None:
        try:
            raw=str(load_json(DATA_DIR/MainWindow.OUTPUT_SETTING_FILE).get('output_dir') or '').strip()
            return Path(raw) if raw else None
        except Exception:
            return None

    def _save_output_setting(self):
        try:
            DATA_DIR.mkdir(parents=True,exist_ok=True)
            save_json(DATA_DIR/self.OUTPUT_SETTING_FILE,{'output_dir':str(self.custom_output_dir) if self.custom_output_dir else ''})
            return True
        except Exception as exc:
            QMessageBox.warning(self,'출력 폴더 설정 저장 실패','출력 폴더 설정을 저장하지 못했습니다.\n'+str(exc))
            return False

    def choose_output_dir(self):
        start=str(self.custom_output_dir) if self.custom_output_dir else ''
        fn=QFileDialog.getExistingDirectory(self,'결과 저장 폴더 지정 (모든 결과 파일에 적용)',start)
        if fn:
            old, fallback=self.custom_output_dir,self._output_fallback
            self.custom_output_dir=Path(fn); self._output_fallback=None
            if not self._save_output_setting():
                self.custom_output_dir,self._output_fallback=old,fallback
            self._update_output_label()
            if self.input_mode=='folder': self._scan_batch_files(); self._update_ready_state()

    def reset_output_dir(self):
        old,fallback=self.custom_output_dir,self._output_fallback
        self.custom_output_dir=None; self._output_fallback=None
        if not self._save_output_setting():
            self.custom_output_dir,self._output_fallback=old,fallback
        self._update_output_label()
        if self.input_mode=='folder': self._scan_batch_files(); self._update_ready_state()

    @staticmethod
    def _documents_output_dir() -> Path:
        """Where pasted-text results go when no output folder is chosen (never a hidden folder)."""
        return Path.home()/'Documents'/'야문 Novel Translator'

    def _default_output_dir(self)->Path|None:
        if self._output_fallback:return self._output_fallback
        if self.custom_output_dir:return self.custom_output_dir
        if self.input_mode=='single' and self.source_path:return self.source_path.parent
        if self.input_mode=='folder' and self.batch_root:return self.batch_root/'한국어_번역'
        return None

    def _output_dir_for(self,p:Path)->Path|None:
        if getattr(self,'_paste_active',False) and self.source_path and Path(p)==self.source_path:
            # Pasted text: the output folder if chosen, otherwise Documents (the temp source's
            # own folder is hidden in AppData and hard to find). An edited opened file goes
            # beside that file when it can be written there (v2.6.1).
            origin=getattr(self,'_paste_origin_dir',None)
            if not (self._output_fallback or self.custom_output_dir) and origin and directory_writable(Path(origin)):
                return Path(origin)
            return self._output_fallback or self.custom_output_dir or self._documents_output_dir()
        base=self._default_output_dir()
        if not base:return None
        if self.input_mode=='folder' and self.batch_root:
            return output_dir_for(p,self.batch_root,base)
        return base

    def _update_output_label(self):
        d=self._default_output_dir()
        if not d:self.output_label.setText('원문 선택 후 자동 결정됩니다.')
        elif self.input_mode=='folder': self.output_label.setText(f'{d}  · 파일별 .ko.txt · 원래 하위 폴더 구조 보존'+self._output_scope_note())
        else:
            name=(output_stem(self.source_path) if document_kind(self.source_path) else self.source_path.stem)+'.ko.txt' if self.source_path else '결과.ko.txt'
            base=self._output_dir_for(self.source_path) if self.source_path else d
            self.output_label.setText(f'{(base or d) / name}  · 미완료 시 .ko.partial.txt'+self._output_scope_note())

    def _output_scope_note(self) -> str:
        if self._output_fallback: return ' · 이번 작업만 안전 저장 폴더 사용'
        return ' · 지정 폴더(모든 결과에 적용)' if self.custom_output_dir else ''

    def _workspace_key(self):
        path=self.source_path if self.input_mode=='single' else self.batch_root if self.input_mode=='folder' else None
        if not path:
            return None
        source_sha=''
        if self.input_mode=='single' and self.source_bytes:
            source_sha=hashlib.sha256(self.source_bytes).hexdigest()
        return self.workspace_store.key(self.input_mode,path,self.pm.active.id,source_sha)

    def _book_memory_text(self) -> str:
        return self.book_memory.toPlainText().strip()[:8000] if hasattr(self,'book_memory') else ''

    def _effective_book_memory(self) -> str:
        text=self._book_memory_text()
        if self.input_mode=='folder' and self.batch_relation.currentData()=='independent' and not self.batch_memory_common.isChecked():
            return ''
        return text

    def _update_batch_memory_mode(self):
        if not hasattr(self,'batch_memory_common'):
            return
        independent=self.input_mode=='folder' and self.batch_relation.currentData()=='independent'
        running=bool(self.worker and self.worker.isRunning()) if hasattr(self,'worker') else False
        self.batch_memory_common.setEnabled(independent and not running)
        if independent:
            self.batch_memory_common.setToolTip('기본 OFF: 서로 다른 작품 사이에 인물 관계/설정이 섞이지 않게 합니다.')
        else:
            self.batch_memory_common.setToolTip('단일 파일 또는 연속 작품 모드에서는 작품 메모가 현재 작품에 적용됩니다.')

    def _language_options(self) -> dict:
        if not hasattr(self,'lang_option') or self.lang_option.count()==0:
            return {}
        return {str(self.lang_option_label.text()): str(self.lang_option.currentData() or self.lang_option.currentText())}

    def _configure_language_option(self, profile_id: str):
        spec=option_spec(profile_id)
        self.lang_option.blockSignals(True); self.lang_option.clear(); self.lang_option_label.setText(spec['label'])
        for label,value in spec['choices']: self.lang_option.addItem(label,value)
        if self.content_kind=='document' and profile_id=='zh-ko':self.lang_option.setCurrentIndex(self.lang_option.findData('mandarin_names'))
        self.lang_option.blockSignals(False)
        self._last_language_option=self.lang_option.currentData(); self._sync_name_option()
        self._load_sentence_style(profile_id)
        if getattr(self,'_guide_timer',None) and self._guide_timer.isActive():
            self._guide_timer.stop(); self._save_user_guide()   # keep what was typed for the previous language
        self._load_user_guide(profile_id)

    def _edit_guide_big(self):
        from PySide6.QtWidgets import QDialog, QDialogButtonBox
        d=QDialog(self); d.setWindowTitle(f'내 번역 지침 · {self.pm.active.display_name}'); d.resize(760,560); v=QVBoxLayout(d)
        ed=QPlainTextEdit(); ed.setPlainText(self.user_guide.toPlainText()); ed.setPlaceholderText(self.user_guide.placeholderText())
        ed.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn); v.addWidget(ed,1)
        count=QLabel(''); theme.style(count,'color:{sub};'); v.addWidget(count)
        def upd(): n=len(ed.toPlainText()); count.setText(f'{n:,} / 3,000자'+(' · 3,000자를 넘는 부분은 보내지 않습니다' if n>3000 else ''))
        ed.textChanged.connect(upd); upd()
        bb=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel); bb.button(QDialogButtonBox.Save).setText('저장'); bb.button(QDialogButtonBox.Cancel).setText('취소')
        bb.accepted.connect(d.accept); bb.rejected.connect(d.reject); v.addWidget(bb)
        self._guide_dialog=d
        if d.exec():
            self.user_guide.setPlainText(ed.toPlainText()); self._guide_timer.stop(); self._save_user_guide()

    def _load_user_guide(self, profile_id: str):
        from ..user_guidelines import load_user_guidelines
        if not hasattr(self,'user_guide'): return
        self._guide_loading=True
        try: self.user_guide.setPlainText(load_user_guidelines(profile_id, DATA_DIR))
        finally: self._guide_loading=False
        self._guide_profile=profile_id

    def _save_user_guide(self):
        from ..user_guidelines import save_user_guidelines, MAX_CHARS
        text=self.user_guide.toPlainText()
        try:
            save_user_guidelines(getattr(self,'_guide_profile',self.pm.active.id), text, DATA_DIR)
            self.user_guide_note.setText(f'저장됨 · {len(text.strip()):,}/{MAX_CHARS:,}자 · 다음 번역 요청부터 적용 (번역 중인 책을 처음부터 다시 번역하지 않음)'
                                         + (' · 3,000자를 넘는 부분은 쓰지 않습니다' if len(text.strip())>MAX_CHARS else ''))
        except Exception as e:
            self.user_guide_note.setText(f'저장 실패: {e}')

    def _sync_name_option(self):
        if not hasattr(self,'name_option'): return
        self.name_option_label.setText(self.lang_option_label.text())
        if self.name_option.currentIndex()!=self.lang_option.currentIndex():
            self.name_option.blockSignals(True); self.name_option.setCurrentIndex(self.lang_option.currentIndex()); self.name_option.blockSignals(False)

    def _name_option_changed(self, index: int):
        if index>=0 and index!=self.lang_option.currentIndex():
            self.lang_option.setCurrentIndex(index)   # -> _language_option_changed

    def _language_option_changed(self):
        prev=getattr(self,'_last_language_option',None); now=self.lang_option.currentData()
        self._last_language_option=now
        self._sync_name_option(); self._save_workspace(); self._update_ready_state()
        if prev is not None and prev!=now and self.pm.active.id=='zh-ko' and self._terms() and not self._loading_workspace_option:
            self._offer_reextract_names()

    def _offer_reextract_names(self):
        """The name reading changed but the glossary still holds names in the old reading
        (confirmed terms always win), so offer to extract them again in the new reading."""
        if (self.worker and self.worker.isRunning()) or self._extracting():
            return
        source=self.preview.toPlainText() if self._preview_edited() else (self.source_text if self.input_mode=='single' else '')
        if not source.strip():
            self.status.setText('이름 표기를 바꿨습니다 · 확정 용어집에 이미 있는 이름은 그대로이니 필요하면 고치거나 지우세요'); return
        box=QMessageBox(self); box.setIcon(QMessageBox.Question); box.setWindowTitle('이름 표기 변경')
        box.setText(f'확정 용어집의 {len(self._terms())}개 항목은 이전 표기 방식으로 만들어졌을 수 있습니다.\n'
                    '확정 용어집이 이름 표기 설정보다 우선하므로, 그대로 두면 이전 방식의 이름이 계속 쓰입니다.\n\n'
                    '새 방식으로 이름을 다시 추출할까요? (같은 원문 용어의 한국어 표기를 새로 뽑은 표기로 바꿉니다)')
        redo=box.addButton('새 방식으로 다시 추출',QMessageBox.AcceptRole); box.addButton('그대로 두기',QMessageBox.RejectRole)
        box.setDefaultButton(redo); box.exec()
        if box.clickedButton() is redo:
            self._term_replace=True
            if not self._begin_term_extraction(source, auto=False):
                self._term_replace=False

    def _encoding_changed(self):
        if self.input_mode=='single' and self.source_bytes:
            try:
                self.source_text,enc=self._decode_source(self.pm.active.source_language,self.encoding.currentData() or 'auto')
                self.file_label.setText(self._single_label(self.source_path.name,enc,self.source_text,self.source_bytes))
                self._set_preview_source(self.source_text); self._rechunk()
                if self._source_doc_kind():
                    self.status.setText(f'{self._source_doc_kind()}에는 TXT 인코딩 설정이 적용되지 않습니다 (꺼낸 글자를 그대로 사용).')
            except Exception as e:
                self.source_text=''; self.paragraphs=[]; self.chunks=[]; self.status.setText(f'인코딩 해석 실패: {e}')
        elif self.input_mode=='folder':
            self.status.setText('인코딩 설정이 변경되었습니다. 폴더의 각 TXT는 처리 차례에 이 설정으로 읽습니다 (PDF·EPUB에는 적용되지 않음).')
        self._save_workspace(); self._update_ready_state()

    def _save_workspace(self):
        if not hasattr(self,'workspace_store'): return
        if getattr(self,'_batch_scope',None):
            # Folder run, 각 파일 독립 작품: the tables hold this file's glossary and speech
            # table; they belong to the file (the place it uses when opened on its own),
            # never to the folder.
            self._save_file_scope(); return
        key=self._workspace_key()
        if not key:return
        try:
            self.workspace_store.put(key,{
                'book_memory':self._book_memory_text(),
                'language_option': self.lang_option.currentData() if hasattr(self,'lang_option') else None,
                'terms':self._terms() if hasattr(self,'term_table') else {},
                'term_locks':{a:b for a,b in getattr(self,'_term_locks',{}).items() if self._terms().get(a)==b} if hasattr(self,'term_table') else {},
                'encoding':self.encoding.currentData() if hasattr(self,'encoding') else 'auto',
                'mode':self.mode.currentData() if hasattr(self,'mode') else 'balanced',
                'model':self._selected_model_id() if hasattr(self,'model') else '',
                'include_subfolders': bool(self.include_sub.isChecked()) if hasattr(self,'include_sub') else False,
                'batch_relation': self.batch_relation.currentData() if hasattr(self,'batch_relation') else 'independent',
                'batch_memory_common': bool(self.batch_memory_common.isChecked()) if hasattr(self,'batch_memory_common') else False,
                'auto_terms_sha': getattr(self,'_auto_terms_sha',''),
                'language_chosen': bool(getattr(self,'_lang_chosen',False)),
                'speech': self._speech_rows() if hasattr(self,'speech_table') else [],
                # The automatic glossary question / speech table attempt are over for this
                # book: a restarted program does not ask or build again mid-book.
                'auto_terms_declined': bool(getattr(self,'_terms_declined_saved',False)),
                'speech_attempted': bool(getattr(self,'_speech_done_saved',False)),
                # 한 작품의 연속 파일: the files whose names / speech pairs were already added
                # to the folder's tables (by text), so a resumed run never analyses them again.
                **({'batch_analysis': self._trimmed_batch_marks(),
                    # glossary entries / speech pairs a 연속 run added by itself: not the user's
                    # own folder entries, so a later 독립 run does not give them to every book
                    'batch_auto_terms': sorted(getattr(self,'_batch_auto_terms',set()) or ()),
                    'batch_auto_speech': sorted(f'{a}\t{b}' for a,b in (getattr(self,'_batch_auto_speech',set()) or ()))}
                   if self.input_mode=='folder' else {}),
            })
        except Exception:
            pass

    def _load_workspace(self):
        # 작품 개요 of the newly opened source: after the source text is read (the caller
        # decodes it right after this), so a moment later.
        if hasattr(self,'overview_box'): QTimer.singleShot(0,self._refresh_overview_quietly)
        key=self._workspace_key()
        if not key:return
        state=self.workspace_store.get(key)
        self._lang_chosen=bool(state.get('language_chosen')) if state else False
        self._terms_declined_saved=bool(state.get('auto_terms_declined')) if state else False
        self._speech_done_saved=bool(state.get('speech_attempted')) if state else False
        marks=state.get('batch_analysis') if state else None
        self._batch_marks={str(k):dict(v) for k,v in marks.items() if isinstance(v,dict)} if isinstance(marks,dict) else {}
        self._batch_auto_terms={str(x) for x in (state.get('batch_auto_terms') or [])} if state else set()
        self._batch_auto_speech={tuple(str(x).split('\t',1)) for x in (state.get('batch_auto_speech') or []) if '\t' in str(x)} if state else set()
        if not state:return
        if hasattr(self,'book_memory'): self.book_memory.setPlainText(str(state.get('book_memory') or ''))
        self._auto_terms_sha=str(state.get('auto_terms_sha') or '')
        enc=saved_encoding(state.get('encoding')); idx=self.encoding.findData(enc) if enc else -1
        if idx>=0:
            self.encoding.blockSignals(True); self.encoding.setCurrentIndex(idx); self.encoding.blockSignals(False)
        mode=state.get('mode'); idx=self.mode.findData(mode) if mode else -1
        if idx>=0:
            self.mode.blockSignals(True); self.mode.setCurrentIndex(idx); self.mode.blockSignals(False)
        opt=state.get('language_option'); idx=self.lang_option.findData(opt) if opt else -1
        if idx>=0:
            self.lang_option.blockSignals(True); self.lang_option.setCurrentIndex(idx); self.lang_option.blockSignals(False)
            self._last_language_option=self.lang_option.currentData(); self._sync_name_option()
        model=str(state.get('model') or '').strip()
        if model:
            index=self.model.findData(model.removeprefix('models/'))
            if index>=0:self.model.setCurrentIndex(index)
            else:self.model.setCurrentText(model)
        if self.input_mode=='folder':
            self.include_sub.blockSignals(True); self.include_sub.setChecked(bool(state.get('include_subfolders',False))); self.include_sub.blockSignals(False)
            rel=state.get('batch_relation'); ridx=self.batch_relation.findData(rel) if rel else -1
            if ridx>=0:self.batch_relation.setCurrentIndex(ridx)
            self.batch_memory_common.setChecked(bool(state.get('batch_memory_common',False)))
            self._update_batch_memory_mode()
        if 'speech' in state and isinstance(state.get('speech'),list):
            self._set_speech_rows(state.get('speech'))
        saved_terms=state.get('terms') or {}
        saved_locks=state.get('term_locks') or {}
        self._term_locks={str(a):str(b) for a,b in saved_locks.items()} if isinstance(saved_locks,dict) else {}
        if 'terms' in state and isinstance(saved_terms,dict):
            current={str(a):str(b) for a,b in saved_terms.items() if str(a).strip() and str(b).strip()}
            self._term_internal_edit=True
            self.term_table.setRowCount(0)
            for a,b in current.items():
                r=self.term_table.rowCount(); self.term_table.insertRow(r); self.term_table.setItem(r,0,QTableWidgetItem(a)); self.term_table.setItem(r,1,QTableWidgetItem(b))
            self._term_internal_edit=False
            self._term_locks={a:b for a,b in self._term_locks.items() if current.get(a)==b}

    def _import_terms(self):
        fn,_=QFileDialog.getOpenFileName(self,'확정 용어 TSV 가져오기','','TSV/Text (*.tsv *.txt);;All files (*)')
        if not fn:return
        try:
            text=Path(fn).read_text(encoding='utf-8-sig'); imported=0; terms=self._terms()
            for line in text.splitlines():
                if not line.strip() or line.lstrip().startswith('#'):continue
                parts=line.split('\t',1)
                if len(parts)!=2:continue
                a,b=parts[0].strip(),parts[1].strip()
                if a and b: terms[a]=b; imported+=1
            self._term_internal_edit=True
            self.term_table.setRowCount(0)
            for a,b in terms.items():
                r=self.term_table.rowCount(); self.term_table.insertRow(r); self.term_table.setItem(r,0,QTableWidgetItem(a)); self.term_table.setItem(r,1,QTableWidgetItem(b))
            self._term_internal_edit=False
            self._term_locks.update({a:b for a,b in terms.items()})
            self._save_workspace(); self.status.setText(f'확정 용어 {imported}개 가져옴')
        except Exception as e: QMessageBox.critical(self,'용어 가져오기 실패',str(e))

    def open_about(self):
        from .about_dialog import AboutDialog
        AboutDialog(self).exec()

    def open_local_setup_manual(self):
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
        from ..config import manual_path
        path=manual_path()
        if path:
            url=QUrl.fromLocalFile(str(path))
            url.setFragment('local-setup')
            if not QDesktopServices.openUrl(url):
                self.open_manual()
        else:
            self.open_manual()

    def open_manual(self):
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
        from ..config import manual_path
        path=manual_path()
        if not path:
            QMessageBox.information(self,'사용 설명서','사용 설명서 파일(사용설명서.html)을 찾지 못했습니다. 프로그램 폴더를 확인하세요.'); return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.information(self,'사용 설명서',f'브라우저를 열지 못했습니다. 이 파일을 직접 여세요:\n{path}')

    def _load_sentence_style(self, profile_id: str):
        if not hasattr(self,'sentence_style'): return
        try: style=str((load_json(CONFIG_DIR/'app.json').get('sentence_style') or {}).get(profile_id) or 'natural')
        except Exception: style='natural'
        self.sentence_style.blockSignals(True)
        self.sentence_style.setCurrentIndex(max(0,self.sentence_style.findData(style)))
        self.sentence_style.blockSignals(False)

    def _sentence_style_value(self) -> str:
        if not hasattr(self,'sentence_style') or self.content_kind=='document': return 'normal'
        return 'natural' if self.sentence_style.currentData()=='natural' else 'normal'

    def _sentence_style_changed(self, _i=None):
        try:
            cfg=load_json(CONFIG_DIR/'app.json'); styles=dict(cfg.get('sentence_style') or {})
            styles[self.pm.active.id]=self.sentence_style.currentData() or 'normal'
            cfg['sentence_style']=styles; save_json(CONFIG_DIR/'app.json',cfg)
        except Exception:
            pass
        label='자연스럽게' if self.sentence_style.currentData()=='natural' else '보통'
        if self.worker and self.worker.isRunning() and hasattr(self.worker,'set_sentence_style'):
            self.worker.set_sentence_style(self._sentence_style_value())   # the running job switches from its next chunk
            self.status.setText(f'문장 스타일: {label} · 진행 중인 번역의 다음 청크부터 적용 (이미 번역한 부분은 다시 번역하지 않음)')
        else:
            self.status.setText(f'문장 스타일: {label} · 다음 번역부터 적용 (번역 중인 책을 처음부터 다시 번역하지 않음)')

    def _korean_punct_toggled(self, on: bool):
        try:
            cfg=load_json(CONFIG_DIR/'app.json'); cfg['korean_punctuation']=bool(on); save_json(CONFIG_DIR/'app.json',cfg)
        except Exception:
            pass

    def _quote_style_changed(self, _i=None):
        try:
            cfg=load_json(CONFIG_DIR/'app.json'); cfg['quote_style']=str(self.quote_style.currentData() or 'straight'); save_json(CONFIG_DIR/'app.json',cfg)
        except Exception:
            pass

    def _auto_terms_toggled(self, on: bool):
        try:
            cfg=load_json(CONFIG_DIR/'app.json'); cfg['auto_extract_terms']=bool(on); save_json(CONFIG_DIR/'app.json',cfg)
        except Exception:
            pass

    def _auto_speech_toggled(self, on: bool):
        """v2.9.0.0: kept like the boxes beside it (it came back on at every start)."""
        try:
            cfg=load_json(CONFIG_DIR/'app.json'); cfg['auto_speech_table']=bool(on); save_json(CONFIG_DIR/'app.json',cfg)
        except Exception:
            pass

    def _use_common_toggled(self, on: bool):
        """v2.8.0.4: keep the 공용 용어집 사용 choice, as 인명·용어 자동 추출 above is kept.
        Only the setting is written; the stored 공용 용어집 entries stay as they are."""
        try:
            cfg=load_json(CONFIG_DIR/'app.json'); cfg['common_terms']=bool(on); save_json(CONFIG_DIR/'app.json',cfg)
        except Exception:
            pass

    def _extraction_engines(self, purpose: str = 'speech') -> list:
        """Independent analysis choices; translation checkboxes are left unchanged."""
        choices=dict(self.secrets.get('extraction_engines') or {})
        preferred=choices.get(purpose,'auto')
        explicit_model=str(choices.get('model') or '').strip()
        # An engine chosen for 용어·말투 분석 in API 설정 is the ONLY engine asked (with its own
        # model), whatever the translation engines are. 자동 uses the engines checked for
        # translation, in that order; an unchecked engine is never asked, even with a saved key.
        order=[preferred] if preferred in ('gemini','openai','local') else list(self._engine_order())
        out=[]
        for name in order:
            if name=='gemini' and self._enabled_keys() and self._selected_model_id():
                out.append(('gemini',self._enabled_keys()[0].secret,self._selected_model_id(),'',None))
            elif name=='openai' and self._enabled_openai_keys() and str((self.secrets.get('openai') or {}).get('model') or '').strip():
                row=self._openai_worker_settings()
                out.append(('openai',self._enabled_openai_keys()[0].secret,str(row.get('model') or ''),str(row.get('endpoint') or ''),None))
            elif name=='local':
                opts=self._local_worker_settings()
                if str(opts.get('model') or '').strip() and str(opts.get('endpoint') or '').strip():
                    out.append(('local','local',str(opts['model']),str(opts['endpoint']),opts))
        if explicit_model and preferred in ('gemini','openai','local'):
            for i,record in enumerate(out):
                if record[0]==preferred:
                    out[i]=(record[0],record[1],explicit_model,record[3],record[4])
                    break
        return out

    def _extract_terms(self):
        if self._extracting():
            if isinstance(self._term_thread, TermExtractThread):
                self._term_thread.requestInterruption()
                self.term_extract.setEnabled(False)
                self.status.setText('인명·용어 추출 취소 요청 · 중단하는 중…')
            return
        if self._term_thread and self._term_thread.isRunning():
            return
        source=self.preview.toPlainText() if self._preview_edited() else (self.source_text if self.input_mode=='single' else '')
        if not source.strip():
            QMessageBox.information(self,'원문 필요','TXT·PDF·EPUB 한 파일을 선택하거나 원문 창에 글을 붙여넣은 뒤 실행하세요. (폴더 번역은 [번역 시작 시 먼저 자동 추출]이 켜져 있으면 파일마다 자동으로 추출합니다)'); return
        self._begin_term_extraction(source, auto=False)

    def _busy_call(self, fn, label: str):
        # Preserve synchronous caller/return contracts (including folder and automatic chains),
        # but run pure preparation off the GUI thread and let Qt process ALL events.
        # A short window-modal status dialog prevents double-start/source mutation during prep.
        # It has no cancel/close action: only the subsequent analysis thread is cancellable.
        import threading
        from PySide6.QtCore import QEventLoop, QTimer, Qt
        from PySide6.QtWidgets import QDialog, QVBoxLayout, QLabel, QProgressBar
        box={}
        def run():
            try: box['v']=fn()
            except BaseException as e: box['e']=e
        class PreparationDialog(QDialog):
            def reject(self):
                pass
            def closeEvent(self,event):
                event.ignore()
        old=self.status.text() if hasattr(self,'status') else ''
        if hasattr(self,'status'): self.status.setText(label)
        t=threading.Thread(target=run,name='prepare',daemon=True)
        dialog=PreparationDialog(self)
        dialog.setWindowTitle('분석 준비 중')
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setWindowFlag(Qt.WindowType.WindowCloseButtonHint,False)
        layout=QVBoxLayout(dialog); layout.addWidget(QLabel(label))
        bar=QProgressBar(dialog); bar.setRange(0,0); bar.setTextVisible(False); layout.addWidget(bar)
        dialog.setMinimumWidth(340)
        loop=QEventLoop(); timer=QTimer(dialog); timer.setInterval(20)
        def poll():
            if not t.is_alive(): loop.quit()
        timer.timeout.connect(poll)
        try:
            t.start()
            if t.is_alive():
                dialog.show(); timer.start(); loop.exec()
            t.join()
        finally:
            timer.stop(); dialog.hide(); dialog.deleteLater()
            if hasattr(self,'status') and self.status.text()==label: self.status.setText(old)
        if 'e' in box: raise box['e']
        return box.get('v')

    def _begin_term_extraction(self, source: str, auto: bool) -> bool:
        """Start one extraction request. auto=True: no dialogs; translation starts when it ends."""
        self._auto_terms_fail=''
        source=self._busy_call(lambda: strip_marks(source),'인명·용어 · 원문 준비 중…')
        lang=self.pm.active.source_language
        common=self._common_terms_for_job() if (self._common_enabled() and not getattr(self,'_term_replace',False)) else {}
        current=self._terms()
        from ..term_extraction import prepare_candidates
        analysis_engines=self._extraction_engines('terms')
        expanded=bool(analysis_engines and analysis_engines[0][0]=='local' and lang in ('zh','ja'))
        find=_phase2_candidates if expanded else term_candidates
        if expanded and lang=='zh' and len(source)>=200_000:
            from ..phase3_detection import candidates as phase3_candidates
            find=lambda text,language: phase3_candidates(text,language,term_candidates)
        # Runs beside the window (see _busy_call): on a 20 MB book this takes a few seconds.
        cands,earlier,self._term_ordinary=self._busy_call(lambda: prepare_candidates(source,lang,common,current,find),
                                                         '인명·용어 후보를 찾는 중…')
        self._term_earlier=earlier
        if common:
            # Shared entries this book uses: found in it now, or already in its glossary (v2.6.3).
            from .. import common_terms
            common_terms.touch(lang,list(earlier)+[a for a in current if a in common],DATA_DIR)
        if not cands:
            if not auto: QMessageBox.information(self,'후보 없음','원문에서 반복되는 이름/용어 후보를 찾지 못했습니다.')
            self._auto_terms_fail='인명·용어 자동 추출 · 원문에서 여러 번 나오는 이름·용어 후보를 찾지 못해 용어집 없이 번역합니다'
            return False
        engine=analysis_engines[0] if analysis_engines else None
        if engine is None:
            self._auto_terms_fail='인명·용어 자동 추출 · 추출에 쓸 엔진이 준비되지 않아 용어집 없이 번역합니다'
            if not auto: QMessageBox.warning(self,'번역 엔진 필요','자동 추출에는 API 설정의 번역 엔진(Gemini·OpenAI·로컬 LLM 중 하나)이 준비되어 있어야 합니다.')
            return False
        provider_id,secret,model,endpoint,local_opts=engine
        from ..language_options import USER_GUIDELINES_KEY
        opts=dict(self._language_options())
        if hasattr(self,'user_guide') and self.user_guide.toPlainText().strip():
            opts[USER_GUIDELINES_KEY]=self.user_guide.toPlainText().strip()
        policy=' '.join(prompt_instructions(opts))
        self._common_pulled=[]
        existing={} if (getattr(self,'_term_replace',False) or not auto) else self._terms()
        expanded_batches=[]
        if expanded:
            from ..term_extraction import cjk_candidate_contexts
            from ..phase3_detection import term_contexts
            try: ctx=self._busy_call(lambda: (term_contexts(source,cands) if len(source)>=200_000 else _phase2_contexts(source,cands)) if lang=='zh' else cjk_candidate_contexts(source,cands,limit=len(cands)),'인명·용어 · 원문 문맥을 찾는 중…')
            except Exception: ctx={}
            for start in range(0,len(cands),100):
                batch=cands[start:start+100]; keys={a for a,_ in batch}
                earlier={a:b for a,b in self._term_earlier.items() if a in keys}
                system,user=term_prompts(batch,lang,policy,existing,earlier=earlier)
                local_user=term_prompts(batch,lang,policy,existing,earlier=earlier,contexts={a:ctx[a] for a,_ in batch if a in ctx})[1]
                if lang=='zh':
                    system=system.replace('You receive only a frequency-ranked list of strings extracted from a Chinese novel, not the novel itself.',
                                          'You receive a frequency-ranked candidate list and may receive short original examples. Use their actual spelling; do not invent names.')
                    if len(source)>=200_000:
                        from ..phase3_detection import term_system
                        system=term_system(system)
                expanded_batches.append((batch,system,user,local_user))
            system,user,user_local=expanded_batches[0][1:]
        else:
            system,user=term_prompts(cands,self.pm.active.source_language,policy,existing,earlier=self._term_earlier)
            user_local=''
        if not expanded and self.pm.active.source_language=='en':
            from ..term_extraction import candidate_contexts
            try: ctx=self._busy_call(lambda: candidate_contexts(source,cands),'인명·용어 후보를 찾는 중…')
            except Exception: ctx={}
            if ctx:
                user_local=term_prompts(cands,'en',policy,existing,earlier=self._term_earlier,contexts=ctx)[1]
        elif not expanded and self.pm.active.source_language in ('zh','ja'):
            # Chinese / Japanese (v2.7.4): a short piece of the book for the frequent
            # candidates, for the local model only (cloud engines still get no prose).
            from ..term_extraction import cjk_candidate_contexts
            try: ctx=self._busy_call(lambda: cjk_candidate_contexts(source,cands),'인명·용어 · 원문 문맥을 찾는 중…')
            except Exception: ctx={}
            if ctx:
                user_local=term_prompts(cands,self.pm.active.source_language,policy,existing,earlier=self._term_earlier,contexts=ctx)[1]
        self._term_auto=auto; self._term_source_sha=self._source_sha()
        self._analysis_kind='인명·용어 추출'; self._analysis_is_auto=auto; self._analysis_lines=[]
        self._analysis_log(('번역 전 ' if auto else '')+f'인명·용어 추출 시작 · 후보 {len(cands)}개'
                           +(f' (그중 공용 용어집 항목 {len(self._term_earlier)}개 · 이 책의 이름으로 확인된 것만 가져옴)' if self._term_earlier else '')
                           +' · 엔진 '+self._analysis_engine_text(analysis_engines), auto)
        self._lock_inputs(True); self.start.setEnabled(False)
        self.term_extract.setEnabled(True); self.term_extract.setText('용어 추출 취소')
        self.status.setText(('번역 전 ' if auto else '')+f'인명·용어 후보 {len(cands)}개 분석 중 · {provider_id}')
        self._set_analysis_busy(True, '용어 검출 중…', ('번역 전 ' if auto else '')+f'인명·용어 후보 {len(cands)}개 분석')
        if auto:
            self.on_api_state(f'{ {"gemini":"Gemini","openai":"OpenAI","local":"로컬 LLM"}.get(provider_id,provider_id)} · {model} · 번역 전 인명·용어 자동 추출 (요청 {len(expanded_batches) or 1}회)')
        self._term_thread=TermExtractThread(provider_id,secret,model,endpoint,system,user,cands,self,local_options=local_opts)
        self._term_thread.known=self._terms()
        self._term_thread.lang=self.pm.active.source_language
        self._term_thread.user_local=user_local
        if expanded_batches:
            self._term_thread.expanded_batches=expanded_batches
            self._term_thread.expanded_source=source
        self._term_thread.engines=analysis_engines
        self._term_thread.check_source=source
        try:
            from ..lexical_guidance import extra_pack, override_pack
            pack=dict(extra_pack(lang)); pack.update(getattr(self.pm.active,'lexical_guidance',{}) or {}); pack.update(override_pack(lang))
            self._term_thread.check_pack=pack
        except Exception:
            self._term_thread.check_pack={}
        self._connect_stage(self._term_thread)
        self._term_result=(False,'추출이 종료되었습니다.')
        self._term_thread.done.connect(lambda ok,res:setattr(self,'_term_result',(ok,res)))
        self._term_thread.finished.connect(self._extract_terms_finished); self._term_thread.start()
        self._update_ready_state()
        return True

    def _merge_terms(self, res, replace: bool=False) -> list[tuple[str,str]]:
        current=self._terms(); added=[]
        self._term_internal_edit=True
        for a,b in (res or {}).items():
            if a in current:
                if not replace and self._term_locks.get(a)==current[a]:
                    continue
                if replace and current[a]!=b:
                    for r in range(self.term_table.rowCount()):
                        it=self.term_table.item(r,0)
                        if it and it.text().strip()==a:
                            self.term_table.setItem(r,1,QTableWidgetItem(b))
                    self._term_locks[a]=b
                    added.append((a,b))
                continue
            r=self.term_table.rowCount(); self.term_table.insertRow(r); self.term_table.setItem(r,0,QTableWidgetItem(a)); self.term_table.setItem(r,1,QTableWidgetItem(b)); added.append((a,b))
        self._term_internal_edit=False
        self._save_workspace()
        return added

    def _extract_terms_finished(self):
        ok,res=self._term_result; thread=self._term_thread; self._term_thread=None
        report=dict(getattr(thread,'report',{}) or {})
        self._name_suggestions=dict(getattr(thread,'suggestions',{}) or {})
        if thread is not None: thread.deleteLater()
        auto=getattr(self,'_term_auto',False); self._term_auto=False
        if report.get('answer'):
            # Where the model's entries went: kept, or left out and why (shown for every run,
            # so "the glossary did not grow" is never a mystery).
            reasons=[(report.get('not_candidate',0),'후보 목록에 없는 원문'),(report.get('bad_rendering',0),'한국어 표기 문제(한자·가나 남음 등)'),
                     (report.get('common_word',0),'일반 낱말·호칭(Sister·Dear 등)'),(report.get('phrase',0),'이름+조사 구절'),
                     (report.get('single',0),'한 글자'),(report.get('fragment',0),'일반 낱말·더 긴 낱말의 조각(關係, 天龍號의 龍號 등)'),
                     (report.get('raw_reading',0),'용어팩 뜻 대신 한자음 그대로(喪屍 → 상시 등)')]
            fix=report.get('repair') or {}
            left=' · '.join(f'{t} {n}개' for n,t in reasons if n)
            self._analysis_log(f"인명·용어 추출 · {report.get('engine','')} 답에 든 항목 {report['answer']}개 중 {report.get('kept',0)}개 사용"
                               +(f' · 걸러 냄: {left} (원래 답: logs\\analysis_answers.txt)' if left else '')
                               +(' · 조각: '+', '.join(f'{a}({b})' for a,b in list((report.get('fragment_examples') or {}).items())[:6]) if report.get('fragment_examples') else '')
                               +(' · 한자음: '+', '.join(f'{a} → {b}' for a,b in list((report.get('raw_examples') or {}).items())[:6]) if report.get('raw_examples') else '')
                               +(' · 이름만 부르는 인물의 이름 항목 '+str(report['given'])+'개 추가: '+', '.join(f'{a}→{b}' for a,b in list((report.get('given_examples') or {}).items())[:6]) if report.get('given') else '')
                               +(f" · 호칭(姐·哥 등)을 뗀 이름만 확정 {report['address']}개 (누나/언니는 문맥으로)" if report.get('address') else '')
                               +(f" · 호칭이라 넣지 않음 {report['address_only']}개 (老姨·李哥 등, 부르는 사람에 따라 번역)" if report.get('address_only') else '')
                               +(f" · 반쪽 변환 표기(엠ily 등) {fix['half']}개 다시 요청 → {fix['half_fixed']}개 고침" if fix.get('half') else '')
                               +(f" · 고치지 못한 반쪽 표기 {report['half_dropped']}개는 넣지 않음" if report.get('half_dropped') else '')
                               +(f" · 한글이 겹친 이름 {fix['groups']}건 다시 요청 → 구별되는 표기 {fix['suggested']}개를 겹침 확인 창에 미리 채움" if fix.get('groups') else ''), auto)
        took=self._analysis_took(); lines=list(getattr(self,'_analysis_lines',[]) or []); self._analysis_lines=[]
        self._lock_inputs(False)
        self.term_extract.setText('인명·용어 자동 추출'); self.term_extract.setEnabled(not (self.worker and self.worker.isRunning()))
        self._set_analysis_busy(False)
        if getattr(self,'_close_after_extract',False):
            # Closing the window cancels the extraction (its answer is '사용자 취소'): close
            # now, as asked, instead of stopping at the cancelled state.
            self.close(); return
        batch=getattr(self,'_batch_analysis',None)
        if self._stale_batch_result(thread,batch): return
        if not ok and res=='사용자 취소':
            if not auto: self.on_worker_issue(f'인명·용어 추출 취소됨 · 걸린 시간 {took}')
            self._term_replace=False
            self._auto_terms_sha=''
            if batch is not None:
                # Folder run: [번역 중지] stops the run; [용어 추출 취소] only skips this file's extraction.
                batch['notes']+=lines+([] if self._stop_batch else [f'인명·용어 자동 추출 · 취소됨 (사용자) · 이 파일은 추출 없이 진행 · 걸린 시간 {took}'])
                if not self._stop_batch and self._batch_speech_step(): return
                self._batch_continue(); return
            self._update_ready_state()
            self.status.setText('인명·용어 추출 취소됨 · 결과를 적용하지 않았으며 번역도 시작하지 않았습니다')
            return
        if ok and getattr(self,'_term_source_sha','')==self._source_sha():
            self._terms_tried_sha=self._source_sha()   # v2.7.8.0: an extraction (button or automatic) ran for this text
        if ok and getattr(self,'_term_source_sha','')!=self._source_sha():
            # The source changed meanwhile: these names belong to the previous text.
            if batch is not None:
                batch['notes']+=lines; self._batch_continue(); return
            self.status.setText('원문이 바뀌어 인명·용어 추출 결과를 쓰지 않았습니다'); self._update_ready_state(); return
        if ok:
            # Light-red rows an earlier extraction (or an older version) put in — ordinary
            # words, addresses, renderings with Chinese left in — are removed now, so a
            # "처음부터 다시" run never translates with them. Rows the user typed, imported
            # or chose in a review window are kept (and stay light red).
            dropped=self._drop_unlocked_suspicious()
            if dropped:
                msg=(f'인명·용어 추출 · 이전에 들어간 확인 필요(빨간) 항목 {len(dropped)}개 자동 삭제: '
                     +', '.join(f'{a}→{b}' for a,b in dropped[:12])+(' …' if len(dropped)>12 else '')
                     +' (직접 넣은 항목은 그대로 둠)')
                if auto: lines.append(msg)      # the run's lines were taken above; they are logged at the start
                else: self.on_worker_issue(msg)
        earlier=dict(getattr(self,'_term_earlier',{}) or {})
        if ok and isinstance(res,dict) and earlier:
            # A shared entry the model confirmed keeps the shared rendering (a sequel's names stay the same).
            res={a:earlier.get(a,b) for a,b in res.items()}
            self._common_pulled=[(a,earlier[a]) for a in res if a in earlier]
        if auto:
            # Never block the translation on the extraction: log the outcome and start.
            added=[]
            if ok:
                added=self._merge_terms(res)
                note=self._common_note()+'인명·용어 자동 추출 · '+(f'새 항목 {len(added)}개를 확정 용어집에 추가: '+', '.join(f'{a}→{b}' for a,b in added[:12])+(' …' if len(added)>12 else '') if added else '새로 추가할 항목 없음')+' (확정 용어집 탭에서 고칠 수 있음)'
                self._auto_terms_sha=self._source_sha(); self._save_workspace()
                if added:
                    # Two originals with one Korean name would merge two characters: ask now,
                    # before the speech table and the translation use the glossary.
                    cnote,rebuild=self._review_name_collisions([a for a,_ in added],auto=True)
                    if cnote: note+=' · '+cnote
                    if rebuild:
                        self._set_speech_rows([]); self._save_workspace()
                        self._forget_speech_attempt(); self._speech_force_once=True
            else:
                note=f'인명·용어 자동 추출 실패 · 용어집 없이 번역을 계속합니다 · {str(res)[:200]}'
            if batch is not None:
                # Folder run: the next step is this file's speech table, then the file itself.
                if not ok: note=f'인명·용어 자동 추출 실패 · 이 파일은 지금 용어집({len(self._terms())}개)으로 번역을 계속합니다 · {str(res)[:200]}'
                note+=f' · 걸린 시간 {took}' if took else ''
                batch['notes']+=lines+[note]; batch['added']=len(added)
                self._auto_terms_dialog_force=False; self._speech_force_once=False
                if ok and batch['continuous']:
                    self._batch_auto_terms.update(a for a,_ in added); self._batch_mark(batch['text_sha'],'terms')
                if not self._stop_batch and self._batch_speech_step(): return
                self._batch_continue(); return
            force=self._auto_terms_force
            if getattr(self,'_auto_terms_dialog_force',False) and not added:
                # "추출 후 처음부터" was chosen only to use new terms: with none, resume instead
                # of paying for the whole book again.
                force=False; note+=' · 추가된 용어가 없어 처음부터 다시 하지 않고 이어서 번역합니다'
            self._auto_terms_dialog_force=False
            note+=f' · 걸린 시간 {took}' if took else ''
            due=self._speech_auto_due(); self._speech_force_once=False
            if due:
                self._auto_terms_force=force; self._auto_notes=lines+[note]
                if self._begin_speech_extraction(auto=True):
                    return
                note=' · '.join(x for x in (note,getattr(self,'_speech_fail','')) if x)
            self._auto_start(force,lines+[note])
            return
        self._update_ready_state()
        if not ok:
            self._term_replace=False
            self.on_worker_issue(f'인명·용어 추출 실패 · 걸린 시간 {took} · {str(res)[:200]}')
            QMessageBox.warning(self,'자동 추출 실패',str(res)); self.status.setText('인명·용어 자동 추출 실패'); return
        replace=getattr(self,'_term_replace',False); self._term_replace=False
        # Never ask about a source whose current rendering has already been locked.
        current=self._terms()
        differing=[(a,current[a],b) for a,b in (res or {}).items()
                   if a in current and current[a]!=b and self._term_locks.get(a)!=current[a]]
        decisions={}
        if differing and not replace:
            from .term_conflict_dialog import TermConflictDialog
            dlg=TermConflictDialog(differing,self)
            if dlg.exec()==QDialog.DialogCode.Accepted:   # an instance has no .Accepted in PySide6 6.12
                decisions=dlg.decisions()
        # Apply independent per-term decisions without silently changing locked rows.
        added=self._merge_terms({a:b for a,b in (res or {}).items() if a not in current},
                                replace=False)
        changed=[]
        if decisions:
            self._term_internal_edit=True
            try:
                for source,target in decisions.items():
                    if source not in current: continue
                    if target!=current[source]:
                        for row in range(self.term_table.rowCount()):
                            item=self.term_table.item(row,0)
                            if item and item.text().strip()==source:
                                self.term_table.setItem(row,1,QTableWidgetItem(target))
                        changed.append((source,target))
                    self._term_locks[source]=target
            finally:
                self._term_internal_edit=False
            self._save_workspace()
        elif replace:
            # Explicit replacement does not override manual or reviewed locks.
            changed=self._merge_terms(res,replace=True)
        added+=changed
        self.tabs.setCurrentWidget(self.terms_tab)
        msg=(f'확정 용어 {len(added)}개를 새로 추가하거나 변경했습니다.' if added
             else '새로 추가하거나 바꿀 인명·용어가 없습니다.')
        self.status.setText(msg)
        self.on_worker_issue(f'인명·용어 추출 완료 · 걸린 시간 {took} · '+self._common_note()+msg+(': '+', '.join(f'{a}→{b}' for a,b in added[:12])+(' …' if len(added)>12 else '') if added else ''))
        if changed:
            # A name the speech table already uses follows the chosen new rendering.
            renamed,_amb=self._sync_speech_names(current,self._terms())
            if renamed: self.on_worker_issue('인물 말투표 이름도 함께 바꿈: '+', '.join(f'{a} → {b}' for a,b in renamed))
        cnote,rebuild='',False
        if added:
            cnote,rebuild=self._review_name_collisions([a for a,_ in added],auto=False)
            if cnote: self.on_worker_issue(cnote)
        if added: QMessageBox.information(self,'자동 추출 완료',msg+'\n\n자동 제안이므로 표기를 확인하고, 틀린 항목은 고치거나 삭제한 뒤 번역을 시작하세요.')
        if rebuild: QTimer.singleShot(0,self._rebuild_speech_now)

    # ------------------------------------------------------------ 내 공용 용어집
    def _log_style_check(self, path, status):
        """번역투 점검 (local, no request): lets the user compare 보통 / 자연스럽게 on the same chapter."""
        if self.content_kind=='document' or not path: return
        try:
            from .. import style_metrics
            text=Path(path).read_text(encoding='utf-8-sig',errors='replace')
            total,rate,found=style_metrics.summary(text)
        except Exception:
            return
        style='자연스럽게' if getattr(self.worker,'sentence_style','normal')=='natural' else '보통'
        changes=list(getattr(self.worker,'style_changes',[]) or [])
        if changes:
            style+=' (번역 중 변경: '+', '.join(f"청크 {n}부터 {'자연스럽게' if v=='natural' else '보통'}" for n,v in changes)+')'
        top=', '.join(f'{k} {v}' for k,v in sorted(found.items(),key=lambda kv:-kv[1])[:4])
        left=int(getattr(self.worker,'leftover_count',0) or 0)
        self.on_worker_issue(f'문장 점검 · 문장 스타일 {style} · 번역투 표현 {total:,}개 (한글 1,000자당 {rate:.1f})'+(f' · {top}' if top else '')
                             +(' · 미번역 문단 있음' if status=='partial' or left else ' · 미번역 없음'))

    def _common_enabled(self) -> bool:
        return hasattr(self,'use_common') and self.use_common.isChecked()

    def _common_terms_for_job(self) -> dict:
        if not self._common_enabled(): return {}
        from .. import common_terms
        try: return common_terms.usable(common_terms.load(self.pm.active.source_language, DATA_DIR))
        except Exception: return {}

    def _common_note(self) -> str:
        got=getattr(self,'_common_pulled',[]) or []
        seen=len(getattr(self,'_term_earlier',{}) or {})
        if not got and not seen: return ''
        return (f'공용 용어집 항목 {seen}개 중 이 책의 이름·용어로 확인된 {len(got)}개 가져옴'+(': '+', '.join(f'{a}→{b}' for a,b in got[:8])+(' …' if len(got)>8 else '') if got else '')+' · ')

    def _grow_common_terms(self):
        if not self._common_enabled(): return
        from .. import common_terms
        lang=self.pm.active.source_language
        try:
            wanted=common_terms.new_candidates(lang,self._terms(),DATA_DIR)
            added=common_terms.add(lang,wanted,DATA_DIR)
        except Exception as e:
            self.on_worker_issue(f'공용 용어집 저장 실패 · {type(e).__name__}: {e}'); return
        if added:
            self.on_worker_issue(f'공용 용어집 · 새 항목 {len(added)}개를 쌓음 (다음 책에도 적용): '+', '.join(f'{a}→{b}' for a,b in added[:8])+(' …' if len(added)>8 else ''))
        left=len(wanted)-len(added)
        if left>0:
            self.on_worker_issue(f'공용 용어집이 가득 찼습니다({common_terms.MAX_PER_LANG:,}개) · 새 항목 {left}개를 쌓지 못함. '
                                 '[공용 용어집]을 열어 [오래 안 쓴 항목 고르기]로 오래 쓰지 않은 항목부터 지워 정리하세요.')
        self._update_common_btn()

    def _update_common_btn(self):
        try:
            from .. import common_terms
            n=len(common_terms.load(self.pm.active.source_language, DATA_DIR))
            full=n>=common_terms.MAX_PER_LANG
            self.common_btn.setText((f'공용 용어집 ({n:,} · 가득 참)' if full else f'공용 용어집 ({n:,})') if n else '공용 용어집')
            self.common_btn.setToolTip('공용 용어집이 가득 찼습니다.\n눌러서 오래 쓰지 않은 항목부터 지워 정리하세요.' if full else '')
        except Exception:
            pass

    def _open_common_terms(self):
        from .. import common_terms
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLineEdit
        lang=self.pm.active.source_language
        entries=common_terms.load(lang, DATA_DIR)
        d=QDialog(self); d.setWindowTitle(f'공용 용어집 · {self.pm.active.display_name}'); d.resize(620,560); v=QVBoxLayout(d)
        info=QLabel('책을 번역할 때마다 확정 용어 중 새것이 여기에 쌓이고, 새 책에 자동으로 쓰입니다. 틀린 항목은 고치거나 지우세요.'); info.setWordWrap(True); v.addWidget(info)
        cap=common_terms.MAX_PER_LANG
        if len(entries)>=cap:
            full_note=QLabel(f'<b>가득 찼습니다 ({len(entries):,} / {cap:,}개).</b> 더는 새 항목이 쌓이지 않습니다. [오래&nbsp;안&nbsp;쓴&nbsp;항목&nbsp;고르기]로 오래 쓰지 않은 항목을 골라 [선택&nbsp;삭제]한 뒤 [저장]하세요.')
            full_note.setWordWrap(True); full_note.setObjectName('commonFullNote')
            theme.style(full_note,'QLabel#commonFullNote{background:{note};border:1px solid {noteline};color:{noteink};padding:6px;}')
            v.addWidget(full_note)
        pending={a:b for a,b in self._terms().items() if a not in entries and common_terms.acceptable(a,b)}
        room=max(0,cap-len(entries))
        if len(pending)>room: pending=dict(list(pending.items())[:room])
        prow=QHBoxLayout()
        plabel=QLabel(f'지금 확정 용어집에서 새로 쌓일 항목: <b>{len(pending)}개</b>'+(' (자리가 없어 더는 쌓이지 않음)' if not room else '')+(' — '+', '.join(f'{a}→{b}' for a,b in list(pending.items())[:6])+(' …' if len(pending)>6 else '') if pending else ('' if not room else ' (번역을 시작할 때도 자동으로 쌓입니다)')))
        plabel.setWordWrap(True); prow.addWidget(plabel,1)
        add_now=QPushButton('지금 추가'); add_now.setEnabled(bool(pending)); prow.addWidget(add_now); v.addLayout(prow)
        def date_item(text):
            it=QTableWidgetItem(text); it.setFlags(it.flags()&~Qt.ItemIsEditable); return it
        def do_add():
            for a,b in pending.items():
                r=table.rowCount(); table.insertRow(r); table.setItem(r,0,QTableWidgetItem(a)); table.setItem(r,1,QTableWidgetItem(b)); table.setItem(r,2,date_item('새 항목'))
            plabel.setText(f'{len(pending)}개를 목록에 넣었습니다. [저장]을 누르면 쌓입니다.'); add_now.setEnabled(False)
        add_now.clicked.connect(do_add)
        find=QLineEdit(); find.setPlaceholderText('찾기 (원문 또는 한국어)'); v.addWidget(find)
        table=theme.table(QTableWidget(0,3),'book'); table.setHorizontalHeaderLabels(['원문','한국어','마지막 사용']); table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch); table.horizontalHeader().setSectionResizeMode(2,QHeaderView.ResizeToContents)
        table.horizontalHeaderItem(2).setToolTip('이 항목을 마지막으로 쌓거나 고치거나,\n번역한 책에서 쓴 날입니다.')
        try: used=common_terms.last_used(lang, DATA_DIR)
        except Exception: used={}
        for a,b in sorted(entries.items()):
            r=table.rowCount(); table.insertRow(r); table.setItem(r,0,QTableWidgetItem(a)); table.setItem(r,1,QTableWidgetItem(b)); table.setItem(r,2,date_item(used.get(a,'')))
        from ..term_extraction import is_not_name, is_ordinary_word
        from PySide6.QtGui import QBrush, QColor
        flagged=0
        for r in range(table.rowCount()):
            a=table.item(r,0).text().strip()
            if is_not_name(a):
                flagged+=1
                tip=('이름이 아닌 일반 단어입니다(대명사·감탄사). 새 책에는 쓰이지 않으니 지우세요.' if is_ordinary_word(a)
                     else '보통은 이름이 아닌 일반 단어입니다. 일부러 넣은 이름이 아니면 지우세요.')
                for c in (0,1):
                    table.item(r,c).setBackground(QBrush(QColor(theme.colour('flag')))); table.item(r,c).setToolTip(tip)
        if flagged:
            warn=QLabel(f'빨간 줄 {flagged}개는 이름이 아닐 가능성이 큰 일반 단어입니다. 확인해 지운 뒤 [저장]하세요.'); warn.setWordWrap(True)
            warn.setObjectName('commonFlagNote'); v.addWidget(warn)
        v.addWidget(table,1)
        def apply_filter(t):
            t=t.strip()
            for r in range(table.rowCount()):
                a=table.item(r,0).text() if table.item(r,0) else ''; b=table.item(r,1).text() if table.item(r,1) else ''
                table.setRowHidden(r, bool(t) and t not in a and t not in b)
        find.textChanged.connect(apply_filter)
        # v2.7.9.6: 한국어 머리글을 누르면 가나다순 정렬 · 한 번 더 누르면 반대 순서 (one-shot
        # sortItems; the table never sorts by itself, so [지금 추가]/[용어 추가] rows stay put).
        hh=table.horizontalHeader(); hh.setSectionsClickable(True)
        table.horizontalHeaderItem(1).setToolTip('누르면 가나다순 정렬 · 한 번 더 누르면 반대 순서')
        sort_state={'asc':False}
        def sort_korean(col):
            if col!=1: return
            sort_state['asc']=not sort_state['asc']
            table.sortItems(1, Qt.AscendingOrder if sort_state['asc'] else Qt.DescendingOrder)
            apply_filter(find.text())
        hh.sectionClicked.connect(sort_korean)
        row=QHBoxLayout(); add_one=QPushButton('용어 추가'); row.addWidget(add_one); dele=QPushButton('선택 삭제'); row.addWidget(dele)
        add_one.setToolTip('공용 용어집에 항목 하나를 직접 넣습니다. [저장]을 눌러야 쌓입니다.')
        def add_entry():
            from PySide6.QtWidgets import QFormLayout
            from ..term_extraction import is_not_name, split_address, is_address_term
            f=QDialog(d); f.setWindowTitle('공용 용어집 · 용어 추가'); fl=QFormLayout(f)
            ea=QLineEdit(); eb=QLineEdit(); fl.addRow('원문',ea); fl.addRow('한국어',eb)
            fb=QDialogButtonBox(QDialogButtonBox.Ok|QDialogButtonBox.Cancel); fb.button(QDialogButtonBox.Ok).setText('추가'); fb.button(QDialogButtonBox.Cancel).setText('취소')
            fb.accepted.connect(f.accept); fb.rejected.connect(f.reject); fl.addRow(fb)
            self._common_add_form=(f,ea,eb)
            if not f.exec(): return
            a=ea.text().strip(); b=eb.text().strip()
            if not a or not b: return
            for r in range(table.rowCount()):
                it=table.item(r,0)
                if it and it.text().strip()==a:
                    cur=table.item(r,1).text() if table.item(r,1) else ''
                    box=QMessageBox(QMessageBox.Information,'이미 있는 원문',f"'{a}'은(는) 공용 용어집에 이미 있습니다.\n\n   {a} → {cur}\n\n기존 줄의 한국어를 고칠까요?",parent=d)
                    fix=box.addButton('기존 줄 고치기',QMessageBox.AcceptRole); box.addButton('취소',QMessageBox.RejectRole); box.setDefaultButton(fix)
                    self._common_dup_box=box; box.exec()
                    if box.clickedButton() is fix:
                        find.clear(); table.setRowHidden(r,False); table.clearSelection()
                        table.scrollToItem(table.item(r,1)); table.setCurrentItem(table.item(r,1)); table.editItem(table.item(r,1))
                    return
            why=('원문은 두 글자 이상이어야 합니다.' if len(a)<2 else
                 '한국어 표기에 한글이 있어야 합니다.' if not re.search(r'[가-힣]',b) else
                 '한국어 표기가 너무 깁니다(30자 이하).' if len(b)>30 else
                 '원문과 한국어가 같습니다.' if a==b else
                 '말하는 사람에 따라 달라지는 호칭이라 공용으로 쓸 수 없습니다.' if split_address(a,b) is not None or is_address_term(a) else '')
            if why:
                QMessageBox.information(d,'추가할 수 없음',why); return
            if is_not_name(a) and QMessageBox.question(d,'일반 단어',
                    f"'{a}'은(는) 보통 이름이 아닌 일반 단어입니다.\n공용 용어집에 넣으면 앞으로 모든 책에서 이 표기를 따르게 됩니다.\n\n그래도 넣을까요?")!=QMessageBox.Yes:
                return
            r=table.rowCount(); table.insertRow(r); table.setItem(r,0,QTableWidgetItem(a)); table.setItem(r,1,QTableWidgetItem(b)); table.setItem(r,2,date_item('새 항목'))
            table.scrollToItem(table.item(r,0)); table.selectRow(r)
            plabel.setText(f'{a} → {b} 를 목록에 넣었습니다. [저장]을 누르면 쌓입니다.')
            # The open book has it but the 확정 용어집 does not: this book only follows the
            # 확정 용어집 for sure, so offer to put it there too.
            text=getattr(self,'source_text','') or ''
            if text and a in text and a not in self._terms() and self.term_table.history_editable():
                n=text.count(a)
                if QMessageBox.question(d,'확정 용어집에도 넣기',
                        f"지금 열린 책의 원문에 '{a}'이(가) {n:,}번 나옵니다.\n공용 용어집은 다음 책부터 확실히 쓰이고, 이 책은 확정 용어집을 따릅니다.\n\n이 책의 확정 용어집에도 {a} → {b} 를 넣을까요?")==QMessageBox.Yes:
                    before=self.term_table.capture()
                    self._term_internal_edit=True
                    try:
                        tr=self.term_table.rowCount(); self.term_table.insertRow(tr)
                        self.term_table.setItem(tr,0,QTableWidgetItem(a)); self.term_table.setItem(tr,1,QTableWidgetItem(b))
                    finally:
                        self._term_internal_edit=False
                    self._term_locks[a]=b
                    self.term_table.record(before); self._save_workspace()
                    plabel.setText(f'{a} → {b} 를 목록에 넣고, 이 책의 확정 용어집에도 넣었습니다. [저장]을 누르면 공용 용어집에 쌓입니다.')
        add_one.clicked.connect(add_entry)
        old_btn=QPushButton('오래 안 쓴 항목 고르기'); row.addWidget(old_btn); row.addStretch(1)
        old_btn.setToolTip('정한 기간보다 오래 어떤 책에도 쓰이지 않은 항목을 모두 골라 줍니다.\n확인한 뒤 [선택 삭제] → [저장]을 누르면 지워집니다.')
        def pick_old():
            from PySide6.QtWidgets import QInputDialog
            months,ok=QInputDialog.getInt(d,'오래 안 쓴 항목 고르기','몇 달 넘게 쓰지 않은 항목을 고를까요?',6,1,120,1)
            if not ok: return
            old=set(common_terms.unused_since(lang, months*30, DATA_DIR))
            from PySide6.QtCore import QItemSelectionModel
            table.clearSelection(); n=0; sel=table.selectionModel(); first=None
            for r in range(table.rowCount()):
                if table.item(r,0) and table.item(r,0).text().strip() in old and not table.isRowHidden(r):
                    sel.select(table.model().index(r,0),QItemSelectionModel.Select|QItemSelectionModel.Rows); n+=1
                    if first is None: first=r
            if first is not None: table.scrollToItem(table.item(first,0))
            plabel.setText(f'{months}달 넘게 쓰지 않은 항목 {n:,}개를 골랐습니다. 확인한 뒤 [선택 삭제] → [저장]하면 지워집니다.' if n
                           else f'{months}달 넘게 쓰지 않은 항목이 없습니다.')
        old_btn.clicked.connect(pick_old)
        dele.clicked.connect(lambda: [table.removeRow(r) for r in sorted({i.row() for i in table.selectedIndexes()},reverse=True)])
        bb=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel); bb.button(QDialogButtonBox.Save).setText('저장'); bb.button(QDialogButtonBox.Cancel).setText('취소')
        bb.accepted.connect(d.accept); bb.rejected.connect(d.reject); row.addWidget(bb); v.addLayout(row)
        self._common_dialog=d
        if d.exec():
            out={}
            for r in range(table.rowCount()):
                a=table.item(r,0).text().strip() if table.item(r,0) else ''; b=table.item(r,1).text().strip() if table.item(r,1) else ''
                if a and b: out[a]=b
            common_terms.replace(lang,out,DATA_DIR); self._update_common_btn()
            self.status.setText(f'공용 용어집 저장 · {len(out):,}개'+(' · 가득 참 — 지워서 정리하세요' if len(out)>=cap else ''))

    def _auto_start(self, force: bool, notes):
        """Start the translation after the automatic extraction(s); their notes go to the fresh log."""
        self._auto_terms_passed=True
        self.start_translation(force)
        for n in notes or []:
            if n: self.on_worker_issue(n)   # after the start, which clears the log for the new job
        if not (self.worker and self.worker.isRunning()):
            self._auto_terms_passed=False; self._update_ready_state()   # a check after the extraction stopped the start

    # ------------------------------------------------------------ 인물 말투표
    def _scroll_page(self, page):
        # 확정 용어집 · 인물 말투 (v2.6.10): the tab area may be shorter than these pages need
        # (help text + table + two button rows). Qt then drew the buttons over the table. Like
        # 언어별 설정, the page sits in a scroll area: a big window shows it exactly as before
        # (the table grows), a small one gets a scroll bar instead of overlapping widgets.
        from PySide6.QtWidgets import QScrollArea
        area=QScrollArea(); area.setWidgetResizable(True); area.setFrameShape(QFrame.NoFrame); area.setWidget(page)
        # Keep the tab's own (white) background: a scroll area paints its window colour.
        area.setStyleSheet('QScrollArea{background:transparent;}'); area.viewport().setAutoFillBackground(False); page.setAutoFillBackground(False)
        return area

    def _build_speech_tab(self):
        from ..speech_levels import EDITOR_LEVELS, LEVEL_HINTS
        tab=QWidget(); v=QVBoxLayout(tab); v.setContentsMargins(*PAGE_MARGINS); v.setSpacing(9)
        help=QLabel('말투표는 인물별 말투·호칭의 참고 정보입니다. 말투 적용 옵션에 따라 사용하며, 원문 상황에 맞게 자연스럽게 번역합니다. '
                    '번역을 시작할 때 확정 용어집의 인물 이름과 원문 대사 일부로 자동으로 만들어지므로, 대부분 손댈 필요가 없습니다. '
                    '틀린 줄만 고치거나 지우세요. 번역 중에는 변경할 수 없습니다. 번역을 중지하고 고친 뒤 이어 가면 처음부터 다시 번역하지 않고 남은 부분부터 적용됩니다.')
        self._page_note('talk',help)
        self.speech_table=theme.table(HistoryTable(self,'speech',5),'talk'); self.speech_table.setHorizontalHeaderLabels(['말하는 사람','듣는 사람','말투','호칭','관계·메모'])
        self.speech_table.horizontalHeaderItem(3).setToolTip('말하는 사람이 듣는 사람을 부르는 말(누나·언니·형·오빠·사부님 등).\n정해 두면 책 전체에서 같은 호칭으로 번역합니다(누나가 언니로 바뀌지 않게). 비워 두면 문맥대로.')
        hh=self.speech_table.horizontalHeader(); hh.setSectionResizeMode(QHeaderView.Stretch)
        # v2.7.6.1: 화자 · 상대 headers sort the rows (a small ▲▼ on the sorted column); the
        # rows are read and written again whole, so 말투 · 호칭 · 메모 move with their row.
        hh.setSectionsClickable(True); hh.setSortIndicatorShown(False)
        hh.sectionClicked.connect(self._sort_speech_rows)
        # v2.7.7.0: only 화자 · 상대 react (hand cursor); 말투 · 호칭 · 관계·메모 ignore clicks, so no
        # sort arrow ever moves onto a column that does not sort.
        self._speech_header_guard=SortableHeaderGuard(hh,(0,1),self); hh.viewport().installEventFilter(self._speech_header_guard)
        hh.viewport().setMouseTracking(True)
        for col in (0,1):
            self.speech_table.horizontalHeaderItem(col).setToolTip('누르면 이 칸 기준으로 가나다순 정렬 · 한 번 더 누르면 반대 순서')
        self.speech_table.verticalHeader().setVisible(False); self.speech_table.setMinimumHeight(150)
        self.speech_table.setToolTip('\n'.join(f'{lv}: {LEVEL_HINTS[lv]}' for lv in EDITOR_LEVELS))
        v.addWidget(self.speech_table,1)
        row=QHBoxLayout()
        self.speech_add=QPushButton('말투 추가'); self.speech_add.clicked.connect(lambda: self._add_speech_row({}))
        self.speech_delete=QPushButton('말투 삭제'); self.speech_delete.clicked.connect(self._delete_speech_rows); self.speech_delete.setToolTip('선택 행 삭제 · Delete · Ctrl+Z 실행 취소 · Ctrl+Y 다시 실행')
        self.speech_generate=QPushButton('말투표 자동 생성'); self.speech_generate.clicked.connect(self._generate_speech)
        self.speech_generate.setToolTip('확정 용어집의 인물 이름과 원문 대사 일부(책 전체에서 고르게, 긴 책은 약 6천 자씩 최대 3묶음)를 엔진에 보내,\n누가 누구에게 어떤 말투·호칭을 쓰는지 표로 받습니다. 작품 개요가 없으면 먼저 개요(인물 성별 포함)를 만듭니다.')
        self.auto_speech=QCheckBox('번역 시작 시 자동 생성')
        self.auto_speech.setToolTip('말투표가 비어 있으면 번역을 시작할 때 한 번 자동으로 만듭니다(파일·붙여넣은 글). 실패해도 번역은 그대로 시작합니다.\n폴더 번역: 각 파일 독립 작품이면 파일마다 따로, 한 작품의 연속 파일이면 새 인물이 나온 파일에서 새 짝만 더합니다(이미 있는 줄은 그대로).')
        try: self.auto_speech.setChecked(bool(load_json(CONFIG_DIR/'app.json').get('auto_speech_table',True)))
        except Exception: self.auto_speech.setChecked(True)
        self.auto_speech.toggled.connect(self._auto_speech_toggled)
        for w in (self.speech_add,self.speech_delete,self.speech_generate,self.auto_speech): row.addWidget(w)
        self.speech_lock_note=ElidedLabel('',mode=Qt.ElideRight); theme.style(self.speech_lock_note,'color:{sub};padding-left:6px;'); row.addWidget(self.speech_lock_note,1)
        # v2.7.6.2: how firmly the table's levels are kept (호칭 are kept in every mode).
        from ..speech_levels import SPEECH_MODES, SPEECH_MODE_LABELS, speech_mode
        row.addWidget(theme.style(QLabel('말투 적용'),theme.CAPTION))
        self.speech_mode=FitNoWheelCombo(); self.speech_mode.setSizePolicy(QSizePolicy.Fixed,QSizePolicy.Fixed)
        for m in SPEECH_MODES: self.speech_mode.addItem(SPEECH_MODE_LABELS[m],m)
        self.speech_mode.setToolTip('말투 적용은 다음 번역 요청부터 적용됩니다. 이미 번역된 내용은 변경하지 않습니다.\n'
                                    '· 모델에 맡김(기본): 원문과 앞선 같은 인물의 대화를 기준으로 말투를 정하고 유지합니다.\n'
                                    '· 말투표대로: 화자와 상대가 일치할 때 표의 말투를 기본으로 사용합니다.\n'
                                    '   다툼·명령·위장·관계 변화 등 원문에 이유가 있으면 자연스럽게 달라질 수 있습니다.\n'
                                    '· 호칭은 두 모드 모두 실제 화자·상대·원문 의미가 일치할 때만 적용합니다.\n'
                                    '자동 말투 재번역은 하지 않습니다.')
        try: cur=speech_mode(load_json(CONFIG_DIR/'app.json').get('speech_mode'))
        except Exception: cur='model'
        self.speech_mode.setCurrentIndex(max(0,self.speech_mode.findData(cur)))
        # v2.7.7.1: wide enough for "말투표대로(권장)" (it was cut to "말투표대로(권").
        self.speech_mode.setSizeAdjustPolicy(QComboBox.AdjustToContents); self.speech_mode.updateGeometry()
        self.speech_mode.currentIndexChanged.connect(self._speech_mode_changed)
        row.addWidget(self.speech_mode)
        v.addLayout(row)
        self.speech_tab=self._scroll_page(tab); self.tabs.addTab(self.speech_tab,'인물 말투')
        for sig in (self.speech_table.model().rowsInserted, self.speech_table.model().rowsRemoved, self.speech_table.model().modelReset):
            sig.connect(lambda *_: self._update_speech_tab_title())
        self._speech_tried=set(); self._speech_fail=''; self._auto_notes=[]; self._analysis_lines=[]
        self.speech_table.itemChanged.connect(lambda _i: self._save_workspace() if not getattr(self,'_filling_speech',False) else None)

    def _speech_mode_changed(self, _i=None):
        try:
            cfg=load_json(CONFIG_DIR/'app.json'); cfg['speech_mode']=str(self.speech_mode.currentData() or 'model'); save_json(CONFIG_DIR/'app.json',cfg)
        except Exception:
            pass

    def _update_speech_tab_title(self):
        try:
            n=len(self._speech_rows()) if hasattr(self,'speech_table') else 0
            self.tabs.setTabText(self.tabs.indexOf(self.speech_tab),f'인물 말투 ({n})' if n else '인물 말투')
        except RuntimeError:
            pass

    def _add_speech_row(self, r: dict):
        history_before=self.speech_table.capture() if not r and self.speech_table.history_editable() else None
        from ..speech_levels import EDITOR_LEVELS, normalize_level
        self._filling_speech=True
        try:
            i=self.speech_table.rowCount(); self.speech_table.insertRow(i)
            self.speech_table.setItem(i,0,QTableWidgetItem(str(r.get('speaker',''))))
            self.speech_table.setItem(i,1,QTableWidgetItem(str(r.get('listener',''))))
            from .table_combo import TableComboBox
            combo=TableComboBox(); combo.setProperty('plainLock',True); combo.addItems(EDITOR_LEVELS)
            lv=normalize_level(r.get('level','')) or '반말'; combo.setCurrentIndex(max(0,combo.findText(lv)))
            combo.currentIndexChanged.connect(lambda _i: (self._save_workspace(), self._update_speech_tab_title()))
            self._lock_speech_box(combo)      # a row made while a job runs is locked like the others
            self.speech_table.setCellWidget(i,2,combo)
            combo.setProperty('_history_level',combo.currentText())
            combo.activated.connect(lambda _i,c=combo: self.speech_table.record_combo(c))
            combo.installEventFilter(self.speech_table)
            self.speech_table.setItem(i,3,QTableWidgetItem(str(r.get('address',''))))
            self.speech_table.setItem(i,4,QTableWidgetItem(str(r.get('note',''))))
        finally:
            self._filling_speech=False
        if not r: self.speech_table.setCurrentCell(i,0); self.speech_table.editItem(self.speech_table.item(i,0))
        self._update_speech_tab_title()
        if history_before is not None: self.speech_table.record(history_before)

    SPEECH_LOCKED='번역 중에는 변경할 수 없음'
    SPEECH_LOCKED_TIP=('번역 · 분석 중에는 말투표를 변경할 수 없습니다. 지금 번역 중인 파일은 시작할 때의 말투표로 끝까지 번역합니다.\n'
                       '고치려면 [번역 중지]를 누르고 고친 뒤 이어서 번역하세요. 남은 부분부터 적용됩니다.')

    def _lock_speech_box(self, combo):
        locked=bool(getattr(self,'_inputs_locked',False))
        combo.setEnabled(not locked); combo.setToolTip(self.SPEECH_LOCKED_TIP if locked else '')

    def _delete_speech_rows(self):
        if not self.speech_table.history_editable(): return
        selected={i.row() for i in self.speech_table.selectedIndexes()}
        if not selected and self.speech_table.currentRow()>=0: selected={self.speech_table.currentRow()}
        if not selected: return
        before=self.speech_table.capture()
        for r in sorted(selected,reverse=True): self.speech_table.removeRow(r)
        self._save_workspace()
        if not self.speech_table.rowCount(): self._forget_speech_attempt()
        self._update_speech_tab_title(); self.speech_table.record(before)

    def _forget_speech_attempt(self):
        """An emptied speech table (or a fresh start) lets the next translation start build it
        again. Without this, an earlier attempt in this session (automatic or the button)
        kept the automatic one from running until the program was restarted."""
        if not hasattr(self,'speech_table') or self._speech_rows(): return
        try:
            key=self._source_sha() or hashlib.sha256(self._speech_source().encode('utf-8')).hexdigest()
            self._speech_tried.discard(key)
        except Exception:
            pass
        if getattr(self,'_speech_done_saved',False):
            self._speech_done_saved=False; self._save_workspace()

    def _speech_rows(self) -> list[dict]:
        from ..speech_levels import clean_rows
        rows=[]
        for i in range(self.speech_table.rowCount()):
            cell=lambda c: (self.speech_table.item(i,c).text().strip() if self.speech_table.item(i,c) else '')
            combo=self.speech_table.cellWidget(i,2)
            rows.append({'speaker':cell(0),'listener':cell(1),'level':combo.currentText() if combo else '','address':cell(3),'note':cell(4)})
        return clean_rows(rows)

    def _address_note(self) -> str:
        """The narrator's gender from the speech table, glossary entries that fix an address
        (单单姐 = 단단저, 老姨 = 노이) and names whose address the narrator would not use."""
        try:
            from ..speech_levels import narrator_gender, address_mismatches, NARRATOR
            from ..term_extraction import split_address, is_address_term
            rows=self._speech_rows() if hasattr(self,'speech_table') else []
            terms=self._terms() if hasattr(self,'term_table') else {}
            parts=[]
            fixed=[]
            for a,b in terms.items():
                split=split_address(a,b)
                if split: fixed.append(f'{b}({a}) → 이름만 {split[1]}({split[0]})')
                elif is_address_term(a): fixed.append(f'{b}({a}) → 호칭이라 빼기')
            gender=narrator_gender(rows)
            if gender:
                who,sis,bro=('남자','누나','형') if gender=='male' else ('여자','언니','오빠')
                parts.append(f'1인칭 화자({NARRATOR}): {who} (말투표의 관계 메모로 판단) · 화자가 부르는 姐는 {sis}, 哥는 {_ro(bro)} 번역')
                names=list(terms.values())+[r[k] for r in rows for k in ('speaker','listener')]
                wrong=[n for n in address_mismatches(gender,names) if not any(n in f for f in fixed)]
                if wrong:
                    src={b:a for a,b in terms.items()}
                    shown=', '.join(f"{n}({src[n]})" if n in src else n for n in wrong[:5])
                    parts.append(f'맞지 않는 호칭: {shown} — 확정 용어집에서 이름만 남기거나(예: 丹丹 → 단단) '
                                 f'{sis}·{_ro(bro)} 고치고, 말투표 이름도 같게 고치세요')
            if fixed:
                parts.append('확정 용어집에 호칭이 든 항목: '+', '.join(fixed[:5])+(' …' if len(fixed)>5 else '')
                             +' — 이전 추출에서 들어온 것이니 고치면 번역이 문맥대로 호칭을 붙입니다')
            return ' · '.join(parts)
        except Exception:
            return ''

    def _sort_speech_rows(self, col: int):
        if col not in (0,1) or not hasattr(self,'speech_table'): return
        hh=self.speech_table.horizontalHeader()
        same=getattr(self,'_speech_sort',None)
        desc=bool(same and same[0]==col and not same[1])
        self._speech_sort=(col,desc)
        keys=('speaker','listener') if col==0 else ('listener','speaker')
        rows=sorted(self._speech_rows(), key=lambda r: (r[keys[0]], r[keys[1]]), reverse=desc)
        self._set_speech_rows(rows)
        hh.setSortIndicatorShown(True)
        hh.setSortIndicator(col, Qt.DescendingOrder if desc else Qt.AscendingOrder)
        self._save_workspace()

    def _set_speech_rows(self, rows):
        from ..speech_levels import clean_rows
        if not hasattr(self,'speech_table'): return
        self.speech_table.setRowCount(0)
        for r in clean_rows(rows): self._add_speech_row(r)
        self._update_speech_tab_title()

    def _speech_names(self) -> dict[str,str]:
        """Book glossary first; shared entries are considered only if they occur in this book."""
        from ..term_extraction import valid_rendering, is_ordinary_word
        out={}
        # The book's confirmed glossary only: a shared-glossary entry becomes a character of
        # this book once the extraction confirms it (an unconfirmed 慢慢 is the word "slowly").
        merged=dict(self._terms())
        from ..term_extraction import drop_name_phrases
        merged=drop_name_phrases(merged)   # 陈屿放 -> 진서가 놓다 is not a character
        for src,ko in merged.items():
            if is_ordinary_word(src) or not valid_rendering(src,ko): continue
            if not re.fullmatch(r'[가-힣 ]{1,10}',ko.strip()): continue
            out[src]=ko.strip()
        return out

    def _speech_roster(self, source: str, names: dict, lang: str, phase3=False):
        """(roster for the prompt, names the answer may use, narrator/family roles)."""
        from ..speech_levels import rank_names, role_entries, role_parse_names, ROSTER_MAX
        roles=role_entries(source,lang,taken=names.keys())
        if phase3 and '나' not in roles.values():
            from ..phase3_detection import rank_roster
            roster=rank_roster(source,rank_names(source,names,limit=len(names)),ROSTER_MAX)
        else:
            roster={**roles,**rank_names(source,names,limit=max(2,ROSTER_MAX-len(roles)))}
        return roster,{**role_parse_names(roles),**names},roles

    def _speech_people(self) -> int:
        """Glossary names plus narrator/family roles available for a speech table."""
        from ..speech_levels import role_entries
        names=self._speech_names()
        if len(names)>=2: return len(names)
        return len(names)+len(role_entries(self._speech_source(),self.pm.active.source_language,taken=names.keys()))

    def _speech_source(self) -> str:
        if getattr(self,'_batch_analysis',None) is not None:
            return self.source_text or ''      # the folder file being prepared
        return self.preview.toPlainText() if self._preview_edited() else (self.source_text if self.input_mode=='single' else '')

    # ------------------------------------------------------------ 작품 개요 (v2.7.4)
    def _overview_key(self) -> str:
        # The sha of a 20 MB book takes a moment: worked out once per opened source text.
        src=getattr(self,'source_text',None)
        cache=getattr(self,'_overview_key_cache',None)
        if src and cache is not None and cache[0] is src:
            return cache[1]
        key=self._source_sha()
        if src and key:
            self._overview_key_cache=(src,key)
        if not key:
            src=self._speech_source() if hasattr(self,'preview') else ''
            key=hashlib.sha256(src.encode('utf-8')).hexdigest() if src.strip() else ''
        return key

    def _refresh_overview_box(self, force: bool = False):
        """Show the 작품 개요 of the source now open (kept per source text)."""
        if not hasattr(self,'overview_box'): return
        key=self._overview_key()
        if key==self._overview_shown_key and not force: return
        self._flush_overview_save()
        if key!=self._overview_shown_key: self._sync_overview_option()   # another book: no old "만들지 못함"
        self._overview_shown_key=key
        self._overview_filling=True
        try: self.overview_box.setPlainText(self.overview_store.get(key) if key else '')
        finally: self._overview_filling=False

    def _refresh_overview_quietly(self):
        try: self._refresh_overview_box()
        except Exception: pass

    def _overview_edited(self):
        if self._overview_filling: return
        self._overview_dirty=True; self._overview_timer.start()

    def _flush_overview_save(self):
        if not getattr(self,'_overview_dirty',False): return
        self._overview_dirty=False
        if self._overview_shown_key:
            self.overview_store.put(self._overview_shown_key,self.overview_box.toPlainText())

    def _overview_enabled(self) -> bool:
        """고급 설정 · 작품 개요 사용 (on by default)."""
        try: return load_json(CONFIG_DIR/'app.json').get('book_overview',True) is not False
        except Exception: return True

    def _sync_overview_option(self):
        if not hasattr(self,'overview_box'): return
        on=self._overview_enabled()
        self.overview_generate.setVisible(on)
        self._overview_title.setText('작품 개요 (자동 · 결말 제외)' if on else '작품 개요 (꺼짐 · 고급 설정에서 켤 수 있음 · 번역에 보내지 않음)')

    def _overview_for_job(self) -> str:
        """The 작품 개요 the job sends as reference ('' for a document, or when it is off)."""
        if self.content_kind!='novel' or not hasattr(self,'overview_store') or not self._overview_enabled(): return ''
        try:
            self._refresh_overview_box(); self._flush_overview_save()
            text=self.overview_store.get(self._overview_key())
        except Exception:
            text=''
        if not text and self.input_mode=='folder' and self.batch_relation.currentData()=='continuous':
            text=getattr(self,'_batch_overview_last','') or ''
        return text

    def _digest_engines_for_job(self) -> list:
        """간략 요약 요약집 (v2.7.9.7): the 용어·말투 분석 engines the job uses for the result file's
        summary once the book is translated ([] = none: a document, 작품 개요 off, or the
        continuous files of one work, which keep the 작품 개요)."""
        try:
            if self.content_kind!='novel' or not self._overview_enabled(): return []
            if self.input_mode=='folder' and self.batch_relation.currentData()=='continuous': return []
            return list(self._extraction_engines() or [])
        except Exception:
            return []

    def _overview_request(self, source: str, names: dict, lang: str, force: bool = False, roles=()):
        """The 작품 개요 question for the analysis thread, or None when the book has one
        already (or is a document, or 한 작품의 연속 파일 already made one)."""
        from ..book_overview import sample_text, build_prompts, people_for_genders
        if self.content_kind!='novel' or lang not in ('zh','ja','en') or not hasattr(self,'overview_store'): return None
        if not self._overview_enabled(): return None       # 고급 설정에서 끔
        if not force:
            if self.overview_store.get(self._overview_key()): return None
            if (getattr(self,'_batch_analysis',None) is not None and self._batch_analysis.get('continuous')
                    and getattr(self,'_batch_overview_last','')): return None
        samples=self._busy_call(lambda: sample_text(source,lang),'작품 개요 · 원문 표본 준비 중…')
        if len(samples)<200: return None
        # Only the main people are asked about (a long list of families and places made a
        # local model repeat one name until the answer was cut off, v2.7.4).
        people=people_for_genders(names,roles)
        return (build_prompts(samples,people,lang),build_prompts(samples,people,lang,as_json=True),dict(people))

    def _overview_made(self, res, key: str, auto: bool):
        from ..book_overview import compose
        if not isinstance(res,dict) or not key: return
        text=compose(res.get('overview',''),res.get('genders') or {})
        if key==self._overview_shown_key: self._flush_overview_save()
        if self.overview_store.get(key): return       # written by hand meanwhile: kept
        self.overview_store.put(key,text)
        if getattr(self,'_batch_analysis',None) is not None and self._batch_analysis.get('continuous'):
            self._batch_overview_last=text
        if key in (self._overview_shown_key,self._overview_key()): self._refresh_overview_box(force=True)
        self._overview_title.setText('작품 개요 (자동 · 결말 제외)')
        g=res.get('genders') or {}
        first=re.split(r'(?<=[.!?])\s',str(res.get('overview','')).strip(),maxsplit=1)[0][:80]
        self._analysis_log(f'작품 개요 · 만듦 ({len(res.get("overview",""))}자'+(f' · 인물 성별 {len(g)}명' if g else '')
                           +f') · "{first}…" · 전체는 작품 메모 탭에서 보고 고칠 수 있음 (참고용 · 고쳐도 다시 번역하지 않음)', auto)

    def _overview_failed(self, why: str, auto: bool):
        """The overview could not be made: said plainly, the translation goes on without it."""
        why=str(why or '').strip()[:160]
        self._overview_title.setText('작품 개요 (만들지 못함 · [작품 개요 자동 생성]으로 다시 만들 수 있음)')
        self._analysis_log(f'작품 개요를 만들지 못함 · {why} · 번역은 개요 없이 그대로 진행 · 작품 메모 탭의 [작품 개요 자동 생성]으로 다시 만들 수 있음', auto)

    def _generate_overview(self):
        if self._extracting():
            if isinstance(self._term_thread, OverviewThread):
                self._term_thread.requestInterruption(); self.overview_generate.setEnabled(False)
                self.status.setText('작품 개요 생성 취소 요청 · 중단하는 중…')
            return
        if self.worker and self.worker.isRunning(): return
        if self.content_kind!='novel':
            QMessageBox.information(self,'작품 개요','작품 개요는 소설 번역에서만 만듭니다.'); return
        source=strip_marks(self._speech_source())
        if not source.strip():
            QMessageBox.information(self,'원문 필요','TXT·PDF·EPUB 한 파일을 선택하거나 원문 창에 글을 붙여넣은 뒤 실행하세요.'); return
        lang=self.pm.active.source_language
        roster,_parse_names,_roles=self._speech_roster(source,self._speech_names(),lang)
        req=self._overview_request(source,roster,lang,force=True,roles=_roles)
        if req is None:
            QMessageBox.information(self,'작품 개요','이 원문으로는 작품 개요를 만들 수 없습니다(중국어·일본어·영어 소설, 충분한 길이의 원문 필요).'); return
        if self.overview_box.toPlainText().strip():
            if QMessageBox.question(self,'작품 개요 다시 만들기','지금 작품 개요를 새로 만든 것으로 바꿀까요?')!=QMessageBox.Yes: return
        engines=self._extraction_engines()
        if not engines:
            QMessageBox.warning(self,'작품 개요','쓸 수 있는 엔진이 없습니다. API 설정에서 엔진을 준비해 주세요.'); return
        self._overview_target=self._overview_key()
        self._analysis_kind='작품 개요'; self._analysis_is_auto=False; self._analysis_lines=[]
        self._analysis_log('작품 개요 만들기 시작 · 엔진 '+self._analysis_engine_text(engines), False)
        self._lock_inputs(True); self.start.setEnabled(False)
        self.overview_generate.setEnabled(True); self.overview_generate.setText('개요 생성 취소')
        self._set_analysis_busy(True,'개요 만드는 중…','작품 개요 만드는 중')
        self._term_thread=OverviewThread(engines,req,self)
        self._connect_stage(self._term_thread)
        self._overview_result=(False,'작품 개요 만들기가 종료되었습니다.')
        self._term_thread.done.connect(lambda ok,res:setattr(self,'_overview_result',(ok,res)))
        self._term_thread.finished.connect(self._overview_finished); self._term_thread.start()
        self._update_ready_state()

    def _overview_finished(self):
        from ..book_overview import compose
        ok,res=self._overview_result; thread=self._term_thread; self._term_thread=None
        if thread is not None: thread.deleteLater()
        took=self._analysis_took()
        self._lock_inputs(False); self.overview_generate.setText('작품 개요 자동 생성'); self._set_analysis_busy(False)
        if getattr(self,'_close_after_extract',False):
            self.close(); return
        key=getattr(self,'_overview_target','')
        if ok and isinstance(res,dict) and key:
            text=compose(res.get('overview',''),res.get('genders') or {})
            self.overview_store.put(key,text)
            if key==self._overview_shown_key: self._refresh_overview_box(force=True)
            g=res.get('genders') or {}
            note=f'작품 개요 · 만듦 ({len(res.get("overview",""))}자'+(f' · 인물 성별 {len(g)}명' if g else '')+f') · 걸린 시간 {took}'
            self.on_worker_issue(note); self.status.setText(note)
            self.tabs.setCurrentWidget(self.book_memory.parentWidget())
        elif res=='사용자 취소':
            self.status.setText('작품 개요 만들기 취소됨')
        else:
            note=f'작품 개요 만들기 실패 · {str(res)[:200]}'+(f' · 걸린 시간 {took}' if took else '')
            self.on_worker_issue(note); QMessageBox.warning(self,'작품 개요',note)
        self._update_ready_state()

    def _speech_auto_due(self) -> bool:
        # _speech_force_once: names were just split in the 한글 이름 겹침 window and the user
        # asked for a new speech table, so it is built even with the automatic option off.
        forced=bool(getattr(self,'_speech_force_once',False))
        if not (forced or (hasattr(self,'auto_speech') and self.auto_speech.isChecked())) or self.input_mode!='single': return False
        if self._speech_rows() or self.pm.active.source_language not in ('zh','en','ja'): return False
        key=self._source_sha() or hashlib.sha256(self._speech_source().encode('utf-8')).hexdigest()
        if key in self._speech_tried or self._speech_people()<2: return False
        if not forced and getattr(self,'_speech_done_saved',False) and self._book_has_progress():
            # Tried (or skipped) before for this book, and part of it is already translated
            # without a table: a table now would change the speech levels mid-book.
            return False
        return True

    def _book_has_progress(self) -> bool:
        if self.input_mode!='single' or not self.source_bytes: return False
        try:
            sha=hashlib.sha256(self.source_bytes).hexdigest()
            return Database(DATA_DIR/TRANSLATION_DB_NAME).has_progress_for_source(sha,self.pm.active.id,source_path=self.source_path)
        except Exception:
            return False

    def _generate_speech(self):
        if self._extracting():
            if isinstance(self._term_thread, SpeechExtractThread):
                self._term_thread.requestInterruption()
                self.speech_generate.setEnabled(False)
                self.status.setText('말투표 생성 취소 요청 · 중단하는 중…')
            return
        if self.worker and self.worker.isRunning(): return
        # v2.7.8.0: the button needs the book's character names: roles alone (나 · 누나) made a
        # table of roles. Only after an extraction found fewer than two names (a nameless
        # first-person family story) are roles enough.
        if len(self._speech_names())<2 and self._source_sha() not in (self._auto_terms_sha,getattr(self,'_terms_tried_sha','')):
            QMessageBox.information(self,'인명·용어 추출 먼저','말투표는 확정 용어집의 인물 이름으로 만듭니다. 먼저 확정 용어집 탭에서 [인명·용어 자동 추출]을 해 주세요.'); return
        if self._speech_people()<2:
            QMessageBox.information(self,'인물 이름 필요','말투표는 확정 용어집의 인물 이름(그리고 1인칭 화자·가족 호칭)을 바탕으로 만듭니다. 먼저 확정 용어집 탭에서 [인명·용어 자동 추출]로 이름을 채워 주세요.'); return
        if not self._speech_source().strip():
            QMessageBox.information(self,'원문 필요','TXT·PDF·EPUB 한 파일을 선택하거나 원문 창에 글을 붙여넣은 뒤 실행하세요.'); return
        if self._speech_rows():
            if QMessageBox.question(self,'말투표 다시 만들기','지금 말투표를 새로 만든 것으로 바꿀까요?')!=QMessageBox.Yes: return
        if not self._begin_speech_extraction(auto=False) and self._speech_fail:
            self.on_worker_issue(self._speech_fail)
            QMessageBox.warning(self,'말투표 자동 생성',self._speech_fail)

    def _begin_speech_extraction(self, auto: bool) -> bool:
        from ..speech_levels import sample_dialogue, build_prompts, parse_table, split_samples, SAMPLE_CHARS
        from ..lexical_guidance import extra_pack
        self._speech_fail=''
        names=self._speech_names(); source=self._speech_source(); lang=self.pm.active.source_language
        if lang=='zh':
            # v2.8.0.0: 知曉 next to 薛知曉 in the glossary is one person (설지효) in the table.
            from ..term_checks import same_person_names
            names=same_person_names(names)
        key=self._source_sha() or hashlib.sha256(source.encode('utf-8')).hexdigest(); self._speech_tried.add(key); self._speech_key=key
        cues=[c for c in list(getattr(self.pm.active,'lexical_guidance',{}) or {})+list(extra_pack(lang)) if 0<len(c)<=(12 if lang=='en' else 4)]
        # The characters shown to the model: the first-person narrator and family roles when the
        # book has them, then the glossary names most present in this book's dialogue (never the
        # first rows of the glossary table). Answers may name any glossary entry or role.
        source=self._busy_call(lambda: strip_marks(source),'인물 말투 · 원문 준비 중…')
        from ..phase3_detection import scene_batches, fallback_batches, build_scene_prompt
        analysis_engines=self._extraction_engines()
        phase3=bool(lang=='zh' and len(source)>=200_000 and analysis_engines and analysis_engines[0][0]=='local')
        roster,parse_names,roles=self._busy_call(lambda: self._speech_roster(source,names,lang,phase3=phase3),'인물 말투 · 인물 후보를 찾는 중…')
        phase3=phase3 and '나' not in roles.values() and len(roster)>=2
        if phase3:
            main=self._busy_call(lambda: scene_batches(source,roster,cues=cues),'인물 말투 · 실제 대화 장면을 선별하는 중…')
            if not main: phase3=False
        if phase3:
            samples='\n\n'.join(main); parts=fallback_batches(main)
            engines=analysis_engines; provider_id=engines[0][0]
            prompts=[build_scene_prompt(m,roster,lang) for m in main]
            fallback_prompts=[build_scene_prompt(m,roster,lang) for m in parts]
            local_prompts=[build_scene_prompt(m,roster,lang,as_json=True) for m in main]
            local_fallback=[build_scene_prompt(m,roster,lang,as_json=True) for m in parts]
        else:
            if lang=='zh' and analysis_engines and analysis_engines[0][0]=='local' and len(source)>=200_000:
                roster,parse_names,roles=self._busy_call(lambda: self._speech_roster(source,names,lang),'인물 말투 · 기존 대화 표본 준비 중…')
            # Up to three 6,000-character samples from different parts of a long book (v2.7.4).
            samples=self._busy_call(lambda: sample_dialogue(source,roster,cues=cues,limit=SAMPLE_CHARS*3),'인물 말투 · 원문 대화 준비 중…') if len(roster)>=2 else ''
            if not samples:
                self._speech_fail='인물 말투표 · 원문에서 인물 이름이 나오는 대사를 찾지 못해 말투표 없이 번역합니다'; return False
            engines=self._extraction_engines()
            if not engines:
                self._speech_fail='인물 말투표 · 쓸 수 있는 엔진이 없어 말투표 없이 번역합니다'; return False
            provider_id=engines[0][0]
            if len(samples)<=int(SAMPLE_CHARS*1.2):
                main=[samples]; parts=split_samples(samples)               # a short book: one request, as before
            else:
                main=split_samples(samples,parts=min(3,-(-len(samples)//SAMPLE_CHARS))); parts=split_samples(samples,parts=6)
            prompts=[build_prompts(m,roster,lang) for m in main]
            fallback_prompts=[build_prompts(part,roster,lang) for part in parts]
            local_prompts=[build_prompts(m,roster,lang,as_json=True) for m in main]
            local_fallback=[build_prompts(part,roster,lang,as_json=True) for part in parts]
        overview=self._overview_request(source,roster,lang,roles=roles)
        asked=[]
        def fill(rows,single=False,source=source,roster=dict(roster),roles=set(roles),lang=lang,cues=list(cues),glossary=dict(names),asked=asked):
            # v2.7.6: main characters the first answer left out, asked about with their own dialogue.
            from ..speech_levels import missing_people, focused_samples, FILL_PER_ASK, hero_source
            if single:
                # v2.7.6.1: characters asked about in a group that still have no row, each alone (at most 3)
                have={r['speaker'] for r in rows}|{r['listener'] for r in rows}
                groups=[[p] for p in asked if p[1] not in have][:3]
                label='빠진 인물 말투 다시 · '
            else:
                hero=hero_source(rows,glossary,source)
                people=missing_people(rows,source,roster,roles,glossary=glossary,lang=lang,hero=hero)
                asked[:]=people
                groups=[people[n:n+FILL_PER_ASK] for n in range(0,len(people),FILL_PER_ASK)]
                label='빠진 인물 말투 '
            asks=[]
            for k,group in enumerate(groups,1):
                shown={**roster,**{p:ko for p,ko in group}}   # a glossary character outside the roster is named to the model
                text=focused_samples(source,shown,[p for p,_ in group],cues=cues)
                if not text: continue
                what=('③ ' if overview else '')+label+f'{k}/{len(groups)} · '+', '.join(ko for _,ko in group)
                asks.append((what,build_prompts(text,shown,lang),build_prompts(text,shown,lang,as_json=True)))
            return asks
        self._speech_auto=auto; self._term_source_sha=self._source_sha()
        self._analysis_kind='인물 말투표'; self._analysis_is_auto=auto; self._analysis_lines=[]
        self._analysis_log(('번역 전 ' if auto else '')+f'인물 말투표 만들기 시작 · 용어집 {len(names)}개 중 대사에 많이 나오는 인물 {len({v for k,v in roster.items() if k not in roles})}명'
                           +(f' + 화자·가족 호칭 {len(roles)}개' if roles else '')
                           +(' ('+', '.join(list(roster.values())[:8])+(' …' if len(roster)>8 else '')+')' if roster else '')
                           +f' · 대사 표본 {len(samples):,}자'+(f'({len(main)}묶음)' if len(main)>1 else '')
                           +(' · 작품 개요(요약) 사용 중 — 요약을 먼저 만든 뒤 말투표를 만들어 시간이 더 걸릴 수 있음' if overview else '')
                           +' · 엔진 '+self._analysis_engine_text(engines), auto)
        self._lock_inputs(True); self.start.setEnabled(False)
        self.speech_generate.setEnabled(True); self.speech_generate.setText('말투표 생성 취소'); self.status.setText(('번역 전 ' if auto else '')+f'인물 말투표 만드는 중 · 인물 {len(names)}명 · {provider_id} · 정밀 검출로 시간이 걸릴 수 있음')
        self._speech_skip=False
        # Short caption (v2.7.51): the long [말투표 건너뛰고 번역 시작] widened the button and
        # squeezed the moving bar beside it to a sliver on a normal-width window.
        self._set_analysis_busy(True, SPEECH_SKIP_CAPTION if auto else '말투표 검출 중…',
                                ('번역 전 ' if auto else '')+f'인물 말투표 만드는 중 · 인물 {len(names)}명 · 정밀 검출로 시간이 걸릴 수 있음')
        self._term_thread=SpeechExtractThread(engines,prompts,lambda text,n=dict(parse_names): parse_table(text,n),self,
                                              fallback_prompts=fallback_prompts,local_prompts=local_prompts,
                                              local_fallback_prompts=local_fallback,overview=overview,fill=fill)
        self._term_thread.phase2_gender=True
        if phase3:
            self._term_thread.phase3_samples=list(main)
            self._term_thread.phase3_fallback_samples=list(parts)
            self._term_thread.phase3_names=dict(roster)
        if not overview:
            try:
                from ..book_overview import split as split_overview
                body,genders=split_overview(self._overview_for_job())
                self._term_thread.cached_overview=body
                self._term_thread.cached_genders=genders
            except Exception: self._term_thread.cached_genders={}
        if overview:
            okey=self._overview_key()
            self._term_thread.overview_done.connect(lambda res,k=okey,a=auto: self._overview_made(res,k,a))
            self._term_thread.overview_failed.connect(lambda why,a=auto: self._overview_failed(why,a))
            self._analysis_note='작품 개요(요약) 사용 중 · 시간이 더 걸릴 수 있음'
        else:
            self._analysis_note=''
        self._connect_stage(self._term_thread)
        self._speech_result=(False,'말투표 만들기가 종료되었습니다.')
        self._term_thread.done.connect(lambda ok,res:setattr(self,'_speech_result',(ok,res)))
        self._term_thread.finished.connect(self._extract_speech_finished); self._term_thread.start()
        self._update_ready_state()
        return True

    def _extract_speech_finished(self):
        ok,res=self._speech_result; thread=self._term_thread; self._term_thread=None
        if thread is not None: thread.deleteLater()
        auto=getattr(self,'_speech_auto',False); self._speech_auto=False
        skipped=bool(getattr(self,'_speech_skip',False)); self._speech_skip=False
        took=self._analysis_took(); lines=list(getattr(self,'_analysis_lines',[]) or []); self._analysis_lines=[]
        self._lock_inputs(False); self.speech_generate.setText('말투표 자동 생성'); self._set_analysis_busy(False)
        if getattr(self,'_close_after_extract',False):
            self.close(); return
        self.speech_generate.setEnabled(True)
        batch=getattr(self,'_batch_analysis',None)
        if self._stale_batch_result(thread,batch): return
        if not (not ok and res=='사용자 취소' and not skipped):
            self._speech_done_saved=True; self._save_workspace()   # an attempt (or a skip) that finished
        if batch is not None and not ok and res=='사용자 취소':
            # Folder run: [번역 중지] stops the run; [말투표 생성 취소] only skips this file's table.
            self._speech_tried.discard(getattr(self,'_speech_key',''))
            batch['notes']+=lines+([] if self._stop_batch else [f'인물 말투표 · 취소됨 (사용자) · 이 파일은 말투표 없이 진행 · {took} 경과'])
            self._batch_continue(); return
        if not ok and res=='사용자 취소' and auto and skipped:
            # [말투표 건너뛰기]: this book's automatic attempt is over (it is not
            # asked again on resume); the button on the 인물 말투 tab can still build it later.
            self._auto_start(getattr(self,'_auto_terms_force',False), list(getattr(self,'_auto_notes',[]))+lines+[
                f'인물 말투표 · 건너뜀 (사용자 선택) · {took} 경과 · 말투표 없이 번역합니다 · 필요하면 인물 말투 탭의 [말투표 자동 생성]으로 나중에 만들 수 있습니다'])
            self._auto_notes=[]
            return
        if not ok and res=='사용자 취소':
            # A cancelled attempt is not a finished one: the next start tries again.
            self._speech_tried.discard(getattr(self,'_speech_key',''))
            if not auto: self.on_worker_issue(f'인물 말투표 만들기 취소됨 · 걸린 시간 {took}')
            self._update_ready_state()
            self.status.setText('말투표 자동 생성 취소됨 · 번역은 시작하지 않았습니다')
            return
        stale=ok and getattr(self,'_term_source_sha','')!=self._source_sha()
        info=res if ok and isinstance(res,dict) else {'rows':list(res) if ok else []}
        rows=list(info.get('rows') or []) if ok and not stale else []
        if rows:
            # folder file: the rows it already had stay as they are, only new pairs are added
            self._set_speech_rows(self._batch_merge_rows(rows) if batch is not None else rows); self._save_workspace()
        accepted_rows=self._speech_rows()
        if ok and not stale:
            parts=info.get('parts',1); failed=info.get('failed',0); used=info.get('used') or []
            requests=info.get('requests',0)
            voted=info.get('voted',0)
            how=(f' · 분할 분석 {parts}묶음 중 {parts-failed}묶음 성공' if parts>1 else ' · 전체 문맥 1회 분석')+f' · AI 요청 {requests}회'+(f' · 묶음끼리 말투가 엇갈린 {voted}쌍 중 {voted-len(info.get("opened") or [])}쌍은 많이 나온 쪽으로' if voted else '')+(f' · 판정이 갈려 확정 못 한 {len(info.get("opened"))}쌍은 문맥대로(호칭만 고정): '+', '.join(f"{a}→{b}"+(f" {'/'.join(c)}" if c else '') for a,b,c in info.get('opened')[:4])+(' …' if len(info.get('opened'))>4 else '') if info.get('opened') else '')+(f' · 자주 나오는데 빠졌던 인물 말투 {info.get("filled")}쌍 보탬' if info.get('filled') else '')+(' · '+'·'.join(ENGINE_LABELS.get(u,u) for u in used) if used else '')
            if rows:
                note=(f'인물 말투표 자동 생성 · {len(rows)}쌍 분석 결과 · 최종 말투표 {len(accepted_rows)}줄{how}'
                      ' (인물 말투 탭에서 확인·수정할 수 있음 · 모델 원래 답: logs\\analysis_answers.txt)')
                if accepted_rows:
                    note+=': '+', '.join(f"{r['speaker']}→{r['listener']} {r['level']}" for r in accepted_rows[:6])+(' …' if len(accepted_rows)>6 else '')
            else:
                note='인물 말투표 · 대사에서 확실한 새 관계를 찾지 못함'+(f' · 기존 말투표 {len(accepted_rows)}줄 유지' if accepted_rows else ' · 말투표 없이 번역합니다')+how
        else:
            hint=(' · 엔진이 대사 내용을 거부했습니다. API 설정의 용어·말투 분석 엔진을 로컬 LLM(검열 해제 모델)으로 고르면 그 엔진이 만듭니다. [말투 추가]로 직접 넣어도 됩니다.'
                  if any(k in str(res) for k in ('POLICY','SAFETY','REFUSAL')) else '')
            retained=(f'기존 말투표 {len(accepted_rows)}줄 유지' if accepted_rows else '말투표 없이 번역합니다')
            note=('인물 말투표 만들기 실패 · '+retained+' · '+str(res)[:160]+hint) if not stale else '원문이 바뀌어 말투표 결과를 쓰지 않았습니다'
        note+=f' · 걸린 시간 {took}' if took else ''
        if batch is not None:
            if rows:
                before_pairs={(r['speaker'],r['listener']) for r in batch.get('pre_rows') or []}
                final_pairs={(r['speaker'],r['listener']) for r in accepted_rows}
                kept=len(before_pairs & final_pairs); new=len(final_pairs-before_pairs)
                note+=f' · 기존 짝 {kept}줄 · 새 짝 {new}줄 (최종 {len(accepted_rows)}줄)'
            batch['notes']+=lines+[note]
            if batch['continuous']:
                before={(r['speaker'],r['listener']) for r in batch.get('pre_rows') or []}
                self._batch_auto_speech.update((r['speaker'],r['listener']) for r in self._speech_rows() if (r['speaker'],r['listener']) not in before)
                self._batch_mark(batch['text_sha'],'speech')
            self._batch_continue(); return
        address=self._address_note() if rows else ''
        if address and not auto:
            note+='\n'+address      # an automatic start logs it once when the translation starts
        if auto:
            self._auto_start(getattr(self,'_auto_terms_force',False), list(getattr(self,'_auto_notes',[]))+lines+[note]); self._auto_notes=[]
            return
        self.on_worker_issue(note)
        self._update_ready_state(); self.status.setText(note[:120])
        if ok and rows and accepted_rows:
            self.tabs.setCurrentWidget(self.speech_tab)
            QMessageBox.information(self,'말투표 자동 생성',f'최종 말투표 {len(accepted_rows)}줄을 적용했습니다. 틀린 줄이 있으면 고치거나 지우세요.')
        else:
            QMessageBox.warning(self,'말투표 자동 생성',note)

    def _source_sha(self) -> str:
        return hashlib.sha256((self.source_text or '').encode('utf-8')).hexdigest() if self.source_text else ''

    def _auto_terms_plan(self) -> tuple[str,str]:
        """('extract'|'ask'|'skip', note for the log). Every skip says why in the log,
        so a glossary that stays empty is never a silent surprise."""
        if not (hasattr(self,'auto_terms') and self.auto_terms.isChecked()):
            return 'skip',''
        if self.input_mode!='single':
            return 'skip',''   # a folder run decides file by file (_batch_prepare_file)
        if not self.source_text.strip():
            return 'skip',''
        have=len(self._terms())
        if have and self._auto_terms_sha==self._source_sha():
            return 'skip',f'인명·용어 자동 추출 · 이 원문은 이미 추출함 · 확정 용어집 {have}개로 번역'
        # A file that already has translated chunks is a resume: adding glossary terms now
        # changes the job identity, so everything would be translated again. Ask when the
        # glossary is empty (the user expects one); otherwise keep the current glossary.
        if not self._force_restart:
            try:
                sha=hashlib.sha256(self.source_bytes).hexdigest() if self.source_bytes else ''
                resume=bool(sha) and Database(DATA_DIR/TRANSLATION_DB_NAME).has_progress_for_source(sha,self.pm.active.id,source_path=self.source_path)
            except Exception:
                resume=False
            if resume:
                if not have and (getattr(self,'_terms_declined_saved',False) or self._source_sha() in self._auto_terms_declined):
                    return 'skip','인명·용어 자동 추출 생략 · 이 파일은 용어집 없이 이어서 번역하기로 선택함'
                if not have:
                    return 'ask',''
                return 'skip',f'인명·용어 자동 추출 생략 · 이어 번역 중인 파일이라 현재 확정 용어집 {have}개를 그대로 씁니다 (새로 추출하려면 처음부터 다시)'
        return 'extract',''

    def _ask_extract_on_resume(self) -> str:
        """'extract' (then restart from the beginning), 'resume' (no glossary) or 'cancel'."""
        box=QMessageBox(self); box.setIcon(QMessageBox.Question); box.setWindowTitle('인명·용어 자동 추출')
        box.setText('이 파일은 이전에 번역하던 기록이 있고, 확정 용어집이 비어 있습니다.\n\n'
                    '지금 인명·용어를 추출하면 용어집이 바뀌므로 이전 번역을 이어 쓰지 않고 처음부터 다시 번역합니다.\n'
                    '(이어서 번역을 고르면 이 책에서는 다시 묻지 않습니다)')
        resume=box.addButton('용어집 없이 이어서 번역',QMessageBox.AcceptRole)
        extract=box.addButton('추출 후 처음부터 번역',QMessageBox.DestructiveRole)
        box.addButton('취소',QMessageBox.RejectRole)
        # Enter keeps the saved translation: starting over is never the default.
        box.setDefaultButton(resume); box.exec()
        clicked=box.clickedButton()
        return 'extract' if clicked is extract else 'resume' if clicked is resume else 'cancel'

    # ---------------------------------------------------------------- 원문 창
    PREVIEW_HINT='이 창에 글을 붙여넣거나 고친 뒤 [번역 시작 / 계속]을 누르면 창의 내용 그대로 번역합니다.'
    RESULT_HINT='번역 결과 · 읽기 전용'

    def _set_preview_source(self, text: str):
        """Fill the 원문 window programmatically (not an edit by the user)."""
        self._preview_loading=True
        try:
            self._preview_mode='source'; self.view_source_btn.setChecked(True); self.view_result_btn.setChecked(False)
            self.preview.setReadOnly(self.input_mode=='folder')
            self.preview.setPlainText(text or '')
            self._preview_baseline=self.preview.toPlainText(); self._source_draft=self._preview_baseline
        finally:
            self._preview_loading=False
        self._view_file=None; self._batch_view=None; self._update_preview_hint(); self._update_result_buttons()

    def _show_batch_source(self, p: Path, text: str):
        """Folder run: the 원문 window shows the file being translated now, the way a single
        file is shown (v2.5.8). Display only — the window is read-only in folder mode and the
        run reads every file itself, so nothing shown here is ever translated or changes a job.
        A file is put into the window only while 원문 is on screen; otherwise it waits until
        [원문] is pressed (a big file costs no time while the live translation is watched)."""
        # v2.9.0.1: 번역 결과 shows this file only, like 원문. A reader scrolled up in the finished
        # file's result keeps it on screen (with the button back to the file in progress).
        before=self._batch_view
        if self._view_file is None and before and before[3]!=p and self._preview_mode=='result' and self._result_text.strip() \
                and self.tabs.currentWidget() is self.preview_tab:
            sb=self.preview.verticalScrollBar()
            if sb.value()<sb.maximum()-4:
                self._view_file={'path':before[3],'source':self._source_draft,'result':self._result_text,'status':self.batch_results.get(str(before[3]),('',))[0]}
        if self._view_file and self._view_file['path']==p:
            self._view_file=None              # the file looked at is the one that starts now
        self._source_draft=text or ''; self._preview_baseline=self._source_draft
        self._batch_view=(self.batch_index+1,len(self.batch_files),p.name,p)
        self._result_text=''; self._live_view=False
        if self._view_file is None:
            self._render_preview()
        self._update_preview_hint(); self._update_result_buttons()

    # ---------------------------------------------------------------- 작업 목록에서 파일 보기 (v2.9.0.1)
    # _source_draft / _result_text always belong to the file being translated; a file opened from
    # the list is kept apart in _view_file. Display only: no job, table or saved file is touched.
    def _shown_text(self, mode: str) -> str:
        v=self._view_file
        if mode=='source':
            return v['source'] if v else getattr(self,'_source_draft',self._preview_baseline)
        text=v['result'] if v else self._result_text
        if text.strip():
            return text
        if v:
            return (f'이 파일은 저장된 번역 결과가 없습니다 · {v["status"]}' if v['status'] not in ('','대기')
                    else '아직 번역 전입니다. 차례가 되면 번역하며, 원문은 [원문]에서 볼 수 있습니다.')
        if self.input_mode=='folder' and self._batch_view:
            return f'── {self._batch_view[2]} ──\n번역된 부분이 나오면 차례로 표시됩니다.'
        return ''

    def _render_preview(self):
        self._preview_loading=True
        try:
            self.preview.setPlainText(self._shown_text(self._preview_mode))
            self.preview.setReadOnly(self._preview_mode=='result' or self.input_mode=='folder' or bool(self.worker and self.worker.isRunning()))
        finally:
            self._preview_loading=False
        if self._preview_mode=='result' and self._live_view and not self._view_file:
            sb=self.preview.verticalScrollBar(); sb.setValue(sb.maximum())

    def _update_result_buttons(self):
        v=self._view_file; has=bool((v['result'] if v else self._result_text).strip()); live=self._live_view and not v
        self.view_result_btn.setEnabled(bool(self._shown_text('result').strip()))
        self.view_result_btn.setText('번역 결과 (진행 중)' if live else '번역 결과')
        self.result_copy_btn.setEnabled(has); self.result_save_btn.setEnabled(has and not live)
        self.view_back_btn.setText('번역 중인 파일로' if self._folder_running() else '마지막 번역 파일로')
        self.view_back_btn.setVisible(bool(v and self._batch_view))

    def _folder_running(self) -> bool:
        return self.input_mode=='folder' and (bool(self.worker and self.worker.isRunning()) or getattr(self,'_batch_folder',None) is not None)

    def _open_job_file(self, row: int):
        """Double click in 작업 목록: that file's 원문 and 번역 결과 (the live ones when it is the
        file being translated)."""
        if self.input_mode!='folder':
            if self.source_path:
                self.tabs.setCurrentWidget(self.preview_tab); self._show_preview('result' if self._result_text.strip() else 'source')
            return
        if self._opening_job_file or not 0<=row<len(self.batch_files): return
        p=self.batch_files[row]
        is_live=lambda: bool(self._folder_running() and self._batch_view and self._batch_view[3]==p)
        view=None
        if not is_live():
            self._opening_job_file=True; status=self.status.text()
            try:
                try: source=self._read_source(p)[0]
                except Exception as e: source=f'원문을 읽지 못했습니다 · {e}'
                label,saved=(self.batch_results.get(str(p)) or ('대기',''))[:2]; result=''
                try:
                    if saved and Path(saved).is_file(): result=Path(saved).read_text(encoding='utf-8-sig')
                except (OSError,UnicodeError) as e: label=f'결과 파일을 읽지 못함 · {e}'
                view={'path':p,'source':source,'result':result,'status':label}
            finally:
                self._opening_job_file=False
                if '글자를 꺼내는 중' in self.status.text(): self.status.setText(status)
            if p not in self.batch_files: return      # the folder changed while a PDF was read
        if is_live(): view=None
        self._view_file=view
        has=bool((view['result'] if view else self._result_text).strip())
        self._preview_mode='result' if has else 'source'
        self.view_source_btn.setChecked(not has); self.view_result_btn.setChecked(has)
        self._render_preview(); self._update_preview_hint(); self._update_result_buttons()
        self.tabs.setCurrentWidget(self.preview_tab)

    def _leave_job_file(self):
        if self._view_file is None: return
        self._view_file=None
        self._render_preview(); self._update_preview_hint(); self._update_result_buttons()

    def _page_left(self, _i=None):
        """Going to another page ends the look at another file while a folder is translated."""
        if self._view_file is not None and self.tabs.currentWidget() is not self.preview_tab and self._folder_running():
            self._leave_job_file()

    def _update_preview_hint(self):
        view=getattr(self,'_batch_view',None) if self.input_mode=='folder' else None
        if not hasattr(self,'preview_hint'):
            return
        other=self._view_file if self.input_mode=='folder' else None
        if other:
            self.preview_hint.setText(f'{other["path"].name} 보는 중 · {other["status"] or "대기"} (읽기 전용)'); self.preview_hint.setTip(None)
        elif view:
            what='번역 중인 파일' if self._folder_running() else '마지막으로 번역한 파일'
            self.preview_hint.setText(f'폴더 번역 {view[0]:,}/{view[1]:,} · {what}의 원문과 결과 (읽기 전용)')
            self.preview_hint.setTip(self.preview_hint.text()+'\n'+view[2])
        elif self.input_mode=='folder':
            self.preview_hint.setText('폴더 번역 · 번역을 시작하면 번역 중인 파일의 원문과 결과가 표시됩니다 (읽기 전용)')
            self.preview_hint.setTip(None)
        else:
            self.preview_hint.setText(self.RESULT_HINT if getattr(self,'_preview_mode','source')=='result' else self.PREVIEW_HINT); self.preview_hint.setTip(None)

    def _preview_edited(self) -> bool:
        """True when the 원문 window holds pasted/edited text that differs from the loaded file."""
        if not hasattr(self,'preview') or self.input_mode=='folder' or self._preview_mode!='source':
            return False
        # Asked several times per screen refresh; copying a whole book out of the window each
        # time cost ~50 ms at 12M characters (v2.7.1 보완). The answer only changes when the
        # window's text (its document revision) or the loaded text (the baseline) changes.
        key=(self.preview.document().revision(),id(self._preview_baseline),len(self._preview_baseline or ''))
        cached=getattr(self,'_preview_edited_cache',None)
        if cached and cached[0]==key:
            return cached[1]
        current=self.preview.toPlainText()
        edited=bool(current.strip()) and current!=self._preview_baseline
        self._preview_edited_cache=(key,edited)
        return edited

    def _paste_language_candidate(self) -> bool:
        """Text pasted (or typed) into the 원문 window as a new source, not an edit of an opened file."""
        if self.input_mode=='folder':
            return False
        if self.input_mode=='single' and self.source_path and not getattr(self,'_paste_active',False):
            return False   # an edited copy of the opened book keeps the book's language
        if (self.worker and self.worker.isRunning()) or self._extracting():
            return False
        return self._preview_edited()

    def _detect_paste_language(self) -> None:
        """Pasted text gets the same automatic source language as an opened file, unless the
        user picked the language for it themselves."""
        t=getattr(self,'_paste_lang_timer',None)
        if t is not None: t.stop()
        if getattr(self,'_paste_lang_locked',False) or not self._paste_language_candidate():
            return
        text=self.preview.toPlainText()
        sample=text[:120000]
        try:
            detected,confidence=detect_language(sample)
        except Exception:
            return
        hangul=len(re.findall(r'[가-힣]',sample))
        others=len(re.findall(r'[A-Za-z一-龥ぁ-ゟァ-ヺ]',sample))
        if hangul and hangul>=others:
            return   # mostly Korean text (a few English names must not make it English)
        want=f'{detected}-ko' if detected in {'zh','ja','en'} and confidence>=0.70 else ''
        if not want or want==self.pm.active.id or self.lang.findData(want)<0:
            return
        if self.input_mode=='single' and self.source_bytes:
            # An earlier paste is the current source: this text becomes the source first, so
            # switching the language keeps it in the window.
            if not self._use_preview_as_source():
                return
        idx=self.lang.findData(want)
        self.lang.blockSignals(True); self.lang.setCurrentIndex(idx); self.lang.blockSignals(False)
        self.lang.setToolTip(self.lang.currentData(Qt.ToolTipRole) or '')
        self._apply_profile(want)
        names={'zh':'중국어','ja':'일본어','en':'영어'}
        self.status.setText(f'원문 언어를 {names[detected]}로 자동 설정했습니다 (붙여넣은 글 분석) · 다르면 원문 언어 칸에서 바꾸세요')

    def _preview_changed(self):
        if self._preview_loading or self._preview_mode!='source':
            return
        if not self.preview.document().isEmpty() and self._paste_language_candidate():
            if getattr(self,'_paste_lang_timer',None) is None:
                self._paste_lang_timer=QTimer(self); self._paste_lang_timer.setSingleShot(True); self._paste_lang_timer.setInterval(600)
                self._paste_lang_timer.timeout.connect(self._detect_paste_language)
            self._paste_lang_timer.start()
        elif self.preview.document().isEmpty():
            self._paste_lang_locked=False   # an emptied window: the next text is detected again
        if self._preview_edited():
            n=self._char_count(self.preview.toPlainText())
            base=f' (열린 파일 {self.source_path.name} 수정본)' if (self.input_mode=='single' and self.source_path and not self._paste_active) else ''
            self.file_label.setText(f'원문 창의 글 · {n:,}자(줄바꿈 제외){base} · [번역 시작 / 계속]을 누르면 이 내용을 번역합니다')
        self._update_ready_state()

    def _use_preview_as_source(self) -> bool:
        """Make the 원문 window's text the job source (temporary TXT), keeping terms/memory."""
        from datetime import datetime
        text=self.preview.toPlainText()
        folder=DATA_DIR/'paste'; folder.mkdir(parents=True,exist_ok=True)
        from_file=self.input_mode=='single' and self.source_path and not self._paste_active
        stem=(self.source_path.stem+'_수정') if from_file else '붙여넣기'
        if from_file and Path(self.source_path).parent!=folder:
            # An edit of an opened file is saved beside that file, like its own result (v2.6.1).
            self._paste_origin_dir=self.source_path.parent
        elif not self._paste_active:
            self._paste_origin_dir=None   # new pasted text (an edit of an edit keeps the folder)
        if not from_file:
            self._origin_kind=''   # new text, not an edit of an opened PDF/EPUB
        path=folder/f'{stem}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.txt'
        raw=text.encode('utf-8')
        try: path.write_bytes(raw)
        except Exception as e:
            QMessageBox.critical(self,'임시 파일 저장 실패',str(e)); return False
        self._save_workspace()
        self.input_mode='single'; self.batch_root=None; self.batch_files=[]; self.batch_index=-1; self.batch_results={}; self.batch_selection=None
        self.batch_relation.setEnabled(False); self.include_sub.setEnabled(False); self._update_batch_memory_mode()
        self.source_path=path; self.source_bytes=raw; self.source_text=text; self._paste_active=True
        self._terms_declined_saved=False; self._speech_done_saved=False   # a new text: nothing settled for it yet
        self._preview_baseline=self.preview.toPlainText(); self._source_draft=self._preview_baseline
        self._batch_view=None; self._update_preview_hint()
        self._rechunk(); self._refresh_job_table(); self._update_output_label()
        self.file_label.setText(f'원문 창의 글 · {self._char_count(text):,}자(줄바꿈 제외) · 임시 원문 {path.name} (이미 번역한 부분은 번역 기억으로 재사용)')
        if not self.paragraphs:
            QMessageBox.information(self,'번역할 내용 없음','원문 창에서 번역할 문장을 찾지 못했습니다.'); return False
        return True

    def _set_result(self, text: str):
        self._result_text=text or ''; self._live_view=False
        has=bool(self._result_text.strip())
        self._update_result_buttons()
        if self._view_file is not None: return
        if not has and self._preview_mode=='result':
            self._show_preview('source')
        elif has and self._preview_mode=='result':
            self._refresh_result_view()

    def _refresh_result_view(self):
        """v2.7.9.8: the result view already open shows the new result text (the saved file with
        its [간략 요약], in place of the live text and its "번역 중" line). The place read stays."""
        if self.preview.toPlainText()==self._result_text:
            return
        sb=self.preview.verticalScrollBar(); pos=sb.value(); end=pos>=sb.maximum()-4
        self._preview_loading=True
        try:
            self.preview.setPlainText(self._result_text)
        finally:
            self._preview_loading=False
        sb.setValue(sb.maximum() if end else min(pos,sb.maximum()))

    def _show_preview(self, mode: str):
        if mode=='result' and not self._shown_text('result').strip():
            mode='source'
        if mode!=self._preview_mode:
            if mode=='result' and self.input_mode!='folder':
                self._source_draft=self.preview.toPlainText()   # keep unsaved edits/pastes (folder: read-only, set per file)
            self._preview_mode=mode; self._render_preview()
        self.view_source_btn.setChecked(mode=='source'); self.view_result_btn.setChecked(mode=='result'); self._update_preview_hint()

    def _copy_result(self):
        text=self._view_file['result'] if self._view_file else self._result_text
        if text.strip():
            from PySide6.QtWidgets import QApplication
            QApplication.clipboard().setText(text); self.status.setText('번역 결과를 클립보드에 복사했습니다.')

    TXT_FILTER='Text (*.txt)'
    PDF_FILTER='PDF · 읽기용 (*.pdf)'
    EPUB_FILTER='EPUB · 읽기용 (*.epub)'

    def _save_result(self):
        text=self._view_file['result'] if self._view_file else self._result_text
        src=self._view_file['path'] if self._view_file else self.source_path
        if not text.strip(): return
        # A book opened from a PDF/EPUB can also be saved in that format; TXT stays the default.
        # The 원문 window's edit of an opened PDF/EPUB is still that book (its origin format is kept).
        kind=(document_kind(src) or (getattr(self,'_origin_kind','') if self._paste_active else '')) if src else ''
        stem=(output_stem(src) if document_kind(src) else src.stem) if src else '번역결과'
        name=stem+'.ko.txt'
        saved=getattr(self,'last_result_path',None)
        if self.input_mode=='single' and saved and Path(saved).is_file():
            match=result_name(saved)
            if match and match['number'] and translation_state(saved) in ('','.partial'):
                name=match['family']+'.txt'
        base=(self._output_dir_for(src) if src else None) or self.custom_output_dir
        extra={'PDF':self.PDF_FILTER,'EPUB':self.EPUB_FILTER}.get(kind,'')
        filters=f'{self.TXT_FILTER};;{extra}' if extra else self.TXT_FILTER
        fn,chosen=QFileDialog.getSaveFileName(self,'번역 결과 저장',str(Path(base)/name) if base else name,filters,self.TXT_FILTER)
        if not fn: return
        out=Path(fn)
        ext='.'+kind.lower() if kind else ''
        as_doc=bool(extra) and (chosen==extra or out.suffix.lower()==ext)
        try:
            if as_doc:
                if out.suffix.lower()!=ext:
                    match=result_name(out)
                    out=out.with_name(match['family']+ext if match and translation_state(out)=='' else out.stem+'.ko'+ext)
                self._save_result_document(out,stem,kind,text)
            else:
                atomic_write_text(out,text); self.status.setText(f'저장했습니다: {out}')
        except Exception as e: QMessageBox.critical(self,'저장 실패',str(e))

    def _save_result_document(self, out: Path, title: str, kind: str, text: str):
        """The translation as a reading PDF/EPUB (Korean font, paragraph spacing, chapter titles; page numbers in the PDF)."""
        from PySide6.QtWidgets import QApplication
        self.status.setText(f'{kind} 만드는 중 · {out.name}')
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            QApplication.processEvents()
            if kind=='PDF':
                from ..pdf_export import write_reading_pdf
                n=write_reading_pdf(out,text,title); note=f'{n:,}쪽'
            else:
                from ..epub_export import write_reading_epub
                n=write_reading_epub(out,text,title); note=f'{n:,}개 장'
        finally:
            QApplication.restoreOverrideCursor()
        self.status.setText(f'{kind}로 저장했습니다 ({note}): {out}')

    def _export_terms(self):
        base=self.custom_output_dir or (self.source_path.parent if self.source_path and not getattr(self,'_paste_active',False) else None)
        fn,_=QFileDialog.getSaveFileName(self,'확정 용어 TSV 내보내기',str(Path(base)/'terms.tsv') if base else 'terms.tsv','TSV (*.tsv);;Text (*.txt)')
        if not fn:return
        try:
            rows=[f'{a}\t{b}' for a,b in self._terms().items()]; atomic_write_text(Path(fn),'\n'.join(rows)+'\n',encoding='utf-8-sig',newline='\n'); self.status.setText(f'용어집 저장: {fn}')
        except Exception as e: QMessageBox.critical(self,'용어 내보내기 실패',str(e))

    # ------------------------------------------------------------ 야문 클린리더 (문단 정리기)
    CLEANREADER_EXE='YamoonCleanReader.exe'
    TOOLS_FILE='external_tools.json'

    def _tools_cfg(self) -> dict:
        try: return dict(load_json(DATA_DIR/self.TOOLS_FILE))
        except Exception: return {}

    def _find_cleanreader(self) -> Path | None:
        saved=str(self._tools_cfg().get('cleanreader') or '').strip()
        if saved and Path(saved).is_file(): return Path(saved)
        base=Path(sys.executable).resolve().parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parents[2]
        cands=[base/self.CLEANREADER_EXE, base/'YamoonCleanReader'/self.CLEANREADER_EXE]
        try: cands+=sorted(base.parent.glob('*/'+self.CLEANREADER_EXE))+sorted(base.parent.glob('*/*/'+self.CLEANREADER_EXE))
        except Exception: pass
        return next((c for c in cands if c.is_file()), None)

    def _pick_cleanreader(self) -> Path | None:
        fn,_=QFileDialog.getOpenFileName(self,'야문 클린리더 실행 파일 선택 (YamoonCleanReader.exe)','','YamoonCleanReader (YamoonCleanReader.exe);;실행 파일 (*.exe)')
        if not fn: return None
        cfg=self._tools_cfg(); cfg['cleanreader']=fn
        try: (DATA_DIR).mkdir(parents=True,exist_ok=True); save_json(DATA_DIR/self.TOOLS_FILE,cfg)
        except Exception: pass
        return Path(fn)

    def _cleanreader_targets(self) -> list[Path]:
        if self.input_mode=='folder':
            files=[Path(v[1]) for v in self.batch_results.values() if v and v[1]]
        else:
            files=[self.last_result_path] if self.last_result_path else []
        out=[]
        for f in files:
            try:
                if f and f.suffix.lower()=='.txt' and f.name!='번역_요약.txt' and translation_state(f) != '.failed' and f.is_file() and f not in out:
                    out.append(f)
            except Exception: pass
        return out

    def _open_in_cleanreader(self):
        found=[]
        n=self.launch_cleanreader(lambda: found.extend(self._cleanreader_targets()) or found)
        if n:
            more=f' (명령줄 길이 제한으로 {len(found):,}개 중 {n:,}개)' if n<len(found) else ''
            self.status.setText(f'클린리더로 열기 · 결과 파일 {n:,}개{more}')

    def launch_cleanreader(self, files, parent=None) -> int:
        """Open TXT files (a list, or a callable giving one) in 야문 클린리더. Its location is
        asked once and remembered; Shift+click picks it again. Returns how many files were
        passed, 0 when nothing was opened."""
        from PySide6.QtWidgets import QApplication
        parent=parent or self
        exe=None if (QApplication.keyboardModifiers() & Qt.ShiftModifier) else self._find_cleanreader()
        if exe is None:
            exe=self._pick_cleanreader()
            if exe is None: return 0
        files=[Path(f) for f in (files() if callable(files) else files) if f]
        if not files:
            QMessageBox.information(parent,'클린리더','열 번역 결과 파일이 없습니다. 번역이 끝난 뒤 다시 눌러 주세요.'); return 0
        # Windows command lines are limited (~32K characters): pass as many files as fit.
        args=[]; room=30000-len(str(exe))
        for f in files:
            room-=len(str(f))+3
            if room<0: break
            args.append(str(f))
        try:
            flags=(getattr(subprocess,'DETACHED_PROCESS',0)|getattr(subprocess,'CREATE_NEW_PROCESS_GROUP',0)) if os.name=='nt' else 0
            subprocess.Popen([str(exe)]+args,close_fds=True,creationflags=flags)
        except Exception as e:
            QMessageBox.warning(parent,'클린리더 실행 실패',f'{exe}\n{type(e).__name__}: {e}\n\nShift를 누른 채 버튼을 눌러 위치를 다시 지정할 수 있습니다.'); return 0
        return len(args)

    def _open_result_folder(self):
        p=self.last_result_path
        if not p:return
        folder=p if p.is_dir() else p.parent
        try:
            if os.name=='nt': os.startfile(str(folder))
            elif sys.platform=='darwin': subprocess.Popen(['open',str(folder)])
            else: subprocess.Popen(['xdg-open',str(folder)])
        except Exception as e: QMessageBox.warning(self,'폴더 열기 실패',str(e))

    def _mode_changed(self):
        if self.input_mode=='single' and self.source_text:self._rechunk()

    def _mode_chunk_settings(self):
        base=self.pm.active.chunk; mode=self.mode.currentData() or 'balanced'
        factor={'quality':0.75,'balanced':1.0,'speed':1.25}.get(mode,1.0)
        try:
            cfg=load_json(CONFIG_DIR/'app.json'); factor=float(((cfg.get('modes') or {}).get(mode) or {}).get('chunk_factor',factor))
        except Exception:
            pass
        factor=max(0.25,min(3.0,factor))
        target=max(300,int(base.get('target_tokens',1200)*factor)); minimum=max(100,int(base.get('min_tokens',250)*factor)); maximum=max(target,int(base.get('max_tokens',2200)*factor))
        target_chars=max(250,int(base.get('target_chars',800)*factor)); min_chars=max(100,int(base.get('min_chars',280)*factor)); max_chars=max(target_chars,int(base.get('max_chars',1150)*factor))
        return target,minimum,maximum,target_chars,min_chars,max_chars

    def _selected_model_id(self)->str:
        idx=self.model.currentIndex(); typed=self.model.currentText().strip()
        if idx>=0 and typed==self.model.itemText(idx):return str(self.model.itemData(idx) or typed).strip()
        return typed.removeprefix('models/')

    # A book this long shows "문단 나누는 중" and the wait cursor while it is split (v2.6.3).
    SPLIT_NOTICE_CHARS = 500_000

    def _split_source(self):
        """The paragraphs of the open source. Splitting a long book takes seconds; a setting
        that does not change the text or its language (번역 방식, 고급 설정) reuses the last
        split (v2.6.3). Strings never change in place, so the same text object with the same
        language is the same split; a new copy of the list is handed out each time."""
        text=self.source_text; lang=self.pm.active.source_language
        cached=getattr(self,'_split_cache',None)
        if cached is not None and cached[0] is text and cached[1]==lang:
            return list(cached[2])
        big=len(text or '')>=self.SPLIT_NOTICE_CHARS
        if big:
            from PySide6.QtWidgets import QApplication
            # Shown at once without handling any other event, so nothing can start meanwhile.
            QApplication.setOverrideCursor(Qt.WaitCursor)
            old=self.status.text(); self.status.setText(f'문단 나누는 중… ({len(text):,}자)'); self.status.repaint()
        try:
            paras=mark_translatable(split_paragraphs(text),lang)
        finally:
            if big:
                QApplication.restoreOverrideCursor()
                if self.status.text().startswith('문단 나누는 중'): self.status.setText(old)
        self._split_cache=(text,lang,tuple(paras))
        return list(paras)

    def _rechunk(self):
        paras=self._split_source(); self.paragraphs=paras
        target,minimum,maximum,target_chars,min_chars,max_chars=self._mode_chunk_settings()
        self.chunks=make_chunks(paras,self.pm.active.source_language,target,minimum,maximum,target_chars,min_chars,max_chars)
        passed=sum(1 for p in paras if not p.translatable); protected=count_protectable_literals(self.source_text)
        self.status.setText(f'{len(paras):,} 문단 · 번역 {sum(1 for p in paras if p.translatable):,} · 한국어 통과 {passed:,} · {len(self.chunks):,} 청크 · 기준 약 {target_chars:,}자 · 보호 리터럴 {protected:,}')
        self.progress.setRange(0,max(1,len(self.chunks))); self.progress.setValue(0)

    def _term_manual_edit(self,item):
        """Manual edits always supersede an automatic lock, including locked rows."""
        if getattr(self,'_term_internal_edit',False): return
        row=item.row()
        a=self.term_table.item(row,0); b=self.term_table.item(row,1)
        src=a.text().strip() if a else ''
        dst=b.text().strip() if b else ''
        if src and dst:
            self._term_locks[src]=dst
        current=self._terms()
        self._term_locks={k:v for k,v in self._term_locks.items() if current.get(k)==v}
        self._save_workspace()

    # ------------------------------------------------------------ 한글 이름 겹침 · 말투표 이름 맞추기
    def _schedule_term_seen(self):
        if self._term_seen_due: return
        self._term_seen_due=True
        QTimer.singleShot(0,self._remember_terms)

    def _remember_terms(self):
        self._term_seen_due=False
        try: self._term_seen=self._terms()
        except Exception: pass

    def _term_user_committed(self):
        """A glossary cell the user just edited: a renamed Korean name is renamed in the
        speech table too; a name now shared out to two people asks to rebuild the table."""
        before=dict(getattr(self,'_term_seen',{}) or {}); after=self._terms()
        if before==after: return
        renamed,ambiguous=self._sync_speech_names(before,after)
        if renamed:
            self.status.setText('인물 말투표 이름도 함께 바꿈: '+', '.join(f'{a} → {b}' for a,b in renamed[:4]))
        if ambiguous and not (self.worker and self.worker.isRunning()) and not self._extracting():
            old=ambiguous[0]
            people=' · '.join(f'{s}({after[s]})' for s in after if before.get(s)==old)
            if QMessageBox.question(self,'인물 말투표 다시 만들기',
                    f"인물 말투표에 '{old}'(이)가 들어 있는데, 이 이름이 이제 {people}(으)로 나뉘었습니다.\n\n"
                    f"말투표의 '{old}'가 누구인지 알 수 없어 다시 분석해야 합니다. 지금 말투표를 새로 만들까요?")==QMessageBox.Yes:
                QTimer.singleShot(0,self._rebuild_speech_now)

    def _sync_speech_names(self, before: dict, after: dict):
        """Carry Korean-name changes of the glossary into the speech table rows.
        Returns (renamed [(old,new)], ambiguous [old names the table holds but that still
        belong to another glossary entry, e.g. 스잔 split into 스잔 and 스잔느])."""
        if not hasattr(self,'speech_table'): return [],[]
        moves={}
        for src,old in (before or {}).items():
            new=(after or {}).get(src)
            if new and old and new!=old:
                moves.setdefault(old,set()).add(new)
        if not moves: return [],[]
        rows=self._speech_rows()
        held={r[k] for r in rows for k in ('speaker','listener')}
        still=set((after or {}).values())
        renames={}; ambiguous=[]
        for old,news in moves.items():
            if old not in held: continue
            if old in still or len(news)>1: ambiguous.append(old)
            else: renames[old]=next(iter(news))
        if renames:
            for r in rows:
                for k in ('speaker','listener'):
                    r[k]=renames.get(r[k],r[k])
            self._set_speech_rows(rows); self._save_workspace()
        return sorted(renames.items()),ambiguous

    def _apply_term_changes(self, changes: dict) -> None:
        """Set new Korean names chosen by the user (a manual edit: locked like one)."""
        self._term_internal_edit=True
        try:
            for r in range(self.term_table.rowCount()):
                it=self.term_table.item(r,0)
                src=it.text().strip() if it else ''
                if src in changes:
                    self.term_table.setItem(r,1,QTableWidgetItem(changes[src]))
                    self._term_locks[src]=changes[src]
        finally:
            self._term_internal_edit=False
        self._mark_suspicious_terms(); self._update_terms_tab_title()
        self._save_workspace()

    def _review_name_collisions(self, focus, auto: bool) -> tuple[str,bool]:
        """After an extraction: different originals with the same Korean name are shown to
        the user to fix or keep. Returns (log note, rebuild the speech table)."""
        from ..term_extraction import korean_collisions
        terms=self._terms()
        groups=korean_collisions(terms,focus)
        if not groups: return '',False
        if getattr(self,'_batch_analysis',None) is not None:
            # Folder run: nobody may be there to answer. Kept as they are and written to the log.
            shown=', '.join(f"{'·'.join(s)} → {k}" for k,s in groups[:6])+(' …' if len(groups)>6 else '')
            where=('폴더의 확정 용어집' if self._batch_analysis.get('continuous') else '그 파일을 따로 열어 확정 용어집')
            self._name_suggestions={}
            return f'한글 이름 겹침 {len(groups)}건 · 폴더 번역이라 묻지 않고 그대로 둠: {shown} (확인 필요 · {where}에서 고칠 수 있음)',False
        text=self.source_text or self._speech_source() or ''
        counts={s:text.count(s) for _,srcs in groups for s in srcs} if text else {}
        held={r[k] for r in self._speech_rows() for k in ('speaker','listener')} if hasattr(self,'speech_table') else set()
        from .name_collision_dialog import NameCollisionDialog
        wanted={x for _,srcs in groups for x in srcs}
        suggest={k:v for k,v in (getattr(self,'_name_suggestions',{}) or {}).items() if k in wanted}
        # 權家 권가 vs 權嘉 권가: a surname + family/title word is offered in its Korean form
        # (권씨 집안, 한 대표, 소 아가씨 …), v2.7.4.
        try:
            from ..term_extraction import collision_suggestions
            for k,v in collision_suggestions(groups,counts).items():
                suggest.setdefault(k,v)
        except Exception:
            pass
        self._name_suggestions={}
        dlg=NameCollisionDialog(groups,counts,held,timeout=180 if auto else 0,parent=self,**({'suggestions':suggest} if suggest else {}))
        self.tabs.setCurrentWidget(self.terms_tab)
        shown=', '.join(f"{'·'.join(s)} → {k}" for k,s in groups[:6])+(' …' if len(groups)>6 else '')
        if dlg.exec()!=QDialog.DialogCode.Accepted or not dlg.changes:
            why='3분 동안 선택이 없어' if getattr(dlg,'timed_out',False) else '선택에 따라'
            return f'한글 이름 겹침 {len(groups)}건 · {why} 그대로 둠: {shown} (확정 용어집 탭에서 고칠 수 있음)',False
        before=dict(terms)
        self._apply_term_changes(dlg.changes)
        after=self._terms()
        renamed,ambiguous=self._sync_speech_names(before,after)
        note=('한글 이름 겹침 고침: '+', '.join(f'{s} {before[s]} → {n}' for s,n in dlg.changes.items())
              +(' · 인물 말투표 이름도 함께 바꿈: '+', '.join(f'{a} → {b}' for a,b in renamed) if renamed else ''))
        rebuild=bool(ambiguous) and dlg.rebuild_offered and dlg.rebuild.isChecked()
        if ambiguous and not rebuild:
            note+=f" · 인물 말투표의 '{ambiguous[0]}'는 그대로 둠 (인물 말투 탭의 [말투표 자동 생성]으로 새로 만들 수 있음)"
        return note,rebuild

    def _rebuild_speech_now(self):
        """Rebuild the speech table after names were split (the user already agreed)."""
        if self._extracting() or (self.worker and self.worker.isRunning()): return
        if self._speech_people()<2 or not self._speech_source().strip():
            QMessageBox.information(self,'인물 말투표','말투표를 만들 인물 이름이나 원문이 없습니다. 원문과 확정 용어집을 확인해 주세요.'); return
        if not self._begin_speech_extraction(auto=False) and self._speech_fail:
            self.on_worker_issue(self._speech_fail)
            QMessageBox.warning(self,'말투표 자동 생성',self._speech_fail)

    def _sort_term_rows(self,col):
        # Sorting is presentation-only. A running translation locks cell editing,
        # not the user's ability to inspect the glossary in Korean order.
        if col!=1 or not self.term_table.isEnabled(): return
        # A conflicting duplicate source uses the last row in _terms(); sorting
        # must never silently select a different translation for that source.
        if self._term_conflicts():
            self.status.setText('확정 용어집 · 서로 다른 중복 용어를 정리한 뒤 정렬하세요')
            return
        table=self.term_table; before=table.capture()
        same=getattr(self,'_term_sort',None)
        desc=bool(same and same[0]==col and not same[1])
        order=Qt.DescendingOrder if desc else Qt.AscendingOrder
        blocked=table.blockSignals(True); updates=table.updatesEnabled()
        table.setUpdatesEnabled(False)
        try:
            table.sortItems(col,order)
            self._term_seen=self._terms()
            # Background/tooltip changes are not user edits. In particular,
            # sorting must not turn automatically extracted terms into manual locks.
            self._mark_suspicious_terms()
        finally:
            table.setUpdatesEnabled(updates); table.blockSignals(blocked)
        self._term_sort=(col,desc)
        th=table.horizontalHeader(); th.setSortIndicatorShown(True); th.setSortIndicator(col,order)
        if table.history_editable():
            self._save_workspace()
        table.record(before)

    def _add_term_row(self):
        if not self.term_table.history_editable(): return
        before=self.term_table.capture()
        r=self.term_table.rowCount(); self.term_table.insertRow(r); self.term_table.setItem(r,0,QTableWidgetItem('')); self.term_table.setItem(r,1,QTableWidgetItem('')); self.term_table.setCurrentCell(r,0); self.term_table.editItem(self.term_table.item(r,0))
        self.term_table.record(before)
    def _delete_term_rows(self):
        if not self.term_table.history_editable(): return
        selected={i.row() for i in self.term_table.selectedIndexes()}
        if not selected: return
        before=self.term_table.capture()
        for r in sorted(selected,reverse=True):
            source=self.term_table.item(r,0)
            if source:self._term_locks.pop(source.text().strip(),None)
            self.term_table.removeRow(r)
        self._update_terms_tab_title(); self._save_workspace(); self.term_table.record(before)
    def _suspicious_terms(self) -> list[tuple[int,str,str]]:
        from ..term_extraction import review_reason
        bad=[]
        names={(self.term_table.item(r,0).text().strip() if self.term_table.item(r,0) else '') for r in range(self.term_table.rowCount())}
        self._review_reasons={}
        for r in range(self.term_table.rowCount()):
            a=self.term_table.item(r,0); b=self.term_table.item(r,1)
            src=(a.text().strip() if a else ''); ko=(b.text().strip() if b else '')
            reason=review_reason(src,ko,names)
            if reason:
                bad.append((r,src,ko)); self._review_reasons[r]=(src,reason)
        return bad

    def _ordinary_looking_rows(self) -> set[int]:
        try:
            if self.pm.active.source_language!='zh': return set()
            from ..term_checks import looks_ordinary
            srcs=[(r,self.term_table.item(r,0).text().strip()) for r in range(self.term_table.rowCount()) if self.term_table.item(r,0)]
            names={x for _,x in srcs}
            locks=getattr(self,'_term_locks',{}) or {}
            return {r for r,x in srcs if x and x not in locks and looks_ordinary(x,names)}
        except Exception:
            return set()

    def _drop_unlocked_suspicious(self) -> list[tuple[str,str]]:
        """Remove light-red rows the user did not put in (no lock: not typed, imported or
        chosen in a review window). Returns the removed (source, Korean) pairs."""
        locks=getattr(self,'_term_locks',{}) or {}
        rows=[(r,src,ko) for r,src,ko in self._suspicious_terms() if locks.get(src)!=ko]
        # English words this book writes in lower case more often (People, Imagine, Luckily),
        # found while the extraction was being prepared.
        ordinary=set(getattr(self,'_term_ordinary',()) or ())
        if ordinary:
            seen={r for r,_,_ in rows}
            for r in range(self.term_table.rowCount()):
                a=self.term_table.item(r,0); b=self.term_table.item(r,1)
                src=a.text().strip() if a else ''; ko=b.text().strip() if b else ''
                if r not in seen and src in ordinary and locks.get(src)!=ko:
                    rows.append((r,src,ko))
        self._term_ordinary=set()
        if not rows: return []
        self._term_internal_edit=True
        try:
            for r,_,_ in sorted(rows,reverse=True):
                self.term_table.removeRow(r)
        finally:
            self._term_internal_edit=False
        self._save_workspace()
        return [(src,ko) for _,src,ko in rows]

    def _update_terms_tab_title(self):
        try:
            self._set_terms_tab_title()
        except RuntimeError:
            pass   # the window is being destroyed

    def _set_terms_tab_title(self):
        if not hasattr(self,'terms_tab'): return
        n=sum(1 for r in range(self.term_table.rowCount()) if self.term_table.item(r,0) and self.term_table.item(r,0).text().strip())
        n=n or self.term_table.rowCount()
        self.tabs.setTabText(self.tabs.indexOf(self.terms_tab), f'확정 용어집 ({n})' if n else '확정 용어집')

    def _mark_suspicious_terms(self):
        """Light-red rows: a Korean rendering with Chinese/kana left in it (郝장화) or equal to the source."""
        if getattr(self,'_marking_terms',False): return
        from PySide6.QtGui import QBrush, QColor
        self._marking_terms=True
        try:
            bad={r for r,_,_ in self._suspicious_terms()}
            # A Traditional entry that is also an ordinary word (關係, 影子-like names) is only
            # coloured for the user to look at. It is not in _suspicious_terms: those rows are
            # removed automatically before a translation.
            look=self._ordinary_looking_rows()-bad
            for r in look: self._review_reasons[r]=(self.term_table.item(r,0).text().strip(),'doubtful')
            bad|=look
            for r in range(self.term_table.rowCount()):
                for c in (0,1):
                    it=self.term_table.item(r,c)
                    if not it: continue
                    if r in bad:
                        from ..term_extraction import review_tip
                        src_text,reason=self._review_reasons.get(r,('', 'rendering'))
                        it.setBackground(QBrush(QColor(theme.colour('flag'))))
                        it.setToolTip(review_tip(src_text,reason))
                    elif it.toolTip():
                        it.setBackground(QBrush()); it.setToolTip('')
        finally:
            self._marking_terms=False

    def _term_source_taken(self, row: int, typed: str) -> bool:
        """A hand-typed source already in another 확정 용어집 row: show that row and offer to
        fix it there (True = the typed text is not committed). A source that only the 공용
        용어집 has is committed with a short note (v2.7.9.6)."""
        hit=None
        for r in range(self.term_table.rowCount()):
            if r==row: continue
            a=self.term_table.item(r,0)
            if a and a.text().strip()==typed: hit=r; break
        if hit is None:
            try:
                from .. import common_terms
                known=common_terms.load(self.pm.active.source_language, DATA_DIR).get(typed)
                if known: self.status.setText(f'공용 용어집에도 있는 원문입니다: {typed} → {known} (이 책에서는 확정 용어집의 표기를 씁니다)')
            except Exception:
                pass
            return False
        b=self.term_table.item(hit,1); dst=b.text().strip() if b else ''
        box=QMessageBox(QMessageBox.Information,'이미 있는 원문',
                        f"'{typed}'은(는) 확정 용어집 {hit+1}번째 줄에 이미 있습니다.\n\n"
                        f"   {typed} → {dst or '(한국어 비어 있음)'}\n\n"
                        '같은 원문이 두 줄이면 번역 시작이 막히므로, 이 줄에는 넣지 않았습니다.\n'
                        '기존 줄의 한국어를 고칠까요?',parent=self)
        fix=box.addButton('기존 줄 고치기',QMessageBox.AcceptRole); box.addButton('취소',QMessageBox.RejectRole)
        box.setDefaultButton(fix)
        self._term_dup_box=box
        box.exec()
        if box.clickedButton() is fix:
            def go():
                t=self.term_table; item=t.item(hit,1)
                if item is None: return
                t.clearSelection(); t.scrollToItem(item); t.setCurrentItem(item); t.editItem(item)
            QTimer.singleShot(0,go)
        return True

    def _terms(self):
        out={}
        for r in range(self.term_table.rowCount()):
            a=self.term_table.item(r,0); b=self.term_table.item(r,1)
            if a and b and a.text().strip() and b.text().strip():out[a.text().strip()]=b.text().strip()
        return out

    def _term_conflicts(self) -> list[tuple[str,str,str]]:
        seen={}; conflicts=[]
        for r in range(self.term_table.rowCount()):
            a=self.term_table.item(r,0); b=self.term_table.item(r,1)
            src=(a.text() if a else '').strip(); dst=(b.text() if b else '').strip()
            if not src or not dst: continue
            if src in seen and seen[src] != dst:
                conflicts.append((src,seen[src],dst))
            else:
                seen[src]=dst
        return conflicts

    def _enabled_keys(self):
        raw=(self.secrets.get('gemini') or {}).get('keys',[]); return [r for r in normalize_key_records(raw,'GEM') if r.enabled]

    def _enabled_openai_keys(self):
        raw=(self.secrets.get('openai') or {}).get('keys',[]); return [r for r in normalize_key_records(raw,'OAI') if r.enabled]

    def _engine_checked(self, name: str) -> bool:
        """Whether the engine is checked in API 설정's engine list - the one place that says
        an engine is in use (older saved settings without that list fall back to their own flag)."""
        return name in self._engine_order()

    def _openai_fallback_enabled(self):
        row=self.secrets.get('openai') or {}
        return self._engine_checked('openai') and bool(str(row.get('model') or '').strip()) and bool(self._enabled_openai_keys())

    def _engine_order(self) -> list[str]:
        """Checked engines in the user's order (first = main translator)."""
        rows=initial_engine_order(self.secrets.get('engines'),self.secrets.get('openai'),self.secrets.get('local'),(self.secrets.get('gemini') or {}).get('keys',[]))
        return [name for name,on in rows if on]

    def _engine_ready(self, name: str) -> bool:
        if name=='gemini': return bool(self._enabled_keys()) and bool(self._selected_model_id())
        if name=='openai': return self._openai_fallback_enabled()
        if name=='local': return self._local_enabled()
        return False

    def _ready_engines(self) -> list[str]:
        return [n for n in self._engine_order() if self._engine_ready(n)]

    def _local_enabled(self):
        row=self.secrets.get('local') or {}
        return self._engine_checked('local') and bool(str(row.get('model') or '').strip()) and bool(str(row.get('endpoint') or '').strip())

    def _local_worker_settings(self):
        row=dict(self.secrets.get('local') or {})
        row['enabled']=self._local_enabled()
        return row

    def _openai_worker_settings(self):
        row=dict(self.secrets.get('openai') or {})
        row['enabled']=self._openai_fallback_enabled()
        row['keys']=[r.to_dict() for r in self._enabled_openai_keys()]
        try:
            pcfg=load_json(CONFIG_DIR/'providers.json')
            orow=next((x for x in pcfg.get('providers',[]) if x.get('id')=='openai'),{})
            row['endpoint']=str(orow.get('endpoint') or 'https://api.openai.com/v1/responses')
        except Exception:
            row['endpoint']='https://api.openai.com/v1/responses'
        return row

    def _update_ready_state(self):
        self._update_folder_opts_visibility()
        if hasattr(self,'model_caption'): self._sync_model_row()
        has_input=(self.input_mode=='single' and bool(self.source_path) and bool(self.paragraphs)) or (self.input_mode=='folder' and bool(self.batch_files)) or self._preview_edited()
        running=bool(self.worker and self.worker.isRunning()); has_keys=bool(self._enabled_keys()); openai_ready=self._openai_fallback_enabled(); has_model=bool(self._selected_model_id())
        ready_engines=self._ready_engines(); has_provider=bool(ready_engines)
        if hasattr(self, 'first_use_panel'):
            self.first_use_panel.setVisible(not has_provider)
        extracting=self._extracting()
        # A folder file's glossary / speech table is being made: the run is on ([번역 중지]).
        batch_busy=getattr(self,'_batch_analysis',None) is not None
        # The separate Korean TXT picker is available even without a translation source.
        self.refinement_run_btn.setEnabled(not running and not extracting and not batch_busy)
        self._refresh_auto_refine_box()
        self.start.setEnabled(batch_busy or ((running or (has_input and has_provider)) and not extracting) or self._speech_skippable())
        self.restart_btn.setEnabled((not running) and has_input and not extracting and not batch_busy)
        checks=[]
        checks.append(('✓' if has_input else '○')+' 원문')
        checks.append(('✓' if has_keys else '○')+f' Gemini 키 {len(self._enabled_keys())}개')
        checks.append(('✓ OpenAI fallback' if openai_ready else '○ OpenAI fallback 꺼짐'))
        checks.append(('✓ 로컬 LLM '+str((self.secrets.get('local') or {}).get('model') or '')) if self._local_enabled() else '○ 로컬 LLM 꺼짐')
        if has_keys:
            checks.append(('✓' if has_model else '○')+' Gemini 모델')
        elif openai_ready:
            checks.append('✓ OpenAI 모델 '+str((self.secrets.get('openai') or {}).get('model') or ''))
        else:
            checks.append('○ 모델')
        checks.append('✓ '+self.pm.active.display_name); checks.append('✓ '+CONTENT_LABELS[self.content_kind])
        checks.append('✓ 인코딩 '+self.encoding.currentText())
        checks.append('✓ '+self.mode.currentText())
        checks.append(f'✓ 자동 언어팩 {len(getattr(self.pm.active,"lexical_guidance",{}) or {}):,}개')
        checks.append('✓ 한국어 자동 통과')
        if self.input_mode=='folder':
            checks.append('✓ '+self.batch_relation.currentText())
        engines_txt=' → '.join(ENGINE_LABELS[n]+('' if n in ready_engines else '(미준비)') for n in self._engine_order()) or '없음'
        checks.insert(1,'번역 엔진: '+engines_txt)
        self.ready_label.setTip('<b>준비 상태</b><br>'+'<br>'.join(html.escape(x) for x in checks)); gem_txt=f' · Gemini 키 {len(self._enabled_keys())}개' if 'gemini' in self._engine_order() else ''
        self.ready_label.setText(f'원문 {"선택됨" if has_input else "미선택"} · 엔진 {engines_txt}{gem_txt} · {self.pm.active.display_name} · {self.mode.currentText()}')
        if extracting:
            self._refresh_analysis_status()   # the analysis' own progress line, never "준비됨"
        elif not running and has_input and not has_provider:
            self.status.setText('사용 가능한 번역 엔진이 없습니다 · API 설정에서 엔진 순서와 키·모델을 확인하세요.')
        elif not running and has_input and ready_engines and ready_engines[0]!='gemini':
            out=self._default_output_dir()
            self.status.setText(f'준비됨 · 주 번역 엔진 {ENGINE_LABELS[ready_engines[0]]} · 결과: {out}')
        elif not running and self.input_mode=='folder':
            out=self._default_output_dir()
            self.status.setText(f'준비됨 · {self._count_kinds(self.batch_files)}를 한 파일씩 순차 번역 · 결과: {out}')
        elif not running and self.input_mode=='single' and has_input and has_keys:
            out=self._default_output_dir()
            self.status.setText(f'준비됨 · {len(self.chunks):,} 청크 · 결과: {out}')

    # ------------------------------------------------------------ main-engine model box
    def _alt_model_id(self) -> str:
        idx=self.alt_model.currentIndex(); typed=self.alt_model.currentText().strip()
        if idx>=0 and typed==self.alt_model.itemText(idx): return str(self.alt_model.itemData(idx) or typed).strip()
        return typed

    def _engine_model_choices(self, engine: str, current: str) -> list[tuple[str,str,str]]:
        out=[]
        if engine=='openai':
            try:
                for m in load_json(CONFIG_DIR/'models.json').get('models',[]):
                    if m.get('provider')=='openai' and m.get('enabled',True):
                        out.append((m.get('display_name') or m['id'],m['id'],str(m.get('note') or '')))
            except Exception: pass
        elif engine=='local':
            endpoint=str((self.secrets.get('local') or {}).get('endpoint') or '')
            out=[(n,n,'') for n in self._local_model_names.get(endpoint,[])]
        if current and current not in [i for _,i,_ in out]: out.insert(0,(current,current,''))
        return out

    def _fetch_local_models(self):
        """Installed local models for the main-window list, fetched once per server address in the background."""
        endpoint=str((self.secrets.get('local') or {}).get('endpoint') or '')
        if not endpoint or endpoint in self._local_model_names or self._local_models_thread is not None: return
        self._local_model_names[endpoint]=[]          # one attempt per address per session
        t=LocalModelsThread(endpoint,self); self._local_models_thread=t
        def done(names,_err,ep=endpoint):
            if names: self._local_model_names[ep]=[str(n) for n in names]
            self._alt_engine=''                        # rebuild the list on the next refresh
            if hasattr(self,'model_caption'): self._sync_model_row()
        def finished():
            self._local_models_thread=None; t.deleteLater()
        t.done.connect(done); t.finished.connect(finished); t.start()

    def _sync_model_row(self):
        """Caption and model box show the model of the main (first checked) engine."""
        order=self._engine_order(); main=order[0] if order else ''
        gem_model=self.model.currentText().strip() or self._selected_model_id()
        if main in ('','gemini'):
            self._alt_engine=''; self.alt_model.hide(); self.model.show()
            self.model_caption.setText('Gemini 모델' if main else 'Gemini 모델 (사용 안 함)')
            theme.style(self.model_caption,theme.CAPTION if main else 'color:{edge};font-weight:600;')
            self.model_caption.setToolTip('맨 위(주) 번역 엔진의 모델입니다. 엔진 순서는 API 설정에서 바꿉니다.')
            return
        self.model.hide(); self.alt_model.show()
        current=str((self.secrets.get(main) or {}).get('model') or '').strip()
        if main=='openai' and not current:
            try:
                orow=next((x for x in load_json(CONFIG_DIR/'providers.json').get('providers',[]) if x.get('id')=='openai'),{})
                current=str(orow.get('default_model') or '')
            except Exception: current=''
        stale=self._alt_engine!=main or self._alt_model_id()!=current
        if stale and not (self._alt_engine==main and self.alt_model.hasFocus()):
            self.alt_model.blockSignals(True)
            self.alt_model.clear()
            for label,mid,note in self._engine_model_choices(main,current):
                self.alt_model.addItem(label,mid)
                if note: self.alt_model.setItemData(self.alt_model.count()-1,note,Qt.ToolTipRole)
            idx=self.alt_model.findData(current) if current else -1
            if idx>=0: self.alt_model.setCurrentIndex(idx)
            else: self.alt_model.setEditText(current)
            self.alt_model.blockSignals(False)
            self._alt_engine=main
        if main=='local':
            self._fetch_local_models()
            self.alt_model.lineEdit().setPlaceholderText('모델 이름 (목록은 API 설정 → 로컬 LLM에서 불러오기)')
            self.alt_model.setToolTip('로컬 LLM 모델 이름입니다. 설치된 모델 목록은 API 설정 → 로컬 LLM 탭의 "목록 불러오기"로 볼 수 있습니다.')
        else:
            self.alt_model.lineEdit().setPlaceholderText('모델 ID')
            self.alt_model.setToolTip('')
        self.model_caption.setText(f'{ENGINE_LABELS[main]} 모델'); theme.style(self.model_caption,theme.CAPTION)
        tip=f'맨 위(주) 번역 엔진인 {ENGINE_LABELS[main]}의 모델입니다. 여기서 바꾸면 API 설정에도 저장됩니다. 엔진 순서는 API 설정에서 바꿉니다.'
        if 'gemini' in order: tip+=f'\nGemini(보조) 모델: {gem_model} · Gemini를 맨 위로 올리면 여기서 바꿀 수 있습니다.'
        self.model_caption.setToolTip(tip)

    def _alt_model_changed(self):
        engine=self._alt_engine
        if not engine: return
        mid=self._alt_model_id()
        row=dict(self.secrets.get(engine) or {})
        if not mid or str(row.get('model') or '').strip()==mid: return
        row['model']=mid; candidate=dict(self.secrets); candidate[engine]=row
        if engine=='local':
            editing=dict(candidate.get('refinement_editing') or {})
            if editing.get('provider','local')=='local':
                candidate['refinement_editing']={**editing,'provider':'local','model':mid}
        try: self.secret_store.save(candidate)
        except Exception as e:
            self.status.setText(f'모델 설정을 저장하지 못했습니다 · {type(e).__name__}: {e}')
            self._alt_engine=''; self._update_ready_state(); return
        self.secrets=candidate; self._update_ready_state()
        self.status.setText(f'{ENGINE_LABELS[engine]} 모델 → {mid} (저장됨)')

    def _update_folder_opts_visibility(self):
        show=self.input_mode=='folder'
        if hasattr(self,'folder_opts_widget'):
            self.folder_opts_widget.setVisible(show); self.folder_opts_caption.setVisible(show)
        # The source card has a fourth row for a folder; the settings card then puts 방식 on a
        # row of its own, so both cards keep the same rows and nothing is stretched to fit.
        rows=4 if show else 3
        if not hasattr(self,'_setting_cells') or self._setting_rows==rows: return
        self._setting_rows=rows; g=self._setting_grid; c1,lang,c2,mode,c3,model,c4,enc=self._setting_cells
        for x in self._setting_cells: g.removeWidget(x)
        cells=(((c1,0,0,1),(lang,0,1,3),(c2,1,0,1),(mode,1,1,3),(c3,2,0,1),(model,2,1,3),(c4,3,0,1),(enc,3,1,3)) if show else
               ((c1,0,0,1),(lang,0,1,1),(c2,0,2,1),(mode,0,3,1),(c3,1,0,1),(model,1,1,3),(c4,2,0,1),(enc,2,1,3)))
        for x,r,col,span in cells: g.addWidget(x,r,col,1,span)
        g.setColumnStretch(1,1); g.setColumnStretch(3,1)
        for r in range(4):
            g.setRowMinimumHeight(r,31 if r<rows else 0); self._source_grid.setRowMinimumHeight(r,31 if show or r!=2 else 0)

    # ---------------------------------------------------------------- job clock
    @staticmethod
    def _clock_text(sec: float) -> str:
        sec=int(max(0,sec)); return f'{sec//3600}:{sec%3600//60:02d}:{sec%60:02d}'

    @staticmethod
    def _human_duration(sec: float) -> str:
        sec=int(round(max(0,sec))); h,m,s=sec//3600,sec%3600//60,sec%60
        return (f'{h}시간 ' if h else '')+(f'{m}분 ' if h or m else '')+f'{s}초'

    def _job_elapsed(self) -> float:
        if self._job_t0 is None:
            return float(self._last_job_seconds or 0)
        now=time.monotonic()
        paused=self._job_paused_total+((now-self._job_paused_at) if self._job_paused_at else 0.0)
        return max(0.0, now-self._job_t0-paused)+float(getattr(self,'_job_carry',0.0) or 0.0)

    def _job_fraction(self) -> float:
        done,total=self._prog
        f=(done/total) if total else 0.0
        if self.input_mode=='folder' and self.batch_files:
            f=(min(self.batch_index,len(self.batch_files))+f)/len(self.batch_files)
        return max(0.0,min(1.0,f))

    def _tick_clock(self):
        if self._job_t0 is None: return
        el=self._job_elapsed(); text=f'경과 {self._clock_text(el)}'
        retry_eta=self._retry_eta_seconds() if not self._job_paused_at else None
        if self._job_paused_at:
            text+=' · 일시정지'
        elif retry_eta:
            # Retrying the untranslated parts (v2.6.11): paragraphs left x seconds per paragraph.
            text+=f' · 미번역 재시도 남은 예상 약 {self._clock_text(retry_eta)}'
        elif getattr(self.worker,'eta_trouble_only',False) and getattr(self.worker,'eta_paras',None):
            pass   # not measured yet: no number rather than a wrong one
        elif (self.input_mode=='folder' and self.batch_files) or getattr(self.worker,'eta_left',None) is None:
            f=self._job_fraction(); f0=self._prog_start if self._prog_start is not None else 0.0
            if f-f0>=0.02 and el>=15 and f<1.0:
                text+=f' · 남은 예상 약 {self._clock_text(el*(1.0-f)/(f-f0))}'
        else:
            eta=self._eta_seconds()
            if eta:
                text+=f' · 남은 예상 약 {self._clock_text(eta)}'
        self.time_label.setText(text)

    # Remaining time of one book: (chunks this run still has to translate) x (seconds per
    # newly translated chunk). Saved chunks, chunks filled from translation memory and the
    # earlier trouble chunks give no speed sample, so a resumed book is neither too short at
    # first nor growing later. Speed = half the long average + half the last 30 chunks.
    ETA_MIN_SAMPLES = 12
    ETA_RECENT = 30
    ETA_KEEP = 400

    def _eta_samples_now(self) -> list[float]:
        w=self.worker
        own=list((getattr(w,'eta_all',None) if getattr(w,'eta_trouble_only',False) else getattr(w,'eta_samples',None)) or [])
        same=getattr(self,'_eta_src','') and self._eta_src==str(getattr(w,'source_path','') or '')
        return ((list(self._eta_hist) if same else [])+own)[-self.ETA_KEEP:]

    def _eta_seconds(self):
        left=getattr(self.worker,'eta_left',None)
        if not left:
            return None
        samples=self._eta_samples_now()
        if len(samples)<self.ETA_MIN_SAMPLES:
            return None
        recent=samples[-self.ETA_RECENT:]
        per=0.5*sum(samples)/len(samples)+0.5*sum(recent)/len(recent)
        return per*len(left)

    def _retry_eta_seconds(self):
        """A run that only retries untranslated parts: paragraphs still to send x seconds per
        paragraph. Measured once a few paragraphs are done; before that a third of this book's
        usual chunk time (one paragraph costs about a third of a whole chunk)."""
        w=self.worker
        paras=getattr(w,'eta_paras',None); left=getattr(w,'eta_left',None)
        if not paras or not left or not getattr(w,'eta_trouble_only',False):
            return None
        remaining=sum(paras.get(i,1) for i in left)
        done=int(getattr(w,'eta_paras_done',0) or 0); spent=sum(getattr(w,'eta_all',None) or [])
        hist=list(self._eta_hist) if getattr(self,'_eta_src','') and self._eta_src==str(getattr(w,'source_path','') or '') else []
        seed=(sum(hist)/len(hist)/3.0) if len(hist)>=3 else None
        if done>=3 or (done and seed is None):
            per=spent/done
            if seed is not None and done<10:   # still few: lean on the book's own speed too
                per=(per*done+seed*(10-done))/10
        elif seed is not None:
            per=seed
        else:
            return None
        return per*remaining if remaining and per>0 else None

    def _eta_keep_history(self, worker):
        """An automatic resume of the same book starts a new worker: its estimate goes on
        from the speed already measured instead of waiting for new samples."""
        src=str(getattr(worker,'source_path','') or '')
        if not src or getattr(worker,'eta_left',None) is None:
            return
        if getattr(self,'_eta_src','')!=src:
            self._eta_src=src; self._eta_hist=[]
        self._eta_hist=(self._eta_hist+list(getattr(worker,'eta_samples',None) or []))[-self.ETA_KEEP:]

    def _job_clock_start(self):
        if self._job_t0 is not None: return
        # An automatic retry of the untranslated parts goes on from the main run's time.
        self._job_carry=float(self._last_job_seconds or 0) if getattr(self,'_job_continue',False) else 0.0
        self._job_continue=False
        self._job_t0=time.monotonic(); self._job_paused_total=0.0; self._job_paused_at=None
        self._last_job_seconds=None; self._prog=(0,0); self._prog_start=None
        self.time_label.setText('경과 0:00:00'); self._clock.start()

    def _job_clock_stop(self):
        if self._job_t0 is None: return
        if self._job_paused_at:
            self._job_paused_total+=time.monotonic()-self._job_paused_at; self._job_paused_at=None
        self._last_job_seconds=self._job_elapsed(); self._job_t0=None; self._clock.stop()
        # v2.7.7.0: this run's time and the share of the book it moved forward, so the
        # refinement can say how long the whole book takes (번역 시간 × 70~95 %).
        try:
            if self.input_mode=='single' and self.source_text:
                from ..translate_time import note as note_time
                share=self._job_fraction()-(self._prog_start if self._prog_start is not None else self._job_fraction())
                note_time(self._source_sha(), float(self._last_job_seconds or 0)-float(getattr(self,'_job_carry',0.0) or 0.0), share)
        except Exception:
            pass
        self.time_label.setText(f'걸린 시간 {self._clock_text(self._last_job_seconds)}')

    def _toggle_pause(self):
        w=self.worker
        if not (w and w.isRunning()):
            return
        self._user_paused=not self._user_paused
        # A job the user paused by hand may be left for hours: the PC may sleep meanwhile;
        # [다시 진행] keeps it awake again (v2.6.1).
        self._apply_sleep_prevention(not self._user_paused)
        if self._user_paused:
            self._job_paused_at=time.monotonic()
        elif self._job_paused_at:
            self._job_paused_total+=time.monotonic()-self._job_paused_at; self._job_paused_at=None
        if self._user_paused:
            if hasattr(w,'pause'): w.pause()
            self.pause_btn.setText('다시 진행')
            self.status.setText('일시정지 중 · 진행 중이던 요청을 마무리한 뒤 멈춥니다')
            self.on_worker_issue('⏸ 사용자 일시정지')
        else:
            if hasattr(w,'resume'): w.resume()
            self.pause_btn.setText('일시정지')
            self.status.setText('다시 진행 중')
            self.on_worker_issue('▶ 다시 진행')

    def _lock_inputs(self, locked: bool):
        """Source, settings and glossary are fixed while a job or a term extraction runs.
        Panes the user reads stay scrollable/selectable; they only become read-only."""
        from PySide6.QtWidgets import QAbstractItemView as _AIV
        self._inputs_locked=bool(locked)
        self.term_table.setEditTriggers(_AIV.NoEditTriggers if locked else (_AIV.DoubleClicked | _AIV.EditKeyPressed | _AIV.AnyKeyPressed))
        if hasattr(self,'speech_table'):   # read-only but still scrollable while a job runs
            self.speech_table.setEditTriggers(_AIV.NoEditTriggers if locked else (_AIV.DoubleClicked | _AIV.EditKeyPressed | _AIV.AnyKeyPressed))
            for r in range(self.speech_table.rowCount()):
                combo=self.speech_table.cellWidget(r,2)
                if combo is not None: self._lock_speech_box(combo)
            self.speech_lock_note.setText('🔒 '+self.SPEECH_LOCKED if locked else ''); self.speech_lock_note.setTip(self.SPEECH_LOCKED_TIP if locked else None)
        self.book_memory.setReadOnly(bool(locked))
        if hasattr(self,'overview_box'):
            self.overview_box.setReadOnly(bool(locked)); self.overview_generate.setEnabled(not locked)
        self.preview.setReadOnly(bool(locked) or self.input_mode=='folder' or getattr(self,'_preview_mode','source')=='result')
        for w in (self.health_btn,self.advanced_btn,self.api_btn,self.reset_settings_btn,self.single_btn,self.recent_btn,self.folder_btn,self.out_btn,self.out_reset,self.lang,self.model,self.alt_model,self.mode,self.encoding,self.lang_option,self.term_add,self.term_delete,self.term_import,self.term_export,self.term_extract,self.name_option,self.speech_add,self.speech_delete,self.speech_generate,self.auto_speech,self.use_common,self.common_btn,self.batch_memory_common,self.restart_btn,self.batch_exclude_btn,self.batch_rescan_btn):
            w.setEnabled(not locked)
        self.include_sub.setEnabled((not locked) and self.input_mode=='folder' and not getattr(self,'batch_selection',None))
        self.batch_relation.setEnabled((not locked) and self.input_mode=='folder')
        self.batch_exclude_btn.setEnabled((not locked) and self.input_mode=='folder' and bool(self.batch_files))
        self.batch_rescan_btn.setEnabled((not locked) and self.input_mode=='folder')
        self._update_batch_move_buttons()
        self._update_batch_memory_mode()
        # While analysing, keep exactly the active task's cancel control reachable.
        task=getattr(self,'_term_thread',None)
        if locked and task is not None and task.isRunning():
            if isinstance(task, SpeechExtractThread):
                self.speech_generate.setEnabled(not task.isInterruptionRequested())
            elif isinstance(task, OverviewThread):
                self.overview_generate.setEnabled(not task.isInterruptionRequested())
            elif isinstance(task, TermExtractThread):
                self.term_extract.setEnabled(not task.isInterruptionRequested())

    def _extracting(self) -> bool:
        return bool(self._term_thread and self._term_thread.isRunning())

    def _restart_has_record(self) -> bool:
        """Whether [처음부터 다시] would throw a translated part away. Looked up fresh when the
        button is pressed (v2.7.6.2): the button itself is always usable, a book with no record
        starts at once with no warning, and one with a record gets the warning. The lookup is
        the one a resume uses (same text, same profile), so the two buttons never disagree.
        A folder, and text edited in the 원문 window, always get the warning as before."""
        if self.input_mode!='single' or self._preview_edited():
            return True
        raw=self.source_bytes or b''
        if not raw:
            return True
        try:
            return Database(DATA_DIR/TRANSLATION_DB_NAME).has_progress_for_source(hashlib.sha256(raw).hexdigest(),self.pm.active.id,source_path=self.source_path)
        except Exception:
            return True   # when the record cannot be read, the warning is shown as before

    def _back_to_idle(self, keep_awake: bool = False):
        """A run ended (finished, stopped, failed to start): the main button is [번역 시작 / 계속]
        again and the screen is refreshed. One place for what six places wrote out (v2.7.1 보완)."""
        self.start.setText('번역 시작 / 계속'); self._set_running_ui(False,keep_awake=keep_awake)
        self._force_restart=False; self._update_ready_state()

    def _set_running_ui(self, running: bool, keep_awake: bool = False):
        """keep_awake: the job hands straight over to the next one (a retry round, the 재정비
        자동 시작 window), so the PC is never released in between. Windows sleeps at once when a
        request is dropped after the idle time has passed, even for a moment (v2.6.8)."""
        if not running and (getattr(self,'_batch_folder',None) is not None or getattr(self,'_batch_scope',None)):
            self._end_batch_scope()   # a folder run ended: the tables show the folder's own again
        if not running: QTimer.singleShot(0,self._update_preview_hint)
        if hasattr(self,'_clock'):
            self._job_clock_start() if running else self._job_clock_stop()
        self._lock_inputs(bool(running))
        if hasattr(self,'view_result_btn'):
            if not running: self._live_view=False
            self._update_result_buttons()
        if hasattr(self,'pause_btn'):
            self.pause_btn.setEnabled(bool(running))
            if not running:
                self._user_paused=False; self.pause_btn.setText('일시정지')
        self._job_active=bool(running); self._refresh_dock()
        self._apply_sleep_prevention(bool(running) or bool(keep_awake))

    def _release_awake_if_idle(self, auto_chain: bool = False):
        """After an analysis step: let the PC go only when no part of the work holds it.
        A step of an automatic chain that waits on a window closing by itself (the name
        collision check, 3 minutes) is waited for, since the translation starts after it."""
        try:
            if self._job_busy() or getattr(self,'_refining',False):
                return
            if auto_chain:
                from PySide6.QtWidgets import QApplication
                if QApplication.activeModalWidget() is not None:
                    QTimer.singleShot(1500,lambda:self._release_awake_if_idle(True)); return
            self._apply_sleep_prevention(False)
        except RuntimeError:
            pass        # the window is gone

    def _run_refinement_window(self, dlg):
        """Every 재정비 window opened from here: while it runs it holds the PC itself. The weekly
        translation-record check waits too (v2.7.2: it could start in the middle of a refinement,
        which _job_busy() does not count); one already running is stopped and runs at a later start."""
        self._refining=True
        try:
            self._stop_db_check()
            return dlg.exec()
        finally:
            self._refining=False
            # A late analysis check may have deferred release while the dialog was
            # open. Reconcile on exit (including skipped/failed-to-start refinement).
            # A folder run still owns the awake request through its next file.
            if not self._job_busy():
                self._apply_sleep_prevention(False)

    @staticmethod
    def _apply_sleep_prevention(awake: bool):
        try:
            cfg=load_json(CONFIG_DIR/'app.json')
            prevent=bool(cfg.get('prevent_sleep_while_running',True))
        except Exception:
            prevent=True
        set_translation_awake(bool(awake and prevent))

    def _job_busy(self) -> bool:
        """A translation job is still alive, even between its steps: running, analysing
        names/speech, waiting to resume after a pause, about to retry untranslated parts,
        or between the files of a folder run. Korean refinement must not start then: both
        would use the same local LLM, and the PC's one sleep/shutdown setting would follow
        whichever finished first (v2.6.1)."""
        return bool((self.worker and self.worker.isRunning()) or self._extracting()
                    or getattr(self,'_job_active',False) or self._resume_timer.isActive())

    def _preflight_output(self) -> bool:
        out=self._default_output_dir()
        if out and directory_writable(out):
            return True
        fallback=DATA_DIR/'exports'
        if not directory_writable(fallback):
            QMessageBox.critical(self,'결과 저장 불가','선택한 결과 폴더와 안전 저장 폴더 모두 쓸 수 없습니다. 결과를 저장할 수 없어 번역을 시작하지 않습니다.')
            return False
        if self.input_mode=='folder':
            name=self.batch_root.name if self.batch_root else 'batch'
            self._output_fallback=fallback/name
        else:
            self._output_fallback=fallback
        self._update_output_label()   # the chosen output folder itself is kept for later runs
        QMessageBox.information(self,'결과 저장 폴더 변경','결과 폴더에 쓸 수 없어 이번 작업은 안전 저장 폴더를 사용합니다.\n'+str(self._output_fallback))
        return True

    def _language_mismatch_warning(self) -> bool:
        expected=self.pm.active.source_language
        names={'ja':'일본어','zh':'중국어','en':'영어'}
        if self.input_mode=='single':
            damaged=self._damaged_source_reason()
            if damaged:
                box=QMessageBox(QMessageBox.Warning,'원문 글자가 깨져 있음',self._damaged_message(damaged)+'\n\n그래도 번역을 시작할까요?',QMessageBox.Yes|QMessageBox.No,self)
                box.setDefaultButton(QMessageBox.No)
                if box.exec()!=QMessageBox.Yes: return False
            detected,confidence,_det_enc=detect_language_bytes(self.source_bytes) if self.source_bytes else detect_language(self.source_text)+(None,)
            if detected and detected!=expected and confidence>=0.70:
                msg=f'현재 원문 언어는 {names.get(expected,expected)}로 설정되어 있지만, 원문은 {names.get(detected,detected)}일 가능성이 높습니다.\n\n잘못된 언어 프로필로 번역하면 인명·호칭·문체 규칙이 어긋날 수 있습니다. 그래도 현재 설정으로 시작할까요?'
                return QMessageBox.question(self,'원문 언어 확인',msg)==QMessageBox.Yes
            return True
        if self.input_mode=='folder' and self.batch_files:
            mismatches=[]; detected_set=set(); damaged_files=[]
            # Sample several naturally ordered files. This catches common mixed-folder mistakes
            # without reading a huge library into memory before starting.
            for p in self.batch_files[:8]:
                try:
                    if document_kind(p):
                        sample=document_sample_text(p)   # first pages only
                        if not sample.strip(): continue
                        detected,confidence=detect_language(sample)
                        if detected and confidence>=0.70:
                            detected_set.add(detected)
                            if detected!=expected:mismatches.append((p,detected))
                        continue
                    raw=read_txt_sample(p)
                    if (self.encoding.currentData() or 'auto') == 'auto':
                        detected,confidence,_det_enc=detect_language_bytes(raw)
                    else:
                        text,_=decode_txt_bytes(raw,expected,self.encoding.currentData())
                        detected,confidence=detect_language(text)
                    try:
                        if damaged_text_reason(decode_txt_bytes(raw,expected,self.encoding.currentData())[0],expected):
                            damaged_files.append(p)
                    except Exception:
                        pass
                except Exception:
                    continue
                if detected and confidence>=0.70:
                    detected_set.add(detected)
                    if detected!=expected:mismatches.append((p,detected))
            if damaged_files:
                rows=[]
                for p in damaged_files[:5]:
                    try: rel=p.relative_to(self.batch_root)
                    except Exception: rel=p.name
                    rows.append(f'- {rel}')
                msg=('폴더 표본 검사에서 원문 글자가 이미 깨진 것으로 보이는 파일이 있습니다 '
                     '(다른 인코딩으로 잘못 열었다가 다시 저장한 흔적).\n\n'+'\n'.join(rows)+
                     '\n\n이런 파일은 번역해도 엉터리로 나옵니다. 원본을 다시 구해 바꿔 넣는 것이 좋습니다. 그래도 시작할까요?')
                box=QMessageBox(QMessageBox.Warning,'원문 글자가 깨져 있음',msg,QMessageBox.Yes|QMessageBox.No,self)
                box.setDefaultButton(QMessageBox.No)
                if box.exec()!=QMessageBox.Yes: return False
            if mismatches or len(detected_set)>1:
                rows=[]
                for p,det in mismatches[:5]:
                    try: rel=p.relative_to(self.batch_root)
                    except Exception: rel=p.name
                    rows.append(f'- {rel}: {names.get(det,det)}로 보임')
                extra='\n'.join(rows) or '- 표본 파일들에서 서로 다른 언어가 감지됨'
                msg=(f'폴더 표본 검사에서 현재 {names.get(expected,expected)} 프로필과 다른 언어가 감지되었습니다.\n\n{extra}\n\n'
                     '한 번의 폴더 작업은 하나의 언어 프로필을 사용합니다. 혼합 언어 폴더라면 언어별로 나누는 것이 안전합니다. 그래도 현재 설정으로 시작할까요?')
                return QMessageBox.question(self,'폴더 원문 언어 확인',msg)==QMessageBox.Yes
        return True

    def _restart_translation(self):
        if self._extracting(): return   # the extraction finishes first (a few seconds)
        if self.worker and self.worker.isRunning():
            return
        if self._preview_edited():
            # Text pasted/edited in the 원문 window counts as the source; no file needed.
            self._detect_paste_language()
            if self._preview_edited() and not self._use_preview_as_source(): return
        if self.input_mode not in {'single','folder'}:
            QMessageBox.information(self,'원문 필요','TXT·PDF·EPUB 파일·폴더를 선택하거나, 원문 창에 번역할 글을 붙여넣으세요.')
            return
        if not self._restart_has_record():
            self.start_translation(True); return   # nothing translated yet: nothing to warn about
        label=('원문 창의 글 전체' if self._paste_active else f'선택한 {self._source_doc_kind() or "TXT"} 전체') if self.input_mode=='single' else f'폴더의 {self._count_kinds(self.batch_files)} 전체'
        msg=(f'{label}를 현재 설정으로 처음부터 다시 번역할까요?\n\n'
             '같은 작업의 저장된 완료 청크는 재사용하지 않습니다. 기존 결과 파일이 달라질 경우 자동 백업 후 새 결과를 저장합니다.')
        # [아니오] is the default (v2.6.1): Enter alone never throws away the finished part.
        if QMessageBox.question(self,'처음부터 다시 번역',msg,QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
            return
        self.start_translation(True)

    def start_translation(self, force_restart: bool=False):
        if (self.input_mode=='folder' and getattr(self,'_batch_folder',None) is not None
                and not (self.worker and self.worker.isRunning()) and not self._resume_timer.isActive()):
            # A folder run is on while no file is being translated: a file's glossary / speech
            # table is being made, or the run is between two files. The button is [번역 중지]
            # here too (never a second run on top of this one).
            self._stop_batch=True
            self.start.setEnabled(False); self.status.setText('중지 처리 중 · 분석 요청 정리…')
            if self._term_thread is not None:
                # Its own end (even one already queued) finishes the stop: never end the run
                # under a thread whose result is still on its way.
                if self._term_thread.isRunning(): self._term_thread.requestInterruption()
            elif getattr(self,'_batch_analysis',None) is not None: self._batch_continue()
            else: QTimer.singleShot(0,self._start_next_batch_file)   # ends the stopped run
            return
        if self._extracting():   # started automatically when the extraction ends
            if self._speech_skippable(): self._skip_auto_speech()
            return
        if self._term_thread is not None:
            return   # an analysis just ended; its result (already on its way) is handled first
        if getattr(self,'_guide_timer',None) and self._guide_timer.isActive():
            self._guide_timer.stop(); self._save_user_guide()
        if self._resume_timer.isActive():
            self._cancel_auto_resume(); return
        continuing=bool(getattr(self,'_auto_retrying',False)); self._auto_retrying=False
        if continuing:
            self._auto_terms_passed=True     # the glossary and speech table were settled by the main run
        elif not (self.worker and self.worker.isRunning()):
            self._retry_rounds=0; self._retry_prev_remaining=None
        if not continuing and getattr(self,'_resume_force_fresh',False):
            force_restart=True
        self._force_restart=bool(force_restart)
        if self._force_restart: self._forget_speech_attempt()
        self._auto_resumes={}
        if not (self.worker and self.worker.isRunning()) and self.input_mode=='folder': self._reset_batch_retry_state()
        if self._preview_edited() and not (self.worker and self.worker.isRunning()):
            self._detect_paste_language()   # pasted and started at once: the language is set first
            if self._preview_edited() and not self._use_preview_as_source(): return
        if self.worker and self.worker.isRunning():
            self._stop_batch=True; self.worker.stop(); self.start.setEnabled(False); self.status.setText('중지 처리 중 · 완료분 저장…'); return
        keys=self._enabled_keys() if 'gemini' in self._engine_order() else []
        if not self._ready_engines():
            QMessageBox.warning(self,'번역 엔진 필요','사용 가능한 번역 엔진이 없습니다. API 설정에서 엔진 순서를 확인하고, 체크한 엔진의 키·모델을 설정하세요.'); return
        model=self._selected_model_id()
        if keys and not model: QMessageBox.warning(self,'모델 필요','사용할 Gemini 모델 ID를 선택하거나 입력하세요.'); return
        if not model: model='gemini-3.1-flash-lite'  # placeholder when starting directly on a backup provider
        self._auto_terms_note=''
        # v2.7.41: a start that comes back after the automatic analysis (or an automatic
        # retry of the same job) asks nothing again. Every question that needs a person —
        # 원문 언어 · 깨진 글자 · 결과 폴더 · 이전 번역 이어 쓰기 — is asked BEFORE the
        # analysis, while the user is still at the PC, so a run started at bedtime never
        # stops at a window after the glossary / 말투표 / 작품 개요 are made.
        resumed_start=bool(self._auto_terms_passed)
        plan=None; note=''
        if self._auto_terms_passed:
            self._auto_terms_passed=False
        elif not (self._term_thread and self._term_thread.isRunning()):
            plan,note=self._auto_terms_plan()
            if plan=='ask':
                answer=self._ask_extract_on_resume()
                if answer=='cancel':
                    self._force_restart=False; return
                if answer=='extract':
                    plan='extract'; force_restart=True; self._force_restart=True; self._auto_terms_dialog_force=True
                    self._forget_speech_attempt()
                else:
                    self._auto_terms_declined.add(self._source_sha())
                    self._terms_declined_saved=True; self._save_workspace()   # not asked again for this book
                    note='인명·용어 자동 추출 생략 · 용어집 없이 이어서 번역 (선택함)'
        if self.input_mode=='single' and (not self.source_path or not self.paragraphs):
            QMessageBox.warning(self,'번역할 내용 없음',f'선택한 {self._source_doc_kind() or "TXT"}에 처리할 본문이 없습니다.'); return
        if self.input_mode=='folder' and not self.batch_files:
            QMessageBox.warning(self,'번역할 파일 없음','선택한 폴더에 번역할 TXT·PDF·EPUB 파일이 없습니다.'); return
        conflict_note=''
        conflicts=self._term_conflicts()
        if conflicts:
            lines='\n'.join(f'- {src}: {a} / {b}' for src,a,b in conflicts[:8])
            if not resumed_start:
                QMessageBox.warning(self,'확정 용어 충돌','같은 원문 용어에 서로 다른 한국어가 지정되어 있습니다. 하나로 정리한 뒤 시작하세요.\n\n'+lines)
                return
            # Nobody may be at the PC now: log it (after the log is cleared below) and go on;
            # the glossary keeps one of them.
            conflict_note=('확정 용어 충돌 · 같은 원문 용어에 서로 다른 한국어가 있어 표에서 아래쪽 표기를 씁니다 · '
                           +' / '.join(f'{src}: {a}·{b}' for src,a,b in conflicts[:8])+' · 확정 용어집 탭에서 하나로 정리하세요')
        if not resumed_start:
            if not self._language_mismatch_warning(): return
            if not self._preflight_output(): return
            self._identity_note=''
            if self.input_mode=='single' and not self._force_restart and not continuing:
                if not self._confirm_identity_change(keys, model): return
                force_restart=self._force_restart
        if plan is not None:
            if plan=='extract':
                self._auto_terms_force=bool(force_restart)
                if self._begin_term_extraction(self.source_text, auto=True):
                    return
                note=getattr(self,'_auto_terms_fail','') or note
            self._auto_terms_note=note
            if self._speech_auto_due():
                self._auto_terms_force=bool(force_restart); self._auto_notes=[note] if note else []
                if self._begin_speech_extraction(auto=True):
                    return
                self._auto_terms_note=' · '.join(x for x in (note,getattr(self,'_speech_fail','')) if x)
        self._job_continue=continuing
        self._set_running_ui(True)
        first=self._ready_engines()[0]
        first_model={'gemini':model,'openai':str((self.secrets.get('openai') or {}).get('model') or ''),'local':str((self.secrets.get('local') or {}).get('model') or '')}[first]
        if not continuing: self.error_view.clear()     # an automatic retry continues the same log
        self.pending_view.clear(); self.api_runtime_label.setText(f'API 상태 · {ENGINE_LABELS[first]} · {first_model} · 번역 요청 준비 중')
        if getattr(self,'_auto_terms_note',''):
            self.on_worker_issue(self._auto_terms_note); self._auto_terms_note=''
        if getattr(self,'_identity_note',''):
            self.on_worker_issue(self._identity_note); self._identity_note=''
        if conflict_note:
            self.on_worker_issue(conflict_note)
        bad_terms=self._suspicious_terms()
        if bad_terms:
            self.on_worker_issue(f'확정 용어집 확인 필요 {len(bad_terms)}개 (한자가 남은 표기·일반 단어): '+', '.join(f'{a}→{b}' for _,a,b in bad_terms[:8])+(' …' if len(bad_terms)>8 else '')+' · 확정 용어집 탭에 빨갛게 표시')
        self._mark_unfinished()
        if self.input_mode=='single':
            self._stop_batch=False; self.batch_index=0; self._start_one_worker(self.source_path,self.source_bytes,self.source_text,self.chunks,keys,model)
        elif self.input_mode=='folder':
            self._stop_batch=False; self.batch_index=0; self.batch_results={}; self.batch_context=''; self._batch_usage={}; self._refresh_job_table()
            self._batch_live_shown=False; self._view_file=None; self._batch_view=None
            self._begin_batch_scope(); self._start_next_batch_file(keys,model)

    def _skip_batch_file(self,p:Path,reason:str,keys=None,model=None):
        """Record one folder file as skipped and move on; the queue never stops here."""
        self.batch_results[str(p)]=('파일 오류 · 건너뜀',reason,1)
        try: self._refresh_job_table()
        except Exception: pass
        self.on_worker_issue(f'⏭ {p.name} · 처리하지 못해 건너뛰고 다음 파일 진행 · {reason}')
        if self.batch_relation.currentData()=='continuous': self.batch_context=''
        self.batch_index+=1
        QTimer.singleShot(0,lambda:self._start_next_batch_file(keys or self._enabled_keys(),model or self._selected_model_id()))

    def _start_next_batch_file(self,keys=None,model=None):
        if self._stop_batch:
            if (getattr(self,'_batch_folder',None) is not None and not (self.worker and self.worker.isRunning())
                    and self._term_thread is None and getattr(self,'_batch_analysis',None) is None):
                # Stopped between two files: the run ends here (the next file was not started).
                self.on_worker_issue('사용자 중지 · 다음 파일을 시작하기 전에 멈춤 (다시 시작하면 이어서 진행)')
                self._back_to_idle()
                self.status.setText('중지 완료 · 다시 시작하면 이어서 진행')
            return
        if self.batch_index>=len(self.batch_files):
            try:
                self._finish_batch_summary()
            except Exception as exc:
                self._back_to_idle()
                self.on_worker_issue(f'폴더 번역 요약 저장 오류 · {type(exc).__name__}: {exc} · 개별 결과와 번역 기록은 유지됩니다')
                self.status.setText('폴더 번역 종료 · 요약 저장 오류')
            return
        p=self.batch_files[self.batch_index]
        self._note_unfinished_folder_progress()
        try:
            text,enc,raw=self._read_source(p); paras=mark_translatable(split_paragraphs(text),self.pm.active.source_language); target,minimum,maximum,target_chars,min_chars,max_chars=self._mode_chunk_settings(); chunks=make_chunks(paras,self.pm.active.source_language,target,minimum,maximum,target_chars,min_chars,max_chars)
            if not paras: raise ValueError('처리할 본문이 없습니다.')
        except NoTextError:
            self._skip_batch_file(p,self._no_text_reason(p),keys,model); return
        except Exception as e:
            self._skip_batch_file(p,f'파일을 읽지 못함 · {e}',keys,model); return
        try:
            self.source_path=p; self.source_bytes=raw; self.source_text=text; self.paragraphs=paras; self.chunks=chunks
            self._show_batch_source(p,text)
            self.batch_results[str(p)]=(f'번역 중 · {enc}','',0); self._refresh_job_table(); self.status.setText(f'파일 {self.batch_index+1:,}/{len(self.batch_files):,} · {p.name} · {self._size_text(len(raw))} · {len(chunks):,} 청크')
            if self._batch_prepare_file(p,raw,text,chunks,keys,model):
                return    # this file's glossary / speech table is being made; the file starts after it
            self._start_one_worker(p,raw,text,chunks,keys or self._enabled_keys(),model or self._selected_model_id())
        except Exception as e:
            if self.worker and self.worker.isRunning():
                raise
            self._batch_analysis=None
            self._skip_batch_file(p,f'작업을 시작하지 못함 · {type(e).__name__}: {e}',keys,model)

    # ------------------------------------------------------------ 폴더 번역 · 파일마다 용어집·말투표 (v2.5.8)
    # Each file of a folder run gets its glossary and speech table the way a single file does,
    # decided again every time the file's turn comes (so any mix of new, half-done, finished,
    # replaced, renamed or copied files is handled by one rule):
    #   * the translation record holds saved translation of this exact content (by its bytes):
    #     the job goes on with the glossary that job was translated with (from the record),
    #     never extracted again — a different glossary would make it a new job and translate
    #     the whole file again;
    #   * otherwise the file is new: names are extracted and a speech table is made first,
    #     unless that was already done for this text (a run stopped before the first chunk).
    # 각 파일 독립 작품: every file has its own glossary/table, kept where the file keeps them
    #   when opened on its own; nothing of one book reaches another (the shared glossary keeps
    #   its usual rule: only entries the extraction confirms as names of THIS book).
    # 한 작품의 연속 파일: the folder's tables are shared; a new file adds only names and
    #   speaker pairs not there yet; existing entries never change.
    # Nothing here asks a question: a folder run must finish unattended.

    def _begin_batch_scope(self):
        """Folder run start: the folder's own tables, put back when the run ends."""
        self._end_batch_scope()
        self._batch_folder={'terms':self._terms(),'locks':dict(getattr(self,'_term_locks',{}) or {}),'speech':self._speech_rows(),
                            'auto_sha':getattr(self,'_auto_terms_sha',''),'speech_done':bool(getattr(self,'_speech_done_saved',False)),
                            'declined':bool(getattr(self,'_terms_declined_saved',False))}
        self._batch_scope=None; self._batch_job_terms=None; self._batch_analysis=None; self._batch_notes={}
        self._batch_overview_last=''   # 한 작품의 연속 파일: the first file's 작품 개요 serves the rest
        if not isinstance(getattr(self,'_batch_marks',None),dict): self._batch_marks={}
        if not isinstance(getattr(self,'_batch_auto_terms',None),set): self._batch_auto_terms=set()
        if not isinstance(getattr(self,'_batch_auto_speech',None),set): self._batch_auto_speech=set()
        if self.batch_relation.currentData()!='continuous':
            # 각 파일 독립 작품: the folder's entries the user put in apply to every book; entries
            # a 한 작품의 연속 파일 run added by itself belong to that book, not to these.
            auto=self._batch_auto_terms; locks=self._batch_folder['locks']
            terms=self._batch_folder['terms']
            own={a:b for a,b in terms.items() if a not in auto or locks.get(a)==b}
            rows=[r for r in self._batch_folder['speech'] if (r['speaker'],r['listener']) not in self._batch_auto_speech]
            left=len(terms)-len(own); left_rows=len(self._batch_folder['speech'])-len(rows)
            self._batch_folder['base_terms']=own; self._batch_folder['base_speech']=rows
            if own or rows:
                self._log_line('각 파일 독립 작품 · 폴더에 직접 넣어 둔 '+' · '.join(x for x in ((f'확정 용어 {len(own)}개' if own else ''),(f'말투표 {len(rows)}줄' if rows else '')) if x)
                               +'는 모든 파일에 함께 씁니다 · 자동 추출·말투표는 파일마다 따로 만들어 그 파일에만 씁니다')
            if left or left_rows:
                self._log_line('각 파일 독립 작품 · 한 작품의 연속 파일로 번역할 때 자동으로 더해진 폴더의 '
                               +' · '.join(x for x in ((f'확정 용어 {left}개' if left else ''),(f'말투표 {left_rows}줄' if left_rows else '')) if x)
                               +'는 다른 작품에 섞이지 않게 쓰지 않습니다 (폴더 용어집에는 그대로 있음)')

    def _log_line(self, message: str):
        """A job-log line that belongs to no single file."""
        self.error_view.appendPlainText(f'[{time.strftime("%H:%M:%S")}] • '+str(message))

    def _end_batch_scope(self):
        """Folder run end (finished, stopped, closed): the tables show the folder's again."""
        st=getattr(self,'_batch_folder',None)
        self._batch_job_terms=None; self._batch_analysis=None
        if st is None:
            self._batch_scope=None; return
        self._batch_folder=None
        if getattr(self,'_batch_scope',None):
            self._batch_scope=None
            self._fill_term_table(st['terms'],st['locks'])
            self._set_speech_rows(st['speech'])
            self._auto_terms_sha=st['auto_sha']; self._speech_done_saved=st['speech_done']; self._terms_declined_saved=st['declined']
        self._save_workspace()

    def _fill_term_table(self, terms: dict, locks: dict):
        self._term_internal_edit=True     # a program fill: never taken as the user's edit (no lock, no save)
        try:
            self.term_table.setRowCount(0)
            for a,b in terms.items():
                r=self.term_table.rowCount(); self.term_table.insertRow(r)
                self.term_table.setItem(r,0,QTableWidgetItem(a)); self.term_table.setItem(r,1,QTableWidgetItem(b))
            self._term_locks={a:b for a,b in (locks or {}).items() if terms.get(a)==b}
            try: self._mark_suspicious_terms(); self._update_terms_tab_title()
            except Exception: pass
        finally:
            self._term_internal_edit=False

    def _file_scope_key(self, p: Path, raw: bytes) -> str:
        return self.workspace_store.key('single',p,self.pm.active.id,hashlib.sha256(raw).hexdigest())

    def _save_file_scope(self):
        """각 파일 독립 작품: this file's glossary and speech table go where the file keeps
        them when opened on its own (the rest of that entry is left as it is)."""
        key=getattr(self,'_batch_scope',None)
        if not key: return
        try:
            state=self.workspace_store.get(key)
            base=(getattr(self,'_batch_folder',None) or {}).get('base_speech') or []
            shared={(r['speaker'],r['listener'],r['level'],r['note']) for r in base}
            terms=self._terms()
            state.update({'terms':terms,
                          'term_locks':{a:b for a,b in (getattr(self,'_term_locks',{}) or {}).items() if terms.get(a)==b},
                          # rows the folder gives every file are not this file's own table
                          'speech':[r for r in self._speech_rows() if (r['speaker'],r['listener'],r['level'],r['note']) not in shared],
                          'auto_terms_sha':getattr(self,'_auto_terms_sha',''),
                          'speech_attempted':bool(getattr(self,'_speech_done_saved',False)),
                          'auto_terms_declined':bool(getattr(self,'_terms_declined_saved',False))})
            self.workspace_store.put(key,state)
        except Exception:
            pass

    def _seed_file_workspace(self, p: Path, raw: bytes):
        """A folder file whose job starts now: if the user later stops the folder and opens this
        file on its own, it shows the glossary, speech table and book memo this job is translated
        with, so translating it alone goes on with the same job (nothing is asked, nothing is
        translated again, the rest keeps the same names and speech levels).
        각 파일 독립 작품 already keeps the file's own glossary / speech table there; 한 작품의
        연속 파일 uses the folder's, so they are copied — only into a file entry that has no
        tables of its own (what the user set for the file alone is never overwritten)."""
        try:
            key=self._file_scope_key(p,raw)
            state=dict(self.workspace_store.get(key) or {})
            changed=False
            if self.batch_relation.currentData()=='continuous' and not state.get('terms') and not state.get('speech'):
                terms={str(a):str(b) for a,b in (getattr(self.worker,'terms',None) or self._terms()).items()}
                locks={a:b for a,b in (getattr(self,'_term_locks',{}) or {}).items() if terms.get(a)==b}
                rows=self._speech_rows()
                if terms or rows:
                    state.update({'terms':terms,'term_locks':locks,'speech':rows,'speech_attempted':True})
                    changed=True
            memo=self._effective_book_memory()
            if memo and not str(state.get('book_memory') or '').strip():
                state['book_memory']=memo; changed=True
            if changed:
                self.workspace_store.put(key,state)
        except Exception:
            pass

    def _trimmed_batch_marks(self) -> dict:
        marks=dict(getattr(self,'_batch_marks',{}) or {})
        if len(marks)>2000:
            marks=dict(list(marks.items())[-2000:])
        return marks

    def _batch_mark(self, text_sha: str, what: str):
        if not text_sha: return
        marks=getattr(self,'_batch_marks',None)
        if not isinstance(marks,dict): marks=self._batch_marks={}
        entry=dict(marks.pop(text_sha,{}) or {}); entry[what]=True; marks[text_sha]=entry
        self._save_workspace()

    def _enter_file_scope(self, p: Path, raw: bytes, prior):
        """각 파일 독립 작품: show and use this file's own glossary / speech table."""
        from ..speech_levels import merge_rows
        key=self._file_scope_key(p,raw)
        try: state=self.workspace_store.get(key)
        except Exception: state={}
        folder=getattr(self,'_batch_folder',None) or {}
        base={'terms':folder.get('base_terms',{}) or {},'locks':folder.get('locks',{}) or {},'speech':folder.get('base_speech',[]) or []}
        saved_locks={str(a):str(b) for a,b in (state.get('term_locks') or {}).items()} if isinstance(state.get('term_locks'),dict) else {}
        if prior is not None:
            # A job of this file is in the record: exactly the glossary it was translated with.
            terms=dict(prior); locks=saved_locks
        else:
            if isinstance(state.get('terms'),dict):
                terms={str(a):str(b) for a,b in state['terms'].items() if str(a).strip() and str(b).strip()}
            else:
                terms=dict(getattr(self.pm.active,'default_terms',{}) or {})
                try: terms.update(Database(DATA_DIR/TRANSLATION_DB_NAME).latest_terms_for_source(hashlib.sha256(raw).hexdigest(),self.pm.active.id,source_path=p))
                except Exception: pass
            terms.update(base['terms'])                   # entries put in the folder by the user apply to every file
            locks={**saved_locks,**base['locks']}
        own=state.get('speech') if isinstance(state.get('speech'),list) else []
        rows,_=merge_rows(base['speech'],own)
        self._batch_scope=key                              # every save from here on goes to this file
        self._fill_term_table(terms,locks)
        self._set_speech_rows(rows)
        self._auto_terms_sha=str(state.get('auto_terms_sha') or '')
        self._speech_done_saved=bool(state.get('speech_attempted'))
        self._terms_declined_saved=bool(state.get('auto_terms_declined'))
        return bool(own)

    def _batch_note(self, p: Path, text: str):
        self._batch_notes[str(p)]=text

    def _batch_prepare_file(self, p: Path, raw: bytes, text: str, chunks, keys, model) -> bool:
        """Before one folder file is translated. True: an extraction / speech table runs and
        the file starts when it ends (_batch_continue); False: start the file now."""
        if getattr(self,'_batch_folder',None) is None:
            self._begin_batch_scope()     # a run started some other way still keeps the folder's tables
        self._batch_analysis=None; self._batch_job_terms=None
        continuous=self.batch_relation.currentData()=='continuous'
        prior=None; done=total=0
        if not self._force_restart:
            try:
                db=Database(DATA_DIR/TRANSLATION_DB_NAME)
                row=db.best_project_for_source(hashlib.sha256(raw).hexdigest(),self.pm.active.source_language,self.pm.active.id,source_path=p)
                if row is not None:
                    prior=db.project_terms(int(row['id'])); done,total=db.progress_counts(int(row['id']))
            except Exception:
                prior=None
        own_rows=False if continuous else self._enter_file_scope(p,raw,prior)
        self._batch_rename=None
        if prior is not None:
            self._batch_job_terms=dict(prior)
            if continuous and prior:
                # 한 작품의 연속 파일: only the Korean spelling of names already in this file's
                # glossary changed in the folder glossary -> the saved translation is renamed in
                # place (no translation again), the way a single file does it. Anything else
                # (added / removed entries) keeps the job's own glossary.
                from ..name_rename import renames_between
                folder=self._terms()
                wanted={k:(folder[k] if k in folder and folder[k]!=v else v) for k,v in prior.items()}
                if wanted!=prior and renames_between(prior,wanted):
                    self._batch_rename=(dict(prior),wanted)
            rows=len(self._speech_rows())
            what=('완료된 파일 · 저장된 번역으로 결과를 다시 만듦' if total and done>=total
                  else f'번역하던 파일 · 저장된 청크 {done:,}/{total:,}개에서 이어 번역')
            if prior:
                used=f'그때 쓴 확정 용어집 {len(prior)}개를 그대로 씀 (다시 추출하지 않음)'+(f' · 현재 복원된 말투표 {rows}줄' if rows else ' · 현재 말투표 없음')
                # The folder's glossary (shared, or the user's entries for every file) now says
                # something else for this file: say so, it applies from the next new file.
                folder=self._terms() if continuous else ((getattr(self,'_batch_folder',None) or {}).get('base_terms') or {})
                edited=[k for k,v in prior.items() if k in folder and folder[k]!=v and not self._batch_rename]
                added=[k for k in folder if k not in prior and k in (self.source_text or '')]
                if edited or added:
                    shown=', '.join([f'{k} {prior[k]}→{folder[k]}' for k in edited[:4]]+[f'{k}→{folder[k]} (새 항목)' for k in added[:4]])
                    used+=(f' · 그 뒤 바뀐 폴더 용어집({shown})은 이 파일에 쓰지 않고 새로 시작하는 파일부터 적용 — 이미 번역된 이름은 '
                           '그 파일을 따로 열어 확정 용어집에서 고친 뒤 [번역 시작 / 계속]을 누르면 다시 번역하지 않고 바뀜')
            else:
                used='용어집 없이 번역하던 파일이라 그대로 이어 감 (지금 용어집을 넣으면 처음부터 다시 번역하게 되므로 넣지 않음)'+(f' · 말투표 {rows}줄' if rows else '')
            self.on_worker_issue(f'용어·말투 · {what} · {used}')
            self._batch_note(p,('완료' if total and done>=total else '이어 번역')+f' · 저장된 용어집 {len(prior)}개 사용 · 현재 말투표 {rows}줄')
            return False
        text_sha=self._source_sha()
        mark=self._batch_marks.get(text_sha,{}) if continuous else {}
        st={'path':p,'raw':raw,'text':text,'chunks':chunks,'keys':keys,'model':model,'notes':[],'added':0,
            'continuous':continuous,'text_sha':text_sha,'own_rows':own_rows,'before':len(self._terms()),
            'speech_done':bool(mark.get('speech')) if continuous else bool(self._speech_done_saved),'pre_rows':[]}
        self._batch_analysis=st
        if self.auto_terms.isChecked():
            already=bool(mark.get('terms')) if continuous else (bool(text_sha) and self._auto_terms_sha==text_sha)
            if already:
                st['notes'].append(f'인명·용어 자동 추출 · 이 파일은 이미 추출함 · 확정 용어집 {len(self._terms())}개로 번역')
            else:
                if self._begin_term_extraction(text,auto=True):
                    self._term_thread._batch=st; self._batch_busy_ui(); return True
                st['notes'].append(getattr(self,'_auto_terms_fail','') or '인명·용어 자동 추출 · 시작하지 못해 용어집만으로 번역합니다')
        if self._batch_speech_step():
            return True
        return self._batch_continue(launch=False)   # True only when the run was stopped meanwhile

    def _batch_speech_step(self) -> bool:
        """The speech table of the folder file whose names were just settled. True: it runs."""
        st=self._batch_analysis
        if st is None or not self.auto_speech.isChecked(): return False
        if self.pm.active.source_language not in ('zh','en','ja'): return False
        if st['speech_done']:
            return False
        if st['continuous']:
            if self._speech_rows() and not st['added']:
                st['notes'].append(f'인물 말투표 · 새 인물이 없어 폴더 말투표 {len(self._speech_rows())}줄을 그대로 씀')
                return False
        elif st['own_rows']:
            return False
        key=st['text_sha'] or self._source_sha()
        if key in self._speech_tried or self._speech_people()<2:
            return False
        st['pre_rows']=self._speech_rows()
        if self._begin_speech_extraction(auto=True):
            self._term_thread._batch=st; self._batch_busy_ui(); return True
        if getattr(self,'_speech_fail',''): st['notes'].append(self._speech_fail)
        return False

    def _stale_batch_result(self, thread, batch) -> bool:
        """An analysis made for a folder file whose run has ended (or moved on): its result
        belongs to no table any more and must not start anything."""
        tagged=getattr(thread,'_batch',None) if thread is not None else None
        if tagged is None or tagged is batch:
            return False
        self._update_ready_state()
        return True

    def _batch_busy_ui(self):
        """While a folder file's analysis runs, the main button stops the whole run."""
        self.start.setText('번역 중지'); self.start.setEnabled(True)
        if hasattr(self,'pause_btn'): self.pause_btn.setEnabled(False)

    def _batch_keep_previous(self, worker, raw: bytes):
        """A folder file with saved translation whose job differs from the saved one ONLY in
        the text carried over from the previous file (the folder's 파일 관계 was switched, or
        the previous file came out differently): keep the saved translation and translate only
        the rest, as a single file does when the user chooses to keep it. Any other change
        keeps the earlier behaviour, except the exact shipped v2.7.9.1 profile upgrade."""
        if not callable(getattr(worker,'identity_change',None)): return
        try:
            db=Database(DATA_DIR/TRANSLATION_DB_NAME)
            info=worker.identity_change(db,hashlib.sha256(raw).hexdigest())
            if info and callable(getattr(worker, 'is_v2791_profile_upgrade', None)) and worker.is_v2791_profile_upgrade(db, info):
                worker.adopt_previous(db, info)
                self.on_worker_issue(f'이전 번역 이어 쓰기 · v2.7.9.2 프로필 보완만 변경 · 이미 번역한 {info["done"]:,}청크 유지')
            elif info and (list(info.get('labels') or [])==['앞 파일에서 이어지는 문맥'] or self._rename_only(info)) and not info.get('unknown_other'):
                worker.adopt_previous(db,info)
                self.on_worker_issue(f'이전 번역 이어 쓰기 · 앞 파일에서 이어지는 문맥만 달라져(파일 관계 변경 등) '
                                     f'이미 번역한 {info["done"]:,}청크는 그대로 두고 남은 부분만 번역합니다')
        except Exception as e:
            self.on_worker_issue(f'이전 번역 기록 확인 생략 · {type(e).__name__}: {e}')

    @staticmethod
    def _rename_only(info) -> bool:
        """The saved job differs only by Korean spellings of its own names (renamed in place
        by adopt_previous) and possibly the text carried over from the previous file."""
        labels=set(info.get('labels') or [])
        return (bool(info.get('renames')) and not info.get('added') and not info.get('removed')
                and not info.get('unknown_other') and labels<= {'확정 용어집','앞 파일에서 이어지는 문맥'})

    def _batch_try_rename(self, p, raw, chunks, key_records, model):
        """Use the folder's new spelling for this saved file only when the job sees it as a
        pure rename of its own saved translation (identity_change is None); otherwise the
        file keeps its glossary, so nothing is ever translated again because of it."""
        old,new=self._batch_rename
        if not callable(getattr(TranslationWorker,'identity_change',None)):
            return
        probe=None
        try:
            self._batch_job_terms=dict(new)
            probe=self._make_worker(p,raw,chunks,key_records,model)
            info=probe.identity_change(Database(DATA_DIR/TRANSLATION_DB_NAME),hashlib.sha256(raw).hexdigest())
            if info is None or self._rename_only(info):
                from ..name_rename import renames_between
                pairs=', '.join(f'{a}→{b}' for a,b in list(renames_between(old,new).items())[:6])
                self.on_worker_issue(f'폴더 용어집의 바뀐 이름 표기를 이 파일의 저장된 번역에도 반영 (다시 번역하지 않음): {pairs}')
                return
            self._batch_job_terms=dict(old)
            self.on_worker_issue('폴더 용어집의 바뀐 이름 표기는 이 파일에 반영하지 못함 (다른 설정도 달라 이름만 바꿀 수 없음) · 그때 용어집으로 이어 감')
        except Exception as e:
            self._batch_job_terms=dict(old)
            self.on_worker_issue(f'이름 표기 반영 생략 · {type(e).__name__}: {e}')
        finally:
            try:
                if probe is not None: probe.deleteLater()
            except Exception: pass

    def _batch_merge_rows(self, rows):
        """Generated rows for a folder file: the rows it already had stay as they are."""
        from ..speech_levels import merge_rows
        st=getattr(self,'_batch_analysis',None)
        pre=list((st or {}).get('pre_rows') or [])
        merged,added=merge_rows(pre,rows)
        if st is not None: st['speech_added']=added; st['speech_kept']=len(pre)
        return merged

    def _batch_continue(self, launch: bool=True) -> bool:
        """The folder file's analysis is over: log it and start the file (launch=True), or end
        a run stopped meanwhile. Returns True when the run was stopped."""
        st=getattr(self,'_batch_analysis',None); self._batch_analysis=None
        if st is None: return bool(self._stop_batch)
        if self._stop_batch:
            for n in st['notes']:
                if n: self.on_worker_issue(n)
            p=st['path']
            self.on_worker_issue('사용자 중지 · 용어·말투 분석 중에 멈춤 · 이 파일은 아직 번역하지 않았습니다 (다시 시작하면 이 파일부터 진행)')
            self.batch_results[str(p)]=('사용자 중지 · 번역 전','',0)
            try: self._refresh_job_table()
            except Exception: pass
            self._back_to_idle()
            self.status.setText('중지 완료 · 다시 시작하면 이어서 진행')
            return True
        self._lock_inputs(True)
        for n in st['notes']:
            if n: self.on_worker_issue(n)
        added=len(self._terms())-st['before']
        rows=len(self._speech_rows())
        self._batch_note(st['path'],'새 파일 · 확정 용어집 '+(f'{len(self._terms())}개 (이번에 {added}개 추가)' if added>0 else f'{len(self._terms())}개')
                         +(f' · 말투표 {rows}줄' if rows else ' · 말투표 없음'))
        if launch:
            p=st['path']
            try:
                self._start_one_worker(p,st['raw'],st['text'],st['chunks'],st['keys'] or self._enabled_keys(),st['model'] or self._selected_model_id())
            except Exception as e:
                if self.worker and self.worker.isRunning(): raise
                self._skip_batch_file(p,f'작업을 시작하지 못함 · {type(e).__name__}: {e}',st['keys'],st['model'])
        return False

    def _make_worker(self,p,raw,chunks,key_records,model):
        seed_context=self.batch_context if self.input_mode=='folder' and self.batch_relation.currentData()=='continuous' else ''
        terms=self._batch_job_terms if (self.input_mode=='folder' and getattr(self,'_batch_job_terms',None) is not None) else self._terms()
        w=TranslationWorker(p,raw,self.pm.active,chunks,model,[r.to_dict() for r in key_records],dict(terms),self.mode.currentData() or 'balanced',self._output_dir_for(p),self._effective_book_memory(),self._language_options(),seed_context,restart_existing=self._force_restart,openai_settings=self._openai_worker_settings(),all_paragraphs=self.paragraphs,parent=self,local_settings=self._local_worker_settings(),engine_order=self._engine_order(),speech_table=self._speech_rows(),common_terms=self._common_terms_for_job(),sentence_style=self._sentence_style_value(),book_overview=self._overview_for_job(),digest_engines=self._digest_engines_for_job())
        # v2.7.9.9: the worker knows whether an automatic retry round will follow, so the
        # 간략 요약 is made once, after the last round (same rule as _worker_thread_finished).
        try:
            if self.input_mode=='folder':
                key=str(p); w.retry_state=(self._batch_rounds.get(key,0),self._batch_prev.get(key),self.AUTO_RETRY_ROUNDS)
            else:
                w.retry_state=(self._retry_rounds,getattr(self,'_retry_prev_remaining',None),self.AUTO_RETRY_ROUNDS)
        except Exception:
            w.retry_state=None
        return w

    def _confirm_identity_change(self, keys, model) -> bool:
        """Single file, user present: an earlier job on this source holds translation that the
        current settings would throw away (they make a different job). Ask instead of
        silently translating the whole book again. False = the user cancelled."""
        if not callable(getattr(TranslationWorker,'identity_change',None)):
            return True   # a stand-in worker (tests) has no job identity
        try:
            probe=self._make_worker(self.source_path,self.source_bytes,self.chunks,keys,model)
            db=Database(DATA_DIR/TRANSLATION_DB_NAME); sha=hashlib.sha256(self.source_bytes).hexdigest()
            info=probe.identity_change(db, sha)
        except Exception as e:
            self.on_worker_issue(f'이전 번역 기록 확인 생략 · {type(e).__name__}: {e}')
            return True
        finally:
            try: probe.deleteLater()
            except Exception: pass
        if not info:
            return True
        if list(info.get('labels') or [])==['앞 파일에서 이어지는 문맥'] and not info.get('unknown_other') \
                and not (info.get('added') or info.get('removed') or info.get('changed')):
            # A file of a 한 작품의 연속 파일 folder run, now opened on its own: only the previous
            # file's closing context is missing, and it only shaped the part already translated.
            answer='continue'
        else:
            answer=self._ask_identity_change(info)
        if answer=='cancel':
            return False
        if answer=='continue':
            try:
                probe2=self._make_worker(self.source_path,self.source_bytes,self.chunks,keys,model)
                probe2.adopt_previous(db, info); probe2.deleteLater()
                self._identity_note=(f'이전 번역 이어 쓰기 · 이미 번역한 {info["done"]:,}청크는 그대로 두고, 바뀐 설정({", ".join(info["labels"]) or "설정"})은 남은 부분부터 적용합니다'
                                     +(f' · 이름 표기만 바뀐 용어 {len(info["renames"])}개는 저장된 번역에도 반영' if info.get('renames') else ''))
            except Exception as e:
                QMessageBox.warning(self,'이전 번역 이어 쓰기 실패',f'이전 번역을 이어 쓰도록 바꾸지 못했습니다. 번역은 시작하지 않았습니다.\n{type(e).__name__}: {e}')
                return False
        else:
            self._force_restart=True
            self._identity_note=f'설정이 바뀌어 처음부터 다시 번역합니다 (선택함 · 이전 번역 {info["done"]:,}청크는 번역 기록에 남아 있음)'
        return True

    def _ask_identity_change(self, info: dict) -> str:
        """'continue' / 'restart' / 'cancel'."""
        labels=list(info.get('labels') or [])
        lines=[f'· {x}' for x in labels]
        if info.get('unknown_other'):
            lines.append('· 그 밖의 설정 (작품 메모·번역 모드·이름 표기·인코딩 또는 프로그램 버전 중 하나 이상)')
        def names(keys):
            return ', '.join(keys[:6])+(f' 외 {len(keys)-6}개' if len(keys)>6 else '')
        detail=[]
        if info.get('added'): detail.append(f'추가된 용어 {len(info["added"])}개: {names(info["added"])}')
        if info.get('removed'): detail.append(f'지운 용어 {len(info["removed"])}개: {names(info["removed"])}')
        if info.get('changed'): detail.append(f'표기를 바꾼 용어 {len(info["changed"])}개: {names(info["changed"])}')
        done=info.get('done',0); total=info.get('total',0)
        text=(f'이 원문은 이전에 {done:,}/{total:,}청크까지 번역한 기록이 있습니다.\n'
              f'그 뒤 바뀐 설정:\n'+'\n'.join(lines or ['· 설정'])+('\n\n'+'\n'.join(detail) if detail else '')+
              '\n\n바뀐 설정 그대로 시작하면 이미 번역한 부분까지 처음부터 다시 번역합니다(수십 MB 책이면 며칠이 걸릴 수 있음).\n\n'
              '[이어서 번역]: 이미 번역한 부분은 그대로 두고, 바뀐 설정은 아직 번역하지 않은 부분부터 적용합니다.'
              +(' 이름 표기만 바뀐 용어는 저장된 번역에서도 바꿉니다.' if info.get('renames') else '')+'\n'
              '[처음부터 다시 번역]: 바뀐 설정으로 책 전체를 다시 번역합니다.')
        box=QMessageBox(self); box.setIcon(QMessageBox.Question); box.setWindowTitle('이전 번역 이어 쓰기')
        box.setText(text)
        keep=box.addButton('이어서 번역',QMessageBox.AcceptRole)
        again=box.addButton('처음부터 다시 번역',QMessageBox.DestructiveRole)
        box.addButton('취소',QMessageBox.RejectRole)
        box.setDefaultButton(keep); box.exec()
        clicked=box.clickedButton()
        return 'continue' if clicked is keep else 'restart' if clicked is again else 'cancel'

    def _start_one_worker(self,p,raw,text,chunks,key_records,model):
        self._grow_common_terms()   # the glossary the user starts with counts as reviewed
        self.start.setText('번역 중지'); self.start.setEnabled(True)
        self._save_workspace()
        if self.input_mode=='folder' and getattr(self,'_batch_rename',None) and not self._force_restart:
            self._batch_try_rename(p,raw,chunks,key_records,model)
        self._batch_rename=None
        if damage_noticed(DATA_DIR/TRANSLATION_DB_NAME):
            self._repair_translation_db()   # no worker runs at this moment (v2.7.0)
        self.worker=self._make_worker(p,raw,chunks,key_records,model)
        if self.input_mode=='single' and not self._force_restart:
            note=resume_work.get('translation') or {}
            if note.get('source_sha')==hashlib.sha256(raw).hexdigest() and resume_work._same(note.get('path'),str(p)):
                self.worker.expected_job_uid=str(note.get('job_uid') or '')
        elif self.input_mode=='folder' and not self._force_restart:
            note=resume_work.get('translation') or {}
            if resume_work._same(note.get('root'),str(self.batch_root)):
                self.worker.expected_job_uid=resume_work.folder_binding(note,p,hashlib.sha256(raw).hexdigest())
        if hasattr(self.worker,'job_bound'):
            self.worker.job_bound.connect(self._on_job_bound)
        if self.input_mode=='folder' and getattr(self,'_batch_job_terms',None) is not None and not self._force_restart:
            self._batch_keep_previous(self.worker,raw)
        if self.input_mode=='folder':
            self._seed_file_workspace(p,raw)
        self.worker.progress.connect(self.on_progress); self.worker.failed.connect(self.on_failed); self.worker.paused.connect(self.on_paused); self.worker.finished_ok.connect(self.on_finished)
        self.worker.result_ready.connect(self.on_result_ready); self.worker.finished.connect(self._worker_thread_finished); self.worker.key_disabled.connect(self.on_key_disabled); self.worker.issue.connect(self.on_worker_issue); self.worker.api_state.connect(self.on_api_state)
        if hasattr(self.worker,'chunk_translated'): self.worker.chunk_translated.connect(self.on_chunk_translated)
        self._live_started=False
        if self._user_paused and hasattr(self.worker,'pause'):
            self.worker.pause()   # folder run paused between files: the next file waits too
        self.pause_btn.setEnabled(True)
        self.worker.start()
        note=self._address_note()
        if note: self.on_worker_issue(note)

    def _on_job_bound(self, uid, sha, path):
        if self.input_mode=='single' and self.source_path and resume_work._same(str(self.source_path),path):
            self._resume_force_fresh=False
            resume_work.update('translation',{'kind':'single','path':path,'source_sha':sha},
                               job_uid=uid,fresh_start=False)
        elif self.input_mode=='folder' and self.batch_root:
            resume_work.bind_folder_job(self.batch_root,path,sha,uid)

    def on_worker_issue(self,message):
        label=(self.source_path.name+' · ') if self.source_path else ''
        self.error_view.appendPlainText(f'[{time.strftime("%H:%M:%S")}] • '+label+str(message))
        self.error_view.verticalScrollBar().setValue(self.error_view.verticalScrollBar().maximum())

    def on_api_state(self,message):
        self.api_runtime_label.setText('API 상태 · '+message)

    LIVE_HEADER='[진행 중인 번역 · 새로 번역된 부분이 차례로 표시됩니다 · 끝나면 전체 결과로 바뀝니다]'

    def on_chunk_translated(self, position: int, total: int, text: str):
        """Show each finished chunk's Korean right away under 번역 결과 (진행 중)."""
        raw=text or ''
        block=raw.strip()
        if not block: return
        # v2.7.9.6: the gap before this chunk is the one the previous chunk ended with
        # (one line break or a blank line, as in the source); the first chunk gets a blank line.
        gap=getattr(self,'_live_gap',2) if getattr(self,'_live_started',False) else 2
        tail=raw[len(raw.rstrip('\n')):] if raw.endswith('\n') else ''
        self._live_gap=max(1,min(3,tail.count('\n'))) if tail else 2   # v2.7.9.8: up to two blank lines, as saved
        if not getattr(self,'_live_started',False):
            self._live_started=True
            head=self.LIVE_HEADER+(f'\n── {self.source_path.name} ──' if self.input_mode=='folder' and self.source_path else '')
            # 작품 개요 on: the same 간략 요약 the saved file starts with (v2.7.4).
            try:
                from ..book_overview import summary_block
                from ..book_overview import RESULT_PENDING
                wk=self.worker
                src_s=wk.source_info() if hasattr(wk,'source_info') else ''
                block_s=(summary_block(getattr(wk,'book_overview','') or '',(src_s+'\n' if src_s else '')+RESULT_PENDING,source_name=(wk.source_path.name if getattr(wk,'source_path',None) else ''))
                         if getattr(wk,'content_kind','novel')=='novel' else '')
            except Exception:
                block_s=''
            if block_s: head+='\n\n'+block_s
            self._result_text=head; self._live_view=True      # one file at a time, in a folder too (v2.9.0.1)
            if self._preview_mode=='result' and self._view_file is None:
                self._preview_loading=True; self.preview.setPlainText(self._result_text); self._preview_loading=False
        self._result_text+='\n'*gap+block
        self._live_view=True; self._update_result_buttons()
        if self._view_file is not None: return      # another file is on screen: nothing is mixed into it
        if self._preview_mode=='result':
            sb=self.preview.verticalScrollBar(); follow=sb.value()>=sb.maximum()-4
            self._preview_loading=True; self.preview.appendPlainText('\n'*(gap-1)+block); self._preview_loading=False
            if follow: sb.setValue(sb.maximum())
        elif self.input_mode=='folder' and self.tabs.currentWidget() is self.preview_tab and not getattr(self,'_batch_live_shown',False):
            # Once per run the live translation comes up by itself; after that [원문] / [번역 결과]
            # stay where the user put them (원문 = the file being translated now).
            self._batch_live_shown=True; self._show_preview('result')

    def _link_result_for_refinement(self, path):
        """Remember the speech table and glossary this result was translated with, so
        Korean refinement of the result can use them instead of a fresh guess."""
        if not path or not self.worker:
            return
        try:
            from ..refinement_links import record_translation
            from ..textio import read_txt
            text,_=read_txt(Path(path))
            try: sha=self._source_sha()
            except Exception: sha=''
            record_translation(path,text,getattr(self.worker,'speech_table',None),
                               getattr(self.worker,'terms',None),
                               Path(str(self.source_path)).name if self.source_path else '',
                               source_sha=sha, job_uid=getattr(self.worker,'job_uid',''))
        except Exception:
            pass

    def on_result_ready(self,status,path,failed_count):
        self._last_worker_status=status
        if status in ('completed','partial'): self._grow_common_terms(); self._log_style_check(path,status)
        self._last_leftover=int(getattr(self.worker,'leftover_count',0) or 0) if status in ('completed','partial') else 0
        self._last_failed=int(failed_count or 0)
        # Everything still unresolved decides the automatic retry; _last_leftover is what is shown (v2.9.0.2).
        self._last_retry_left=max(self._last_leftover,int(getattr(self.worker,'retry_left',0) or 0)) if status in ('completed','partial') else 0
        self._last_leftover_detail=str(getattr(self.worker,'leftover_detail','') or '') if self._last_leftover else ''
        self._last_check_incomplete=bool(getattr(self.worker,'_phase8_check_incomplete',False)) if status in ('completed','partial') else False
        if self.input_mode=='folder' and self.source_path and status in ('completed','partial'):
            key=str(self.source_path)
            self.__dict__.setdefault('_batch_left_details',{})[key]=self._last_leftover_detail
            self.__dict__.setdefault('_batch_check_incomplete',{})[key]=bool(getattr(self.worker,'_phase8_check_incomplete',False))
        self._link_result_for_refinement(path)
        if self.input_mode=='folder' and self.source_path and status in ('completed','partial'):
            # Same rule as a single file: the untranslated parts are tried again
            # automatically (up to AUTO_RETRY_ROUNDS, only while they keep shrinking)
            # before the queue moves on; only what is still left is reported at the end.
            key=str(self.source_path)
            remaining=self._last_failed+self._last_retry_left
            rounds=self._batch_rounds.get(key,0); prev=self._batch_prev.get(key)
            if remaining and rounds<self.AUTO_RETRY_ROUNDS and (prev is None or remaining<prev):
                self._batch_retry_pending=True   # run again in _worker_thread_finished, before moving on
                self._batch_rounds[key]=rounds+1; self._batch_prev[key]=remaining
            elif self._last_failed or self._last_leftover:
                stalled=bool(rounds and prev is not None and remaining>=prev)
                self._batch_left[key]=(self._last_failed,self._last_leftover,rounds,stalled)
            else:
                self._batch_left.pop(key,None)
        if path:
            try:
                self._set_result(Path(path).read_text(encoding='utf-8-sig'))
                if self._paste_active and self.input_mode=='single':
                    self.tabs.setCurrentWidget(self.preview_tab); self._show_preview('result')
            except Exception:
                pass
        if self.source_path:
            label='완료' if status=='completed' else ('사용자 중지 · 부분 저장' if status=='stopped' else ('안전 일시정지 · 부분 저장' if status=='paused' else f'부분 완료 · 미완료 {failed_count}'))
            self.batch_results[str(self.source_path)]=(label,path,failed_count); self.last_result_path=Path(path); self.open_result.setEnabled(True); self.cleanreader_btn.setEnabled(True); self._refresh_job_table()
            if status!='completed':
                legacy=translation_sibling(path,'.failed') or Path(path).with_name(Path(path).stem.replace('.ko.partial','')+'.ko.failed.txt')
                try:
                    # The worker hands over the list (no .ko.failed.txt any more); an older
                    # build's file is read only if the worker has none.
                    detail=getattr(self.worker,'pending_report','') or legacy.read_text(encoding='utf-8-sig')
                    extra=getattr(self.worker,'leftover_report','') if self._last_leftover else ''
                    if extra: detail=detail.rstrip('\n')+'\n\n'+extra
                    if self.input_mode=='folder':
                        # Folder: one list per file, kept for the whole run (not overwritten).
                        self._batch_pending_reports[str(self.source_path)]=detail
                        self._show_batch_pending()
                    else:
                        self.pending_view.setPlainText(detail)
                    pend=getattr(self.worker,'pending_text',None)
                    self.on_worker_issue((pend(int(failed_count or 0)) if callable(pend) else f'미완료 {failed_count}개')+' · 상세 목록은 미완료 목록 탭에서 확인')
                except Exception:
                    if not self.error_view.toPlainText().strip(): self.error_view.setPlainText(f'미완료 청크 {failed_count}개. 자세한 오류 목록은 결과 폴더를 확인하세요.')
            elif self.input_mode=='folder':
                # All chunks finished. Paragraphs that still hold Han / kana / a stray Latin
                # fragment are listed with their place (v2.6.11: the list used to go empty while
                # the log said parts were left); a file with none drops its list.
                left_report=getattr(self.worker,'leftover_report','') if self._last_leftover else ''
                if left_report:
                    self._batch_pending_reports[str(self.source_path)]=left_report; self._show_batch_pending()
                elif self._batch_pending_reports.pop(str(self.source_path),None) is not None:
                    self._show_batch_pending()   # a retry finished this file: its list goes
            else:
                left_report=getattr(self.worker,'leftover_report','') if self._last_leftover else ''
                self.pending_view.setPlainText(left_report)
            if self.input_mode=='folder' and not self._batch_retry_pending and status not in {'paused'} and not should_continue_after_result(self.batch_relation.currentData(),status):
                # Continuous-volume queues must not advance across a missing section.
                # Paused/stopped states already request a stop elsewhere; this also
                # covers a content-specific PARTIAL result that otherwise looks like
                # a normally finished worker thread.
                self.batch_context=''
                self._stop_batch=True
                if status=='partial':
                    self.status.setText('연속 작품 · 현재 파일 부분 완료 · 다음 파일 진행 중지')

    def on_progress(self,done,total,msg):
        self.progress.setRange(0,total); self.progress.setValue(done)
        self._prog=(done,total)
        self._note_recent_progress(done,total)
        if self._prog_start is None and msg!='저장된 번역 사용':
            self._prog_start=max(0.0,self._job_fraction()-(1.0/total if total else 0.0))   # resumed jobs: skip the already-done part
        prefix=f'파일 {self.batch_index+1}/{len(self.batch_files)} · ' if self.input_mode=='folder' and self.batch_files else ''
        self.status.setText(f'{prefix}{done:,}/{total:,} 청크 · {msg}')

    def on_paused(self,msg,user_requested):
        self.on_worker_issue(('사용자 중지 · ' if user_requested else '⏸ 일시정지 · ')+msg)
        self.start.setText('작업 정리 중…'); self.start.setEnabled(False)
        if user_requested:
            self._stop_batch=True
            self.status.setText('사용자 중지 · 부분 결과 저장됨')
            self.api_runtime_label.setText('API 상태 · 중지됨 · 늦은 응답은 반영하지 않음')
            return
        # Never block on a dialog: decide (auto-resume / skip) once the thread has finished.
        self._pending_pause=str(getattr(self.worker,'pause_kind','') or 'TRANSIENT')
        self.status.setText('일시정지 · 부분 결과 저장됨 · 자동 처리 준비 중')
        self.api_runtime_label.setText('API 상태 · 일시정지 · '+self._pending_pause)

    def on_failed(self,msg):
        self.on_worker_issue('작업 오류 · '+msg)
        self.start.setText('작업 정리 중…'); self.start.setEnabled(False)
        if self.input_mode=='folder':
            if self.source_path: self.batch_results[str(self.source_path)]=('오류 · 건너뜀',msg[:200],1); self._refresh_job_table()
            self._pending_pause='ERROR'; self.status.setText('작업 오류 · 이 파일을 건너뛰고 다음 파일로 진행합니다')
            return
        self._stop_batch=True; self.status.setText('작업 오류')
        QMessageBox.warning(self,'번역 오류',msg+'\n\n완료된 내용은 저장되어 있습니다. 같은 작업을 다시 시작하면 이어서 진행합니다.')

    def _whole_job_report(self,msg,rounds):
        """v2.7.6: after automatic retry rounds the window shows the figures of the main run
        (the whole book), not those of the last small retry, and says how many retries followed."""
        main=getattr(self,'_main_report','') or ''; self._main_report=''
        if not rounds or not main: return msg
        key='처리 공급자'
        if key not in msg or key not in main: return msg
        head=msg[:msg.index(key)]; tail=main[main.index(key):].rstrip()
        return head+tail+f'\n(본문 번역 기준 · 이후 남은 문단 자동 재시도 {rounds}회)'

    def on_finished(self,msg):
        if self.input_mode=='single':
            self._completion_message=msg
            if self._last_worker_status=='completed':
                self.status.setText('번역 완료 · 작업 정리 중…')
            else:
                self.status.setText('부분 완료 · 미완료 항목 있음 · 작업 정리 중…')
            self.start.setEnabled(False)
        # Folder mode advances only after QThread has fully finished (_worker_thread_finished).

    def _add_batch_usage(self, worker):
        """Folder runs: add each worker's (each file, each auto-resume) usage to one total."""
        if self.input_mode!='folder' or not hasattr(worker,'usage_totals'):
            return
        acc=getattr(self,'_batch_usage',None)
        if acc is None: acc=self._batch_usage={}
        for pid,row in (worker.usage_totals or {}).items():
            t=acc.setdefault(pid,{'requests':0,'failed':0,'input':0,'output':0,'cost':0.0,'wasted':0.0,'unknown':False})
            t['requests']+=row.get('requests',0); t['failed']+=row.get('failed',0); t['input']+=row.get('input',0); t['output']+=row.get('output',0)
            try:
                cost=worker._cost(dict(row,provider=pid)); fail=worker._cost(dict(row,provider=pid),True)
            except Exception:
                cost=fail=None
            if cost is None: t['unknown']=True
            else: t['cost']+=cost; t['wasted']+=fail or 0.0

    def _batch_usage_lines(self) -> list[str]:
        acc=getattr(self,'_batch_usage',None) or {}
        if not acc: return []
        names={'gemini':'Gemini','openai':'OpenAI','local':'로컬 LLM'}
        total=sum(t['cost'] for t in acc.values()); wasted=sum(t['wasted'] for t in acc.values())
        unknown=any(t['unknown'] for pid,t in acc.items() if pid!='local')
        lines=[f'폴더 전체 추정 비용: 약 ${total:.3f}'+(f' (그중 재시도·확인 요청 ${wasted:.3f})' if wasted else '')+(' + 요금표 없는 모델 별도' if unknown else '')]
        for pid,t in acc.items():
            cost='무료' if pid=='local' else ('요금표 없음' if t['unknown'] else f"약 ${t['cost']:.3f}")
            lines.append(f"  {names.get(pid,pid)}: 요청 {t['requests']:,}회{f"(재시도·확인 {t['failed']:,}회 포함)" if t['failed'] else ''} · 입력 {t['input']:,} · 출력 {t['output']:,} 토큰 · {cost}")
        return lines

    def _worker_thread_finished(self):
        try: self._add_batch_usage(self.sender() or self.worker)
        except Exception: pass
        try: self._eta_keep_history(self.sender() or self.worker)
        except Exception: pass
        if self._close_after_worker:
            self._close_after_worker=False; self._set_running_ui(False); self.close(); return
        if self._pending_pause and not self._stop_batch:
            kind=self._pending_pause; self._pending_pause=''
            self._handle_unattended_pause(kind); return
        self._pending_pause=''
        if self._stop_batch:
            self._back_to_idle()
            if self._last_worker_status=='stopped':self.status.setText(f'중지 완료 · 부분 결과 저장됨 · 경과 {self._human_duration(self._last_job_seconds or 0)} · 다시 시작하면 이어서 진행')
            return
        if self.input_mode=='single':
            status=self._last_worker_status
            left=status in ('completed','partial') and (status=='partial' or self._last_retry_left)
            remaining=int(self._last_failed or 0)+int(self._last_retry_left or 0)
            prev=getattr(self,'_retry_prev_remaining',None)
            retry=bool(self._completion_message and left and self._retry_rounds<self.AUTO_RETRY_ROUNDS
                       and (prev is None or remaining<prev))
            # What comes next is known before the PC is released: a retry round or the 재정비
            # 자동 시작 window takes over at once, so the PC stays awake through the hand-over.
            refine_next=bool(not retry and self._completion_message and self._auto_refine_wanted()
                             and self._auto_refine_target()[0] is not None)
            self._back_to_idle(keep_awake=retry or refine_next)
            took=self._human_duration(self._last_job_seconds or 0)
            if retry:
                # No dialog: the untranslated parts are tried again at once, in the same log,
                # and the clock goes on, so the main run and its retries read as one job.
                if self._retry_rounds==0: self._main_report=self._completion_message   # v2.7.6: the book's own figures
                self._retry_rounds+=1; self._retry_prev_remaining=remaining
                self._completion_message=''; self._last_worker_status=''
                head='본문 번역 끝' if self._retry_rounds==1 else '재시도 끝'
                self.on_worker_issue(f'↻ {head} · 미번역 '+self._untranslated_summary().replace('\n',' ').replace('· ','',1)
                                     +f' · 남은 부분만 이어서 자동으로 다시 번역 ({self._retry_rounds}/{self.AUTO_RETRY_ROUNDS}회) · 지금까지 {took}')
                self._auto_retrying=True
                QTimer.singleShot(0,self._start_retry_round)
                return
            rounds=self._retry_rounds; self._retry_rounds=0; self._retry_prev_remaining=None
            self.on_worker_issue(f'작업 끝 · 걸린 시간 {took}'+(f' (본문 번역 + 미번역 재시도 {rounds}회 포함)' if rounds else ''))
            if self._completion_message:
                # The translation reached its end; a refinement that starts now keeps its own note.
                self._clear_unfinished()
                msg=self._whole_job_report(self._completion_message,rounds)+f'\n걸린 시간: {took}'; self._completion_message=''
                self._last_worker_status=''
                if self._auto_refine_wanted():
                    # No completion window and no shutdown question now: the refinement starts at
                    # once and asks about the PC after its own result is saved.
                    target,why=self._auto_refine_target()
                    if target is not None:
                        if not refine_next: self._apply_sleep_prevention(True)   # (found only now)
                        if left:
                            self.on_worker_issue('미번역 남음 · '+self._untranslated_summary().replace('\n',' ').replace('· ','',1)
                                                 +' · 결과 TXT에는 원문 그대로 들어 있고 재정비는 그대로 진행합니다'
                                                 +' (나중에 번역을 마치고 다시 재정비하면 새로 번역된 문단만 다듬음)')
                        self.on_worker_issue('번역 완료 → 한국어 소설 재정비를 자동으로 시작합니다 · '+target.name)
                        QTimer.singleShot(0,lambda p=target,n=f'번역 걸린 시간 {took}':self._start_auto_refinement(p,n))
                        return
                    self.on_worker_issue('재정비 자동 시작 건너뜀 · '+why)
                    msg+=f'\n\n재정비 자동 시작 건너뜀 · {why}'
                if left and not int(self._last_failed or 0):
                    # Every paragraph is translated; only a few still hold Han / kana / a stray
                    # Latin fragment after the automatic retries. Not "press 다시 시작" (that only
                    # sent the same paragraphs again and again): the places are listed instead (v2.6.11).
                    self.on_worker_issue('번역 완료 · 확인할 곳 '+self._untranslated_summary().replace('\n',' ').replace('· ','',1)
                                         +' · 자동 재시도 뒤에도 그대로라 위치를 미완료 목록 탭에 적었습니다 (문맥상 맞으면 그대로 두어도 됨)')
                    text=('번역 결과를 저장했습니다. 모든 문단이 번역되었습니다.\n'+self._untranslated_summary()
                          +'\n\n자동으로 다시 번역해도 그대로 남은 곳이라, 위치(문단 번호 · 앞뒤 글)를 미완료 목록 탭에 적었습니다.'
                          +'\n결과 파일에서 찾아 확인하고, 문맥상 맞는 표기면 그대로 두어도 됩니다.\n\n'+msg)
                    if self._offer_shutdown('번역 완료 · 확인할 곳 있음', text): return
                    self._finish_notice('번역 완료 · 확인할 곳 있음',text)
                elif left:
                    why=('자동 재시도로도 줄지 않아 멈췄습니다(같은 엔진이 계속 막는 부분일 수 있음). ' if rounds and prev is not None and remaining>=prev
                         else f'자동 재시도 {rounds}회 뒤에도 남았습니다. ' if rounds else '')
                    self.on_worker_issue('미번역 남음 · '+self._untranslated_summary().replace('\n',' ').replace('· ','',1)
                                         +' · '+why+'[번역 시작 / 계속]으로 다시 시도할 수 있고, API 설정에서 다른 엔진을 켜 두면 더 잘 됩니다')
                    text=('번역 결과를 저장했지만 번역되지 않은 부분이 남아 있습니다.\n'+self._untranslated_summary()+'\n\n'+why
                          +'[번역 시작 / 계속]을 누르면 남은 부분만 다시 시도합니다.\n\n'+msg)
                    if self._offer_shutdown('번역 완료 · 일부 남음', text): return
                    self._finish_notice('번역 완료 · 일부 남음',text)
                else:
                    title='번역 저장 완료 · 검증 미완료' if getattr(self,'_last_check_incomplete',False) else '번역 완료'
                    if self._offer_shutdown(title, f'번역 결과를 저장했습니다.\n{msg}'): return
                    self._finish_notice(title,f'번역 결과를 저장했습니다.\n{msg}')
            return
        if self.input_mode=='folder':
            if self._batch_retry_pending and self.source_path:
                self._batch_retry_pending=False
                key=str(self.source_path); n=self._batch_rounds.get(key,1)
                head='본문 번역 끝' if n==1 else '재시도 끝'
                self.on_worker_issue(f'↻ {head} · 미번역 '+self._untranslated_summary().replace('\n',' ').replace('· ','',1)
                                     +f' · 남은 부분만 이어서 자동으로 다시 번역 ({n}/{self.AUTO_RETRY_ROUNDS}회)')
                QTimer.singleShot(0,self._retry_batch_file); return
            if self.batch_relation.currentData()=='continuous' and self.worker:
                current=self.batch_results.get(str(self.source_path),('', '', 0))[0] if self.source_path else ''
                self.batch_context=self.worker.final_context if (current=='완료' or current.startswith('부분 완료')) else ''
            else:self.batch_context=''
            if self._auto_refine_wanted() and self.source_path:
                current=self.batch_results.get(str(self.source_path),('', '', 0))[0]
                if current=='완료' or current.startswith('부분 완료'):
                    # 재정비 자동 시작 (v2.6.7): this file is refined before the next one starts.
                    QTimer.singleShot(0,lambda p=self.source_path:self._refine_batch_file_then_next(p)); return
            self._next_batch_file()

    def _next_batch_file(self):
        self.batch_index+=1; QTimer.singleShot(0,lambda:self._start_next_batch_file(self._enabled_keys(),self._selected_model_id()))

    def _refine_batch_file_then_next(self, source):
        """Folder run with 재정비 자동 시작: refine the file that just finished in its own window
        (it starts and closes by itself), then go on with the next file. An unfinished result
        is skipped with one log line; a user stop in the window ends the folder run."""
        if self._stop_batch:
            self._next_batch_file(); return
        target,why=self._auto_refine_target()
        name=Path(source).name
        if target is None:
            self.on_worker_issue(f'재정비 건너뜀 · {name} · {why}')
            self._batch_refine[str(source)]=f'건너뜀 · {why}'
            self._next_batch_file(); return
        if self.worker is not None and self.worker.isRunning():
            self.worker.wait(10000)
        self.on_worker_issue(f'번역 완료 → 한국어 소설 재정비를 자동으로 시작합니다 · {target.name} (끝나면 다음 파일로)')
        from .refinement_run_dialog import RefinementRunDialog
        dlg=RefinementRunDialog(self, auto_source=target, auto_note=f'폴더 파일 {self.batch_index+1:,}/{len(self.batch_files):,}', batch=True)
        try:
            self._run_refinement_window(dlg)
            outcome,detail=getattr(dlg,'auto_outcome',('',''))
        finally:
            self._apply_sleep_prevention(True)      # the window released it when its run ended
        label={'completed':'완료','skipped':'건너뜀','failed':'오류','stopped':'사용자 중지'}.get(outcome,'시작하지 않음')
        self._batch_refine[str(source)]=label+(f' · {detail}' if detail and outcome!='completed' else '')
        self.on_worker_issue(f'재정비 {label} · {name}'+(f' · {detail}' if detail and outcome!='completed' else ''))
        if outcome=='stopped':
            self._stop_batch=True
            self.on_worker_issue('재정비 창에서 중지 · 폴더 번역도 여기서 멈춥니다 (다시 시작하면 이어서 진행)')
            self._start_next_batch_file(); return
        self._next_batch_file()

    AUTO_RETRY_ROUNDS = 2   # automatic retries of the untranslated parts after the main run (single file and each folder file)

    def _reset_batch_retry_state(self):
        """Folder run: per-file automatic retry rounds, and what is still left at the end."""
        self._batch_rounds={}; self._batch_prev={}; self._batch_left={}; self._batch_pending_reports={}
        self._batch_refine={}; self._batch_left_details={}; self._batch_check_incomplete={}

    def _retry_batch_file(self):
        """Run the same folder file again; finished chunks come from its saved job, so only
        the untranslated parts are requested. A forced restart chosen for the whole run must
        not wipe the file's own first pass, so it is off for this one start only."""
        if self._stop_batch: return
        forced=self._force_restart; self._force_restart=False
        try: self._start_next_batch_file(self._enabled_keys(),self._selected_model_id())
        finally: self._force_restart=forced

    def _show_batch_pending(self):
        """Folder run: the unfinished lists of every file, each under its file name."""
        parts=[]
        for p in self.batch_files:
            detail=self._batch_pending_reports.get(str(p))
            if not detail: continue
            try: name=str(p.relative_to(self.batch_root))
            except Exception: name=p.name
            parts.append(f'── {name} ──\n'+detail.strip())
        self.pending_view.setPlainText('\n\n'.join(parts))

    def _untranslated_summary(self) -> str:
        parts=[]
        if self._last_failed: parts.append(f'· 원문으로 남은 부분이 있는 청크 {self._last_failed:,}개')
        if self._last_leftover: parts.append('· 번역 정비 미해결 '+(getattr(self,'_last_leftover_detail','') or f'{self._last_leftover:,}항목'))
        return '\n'.join(parts)

    def _unattended_cfg(self) -> dict:
        try: cfg=dict(load_json(CONFIG_DIR/'app.json').get('unattended') or {})
        except Exception: cfg={}
        return {'auto_resume':bool(cfg.get('auto_resume',True)),
                'wait':{'RATE_LIMIT':int(cfg.get('rate_limit_wait_seconds',60)),'TRANSIENT':int(cfg.get('network_wait_seconds',120)),
                        'QUOTA':int(cfg.get('quota_wait_seconds',900))},
                'max':max(1,int(cfg.get('max_auto_resumes_per_file',40)))}

    def _handle_unattended_pause(self, kind: str):
        """Keep going without anyone at the keyboard.

        Waiting fixes quota/rate/network pauses, so the same file is resumed after a
        countdown. Settings problems (bad model, no usable key) do not go away by
        waiting: in folder mode that file is skipped and the queue moves on.
        """
        cfg=self._unattended_cfg(); key=str(self.source_path); done=self._auto_resumes.get(key,0)
        waitable=kind in cfg['wait']
        if cfg['auto_resume'] and waitable and done<cfg['max']:
            self._auto_resumes[key]=done+1
            names={'RATE_LIMIT':'속도 제한','QUOTA':'한도 소진','TRANSIENT':'네트워크/응답 오류'}
            self._resume_reason=f"{names.get(kind,kind)} · 자동 재개 {done+1}/{cfg['max']}회째"
            self._resume_left=cfg['wait'][kind]
            self.on_worker_issue(f"⏳ {self._resume_reason} · {self._resume_left//60}분 {self._resume_left%60}초 뒤 같은 파일을 이어서 번역합니다")
            self.start.setText('자동 재개 취소'); self.start.setEnabled(True)
            self._resume_tick(initial=True); self._resume_timer.start(); return
        if self.input_mode=='folder':
            label={'FATAL':'설정 오류','AUTH':'키 오류','ERROR':'작업 오류'}.get(kind,kind)
            if self.source_path:
                prev=self.batch_results.get(str(self.source_path),('','',1))
                self.batch_results[str(self.source_path)]=(f'오류 · 건너뜀 ({label})',prev[1],1); self._refresh_job_table()
            self.on_worker_issue(f'⏭ {self.source_path.name if self.source_path else ""} · {label} · 이 파일은 건너뛰고 다음 파일로 진행합니다 (완료분은 저장됨)')
            self.batch_context=''; self.batch_index+=1
            QTimer.singleShot(0,lambda:self._start_next_batch_file(self._enabled_keys(),self._selected_model_id())); return
        # Single file and nothing more to try: finish with an explanation.
        self._back_to_idle()
        self.status.setText('일시정지 · 부분 결과 저장됨')
        QMessageBox.warning(self,'번역 일시정지',f'{kind} 오류로 더 진행할 수 없습니다. API 설정(키·모델)을 확인한 뒤 같은 작업을 다시 시작하면 이어서 진행합니다.')

    def _resume_tick(self, initial: bool=False):
        if not initial:
            self._resume_left-=1
        if self._resume_left<=0:
            self._resume_timer.stop(); self._resume_same_file(); return
        m,s=divmod(self._resume_left,60)
        self.status.setText(f'자동 재개까지 {m}:{s:02d} · {self._resume_reason}')
        self.api_runtime_label.setText(f'API 상태 · 대기 중 · {self._resume_reason}')

    def _resume_same_file(self):
        self.on_worker_issue('▶ 자동 재개 · 같은 파일을 이어서 번역합니다')
        # Off for this one file only: the files after it still start over when the run is a
        # [처음부터 다시] run (same as _retry_batch_file).
        forced=self._force_restart; self._force_restart=False
        if self.input_mode=='folder':
            try: self._start_next_batch_file(self._enabled_keys(),self._selected_model_id())
            finally: self._force_restart=forced
        else:
            self._start_one_worker(self.source_path,self.source_bytes,self.source_text,self.chunks,self._enabled_keys(),self._selected_model_id())

    def _cancel_auto_resume(self):
        self._resume_timer.stop(); self._resume_left=0; self._stop_batch=True
        self._back_to_idle()
        self.status.setText('자동 재개 취소 · 부분 결과 저장됨 · 다시 시작하면 이어서 진행')
        self.on_worker_issue('자동 재개를 취소했습니다.')

    def _finish_batch_summary(self):
        self._clear_unfinished()      # the whole folder (and its refinements) reached its end
        outroot=self._default_output_dir() or (DATA_DIR/'exports'); outroot.mkdir(parents=True,exist_ok=True)
        lines=['야문 Novel Translator 폴더 번역 요약',f'원본 폴더: {self.batch_root}',f'결과 폴더: {outroot}',f'원문 언어: {self.pm.active.display_name}',f'폴더 파일 관계: {self.batch_relation.currentText()}','']
        completed=partial=failed=0
        for p in self.batch_files:
            st,path,n=self.batch_results.get(str(p),('미처리','',1))
            if st=='완료':completed+=1
            elif st.startswith('부분 완료'):partial+=1
            else:failed+=1
            try: rel=p.relative_to(self.batch_root)
            except Exception: rel=p.name
            lines.append(f'{st}\t{rel}\t{path}'+(('\t'+self._batch_left_note(p)) if str(p) in self._batch_left else '')+('\t최종 문단 자리 검증 미완료' if getattr(self,'_batch_check_incomplete',{}).get(str(p)) else ''))
        lines += ['',f'완료 {completed}개 · 부분 완료 {partial}개 · 오류/미처리 {failed}개']
        left_files=[p for p in self.batch_files if str(p) in self._batch_left]
        # Files with paragraphs still in the source language, and files that are fully translated
        # but have a few places to check (Han / kana / a stray Latin fragment) - v2.6.11.
        src_left=[p for p in left_files if self._batch_left[str(p)][0]]
        mark_left=[p for p in left_files if not self._batch_left[str(p)][0]]
        if src_left:
            lines += [f'자동 재시도 뒤에도 번역되지 않은 부분이 남은 파일 {len(src_left)}개 · 남은 부분은 결과 파일에 원문 그대로 들어 있습니다',
                      '[번역 시작 / 계속]으로 같은 폴더를 다시 시작하면 남은 부분만 다시 번역합니다(API 설정에서 다른 엔진을 켜 두면 더 잘 됩니다)']
        if mark_left:
            lines += [f'번역 저장 후 정비 미해결 항목이 남은 파일 {len(mark_left)}개 · 자동으로 다시 번역해도 그대로라 아래에 위치를 적었습니다(문맥상 맞으면 그대로 두어도 됨)']
        took=self._human_duration(self._job_elapsed())
        lines += [f'걸린 시간: {took} (일시정지 시간 제외)']
        usage=self._batch_usage_lines()
        if usage: lines += ['']+usage
        notes=getattr(self,'_batch_notes',{}) or {}
        if notes:
            lines += ['','파일별 확정 용어집·인물 말투표 (새 파일은 추출·생성, 번역하던 파일은 그때 쓴 용어집 그대로)']
            for p in self.batch_files:
                if str(p) not in notes: continue
                try: rel=p.relative_to(self.batch_root)
                except Exception: rel=p.name
                lines.append(f'{rel}\t{notes[str(p)]}')
        refined=getattr(self,'_batch_refine',{}) or {}
        if refined:
            lines += ['','파일별 한국어 소설 재정비 (재정비 자동 시작)']
            for p in self.batch_files:
                if str(p) not in refined: continue
                try: rel=p.relative_to(self.batch_root)
                except Exception: rel=p.name
                lines.append(f'{rel}\t{refined[str(p)]}')
        if left_files:
            lines += ['','남은 곳 상세 (청크 번호 · 문단 번호 P······ · 남은 글자 · 앞뒤 글)']
            for p in left_files:
                try: rel=p.relative_to(self.batch_root)
                except Exception: rel=p.name
                rows=[l for l in (self._batch_pending_reports.get(str(p)) or '').splitlines() if l.startswith(('청크 ', '아직 번역 전 '))]
                lines += ['',f'── {rel} ──']+(rows or [self._batch_left_note(p)])
        summary=outroot/'번역_요약.txt'; keep_summary_aside(summary)
        atomic_write_text(summary,'\n'.join(map(str,lines))+'\n'); self.last_result_path=summary; self.open_result.setEnabled(True); self.cleanreader_btn.setEnabled(True)
        self.start.setText('번역 시작 / 계속'); self.start.setEnabled(True); self._set_running_ui(False); self._force_restart=False; self.status.setText(f'폴더 번역 완료 · 완료 {completed} · 부분 {partial} · 오류 {failed} · 걸린 시간 {took}')
        if left_files and not src_left:
            # Every file is fully translated; only places to check are left (v2.6.11): no
            # "press 다시 시작" - that just sent the same paragraphs again.
            names='\n'.join(f'· {p.name} · {self._batch_left_note(p)}' for p in mark_left[:8])+(f'\n· … 외 {len(mark_left)-8}개' if len(mark_left)>8 else '')
            self.error_view.appendPlainText(f'[{time.strftime("%H:%M:%S")}] • 폴더 번역 끝 · 모든 문단 번역됨 · 확인할 곳이 남은 파일 {len(mark_left)}개 · 위치는 미완료 목록 탭과 번역_요약.txt')
            text=(f'{self._count_kinds(self.batch_files)} 순차 처리가 끝났습니다.\n완료 {completed} · 부분 완료 {partial} · 오류/미처리 {failed}\n걸린 시간: {took}'+(('\n'+usage[0]) if usage else '')
                +f'\n\n모든 청크가 저장되었습니다. 자동 정비 후에도 확인할 항목이 남은 파일:\n{names}'
                +'\n\n위치(문단 번호 · 앞뒤 글)는 미완료 목록 탭과 요약 파일에 있습니다. 문맥상 맞는 표기면 그대로 두어도 됩니다.'
                +f'\n\n요약: {summary}')
            if self._offer_shutdown('폴더 번역 완료 · 확인할 곳 있음', text): return
            self._finish_notice('폴더 번역 완료 · 확인할 곳 있음',text)
        elif left_files:
            names='\n'.join(f'· {p.name} · {self._batch_left_note(p)}' for p in left_files[:8])+(f'\n· … 외 {len(left_files)-8}개' if len(left_files)>8 else '')
            self.error_view.appendPlainText(f'[{time.strftime("%H:%M:%S")}] • 폴더 번역 끝 · 미번역 남음 · 자동 재시도 뒤에도 남은 파일 {len(left_files)}개 · 상세는 미완료 목록 탭과 번역_요약.txt')
            text=(f'{self._count_kinds(self.batch_files)} 순차 처리가 끝났습니다.\n완료 {completed} · 부분 완료 {partial} · 오류/미처리 {failed}\n걸린 시간: {took}'+(('\n'+usage[0]) if usage else '')
                +f'\n\n자동 재시도 뒤에도 번역되지 않은 부분이 남은 파일:\n{names}\n\n남은 부분은 결과 파일에 원문 그대로 들어 있습니다. [번역 시작 / 계속]을 누르면 남은 부분만 다시 시도합니다.'
                +f'\n\n요약: {summary}')
            if self._offer_shutdown('폴더 번역 완료 · 일부 남음', text): return
            self._finish_notice('폴더 번역 완료 · 일부 남음',text)
        else:
            text=f'{self._count_kinds(self.batch_files)} 순차 처리가 끝났습니다.\n완료 {completed} · 부분 완료 {partial} · 오류/미처리 {failed}\n걸린 시간: {took}'+(('\n'+usage[0]) if usage else '')+f'\n\n요약: {summary}'
            if self._offer_shutdown('폴더 번역 완료', text): return
            self._finish_notice('폴더 번역 완료',text)

    def _batch_left_note(self, p) -> str:
        failed,leftover,rounds,stalled=self._batch_left.get(str(p),(0,0,0,False))
        parts=[]
        if failed: parts.append(f'원문으로 남은 부분이 있는 청크 {failed:,}개')
        if leftover: parts.append('번역 정비 미해결 '+(getattr(self,'_batch_left_details',{}).get(str(p)) or f'{leftover:,}항목'))
        why=('자동 재시도로도 줄지 않음' if stalled else f'자동 재시도 {rounds}회 뒤') if rounds else ''
        return '남은 부분: '+' · '.join(parts)+(f' ({why})' if why else '')

    def on_key_disabled(self,provider_id,key_id,reason):
        self.on_worker_issue(f'API 키 비활성 · {provider_id} · {key_id} · {reason}')
        self.api_runtime_label.setText(f'API 상태 · {provider_id} 키 {key_id} 비활성 · {reason}')
        bucket='openai' if provider_id=='openai' else 'gemini'; prefix='OAI' if bucket=='openai' else 'GEM'
        raw=(self.secrets.get(bucket) or {}).get('keys',[]); records=normalize_key_records(raw,prefix); changed=False
        for rec in records:
            if rec.id==key_id: rec.enabled=False; rec.disabled_reason=reason; changed=True; break
        if changed:
            candidate=dict(self.secrets); section=dict(candidate.get(bucket) or {}); section['keys']=[r.to_dict() for r in records]; candidate[bucket]=section
            try:self.secret_store.save(candidate); self.secrets=candidate
            except Exception as e:self.status.setText(f'키 상태 저장 실패 · 번역은 계속됨 ({type(e).__name__})')

    def _offer_shutdown(self, title: str, summary: str, parent=None, log: bool = True) -> bool:
        """A job finished (never a stopped or failed one): when 고급 설정 asks for it, offer to
        shut the PC down in 60 seconds. True when the PC is being shut down (the app closes
        itself first, saving as usual); False shows the usual completion message."""
        if not shutdown_offer_enabled():
            return False
        if log: self.on_worker_issue('PC 종료 확인 · 60초 뒤 종료 예정 (아니오를 누르면 취소)')
        if not ask_shutdown(parent or self, title, summary):
            if log: self.on_worker_issue('PC 종료 취소 · 사용자 선택')
            return False
        if log: self.on_worker_issue('PC 종료 진행 · 작업 상태를 저장하고 프로그램을 닫은 뒤 종료합니다')
        if parent is None or parent is self:
            QTimer.singleShot(0, self._shutdown_now)
        return True

    def _shutdown_now(self):
        """Close the app the normal way (window state, workspace and record cleanup are
        saved in closeEvent), then ask Windows to shut down."""
        self._shutdown_on_close=True
        self.close()

    def closeEvent(self,event):
        if self._extracting():
            # Never destroy an active QThread; cancel remaining work and wait only
            # for the bounded current provider request to return.
            self._close_after_extract=True
            self._term_thread.requestInterruption()
            self.status.setText('자동 분석 취소 요청 · 현재 API 요청 정리 후 종료합니다…')
            event.ignore(); return
        if getattr(self,'_batch_folder',None) is not None and not (self.worker and self.worker.isRunning()):
            self._end_batch_scope()
        self._save_workspace()
        if self._resume_timer.isActive(): self._resume_timer.stop()
        if self.worker and self.worker.isRunning():
            answer=QMessageBox.question(self,'번역 중 종료','번역 작업이 진행 중입니다. 현재 API 요청을 정리한 뒤 안전하게 종료할까요?\n완료된 청크는 이미 저장되어 있습니다.')
            if answer!=QMessageBox.Yes:event.ignore();return
            self._close_after_worker=True; self._stop_batch=True; self.worker.stop(); self.start.setEnabled(False); self.status.setText('종료를 위해 현재 요청 정리 중…'); event.ignore();return
        t=getattr(self,'_local_models_thread',None)
        if t is not None and t.isRunning(): t.wait(10000)   # short local model-list request (a few seconds at most)
        self._stop_db_check(); self._db_guard_timer.stop()
        self._apply_sleep_prevention(False)   # confirmed final close; clear this UI thread's request
        self._save_window_state()
        # The window goes away first (v2.5.7): shrinking a large translation record can take
        # a few seconds, and a window still on screen then looks frozen.
        try:
            from PySide6.QtWidgets import QApplication
            self.hide(); QApplication.processEvents()
        except Exception:
            pass
        self._clean_translation_db()
        event.accept()
        if getattr(self,'_shutdown_on_close',False):
            self._shutdown_on_close=False
            request_system_shutdown()

    # ------------------------------------------------ translation DB health (v2.7.0)
    # The whole-file check no longer runs when a book is opened (it read the entire
    # translation record from disk, 5~10 s with a large one). Damage still shows up as an
    # SQLite error the moment a damaged page is used; it is confirmed and repaired here once
    # no job runs, and a full check runs in the background about once a week.
    DB_CHECK_DAYS = 7
    _db_repairing = False

    def _db_damage_tick(self):
        if not damage_noticed(DATA_DIR/TRANSLATION_DB_NAME):
            return
        if self._job_busy() or getattr(self,'_refining',False) or MainWindow._db_repairing:
            return
        t=getattr(self,'_db_check_thread',None)
        if t is not None and t.isRunning():
            return
        self._repair_translation_db()

    def _repair_translation_db(self):
        """Confirm the damage with the full check, keep the damaged file and copy everything
        readable into a new database. Never raises; the result goes to the log and a
        non-blocking notice (nobody may be at the PC during a folder run)."""
        path=DATA_DIR/TRANSLATION_DB_NAME
        seen=damage_noticed(path)
        if not seen or MainWindow._db_repairing:
            return
        MainWindow._db_repairing=True      # one repair at a time (the note below lets events run)
        shown=False
        try:
            self._log_line(f'번역 기록 DB 오류 감지 · {seen} · 정밀 검사로 확인합니다')
            self._stop_db_check()    # Windows cannot rename a file another connection holds open
            shown=self._busy_note_show('번역 기록(DB)을 점검하고 있습니다…\n손상이 확인되면 읽을 수 있는 기록을 새 DB로 옮깁니다.')
            res=recover_database(path)
        except Exception as e:
            from ..storage import clear_damage_notice
            clear_damage_notice(path)    # never loop on a repair that cannot run
            self._log_line(f'번역 기록 DB 복구 실패 · {type(e).__name__}: {e} · 번역 결과 TXT 파일은 그대로입니다')
            self.status.setText('번역 기록 DB를 복구하지 못했습니다 · 작업 기록을 확인하세요')
            return
        finally:
            if shown: self._busy_note_hide()
            MainWindow._db_repairing=False
        if not res.get('damaged'):
            self._log_line('번역 기록 DB 정밀 검사 · 이상 없음 (일시적인 오류였습니다)')
            return
        backup=Path(res.get('backup') or '')
        text=('번역 기록 DB(이어 번역 · 번역 기억)가 손상되어 복구했습니다.\n\n'
              f'옮긴 기록: 작업 {res.get("projects",0):,}개 · 번역 청크 {res.get("chunks",0):,}개 · 용어 {res.get("terms",0):,}개'
              +(f'\n읽지 못해 잃은 곳: {res.get("lost",0):,}곳' if res.get('lost') else '')+
              f'\n손상된 원래 파일은 지우지 않고 보존했습니다: {backup.name}\n\n'
              '번역 결과 TXT 파일은 DB와 별개라 그대로입니다. 기록을 잃은 책은 [번역 시작 / 계속]을 누르면\n'
              '남은 기록부터 이어서(잃은 부분은 다시) 번역합니다.')
        self._log_line('번역 기록 DB 복구 · '+text.replace('\n\n',' · ').replace('\n',' · '))
        self.status.setText('번역 기록 DB가 손상되어 복구했습니다 · 작업 기록을 확인하세요')
        box=QMessageBox(QMessageBox.Warning,'번역 기록 DB 복구',text,QMessageBox.Ok,self)
        box.setAttribute(Qt.WA_DeleteOnClose); box.open()   # never waits for a click

    def start_background_db_check(self):
        """Program start (real program only): a full check of the translation DB about once a
        week, read-only in a background thread, while no job runs."""
        path=DATA_DIR/TRANSLATION_DB_NAME
        if not path.exists():
            return
        try:
            last=float(load_json(CONFIG_DIR/'app.json').get('db_checked_at') or 0)
        except Exception:
            last=0.0
        if time.time()-last < self.DB_CHECK_DAYS*86400:
            return
        if self._job_busy() or getattr(self,'_refining',False):
            QTimer.singleShot(10*60*1000,self.start_background_db_check)   # later, when idle
            return
        t=getattr(self,'_db_check_thread',None)
        if t is not None and t.isRunning():
            return
        self._db_check_thread=DbCheckThread(path,self)
        self._db_check_thread.done.connect(self._background_db_check_done)
        self._db_check_thread.start()

    def _background_db_check_done(self, ok: bool, detail: str):
        path=DATA_DIR/TRANSLATION_DB_NAME
        if ok:
            try:
                cfg=load_json(CONFIG_DIR/'app.json') if (CONFIG_DIR/'app.json').exists() else {}
                cfg['db_checked_at']=int(time.time()); save_json(CONFIG_DIR/'app.json',cfg)
            except Exception:
                pass
        elif detail:
            note_damage(path,detail)      # repaired by _db_damage_tick once no job runs
        # (an interrupted / locked check records nothing: it simply runs again next start)

    def _stop_db_check(self):
        t=getattr(self,'_db_check_thread',None)
        if t is not None and t.isRunning():
            t.cancel(); t.wait(15000)

    DB_KEEP_DAYS = 90

    def _clean_translation_db(self):
        """On closing (no job runs then): remove jobs nobody touched for 90 days and shrink
        the file when much of it is free. Never stops the program from closing."""
        if self.worker and self.worker.isRunning():
            return
        try:
            days=int((load_json(CONFIG_DIR/'app.json').get('db_keep_days', self.DB_KEEP_DAYS)))
        except Exception:
            days=self.DB_KEEP_DAYS
        self._clean_side_records(days)
        path=DATA_DIR/TRANSLATION_DB_NAME
        if days<=0 or not path.exists():
            return
        try:
            before=path.stat().st_size
            db=Database(path)
            # Closing occurs after workers have stopped. A resume note is not a
            # permanent exemption from the user's retention setting.
            jobs,chunks=db.remove_old_projects(days)
            if jobs:
                resume_work.discard_expired_bindings(db)
            shrunk=db.compact() if jobs else False
            if jobs:
                from ..config import LOG_DIR
                LOG_DIR.mkdir(parents=True,exist_ok=True)
                after=path.stat().st_size
                with open(LOG_DIR/'db_cleanup.log','a',encoding='utf-8') as f:
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} · {days}일 넘게 손대지 않은 번역 작업 {jobs}개(청크 {chunks:,}개) 정리"
                            +(f' · DB {before/1e6:,.1f}MB → {after/1e6:,.1f}MB' if shrunk else '')+'\n')
        except Exception:
            pass

    def _clean_side_records(self, days: int):
        """Same rule as the translation database (v2.6.1): Korean refinement resume files
        and the copies of pasted / edited 원문 text nobody has used for `days` days go.
        Results and the user's own files are never touched. Never stops closing."""
        if days<=0:
            return
        notes=[]
        try:
            from ..refinement_runtime import prune_refinement_jobs
            n=prune_refinement_jobs(days)
            if n: notes.append(f'재정비 이어하기 기록 {n}개')
        except Exception:
            pass
        try:
            folder=DATA_DIR/'paste'; cutoff=time.time()-days*86400; n=0
            current=Path(self.source_path).resolve() if self.source_path else None
            for f in (folder.glob('*.txt') if folder.is_dir() else []):
                try:
                    if f.stat().st_mtime<cutoff and f.resolve()!=current:
                        f.unlink(); n+=1
                except OSError:
                    pass
            if n: notes.append(f'원문 창 임시 사본 {n}개')
        except Exception:
            pass
        if notes:
            try:
                from ..config import LOG_DIR
                LOG_DIR.mkdir(parents=True,exist_ok=True)
                with open(LOG_DIR/'db_cleanup.log','a',encoding='utf-8') as f:
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} · {days}일 넘게 쓰지 않은 "+' · '.join(notes)+' 정리\n')
            except Exception:
                pass

    # ------------------------------------------------------------ 최근 연 파일 (v2.5.3)
    # Newest first, at most 20, the same file once; each with how far its translation got.
    RECENT_FILE = 'recent_files.json'
    RECENT_MAX = 20

    def _recent_files(self) -> list[dict]:
        try:
            rows=load_json(DATA_DIR/self.RECENT_FILE).get('files') or []
        except Exception:
            return []
        out=[]
        for r in rows if isinstance(rows,list) else []:
            if isinstance(r,dict) and str(r.get('path') or '').strip():
                out.append({'path':str(r['path']),'done':int(r.get('done',-1)) if str(r.get('done','')).lstrip('-').isdigit() else -1})
        return out[:self.RECENT_MAX]

    def _save_recent(self, rows: list[dict]) -> None:
        try:
            DATA_DIR.mkdir(parents=True,exist_ok=True)
            save_json(DATA_DIR/self.RECENT_FILE,{'files':rows[:self.RECENT_MAX]})
        except Exception:
            pass

    @staticmethod
    def _same_path(a: str, b: str) -> bool:
        return os.path.normcase(os.path.abspath(a))==os.path.normcase(os.path.abspath(b))

    def _add_recent(self, path: str) -> None:
        rows=self._recent_files()
        old=next((r for r in rows if self._same_path(r['path'],path)),None)
        rows=[{'path':path,'done':old['done'] if old else -1}]+[r for r in rows if not self._same_path(r['path'],path)]
        self._save_recent(rows)

    def _set_recent_progress(self, path: str, percent: int) -> None:
        rows=self._recent_files()
        for r in rows:
            if self._same_path(r['path'],path):
                if r['done']==percent: return
                r['done']=percent; self._save_recent(rows); return

    def _note_recent_progress(self, done: int, total: int) -> None:
        """The open book's translation progress (single file only; written when the percent changes)."""
        if self.input_mode!='single' or getattr(self,'_paste_active',False) or not self.source_path or not total: return
        percent=max(0,min(100,int(100*done/total)))
        self._set_recent_progress(str(self.source_path),percent)
        if getattr(self,'_resume_percent',None)!=percent:
            self._resume_percent=percent
            resume_work.update('translation',{'kind':'single','path':str(self.source_path)},percent=percent)

    def _build_recent_menu(self):
        from PySide6.QtWidgets import QMenu
        menu=QMenu(self); menu.setToolTipsVisible(True)
        rows=self._recent_files()
        if not rows:
            a=menu.addAction('(최근에 연 파일이 없습니다)'); a.setEnabled(False); return menu
        for k,r in enumerate(rows):
            name=Path(r['path']).name.replace('&','&&')
            num=('  ' if len(rows)>=10 and k+1<10 else '')+str(k+1)   # 10번부터 두 자리: 한 자리 번호 앞에 공백 두 칸
            text=f'{num}  {name}'+(f"\t번역 {r['done']}%" if r['done']>=0 else '')
            a=menu.addAction(text); a.setToolTip(r['path'])
            a.setEnabled(Path(r['path']).is_file())
            a.triggered.connect(lambda _=False,p=r['path']: self._open_recent(p))
        menu.addSeparator()
        menu.addAction('목록 비우기').triggered.connect(self._clear_recent)
        return menu

    def _show_recent_menu(self):
        if self._extracting() or (self.worker and self.worker.isRunning()): return
        menu=self._build_recent_menu()
        menu.exec(self.single_btn.mapToGlobal(self.single_btn.rect().bottomLeft()))

    def _open_recent(self, path: str):
        if self._extracting() or (self.worker and self.worker.isRunning()): return
        if not Path(path).is_file():
            self.status.setText(f'{Path(path).name} · 파일을 찾을 수 없습니다 (옮겼거나 지웠을 수 있음)'); return
        self._open_txt_path(path)

    def _clear_recent(self):
        self._save_recent([]); self.status.setText('최근 연 파일 목록을 비웠습니다.')

    # Window position and size (and maximized state) come back on the next start.
    WINDOW_STATE_FILE = 'window_state.json'

    def _save_window_state(self) -> None:
        try:
            import base64
            DATA_DIR.mkdir(parents=True,exist_ok=True)
            save_json(DATA_DIR/self.WINDOW_STATE_FILE,{'geometry':base64.b64encode(bytes(self.saveGeometry())).decode('ascii')})
        except Exception:
            pass

    def restore_window_state(self) -> bool:
        """Before the first show(). Qt keeps a restored window on a screen that exists now
        (a monitor that was unplugged does not leave the window out of sight)."""
        try:
            import base64
            from PySide6.QtCore import QByteArray
            raw=str(load_json(DATA_DIR/self.WINDOW_STATE_FILE).get('geometry') or '')
            if not raw:
                return False
            return bool(self.restoreGeometry(QByteArray(base64.b64decode(raw))))
        except Exception:
            return False
