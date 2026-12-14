"""Local Ollama embeddings, binary candidate selection and hybrid ranking."""

import hashlib
import heapq
import json
import math
import re
import sqlite3
import sys
from array import array
from collections import defaultdict
from contextlib import closing
from itertools import batched

import requests

OLLAMA = "http://127.0.0.1:11434"
BATCH_SIZE = 16


class EmbeddingError(ValueError):
    pass


def local_session():
    session = requests.Session()
    session.trust_env = False
    return session


def ollama(session, path, body=None, *, timeout=120):
    try:
        response = session.request(
            "GET" if body is None else "POST",
            OLLAMA + path,
            json=body,
            timeout=(3, timeout),
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise EmbeddingError(f"Ollama {path} returned HTTP {response.status_code}")
        data = response.json()
    except requests.RequestException:
        raise EmbeddingError("Local Ollama unavailable. Start Ollama on port 11434.") from None
    if not isinstance(data, dict):
        raise EmbeddingError("Invalid Ollama response")
    return data


def model_digest(session, model):
    models = ollama(session, "/api/tags", timeout=5).get("models")
    if not isinstance(models, list) or model.endswith((":cloud", "-cloud")):
        raise EmbeddingError("Use an installed local Ollama embedding model")
    tag = model if ":" in model else model + ":latest"
    for entry in models:
        if (
            isinstance(entry, dict)
            and entry.get("name") == tag
            and not entry.get("remote_model")
            and not entry.get("remote_host")
            and isinstance(entry.get("digest"), str)
            and entry["digest"]
        ):
            return entry["digest"]
    raise EmbeddingError(f"Missing local model. Run ollama pull {tag}")


def embed(session, model, texts, *, query=False):
    if query and "qwen3-embedding" in model:
        texts = [
            "Instruct: Retrieve relevant personal memories, conversations and document passages for the question.\nQuery: "
            + text
            for text in texts
        ]
    rows = ollama(
        session,
        "/api/embed",
        {"model": model, "input": texts, "truncate": False},
        timeout=25 if query else 180,
    ).get("embeddings")
    if not isinstance(rows, list) or len(rows) != len(texts):
        raise EmbeddingError("Incomplete embedding batch")
    vectors = []
    for row in rows:
        if not isinstance(row, list) or not row or not all(type(n) in (int, float) for n in row):
            raise EmbeddingError("Malformed embedding")
        length = math.hypot(*row)
        if not math.isfinite(length) or length == 0:
            raise EmbeddingError("Nonfinite or empty embedding")
        vectors.append(array("f", (v / length for v in row)))
    return vectors


def signature(vector):
    # Pack component signs for a cheap Hamming-distance scan before cosine scoring.
    signs = bytes(49 if number >= 0 else 48 for number in vector)
    return int(signs, 2).to_bytes((len(vector) + 7) // 8, "little")


def build_vectors(db, cache_path, model):
    for table in ("embedding", "signatures", "vectors"):
        db.execute(f"DROP TABLE IF EXISTS {table}")
    if not model:
        return {}
    db.execute("CREATE TABLE embedding(model TEXT, digest TEXT, dimensions INTEGER)")
    db.execute("CREATE TABLE signatures(doc INTEGER PRIMARY KEY, bits BLOB)")
    db.execute("CREATE TABLE vectors(doc INTEGER PRIMARY KEY, data BLOB)")
    computed = total = dimensions = 0
    with closing(sqlite3.connect(cache_path)) as cache, local_session() as session:
        cache.execute("CREATE TABLE IF NOT EXISTS embeddings(key TEXT PRIMARY KEY,data BLOB)")
        digest = model_digest(session, model)
        docs = db.execute("SELECT rowid,title,text FROM docs ORDER BY rowid")
        for group in batched(docs, BATCH_SIZE):
            inputs = {}
            keys = []
            for doc, title, text in group:
                passage = title[:256] + "\n" + text
                key = hashlib.sha256((digest + "\n" + passage).encode()).hexdigest()
                inputs[key] = passage
                keys.append((doc, key))
            vectors = {}
            missing = {}
            for key, text in inputs.items():
                row = cache.execute("SELECT data FROM embeddings WHERE key=?", (key,)).fetchone()
                if row:
                    vectors[key] = array("f", row[0])
                else:
                    missing[key] = text
            if missing:
                fresh = embed(session, model, list(missing.values()))
                if model_digest(session, model) != digest:
                    raise EmbeddingError("Ollama model changed during indexing. Rerun the build.")
                with cache:
                    for key, vector in zip(missing, fresh, strict=True):
                        if len(vector) != (dimensions or len(fresh[0])):
                            raise EmbeddingError("Inconsistent embedding dimensions")
                        vectors[key] = vector
                        cache.execute(
                            "INSERT OR IGNORE INTO embeddings VALUES (?,?)", (key, vector.tobytes())
                        )
                computed += len(fresh)
            for doc, key in keys:
                vector = vectors[key]
                dimensions = dimensions or len(vector)
                if len(vector) != dimensions:
                    raise EmbeddingError("Cached embedding dimensions changed")
                db.execute("INSERT INTO signatures VALUES (?,?)", (doc, signature(vector)))
                db.execute("INSERT INTO vectors VALUES (?,?)", (doc, vector.tobytes()))
            total += len(group)
            if total % 256 == 0:
                print(f"Embedded {total} passages ({computed} new)", file=sys.stderr)
    if dimensions:
        db.execute("INSERT INTO embedding VALUES (?,?,?)", (model, digest, dimensions))
    return dict(embedding_model=model, embedded=total, new_embeddings=computed)


def semantic_candidates(db, config, query, project, lexical):
    model, digest, dimensions = config
    with local_session() as session:
        if model_digest(session, model) != digest:
            raise EmbeddingError("Model digest changed. Rebuild with continuity:pack.")
        (vector,) = embed(session, model, [query], query=True)
    if len(vector) != dimensions:
        raise EmbeddingError("Query dimensions changed. Rebuild with continuity:pack.")
    bits = int.from_bytes(signature(vector), "little")
    if project:
        rows = db.execute(
            "SELECT doc,bits FROM signatures JOIN scope USING(doc) WHERE project=?", (project,)
        )
    else:
        rows = db.execute("SELECT doc,bits FROM signatures")
    # For small collections rerank every vector. For a large archive this scan
    # reads one bit per dimension and leaves the full float vectors on disk.
    shortlist = heapq.nsmallest(
        512, (((bits ^ int.from_bytes(raw, "little")).bit_count(), doc) for doc, raw in rows)
    )
    ids = sorted(set(lexical).union(doc for _, doc in shortlist))
    if not ids:
        return [], {}
    placeholders = ",".join("?" for _ in ids)
    rows = db.execute(f"SELECT doc,data FROM vectors WHERE doc IN ({placeholders})", ids)
    candidates = {doc: array("f", data) for doc, data in rows}
    scores = [(math.sumprod(vector, v), doc) for doc, v in candidates.items()]
    return [doc for score, doc in sorted(scores, reverse=True)[:60] if score > 0], candidates


def retrieve(db, query, project=None, *, keyword_only=False):
    if project is not None and not project.strip():
        raise ValueError("Supply a project ID or unfiled")
    terms = list(dict.fromkeys(re.findall(r"[^\W_]+", query.casefold())))[:24]
    if not terms:
        return [], "keyword", None
    current = db.execute("SELECT 1 FROM sqlite_master WHERE name='scope'").fetchone()
    if project and not current:
        raise ValueError("Rebuild with continuity:pack to enable project filters")
    match = " OR ".join('"' + term + '"' for term in terms)
    sql = "SELECT rowid,snippet(docs,2,'','','…',32) FROM docs WHERE docs MATCH ?"
    params = [match]
    if project:
        sql += " AND rowid IN (SELECT doc FROM scope WHERE project=?)"
        params.append(project)
    lexical = dict(db.execute(sql + " ORDER BY rank LIMIT 60", params))
    # A very long thread can fill the lexical shortlist with partial matches.
    # Reserve the first passage of exact named sources before rank fusion.
    exact = {}
    title = query.strip().strip('"')
    if len(title) <= 512:
        phrase = 'title : "' + title.replace('"', '""') + '"'
        exact_sql = (
            sql + " AND title = ? COLLATE NOCASE AND json_extract(metadata,'$.offset') = 0 LIMIT 20"
        )
        exact = dict(db.execute(exact_sql, [phrase, *params[1:], title]))
        lexical.update(exact)
    config = None
    if (
        not keyword_only
        and db.execute("SELECT 1 FROM sqlite_master WHERE name='embedding'").fetchone()
    ):
        config = db.execute("SELECT * FROM embedding").fetchone()
    semantic = []
    vectors = {}
    warning = None
    if config:
        try:
            semantic, vectors = semantic_candidates(db, config, query, project, lexical)
        except EmbeddingError as exc:
            warning = str(exc)
    # Reciprocal rank fusion avoids comparing BM25 distances with cosine scores.
    scores: dict[int, float] = defaultdict(float)
    for ranking in (list(lexical), semantic):
        for rank, doc in enumerate(ranking, 1):
            scores[doc] += 1 / (60 + rank)
    records = {}
    for doc in scores:
        ident, title, text, raw = db.execute("SELECT * FROM docs WHERE rowid=?", (doc,)).fetchone()
        meta = json.loads(raw)
        if doc in exact:
            scores[doc] += 0.05
        if meta.get("active") is False:
            scores[doc] *= 0.85
        records[doc] = (ident, title, text, meta)
    selected: list[tuple] = []
    seen = set()
    redundancy: dict[int, float] = {}
    while scores and len(selected) < 20:
        # Maximal marginal relevance plus diminishing returns for one long thread.
        doc = max(scores, key=lambda d: scores[d] * (1 - 0.35 * redundancy.get(d, 0)))
        del scores[doc]
        ident, title, text, meta = records[doc]
        source = meta.get("artifact_id") or meta.get("conversation") or ident
        identity = (" ".join(text.casefold().split()), meta.get("artifact_id"))
        if identity in seen and not meta.get("conflict"):
            continue
        seen.add(identity)
        if doc in exact:
            meta["exact_title"] = True
        meta["matched_by"] = [
            name for name, hits in (("keyword", lexical), ("semantic", semantic)) if doc in hits
        ]
        selected.append((ident, title, lexical.get(doc, text[:480]), json.dumps(meta)))
        for other in scores:
            other_meta = records[other][3]
            if (other_meta.get("artifact_id") or other_meta.get("conversation")) == source:
                scores[other] *= 0.85
            if vectors:
                redundancy[other] = max(
                    redundancy.get(other, 0), math.sumprod(vectors[doc], vectors[other])
                )
    return selected, "hybrid" if config and not warning else "keyword", warning
