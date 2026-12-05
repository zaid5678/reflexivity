# Answers to the ten assignment questions (manual, corpus-verified)

Source of truth: the message corpus in `corpus/`. Each message is cited by its
corpus filename (the canonical message ID used throughout this document). Every
answer line is a verbatim quotation from the cited message; `[M#]` labels map to
the "Supporting messages" list under each question. No answer is hardcoded into
any query engine — this file was produced by reading the corpus directly.

Conventions:
- **Graph entities** are the nodes an evidence layer would resolve for the question.
- **Contradictions / superseded** records conflicting or later-revised statements.
- **Information gaps** records what the corpus does not establish (e.g. attachments
  referenced but not present).
- **Sources** is the machine-readable citation set used for scoring (see
  `manual_gold_standard.json` and `manual_evaluation_report.md`).

---

## 1. What changed in the Red Rock expansion at Station 4, and why?

### Answer
- The expansion "currently is scheduled to replace the existing units at Station 1, 2, 3 and 4 with a new unit at each station." [M1]
- "Due to market conditions, Marketing and Operations have agreed to officially remove Station 4 from the Red Rock expansion." [M1]
- "We will need to prepare (overhaul) the existing units at Station 4 to flow the new incremental 120 mmcf/d." [M1]
- "With this information Environmental Affairs can withdrawal the air permit application for Station 4 and Regulatory Affairs can make necessary filings." [M1]
- A FERC filing is needed to extend the certificate period for Station 4: "we need to request a one year extension as to Station 4 (but not as to the other three compressor stations included in the Red Rock expansion) due to the fact that we haven't fully contracted for all of the capacity authorized by FERC." [M2]

### Supporting messages
- [M1] `davshaw-b_inbox_293` — Wilby, Dan to Marman, Steven (FW: Red Rock Expansion Station 4)
- [M2] `davshaw-b_inbox_315` — Davshaw, Bill to Marman/Merby/Wilworth/Parfield et al. (Transwestern Red Rock Expansion)

### Relevant graph entities
- Red Rock Expansion (project); Station 1, Station 2, Station 3, Station 4 (facilities); Transwestern (company); FERC (regulator); Environmental Affairs / Regulatory Affairs (teams)

### Contradictions / superseded
- None material. The Station 4 removal (M1) supersedes the original four-station scope in the same message.

### Information gaps
- M2 references an attachment `TWFERCExtension.doc` (the draft extension letter) that is not in the corpus; its contents cannot be verified.

### Sources
davshaw-b_inbox_293, davshaw-b_inbox_315

---

## 2. Which Red Rock stations were expected to be delayed, until when, and what response or mitigation was proposed?

### Answer
- "included in this report is a delayed in-service schedule for Red Rock. Stations 1/2 June 15, 2002 / Station 3 July 1, 2002" [M1]
- The order "CP01-115 order issued 7/16,2001; Paragraph D ... states that all facilities must be in-service within one year from the issuance of a final order." [M2]
- Proposed response: "If the TW RR schedule slides, TW should consider filing an amendment requesting additional time to complete construction." [M2]
- Proposed mitigation: "do we want to try to use existing space for the Oneok deal so we do not loose out on any revenue?" and "If Lorraine is asking whether TW can use or find existing capacity in order to flow incremental RR volume until Stations 1 and 2 are in-service, I think the answer is yes." [M1][M2]
- Open decision: "Do we want to tell our shippers yet or wait" [M1]

### Supporting messages
- [M1] `sutgate-t_inbox_757` — Wilworth, Lorraine (FW: RED ROCK WEEKLY REPORT W/E 01/10/02)
- [M2] `sutgate-t_inbox_757` — Whitbert, Kelly (comments from k. allen) in the same thread

### Relevant graph entities
- Red Rock Expansion (project); Station 1, Station 2, Station 3 (facilities); Transwestern (company); FERC Docket CP01-115 (order); Oneok (counterparty/shipper)

### Contradictions / superseded
- Station 4 is absent from the delayed-in-service schedule, consistent with its removal (see Q1).

### Information gaps
- The corpus does not state a revised in-service date for Station 4 (it was removed from the expansion).

