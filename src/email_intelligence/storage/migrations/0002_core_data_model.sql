-- Core records. source_documents remains the immutable source-of-truth document table;
-- document_id adds a stable external identifier without replacing its existing row id.
ALTER TABLE source_documents ADD COLUMN document_id TEXT;
ALTER TABLE source_documents ADD COLUMN metadata_json TEXT NOT NULL DEFAULT '{}';

UPDATE source_documents
SET document_id = lower(hex(randomblob(16)))
WHERE document_id IS NULL;

CREATE UNIQUE INDEX idx_source_documents_document_id
    ON source_documents (document_id);

CREATE TRIGGER source_documents_document_id_required_insert
BEFORE INSERT ON source_documents
WHEN NEW.document_id IS NULL OR length(trim(NEW.document_id)) = 0
BEGIN
    SELECT RAISE(ABORT, 'source document document_id is required');
END;

CREATE TRIGGER source_documents_document_id_immutable
BEFORE UPDATE OF document_id ON source_documents
WHEN NEW.document_id IS NOT OLD.document_id
BEGIN
    SELECT RAISE(ABORT, 'source document identity is immutable');
END;

CREATE TRIGGER source_documents_content_immutable
BEFORE UPDATE OF raw_text, sha256, size_bytes ON source_documents
WHEN NEW.raw_text IS NOT OLD.raw_text
  OR NEW.sha256 IS NOT OLD.sha256
  OR NEW.size_bytes IS NOT OLD.size_bytes
BEGIN
    SELECT RAISE(ABORT, 'source document content is immutable');
END;

CREATE TRIGGER source_documents_no_delete
BEFORE DELETE ON source_documents
BEGIN
    SELECT RAISE(ABORT, 'source documents are immutable');
END;

CREATE TABLE messages (
    message_id          TEXT    PRIMARY KEY,
    document_id         TEXT    NOT NULL REFERENCES source_documents (document_id)
                                ON DELETE CASCADE,
    segment_id          INTEGER UNIQUE REFERENCES message_segments (id)
                                ON DELETE SET NULL,
    sender              TEXT,
    sender_entity_id    TEXT REFERENCES entities (entity_id) ON DELETE SET NULL,
    subject             TEXT,
    sent_at             TEXT,
    body                TEXT    NOT NULL,
    body_hash           TEXT    NOT NULL
                                CHECK (length(body_hash) = 64
                                   AND body_hash NOT GLOB '*[^0-9a-f]*'),
    thread_id           TEXT,
    message_type        TEXT    NOT NULL CHECK (length(trim(message_type)) > 0),
    processing_status   TEXT    NOT NULL CHECK (processing_status IN
                                ('pending', 'in_progress', 'completed', 'failed', 'skipped')),
    UNIQUE (message_id, document_id)
) STRICT;

CREATE TABLE message_recipients (
    message_id      TEXT    NOT NULL REFERENCES messages (message_id) ON DELETE CASCADE,
    position        INTEGER NOT NULL CHECK (position >= 0),
    recipient_text  TEXT    NOT NULL,
    PRIMARY KEY (message_id, position)
) STRICT;

CREATE TABLE entities (
    entity_id       TEXT    PRIMARY KEY,
    entity_type     TEXT    NOT NULL CHECK (length(trim(entity_type)) > 0),
    canonical_name  TEXT    NOT NULL CHECK (length(trim(canonical_name)) > 0),
    metadata_json   TEXT    NOT NULL DEFAULT '{}'
) STRICT;

CREATE TABLE entity_aliases (
    alias_id            TEXT    PRIMARY KEY,
    entity_id           TEXT    NOT NULL REFERENCES entities (entity_id) ON DELETE CASCADE,
    alias_text          TEXT    NOT NULL CHECK (length(trim(alias_text)) > 0),
    normalized_alias    TEXT    NOT NULL CHECK (length(trim(normalized_alias)) > 0),
    alias_type          TEXT    NOT NULL CHECK (alias_type IN
                                ('email', 'display_name', 'other')),
    source_message_id   TEXT REFERENCES messages (message_id) ON DELETE SET NULL,
    created_at          TEXT    NOT NULL,
    position            INTEGER NOT NULL CHECK (position >= 0),
    UNIQUE (entity_id, normalized_alias),
    UNIQUE (entity_id, position)
) STRICT;

CREATE INDEX idx_entity_aliases_normalized
    ON entity_aliases (normalized_alias);

CREATE TABLE processing_runs (
    processing_run_id  TEXT    PRIMARY KEY,
    stage              TEXT    NOT NULL CHECK (length(trim(stage)) > 0),
    status             TEXT    NOT NULL CHECK (status IN
                                ('pending', 'in_progress', 'completed', 'failed', 'cancelled')),
    started_at         TEXT    NOT NULL,
    completed_at       TEXT,
    parameters_json    TEXT    NOT NULL DEFAULT '{}',
    error_message      TEXT
) STRICT;

