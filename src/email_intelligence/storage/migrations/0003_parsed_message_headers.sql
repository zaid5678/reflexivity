ALTER TABLE messages ADD COLUMN date_raw TEXT;
ALTER TABLE messages ADD COLUMN rfc_message_id TEXT;

CREATE TABLE message_addresses (
    message_id       TEXT    NOT NULL REFERENCES messages (message_id) ON DELETE CASCADE,
    field            TEXT    NOT NULL CHECK (field IN ('sender', 'to', 'cc', 'bcc')),
    position         INTEGER NOT NULL CHECK (position >= 0),
    original_value   TEXT    NOT NULL CHECK (length(trim(original_value)) > 0),
    normalized_email TEXT,
    display_name     TEXT,
    PRIMARY KEY (message_id, field, position)
) STRICT;

CREATE INDEX idx_message_addresses_normalized_email
    ON message_addresses (normalized_email) WHERE normalized_email IS NOT NULL;
