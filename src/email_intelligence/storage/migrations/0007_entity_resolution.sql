CREATE TABLE entity_resolution_candidates (
    candidate_id     TEXT    PRIMARY KEY,
    entity_a_id      TEXT    NOT NULL REFERENCES entities (entity_id) ON DELETE RESTRICT,
    entity_b_id      TEXT    NOT NULL REFERENCES entities (entity_id) ON DELETE RESTRICT,
    outcome          TEXT    NOT NULL CHECK (outcome IN
                            ('AUTO_MERGE', 'REVIEW_REQUIRED', 'DISTINCT')),
    confidence       REAL    NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
    name_similarity  REAL    NOT NULL CHECK (name_similarity >= 0 AND name_similarity <= 1),
    context_similarity REAL  NOT NULL CHECK (context_similarity >= 0 AND context_similarity <= 1),
    matching_signals_json TEXT NOT NULL,
    rationale        TEXT    NOT NULL,
    updated_at       TEXT    NOT NULL,
    CHECK (entity_a_id < entity_b_id),
    UNIQUE (entity_a_id, entity_b_id)
) STRICT;

CREATE INDEX idx_entity_resolution_candidates_outcome
    ON entity_resolution_candidates (outcome, confidence);

CREATE TABLE entity_resolution_decisions (
    decision_id       TEXT    PRIMARY KEY,
    candidate_id      TEXT    NOT NULL REFERENCES entity_resolution_candidates (candidate_id)
                              ON DELETE RESTRICT,
    entity_a_id       TEXT    NOT NULL REFERENCES entities (entity_id) ON DELETE RESTRICT,
    entity_b_id       TEXT    NOT NULL REFERENCES entities (entity_id) ON DELETE RESTRICT,
    outcome           TEXT    NOT NULL CHECK (outcome IN
                              ('AUTO_MERGE', 'REVIEW_REQUIRED', 'DISTINCT')),
    decision_source   TEXT    NOT NULL CHECK (decision_source IN ('system', 'human')),
    decided_by        TEXT    NOT NULL CHECK (length(trim(decided_by)) > 0),
    rationale         TEXT    NOT NULL,
    decided_at        TEXT    NOT NULL,
    CHECK (entity_a_id < entity_b_id)
) STRICT;

CREATE INDEX idx_entity_resolution_decisions_latest
    ON entity_resolution_decisions (candidate_id, decided_at);

CREATE TRIGGER entity_resolution_decisions_no_update
BEFORE UPDATE ON entity_resolution_decisions
BEGIN
    SELECT RAISE(ABORT, 'entity resolution decisions are append-only');
END;

CREATE TRIGGER entity_resolution_decisions_no_delete
BEFORE DELETE ON entity_resolution_decisions
BEGIN
    SELECT RAISE(ABORT, 'entity resolution decisions are append-only');
END;

CREATE TABLE entity_merge_events (
    event_sequence          INTEGER PRIMARY KEY,
    event_id                TEXT    NOT NULL UNIQUE,
    merge_id                TEXT    NOT NULL,
    source_entity_id        TEXT    NOT NULL REFERENCES entities (entity_id)
                                    ON DELETE RESTRICT,
    canonical_entity_id     TEXT    NOT NULL REFERENCES entities (entity_id)
                                    ON DELETE RESTRICT,
    action                  TEXT    NOT NULL CHECK (action IN ('MERGE', 'REVERSE')),
    actor                   TEXT    NOT NULL CHECK (length(trim(actor)) > 0),
    reason                  TEXT    NOT NULL,
    resolution_decision_id  TEXT REFERENCES entity_resolution_decisions (decision_id)
                                    ON DELETE RESTRICT,
    created_at              TEXT    NOT NULL,
    CHECK (source_entity_id <> canonical_entity_id)
) STRICT;

CREATE INDEX idx_entity_merge_events_latest
    ON entity_merge_events (merge_id, event_sequence DESC);
CREATE INDEX idx_entity_merge_events_source
    ON entity_merge_events (source_entity_id, event_sequence DESC);

CREATE TRIGGER entity_merge_events_no_update
BEFORE UPDATE ON entity_merge_events
BEGIN
    SELECT RAISE(ABORT, 'entity merge events are append-only');
END;

CREATE TRIGGER entity_merge_events_no_delete
BEFORE DELETE ON entity_merge_events
BEGIN
    SELECT RAISE(ABORT, 'entity merge events are append-only');
END;
