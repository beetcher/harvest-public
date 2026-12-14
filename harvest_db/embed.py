"""Chunk by a recipe, then embed the chunks that have no vector for the model yet (order 008).

    python -m harvest_db.embed [--recipe recipes/exchange-v1.toml] [--db PATH] [--dry-run]

Local only: sentence-transformers on the Mac (mps when available), no API, no key. HARVEST_EMBEDDER=fake uses a
word-hashing stand-in for tests; its vectors are stored under their own model id, never mixed with real ones.
Resumable: commits each batch, and a second run embeds nothing new. Everything it writes is in harvest-derived.db
(order 010): delete that file and this command makes it again.

Order 013: before anything is written it estimates the bytes to be added and stops if free disk would end under
config.MIN_FREE_GB. --dry-run prints the chunk counts, the chunks over the token limit (must be 0) and the estimate.
Order 039: --dry-run also prints the chunks to add and to remove, and the vectors the real run would make (new chunks
plus held chunks still without a vector), so the work is seen before it starts.
"""

import argparse
import os
import sys

import numpy as np

import config
from harvest_db import chunk, db, files

FAKE_MODEL_ID = "fake:word-hash-384"


def model_id(recipe) -> str:
    """The id a recipe's vectors are stored under, without loading the model."""
    return FAKE_MODEL_ID if os.environ.get("HARVEST_EMBEDDER") == "fake" else "local:" + recipe["embed"]["model"]


class FakeEmbedder:
    """Tests only. Word hashing into 384 numbers (tools/embedder.fake_embed)."""
    limit = 512

    def __init__(self, recipe):
        self.model_id = FAKE_MODEL_ID
        self.dim = 384
        self.query_prefix = ""
        self.tokens = chunk.Tokens({"chunk": {"max_tokens": self.limit}, "embed": recipe["embed"]})

    def encode(self, texts):
        from common.embedder import fake_embed
        return np.asarray([fake_embed(t) for t in texts], dtype=np.float32)

    def over_limit(self, texts):
        return sum(1 for t in texts if self.tokens.over(t))


class LocalEmbedder:
    def __init__(self, recipe):
        e = recipe["embed"]
        from sentence_transformers import (
            SentenceTransformer,  # heavy import, only when really embedding
        )
        device = e["device"]
        if device == "auto":
            import torch
            device = "mps" if torch.backends.mps.is_available() else "cpu"
        self.model = SentenceTransformer(e["model"], device=device)
        self.model_id = "local:" + e["model"]
        self.dim = self.model.get_sentence_embedding_dimension()
        self.limit = self.model.max_seq_length
        self.query_prefix = e["query_prefix"]
        print(f"model {e['model']} on {device}, {self.dim} dims, limit {self.limit} tokens")

    def encode(self, texts):
        return np.asarray(self.model.encode(texts, normalize_embeddings=True, show_progress_bar=False),
                          dtype=np.float32)

    def over_limit(self, texts):
        ids = self.model.tokenizer(texts, add_special_tokens=True, truncation=False)["input_ids"]
        return sum(1 for x in ids if len(x) > self.limit)


def embedder(recipe):
    return FakeEmbedder(recipe) if os.environ.get("HARVEST_EMBEDDER") == "fake" else LocalEmbedder(recipe)


