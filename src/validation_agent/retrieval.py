"""Retrieval over the pack's own files (design doc §5.3, §12 step 8).

Option A (user decision, 2026-12-23): the ``Retriever`` interface
lands now with a pure-Python lexical (BM25) implementation — zero
new dependencies. The corpus is small (the pack's requirements,
instruction and context files), so lexical ranking is honest work,
not a placeholder. A Hugging Face embedding implementation later
swaps in behind the same interface; planner/generator code does
not change.

RAG is an optional capability, never a gate (§5.3): a missing
corpus, an unreadable file, or no match all yield ``[]`` and the
planner works exactly as before. Every hit carries its pack-
relative ``source`` so prompts can attribute what was retrieved.
"""

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

# Corpus directories, relative to the pack's input/ (the layout the
# demo pack uses); a pack without input/ falls back to the same
# names at the pack root.
_CORPUS_DIRS = ("requirements", "instruction", "context")
_TEXT_SUFFIXES = {".md", ".txt", ".rst", ".yaml", ".yml"}
# Chunks are paragraph groups up to roughly this many characters:
# whole files would swamp a prompt, single lines lose context.
_CHUNK_CHARS = 1200
_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


@dataclass(frozen=True)
class RetrievedDoc:
    content: str
    source: str  # pack-relative, e.g. "input/requirements/requirements_power_window.md"
    score: float


class Retriever(Protocol):
    """Retrieval interface (§5.3). Implementations may be swapped;
    this shape may not."""

    def retrieve(
        self, query: str, *, top_k: int = 5
    ) -> list[RetrievedDoc]: ...


def _tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def _chunks(text: str) -> list[str]:
    """Paragraph-group chunks; a single over-long paragraph is kept
    whole rather than cut mid-sentence."""
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if current and size + len(paragraph) > _CHUNK_CHARS:
            chunks.append("\n\n".join(current))
            current, size = [], 0
        current.append(paragraph)
        size += len(paragraph)
    if current:
        chunks.append("\n\n".join(current))
    return chunks


class LexicalRetriever:
    """BM25 over pack text files, stdlib only.

    The index is built once at construction (the pack does not
    change mid-run). Files that cannot be read are skipped, not
    fatal — retrieval must never take the planner down with it.
    """

    def __init__(self, pack_root: Path):
        self._pack_root = Path(pack_root)
        self._docs: list[tuple[str, str, Counter]] = []  # source, content, tf
        self._doc_freq: Counter = Counter()
        self._avg_len = 0.0
        self._build()

    def _corpus_files(self) -> list[Path]:
        files: list[Path] = []
        for name in _CORPUS_DIRS:
            for base in (self._pack_root / "input" / name,
                         self._pack_root / name):
                if base.is_dir():
                    files.extend(
                        path
                        for path in sorted(base.rglob("*"))
                        if path.is_file()
                        and path.suffix.lower() in _TEXT_SUFFIXES
                    )
                    break  # input/ layout wins; don't double-index
        return files

    def _build(self) -> None:
        total_len = 0
        for path in self._corpus_files():
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            source = path.relative_to(self._pack_root).as_posix()
            for chunk in _chunks(text):
                counts = Counter(_tokenize(chunk))
                if not counts:
                    continue
                self._docs.append((source, chunk, counts))
                self._doc_freq.update(counts.keys())
                total_len += sum(counts.values())
        if self._docs:
            self._avg_len = total_len / len(self._docs)

    def retrieve(
        self, query: str, *, top_k: int = 5
    ) -> list[RetrievedDoc]:
        """Best-matching chunks first; only real matches (score > 0)
        are returned, so no-match is ``[]``, never filler."""
        terms = _tokenize(query or "")
        if not terms or not self._docs or top_k <= 0:
            return []
        n_docs = len(self._docs)
        # BM25 constants (standard defaults).
        k1, b = 1.5, 0.75
        scored: list[RetrievedDoc] = []
        for source, content, counts in self._docs:
            doc_len = sum(counts.values())
            score = 0.0
            for term in set(terms):
                freq = counts.get(term, 0)
                if not freq:
                    continue
                df = self._doc_freq[term]
                idf = math.log(1 + (n_docs - df + 0.5) / (df + 0.5))
                denom = freq + k1 * (
                    1 - b + b * doc_len / (self._avg_len or 1)
                )
                score += idf * freq * (k1 + 1) / denom
            if score > 0:
                scored.append(
                    RetrievedDoc(content=content, source=source, score=score)
                )
        scored.sort(key=lambda doc: (-doc.score, doc.source))
        return scored[:top_k]


def build_retriever(pack_root: Path, settings=None) -> Retriever:
    """Factory (§5.3). ``settings`` is accepted now so the driver
    call site does not change when an embedding implementation
    needs model config from it; the lexical implementation reads
    nothing from it."""
    return LexicalRetriever(Path(pack_root))
