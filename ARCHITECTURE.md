# Architecture

## Evidence-first design

Source documents are immutable inputs. Parsed fields, entities, claims, and graph
relationships must retain references to the original document and character span.
Uncertain or unsupported conclusions remain explicit; they are not silently promoted
to facts.

## Corpus observations

The supplied corpus contains 246 extensionless ASCII files (306,309 bytes total;
217-3,131 bytes each). The project copy matches the workspace-root copy byte for
byte. Filenames generally encode a mailbox-owner hint, an `inbox` label, and an
item number, with some formatting variations and occasional folder hints.

The files are not single RFC 822 messages: they contain 877 message-like segments,
usually newest first, separated by 630 29-dash lines and one 41-dash line. Segment
counts range from 3 to 8 per file. Headers mix export-style `FROM`/`TO`/`SUBJECT`,
Outlook-like `Sent`, embedded SMTP headers, and informal quoted-message text. A
simple header-pattern scan found no recognizable date field in 230 files; dates
must therefore remain optional and retain their source when found.

Important observed edge cases:

- Messages include nested forwarded headers, nonstandard address encodings,
  alternate sent-date fields, and forwarding markers.
- Quoted replies can be embedded in the body, and malformed recipient lists can
  contain empty entries.
- Display names and addresses are inconsistent or ambiguous; do not merge people
  by display name alone, and retain the original observed strings.
- Attachment wording is common, but attachment bytes are not separate corpus files.
  A heuristic found 44 segments with attachment-related wording but no visible
  filename marker; this is a review signal, not proof that no attachment existed.
- Whitespace-collapsed, case-folded matching found six cross-file duplicate segment
  groups and one additional body-only candidate. Keep candidates and original
  evidence; do not delete or silently merge messages.

## Modules and data flow

```text
corpus files -> ingestion -> source_documents -> parsing -> message_segments
                                               -> deduplication / entities
                                               -> evidence-backed extraction
                                               -> graph -> reasoning -> querying
evaluation measures the stages against reviewed fixtures
```

| Module | Responsibility |
|---|---|
| `core` | Settings, environment loading, logging, and expected-error types. |
| `models` | Pydantic validation and stable IDs for the core domain records. |
| `storage` | SQLite connections, transactions, ordered migrations, and typed repository operations. |
| `ingestion` | Discover files; retain raw text, path, size, hash, and filename hints. |
| `parsing` | Split segments; parse irregular headers, dates, and attachment references with offsets. |
| `evidence` | Verify and render document character spans. |
| `deduplication` | Group exact/near-duplicate candidates without discarding source messages. |
| `entities` | Resolve names and addresses while retaining alias evidence and ambiguity. |
| `extraction` | Produce evidence-linked claims. LLM extraction is not implemented. |
| `graph`, `reasoning`, `querying` | Build graph data, derive cited conclusions, and answer with evidence. |
| `evaluation` | Track parsing, resolution, extraction, and answer quality. |
| `cli.py` | Thin command interface; delegates work to the modules above. |

Stages write their own derived records and do not rewrite earlier evidence. The
initial SQLite migration stores raw source documents and message-segment spans.
Migration `0002_core_data_model` adds the validated core records without discarding
the initial schema or copying its raw document text.

## Core data model decisions

- Every Pydantic record has a UUID4 string ID by default; callers can supply a stable
  ID when replaying an import. The existing `source_documents.id` remains an internal
  integer key, while `document_id` is the stable public ID. Migration 0002 backfills
  IDs for any existing source rows.
- `Document` maps to `source_documents`, keeping the original raw text, digest, byte
  count, filename hints, ingestion timestamp, and JSON metadata in one place. Database
  triggers prevent changing its identity or source content, or deleting it.
- `Message` stores parsed fields and a body digest; recipients are ordered rows in
  `message_recipients`, not JSON. `segment_id` links a parsed message to its original
  message segment when one exists. Sender text and optional entity resolution remain
  separate.
- `Entity` metadata and `ProcessingRun` parameters are JSON because these are
  intentionally extensible key/value maps. Entity aliases are rows in
  `entity_aliases`; normalized aliases are unique per entity, not globally, because
  the same name can refer to different people.
- `Assertion.object_value` is text to preserve the exact lexical value. `value_qualifier`
  distinguishes exact, approximate, rounded, and range values. `polarity` explicitly
  represents negative statements; `epistemic_status` distinguishes beliefs/reports
  from assertions, and `temporal_status` distinguishes proposed/planned dates from
  actual or historical ones. Polarity is required and epistemic status defaults to
  unknown rather than silently treating a report as fact. Probabilities are constrained
  to [0, 1].
- Assertions are append-only. A correction is a new assertion with an optional
  `supersedes_assertion_id`; database triggers reject updates and deletes so historical
  claims remain available.
- `Relationship` is a directed entity-to-entity edge backed by one unique assertion.
  A database trigger requires its subject, predicate, and object to match that
  assertion. Scalar-valued assertions do not need a relationship row.
- `Evidence` stores an exclusive `[character_start, character_end)` span, exact quote,
  and required assertion link. Pydantic validates span length; SQLite triggers verify
  the quote against the source document and ensure the message is the assertion's
  source message.
- `Action.responsible_entity_id` and `responsibility_type` are independent of message
  recipients. Suggested/requested actions have distinct statuses; a deadline and its
  proposed/confirmed state are separate from `completed_at`.
- `ModelCall` is an append-only audit record linked to a `ProcessingRun`. Token counts
  are non-negative; estimated cost is stored as decimal text to avoid binary-float
  rounding. Run status can advance over its lifecycle; model-call records are immutable
  storage support only, and no model is invoked.
- Important joins have relational foreign keys and indexes: message-to-document,
  entity aliases, assertion subject/predicate/object/source, evidence-to-message, and
  action responsibility/source. JSON is not used for recipients, aliases, evidence,
  assertions, or relationships.

## Technical choices and difficult cases

Python's standard library covers SQLite, TOML, logging, hashing, paths, conventional
address/date helpers (`email.utils`), and quoted-printable decoding (`quopri`). The
corpus needs a tolerant custom segment/header parser: the whole file should not be
handed to `email.message` as though it were one well-formed RFC message.
`python-dotenv` is the only runtime dependency, for `.env` loading; no LLM,
fuzzy-matching, or date-parsing dependency is needed for this foundation.

The main risks for later stages are preserving offsets through normalization;
distinguishing quoted/forwarded history from the outer message; parsing wrapped,
partial, and inconsistent headers; decoding body text without changing evidence;
representing missing or ambiguous dates;
resolving aliases without merging distinct people; identifying duplicate content
with changed headers; and treating attachment names as references rather than
available attachment contents.
