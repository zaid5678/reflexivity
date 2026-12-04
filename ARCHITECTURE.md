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

The files are not single RFC 822 messages. A naive split count yields 877 pieces
because it includes empty chunks after separators; the top-level parser extracts 631
non-empty messages (2-7 per document), with the thread pass currently extracting three
additional embedded historical messages. The source has 630 29-dash separators and one
41-dash separator. Shorter all-dash lines also occur in signatures and are not message
boundaries. Headers mix export-style `FROM`/`TO`/`SUBJECT`, Outlook-like `Sent`,
embedded SMTP headers, and informal quoted-message text. Dates are sparse: four
messages have a parseable date header, while 45 date-like values were found in message
bodies and kept separate from sent dates.

Important observed edge cases:

- Messages include nested forwarded headers, nonstandard address encodings,
  alternate sent-date fields, and forwarding markers.
- Quoted replies can be embedded in the body, and malformed recipient lists can
  contain empty entries.
- A historical message can occur as a standalone message and as a quoted/forwarded
  segment in another source document. Preserve these as separate occurrences and link
  them to a canonical record only when identity signals are sufficiently strong.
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
                                               -> message_relationships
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
| `ingestion` | Discover UTF-8 files; retain raw text, path, size, hash, and filename hints. |
| `parsing` | Split dash-delimited messages; parse irregular headers, dates, addresses, quoted/forwarded messages, and attachment references with offsets. |
| `evidence` | Verify and render document character spans. |
| `deduplication` | Group exact/near-duplicate candidates without discarding source messages. |
| `entities` | Resolve names and addresses while retaining alias evidence and ambiguity. |
| `extraction` | Extract structured, source-grounded entity mentions once per canonical message through a replaceable provider. |
| `graph`, `reasoning`, `querying` | Build graph data, derive cited conclusions, and answer with evidence. |
| `evaluation` | Track parsing, resolution, extraction, and answer quality. |
| `cli.py` | Thin command interface; delegates work to the modules above. |

Stages write their own derived records and do not rewrite earlier evidence. The
initial SQLite migration stores raw source documents and message-segment spans.
Migration `0002_core_data_model` adds the validated core records without discarding
the initial schema or copying its raw document text. Migration `0003_parsed_message_headers`
adds original RFC message IDs and raw dates to messages and stores normalized address
details as role-specific rows. Migration `0004_thread_segmentation` stores separate
authored/quoted bodies and confidence on messages, plus typed, source-linked
message-to-message and document-to-message edges.
Migration `0005_message_deduplication` stores a canonical-message assignment for every
extracted occurrence and an audit row for every duplicate candidate. Canonicalization
never deletes or rewrites source documents or message occurrences.
Migration `0006_entity_extraction` stores cached canonical-message extraction results
and distinct, source-linked entity mention records without resolving or merging entities.

## Deduplication

Run `ei deduplicate` after parsing to recompute stable canonical assignments and write
`outputs/deduplication_report.json`. Exact normalized Message-ID, normalized full-message
hash, and exact normalized body plus sender/subject/date are automatic matches. Similar
bodies are only flagged for review: near-duplicate candidates require matching sender,
normalized subject, and sent date, a body length of at least 100 characters, and a
normalized body similarity of at least 0.97. Body similarity alone never merges records.
Canonical selection prefers a standalone occurrence with more populated headers and a
longer body, then uses its stable message ID as a deterministic tie-breaker. All
occurrences and source documents remain available; review candidates retain independent
canonical assignments until reviewed.

## Structured entity extraction

Run `ei extract --limit 5` for a small sample or `ei extract` for all canonical messages
after `ei deduplicate`. Extraction submits only each canonical message body, not its
headers, so CC recipients cannot be used to infer people or identities. Output is
validated with Pydantic; each entity mention's verbatim quote and exclusive Unicode
character offsets must match the source body exactly. The extracted mention remains
separate from the entity-resolution tables; this stage does not merge entities.

Providers implement `EntityExtractionProvider`; an OpenAI-compatible structured-output
adapter and a network-free `MockProvider` are supplied. Prompt text is maintained in
`src/email_intelligence/extraction/prompts/entity_extraction.txt`. The service retries
transient provider and output-validation failures, stores a prompt/model/content-keyed
cache, and reuses cached output on repeat runs. Each remote attempt is recorded in
`model_calls` with provider/model, token counts, run ID and estimated cost when token
prices are configured. Never put API keys in TOML or source control. The historical
email corpus is sensitive; run a remote provider only when its data handling is
appropriate for the corpus.

## Ingestion and parsing

- `ei parse` recursively discovers non-hidden files in deterministic order. The
  supplied extensionless corpus is UTF-8 and is read without rewriting its raw text.
  Invalid UTF-8 and unreadable files become per-file ingestion failures.
