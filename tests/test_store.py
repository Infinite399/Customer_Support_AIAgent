"""pgvector round trip. Skips when the local Northstar database is not up."""

import unittest
import uuid

from api.rag.models import Chunk


def _vector(first: float) -> list[float]:
    values = [0.0] * 1536
    values[0] = first
    return values


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            from api.rag.store import PgVectorStore

            self.store = PgVectorStore("postgresql://northstar:northstar@localhost:5432/northstar")
            self.store.ensure_schema()
            with self.store.connect() as conn:
                name = conn.execute("SELECT current_database()").fetchone()[0]
        except Exception as exc:
            self.skipTest(f"postgres is not available: {exc.__class__.__name__}")
        if name != "northstar":
            self.skipTest("connected database is not northstar")
        self.prefix = f"tests/{uuid.uuid4().hex}/"

    def tearDown(self) -> None:
        if not hasattr(self, "store"):
            return
        with self.store.connect() as conn:
            conn.execute("DELETE FROM passages WHERE source_path LIKE %s", (self.prefix + "%",))
            conn.commit()

    def test_filter_runs_before_nearest_neighbors(self) -> None:
        shared = _vector(1.0)
        other = _vector(0.2)
        general = self._chunk("rules.md", ("all",), "General rule")
        enterprise = self._chunk("procedure.md", ("enterprise",), "Enterprise procedure")
        self.store.upsert([general, enterprise], [shared, other])

        pro_hits = self.store.search(shared, ("pro", "all"), 4)
        self.assertEqual([hit.id for hit in pro_hits], [general.id])
        self.assertGreater(pro_hits[0].score, 0.99)

        enterprise_hits = self.store.search(shared, ("enterprise", "all"), 4)
        self.assertEqual({hit.id for hit in enterprise_hits}, {general.id, enterprise.id})
        self.assertEqual(enterprise_hits[0].id, general.id)

    def _chunk(self, name: str, tier: tuple[str, ...], text: str) -> Chunk:
        from api.rag.chunk import make_chunk

        return make_chunk(
            source_path=self.prefix + name,
            title="Store test",
            heading="Store test / Rule",
            tier=tier,
            area="billing",
            source_url="/help/store-test",
            text=text,
        )


if __name__ == "__main__":
    unittest.main()
