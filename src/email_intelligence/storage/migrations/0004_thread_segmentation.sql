ALTER TABLE messages ADD COLUMN authored_body TEXT;
ALTER TABLE messages ADD COLUMN quoted_body TEXT;
ALTER TABLE messages ADD COLUMN is_quoted INTEGER NOT NULL DEFAULT 0
    CHECK (is_quoted IN (0, 1));
ALTER TABLE messages ADD COLUMN segmentation_confidence TEXT NOT NULL DEFAULT 'HIGH'
    CHECK (segmentation_confidence IN ('HIGH', 'MEDIUM', 'LOW'));

CREATE TABLE message_relationships (
    relationship_id   TEXT    PRIMARY KEY,
    document_id       TEXT    NOT NULL REFERENCES source_documents (document_id)
                              ON DELETE RESTRICT,
    relationship_type TEXT    NOT NULL CHECK (relationship_type IN
                              ('CONTAINS', 'REPLIES_TO', 'FORWARDS', 'QUOTES')),
    source_message_id TEXT    REFERENCES messages (message_id) ON DELETE CASCADE,
    target_message_id TEXT    NOT NULL REFERENCES messages (message_id) ON DELETE CASCADE,
    character_start   INTEGER CHECK (character_start IS NULL OR character_start >= 0),
    character_end     INTEGER CHECK (character_end IS NULL OR character_end > 0),
    confidence        TEXT    NOT NULL CHECK (confidence IN ('HIGH', 'MEDIUM', 'LOW')),
    CHECK (
        (relationship_type = 'CONTAINS' AND source_message_id IS NULL)
        OR (relationship_type <> 'CONTAINS' AND source_message_id IS NOT NULL)
    ),
    CHECK (source_message_id IS NULL OR source_message_id <> target_message_id),
    CHECK (
        (character_start IS NULL AND character_end IS NULL)
        OR (character_start IS NOT NULL AND character_end IS NOT NULL
            AND character_end > character_start)
    )
) STRICT;

CREATE UNIQUE INDEX idx_message_relationships_contains
    ON message_relationships (document_id, target_message_id)
    WHERE relationship_type = 'CONTAINS';
CREATE UNIQUE INDEX idx_message_relationships_edges
    ON message_relationships (
        document_id, relationship_type, source_message_id, target_message_id
    )
    WHERE relationship_type <> 'CONTAINS';
CREATE INDEX idx_message_relationships_source
    ON message_relationships (source_message_id, relationship_type);
CREATE INDEX idx_message_relationships_target
    ON message_relationships (target_message_id, relationship_type);

CREATE TRIGGER message_relationships_valid_insert
BEFORE INSERT ON message_relationships
WHEN
    (NEW.relationship_type = 'CONTAINS' AND NOT EXISTS (
        SELECT 1 FROM messages
        WHERE message_id = NEW.target_message_id
          AND document_id = NEW.document_id
    ))
    OR (NEW.relationship_type <> 'CONTAINS' AND NOT EXISTS (
        SELECT 1
        FROM messages AS source
        JOIN messages AS target
          ON target.message_id = NEW.target_message_id
        WHERE source.message_id = NEW.source_message_id
          AND source.document_id = NEW.document_id
          AND target.document_id = NEW.document_id
    ))
    OR (NEW.character_end IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM source_documents
        WHERE document_id = NEW.document_id
          AND NEW.character_end <= length(raw_text)
    ))
BEGIN
    SELECT RAISE(ABORT, 'message relationship endpoints or source span do not match document');
END;

CREATE TRIGGER message_relationships_valid_update
BEFORE UPDATE ON message_relationships
WHEN
    (NEW.relationship_type = 'CONTAINS' AND NOT EXISTS (
        SELECT 1 FROM messages
        WHERE message_id = NEW.target_message_id
          AND document_id = NEW.document_id
    ))
    OR (NEW.relationship_type <> 'CONTAINS' AND NOT EXISTS (
        SELECT 1
        FROM messages AS source
        JOIN messages AS target
          ON target.message_id = NEW.target_message_id
        WHERE source.message_id = NEW.source_message_id
          AND source.document_id = NEW.document_id
          AND target.document_id = NEW.document_id
    ))
    OR (NEW.character_end IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM source_documents
        WHERE document_id = NEW.document_id
          AND NEW.character_end <= length(raw_text)
    ))
BEGIN
    SELECT RAISE(ABORT, 'message relationship endpoints or source span do not match document');
END;
