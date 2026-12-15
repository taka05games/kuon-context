"""Black-box checks against the public command, including its UTF-8 wire size."""

import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def example(mode):
    source = ROOT / "examples" / (mode + ".json")
    return json.loads(source.read_text(encoding="utf-8"))


def wire(data):
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


class CommandTests(unittest.TestCase):
    def run_cli(self, body):
        return subprocess.run(
            [sys.executable, "-B", "-m", "kuon_context"],
            cwd=ROOT, input=body, capture_output=True, timeout=10,
        )

    def success(self, request):
        proc = self.run_cli(wire(request))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"")
        self.assertEqual(len(proc.stdout.splitlines()), 1)
        data = proc.stdout.rstrip(b"\r\n")
        self.assertLessEqual(len(proc.stdout), request.get("max_output_bytes", 6000))
        return json.loads(data.decode("utf-8"))

    def reject(self, raw):
        proc = self.run_cli(raw)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, b"")
        self.assertEqual(proc.stderr.splitlines(), [b"kuon_context error"])
        self.assertEqual(len(proc.stderr.splitlines()), 1)
        self.assertNotIn(b"Traceback", proc.stderr)
        self.assertNotIn(b"private-fixture", proc.stderr)

    def test_excerpt_marks_a_partial_quote_even_if_no_document_was_omitted(self):
        req = example("excerpt")
        data = self.success(req)
        self.assertEqual(data["coverage"], "excerpt")
        self.assertFalse(data["truncated"])
        hit, = data["results"]
        self.assertTrue(hit["partial"])
        self.assertEqual(hit["revision"], 2)
        raw = req["documents"][1]["text"]
        self.assertIn("金曜日", hit["quote"])
        self.assertNotIn("検査未了", hit["quote"])
        self.assertEqual(hit["quote"], raw[hit["start_char"]:hit["end_char"]])
        self.assertEqual(hit["document_sha256"], hashlib.sha256(raw.encode()).hexdigest())

    def test_complete_keeps_exceptions_and_nonmatching_documents(self):
        req = example("complete")
        req["top_k"] = 1
        data = self.success(req)
        self.assertEqual(data["coverage"], "complete")
        self.assertFalse(data["truncated"])
        hits = {item["document_id"]: item for item in data["results"]}
        self.assertEqual(len(data["results"]), 2)
        self.assertEqual(set(hits), {"release", "contacts"})
        for doc in req["documents"][1:3]:
            hit = hits[doc["document_id"]]
            self.assertEqual(hit["revision"], doc["revision"])
            self.assertEqual(hit["quote"], doc["text"])
            self.assertEqual(hit["document_sha256"], hashlib.sha256(doc["text"].encode()).hexdigest())
        self.assertIn("検査未了", hits["release"]["quote"])

    def test_complete_fails_instead_of_returning_partial_results(self):
        req = example("complete")
        req["max_output_bytes"] = 600
        self.reject(wire(req))

    def test_rejects_ambiguous_keys_before_selecting_a_scope(self):
        raw = wire(example("excerpt"))
        for name in (b"scope_id", b"scope\\u005fid"):
            with self.subTest(name=name):
                self.reject(b'{"' + name + b'":"private-fixture",' + raw[1:])

    def test_rejects_duplicate_keys_in_documents_and_nested_objects(self):
        raw = wire(example("complete"))
        self.reject(raw.replace(b'"revision":', b'"revision":9,"revision":', 1))
        self.reject(b'{"extra":{"same":1,"same":2},' + raw[1:])

    def test_escaped_nested_duplicate_is_rejected_before_schema_validation(self):
        for mode in ("complete", "excerpt"):
            raw = wire(example(mode))
            valid = b'{"extra":{"x":1},' + raw[1:]
            self.assertEqual(self.success(json.loads(valid)), self.success(example(mode)))
            self.reject(br'{"extra":{"x":1,"\u0078":2},' + raw[1:])

    def test_duplicates_are_local_to_one_object(self):
        raw = wire(example("complete"))
        self.reject(b'{"extra":[{"x":null,"x":null}],' + raw[1:])
        request = example("complete")
        request["extra"] = [{"x": 1}, {"x": 2}]
        self.assertEqual(self.success(request), self.success(example("complete")))

    def test_scope_isolation_survives_equal_ids_and_revisions(self):
        for mode in ("complete", "excerpt"):
            request = example(mode)
            original = self.success(request)
            foreign = dict(request["documents"][1], scope_id="elsewhere",
                           text=request["query"] + " private-fixture")
            request["documents"].insert(0, foreign)
            request["documents"].reverse()
            self.assertEqual(original, self.success(request))

    def test_short_quote_covers_its_entire_document(self):
        req = example("excerpt")
        req.pop("mode")
        req["query"] = "担当チーム"
        hit, = self.success(req)["results"]
        self.assertEqual(hit["document_id"], "contacts")
        self.assertFalse(hit["partial"])

    def test_no_lexical_hit(self):
        req = example("excerpt")
        req["query"] = "absent_keyword"
        self.assertEqual(self.success(req)["results"], [])
        req["mode"] = "complete"
        self.assertEqual(len(self.success(req)["results"]), 2)

    def test_duplicate_revision_fails_in_both_modes(self):
        for mode in ("excerpt", "complete"):
            req = example(mode)
            req["documents"].append(req["documents"][0])
            self.reject(wire(req))

    def test_rejects_unknown_mode_and_malformed_input_without_echo(self):
        self.reject(wire(dict(example("excerpt"), mode="private-fixture")))
        self.reject(b"[]")
        self.reject(b'{"private-fixture":')
        self.reject(b"\xffprivate-fixture")

    def test_final_newline_counts_toward_budget(self):
        for mode in ("excerpt", "complete"):
            req = example(mode)
            proc = self.run_cli(wire(req))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            size = len(proc.stdout)
            req["max_output_bytes"] = size
            self.assertEqual(self.run_cli(wire(req)).stdout, proc.stdout)
            req["max_output_bytes"] = size - 1
            if mode == "complete":
                self.reject(wire(req))
            else:
                smaller = self.success(req)
                self.assertTrue(smaller["truncated"])
                self.assertEqual(smaller["results"], [])

    def test_complete_selects_newest_revision_even_when_old_record_is_last(self):
        req = example("complete")
        req["documents"].reverse()
        data = self.success(req)
        release, = [r for r in data["results"] if r["document_id"] == "release"]
        self.assertEqual(release["revision"], 2)
        self.assertIn("検査未了", release["quote"])

    def test_invalid_foreign_data_is_rejected_before_filtering(self):
        for mode in ("excerpt", "complete"):
            req = example(mode)
            req["documents"][-1]["revision"] = "private-fixture"
            self.reject(wire(req))

    def test_tight_budget_counts_metadata(self):
        req = example("excerpt")
        req["max_output_bytes"] = 600
        proc = self.run_cli(wire(req))
        if proc.returncode:
            self.assertEqual(proc.stdout, b"")
        else:
            self.assertLessEqual(len(proc.stdout), 600)
            packet = json.loads(proc.stdout)
            self.assertEqual(packet["results"], [])
            self.assertTrue(packet["truncated"])


if __name__ == "__main__":
    unittest.main()
