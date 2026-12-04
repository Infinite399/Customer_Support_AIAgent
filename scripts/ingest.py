"""scripts/: rebuild the pgvector passage index from corpus/.

Usage from the repo root: python scripts/ingest.py
Loads .env, creates the passages table when it is missing, and embeds changed chunks.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> None:
    from dotenv import load_dotenv

    from api.rag.embed import OpenAIEmbedder
    from api.rag.ingest import ingest_corpus
    from api.rag.store import PgVectorStore

    load_dotenv(ROOT / ".env")
    store = PgVectorStore.from_env()
    store.ensure_schema()
    stats = ingest_corpus(ROOT / "corpus", store, OpenAIEmbedder.from_env())
    print(f"embedded={stats.embedded} skipped={stats.skipped} deleted={stats.deleted}")


if __name__ == "__main__":
    main()
