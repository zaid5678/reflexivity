-- 0001_initial: the evidence layer.
--
-- Everything the engine later claims must trace back to a character range in
-- source_documents.raw_text, so raw text is stored verbatim and never rewritten.
-- Migration files must not contain BEGIN/COMMIT; the runner wraps each file in
-- one transaction.

-- One row per corpus file, stored exactly as read.
CREATE TABLE source_documents (
    id            INTEGER PRIMARY KEY,
    file_name     TEXT    NOT NULL UNIQUE,  -- e.g. 'mailbox_001_inbox_395'
    relative_path TEXT    NOT NULL,         -- relative to the corpus directory
    mailbox_owner TEXT,                     -- parsed from file name, if available
    folder_hint   TEXT,                     -- optional folder label
    sha256        TEXT    NOT NULL,
    size_bytes    INTEGER NOT NULL CHECK (size_bytes >= 0),
    raw_text      TEXT    NOT NULL,
    ingested_at   TEXT    NOT NULL          -- ISO-8601 UTC
) STRICT;

CREATE INDEX idx_source_documents_sha256 ON source_documents (sha256);
CREATE INDEX idx_source_documents_owner ON source_documents (mailbox_owner);

-- One row per message block inside a document (files hold 2-7 blocks,
-- outermost / most recent first). Header parsing results arrive in a later migration.
CREATE TABLE message_segments (
    id          INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES source_documents (id) ON DELETE CASCADE,
    position    INTEGER NOT NULL CHECK (position >= 0),  -- 0 = outermost message
    char_start  INTEGER NOT NULL CHECK (char_start >= 0),
    char_end    INTEGER NOT NULL,
    raw_text    TEXT    NOT NULL,  -- equals substr of the document's raw_text
    CHECK (char_end >= char_start),
    UNIQUE (document_id, position)
) STRICT;