### Sources
sutgate-t_inbox_757

---

## 3. What was the Richardson Products payment problem? How much was due, why did Richardson say it had not paid, and who was following up?

### Answer
- Amount due: "The amount of the invoice that was due on December 26 is $ 1,661,462.15." [M1]
- Problem: "Richardson Products has not paid their $1,661,000 TW line pack sales invoice." [M2]
- Richardson's stated reason: "They are claiming to have a Global Netting Agreement with Corvane and are netting this payment with ENA and EGL issues. We asked for a copy of this agreement even though we are certain that TW is not a party to it." [M2]
- Who is following up: "Paul Corland, TK, Steve Lombury and I are all following up with our counterparts and are giving the collection of this money top priority." [M2]
- Action: a draft demand letter "demanding security or payment of the outstanding invoice" (`SRCredit.doc`) [M1], with fax number 817-390-8606 [M3].

### Supporting messages
- [M1] `davshaw-b_inbox_118` — Corland, Paul to Davshaw/Malhurst/Merby/Hartwell (RE: Richardson Products Co.)
- [M2] `kinbert-l_inbox_199` — Zelby, Rick to Wenlin/Norby/Marman (FW: Richardson Products Non-payment of Invoices)
- [M3] `davshaw-b_inbox_125` — Hartwell, TK to Davshaw (RE: Richardson Products Co.)

### Relevant graph entities
- Richardson Products Co. / Richardson Energy Marketing, Ltd. (counterparty); Transwestern (company); Corvane / ENA / EGL (entities); Paul Corland, TK Hartwell, Steve Lombury, Rick Zelby (people)

### Contradictions / superseded
- Amount stated as "$1,661,462.15" (M1, exact) vs "$1,661,000" (M2, rounded) — same invoice, rounding only.

### Information gaps
- The `SRCredit.doc` demand letter and the alleged Global Netting Agreement are referenced but not in the corpus.

### Sources
davshaw-b_inbox_118, kinbert-l_inbox_199, davshaw-b_inbox_125

---

## 4. What Colorado tax payment was recommended under protest? What was it for, and what separate assessment did the team recommend not paying?

### Answer
- Recommended under protest: "it has been recommended, and I concur, that we pay the compressor fuel use assessment ('under protest') to stop interest accruals on the use tax assessment." [M1]
- Amount and payee: "requesting approval to cut a check to the Colorado Dept of Revenue for $356,736.95." [M1]
- What it was for: "Transwestern Pipeline - Colorado Sales & Use Tax / Payment Under Protest - Compressor Fuel / For Period September 1996 to July 2001" [M2]
- Separate assessment recommended NOT to pay: "We believe the sales tax assessment is at best -weak- and therefore do not recommend any payment." — the sales tax on "the purchase of a La Plata facility ($1.3mm)" [M1]; "We do not have to pay the $1.2 Million for the purchase of the Compressor Station." [M2]
- Confirmation: "Confirmed 2/06/2002 with D. Malonson at (303) 866-3083"; Colorado Notice Number 0240300178948 [M2]

### Supporting messages
- [M1] `sutgate-t_inbox_971` — Nasham, James to Malhurst/Davwood (FW: Transwestern Pipeline Payment Under Protest)
- [M2] `sutgate-t_inbox_971` — Kelbrook, Dan to Nasham (same thread, payment breakdown)

### Relevant graph entities
- Transwestern Pipeline (company); Colorado Dept of Revenue (agency); La Plata facility / Compressor Station (assets); James Nasham, Dan Kelbrook, Rod Malhurst, Tracy Davwood (people)

### Contradictions / superseded
- The not-to-pay assessment is described as "$1.3mm" (M1) and "$1.2 Million" (M2) — same item, approximate figures.

### Information gaps
- The underlying Colorado audit notice and the protest filing itself are not in the corpus.

### Sources
sutgate-t_inbox_971

---

## 5. In the MSN matter, what had already happened, what still needed to happen, and what was the team instructed not to do?

