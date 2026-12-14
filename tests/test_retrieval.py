from __future__ import annotations
import copy
import hashlib
import json
import unittest

from kuon_context.retrieval import (
    MAX_DOCUMENT_BYTES, RetrievalContractError, retrieve,
)


def doc(text, *, scope='project-a', identity='contract', revision=1):
    return {'scope_id': scope, 'document_id': identity, 'revision': revision, 'text': text}


def size(value):
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8'))


class CpuRetrievalAssistantTests(unittest.TestCase):
    def test_japanese_contract_exception_and_negation_remain_verbatim(self):
        text = '契約条件\n納期は金曜日です。\nただし、追加審査が必要な場合は翌月へ延長します。自動更新はしません。'
        result = retrieve([doc(text)], scope_id='project-a', query='納期追加審査')
        item = result['results'][0]
        self.assertEqual(item['quote'], text)
        self.assertIn('ただし', item['quote'])
        self.assertIn('自動更新はしません', item['quote'])
        self.assertEqual(item['document_sha256'], hashlib.sha256(text.encode('utf-8')).hexdigest())
        self.assertEqual((item['start_char'], item['end_char']), (0, len(text)))
        self.assertEqual((item['start_line'], item['end_line']), (1, 3))

    def test_latest_revision_is_selected_before_matching(self):
        documents = [doc('納期は金曜日です。旧識別子 legacy_only。', revision=1), doc('訂正。納期は月曜日です。', revision=3),
                     doc('納期は土曜日です。', revision=2)]
        for supplied in (documents, list(reversed(documents))):
            output = retrieve(supplied, scope_id='project-a', query='納期')
            self.assertEqual(output['searched_documents'], 1)
            self.assertEqual(output['results'][0]['revision'], 3)
            self.assertEqual(output['results'][0]['quote'], '訂正。納期は月曜日です。')
            self.assertEqual(retrieve(supplied, scope_id='project-a', query='legacy_only')['results'], [])
            # N-gram overlap can retrieve 月曜日 for 金曜日 (shared 曜日),
            # but it must never retrieve the obsolete revision or invent Friday.
            related = retrieve(supplied, scope_id='project-a', query='金曜日')['results']
            self.assertTrue(all(item['revision'] == 3 and '金曜日' not in item['quote'] for item in related))

    def test_foreign_scope_never_contributes_or_changes_digest(self):
        local = doc('青い箱は3個です。')
        foreign = doc('極秘の金曜日契約', scope='project-b', revision=99)
        first = retrieve([local], scope_id='project-a', query='契約')
        second = retrieve([foreign, local], scope_id='project-a', query='契約')
        self.assertEqual(first, second)
        self.assertEqual(second['results'], [])

    def test_no_lexical_match_returns_empty_without_inferred_answer(self):
        result = retrieve([doc('青い箱は3個です。')], scope_id='project-a', query='量子帆船')
        self.assertEqual(result['results'], [])
        self.assertEqual(result['matching_documents'], 0)
        self.assertFalse(result['truncated'])
        self.assertNotIn('answer', result)

    def test_long_single_paragraph_is_scanned_and_quote_stays_bounded(self):
        text = '背景説明。' * 1500 + '契約期限は九月末であり延長はありません。'
        result = retrieve([doc(text)], scope_id='project-a', query='契約期限', max_output_bytes=2000)
        item = result['results'][0]
        self.assertIn('契約期限', item['quote'])
        self.assertEqual(item['quote'], text[item['start_char']:item['end_char']])
        self.assertLessEqual(len(item['quote']), 384)
        self.assertLessEqual(size(result), 2000)
        self.assertEqual((item['start_line'], item['end_line']), (1, 1))

    def test_utf8_output_budget_includes_all_metadata_and_reports_omission(self):
        documents = [doc('契約。' + 'あ' * 370, identity=str(n)) for n in range(6)]
        result = retrieve(documents, scope_id='project-a', query='契約', top_k=6, max_output_bytes=1800)
        self.assertEqual(len(result['results']), 1)
        self.assertEqual(result['matching_documents'], 6)
        self.assertTrue(result['truncated'])
        self.assertLessEqual(size(result), 1800)
        tiny = retrieve(documents, scope_id='project-a', query='契約', max_output_bytes=400)
        self.assertEqual(tiny['results'], [])
        self.assertTrue(tiny['truncated'])
        self.assertEqual(tiny['matching_documents'], 6)

    def test_duplicate_revision_rejected_but_same_id_in_foreign_scope_is_valid(self):
        with self.assertRaisesRegex(RetrievalContractError, 'duplicate'):
            retrieve([doc('一'), doc('二')], scope_id='project-a', query='一')
        result = retrieve([doc('一'), doc('二', scope='project-b')], scope_id='project-a', query='一')
        self.assertEqual(len(result['results']), 1)

    def test_types_schema_and_utf8_are_validated_even_in_foreign_scope(self):
        bad_documents = [dict(doc('a'), revision=True), dict(doc('a'), revision=-1),
                         dict(doc('a'), revision=1.5), dict(doc('a'), text=b'bytes'),
                         dict(doc('a'), text='\ud800'), dict(doc('a'), extra='ignored?'),
                         dict(doc('a'), document_id='')]
        for bad in bad_documents:
            bad['scope_id'] = 'foreign'
            with self.subTest(bad=repr(bad)), self.assertRaises(RetrievalContractError):
                retrieve([bad], scope_id='project-a', query='a')
        for query in (None, b'a', '', '  ', '\ud800', '!!!'):
            with self.subTest(query=repr(query)), self.assertRaises(RetrievalContractError):
                retrieve([], scope_id='project-a', query=query)

    def test_document_total_query_and_parameter_bounds(self):
        invalid = [([doc('あ' * (MAX_DOCUMENT_BYTES // 3 + 1))], {}),
                   ([doc('x' * 32000, identity=str(n)) for n in range(9)], {}),
                   ([doc('x', identity=str(n)) for n in range(65)], {}),
                   ([], {'query': 'あ' * 171}), ([], {'top_k': True}), ([], {'top_k': 0}),
                   ([], {'top_k': 7}), ([], {'max_output_bytes': True}),
                   ([], {'max_output_bytes': 255}), ([], {'max_output_bytes': 16385})]
        for documents, override in invalid:
            arguments = {'scope_id': 'project-a', 'query': 'x', **override}
            with self.subTest(arguments=arguments), self.assertRaises(RetrievalContractError):
                retrieve(documents, **arguments)
        with self.assertRaises(RetrievalContractError):
            retrieve((doc('x'),), scope_id='project-a', query='x')

    def test_normalization_does_not_change_original_offsets_or_text(self):
        text = '仕様\r\nＡＢＣの契約は変更しません。\r\n'
        result = retrieve([doc(text)], scope_id='project-a', query='abc')
        item = result['results'][0]
        self.assertEqual(item['quote'], text)
        self.assertEqual(item['end_char'], len(text))
        self.assertEqual(item['end_line'], 2)

    def test_long_query_crossing_window_boundary_is_still_retrieved(self):
        term = 'bound' * 90
        text = '.' * 300 + term + '.' * 500
        result = retrieve([doc(text)], scope_id='project-a', query=term)
        item = result['results'][0]
        self.assertIn(term, item['quote'])
        self.assertEqual(item['quote'], text[item['start_char']:item['end_char']])

    def test_deterministic_ranking_does_not_mutate_input(self):
        documents = [doc('契約内容', identity='b'), doc('契約内容', identity='a')]
        saved = copy.deepcopy(documents)
        first = retrieve(documents, scope_id='project-a', query='契約', top_k=1)
        second = retrieve(list(reversed(documents)), scope_id='project-a', query='契約', top_k=1)
        self.assertEqual(first, second)
        self.assertEqual(first['results'][0]['document_id'], 'a')
        self.assertTrue(first['truncated'])
        self.assertEqual(documents, saved)


if __name__ == '__main__':
    unittest.main()
