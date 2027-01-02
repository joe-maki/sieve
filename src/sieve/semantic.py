"""Optional local semantic sidecar for sieve (decoupled from pure-stdlib core).

Stores fp16 doc-level embeddings for prose documents beside the SQLite index (`semantic.npy` +
`semantic.meta.json`) using a lightweight static embedding model (`minishlab/potion-retrieval-32M`
via `model2vec`, CPU-only, ~12 MB fp16 for ~11.6k docs, ~9 s full build, <1 ms/query encode).

Config (`"semantic"` in `~/.config/sieve/config.json`):
  {"enabled": true, "model": "minishlab/potion-retrieval-32M", "alpha": 0.35, "min_cos": 0.25, "venv": ""}

Test / non-default configs default to disabled unless `"semantic"` is explicitly set.
When disabled, missing, or broken, `sieve find` falls back silently to pure lexical BM25.
"""
import collections
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import core

DEFAULT_MODEL = "minishlab/potion-retrieval-32M"
DEFAULT_ALPHA = 0.35
DEFAULT_MIN_COS = 0.25
DEFAULT_DENSE_RRF_K = 60
DEFAULT_SECTION_VECTORS = False
DEFAULT_LEX_GATE = "auto"
VALID_LEX_GATES = ("off", "adaptive", "protect", "auto")
MAX_DOC_TEXT_CHARS = 4800
MAX_HEADINGS_CHARS = 2000
MAX_SECS_PER_DOC = 16
MIN_SEC_BODY_CHARS = 120
MULTI_VEC_MIN_SECS = 3
MULTI_VEC_MIN_BODY_CHARS = 2000
DEFAULT_VENV = "~/.cache/sieve/semantic-venv"
ALT_VENV = "~/.cache/sieve-dense-venv"
DEFAULTS = {
    "enabled": False,
    "model": DEFAULT_MODEL,
    "alpha": DEFAULT_ALPHA,
    "min_cos": DEFAULT_MIN_COS,
    "dense_rrf_k": DEFAULT_DENSE_RRF_K,
    "section_vectors": DEFAULT_SECTION_VECTORS,
    "lex_gate": DEFAULT_LEX_GATE,
    "venv": "",
}
LOCAL_MODEL_DIRS = {
    "minishlab/potion-retrieval-32M": "~/.cache/sieve/potion",
    "minishlab/potion-base-8M": "~/.cache/sieve/potion-base8",
}
_OP_RE = re.compile(r'[()|*"<>]')
_FRONTMATTER_RE = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n?", re.DOTALL)
_MEM_CACHE = {}  # (npy_path, mtime, size) -> (vecs_float32, meta_docs, vec_doc_int32, is_1to1)
_MODEL_CACHE = {}  # (resolved_model_path, StaticModel_cls) -> StaticModel instance


def _get_model(model_id):
    from model2vec import StaticModel
    resolved = _resolve_model(model_id)
    ck = (resolved, StaticModel)
    m = _MODEL_CACHE.get(ck)
    if m is None:
        m = StaticModel.from_pretrained(resolved)
        _MODEL_CACHE[ck] = m
    return m


def _is_user_config():
    return os.path.normpath(str(core.CFG.path)) == os.path.normpath(str(core.CONFIG_PATH))


def config():
    """Normalized semantic config dict; disabled by default under non-default/test configs."""
    raw = core.CFG.data.get("semantic")
    if isinstance(raw, bool):
        raw = {"enabled": raw}
    elif not isinstance(raw, dict):
        raw = {"enabled": True} if (raw is None and _is_user_config()) else {"enabled": False}
    alpha = raw.get("alpha", DEFAULT_ALPHA)
    try:
        alpha = max(0.0, float(alpha))
    except (TypeError, ValueError):
        alpha = DEFAULT_ALPHA
    min_cos = raw.get("min_cos", DEFAULT_MIN_COS)
    try:
        min_cos = max(-1.0, min(1.0, float(min_cos)))
    except (TypeError, ValueError):
        min_cos = DEFAULT_MIN_COS
    dense_rrf_k = raw.get("dense_rrf_k", DEFAULT_DENSE_RRF_K)
    try:
        dense_rrf_k = max(1, int(dense_rrf_k))
    except (TypeError, ValueError):
        dense_rrf_k = DEFAULT_DENSE_RRF_K
    section_vectors = raw.get("section_vectors", DEFAULT_SECTION_VECTORS)
    if not isinstance(section_vectors, bool):
        section_vectors = bool(section_vectors)
    lex_gate = str(raw.get("lex_gate") or DEFAULT_LEX_GATE).lower()
    if lex_gate not in VALID_LEX_GATES:
        lex_gate = DEFAULT_LEX_GATE
    return {
        "enabled": bool(raw.get("enabled", False)),
        "model": str(raw.get("model") or DEFAULT_MODEL),
        "alpha": alpha,
        "min_cos": min_cos,
        "dense_rrf_k": dense_rrf_k,
        "section_vectors": section_vectors,
        "lex_gate": lex_gate,
        "venv": str(raw.get("venv") or ""),
    }