### Answer
- Already happened: "The lawsuit was filed at 11:06 a.m." [M1]
- Still needed to happen: "The next thing to do is to get MSN formally served. To do that, we have to get citation issued ... and serve the papers on MSN's registered agent in Austin ... hopefully, by the end of the day." [M1]
- Instructed NOT to do: "Please do not mention the lawsuit to MSN until I notify you that formal service has been accomplished." [M1]
- Also requested: "as the day progresses and negotiations continue, please let me know if any commercial reason arises such that you believe service should be delayed." [M1]

### Supporting messages
- [M1] `crasey-m_inbox_58` — Yorford, Andrew to Talstead/Kelbury/Calwood/Stodale/Deldale/Crasey et al. (RE: MSN)

### Relevant graph entities
- MSN (counterparty/registrant); Corvane legal team (people: Andrew Yorford, Mark Crasey, et al.); court / registered agent in Austin (forum)

### Contradictions / superseded
- None.

### Information gaps
- The petition/pleading and the citation are not in the corpus; the outcome of service is not recorded.

### Sources
crasey-m_inbox_58

---

## 6. Which Red Rock contracts needed to be amended, and what receipt-point or volume changes were requested?

### Answer
- "Oneok #27607 needs the receipt to be amended from East of Thoreau to Westar Ward" [M1]
- "PPL#27649 needs to be amended from East of Thoreau to West Texas pool" [M1]
- "PPL#27641 needs to also be amended from East of Thoreau to West Texas pool for 4265/d ... the balance of 15735/d will remain at East of Thoreau." [M1]
- Timing/owner: "Can we get these contracts amended by this Friday?" — Michelle Kelhurst, Account Director, Transwestern Commercial Group [M1]
- Note: "I believe these are all Negotiated Rate Agreements" [M2]

### Supporting messages
- [M1] `sutgate-t_inbox_179` — Kelhurst, Michelle to Aldner, Martha (Amending Red Rock Contracts)
- [M2] `sutgate-t_inbox_179` — Lanwood, Craig (FW: Amending Red Rock Contracts)

### Relevant graph entities
- Red Rock contracts: Oneok #27607, PPL #27649, PPL #27641 (contracts); East of Thoreau, Westar Ward, West Texas pool (receipt points); Michelle Kelhurst (person); Transwestern Commercial Group (team)

### Contradictions / superseded
- None.

### Information gaps
- Confirmation that the amendments were executed by the Friday deadline is not in the corpus.

### Sources
sutgate-t_inbox_179

---

## 7. What position was Transwestern preparing in response to the CPUC protest concerning USGT? What supporting information had not yet been reviewed or incorporated?

### Answer
- Matter: "a draft of Transwestern's response to the protest filed by the California Public Utility Commission in Docket No. RP97-288-017." [M1]
- Position: the response "further supports the statement in our response that USGT has not made significant use of its westward capacity and that the CUPC's claim that Transwestern is being transformed into a pipeline that is dominated by shippers using negotiated rates is greatly exaggerated." [M1]
- Information not yet reviewed/incorporated: "I have gotten some additional information from Mark on USGT's use of westward capacity, which I haven't had the opportunity to review or incorporate in the attached draft." [M1]
- Timing: "We need to file the response on Wednesday ... receiving any comments by noon tomorrow." [M1]

### Supporting messages
- [M1] `davshaw-b_inbox_309` — Davshaw, Bill to Marman/Merby/Falworth/Grescott/Sutgate/Parfield/Bramstead (RE: USGT Negotiated Rate Filing/ Response to CPUC Protest)

### Relevant graph entities
- Transwestern (company); USGT (counterparty); CPUC (regulator); Docket RP97-288-017 (proceeding); Mark Falworth (person)

### Contradictions / superseded
- None.

### Information gaps
- The "additional information from Mark" and the draft `RP97-288 AnswerindA.doc` are referenced but not in the corpus.

### Sources
davshaw-b_inbox_309

---

## 8. Which matters have explicit deadlines, scheduled dates or effective dates? For each, what action was expected and who appears responsible?