- A document ID is UUID5 over its corpus-relative path and SHA-256 digest; a top-level
  message ID is UUID5 over that document ID, segment position, and segment content.
  Quoted message IDs add their parent ID, source position, and content hash. Repeated
  imports therefore reuse IDs, while changed source bytes get a new document ID.
- Lines containing at least 20 dashes delimit messages. Each source span is retained in
  `message_segments`, and parsing offsets refer to Python Unicode character indices in
  `source_documents.raw_text`; the source document remains the audit source.
- Header parsing accepts export-style `FROM`/`TO`/`SUBJECT`, folded RFC-style headers,
  Outlook `Sent`, and technical date/message-ID fields that follow a blank line before
  MIME metadata. Missing or malformed values stay missing and are reported rather than
  guessed. Date-like strings in message bodies are emitted separately and never used as
  the message's sent date.
- Thread segmentation uses deterministic text rules, not an LLM. It recognizes
  `On ... wrote:` attributions, forwarded/original-message labels, reply separators,
  and embedded header blocks only when a `From:` line is supported by additional
  header fields. Headerless `>` quote blocks are retained as low-confidence quoted
  messages and included in the review queue. Unsupported or incomplete content is
  never removed from the original document; `body`, `authored_body`, `quoted_body`,
  source offsets, and confidence remain available for auditing.
- Every parsed message gets a `CONTAINS` relationship from its source document.
  Detected historical messages get `REPLIES_TO`, `FORWARDS`, or `QUOTES` edges to
  their enclosing message; adjacent top-level messages are linked only when their
  normalized subjects match. Relationship endpoints must belong to the same source
  document, and optional marker spans are checked against the immutable source text.
- Quoted message IDs are deterministic per document, parent message, source position,
  and content hash. Repeated quoted text in separate documents is deliberately kept
  as separate message occurrences with independent source references.
- Address fields retain the observed text. `message_addresses` stores sender/To/Cc/Bcc
  roles, original values, display names, and lowercase normalized addresses when a
  syntactically recognizable email address exists. Recipients are not action owners.
- Attachment detection records filename references and generic attachment mentions
  with source offsets only. It never asserts that an attachment's bytes or contents
  were present.
- The JSON parsing report is written to `outputs/parsing_report.json` by default. It
  includes document/message counts, missing-header counts, malformed and body dates,
  attachment references, failures, examples with original document references,
  multiple-message document counts, extracted quoted-message counts, relationship
  counts, confidence totals, and low-confidence review entries.

## Core data model decisions

- Every Pydantic record has a UUID4 string ID by default; callers can supply a stable
  ID when replaying an import. The existing `source_documents.id` remains an internal
  integer key, while `document_id` is the stable public ID. Migration 0002 backfills
  IDs for any existing source rows.
- `Document` maps to `source_documents`, keeping the original raw text, digest, byte
  count, filename hints, ingestion timestamp, and JSON metadata in one place. Pydantic
  verifies that the SHA-256 digest and byte count match the stored text's UTF-8 encoding.
  Database triggers prevent changing its identity or source content, or deleting it.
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
  action responsibility/source. Thread relationships are relational rows with
  same-document endpoint checks, source-span bounds, uniqueness constraints, and
  indexes by source and target. JSON is not used for recipients, aliases, evidence,
  assertions, or relationships.

## Technical choices and difficult cases

Python's standard library covers SQLite, TOML, logging, hashing, paths, conventional
address/date helpers (`email.utils`), and quoted-printable decoding (`quopri`). The
corpus needs a tolerant custom segment/header parser: the whole file should not be
handed to `email.message` as though it were one well-formed RFC message.
`python-dotenv` is the only runtime dependency, for `.env` loading; no LLM,
fuzzy-matching, or date-parsing dependency is needed for this foundation.

## Thread segmentation limitations

The segmenter deliberately favors preserved ambiguity over overconfident extraction.
An embedded block needs a recognizable sender plus corroborating headers; partial
blocks may remain in their parent body. A plain `From:` line with enough surrounding
header-like fields can still be prose rather than a real email, and a quoted `>` block
can include only a partial message, so those cases are not proof of a complete
historical message. `On ... wrote:` attributions and subject prefixes can be absent,
localized, malformed, or misleading. Some clients strip separators, interleave
authored text with several quoted passages, or indent header lines in ways these rules
cannot confidently segment. Such text remains in the preserved source and low-
confidence cases are flagged; no heuristic can guarantee a perfect thread graph.
The parser caps recursive extraction at 12 nested messages to avoid pathological
input, and reports the capped message for review rather than dropping its source text.

The main risks for later stages are parsing wrapped, partial, and inconsistent headers;
decoding body text without changing evidence; representing missing or ambiguous dates;
resolving aliases without merging distinct people; identifying duplicate content
with changed headers; and treating attachment names as references rather than
available attachment contents.
