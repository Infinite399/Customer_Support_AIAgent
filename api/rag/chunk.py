"""Split policy markdown the way ADR-005 describes.

Heading sections stay whole. A section under 40 tokens joins the next section
in the same file. A section over 500 tokens is split on paragraphs with an
80-token overlap. The last short section has no next section, so it joins the
previous one instead of becoming its own chunk.
"""

from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

from api.rag.config import (
    ALLOWED_TIERS,
    CHUNK_OVERLAP_TOKENS,
    MAX_CHUNK_TOKENS,
    MIN_SECTION_TOKENS,
    TOKEN_ENCODING,
    embedding_model,
)
from api.rag.models import Chunk

_HEADING = re.compile(r"(?m)^## ")


@lru_cache(maxsize=1)
def encoder():
    import tiktoken

    return tiktoken.get_encoding(TOKEN_ENCODING)


def token_count(text: str) -> int:
    if not text:
        return 0
    return len(encoder().encode(text))


def load_corpus(corpus_dir: Path) -> list[Chunk]:
    """Chunk every markdown file directly under corpus_dir, in path order."""
    chunks: list[Chunk] = []
    for path in sorted(corpus_dir.glob("*.md")):
        chunks.extend(chunk_file(path, corpus_dir))
    return chunks


def chunk_file(path: Path, corpus_dir: Path) -> list[Chunk]:
    meta, body = parse_frontmatter(path.read_text(encoding="utf-8"), path)
    sections = merge_short_sections(split_sections(str(meta["title"]), body))
    source_path = path.relative_to(corpus_dir).as_posix()
    chunks: list[Chunk] = []
    for section in sections:
        for text in pieces_with_heading(section):
            chunks.append(
                make_chunk(
                    source_path=source_path,
                    title=str(meta["title"]),
                    heading=section.heading,
                    tier=tuple(meta["tier"]),
                    area=str(meta["area"]),
                    source_url=str(meta["source_url"]),
                    text=text,
                )
            )
    if not chunks:
        raise ValueError(f"{path} produced no chunks")
    return chunks


def parse_frontmatter(raw: str, path: Path) -> tuple[dict[str, object], str]:
    """Read the small YAML subset the corpus uses. Other YAML is rejected."""
    if not raw.startswith("---\n"):
        raise ValueError(f"{path} must start with YAML frontmatter")
    end = raw.find("\n---\n", 4)
    if end == -1:
        raise ValueError(f"{path} frontmatter is not closed")
    fields: dict[str, object] = {}
    for line in raw[4:end].splitlines():
        if not line.strip():
            continue
        if ":" not in line:
            raise ValueError(f"{path} has an unreadable frontmatter line")
        key, value = line.split(":", 1)
        fields[key.strip()] = _parse_value(key.strip(), value.strip(), path)
    missing = [key for key in ("title", "tier", "area", "source_url") if key not in fields]
    if missing:
        raise ValueError(f"{path} is missing {', '.join(missing)}")
    return fields, raw[end + len("\n---\n") :]


class Section:
    def __init__(self, heading: str, text: str) -> None:
        self.heading = heading
        self.text = text.strip()


def split_sections(title: str, body: str) -> list[Section]:
    """Split on `##` at the start of a line. Text before the first heading uses the title."""
    parts = _HEADING.split(body)
    sections: list[Section] = []
    intro = parts[0].strip()
    if intro:
        sections.append(Section(title, intro))
    for part in parts[1:]:
        name, _, text = part.partition("\n")
        heading = name.strip()
        if not heading:
            raise ValueError(f"{title} has an empty ## heading")
        sections.append(Section(f"{title} / {heading}", text.strip()))
    if not sections:
        raise ValueError(f"{title} has an empty body")
    return sections


def merge_short_sections(sections: list[Section]) -> list[Section]:
    merged: list[Section] = []
    pending: Section | None = None
    for section in sections:
        if pending is not None:
            section = _merge_into_next(pending, section)
            pending = None
        if token_count(section.text) < MIN_SECTION_TOKENS:
            pending = section
            continue
        merged.append(section)
    if pending is not None:
        if merged:
            merged[-1] = _merge_into_previous(merged[-1], pending)
        else:
            merged.append(pending)
    return merged