### Answer
- Red Rock in-service: "Stations 1/2 June 15, 2002 / Station 3 July 1, 2002" — TW to decide on shipper notice / Oneok capacity (Lorraine Wilworth) [M1]
- Red Rock contract amendments "by this Friday" — Michelle Kelhurst [M2]
- Richardson invoice "due on December 26" ($1,661,462.15) — Paul Corland / Rick Zelby (collections) [M3]
- Colorado payment "Confirmed 2/06/2002" — check to Colorado Dept of Revenue (James Nasham) [M4]
- Kevin Davby VP "effective November 12, 2001" — Rod Malhurst / HR posting [M5]
- USGT FERC response "file the response on Wednesday", comments "by noon tomorrow" — Bill Davshaw [M6]; also comments "by noon on Monday, December 10" [M7]
- CPUC advice protest "file this tomorrow", comments "by 10 a.m. tomorrow" — Bill Davshaw [M8]
- MSN service "hopefully, by the end of the day" — Andrew Yorford [M9]
- EGF Operating Committee meeting "WEDNESDAY, OCTOBER 24TH AT 8:00 A.M." — Blanca Quiwick (convener) [M10]
- EGS floor meetings "Tuesday, February 5" and "Wednesday, February 6" — John Wesman / ETS [M11]
- TransColorado meter outage "Starting at 09:00 MST on 3-19-02" — Lawrence Highurst [M12]
- Duke #27579 receipt move during "Sutbury outage scheduled for 3/5-7" — Lorraine Wilworth [M13]
- Negotiated Rate Orders meeting "Monday, Dec. 3 from 3 - 4 pm" — Josie Lomwick [M14]
- Xcel training "12:00 PM - 4:30 PM on 11/15/01", reply "by this Thursday" — Tim Fenford [M15]
- ENS settlement "complete this by Wednesday this week" — Ed Davstead [M16]
- PSEG settlement "finalize this by tomorrow or early next week" — Laurel Burlin [M17]
- Citizens capacity invoices "due on December 14, 2001"; capacity "recalled ... on 11/30/2001" — Elizabeth Verdock [M18]
- Morgan Stanley netting comments "by Monday" — Beth Renman / John Hartsey [M19]
- Business cards "IN-HAND by April 2nd and a proof by Wednesday March 26th" — Ricki Holver [M20]
- AOS nomination deadlines "8:55MCT / 9:00MCT / 9:45MCT / 10:30MCT" — Mark Wesby / Jim [M21]

### Supporting messages
- [M1] `sutgate-t_inbox_757`; [M2] `sutgate-t_inbox_179`; [M3] `davshaw-b_inbox_118`; [M4] `sutgate-t_inbox_971`; [M5] `davshaw-b_inbox_397`; [M6] `davshaw-b_inbox_309`; [M7] `davshaw-b_inbox_199`; [M8] `davshaw-b_inbox_348`; [M9] `crasey-m_inbox_58`; [M10] `malhurst-r_inbox_22`; [M11] `embdale-d_inbox_101`; [M12] `embdale-d_inbox_53`; [M13] `embdale-d_inbox_559`; [M14] `davshaw-b_inbox_155`; [M15] `kinbert-l_inbox_274`; [M16] `senwick-j_inbox_228`; [M17] `wesland-e_inbox_134`; [M18] `kinbert-l_inbox_158`; [M19] `morver-m_inbox_160`; [M20] `norby-s_inbox_63`; [M21] `delby-yorgate-p_inbox_103`

### Relevant graph entities
- People/owners: Lorraine Wilworth, Michelle Kelhurst, Paul Corland, Rick Zelby, James Nasham, Rod Malhurst, Bill Davshaw, Andrew Yorford, Blanca Quiwick, John Wesman, Lawrence Highurst, Josie Lomwick, Tim Fenford, Ed Davstead, Laurel Burlin, Elizabeth Verdock, Beth Renman, Ricki Holver, Mark Wesby. Matters: Red Rock, Richardson, Colorado tax, Davby, USGT/RP97-288, CPUC advice, MSN, EGF, EGS, TransColorado outage, Duke #27579, PSEG, Citizens, Morgan Stanley, AOS.

### Contradictions / superseded
- None material; several dates are relative ("tomorrow", "by Monday") and depend on the message date.