def normalize(m: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (m / norms).astype(np.float32)


def space_check(conn, recipe, dry_run=False):
    """CHECK for chunk.build: stop before writing if the new rows would leave free disk under the floor."""
    def check(stats):
        stop = files.disk_stop(stats["est_bytes"], f"recipe {recipe['name']} (about {stats['to_add']:,} new chunks "
                               "with vectors)", db.derived_file(conn).parent)
        if not stop:
            print(f"disk: fine ({files.gb(files.free_bytes(db.derived_file(conn).parent))} free, "
                  f"floor {config.MIN_FREE_GB:g} GB)")
            return
        others = [r[0] for r in conn.execute("SELECT name FROM recipes WHERE name != ? ORDER BY name",
                                             (recipe["name"],))]
        dim = 384 if os.environ.get("HARVEST_EMBEDDER") == "fake" else 768
        for name in others:
            stop += (f"\nBoth recipes do not fit at once. Retiring {name} first frees about "
                     f"{files.gb(chunk.recipe_bytes(conn, name, dim))}: python -m harvest_db.recipes --retire "
                     f"{name} --force (search then has no vectors until this embed finishes).")
        if dry_run:
            print("dry run would stop here: " + stop)
            return
        raise SystemExit(stop)
    return check


def run(conn, recipe, dry_run=False) -> dict:
    db.bind_recipe(conn, recipe)
    stats = chunk.build(conn, recipe, write=not dry_run, check=space_check(conn, recipe, dry_run))
    chunk.print_stats(stats)
    if dry_run:
        # Order 039: the vectors the real run would make: the new chunks, plus held chunks still without a vector.
        mid = model_id(recipe)
        held = conn.execute("SELECT COUNT(*) FROM chunks c WHERE recipe=? AND NOT EXISTS (SELECT 1 FROM embeddings e "
                            "WHERE e.chunk_key=c.chunk_key AND e.model_id=?)", (recipe["name"], mid)).fetchone()[0]
        stats.update({"vectors_waiting": held, "vectors_to_make": stats["to_add"] + held})
        print(f"  vectors to make with {mid}: {stats['to_add'] + held:,} ({stats['to_add']:,} new chunks, "
              f"{held:,} held chunks still without one)")
        print("dry run: nothing written, nothing embedded")
        return stats
    print(f"  new chunks {stats['new_chunks']:,}, removed {stats['removed_chunks']:,}")
    db.rebuild_titles(conn)   # order 010: a fresh harvest-derived.db gets its title index back too
    conn.commit()
    emb = embedder(recipe)
    conn.execute("INSERT OR IGNORE INTO embedding_models VALUES (?,?,1,?)",
                 (emb.model_id, emb.dim, f"recipe {recipe['name']}"))
    conn.commit()
    pending = conn.execute(
        "SELECT chunk_key, text FROM chunks c WHERE recipe=? AND NOT EXISTS "
        "(SELECT 1 FROM embeddings e WHERE e.chunk_key=c.chunk_key AND e.model_id=?) ORDER BY chunk_key",
        (recipe["name"], emb.model_id)).fetchall()
    total, done, over = len(pending), 0, 0
    print(f"to embed: {total:,} chunks with {emb.model_id}")
    bs = int(recipe["embed"]["batch_size"])
    for i in range(0, total, bs):
        batch = pending[i:i + bs]
        texts = [r["text"] for r in batch]
        over += emb.over_limit(texts)
        vecs = normalize(emb.encode(texts))
        conn.executemany("INSERT OR IGNORE INTO embeddings VALUES (?,?,?)",
                         [(r["chunk_key"], emb.model_id, v.astype("<f4").tobytes()) for r, v in zip(batch, vecs)])
        conn.commit()
        done += len(batch)
        print(f"  embedded {done:,}/{total:,}", flush=True)
    print(f"chunks longer than the model's limit ({emb.limit}): {over:,}")
    stats.update({"embedded": done, "over_limit": over, "model_id": emb.model_id})
    return stats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--recipe", help="recipe file (default recipes/exchange-v1.toml)")
    ap.add_argument("--db", help="harvest.db (default ~/HarvestLibrary/harvest.db, or HARVEST_DB); the derived file sits beside it")
    ap.add_argument("--dry-run", action="store_true", help="print chunk counts and word sizes; write nothing")
    a = ap.parse_args(argv)
    recipe = db.load_recipe(a.recipe)
    conn = db.connect(db.db_path(a.db))
    try:
        run(conn, recipe, a.dry_run)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
