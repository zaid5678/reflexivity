# email-intelligence

An evidence-first email intelligence engine. It turns a corpus of raw email files into a
knowledge graph in which every fact links back to the exact source text it came from.

Current status: **ingestion, parsing, deterministic message deduplication, canonical-message
entity extraction, conservative entity resolution, deterministic (LLM-free) graph population,
evidence-backed question answering, and a gold-standard evaluation suite** are implemented.
Original source records remain intact; resolution uses reversible logical redirects and
retains merge history. See [ARCHITECTURE.md](ARCHITECTURE.md) for schema and parsing
decisions, and [Evaluation](#evaluation) below.

## Requirements

- macOS or Linux
- Python 3.11 or newer
- [uv](https://docs.astral.sh/uv/) (recommended), or pip 25.1+

## Setup

```bash
cd email-intelligence
uv sync                      # creates .venv and installs runtime + dev dependencies
cp .env.example .env         # optional; only needed for overrides or, later, the LLM key
uv run ei init-db            # creates outputs/email_intelligence.db
```

Without uv: `python3 -m venv .venv && source .venv/bin/activate && pip install -e . --group dev`.

## Commands

| Command | What it does |
|---|---|
| `uv run ei init-db` | Create the database, or apply any new migrations. Safe to re-run. |
| `uv run ei init-db --database /path/x.db` | Same, for a different database file. |
| `uv run ei parse` | Ingest and parse the configured corpus; write `outputs/parsing_report.json`. |
| `uv run ei parse --corpus /path/to/corpus --report /path/report.json` | Override the corpus or report path. |
| `uv run ei deduplicate` | Match persisted message occurrences; write `outputs/deduplication_report.json`. |
| `uv run ei deduplicate --database /path/x.db --report /path/report.json` | Override the database or deduplication report path. |
| `uv run ei extract --limit 5` | Extract a small canonical-message sample and write `outputs/entity_extraction_report.json`. |
| `uv run ei extract` | Extract entities from every canonical message after deduplication. Requires `EI_LLM_API_KEY`. |
| `uv run ei resolve-entities` | Score likely entity pairs conservatively and write `outputs/entity_resolution_report.json`. |
| `uv run ei resolve-entities --suggest-with-llm` | Explicitly request optional suggestions for review-required pairs; sends names and aliases to the configured provider, never auto-merges from its suggestion. |
| `uv run ei decide-entity CANDIDATE_ID --outcome DISTINCT --decided-by "Reviewer" --rationale "Different people"` | Record a human decision; use `AUTO_MERGE` to merge after review. |
| `uv run ei extract-rules` | Populate entities, assertions and evidence spans with deterministic rules (no LLM, idempotent). |
| `uv run ei answer "Which Red Rock stations were delayed?"` | Answer a question with quoted, cited evidence, contradictions and gaps (`--json` for the full record). |
| `uv run ei evaluate` | Answer `evaluation/questions.json` and score against `evaluation/gold_standard.json`; writes `ten_answers.md` and `evaluation_report.{md,json}`. |
| `uv run python scripts/init_db.py` | Same as `ei init-db`. |
| `uv run pytest` | Run the tests. |
| `uv run ruff check . && uv run mypy` | Lint and type-check. |

## Configuration

Settings come from `config/settings.toml`. Any value can be overridden by an environment
variable or by `.env`. Shell variables take precedence over `.env`.

| Variable | Default | Purpose |
|---|---|---|
| `EI_CORPUS_DIR` | `corpus` | Email corpus directory |
| `EI_DATABASE_PATH` | `outputs/email_intelligence.db` | SQLite database file |
| `EI_OUTPUTS_DIR` | `outputs` | Generated artefacts |
| `EI_LOG_LEVEL` | `INFO` | `DEBUG` to `CRITICAL` |
| `EI_LOG_FORMAT` | `text` | `text` or `json` (one JSON object per line) |
| `EI_CONFIG_FILE` | `config/settings.toml` | Alternative settings file |
| `EI_PROJECT_ROOT` | auto-detected | Needed only when running from outside the project |
| `EI_LLM_API_KEY` | none | Provider API key. Environment or `.env` only; refused in TOML |
| `EI_LLM_PROVIDER` | `openai-compatible` | `openai-compatible` or `mock` |
| `EI_LLM_MODEL` | `gpt-4o-mini` | Model name for the configured provider |
| `EI_LLM_ENDPOINT` | OpenAI chat completions URL | OpenAI-compatible structured-output endpoint |
| `EI_LLM_INPUT_COST_PER_MILLION` | none | Optional input token price in USD; set with output price |
| `EI_LLM_OUTPUT_COST_PER_MILLION` | none | Optional output token price in USD; set with input price |

Relative paths are resolved against the project root, not the current directory.

Entity resolution auto-merges only compatible entities with an exact normalized email
match. Exact name/alias, organization-domain, and fuzzy-name signals remain review-only;
name similarity by itself is never enough to merge. Use the `decide_entity_resolution`
service API or `ei decide-entity` command to record a human `AUTO_MERGE` or `DISTINCT` decision. Merges are logical
redirects: original entities, aliases, assertions, and relationships remain stored, and
merge reversals append audit events. Common-name ambiguity, shared mailboxes, aliases not
present in the source data, and stale or reassigned email addresses still require human
judgment; the resolver cannot establish identity from those signals alone.

## Evaluation

Full pipeline from a fresh database:

```bash
uv run ei parse && uv run ei deduplicate && uv run ei extract-rules && uv run ei evaluate
```

- `evaluation/questions.json`: the ten assignment questions. The engine receives **only**
  the question text.
- `evaluation/gold_standard.json`: manually verified expected findings, each with source
  message IDs, scoring keys, and a kind (`fact`, `conflict` or `gap`), plus a reference answer
  and the set of messages relevant to each question. The engine never reads this file. A test
  checks that no distinctive gold value or message ID appears in engine source, and
  `ei evaluate` refuses to score if any gold key is absent from its cited source messages.
- `evaluation/ten_answers.md`: the engine's ten answers. For each it lists the answer
  (verbatim quotations with sender and recipients), relevant graph entities, overlapping
  graph assertions, supporting messages, contradictory/superseded information, and
  information gaps.
- `evaluation/evaluation_report.md` / `.json`: answer coverage, grounded coverage,
  citation precision and recall, quote fidelity, retrieval and entity recall, per question
  and per finding.

The answering engine (`src/email_intelligence/answering/`) is extractive and deterministic:
BM25 retrieval with an anchor-phrase bonus, thread expansion, sentence-level evidence chosen
to cover the aspects the question asks for (reason, amount, date, person, prohibition, ...),
and generic rules for rounding, unreconciled amounts, revision language, missing attachments,
open requests and unanchored dates. Its known limits (paraphrase, cross-thread reasoning,
entity identity) show up as uncovered findings in the report; the gold file and the generated
outputs contain corpus text and should be treated like the corpus itself.

## Layout

```
corpus/                 local-only source email files (not included in Git)
config/settings.toml    settings, safe to commit
src/email_intelligence/
  core/                 config, logging, errors
  models/               validated document, message, entity, assertion and run records
  storage/              SQLite connection, repository, transactions, migrations/
  ingestion/ parsing/ deduplication/ entities/ extraction/
  graph/                knowledge graph export; rules.py = deterministic entity/assertion extraction
  answering/            evidence-backed question answering (planner, retrieval, conflicts, gaps)
  evaluation/           gold-standard scoring and report rendering
  reasoning/ querying/ evidence/   earlier temporal reasoning and query prototypes
  cli.py                the `ei` command
scripts/                convenience entry points
schemas/                JSON schemas for exported artefacts (to come)
tests/                  pytest suite
outputs/                generated artefacts (not included in Git)
evaluation/             questions, manually verified gold standard, generated answers and report
```

The corpus and generated outputs are intentionally excluded from version control.
Supply source data locally; never commit private email content or derived records.