CREATE TABLE assertions (
    assertion_id            TEXT    PRIMARY KEY,
    subject_entity_id       TEXT    NOT NULL REFERENCES entities (entity_id) ON DELETE RESTRICT,
    predicate               TEXT    NOT NULL CHECK (length(trim(predicate)) > 0),
    object_value            TEXT,
    object_entity_id        TEXT REFERENCES entities (entity_id) ON DELETE RESTRICT,
    value_qualifier         TEXT    NOT NULL CHECK (value_qualifier IN
                                    ('exact', 'approximate', 'rounded', 'range', 'unspecified')),
    polarity                INTEGER NOT NULL CHECK (polarity IN (0, 1)),
    certainty               REAL    NOT NULL CHECK (certainty >= 0 AND certainty <= 1),
    epistemic_status        TEXT    NOT NULL CHECK (epistemic_status IN
                                    ('asserted', 'reported', 'believed', 'alleged',
                                     'inferred', 'hypothetical', 'unknown')),
    temporal_status         TEXT    NOT NULL CHECK (temporal_status IN
                                    ('actual', 'proposed', 'planned', 'historical',
                                     'estimated', 'unknown')),
    valid_from              TEXT,
    valid_to                TEXT,
    asserted_at             TEXT    NOT NULL,
    source_message_id       TEXT    NOT NULL REFERENCES messages (message_id)
                                    ON DELETE RESTRICT,
    extraction_confidence   REAL    NOT NULL
                                    CHECK (extraction_confidence >= 0
                                       AND extraction_confidence <= 1),
    supersedes_assertion_id TEXT REFERENCES assertions (assertion_id)
                                    ON DELETE RESTRICT,
    CHECK (object_value IS NOT NULL OR object_entity_id IS NOT NULL),
    CHECK (valid_from IS NULL OR valid_to IS NULL OR valid_from <= valid_to),
    CHECK (supersedes_assertion_id IS NULL
        OR supersedes_assertion_id <> assertion_id),
    UNIQUE (assertion_id, subject_entity_id, predicate, object_entity_id)
) STRICT;

CREATE INDEX idx_assertions_subject_predicate
    ON assertions (subject_entity_id, predicate, asserted_at);
CREATE INDEX idx_assertions_object_entity
    ON assertions (object_entity_id) WHERE object_entity_id IS NOT NULL;
CREATE INDEX idx_assertions_source_message
    ON assertions (source_message_id);

CREATE TRIGGER assertions_no_update
BEFORE UPDATE ON assertions
BEGIN
    SELECT RAISE(ABORT, 'assertions are append-only; create a superseding assertion');
END;

CREATE TRIGGER assertions_no_delete
BEFORE DELETE ON assertions
BEGIN
    SELECT RAISE(ABORT, 'assertions are append-only');
END;

CREATE TABLE relationships (
    relationship_id     TEXT    PRIMARY KEY,
    assertion_id        TEXT    NOT NULL UNIQUE REFERENCES assertions (assertion_id)
                                ON DELETE RESTRICT,
    subject_entity_id   TEXT    NOT NULL REFERENCES entities (entity_id) ON DELETE RESTRICT,
    predicate           TEXT    NOT NULL CHECK (length(trim(predicate)) > 0),
    object_entity_id    TEXT    NOT NULL REFERENCES entities (entity_id) ON DELETE RESTRICT
) STRICT;

CREATE TRIGGER relationships_match_assertion
BEFORE INSERT ON relationships
WHEN NOT EXISTS (
    SELECT 1
    FROM assertions
    WHERE assertion_id = NEW.assertion_id
      AND subject_entity_id = NEW.subject_entity_id
      AND predicate = NEW.predicate
      AND object_entity_id = NEW.object_entity_id
)
BEGIN
    SELECT RAISE(ABORT, 'relationship must match its entity-to-entity assertion');
END;

CREATE TRIGGER relationships_update_match_assertion
BEFORE UPDATE ON relationships
WHEN NOT EXISTS (
    SELECT 1
    FROM assertions
    WHERE assertion_id = NEW.assertion_id
      AND subject_entity_id = NEW.subject_entity_id
      AND predicate = NEW.predicate
      AND object_entity_id = NEW.object_entity_id
)
BEGIN
    SELECT RAISE(ABORT, 'relationship must match its entity-to-entity assertion');
END;

CREATE TRIGGER relationships_no_delete
BEFORE DELETE ON relationships
BEGIN
    SELECT RAISE(ABORT, 'relationships are append-only');
END;

CREATE INDEX idx_relationships_subject_predicate
    ON relationships (subject_entity_id, predicate);
CREATE INDEX idx_relationships_object_entity
    ON relationships (object_entity_id);

