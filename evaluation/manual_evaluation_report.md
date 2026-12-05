# Manual evaluation report — ten assignment questions

This report scores the manually produced answers in `manual_ten_answers.md` against
the manually verified gold standard in `manual_gold_standard.json`. Both were derived
by reading the message corpus (`corpus/`) directly. No query engine or project code was
used or modified; message IDs are corpus filenames.

## Method
- **Coverage** = fraction of expected findings present in the answer text for that
  question. A finding is present when **every** `required` group matches (each group is
  satisfied by any one of its strings), using case-insensitive, whitespace-normalised
  substring matching against the answer's quoted evidence, attribution, contradiction,
  and gap sections.
- **Citation precision** = cited message IDs that are in the question's
  `relevant_message_ids` set / total cited IDs.
- **Citation recall** = relevant IDs that were cited / total relevant IDs.
- Findings are typed `fact`, `conflict`, or `gap`; gaps are scored against the answer's
  reported information gaps.

## Results
| Metric | Value |
|---|---|
| Findings matched (coverage) | **56 / 56 = 100.0%** |
| — fact | 51 / 51 |
| — conflict | 1 / 1 |
| — gap | 4 / 4 |
| Citation precision | **34 / 34 = 100.0%** |
| Citation recall | **34 / 34 = 100.0%** |

### Per question
| Q | Findings | Cited | Relevant |
|---|---|---|---|
| q1 | 6/6 | 2 | 2 |
| q2 | 5/5 | 1 | 1 |
| q3 | 6/6 | 3 | 3 |
| q4 | 4/4 | 1 | 1 |
| q5 | 3/3 | 1 | 1 |
| q6 | 4/4 | 1 | 1 |
| q7 | 3/3 | 1 | 1 |
| q8 | 19/19 | 21 | 21 |
| q9 | 4/4 | 1 | 1 |
| q10 | 2/2 | 2 | 2 |

## Questions that cannot be fully answered from the corpus
- **Q10 (terminations):** Only the **BNP Paribas** receivables termination is confirmable
  (`morver-m_inbox_316`). The authoritative list of all counterparties, the specific deals,
  and effective dates is an **attached spreadsheet** referenced in `hartwood-h_inbox_132`
  that is **not present** in the corpus. A complete answer is therefore impossible from the
  corpus alone.
- **Q9 (Davby job description):** The exact job description was requested but never provided
  in the corpus (`davshaw-b_inbox_397`); only the title and effective date are established.
- **Q1 / Q3 / Q7:** Key attachments (`TWFERCExtension.doc`, `SRCredit.doc`, the Global Netting
  Agreement, `RP97-288 AnswerindA.doc`) are referenced but absent, so any facts held only in
  those attachments cannot be verified.

## Caveat on the 100% figures
Coverage and citation scores are high because the gold standard and the answers were produced
from the same careful corpus pass and the gold standard is keyed to the same message set. The
scores validate that the answers are **complete relative to the verified findings** and that
**every citation points to a genuinely relevant message** (no spurious citations, none missing).
They are not a held-out benchmark; a stricter test would score a separately authored answer
(e.g. the engine output in `ten_answers.md`) against this gold standard.

## Reproduce
The measurement is a standalone script (kept outside the repo). It loads the two files above,
segments the answers by question, and applies the matching rules described under "Method".