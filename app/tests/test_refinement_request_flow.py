"""Refinement-only request flow: no live LLM or GUI required."""
import re
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

from novel_translator import refinement_runtime as r
from novel_translator.chunking import split_paragraphs
from novel_translator.config import save_json
from novel_translator.providers.base import TranslationResponse, ProviderError, ErrorKind


class Editor:
    name = 'local'

    def __init__(self, edit=lambda s: s):
        self.edit = edit
        self.requests = []

    def translate(self, req, key):
        if req.purpose != 'edit':
            return TranslationResponse('SAME')
        rows = list(re.finditer(r'(?m)^<P(\d{6})>\n([^\n]*)', req.user_prompt))
        self.requests.append((req, [int(row.group(1)) for row in rows]))
        return TranslationResponse('\n\n'.join('<P'+m.group(1)+'>\n'+self.edit(m.group(2)) for m in rows))


class RefinementRequestFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.src = self.root / 'book.txt'
        self.out = self.root / 'out.txt'
        self.cp = self.root / 'cp'
        self.links = self.root / 'links'

    def source(self, text):
        self.src.write_text(text, encoding='utf-8')
        assert r.record_translation(self.src, text, [], {'甲': '가인'}, root=self.links)
        return text

    def run_edit(self, provider, **kw):
        return r.run_refinement(self.src, self.out, provider, 'model', '', checkpoint_dir=self.cp,
                                links_root=self.links, **kw)

    def output(self):
        return self.out.read_text(encoding='utf-8-sig')

    def test_complete_metadata_skipped_without_request_and_retry(self):
        intro = '[작품 소개]\n어색한 소개입니다.\n[소개 끝]\n\n[간략 요약]\n어색한 요약입니다.\n[요약 끝]\n\n'
        self.source(intro + '어색한 본문입니다.\n어색한 두 번째 문장입니다.')
        ed = Editor(lambda s: s.replace('어색한', '자연스러운'))
        logs = []
        result = self.run_edit(ed, max_items=3, on_log=logs.append)
        self.assertEqual([ids for _, ids in ed.requests], [[7, 8]])
        self.assertEqual(result['preserved'], 0)
        self.assertEqual(result['changed'], 2)
        self.assertTrue(self.output().startswith(intro))
        self.assertTrue(any('윤문 제외' in line and 'AI 요청 없음' in line for line in logs))
        self.assertFalse(list(self.cp.glob('*.json')))

    def test_ambiguous_boxes_not_preexcluded(self):
        for text in (
            '[작품 소개]라는 표지였다.\n그는 걸었다.\n[소개 끝]이라고 적혀 있었다.',
            '[작품 소개]\n그는 걸었다.',
            '[작품 소개]\n[간략 요약]\n그는 걸었다.\n[소개 끝]',
            '그는 걸었다.\n[작품 소개]\n어색한 글이다.\n[소개 끝]',
        ):
            self.assertEqual(r.confirmed_summary_pids(split_paragraphs(text)), set())

    def test_previous_checkpoint_reused_and_only_confirmed_hold_skipped(self):
        text = self.source('[작품 소개]\n어색한 소개입니다.\n[소개 끝]\n어색한 첫 문단입니다.\n어색한 둘째 문단입니다.')
        ps = split_paragraphs(text)
        digest = sha256(text.encode()).hexdigest()
        path = r.content_checkpoint_path(digest, self.cp)
        save_json(path, {'schema':1,'identity':r.job_identity(digest,'local','model',3500,3),
                         'source':str(self.src),'job_uid':'','engine':{'provider':'local','model':'model'},
                         'completed':{'1':ps[0].text,'3':ps[2].text,'4':'자연스러운 첫 문단입니다.'},
                         'issues':{'2':'간략 요약 · 원문 보존','5':'존댓말·반말 변화 · 원문 보존'},
                         'layout':[3500,3],'para':r._para_keys(ps)})
        ed = Editor(lambda s:s.replace('어색한','자연스러운'))
        self.assertEqual(self.run_edit(ed,max_items=3)['preserved'],0)
        self.assertEqual([ids for _, ids in ed.requests], [[5]])
        self.assertIn('자연스러운 첫 문단입니다.',self.output())
        self.assertIn('어색한 소개입니다.',self.output())

    def test_normal_and_held_paragraphs_and_resume(self):
        original = self.source('어색한 첫 문단입니다.\n어색한 둘째 문단입니다.\n"어서 오세요."\n어색한 마지막 문단입니다.')
        ed = Editor(lambda s:s.replace('어색한','자연스러운').replace('오세요.','와라.'))
        stopped = self.run_edit(ed,max_items=2,stop=lambda:len(ed.requests)>=1)
        self.assertEqual(stopped['status'],'stopped')
        self.assertFalse(self.out.exists())
        other = Editor(ed.edit)
        result = self.run_edit(other,max_items=2)
        self.assertEqual([ids for _, ids in other.requests],[[3,4]])
        self.assertEqual(result['preserved'],1)
        self.assertIn('"어서 오세요."',self.output())
        self.assertEqual(self.src.read_text(encoding='utf-8'),original)

    def test_whitespace_correction_not_discarded(self):
        self.source('그는 할수 없이 문을 닫았다.')
        result = self.run_edit(Editor(lambda s:s.replace('할수','할 수')))
        self.assertEqual(result['changed'],1)
        self.assertIn('할 수 없이',self.output())
        self.assertTrue(r.only_period_comma('후후후.','후후후,'))
        self.assertFalse(r.only_period_comma('그는 할수 없이 문을 닫았다.','그는 할 수 없이 문을 닫았다.'))

    def test_added_line_break_rejected_not_saved(self):
        self.source('그는 집으로 돌아왔다.\n그는 문을 닫았다.')
        ed=Editor(lambda s:s.replace('집으로 돌아왔다','집으로\n돌아왔다'))
        result=self.run_edit(ed)
        self.assertEqual(result['preserved'],1)
        self.assertEqual(len(split_paragraphs(self.output())),2)
        self.assertIn('그는 집으로 돌아왔다.',self.output())

    def test_estimate_counts_actual_groups_with_pending_rows(self):
        self.source('[작품 소개]\n어색한 글입니다.\n[소개 끝]\n어색한 본문입니다.')
        est=r.estimate_run(self.src,'local','model',max_items=3,checkpoint_dir=self.cp)
        self.assertEqual((est['requests'],est['requests_left'],est['excluded']),(1,1,3))

    def test_short_and_dense_groups_use_separate_limits_and_restore(self):
        short=r.LocalRefinementBatchPolicy(36,3500)
        for _ in range(2): self.assertFalse(short.observe(36,720,True))
        self.assertTrue(short.observe(36,720,True))
        self.assertEqual((short.cap,short.char_cap),(18,3500))
        rows=split_paragraphs('\n'.join('짧은 문장이다.' for _ in range(37)))
        batches=short.batches(rows)
        self.assertEqual([p.pid for g in batches for p in g],list(range(1,38)))
        self.assertEqual([len(g) for g in batches],[13,12,12])
        for _ in range(8): short.observe(13,100,False)
        self.assertGreater(short.cap,18)
        dense=r.LocalRefinementBatchPolicy(36,3500)
        for _ in range(3): dense.observe(4,3200,True)
        self.assertEqual((dense.cap,dense.char_cap),(36,1600))
        rows=split_paragraphs('\n'.join('가'*800 for _ in range(4)))
        self.assertEqual([len(g) for g in dense.batches(rows)],[2,2])
        oversized=split_paragraphs('가'*5000)
        self.assertEqual(dense.batches(oversized),[oversized])
        for _ in range(8): dense.observe(2,1600,False)
        self.assertGreater(dense.char_cap,1600)

    def test_fewer_repeated_wide_format_failures_without_content_changes(self):
        original=self.source('\n'.join(f'그는 {i}번째 문장을 천천히 읽었다.' for i in range(216)))
        class WideFailure(Editor):
            def translate(self,req,key):
                result=super().translate(req,key)
                if req.purpose=='edit' and len(self.requests[-1][1])>18:
                    raise ProviderError(ErrorKind.FORMAT,'모의 형식 오류')
                return result
        ed=WideFailure()
        result=self.run_edit(ed)
        self.assertEqual(result['preserved'],0)
        self.assertEqual(self.output(),original)
        self.assertEqual(sum(len(ids)>18 for _,ids in ed.requests),3)
        self.assertEqual(len(ed.requests),15)

    def test_dense_format_failures_and_oversized_single_paragraph(self):
        original=self.source('\n'.join((f'그는 {i}번째 문장을 읽었다. ' * 40)[:800].rstrip() for i in range(24))
                             + '\n' + ('긴 문장이다. ' * 700).rstrip())
        class DenseFailure(Editor):
            def translate(self,req,key):
                result=super().translate(req,key)
                if req.purpose=='edit':
                    rows=re.findall(r'(?m)^<P\d{6}>\n([^\n]*)',req.user_prompt)
                    if len(rows)>1 and sum(map(len,rows))>1800:
                        raise ProviderError(ErrorKind.FORMAT,'모의 긴 묶음 오류')
                return result
        ed=DenseFailure()
        result=self.run_edit(ed)
        self.assertEqual(result['preserved'],0)
        self.assertEqual(self.output(),original)
        self.assertEqual(ed.requests[-1][1],[25])
        self.assertEqual(len(split_paragraphs(self.output())),25)

    def test_cap_only_if_no_context_growth_and_retry_uncapped(self):
        class Native(Editor):
            native_url='mock'
            num_ctx=14336
            think=False
            @staticmethod
            def estimate_tokens(s): return len(s)
        ed=Native()
        rows=split_paragraphs('그는 문을 열었다.')
        self.assertGreater(r.local_edit_output_cap(ed,'지침','가'*3000,rows),0)
        self.assertEqual(r.local_edit_output_cap(ed,'지침','가'*3000,rows,retry=True),0)
        ed.think=True
        self.assertEqual(r.local_edit_output_cap(ed,'지침','가'*3000,rows),0)
        ed.think=False; ed.num_ctx=1000
        self.assertEqual(r.local_edit_output_cap(ed,'지침','가'*3000,rows),0)
        class CapFailure(Native):
            def translate(self,req,key):
                result=super().translate(req,key)
                if req.purpose=='edit' and req.max_output:
                    raise ProviderError(ErrorKind.FORMAT,'모의 출력 제한')
                return result
        self.source('그는 문을 열고 조용히 방 안으로 들어갔다.')
        # Use a generous reference table to trigger the edit-only ceiling.
        text=self.src.read_text(encoding='utf-8')
        r.record_translation(self.src,text,[],{str(i):f'가나다라마바사{i}' for i in range(100)},root=self.links)
        model=CapFailure()
        result=self.run_edit(model)
        self.assertEqual(result['preserved'],0)
        caps=[req.max_output for req,_ in model.requests]
        self.assertEqual(len(caps),2)
        self.assertGreater(caps[0],0)
        self.assertEqual(caps[1],0)


if __name__ == '__main__':
    unittest.main()
