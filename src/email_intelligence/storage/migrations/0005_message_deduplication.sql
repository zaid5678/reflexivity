CREATE TABLE message_canonicalizations (
    message_id          TEXT    PRIMARY KEY REFERENCES messages (message_id)
                                ON DELETE CASCADE,
    canonical_message_id TEXT   NOT NULL REFERENCES messages (message_id)
                                ON DELETE RESTRICT,
    matching_strategy   TEXT    CHECK (matching_strategy IS NULL OR matching_strategy IN
                                ('EXACT_MESSAGE_ID', 'NORMALIZED_FULL_MESSAGE',
                                 'BODY_SENDER_SUBJECT_DATE')),
    confidence          REAL    NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
    automatically_merged INTEGER NOT NULL CHECK (automatically_merged IN (0, 1)),
    CHECK (
        (message_id = canonical_message_id AND automatically_merged = 0)
        OR (message_id <> canonical_message_id AND automatically_merged = 1)
    )
) STRICT;

CREATE INDEX idx_message_canonicalizations_canonical
    ON message_canonicalizations (canonical_message_id);

CREATE TABLE message_duplicate_candidates (
    candidate_id         TEXT    PRIMARY KEY,
    message_id           TEXT    NOT NULL,
    document_id          TEXT    NOT NULL,
    matched_message_id   TEXT    NOT NULL,
    matched_document_id  TEXT    NOT NULL,
    matching_strategy    TEXT    NOT NULL CHECK (matching_strategy IN
                                 ('EXACT_MESSAGE_ID', 'NORMALIZED_FULL_MESSAGE',
                                  'BODY_SENDER_SUBJECT_DATE', 'NEAR_DUPLICATE')),
    confidence           REAL    NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
    canonical_message_id TEXT    NOT NULL REFERENCES messages (message_id)
                                 ON DELETE RESTRICT,
    automatically_merged INTEGER NOT NULL CHECK (automatically_merged IN (0, 1)),
    CHECK (message_id < matched_message_id),
    CHECK (message_id <> canonical_message_id OR matched_message_id <> canonical_message_id),
    FOREIGN KEY (message_id, document_id)
        REFERENCES messages (message_id, document_id) ON DELETE CASCADE,
    FOREIGN KEY (matched_message_id, matched_document_id)
        REFERENCES messages (message_id, document_id) ON DELETE CASCADE,
    UNIQUE (message_id, matched_message_id, matching_strategy)
) STRICT;

CREATE INDEX idx_message_duplicate_candidates_review
    ON message_duplicate_candidates (automatically_merged, matching_strategy);
