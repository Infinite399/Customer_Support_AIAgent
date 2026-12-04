"""Chunking rules: headings, short-section merge, and the 500/80 split."""

import unittest
from pathlib import Path

from api.rag.chunk import chunk_file, encoder, load_corpus, token_count

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "corpus"


class ChunkTests(unittest.TestCase):
    def test_corpus_covers_the_worked_turns(self) -> None:
        chunks = load_corpus(CORPUS)
        titles = {chunk.title for chunk in chunks}
        self.assertTrue(
            {"Plan changes", "Seat changes", "Invoices", "Password reset", "Free plan", "Pro plan", "Enterprise plan", "Mobile app"}
            <= titles
        )

        seat_rule = [
            chunk
            for chunk in chunks
            if chunk.title == "Plan changes" and "Adding or removing seats is an Enterprise change." in chunk.text
        ]
        self.assertEqual(len(seat_rule), 1)
        self.assertEqual(seat_rule[0].tier, ("all",))
        self.assertIn("Applies to every current plan.", seat_rule[0].text)
        self.assertEqual(seat_rule[0].heading, "Plan changes / Seats")

        procedures = [chunk for chunk in chunks if chunk.source_path == "seat-changes.md"]
        self.assertTrue(procedures)
        self.assertTrue(all(chunk.tier == ("enterprise",) for chunk in procedures))

        mobile = " ".join(chunk.text.lower() for chunk in chunks if chunk.title == "Mobile app")
        self.assertNotIn("widget", mobile)

    def test_hash_is_stable(self) -> None:
        first = chunk_file(CORPUS / "invoices.md", CORPUS)
        second = chunk_file(CORPUS / "invoices.md", CORPUS)
        self.assertEqual([chunk.content_hash for chunk in first], [chunk.content_hash for chunk in second])

    def test_long_section_overlaps_by_eighty_tokens(self) -> None:
        enc = encoder()
        paragraph = "policy"
        while token_count(paragraph) < 120:
            paragraph += " policy"
        body = "\n\n".join([paragraph] * 6)
        raw = "---\ntitle: Long rule\ntier: [all]\narea: billing\nsource_url: /help/long\n---\n\n## Detail\n\n" + body
        path = ROOT / "tests" / "_long.md"
        path.write_text(raw, encoding="utf-8")
        try:
            chunks = chunk_file(path, ROOT / "tests")
        finally:
            path.unlink()
        self.assertGreaterEqual(len(chunks), 2)
        first_body = chunks[0].text.split("\n\n", 1)[1]
        second_body = chunks[1].text.split("\n\n", 1)[1]
        self.assertLessEqual(token_count(first_body), 500)
        tail = enc.decode(enc.encode(first_body)[-80:])
        self.assertTrue(second_body.startswith(tail))

    def test_trailing_short_section_joins_the_previous_one(self) -> None:
        raw = """---
title: Notes
tier: [pro]
area: plans
source_url: /help/notes
---

## Main

Pro customers can ask support to resend an invoice when the contract is active. The invoice goes to the email on the verified account. Support reads the confirmation code back only after the action returns one. A past-due contract blocks the resend until billing is current, and support does not invent a charge amount or a paid date.

## Tiny

See the specialist.
"""
        path = ROOT / "tests" / "_short.md"
        path.write_text(raw, encoding="utf-8")
        try:
            chunks = chunk_file(path, ROOT / "tests")
        finally:
            path.unlink()
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].heading, "Notes / Main")
        self.assertIn("Notes / Tiny", chunks[0].text)
        self.assertIn("See the specialist.", chunks[0].text)


class IngestHashTests(unittest.TestCase):
    def test_unchanged_chunks_are_not_embedded_again(self) -> None:
        from api.rag.ingest import index_chunks

        chunks = load_corpus(CORPUS)
        store = _MemoryStore()
        embedder = _CountingEmbedder()
        first = index_chunks(chunks, store, embedder)
        second = index_chunks(chunks, store, embedder)
        self.assertEqual(first.embedded, len(chunks))
        self.assertEqual(first.skipped, 0)
        self.assertEqual(second.embedded, 0)
        self.assertEqual(second.skipped, len(chunks))
        self.assertEqual(embedder.calls, len(chunks))

        removed = index_chunks(chunks[:1], store, embedder)
        self.assertEqual(removed.deleted, len(chunks) - 1)
        self.assertEqual(set(store.rows), {chunks[0].content_hash})


class _MemoryStore:
    def __init__(self) -> None:
        self.rows: dict[str, object] = {}

    def existing_hashes(self) -> set[str]:
        return set(self.rows)

    def upsert(self, chunks, vectors) -> None:
        for chunk, vector in zip(chunks, vectors):
            self.rows[chunk.content_hash] = vector

    def delete_except(self, keep_hashes: set[str]) -> int:
        stale = [key for key in self.rows if key not in keep_hashes]
        for key in stale:
            del self.rows[key]
        return len(stale)


class _CountingEmbedder:
    def __init__(self) -> None:
        self.calls = 0

    def embed(self, texts):
        self.calls += len(texts)
        return [[0.0, 0.1, 0.2] for _ in texts]


if __name__ == "__main__":
    unittest.main()
