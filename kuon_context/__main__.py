import hashlib, json, sys
from .retrieval import retrieve, RetrievalContractError

def fail():
    sys.stderr.write("kuon_context error\n")
    raise SystemExit(1)

def latest_map(docs, scope):
    out = {}
    for d in docs:
        if d.get("scope_id") == scope:
            k = d.get("document_id")
            if k not in out or d.get("revision") > out[k].get("revision"):
                out[k] = d
    return out

def emit(packet, limit):
    data = (json.dumps(packet, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(data) > limit:
        fail()
    sys.stdout.buffer.write(data)

def _unique_object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result

def main():
    try:
        obj = json.loads(sys.stdin.buffer.read().decode("utf-8", "strict"), object_pairs_hook=_unique_object_pairs)
        if not isinstance(obj, dict):
            fail()
        scope = obj["scope_id"]
        query = obj["query"]
        docs = obj["documents"]
        mode = obj.get("mode", "excerpt")
        top_k = obj.get("top_k", 3)
        limit = obj.get("max_output_bytes", 6000)
        if mode not in ("excerpt", "complete"):
            fail()
        packet = retrieve(docs, scope_id=scope, query=query, top_k=top_k, max_output_bytes=limit)
        latest = latest_map(docs, scope)
        packet["coverage"] = mode
        if mode == "excerpt":
            results = []
            for r in packet["results"]:
                d = latest.get(r["document_id"])
                full = d is not None and r["start_char"] == 0 and r["end_char"] == len(d["text"])
                results.append(dict(r, partial=not full))
            packet["results"] = results
            while len((json.dumps(packet, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")) > limit and results:
                results.pop()
                packet["truncated"] = True
        else:
            packet["results"] = [{
                "document_id": k,
                "revision": d["revision"],
                "quote": d["text"],
                "document_sha256": hashlib.sha256(d["text"].encode("utf-8")).hexdigest(),
                "partial": False,
            } for k, d in sorted(latest.items())]
            packet["truncated"] = False
        emit(packet, limit)
    except SystemExit:
        raise
    except Exception:
        fail()

if __name__ == "__main__":
    main()