def pieces_with_heading(section: Section) -> list[str]:
    """Prefix every piece with the heading path so a split chunk still names its rule.

    The piece itself is not stripped. The overlap can begin with a space, and
    stripping it would drop tokens from the 80-token window.
    """
    pieces = []
    for piece in split_long(section.text):
        if piece.strip():
            pieces.append(f"{section.heading}\n\n{piece}")
    return pieces


def split_long(text: str) -> list[str]:
    """Split on blank lines once the body passes 500 tokens, overlapping by 80 tokens."""
    if token_count(text) <= MAX_CHUNK_TOKENS:
        return [text.strip()]
    chunks: list[str] = []
    current = ""
    for paragraph in [part.strip() for part in text.split("\n\n") if part.strip()]:
        if token_count(paragraph) > MAX_CHUNK_TOKENS:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(_windows(paragraph))
            continue
        candidate = f"{current}\n\n{paragraph}" if current else paragraph
        if token_count(candidate) <= MAX_CHUNK_TOKENS:
            current = candidate
            continue
        chunks.append(current)
        tail = _token_tail(current, CHUNK_OVERLAP_TOKENS)
        overlapped = f"{tail}\n\n{paragraph}" if tail else paragraph
        # A paragraph that already fills the budget keeps its own window.
        current = overlapped if token_count(overlapped) <= MAX_CHUNK_TOKENS else paragraph
    if current:
        chunks.append(current)
    return chunks


def make_chunk(
    *,
    source_path: str,
    title: str,
    heading: str,
    tier: tuple[str, ...],
    area: str,
    source_url: str,
    text: str,
) -> Chunk:
    # The model is part of the hash so a different embedding model re-embeds the chunk.
    payload = {
        "source_path": source_path,
        "title": title,
        "heading": heading,
        "tier": list(tier),
        "area": area,
        "source_url": source_url,
        "text": text,
        "embedding_model": embedding_model(),
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return Chunk(
        content_hash=digest,
        source_path=source_path,
        title=title,
        heading=heading,
        tier=tier,
        area=area,
        source_url=source_url,
        text=text,
    )


def _parse_value(key: str, value: str, path: Path) -> object:
    if key == "tier":
        return _parse_tier(value, path)
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
    return value


def _parse_tier(value: str, path: Path) -> tuple[str, ...]:
    if not (value.startswith("[") and value.endswith("]")):
        raise ValueError(f"{path} tier must be a list such as [all]")
    parts = tuple(part.strip().strip("\"'") for part in value[1:-1].split(",") if part.strip())
    if not parts:
        raise ValueError(f"{path} tier list is empty")
    unknown = [part for part in parts if part not in ALLOWED_TIERS]
    if unknown:
        raise ValueError(f"{path} has unknown tier {unknown[0]}")
    return parts


def _merge_into_next(short: Section, nxt: Section) -> Section:
    block = _labeled(short)
    return Section(nxt.heading, f"{block}\n\n{nxt.text}".strip())


def _merge_into_previous(prev: Section, short: Section) -> Section:
    return Section(prev.heading, f"{prev.text}\n\n{_labeled(short)}".strip())


def _labeled(section: Section) -> str:
    # The document title is already on the destination heading. A real ## heading is kept.
    if " / " in section.heading:
        return f"{section.heading}\n\n{section.text}".strip()
    return section.text


def _token_tail(text: str, count: int) -> str:
    tokens = encoder().encode(text)
    if len(tokens) <= count:
        return text
    return encoder().decode(tokens[-count:])


def _windows(paragraph: str) -> list[str]:
    tokens = encoder().encode(paragraph)
    step = max(MAX_CHUNK_TOKENS - CHUNK_OVERLAP_TOKENS, 1)
    pieces: list[str] = []
    start = 0
    while start < len(tokens):
        pieces.append(encoder().decode(tokens[start : start + MAX_CHUNK_TOKENS]))
        if start + MAX_CHUNK_TOKENS >= len(tokens):
            break
        start += step
    return pieces
