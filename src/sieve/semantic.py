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
DEFAULT_VENV = "~/.cache/sieve/semantic-venv"
ALT_VENV = "~/.cache/sieve-dense-venv"
DEFAULTS = {
    "enabled": False,
    "model": DEFAULT_MODEL,
    "alpha": DEFAULT_ALPHA,
    "min_cos": DEFAULT_MIN_COS,
    "venv": "",
}
LOCAL_MODEL_DIRS = {
    "minishlab/potion-retrieval-32M": "~/.cache/sieve/potion",
    "minishlab/potion-base-8M": "~/.cache/sieve/potion-base8",
}
_OP_RE = re.compile(r'[()|*"<>]')
_MEM_CACHE = {}  # (npy_path, mtime) -> (vecs_float32, meta_docs)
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
    return {
        "enabled": bool(raw.get("enabled", False)),
        "model": str(raw.get("model") or DEFAULT_MODEL),
        "alpha": alpha,
        "min_cos": min_cos,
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


def doc_text(conn, doc_id, path):
    """Compact doc-level prose representation: path tail | title | headings | intro body."""
    tail = "/".join(path.replace("\\", "/").split("/")[-3:])
    rows = conn.execute(
        "select s.title, substr(f.body, 1, 1200) from secs s "
        "left join fts f on f.rowid=s.id where s.doc=? order by s.id limit 6",
        (doc_id,),
    ).fetchall()
    title = (rows[0][0] if rows and rows[0][0] else "") or os.path.basename(path)
    headings = " | ".join(r[0] for r in rows[1:] if r[0] and r[0] != "(top)")
    body = (rows[0][1] if rows and rows[0][1] else "")
    if len(body) < 300 and len(rows) > 1:
        extra = " ".join((r[1] or "") for r in rows[1:])
        body = (body + " " + extra)[:1200]
    parts = [tail, title]
    if headings:
        parts.append(headings)
    if body:
        parts.append(" ".join(body.split())[:1200])
    return " | ".join(parts)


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
    """Build or incrementally update the prose-only doc-level semantic sidecar."""
    if quiet:
        show = lambda *_: None  # noqa: E731
    t0 = time.time()
    cfg = config()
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
        return {"docs": 0, "encoded": 0, "reused": 0, "size_mb": 0.0, "build_s": 0.0}

    old_idx = {}
    old_vecs = None
    old_dim = 0
    if not full and npy_p.is_file() and meta_p.is_file():
        try:
            mdata = json.loads(meta_p.read_text(encoding="utf-8"))
            if mdata.get("model") == cfg["model"] and mdata.get("version") == 1:
                old_docs = mdata.get("docs") or []
                old_dim = int(mdata.get("dim") or 0)
                if _inproc_ok():
                    import numpy as np
                    old_vecs = np.load(npy_p)
                else:
                    old_vecs = "subprocess"
                for i, rec in enumerate(old_docs):
                    if len(rec) >= 3:
                        old_idx[(rec[1], rec[2])] = i
        except (OSError, ValueError, TypeError):
            old_idx, old_vecs = {}, None

    reuse_map = {}
    to_enc_pos, to_enc_txt = [], []
    for pos, (did, path, sha, _mt) in enumerate(prose_rows):
        oi = old_idx.get((path, sha))
        if oi is not None and old_vecs is not None:
            reuse_map[pos] = oi
        else:
            to_enc_pos.append(pos)
            to_enc_txt.append(doc_text(conn, did, path))

    if not to_enc_pos and old_vecs is not None and len(reuse_map) == len(prose_rows):
        if len(prose_rows) == len(old_idx):
            sz_mb = npy_p.stat().st_size / (1024 * 1024)
            dt = time.time() - t0
            show(f"semantic: up to date ({len(prose_rows)} prose docs, {sz_mb:.1f} MB, {dt:.2f}s)")
            return {"docs": len(prose_rows), "encoded": 0, "reused": len(prose_rows),
                    "size_mb": round(sz_mb, 2), "build_s": round(dt, 2)}

    # Build final matrix (in-process if numpy available, else delegate assembly to venv python).
    tmp_npy = npy_p.with_name(npy_p.name + ".tmp.npy")
    tmp_meta = meta_p.with_name(meta_p.name + ".tmp")
    if _inproc_ok():
        import numpy as np
        new_vecs = None
        if to_enc_txt:
            m = _get_model(cfg["model"])
            nv = np.asarray(m.encode(to_enc_txt), dtype=np.float32)
            if nv.ndim == 1:
                nv = nv.reshape(1, -1)
            nv /= np.maximum(np.linalg.norm(nv, axis=1, keepdims=True), 1e-9)
            new_vecs = nv.astype(np.float16)
            dim = int(new_vecs.shape[1])
        else:
            dim = int(old_vecs.shape[1]) if old_vecs is not None else old_dim
        out = np.zeros((len(prose_rows), dim), dtype=np.float16)
        if reuse_map and old_vecs is not None:
            dst_idx = np.asarray(list(reuse_map.keys()), dtype=np.int32)
            src_idx = np.asarray(list(reuse_map.values()), dtype=np.int32)
            out[dst_idx] = old_vecs[src_idx]
        if new_vecs is not None:
            out[np.asarray(to_enc_pos, dtype=np.int32)] = new_vecs
        np.save(tmp_npy, out)
    else:
        vpy = _venv_python(cfg)
        if not vpy:
            raise RuntimeError("No semantic runtime found. Run `sieve semantic setup`.")
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
            json.dump({
                "model": _resolve_model(cfg["model"]),
                "total": len(prose_rows),
                "old_npy": str(npy_p) if (old_vecs is not None and not full) else "",
                "reuse_dst": list(reuse_map.keys()),
                "reuse_src": list(reuse_map.values()),
                "new_pos": to_enc_pos,
                "new_texts": to_enc_txt,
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
        "version": 1,
        "model": cfg["model"],
        "dim": dim,
        "built": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "docs": [[did, p, sha, mt] for did, p, sha, mt in prose_rows],
    }
    tmp_meta.write_text(json.dumps(meta_obj), encoding="utf-8")
    os.replace(tmp_meta, meta_p)
    _MEM_CACHE.clear()
    sz_mb = npy_p.stat().st_size / (1024 * 1024)
    dt = time.time() - t0
    show(f"semantic: built {len(prose_rows)} prose docs "
         f"({len(to_enc_pos)} encoded, {len(reuse_map)} reused, {sz_mb:.1f} MB, {dt:.1f}s)")
    return {"docs": len(prose_rows), "encoded": len(to_enc_pos), "reused": len(reuse_map),
            "size_mb": round(sz_mb, 2), "build_s": round(dt, 2)}


def _rank_inproc(queries, npy_p, meta_p, model_id, within="", since=None, top_m=400, k=core.RRF_K, min_cos=None):
    import numpy as np
    import datetime

    if min_cos is None:
        min_cos = DEFAULT_MIN_COS
    min_cos = float(min_cos)

    st = os.stat(npy_p)
    ck = (str(npy_p), st.st_mtime)
    if ck not in _MEM_CACHE:
        _MEM_CACHE.clear()
        vecs = np.load(npy_p).astype(np.float32)
        mdata = json.loads(meta_p.read_text(encoding="utf-8"))
        _MEM_CACHE[ck] = (vecs, mdata.get("docs") or [])
    vecs, docs = _MEM_CACHE[ck]
    if not len(docs) or vecs.shape[0] != len(docs):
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
    allowed = None
    if w_low or since_ts:
        allowed = np.asarray([
            i for i, (_did, p, _sha, mt) in enumerate(docs)
            if (not w_low or w_low in p.lower()) and (not since_ts or (mt or 0) >= since_ts)
        ], dtype=np.int32)
        if not len(allowed):
            return []

    sub_vecs = vecs[allowed] if allowed is not None else vecs
    sc = collections.Counter()
    max_cos = {}
    for qv in qvs:
        sims = sub_vecs @ qv
        n_pick = min(max(top_m * 2, 200), len(sims))
        if n_pick <= 0:
            continue
        idx = np.argpartition(-sims, n_pick - 1)[:n_pick] if n_pick < len(sims) else np.arange(len(sims))
        idx = idx[np.argsort(-sims[idx])]
        seen_sha = {}
        ordered = []
        for local_j in idx:
            sim = float(sims[local_j])
            if sim < min_cos:
                break
            j = int(allowed[local_j]) if allowed is not None else int(local_j)
            _did, p, sha, _mt = docs[j]
            if sha in seen_sha:
                prev_pos, prev_p = seen_sha[sha]
                if core._is_archive_path(prev_p) and not core._is_archive_path(p):
                    seen_sha[sha] = (prev_pos, p)
                    ordered[prev_pos] = (p, sim)
                continue
            seen_sha[sha] = (len(ordered), p)
            ordered.append((p, sim))
            if len(ordered) >= top_m:
                break
        for r, (p, sim) in enumerate(ordered, 1):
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


def rank_in_units(query_text, unit_prefixes, exclude=(), top_n=12):
    """Rank prose docs under `unit_prefixes` by cosine similarity to `query_text`."""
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
            import numpy as np
            from model2vec import StaticModel
            vecs = np.load(npy_p).astype(np.float32)
            docs = json.loads(meta_p.read_text(encoding="utf-8")).get("docs") or []
            cand = [i for i, (_d, p, _s, _m) in enumerate(docs) if p not in excl and p.startswith(prefs)]
            if not cand:
                return []
            m = StaticModel.from_pretrained(_resolve_model(cfg["model"]))
            qv = np.asarray(m.encode([clean_q]), dtype=np.float32).reshape(-1)
            qv /= max(float(np.linalg.norm(qv)), 1e-9)
            sims = vecs[cand] @ qv
            order = np.argsort(-sims)[:top_n]
            return [docs[cand[int(j)]][1] for j in order]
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
            built = mdata.get("built") or "?"
            state = "on" if cfg["enabled"] else "off"
            show(f"semantic: {state} · model={mdata.get('model')} · {n_docs} prose docs · "
                 f"{sz_mb:.1f} MB fp16 · alpha={cfg['alpha']} · built={built} · runtime={rt}")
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
        vecs = np.load(req["npy"]).astype(np.float32)
        docs = json.loads(Path(req["meta"]).read_text(encoding="utf-8")).get("docs") or []
        prefs = tuple(req["prefixes"])
        excl = set(req.get("exclude") or ())
        cand = [i for i, (_d, p, _s, _m) in enumerate(docs) if p not in excl and p.startswith(prefs)]
        if not cand:
            print("[]")
            return 0
        m = StaticModel.from_pretrained(req["model"])
        qv = np.asarray(m.encode([req["query"]]), dtype=np.float32).reshape(-1)
        qv /= max(float(np.linalg.norm(qv)), 1e-9)
        sims = vecs[cand] @ qv
        order = np.argsort(-sims)[:int(req.get("top_n", 12))]
        print(json.dumps([docs[cand[int(j)]][1] for j in order]))
        return 0
    raise SystemExit(f"unknown semantic helper command: {cmd}")


if __name__ == "__main__":
    raise SystemExit(_cli_helper(sys.argv[1:]))