### Information gaps
- The corpus does not give a single consolidated deadline calendar; dates are scattered across threads and some are relative to an unstated "today".

### Sources
sutgate-t_inbox_757, sutgate-t_inbox_179, davshaw-b_inbox_118, sutgate-t_inbox_971, davshaw-b_inbox_397, davshaw-b_inbox_309, davshaw-b_inbox_199, davshaw-b_inbox_348, crasey-m_inbox_58, malhurst-r_inbox_22, embdale-d_inbox_101, embdale-d_inbox_53, embdale-d_inbox_559, davshaw-b_inbox_155, kinbert-l_inbox_274, senwick-j_inbox_228, wesland-e_inbox_134, kinbert-l_inbox_158, morver-m_inbox_160, norby-s_inbox_63, delby-yorgate-p_inbox_103

---

## 9. What was Kevin Davby's exact new title and job description, and from what date did the change take effect?

### Answer
- Election/effective date: "Is elected VP of: ETS; TW; and NNG, effective November 12, 2001." [M1]
- Exact title (for now): "in NNG and TW his title (for now) should be Vice President, Commercial and Financial Transactions Support" [M1]
- Reporting line: "Kevin will be reporting directly to me" (Rod Malhurst) [M1]
- Job description: requested but not stated — "we will need new job descriptions for TW and NNG. Bill, please let Miranda and I know exactly what his job description will be." [M1]

### Supporting messages
- [M1] `davshaw-b_inbox_397` — Malhurst, Rod / Verdock, William E. / Graystead Jr., Frazier (RE: Kevin A. Davby)

### Relevant graph entities
- Kevin A. Davby (person); ETS, TW, NNG (companies); Rod Malhurst, Bill Verdock, Frazier Graystead, Miranda Gilmore (people)

### Contradictions / superseded
- Title conflict: Malhurst gives a specific title ("Vice President, Commercial and Financial Transactions Support") while Verdock says "Kevin is simply VP of these companies." The specific title is marked "(for now)".

### Information gaps
- The exact job description is not in the corpus (it was requested from Bill but never provided in these messages).

### Sources
davshaw-b_inbox_397

---

## 10. Which counterparties terminated deals with Corvane, which deals did they terminate, and when did the terminations take effect?

### Answer
- BNP Paribas: "The receivables deal has been terminated. Feel free to net and setoff to your hearts content." (BNP Paribas Master Netting Agreement thread) [M1]
- A current list exists but is an attachment: "The attached spreadsheet is the most current list of counterparties who have terminated some or all deals with us and the date the termination took affect." [M2]

### Supporting messages
- [M1] `morver-m_inbox_316` — Walbert, Joel to Willand/Morver/Kescroft et al. (RE: BNP Paribas Master Netting Agreement)
- [M2] `hartwood-h_inbox_132` — Davlin, John to Midworth/Lomner/Norland et al. (FW: Terminated deals)

### Relevant graph entities
- BNP Paribas (counterparty); Corvane entities (company); terminated-deals spreadsheet (attachment, not in corpus)

### Contradictions / superseded
- None.

### Information gaps
- The full enumeration of counterparties, the specific deals terminated, and the effective dates lives in the "attached spreadsheet" (M2), which is **not** present in the corpus. Only the BNP Paribas receivables termination (M1) can be confirmed; the complete answer to this question cannot be produced from the corpus alone.

### Sources
morver-m_inbox_316, hartwood-h_inbox_132

---

## Summary of information gaps
- Q1: `TWFERCExtension.doc` (draft FERC extension letter) not in corpus.
- Q3: `SRCredit.doc` demand letter and the alleged Global Netting Agreement not in corpus.
- Q4: Colorado audit notice and protest filing not in corpus.
- Q5: petition and citation not in corpus; service outcome unrecorded.
- Q6: execution confirmation of the contract amendments not in corpus.
- Q7: Mark's "additional information" and `RP97-288 AnswerindA.doc` not in corpus.
- Q8: no consolidated deadline calendar; several dates are relative.
- Q9: exact job description never provided in the corpus.
- Q10: the terminated-deals spreadsheet (the authoritative list) is not in the corpus — only BNP Paribas is confirmable.