CREATE TABLE entity_extractions (
    extraction_id      TEXT    PRIMARY KEY,
    cache_key          TEXT    NOT NULL UNIQUE,
    canonical_message_id TEXT   NOT NULL REFERENCES messages (message_id)
                               ON DELETE RESTRICT,
    provider           TEXT    NOT NULL CHECK (length(trim(provider)) > 0),
    model              TEXT    NOT NULL CHECK (length(trim(model)) > 0),
    input_hash         TEXT    NOT NULL CHECK (length(input_hash) = 64),
    result_json        TEXT    NOT NULL,
    created_at         TEXT    NOT NULL,
    UNIQUE (extraction_id, canonical_message_id)
) STRICT;

CREATE INDEX idx_entity_extractions_message
    ON entity_extractions (canonical_message_id, created_at);

CREATE TABLE extracted_entity_mentions (
    mention_id              TEXT    PRIMARY KEY,
    extraction_id           TEXT    NOT NULL,
    canonical_message_id    TEXT    NOT NULL,
    message_id              TEXT    NOT NULL,
    document_id             TEXT    NOT NULL,
    mentioned_name          TEXT    NOT NULL CHECK (length(trim(mentioned_name)) > 0),
    entity_type             TEXT    NOT NULL CHECK (entity_type IN
                                ('person', 'organisation', 'project', 'facility', 'station',
                                 'contract', 'invoice', 'payment', 'regulatory_matter',
                                 'legal_dispute', 'tax_assessment', 'agreement',
                                 'infrastructure_asset', 'other', 'ambiguous')),
    alternative_types_json  TEXT    NOT NULL,
    source_quote            TEXT    NOT NULL CHECK (length(source_quote) > 0),
    character_start         INTEGER NOT NULL CHECK (character_start >= 0),
    character_end           INTEGER NOT NULL CHECK (character_end > character_start),
    extraction_confidence   REAL    NOT NULL
                                    CHECK (extraction_confidence >= 0
                                       AND extraction_confidence <= 1),
    contextual_information  TEXT    NOT NULL,
    FOREIGN KEY (extraction_id, canonical_message_id)
        REFERENCES entity_extractions (extraction_id, canonical_message_id)
        ON DELETE CASCADE,
    FOREIGN KEY (message_id, document_id)
        REFERENCES messages (message_id, document_id) ON DELETE RESTRICT,
    FOREIGN KEY (canonical_message_id, document_id)
        REFERENCES messages (message_id, document_id) ON DELETE RESTRICT
) STRICT;

CREATE INDEX idx_extracted_entity_mentions_name
    ON extracted_entity_mentions (mentioned_name, entity_type);
CREATE INDEX idx_extracted_entity_mentions_message
    ON extracted_entity_mentions (message_id, character_start);

CREATE TRIGGER extracted_entity_mentions_source_quote_insert
BEFORE INSERT ON extracted_entity_mentions
WHEN NOT EXISTS (
    SELECT 1 FROM messages
    WHERE message_id = NEW.message_id
      AND document_id = NEW.document_id
      AND NEW.character_end <= length(body)
      AND substr(body, NEW.character_start + 1,
                 NEW.character_end - NEW.character_start) = NEW.source_quote
)
BEGIN
    SELECT RAISE(ABORT, 'entity mention quote does not match canonical message span');
END;

CREATE TRIGGER extracted_entity_mentions_source_quote_update
BEFORE UPDATE OF message_id, document_id, source_quote, character_start, character_end
ON extracted_entity_mentions
WHEN NOT EXISTS (
    SELECT 1 FROM messages
    WHERE message_id = NEW.message_id
      AND document_id = NEW.document_id
      AND NEW.character_end <= length(body)
      AND substr(body, NEW.character_start + 1,
                 NEW.character_end - NEW.character_start) = NEW.source_quote
)
BEGIN
    SELECT RAISE(ABORT, 'entity mention quote does not match canonical message span');
END;