CREATE TABLE evidence (
    evidence_id     TEXT    PRIMARY KEY,
    document_id    TEXT    NOT NULL REFERENCES source_documents (document_id)
                           ON DELETE CASCADE,
    message_id     TEXT    NOT NULL,
    exact_quote    TEXT    NOT NULL CHECK (length(exact_quote) > 0),
    character_start INTEGER NOT NULL CHECK (character_start >= 0),
    character_end   INTEGER NOT NULL CHECK (character_end > character_start),
    assertion_id    TEXT    NOT NULL REFERENCES assertions (assertion_id)
                            ON DELETE RESTRICT,
    CHECK (length(exact_quote) = character_end - character_start),
    FOREIGN KEY (message_id, document_id)
        REFERENCES messages (message_id, document_id) ON DELETE CASCADE
) STRICT;

CREATE INDEX idx_evidence_message ON evidence (message_id);
CREATE INDEX idx_evidence_assertion
    ON evidence (assertion_id) WHERE assertion_id IS NOT NULL;

CREATE TRIGGER evidence_span_matches_document_insert
BEFORE INSERT ON evidence
WHEN NOT EXISTS (
    SELECT 1
    FROM source_documents
    WHERE document_id = NEW.document_id
      AND NEW.character_end <= length(raw_text)
      AND substr(raw_text, NEW.character_start + 1,
                 NEW.character_end - NEW.character_start) = NEW.exact_quote
)
BEGIN
    SELECT RAISE(ABORT, 'evidence quote does not match document character span');
END;

CREATE TRIGGER evidence_span_matches_document_update
BEFORE UPDATE OF document_id, exact_quote, character_start, character_end ON evidence
WHEN NOT EXISTS (
    SELECT 1
    FROM source_documents
    WHERE document_id = NEW.document_id
      AND NEW.character_end <= length(raw_text)
      AND substr(raw_text, NEW.character_start + 1,
                 NEW.character_end - NEW.character_start) = NEW.exact_quote
)
BEGIN
    SELECT RAISE(ABORT, 'evidence quote does not match document character span');
END;

CREATE TRIGGER evidence_assertion_matches_message_insert
BEFORE INSERT ON evidence
WHEN NOT EXISTS (
    SELECT 1
    FROM assertions
    WHERE assertion_id = NEW.assertion_id
      AND source_message_id = NEW.message_id
)
BEGIN
    SELECT RAISE(ABORT, 'evidence message must match assertion source message');
END;

CREATE TRIGGER evidence_assertion_matches_message_update
BEFORE UPDATE OF assertion_id, message_id ON evidence
WHEN NOT EXISTS (
    SELECT 1
    FROM assertions
    WHERE assertion_id = NEW.assertion_id
      AND source_message_id = NEW.message_id
)
BEGIN
    SELECT RAISE(ABORT, 'evidence message must match assertion source message');
END;

CREATE TABLE actions (
    action_id               TEXT    PRIMARY KEY,
    description             TEXT    NOT NULL CHECK (length(trim(description)) > 0),
    responsible_entity_id   TEXT REFERENCES entities (entity_id) ON DELETE SET NULL,
    responsibility_type     TEXT    NOT NULL CHECK (responsibility_type IN
                                    ('direct', 'requested', 'self_committed',
                                     'suggested', 'unclear')),
    status                  TEXT    NOT NULL CHECK (status IN
                                    ('suggested', 'requested', 'assigned', 'in_progress',
                                     'completed', 'cancelled', 'unknown')),
    deadline                TEXT,
    deadline_status         TEXT    NOT NULL CHECK (deadline_status IN
                                    ('proposed', 'confirmed', 'unknown')),
    completed_at            TEXT,
    source_message_id       TEXT    NOT NULL REFERENCES messages (message_id)
                                    ON DELETE RESTRICT
) STRICT;

CREATE INDEX idx_actions_responsible_status
    ON actions (responsible_entity_id, status);
CREATE INDEX idx_actions_source_message ON actions (source_message_id);

CREATE TABLE model_calls (
    call_id             TEXT    PRIMARY KEY,
    purpose             TEXT    NOT NULL CHECK (length(trim(purpose)) > 0),
    model               TEXT    NOT NULL CHECK (length(trim(model)) > 0),
    input_tokens        INTEGER CHECK (input_tokens IS NULL OR input_tokens >= 0),
    output_tokens       INTEGER CHECK (output_tokens IS NULL OR output_tokens >= 0),
    estimated_cost      TEXT CHECK (estimated_cost IS NULL
                                OR CAST(estimated_cost AS REAL) >= 0),
    processing_run_id   TEXT    NOT NULL REFERENCES processing_runs (processing_run_id)
                                ON DELETE RESTRICT,
    timestamp           TEXT    NOT NULL
) STRICT;

CREATE INDEX idx_model_calls_run_timestamp
    ON model_calls (processing_run_id, timestamp);

CREATE TRIGGER model_calls_no_update
BEFORE UPDATE ON model_calls
BEGIN
    SELECT RAISE(ABORT, 'model call records are append-only');
END;

CREATE TRIGGER model_calls_no_delete
BEFORE DELETE ON model_calls
BEGIN
    SELECT RAISE(ABORT, 'model call records are append-only');
END;
