"""Focused regression cases for the isolated settings/refinement test build."""
import json
import re
import tempfile
import unittest
from pathlib import Path

from novel_translator.book_overview import strict_summary_pids
from novel_translator.chunking import split_paragraphs
from novel_translator.config import CONFIG_DIR
from novel_translator.providers.base import TranslationResponse
from novel_translator.refinement_content import direct_name_change
from novel_translator.refinement_links import record_translation, find_reference, protected_terms, reference_guidance
from novel_translator.refinement_runtime import run_refinement, estimate_run


class Editor:
    name = 'local'
    def __init__(self, rename='never'):
        self.rename = rename
        self.edits = []
        self.reviews = 0

    def translate(self, req, key):
        if req.purpose != 'edit':
            self.reviews += 1
            return TranslationResponse('SAME')
        hits = re.findall(r'(?m)^<P(\d{6})>\n([^\n]*)', req.user_prompt.split('교정 대상:', 1)[1])
        self.edits.append([int(pid) for pid, _ in hits])
        bodies = []
        for pid, text in hits:
            if int(pid) == 1 and (self.rename == 'always' or (self.rename == 'once' and len(self.edits) == 1)):
                text = text.replace('서진에게', '서윤에게')
            text = text.replace('어색하게', '자연스럽게')
            bodies.append(f'<P{pid}>\n{text}')
        return TranslationResponse('\n\n'.join(bodies))


