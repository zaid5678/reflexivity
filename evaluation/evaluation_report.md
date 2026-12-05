# Evaluation report

Engine answers generated from question text only (deterministic, no LLM), scored against evaluation/gold_standard.json. Coverage, grounded coverage and quote fidelity are micro-averaged over findings/claims; retrieval and entity recall are macro-averaged over questions.

## Aggregate

| Metric | Value |
|---|---|
| Answer coverage (all keys of a finding present) | 81% |
| Partial coverage (share of key groups present) | 82% |
| Grounded coverage (covered and cites a verified source) | 81% |
| Citation precision (claims citing a relevant message) | 85% |
| Citation recall (verified fact sources cited) | 87% |
| Quote fidelity (quote matches source span) | 100% |
| Retrieval recall (verified sources retrieved) | 83% |
| Entity recall (expected entities identified) | 88% |
| Coverage of conflict findings | 60% |
| Coverage of fact findings | 83% |
| Coverage of gap findings | 77% |

10 questions, 78 manually verified findings.

## Per question

| Q | Coverage | Partial | Grounded | Cit. precision | Cit. recall | Retrieval | Entities | Claims |
|---|---|---|---|---|---|---|---|---|
| q1 | 89% | 94% | 89% | 100% | 100% | 100% | 100% | 7 |
| q2 | 71% | 71% | 71% | 50% | 100% | 100% | 80% | 10 |
| q3 | 80% | 80% | 80% | 100% | 100% | 67% | 100% | 8 |
| q4 | 75% | 75% | 75% | 100% | 100% | 100% | 100% | 10 |
| q5 | 67% | 67% | 67% | 100% | 100% | 100% | 67% | 7 |
| q6 | 86% | 86% | 86% | 20% | 50% | 100% | 100% | 10 |
| q7 | 75% | 75% | 75% | 88% | 50% | 25% | 100% | 8 |
| q8 | 85% | 88% | 85% | 100% | 100% | 91% | 80% | 24 |
| q9 | 100% | 100% | 100% | 100% | 67% | 100% | 100% | 10 |
| q10 | 67% | 67% | 67% | 100% | 50% | 50% | 50% | 1 |

## Findings not covered

- **q1-tension** (conflict): One message removes Station 4 from the expansion (overhaul existing units); another seeks more time under the certificate for abandonment and replacement of the Station 4 compressors. The corpus does not reconcile the two or date them relative to each other. Missing keys: extension / extend.
- **q2-ferc-deadline** (fact): The CP01-115 order (issued 7/16/2001) required all facilities in service within one year of a final order. Missing keys: within one year.
- **q2-amendment** (fact): If the schedule slid further, Transwestern should consider filing an amendment requesting additional time to complete construction. Missing keys: amendment requesting additional time.
- **q3-tw-not-party** (fact): Corvane asked for a copy of the agreement, being certain that TW was not a party to it. Missing keys: not a party.
- **q3-netting-request** (conflict): Richardson Energy Marketing, Ltd. separately asked for a master netting agreement covering all Corvane entities and listed a Transwestern Pipeline contract; Corvane credit could not find that Transwestern deal. The corpus does not establish whether this entity is the same as 'Richardson Products' or whether any netting agreement covering TW was executed. Missing keys: richardson energy marketing.
- **q4-period** (fact): The payment covered September 1996 to July 2001. Missing keys: september 1996.
- **q4-confirmed** (fact): The amount was confirmed with the Colorado Department of Revenue on 2/06/2002. Missing keys: 2/06/2002.
- **q5-delay-service** (fact): Recipients were asked to say if any commercial reason arose for delaying service while negotiations continued. Missing keys: service should be delayed.
- **q5-later-ambiguous** (gap): A later reply says 'We need to call them and tell them we did it. Who should do that?' without stating what was done or who would call. Missing keys: who should do that / we did it.
- **q6-negotiated-rate** (fact): The forwarder believed these were all Negotiated Rate Agreements. Missing keys: negotiated rate agreements.
- **q7-additional-arguments** (fact): Maria Delbrook raised additional thoughts: the contract is not for 40% of primary capacity and is unlike the El Paso/Dynegy deals; IS had not filed a protest. Missing keys: 40% of primary capacity.
- **q7-comments-attachment-gap** (gap): Reviewers' comments (RP97-288cpuc.doc, RP97-288cpucmk.doc) are attachments not in the corpus. Missing keys: rp97-288cpuc.
- **q8-cpuc-filing** (fact): USGT/CPUC: response to be filed Wednesday; comments by noon tomorrow (Bill Davshaw). Missing keys: wednesday.
- **q8-termination-dates-gap** (gap): Termination effective dates exist only in an attached spreadsheet that is not in the corpus. Missing keys: spreadsheet.
- **q10-bnp-receivables** (fact): The only termination stated in a message body: a BNP Paribas-related 'receivables deal has been terminated' (no counterparty termination date given). Missing keys: receivables deal has been terminated.

## Off-topic citations

- q2: `597860a2-913c-5732-be8f-39e7b067b0a7`, `ba977da8-0a5d-5180-9ea8-358ab330faaf`, `c75b8177-41b4-54d8-ae61-0cf91ee4b77d`
- q6: `208799fb-20e1-56a5-abca-bb525dab1541`, `22fb6ffb-940f-578a-89d1-12352e8a62f2`, `41e38fa8-2350-57b4-9961-49e0e8b3bb76`, `597860a2-913c-5732-be8f-39e7b067b0a7`, `c75b8177-41b4-54d8-ae61-0cf91ee4b77d`, `f63396c7-7208-536f-9222-557d2a08a127`
- q7: `ac1dcc2e-3449-5e9f-8563-72e8e151bc08`
