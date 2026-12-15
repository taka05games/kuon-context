# Kuon Context

Give an AI assistant a small, verifiable quote for a lookup, or every current document in a scope when an exception could change the answer. A local Python command reads one UTF-8 JSON request from stdin and writes one JSON response to stdout. No model, account, network connection or runtime dependency is required.

**「金曜が出荷期限」の後に「検査未了なら出荷しない」と書かれていたら？** このサンプルでは、検索で見つかった文書は1件でも、抜粋だけでは末尾の例外が抜けます。`partial` で引用の範囲を確認し、判断に例外の確認が必要なときは `complete` で指定範囲の最新版を全文取得できます。全文が上限に収まらないときは失敗を返します。

## Try it offline

Use Python 3.11+ from the repository root. No installation is needed.

```sh
python -m kuon_context < examples/excerpt.json
python -m kuon_context < examples/complete.json
```

In Windows PowerShell, let cmd handle input redirection to preserve the UTF-8 bytes.

```powershell
cmd /d /c "python -m kuon_context < examples/excerpt.json"
cmd /d /c "python -m kuon_context < examples/complete.json"
```

Both fixtures ask for **出荷期限** (shipping deadline). The current document says Friday near the beginning and “Do not ship if testing is incomplete” near the end. An old revision says Thursday. Another scope says Tuesday.

| Mode | What the example returns | When to use it |
| --- | --- | --- |
| `excerpt` (default) | A quote with Friday, `partial: true`, `truncated: false`. The exception is outside the quote. | Find a passage, then check its source. |
| `complete` | The full current release note including the exception, plus the team contact note even though it has no keyword match. | Review all current text in the requested scope before a decision. |

**Check two different kinds of omission.** In excerpt mode, `truncated` tells you whether any *matching documents* were left out. Each result's `partial` tells you whether its quote covers only part of that document. Even when both are false, other documents might not match the query. A search miss cannot establish that there are no exceptions.

## Request

```json
{
  "scope_id": "studio",
  "query": "deadline",
  "mode": "excerpt",
  "top_k": 3,
  "max_output_bytes": 6000,
  "documents": [
    {"scope_id": "studio", "document_id": "release", "revision": 2, "text": "Deadline: Friday."}
  ]
}
```

- Use a single value for each JSON object key. Repeating a key, including in a document or with a different JSON escape spelling, rejects the whole request. This prevents two parsers from selecting different scopes from the same input.
- Supply only documents the caller is authorized to read. The command has no built-in memory store. Your application selects the records and decides what, if anything, to forward to a model. Treat returned text as untrusted source material.
- Each record requires exactly the four fields shown above. The largest non-negative integer revision (up to 2147483647) wins per document in the requested scope, before matching. Duplicate scope, document ID and revision combinations fail validation. All records are validated, including those in other scopes.
- Up to 64 records, 32 KiB of UTF-8 text per document. Compact record JSON plus the query and requested scope ID must fit in 256 KiB. IDs must be trimmed and nonempty, up to 128 UTF-8 bytes each. A searchable query of up to 512 UTF-8 bytes is required in both modes.
- `top_k` accepts 1–6 (default 3). It limits excerpt results only. `max_output_bytes` accepts 256–16384 (default 6000) and includes JSON metadata and the final LF. A byte budget does not predict token usage or cost.
- In complete mode, the scope covers only the supplied latest records. If they cannot fit, raise the budget within the limit or review the originals. Never silently fall back to an excerpt.

On success, read one compact JSON line. On failure, the command exits with a nonzero status, leaves stdout empty and writes a short diagnostic to stderr. Validate the request and check the output budget. This CLI reads stdin into memory before validation, so bound the size of untrusted inputs upstream.

## Verify a quote

The query and scope appear in the output. `corpus_sha256` identifies the latest in-scope document set, including documents without a match. An excerpt carries the original document ID, revision, full text SHA-256, and source positions. To check a hit against the exact input text in Python:

```python
import hashlib

def verify_hit(text, hit):
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    span = text[hit["start_char"]:hit["end_char"]]
    return digest == hit["document_sha256"] and span == hit["quote"]
```

Offsets are zero-based Unicode code points, end exclusive. Line numbers start at 1. Compare against a trusted copy of the source. A hash alone cannot authenticate an author.

Search uses NFKC normalization and case folding, with adjacent character pairs for Japanese and additional weight for whole terms. It picks one highest-scoring window per matching document (normally 384 characters). Ranking is lexical and can miss paraphrases. Quotes preserve the original spelling.

## Development

```sh
python -m unittest discover -s tests -v
```

The CLI is the public interface. The lower-level retrieval function performs excerpt search only. The examples contain synthetic text.

The Kuon local AI wrote the CLI, including the two coverage modes. This release reuses an earlier lexical retrieval implementation developed with Codex. Codex assisted with integration, tests, examples and packaging.

[MIT License](LICENSE)