class SafeRefinement(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def book(self, text, terms=None, speech=None):
        path = self.root / 'novel.ko.txt'
        path.write_bytes(text.encode('utf-8'))
        if terms or speech:
            self.assertTrue(record_translation(path, text, speech, terms, root=self.root))
        return path

    def run_book(self, source, editor, **kwargs):
        output = self.root / 'novel.refined.txt'
        result = run_refinement(source, output, editor, 'fixture', 'dummy', checkpoint_dir=self.root/'cp',
                                links_root=self.root, **kwargs)
        return result, output.read_text(encoding='utf-8-sig') if output.exists() else None

    def test_confirmed_name_retry_only_affected_paragraph(self):
        text = '서진에게 다가간 그는 조용히 문을 열고 방 안으로 들어섰다.\n서진은 책상 위 편지를 어색하게 읽어 내려갔다.'
        source = self.book(text, {'A':'서진'}, [{'speaker':'서진','listener':'민수','level':'반말'}])
        editor = Editor('once')
        result, out = self.run_book(source, editor)
        self.assertEqual(editor.edits, [[1,2],[1]])
        self.assertEqual(result['preserved'], 0)
        self.assertIn('서진에게', out)
        self.assertNotIn('서윤', out)
        self.assertIn('자연스럽게', out)
        self.assertEqual(source.read_bytes(), text.encode('utf-8'))

    def test_repeated_clear_name_change_preserves_only_that_paragraph(self):
        text = '서진에게 다가간 그는 조용히 문을 열고 방 안으로 들어섰다.\n서진은 책상 위 편지를 어색하게 읽어 내려갔다.'
        source = self.book(text, {'A':'서진'}, [{'speaker':'서진','listener':'민수','level':'반말'}])
        editor = Editor('always')
        result, out = self.run_book(source, editor)
        self.assertEqual(editor.edits, [[1,2],[1]])
        self.assertEqual(result['preserved'], 1)
        self.assertEqual(out.splitlines()[0], text.splitlines()[0])
        self.assertIn('자연스럽게', out)
        self.assertNotIn('서윤', out)
        self.assertTrue(result['retry_available'])

    def test_ambiguous_candidate_is_report_only(self):
        text = '서진에게 다가간 그는 조용히 문을 열고 방 안으로 들어섰다.\n서진은 책상 위 편지를 어색하게 읽어 내려갔다.'
        source = self.book(text, {'A':'서진'})
        editor = Editor('always')
        result, out = self.run_book(source, editor)
        self.assertEqual(editor.edits, [[1,2]])
        self.assertEqual(editor.reviews, 0)
        self.assertEqual(result['preserved'], 0)
        self.assertIn('서윤에게', out)
        self.assertIn('확정 표기 변경 참고', Path(result['report']).read_text(encoding='utf-8-sig'))

    def test_normal_language_not_blocked(self):
        cases = [
            ('서진에게 다가간 그는 조용히 문을 열었다.', '서진한테 다가간 그는 조용히 문을 열었다.', {'서진'}, {'서진'}),
            ('서진에게 다가간 그는 조용히 문을 열었다.', '그녀에게 다가간 그는 조용히 문을 열었다.', {'서진'}, {'서진'}),
            ('서진에게 다가간 그는 조용히 문을 열었다.', '그는 조용히 서진에게 다가가 문을 열었다.', {'서진'}, {'서진'}),
            ('아이에게 다가간 그는 조용히 문을 열었다.', '아기에게 다가간 그는 조용히 문을 열었다.', {'아이'}, {'아이'}),
            ('어머니에게 다가간 그는 문을 열었다.', '어머님에게 다가간 그는 문을 열었다.', {'어머니'}, {'어머니'}),
            ('김서진에게 다가간 그는 문을 열었다.', '서진에게 다가간 그는 문을 열었다.', {'김서진','서진'}, {'김서진','서진'}),
        ]
        for a,b,terms,speakers in cases:
            with self.subTest(original=a,edited=b):
                self.assertEqual(direct_name_change(a,b,terms,speakers), ('',False))

    def test_full_local_terms_but_no_prompt_growth(self):
        terms = {str(i): '가나다'+str(i) for i in range(125)}
        terms['last']='서진'
        source = self.book('서진은 책상 위에 편지를 올려두었다.',terms,
                           [{'speaker':'서진','listener':'민수','level':'반말'}])
        ref = find_reference(source, source.read_text(encoding='utf-8'), self.root)
        self.assertEqual(len(ref['names']), 120)
        self.assertEqual(len(protected_terms(ref)), 126)
        self.assertIn('서진', protected_terms(ref))
        self.assertNotIn('가나다124', reference_guidance(ref))
        self.assertLessEqual(len(reference_guidance(ref)), 3000)

    def test_complete_boxes_skip_edit_and_keep_exact_characters(self):
        header = '[작품 소개]\n  테스트 소개。\n[소개 끝]\n\n[간략 요약]\n“요약 문구”\n[요약 끝]\n\n'
        body = '그는 편지를 어색하게 읽어 내려갔다.'
        source = self.book(header+body, {'A':'서진'})
        editor = Editor()
        self.assertEqual(strict_summary_pids(split_paragraphs(header+body)), set(range(1,7)))
        result, out = self.run_book(source, editor, punct=True)
        self.assertEqual(editor.edits, [[7]])
        self.assertEqual(result['protected'],6)
        self.assertEqual(result['identical'],6)
        self.assertEqual(result['preserved'],0)
        self.assertTrue(out.startswith(header))
        self.assertIn('자연스럽게', out)

    def test_not_a_complete_header_is_not_skipped(self):
        for text in (
            '[작품 소개]\n그는 편지를 읽었다.',
            '그는 집으로 돌아갔다.\n[작품 소개]\n소개문\n[소개 끝]',
            '[작품 소개]\n그는 [소개 끝]이라고 적었다.\n본문',
            '[작품 소개]\n[간략 요약]\n[소개 끝]',
        ):
            with self.subTest(text=text):
                self.assertEqual(strict_summary_pids(split_paragraphs(text)),set())

    def test_only_metadata_does_not_contact_model(self):
        text = '[작품 소개]\n  테스트 소개。\n[소개 끝]'
        source = self.book(text)
        editor = Editor()
        result, out = self.run_book(source,editor,punct=True)
        self.assertEqual(editor.edits,[])
        self.assertEqual(editor.reviews,0)
        self.assertEqual(out,text)
        self.assertEqual(result['protected'],3)
        self.assertEqual(result['preserved'],0)
        self.assertEqual(estimate_run(source)['requests'],0)

    def test_protected_headers_survive_stop_and_resume(self):
        prefix = '[작품 소개]\n그는 소개를 적었다.\n[소개 끝]\n\n'
        text = prefix + '어색하게 문을 열고 들어갔다.\n어색하게 책을 읽어 내려갔다.'
        source = self.book(text, {'A':'서진'})
        editor = Editor()
        stopped, out = self.run_book(source,editor,max_items=1, stop=lambda: len(editor.edits)>=1)
        self.assertEqual(stopped['status'],'stopped')
        self.assertIsNone(out)
        self.assertEqual(editor.edits,[[4]])
        resumed = Editor()
        result, out = self.run_book(source,resumed,max_items=1)
        self.assertEqual(resumed.edits,[[5]])
        self.assertEqual(result['protected'],3)
        self.assertEqual(result['preserved'],0)
        self.assertTrue(out.startswith(prefix))
        self.assertEqual(out.count('자연스럽게'),2)

    def test_defaults_off_other_auto_settings_unchanged(self):
        for fn in ('app.json','defaults.json'):
            cfg = json.loads((CONFIG_DIR/fn).read_text(encoding='utf-8'))
            self.assertIs(cfg['common_terms'],False)
            self.assertIs(cfg['auto_extract_terms'],True)
            self.assertIs(cfg['auto_speech_table'],True)
