"""Load a local Markdown/text handbook as a manual DbRetriever.

The manual corpus is split into stable, verbatim-checkable paragraphs and reuses
the existing tokenizer, dense encoder, bundle, and retriever implementations.
No external downloads or model calls are performed here.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import numpy as np

from ..builder.token_flow import tokenize
from .contract import sha256_canonical
from .db_corpus import DbCorpusBundle
from .formal_retrieval import DbRetriever
from .retrieval import DenseEncoder, _bge_dir

MAX_FILE_BYTES = 2_000_000
MAX_TOTAL_CHARS = 1_000_000
MAX_PARAGRAPHS = 4096
MAX_CHUNK_CHARS = 480
MIN_CHUNK_CHARS = 360

HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*$")
SENTENCE_BOUNDARY_RE = re.compile(r"(?<=[。！？；;.!?])")


class ManualCorpusError(ValueError):
    """Raised for a missing, unsupported, empty, or oversized manual corpus."""


def _read_manual(path: Path) -> tuple[bytes, str, str]:
    path = Path(path)
    if not path.exists():
        raise ManualCorpusError("manual corpus does not exist: %s" % path)
    if not path.is_file():
        raise ManualCorpusError("manual corpus is not a file: %s" % path)
    if path.suffix.lower() not in (".md", ".txt"):
        raise ManualCorpusError("manual corpus must be .md or .txt: %s" % path)
    size = path.stat().st_size
    if size <= 0:
        raise ManualCorpusError("manual corpus is empty: %s" % path)
    if size > MAX_FILE_BYTES:
        raise ManualCorpusError(
            "manual corpus exceeds %d bytes: %s" % (MAX_FILE_BYTES, path)
        )
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ManualCorpusError("manual corpus is not valid UTF-8: %s" % path) from exc
    if not text.strip():
        raise ManualCorpusError("manual corpus has no non-blank text: %s" % path)
    if len(text) > MAX_TOTAL_CHARS:
        raise ManualCorpusError(
            "manual corpus exceeds %d characters: %s" % (MAX_TOTAL_CHARS, path)
        )
    return raw, text, hashlib.sha256(raw).hexdigest()


def _blocks(text: str, doc_title: str):
    chapter = doc_title
    buffer = []
    for line_number, line in enumerate(text.splitlines(keepends=True), start=1):
        content = line.rstrip("\r\n")
        if not content.strip():
            if buffer:
                yield buffer, buffer[0][0], buffer[-1][0], chapter
                buffer = []
            continue
        heading = HEADING_RE.match(content)
        if heading:
            if buffer:
                yield buffer, buffer[0][0], buffer[-1][0], chapter
            chapter = heading.group(1).strip() or doc_title
            buffer = [(line_number, line)]
            continue
        buffer.append((line_number, line))
    if buffer:
        yield buffer, buffer[0][0], buffer[-1][0], chapter


def _split_oversize_line(line: str, line_number: int) -> list[str]:
    text = line.rstrip("\r\n")
    chunks = []
    current = ""
    for part in SENTENCE_BOUNDARY_RE.split(text):
        if not part:
            continue
        if len(part) > MAX_CHUNK_CHARS:
            if current:
                chunks.append(current)
                current = ""
            for start in range(0, len(part), MAX_CHUNK_CHARS):
                chunks.append(part[start:start + MAX_CHUNK_CHARS])
        elif current and len(current) + len(part) > MAX_CHUNK_CHARS:
            chunks.append(current)
            current = part
        else:
            current += part
    if current:
        chunks.append(current)
    return chunks


def _split_block(lines: list[tuple[int, str]], chapter: str):
    block_text = "".join(line for _, line in lines).rstrip("\r\n")
    if not block_text.strip():
        return []
    if len(block_text) <= MAX_CHUNK_CHARS:
        return [(block_text, lines[0][0], lines[-1][0], chapter)]
    chunks = []
    current = []
    current_chars = 0

    def flush():
        nonlocal current, current_chars
        if current:
            chunks.append(
                (
                    "".join(line for _, line in current).rstrip("\r\n"),
                    current[0][0],
                    current[-1][0],
                    chapter,
                )
            )
        current = []
        current_chars = 0

    for line_number, line in lines:
        if len(line) > MAX_CHUNK_CHARS:
            flush()
            for piece in _split_oversize_line(line, line_number):
                chunks.append((piece, line_number, line_number, chapter))
            continue
        if current and current_chars + len(line) > MAX_CHUNK_CHARS:
            flush()
        current.append((line_number, line))
        current_chars += len(line)
    flush()
    return chunks


def _paragraphs(path: Path, text: str, file_sha256: str) -> list[dict]:
    doc_id = "manual:" + hashlib.sha256(
        (path.name + "\0" + file_sha256).encode("utf-8")
    ).hexdigest()[:16]
    version_id = "%s:%s" % (doc_id, file_sha256[:12])
    paragraphs = []
    for lines, line_start, line_end, chapter in _blocks(text, path.name):
        for piece, piece_start, piece_end, piece_chapter in _split_block(lines, chapter):
            if not piece.strip():
                continue
            number = len(paragraphs) + 1
            if number > MAX_PARAGRAPHS:
                raise ManualCorpusError(
                    "manual corpus exceeds %d paragraphs: %s" % (MAX_PARAGRAPHS, path)
                )
            article_id = "%s:p%04d" % (doc_id, number)
            paragraphs.append(
                {
                    "rowid": number,
                    "article_id": article_id,
                    "paragraph_id": article_id,
                    "paragraph_no": number,
                    "doc_id": doc_id,
                    "doc_title": path.name,
                    "version_id": version_id,
                    "article_no": "段%d" % number,
                    "chapter": piece_chapter,
                    "text": piece,
                    "line_start": piece_start,
                    "line_end": piece_end,
                    "pdf_page_start": -1,
                    "source_url": "manual://%s" % path.name,
                    "file_sha256": file_sha256,
                    "file_name": path.name,
                }
            )
    if not paragraphs:
        raise ManualCorpusError("manual corpus produced no paragraphs: %s" % path)
    return paragraphs


def load_manual_retriever(path: Path, bge_model_dir: str | None = None) -> DbRetriever:
    """Build a DbRetriever backed by one local manual corpus file."""
    path = Path(path)
    raw, text, file_sha256 = _read_manual(path)
    paragraphs = _paragraphs(path, text, file_sha256)
    texts = [paragraph["text"] for paragraph in paragraphs]
    tokens = [tokenize(piece) for piece in texts]
    encoder = DenseEncoder(_bge_dir(bge_model_dir))
    vectors = np.asarray(encoder.encode(texts), dtype=np.float32)
    if vectors.ndim != 2 or vectors.shape[0] != len(paragraphs):
        raise ManualCorpusError("manual corpus encoder returned an unexpected vector shape")
    identity = {
        "builder_dir": str(path.parent),
        "manual_file": str(path),
        "doc_id": paragraphs[0]["doc_id"],
        "doc_title": path.name,
        "file_sha256": file_sha256,
        "db_sha256": file_sha256,
        "vectors_sha256": hashlib.sha256(vectors.tobytes()).hexdigest(),
        "article_count": len(paragraphs),
        "vector_dim": int(vectors.shape[1]),
        "pc_onnx_sha256": encoder.model_sha256,
        "pc_tokenizer_sha256": encoder.tokenizer_sha256,
        "link_counts": {},
        "build_status": "manual",
    }
    identity["identity_sha256"] = sha256_canonical(identity)
    bundle = DbCorpusBundle(path.parent, identity, paragraphs, tokens, [], vectors)
    return DbRetriever(bundle, bge_model_dir=bge_model_dir)