def sidecar_paths():
    base = Path(core.CFG.index).parent
    return base / "semantic.npy", base / "semantic.meta.json"


def _inproc_ok():
    try:
        import numpy  # noqa: F401
        import model2vec  # noqa: F401
        return True
    except ImportError:
        return False


def _venv_python(cfg=None):
    cfg = cfg or config()
    cands = []
    if cfg.get("venv"):
        vp = Path(os.path.expanduser(cfg["venv"]))
        cands.append(vp if vp.is_file() else vp / "bin" / "python")
    cands.append(Path(os.path.expanduser(DEFAULT_VENV)) / "bin" / "python")
    cands.append(Path(os.path.expanduser(ALT_VENV)) / "bin" / "python")
    for p in cands:
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def _resolve_model(model_id):
    """Prefer an existing local model directory or HF hub snapshot before falling back to model_id."""
    if os.path.isdir(os.path.expanduser(model_id)):
        return os.path.expanduser(model_id)
    local_alias = LOCAL_MODEL_DIRS.get(model_id)
    if local_alias:
        p = os.path.expanduser(local_alias)
        if os.path.isdir(p):
            return p
    slug = "models--" + model_id.replace("/", "--")
    snaps = sorted(glob.glob(os.path.expanduser(f"~/.cache/huggingface/hub/{slug}/snapshots/*/")))
    if snaps:
        return snaps[-1]
    return model_id


def is_active():
    """True when semantic search is enabled, the sidecar files exist, and a runtime is available."""
    cfg = config()
    if not cfg["enabled"] or cfg["alpha"] <= 0:
        return False
    npy_p, meta_p = sidecar_paths()
    if not (npy_p.is_file() and meta_p.is_file()):
        return False
    return _inproc_ok() or bool(_venv_python(cfg))


def _clean_query(q):
    return " ".join(_OP_RE.sub(" ", str(q or "")).split())


def _clean_sec_body(title, body):
    raw = body or ""
    if not title or title == "(top)":
        raw = _FRONTMATTER_RE.sub("", raw)
    return " ".join(raw.split())


def _sample_indices(n, cap):
    if n <= cap:
        return list(range(n))
    if cap <= 1:
        return [0]
    return [int(round(i * (n - 1) / (cap - 1))) for i in range(cap)]


def _doc_rows(conn, doc_id):
    return conn.execute(
        "select s.title, f.body from secs s "
        "left join fts f on f.rowid=s.id where s.doc=? order by s.id limit 200",
        (doc_id,),
    ).fetchall()


