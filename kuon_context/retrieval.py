"""Pure bounded lexical retrieval over caller-supplied documents.

No filesystem, network, model, process, or device access occurs here. A result is
source text, never an inferred answer. Zero lexical matches do not prove absence.
Only the highest integer revision for each (scope_id, document_id) is searched.
Offsets are zero-based Unicode code-point half-open spans; lines are one-based.
document_sha256 hashes the exact original text encoded as UTF-8. Output size is
the complete compact JSON serialization with ensure_ascii=False and allow_nan=False.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata

MAX_DOCUMENTS = 64
MAX_DOCUMENT_BYTES = 32 * 1024
MAX_INPUT_BYTES = 256 * 1024
MAX_QUERY_BYTES = 512
MAX_ID_BYTES = 128
MAX_TOP_K = 6
MAX_OUTPUT_BYTES = 16 * 1024
WINDOW_CHARS = 384
WINDOW_STEP = 256
_FIELDS = frozenset({'scope_id', 'document_id', 'revision', 'text'})
_JAPANESE = re.compile(r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]+')
_WORDS = re.compile(r'[a-z0-9_]+|[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]+|[^\W_]+', re.UNICODE)


class RetrievalContractError(ValueError):
    """Invalid or unbounded input; no partial search result is returned."""


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise RetrievalContractError(reason)


def _wire(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def _utf8(value: object, limit: int, name: str, *, nonempty: bool = False) -> bytes:
    _require(type(value) is str, name + ':string_required')
    # Reject huge strings before allocating an encoded copy.
    _require(len(value) <= limit, name + ':byte_limit')
    try:
        raw = value.encode('utf-8')
    except UnicodeEncodeError as exc:
        raise RetrievalContractError(name + ':invalid_utf8') from exc
    _require(len(raw) <= limit, name + ':byte_limit')
    if nonempty:
        _require(bool(value.strip()), name + ':empty')
    return raw


def _identifier(value: object, name: str) -> None:
    _utf8(value, MAX_ID_BYTES, name, nonempty=True)
    _require(value == value.strip() and not any(unicodedata.category(c).startswith('C') for c in value),
             name + ':invalid_identifier')


def _normal(text: str) -> str:
    return unicodedata.normalize('NFKC', text).casefold()


def _needles(query: str) -> dict[str, int]:
    result: dict[str, int] = {}
    for word in _WORDS.findall(_normal(query)):
        if _JAPANESE.fullmatch(word):
            if len(word) == 1:
                result[word] = max(result.get(word, 0), 1)
            else:
                for index in range(len(word) - 1):
                    result[word[index:index + 2]] = max(result.get(word[index:index + 2], 0), 1)
                result[word] = max(result.get(word, 0), 2 * len(word))
        else:
            result[word] = max(result.get(word, 0), 2)
    _require(bool(result), 'query:no_searchable_terms')
    return result


def _best_span(text: str, needles: dict[str, int]) -> tuple[int, int, int] | None:
    best: tuple[int, int, int] | None = None
    longest = max(map(len, needles))
    width = max(WINDOW_CHARS, longest + 128)
    step = min(WINDOW_STEP, width - longest + 1)
    # Overlapping fixed windows also scan an arbitrarily long single paragraph
    # within the document bound. No paragraph can evade the quote-size limit.
    for start in range(0, len(text), step):
        end = min(len(text), start + width)
        chunk = _normal(text[start:end])
        score = sum(weight * min(3, chunk.count(needle)) for needle, weight in needles.items())
        if score and (best is None or score > best[0]):
            best = (score, start, end)
    return best


def retrieve(documents, *, scope_id, query, top_k=3, max_output_bytes=6000):
    """Return an independently verifiable source packet within the byte budget.

    `documents` is an exact list of exact four-key dictionaries. Different
    revisions of one document are allowed; duplicate scope/id/revision records
    are rejected, even if their text is identical. Foreign scopes are validated
    for bounds, then excluded from ranking, counts, and the corpus digest.
    `truncated` means matching documents were omitted by top_k or the byte budget.
    The corpus digest covers sorted scope/id/revision/text-hash metadata for all
    latest documents searched, including those with no match.
    """
    _identifier(scope_id, 'scope_id')
    query_raw = _utf8(query, MAX_QUERY_BYTES, 'query', nonempty=True)
    needles = _needles(query)
    _require(type(top_k) is int and 1 <= top_k <= MAX_TOP_K, 'top_k:range_1_to_6')
    _require(type(max_output_bytes) is int and 256 <= max_output_bytes <= MAX_OUTPUT_BYTES,
             'max_output_bytes:range_256_to_16384')
    _require(type(documents) is list and len(documents) <= MAX_DOCUMENTS, 'documents:bounded_list_required')
    total = len(query_raw) + len(scope_id.encode('utf-8'))
    seen = set()
    latest = {}
    for document in documents:
        _require(type(document) is dict and set(document) == _FIELDS, 'document:exact_schema_required')
        _identifier(document['scope_id'], 'document.scope_id')
        _identifier(document['document_id'], 'document.document_id')
        revision = document['revision']
        _require(type(revision) is int and 0 <= revision <= 2**31 - 1, 'document.revision:integer_required')
        raw = _utf8(document['text'], MAX_DOCUMENT_BYTES, 'document.text')
        total += len(_wire(document))
        _require(total <= MAX_INPUT_BYTES, 'documents:total_byte_limit')
        key = (document['scope_id'], document['document_id'], revision)
        _require(key not in seen, 'document:duplicate_id_revision')
        seen.add(key)
        if document['scope_id'] != scope_id:
            continue
        old = latest.get(document['document_id'])
        if old is None or revision > old['revision']:
            latest[document['document_id']] = {**document, 'document_sha256': hashlib.sha256(raw).hexdigest()}

    corpus = [{key: item[key] for key in ('scope_id', 'document_id', 'revision', 'document_sha256')}
              for _, item in sorted(latest.items())]
    candidates = []
    for item in latest.values():
        match = _best_span(item['text'], needles)
        if match is None:
            continue
        score, start, end = match
        text = item['text']
        candidates.append({'document_id': item['document_id'], 'revision': item['revision'],
            'document_sha256': item['document_sha256'], 'start_char': start, 'end_char': end,
            'start_line': text.count('\n', 0, start) + 1,
            'end_line': text.count('\n', 0, max(start, end - 1)) + 1,
            'quote': text[start:end], 'score': score})
    candidates.sort(key=lambda item: (-item['score'], item['document_id'], item['start_char']))
    output = {'schema_version': 1, 'scope_id': scope_id, 'query': query,
        'corpus_sha256': hashlib.sha256(_wire(corpus)).hexdigest(), 'searched_documents': len(latest),
        'matching_documents': len(candidates), 'results': [], 'truncated': bool(candidates)}
    _require(len(_wire(output)) <= max_output_bytes, 'max_output_bytes:metadata_exceeds_budget')
    for candidate in candidates[:top_k]:
        trial = {**output, 'results': [*output['results'], candidate]}
        trial['truncated'] = len(trial['results']) < len(candidates)
        if len(_wire(trial)) > max_output_bytes:
            break  # Preserve rank; do not silently substitute lower-ranked evidence.
        output = trial
    _require(len(_wire(output)) <= max_output_bytes, 'output:byte_budget')
    return output
