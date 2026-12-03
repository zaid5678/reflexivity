"""Read source documents without altering their text or bytes."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from email_intelligence.models import Document

_FILENAME_HINTS = re.compile(r"^(?P<owner>.+?)_inbox(?:_?(?P<folder>.+))?$", re.I)


def load_document(path: Path, corpus_dir: Path) -> Document:
    """Read one UTF-8 document and assign an ID stable across repeat imports."""
    resolved_root = corpus_dir.resolve()
    resolved_path = path.resolve()
    relative_path = resolved_path.relative_to(resolved_root).as_posix()
    raw_bytes = resolved_path.read_bytes()
    raw_text = raw_bytes.decode("utf-8")
    digest = hashlib.sha256(raw_bytes).hexdigest()
    document_id = str(
        uuid5(NAMESPACE_URL, f"email-intelligence:document:{relative_path}:{digest}")
    )
    match = _FILENAME_HINTS.match(resolved_path.stem)
    mailbox_owner = match.group("owner") if match else None
    folder_hint = match.group("folder") if match else None
    if folder_hint and folder_hint.isdecimal():
        folder_hint = None
    if not folder_hint and resolved_path.parent != resolved_root:
        folder_hint = resolved_path.parent.relative_to(resolved_root).as_posix()

    return Document(
        document_id=document_id,
        file_name=resolved_path.name,
        relative_path=relative_path,
        mailbox_owner=mailbox_owner,
        folder_hint=folder_hint,
        sha256=digest,
        size_bytes=len(raw_bytes),
        raw_text=raw_text,
        metadata={"source_encoding": "utf-8"},
    )


def discover_documents(corpus_dir: Path) -> list[Path]:
    """Find regular files recursively in deterministic relative-path order."""
    root = corpus_dir.resolve()
    return sorted(
        (path for path in root.rglob("*") if path.is_file() and not path.name.startswith(".")),
        key=lambda path: path.relative_to(root).as_posix().casefold(),
    )


__all__ = ["discover_documents", "load_document"]
