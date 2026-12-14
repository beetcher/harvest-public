"""Turn text into a vector the same way the archive did.

The real embedder must match MyChatArchive exactly (same model, no prefix), or a
question's vector won't line up with the stored ones and semantic search quietly
returns junk. That's why the plan pins torch and sentence-transformers to the
app's versions.

The fake embedder exists only so the cloud draft can be tested without the 2 GB
ML stack. It hashes words into 384 buckets, with a tiny synonym table so the
"oddly worded" test question has something to find in the sample archive.
Never point it at the real archive.
"""

import hashlib
import math
import re
import time

import config
from common import tracelog

_model = None


def embed(text: str) -> list[float]:
    if config.EMBEDDER == "fake":
        return fake_embed(text)
    return _real_embed(text)


def _real_embed(text: str) -> list[float]:
    global _model
    if _model is None:
        t_import = time.monotonic()
        from sentence_transformers import SentenceTransformer  # heavy import

        t0 = time.monotonic()
        _model = SentenceTransformer(config.EMBEDDING_MODEL)
        tracelog.emit("embedder_load", model=config.EMBEDDING_MODEL, secs=time.monotonic() - t_import,
                      import_secs=t0 - t_import)
    vec = _model.encode([text], show_progress_bar=False)[0]
    return [float(x) for x in vec]


# --- fake ---------------------------------------------------------------------

_SYNONYMS = {
    "shuttle": "bus", "shuttles": "bus", "coach": "bus", "transit": "bus",
    "university": "college", "universities": "college", "campus": "college",
    "campuses": "college", "vehicle": "bus", "vehicles": "bus", "van": "bus",
    "camping": "campground", "campsite": "campground", "rv": "campground",
    "car": "bmw", "suv": "bmw", "x3": "bmw",
    "kids": "children", "child": "children",
}
_STOP = set("a an the and or of to in on for is was what did i my me have has ever about "
            "with it that this do does any we you be been around ever".split())


def _tokens(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if w in _STOP:
            continue
        w = _SYNONYMS.get(w, w)
        if len(w) > 3 and w.endswith("s"):
            w = w[:-1]
        out.append(w)
    return out


def fake_embed(text: str) -> list[float]:
    vec = [0.0] * config.EMBEDDING_DIM
    for tok in _tokens(text):
        h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
        vec[h % config.EMBEDDING_DIM] += 1.0 if (h >> 9) & 1 else -1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]