def _build_doc_text_from_rows(rows, path):
    """Full-coverage doc text: path tail | doc title | all headings | evenly sampled section bodies."""
    tail = "/".join(path.replace("\\", "/").split("/")[-3:])
    sec_titles = [r[0] for r in rows if r[0] and r[0] != "(top)"]
    doc_title = sec_titles[0] if sec_titles else os.path.basename(path)
    headings_parts = []
    headings_len = 0
    for t in sec_titles[1:]:
        add_len = len(t) + (3 if headings_parts else 0)
        if headings_len + add_len > MAX_HEADINGS_CHARS:
            break
        headings_parts.append(t)
        headings_len += add_len
    headings = " | ".join(headings_parts)

    nonempty = []
    for t, b in rows:
        cb = _clean_sec_body(t, b)
        if cb:
            nonempty.append((t or "", cb))
    tot_body = sum(len(cb) for _, cb in nonempty)
    if tot_body <= MAX_DOC_TEXT_CHARS:
        body_parts = [f"{t}: {cb}" if (t and t != "(top)") else cb for t, cb in nonempty]
    else:
        idxs = _sample_indices(len(nonempty), MAX_SECS_PER_DOC)
        sampled = [nonempty[i] for i in idxs]
        per_sec = max(160, MAX_DOC_TEXT_CHARS // len(sampled))
        body_parts = []
        for t, cb in sampled:
            snip = cb[:per_sec]
            body_parts.append(f"{t}: {snip}" if (t and t != "(top)") else snip)
    body = " ".join(body_parts)
    parts = [tail, doc_title]
    if headings:
        parts.append(headings)
    if body:
        parts.append(body)
    return " | ".join(parts)


def doc_text(conn, doc_id, path):
    """Compact full-coverage doc-level prose representation across all sections (frontmatter stripped)."""
    return _build_doc_text_from_rows(_doc_rows(conn, doc_id), path)


def doc_texts_for_vectors(conn, doc_id, path, section_vectors=True):
    """Return [full_doc_text, ...optional per-section texts] for v2 multi-vector MaxSim indexing."""
    rows = _doc_rows(conn, doc_id)
    texts = [_build_doc_text_from_rows(rows, path)]
    if not section_vectors:
        return texts
    tail = "/".join(path.replace("\\", "/").split("/")[-3:])
    sec_titles = [r[0] for r in rows if r[0] and r[0] != "(top)"]
    doc_title = sec_titles[0] if sec_titles else os.path.basename(path)
    cleaned = []
    tot_body = 0
    for t, b in rows:
        cb = _clean_sec_body(t, b)
        tot_body += len(cb)
        if len(cb) >= MIN_SEC_BODY_CHARS:
            cleaned.append((t or "", cb))
    if len(cleaned) >= MULTI_VEC_MIN_SECS and tot_body > MULTI_VEC_MIN_BODY_CHARS:
        for i in _sample_indices(len(cleaned), MAX_SECS_PER_DOC):
            st, sb = cleaned[i]
            parts = [tail, doc_title]
            if st and st != "(top)":
                parts.append(st)
            parts.append(sb[:1200])
            texts.append(" | ".join(parts))
    return texts


def _sub_env():
    env = os.environ.copy()
    src_root = str(Path(__file__).resolve().parent.parent)
    prev = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join([src_root, prev]) if prev else src_root
    return env


def _encode_batch(texts, model_id, out_npy, cfg=None):
    """Encode `texts` into a unit-normalized fp16 `.npy` file at `out_npy`."""
    if _inproc_ok():
        import numpy as np
        m = _get_model(model_id)
        vecs = np.asarray(m.encode(texts), dtype=np.float32)
        if vecs.ndim == 1:
            vecs = vecs.reshape(1, -1)
        vecs /= np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-9)
        np.save(out_npy, vecs.astype(np.float16))
        return int(vecs.shape[1]) if vecs.size else 0
    vpy = _venv_python(cfg)
    if not vpy:
        raise RuntimeError("No semantic runtime found. Run `sieve semantic setup`.")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump({"model": _resolve_model(model_id), "texts": texts, "out": str(out_npy)}, tf)
        req_path = tf.name
    try:
        proc = subprocess.run(
            [vpy, "-m", "sieve.semantic", "_encode", req_path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=_sub_env(), timeout=180,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"semantic encode failed: {proc.stderr.strip() or proc.stdout.strip()}")
        info = json.loads(proc.stdout.strip().splitlines()[-1])
        return int(info["dim"])
    finally:
        try:
            os.unlink(req_path)
        except OSError:
            pass


def encode_texts(texts, model_id=None, cfg=None):
    """Encode a list of strings to normalized float32 vectors (list of lists), or None if unavailable."""
    if not texts:
        return []
    cfg = cfg or config()
    model_id = model_id or cfg["model"]
    if _inproc_ok():
        import numpy as np
        m = _get_model(model_id)
        vecs = np.asarray(m.encode(list(texts)), dtype=np.float32)
        if vecs.ndim == 1:
            vecs = vecs.reshape(1, -1)
        vecs /= np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-9)
        return vecs.tolist()
    vpy = _venv_python(cfg)
    if not vpy:
        return None
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump({"model": _resolve_model(model_id), "texts": list(texts)}, tf)
        req_path = tf.name
    try:
        proc = subprocess.run(
            [vpy, "-m", "sieve.semantic", "_encode_json", req_path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=_sub_env(), timeout=30,
        )
        if proc.returncode != 0:
            return None
        return json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    finally:
        try:
            os.unlink(req_path)
        except OSError:
            pass


def build(conn, full=False, show=print, quiet=False):
    """Build or incrementally update the prose-only semantic sidecar (v2: full-doc + optional section MaxSim)."""
    if quiet:
        show = lambda *_: None  # noqa: E731
    t0 = time.time()
    cfg = config()
    use_sec_vecs = bool(cfg["section_vectors"])
    npy_p, meta_p = sidecar_paths()
    npy_p.parent.mkdir(parents=True, exist_ok=True)
    core.load_docs(conn)
    prose_rows = [
        (did, path, sha, mt)
        for did, path, sha, mt in conn.execute("select id, path, sha, mtime from docs order by id")
        if core.kind_of(path) == "doc"
    ]
    if not prose_rows:
        show("semantic: no prose documents indexed")
        return {"docs": 0, "vectors": 0, "encoded": 0, "reused": 0, "size_mb": 0.0, "build_s": 0.0}

    old_idx = {}
    old_vecs = None
    old_dim = 0
    old_vec_doc = []
    if not full and npy_p.is_file() and meta_p.is_file():
        try:
            mdata = json.loads(meta_p.read_text(encoding="utf-8"))
            if (
                mdata.get("model") == cfg["model"]
                and mdata.get("version") == 2
                and bool(mdata.get("section_vectors", False)) == use_sec_vecs
            ):
                old_docs = mdata.get("docs") or []
                old_dim = int(mdata.get("dim") or 0)
                old_vec_doc = mdata.get("vec_doc")
                if not isinstance(old_vec_doc, list):
                    old_vec_doc = list(range(len(old_docs)))
                if _inproc_ok():
                    import numpy as np
                    old_vecs = np.load(npy_p)
                else:
                    old_vecs = "subprocess"
                rows_by_doc = collections.defaultdict(list)
                for vi, di in enumerate(old_vec_doc):
                    rows_by_doc[int(di)].append(vi)
                for i, rec in enumerate(old_docs):
                    if len(rec) >= 3 and i in rows_by_doc:
                        old_idx[(rec[1], rec[2])] = rows_by_doc[i]
        except (OSError, ValueError, TypeError):
            old_idx, old_vecs, old_vec_doc = {}, None, []

    vec_doc = []
    reuse_dst, reuse_src = [], []
    new_pos, new_texts = [], []
    reused_docs = 0
    encoded_docs = 0
    for pos, (did, path, sha, _mt) in enumerate(prose_rows):
        old_rows = old_idx.get((path, sha))
        if old_rows and old_vecs is not None:
            for oi in old_rows:
                reuse_dst.append(len(vec_doc))
                reuse_src.append(oi)
                vec_doc.append(pos)
            reused_docs += 1
        else:
            txts = doc_texts_for_vectors(conn, did, path, section_vectors=use_sec_vecs)
            for t in txts:
                new_pos.append(len(vec_doc))
                new_texts.append(t)
                vec_doc.append(pos)
            encoded_docs += 1

    if (
        not new_pos
        and old_vecs is not None
        and reused_docs == len(prose_rows)
        and len(prose_rows) == len(old_idx)
        and len(vec_doc) == len(old_vec_doc)
    ):
        sz_mb = npy_p.stat().st_size / (1024 * 1024)
        dt = time.time() - t0
        show(f"semantic: up to date ({len(prose_rows)} prose docs, {len(vec_doc)} vecs, {sz_mb:.1f} MB, {dt:.2f}s)")
        return {"docs": len(prose_rows), "vectors": len(vec_doc), "encoded": 0, "reused": reused_docs,
                "size_mb": round(sz_mb, 2), "build_s": round(dt, 2)}

    # Build final matrix (in-process if numpy available, else delegate assembly to venv python).
    tmp_npy = npy_p.with_name(npy_p.name + ".tmp.npy")
    tmp_meta = meta_p.with_name(meta_p.name + ".tmp")
    if _inproc_ok():
        import numpy as np
        new_vecs = None
        if new_texts:
            m = _get_model(cfg["model"])
            nv = np.asarray(m.encode(new_texts), dtype=np.float32)
            if nv.ndim == 1:
                nv = nv.reshape(1, -1)
            nv /= np.maximum(np.linalg.norm(nv, axis=1, keepdims=True), 1e-9)
            new_vecs = nv.astype(np.float16)
            dim = int(new_vecs.shape[1])
        else:
            dim = int(old_vecs.shape[1]) if old_vecs is not None else old_dim
        out = np.zeros((len(vec_doc), dim), dtype=np.float16)
        if reuse_dst and old_vecs is not None:
            out[np.asarray(reuse_dst, dtype=np.int32)] = old_vecs[np.asarray(reuse_src, dtype=np.int32)]
        if new_vecs is not None:
            out[np.asarray(new_pos, dtype=np.int32)] = new_vecs
        np.save(tmp_npy, out)
    else:
        vpy = _venv_python(cfg)
        if not vpy:
            raise RuntimeError("No semantic runtime found. Run `sieve semantic setup`.")
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
            json.dump({
                "model": _resolve_model(cfg["model"]),
                "total": len(vec_doc),
                "old_npy": str(npy_p) if (old_vecs is not None and not full) else "",
                "reuse_dst": reuse_dst,
                "reuse_src": reuse_src,
                "new_pos": new_pos,
                "new_texts": new_texts,
                "out": str(tmp_npy),
            }, tf)
            req_path = tf.name
        try:
            proc = subprocess.run(
                [vpy, "-m", "sieve.semantic", "_assemble", req_path],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=_sub_env(), timeout=300,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"semantic build failed: {proc.stderr.strip() or proc.stdout.strip()}")
            dim = int(json.loads(proc.stdout.strip().splitlines()[-1])["dim"])
        finally:
            try:
                os.unlink(req_path)
            except OSError:
                pass

    os.replace(tmp_npy, npy_p)
    meta_obj = {
        "version": 2,
        "model": cfg["model"],
        "dim": dim,
        "section_vectors": use_sec_vecs,
        "built": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "docs": [[did, p, sha, mt] for did, p, sha, mt in prose_rows],
        "vec_doc": vec_doc,
    }
    tmp_meta.write_text(json.dumps(meta_obj), encoding="utf-8")
    os.replace(tmp_meta, meta_p)
    _MEM_CACHE.clear()
    sz_mb = npy_p.stat().st_size / (1024 * 1024)
    dt = time.time() - t0
    show(f"semantic: built {len(prose_rows)} prose docs ({len(vec_doc)} vecs, "
         f"{encoded_docs} encoded, {reused_docs} reused, {sz_mb:.1f} MB, {dt:.1f}s)")
    return {"docs": len(prose_rows), "vectors": len(vec_doc), "encoded": encoded_docs, "reused": reused_docs,
            "size_mb": round(sz_mb, 2), "build_s": round(dt, 2)}


def _load_sidecar(npy_p, meta_p):
    import numpy as np
    st = os.stat(npy_p)
    ck = (str(npy_p), st.st_mtime, st.st_size)
    if ck not in _MEM_CACHE:
        _MEM_CACHE.clear()
        vecs = np.load(npy_p).astype(np.float32)
        mdata = json.loads(meta_p.read_text(encoding="utf-8"))
        docs = mdata.get("docs") or []
        raw_vd = mdata.get("vec_doc")
        if isinstance(raw_vd, list):
            vec_doc = np.asarray(raw_vd, dtype=np.int32)
            is_1to1 = (len(vec_doc) == len(docs)) and bool(np.array_equal(vec_doc, np.arange(len(docs), dtype=np.int32)))
        else:
            vec_doc = np.arange(len(docs), dtype=np.int32)
            is_1to1 = True
        _MEM_CACHE[ck] = (vecs, docs, vec_doc, is_1to1)
    return _MEM_CACHE[ck]


def _rank_inproc(queries, npy_p, meta_p, model_id, within="", since=None, top_m=400, k=core.RRF_K, min_cos=None):
    import numpy as np
    import datetime

    if min_cos is None:
        min_cos = DEFAULT_MIN_COS
    min_cos = float(min_cos)

    vecs, docs, vec_doc, is_1to1 = _load_sidecar(npy_p, meta_p)
    if not len(docs) or vecs.shape[0] != len(vec_doc):
        return []
    clean_qs = [_clean_query(q) for q in queries]
    clean_qs = [q for q in clean_qs if q]
    if not clean_qs:
        return []
    since_ts = datetime.datetime.combine(datetime.date.fromisoformat(since), datetime.time()).timestamp() \
        if since else 0.0
    m = _get_model(model_id)
    qvs = np.asarray(m.encode(clean_qs), dtype=np.float32)
    if qvs.ndim == 1:
        qvs = qvs.reshape(1, -1)
    norms = np.linalg.norm(qvs, axis=1, keepdims=True)
    valid = norms.reshape(-1) >= 1e-8
    if not np.any(valid):
        return []
    qvs = qvs[valid] / norms[valid]

    w_low = within.lower() if within else ""
    allowed_docs = None
    sub_vecs, sub_vd = vecs, vec_doc
    if w_low or since_ts:
        mask = np.asarray([
            (not w_low or w_low in p.lower()) and (not since_ts or (mt or 0) >= since_ts)
            for (_did, p, _sha, mt) in docs
        ], dtype=bool)
        if not np.any(mask):
            return []
        vec_mask = mask[vec_doc]
        if not np.any(vec_mask):
            return []
        allowed_docs = mask
        sub_vecs = vecs[vec_mask]
        sub_vd = vec_doc[vec_mask]

    sc = collections.Counter()
    max_cos = {}
    n_docs = len(docs)
    for qv in qvs:
        v_sims = sub_vecs @ qv
        if is_1to1 and allowed_docs is None:
            doc_sims = v_sims
        else:
            doc_sims = np.full(n_docs, -2.0, dtype=np.float32)
            np.maximum.at(doc_sims, sub_vd, v_sims)
        n_pick = min(max(top_m * 2, 200), n_docs)
        if n_pick <= 0:
            continue
        idx = np.argpartition(-doc_sims, n_pick - 1)[:n_pick] if n_pick < n_docs else np.arange(n_docs)
        idx = idx[np.argsort(-doc_sims[idx])]
        active_shas = set()
        arch_shas = {}
        ordered = []
        kept = 0
        for j in idx:
            sim = float(doc_sims[j])
            if sim < min_cos:
                break
            _did, p, sha, _mt = docs[int(j)]
            if core._is_archive_path(p):
                if sha in active_shas or sha in arch_shas:
                    continue
                arch_shas[sha] = len(ordered)
            else:
                prev_pos = arch_shas.pop(sha, None)
                if prev_pos is not None:
                    ordered[prev_pos] = None
                    kept -= 1
                active_shas.add(sha)
            ordered.append((p, sim))
            kept += 1
            if kept >= top_m:
                break
        for r, item in enumerate((x for x in ordered if x is not None), 1):
            p, sim = item
            sc[p] += 1.0 / (k + r)
            prev = max_cos.get(p)
            if prev is None or sim > prev:
                max_cos[p] = sim
    return [(p, float(s), float(max_cos[p])) for p, s in sc.most_common() if max_cos.get(p, -1.0) >= min_cos]


def rank_queries(queries, within="", since=None, top_m=400, k=core.RRF_K):
    """Return `[(path, dense_rrf_score, max_cos), ...]` (or 2-tuples from older callers) or `[]` silently."""
    if not queries:
        return []
    cfg = config()
    if not cfg["enabled"] or cfg["alpha"] <= 0:
        return []
    npy_p, meta_p = sidecar_paths()
    if not (npy_p.is_file() and meta_p.is_file()):
        return []
    try:
        if _inproc_ok():
            return _rank_inproc(queries, npy_p, meta_p, cfg["model"], within, since, top_m, k,
                                min_cos=cfg["min_cos"])
        vpy = _venv_python(cfg)
        if not vpy:
            return []
        payload = json.dumps({
            "npy": str(npy_p), "meta": str(meta_p), "model": _resolve_model(cfg["model"]),
            "queries": list(queries), "within": within, "since": since, "top_m": top_m, "k": k,
            "min_cos": cfg["min_cos"],
        })
        proc = subprocess.run(
            [vpy, "-m", "sieve.semantic", "_rank"],
            input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=_sub_env(), timeout=15,
        )
        if proc.returncode != 0:
            return []
        rows = json.loads(proc.stdout)
        return [(item[0], float(item[1]), float(item[2])) if len(item) >= 3 else (item[0], float(item[1]))
                for item in rows]
    except Exception:
        return []


def _rank_units_inproc(query_text, npy_p, meta_p, model_id, prefs, excl, top_n=12):
    import numpy as np
    vecs, docs, vec_doc, _is_1to1 = _load_sidecar(npy_p, meta_p)
    if not len(docs) or vecs.shape[0] != len(vec_doc):
        return []
    cand_doc = np.asarray([
        (p not in excl and p.startswith(prefs)) for (_d, p, _s, _m) in docs
    ], dtype=bool)
    if not np.any(cand_doc):
        return []
    vec_mask = cand_doc[vec_doc]
    if not np.any(vec_mask):
        return []
    m = _get_model(model_id)
    qv = np.asarray(m.encode([query_text]), dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(qv))
    if norm < 1e-8:
        return []
    qv /= norm
    v_sims = vecs[vec_mask] @ qv
    doc_sims = np.full(len(docs), -2.0, dtype=np.float32)
    np.maximum.at(doc_sims, vec_doc[vec_mask], v_sims)
    cand_idx = np.flatnonzero(cand_doc)
    order = cand_idx[np.argsort(-doc_sims[cand_idx])[:top_n]]
    return [docs[int(j)][1] for j in order]


def rank_in_units(query_text, unit_prefixes, exclude=(), top_n=12):
    """Rank prose docs under `unit_prefixes` by cosine similarity (MaxSim for v2) to `query_text`."""
    cfg = config()
    npy_p, meta_p = sidecar_paths()
    if not (cfg["enabled"] and npy_p.is_file() and meta_p.is_file() and unit_prefixes):
        return []
    prefs = tuple(u.rstrip("/") + "/" for u in unit_prefixes)
    excl = set(exclude)
    clean_q = _clean_query(query_text)
    if not clean_q:
        return []
    try:
        if _inproc_ok():
            return _rank_units_inproc(clean_q, npy_p, meta_p, cfg["model"], prefs, excl, top_n=top_n)
        vpy = _venv_python(cfg)
        if not vpy:
            return []
        payload = json.dumps({
            "npy": str(npy_p), "meta": str(meta_p), "model": _resolve_model(cfg["model"]),
            "query": clean_q, "prefixes": list(prefs), "exclude": list(excl), "top_n": top_n,
        })
        proc = subprocess.run(
            [vpy, "-m", "sieve.semantic", "_rank_units"],
            input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=_sub_env(), timeout=15,
        )
        if proc.returncode != 0:
            return []
        return json.loads(proc.stdout)
    except Exception:
        return []


def set_enabled(flag, show=print):
    cfg_data = dict(core.CFG.data.get("semantic") or {}) if isinstance(core.CFG.data.get("semantic"), dict) else {}
    cfg_data.setdefault("model", DEFAULT_MODEL)
    cfg_data.setdefault("alpha", DEFAULT_ALPHA)
    cfg_data["enabled"] = bool(flag)
    core.CFG.data["semantic"] = cfg_data
    core.CFG.save()
    show(f"semantic: {'enabled' if flag else 'disabled'} in {core.CFG.path}")
    return 0


def status(conn=None, show=print):
    cfg = config()
    npy_p, meta_p = sidecar_paths()
    vpy = _venv_python(cfg)
    rt = "in-process" if _inproc_ok() else (vpy or "missing")
    if npy_p.is_file() and meta_p.is_file():
        try:
            mdata = json.loads(meta_p.read_text(encoding="utf-8"))
            sz_mb = npy_p.stat().st_size / (1024 * 1024)
            n_docs = len(mdata.get("docs") or [])
            vd = mdata.get("vec_doc")
            n_vecs = len(vd) if isinstance(vd, list) else n_docs
            vec_info = f", {n_vecs} vecs" if n_vecs > n_docs else ""
            built = mdata.get("built") or "?"
            state = "on" if cfg["enabled"] else "off"
            show(f"semantic: {state} · model={mdata.get('model')} · {n_docs} prose docs{vec_info} · "
                 f"{sz_mb:.1f} MB fp16 · alpha={cfg['alpha']} · k_d={cfg['dense_rrf_k']} · "
                 f"gate={cfg['lex_gate']} · built={built} · runtime={rt}")
            return 0
        except (OSError, ValueError):
            pass
    show(f"semantic: {'enabled' if cfg['enabled'] else 'off'} (sidecar not built yet) · "
         f"model={cfg['model']} · alpha={cfg['alpha']} · runtime={rt} · run `sieve semantic setup`")
    return 0


def setup(conn=None, model=None, venv=None, show=print):
    """Ensure venv + model2vec + model cache are ready, enable in config, and build the sidecar."""
    model_id = model or DEFAULT_MODEL
    if venv:
        vdir = Path(os.path.expanduser(venv))
    elif (Path(os.path.expanduser(ALT_VENV)) / "bin" / "python").is_file():
        vdir = Path(os.path.expanduser(ALT_VENV))
    else:
        vdir = Path(os.path.expanduser(DEFAULT_VENV))
    vpy = vdir / "bin" / "python"
    if not _inproc_ok():
        if not vpy.is_file():
            show(f"semantic: creating venv at {vdir}")
            vdir.parent.mkdir(parents=True, exist_ok=True)
            uv = shutil.which("uv")
            if uv:
                subprocess.run([uv, "venv", str(vdir)], check=True)
            else:
                subprocess.run([sys.executable, "-m", "venv", str(vdir)], check=True)
        chk = subprocess.run([str(vpy), "-c", "import numpy, model2vec"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if chk.returncode != 0:
            show(f"semantic: installing model2vec + numpy into {vdir}")
            uv = shutil.which("uv")
            if uv:
                subprocess.run([uv, "pip", "install", "--python", str(vpy), "model2vec", "numpy"], check=True)
            else:
                subprocess.run([str(vpy), "-m", "pip", "install", "model2vec", "numpy"], check=True)
    # Persist config
    core.CFG.data["semantic"] = {
        "enabled": True,
        "model": model_id,
        "alpha": float(config()["alpha"] or DEFAULT_ALPHA),
        "venv": "" if _inproc_ok() else str(vdir),
    }
    core.CFG.save()
    core.reload()
    # Warm model load (downloads once if missing locally)
    resolved = _resolve_model(model_id)
    show(f"semantic: model={model_id} (source={resolved})")
    if conn is None:
        conn, writable = core.connect()
        if not writable:
            raise SystemExit(f"sieve: index at {core.CFG.index} is not writable")
    build(conn, full=False, show=show)
    return 0


def _cli_helper(argv):
    """Internal subprocess entry points invoked by the venv Python."""
    import numpy as np
    from model2vec import StaticModel

    cmd = argv[0]
    if cmd == "_encode":
        req = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        m = StaticModel.from_pretrained(req["model"])
        vecs = np.asarray(m.encode(req["texts"]), dtype=np.float32)
        if vecs.ndim == 1:
            vecs = vecs.reshape(1, -1)
        vecs /= np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-9)
        np.save(req["out"], vecs.astype(np.float16))
        print(json.dumps({"dim": int(vecs.shape[1]) if vecs.size else 0}))
        return 0
    if cmd == "_encode_json":
        req = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        m = StaticModel.from_pretrained(req["model"])
        vecs = np.asarray(m.encode(req["texts"]), dtype=np.float32)
        if vecs.ndim == 1:
            vecs = vecs.reshape(1, -1)
        vecs /= np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-9)
        print(json.dumps(vecs.tolist()))
        return 0
    if cmd == "_assemble":
        req = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        old_vecs = np.load(req["old_npy"]) if req.get("old_npy") and os.path.isfile(req["old_npy"]) else None
        new_vecs = None
        if req.get("new_texts"):
            m = StaticModel.from_pretrained(req["model"])
            nv = np.asarray(m.encode(req["new_texts"]), dtype=np.float32)
            if nv.ndim == 1:
                nv = nv.reshape(1, -1)
            nv /= np.maximum(np.linalg.norm(nv, axis=1, keepdims=True), 1e-9)
            new_vecs = nv.astype(np.float16)
            dim = int(new_vecs.shape[1])
        else:
            dim = int(old_vecs.shape[1]) if old_vecs is not None else 0
        out = np.zeros((int(req["total"]), dim), dtype=np.float16)
        if req.get("reuse_dst") and old_vecs is not None:
            out[np.asarray(req["reuse_dst"], dtype=np.int32)] = old_vecs[np.asarray(req["reuse_src"], dtype=np.int32)]
        if new_vecs is not None:
            out[np.asarray(req["new_pos"], dtype=np.int32)] = new_vecs
        np.save(req["out"], out)
        print(json.dumps({"dim": dim}))
        return 0
    if cmd == "_rank":
        req = json.loads(sys.stdin.read())
        rows = _rank_inproc(
            req["queries"], Path(req["npy"]), Path(req["meta"]), req["model"],
            req.get("within", ""), req.get("since"), int(req.get("top_m", 400)), int(req.get("k", core.RRF_K)),
            min_cos=float(req.get("min_cos", DEFAULT_MIN_COS)),
        )
        print(json.dumps(rows))
        return 0
    if cmd == "_rank_units":
        req = json.loads(sys.stdin.read())
        rows = _rank_units_inproc(
            req["query"], Path(req["npy"]), Path(req["meta"]), req["model"],
            tuple(req["prefixes"]), set(req.get("exclude") or ()), top_n=int(req.get("top_n", 12)),
        )
        print(json.dumps(rows))
        return 0
    raise SystemExit(f"unknown semantic helper command: {cmd}")


if __name__ == "__main__":
    raise SystemExit(_cli_helper(sys.argv[1:]))
