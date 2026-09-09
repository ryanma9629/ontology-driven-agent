# Credit and lending datasets for ODA examples

Research date: 2026-09-08. This note uses publisher, lender, GSE, UCI, and
benchmark-owner materials only. “Action suitability” means that an ODA Action
could be safely *authored over a controlled copy*; it does not mean that a
historical row proves an agent should take that action.

## Recommendation

**Use Spider `loan_1` as the first committed ODA example, optionally paired
with a small, synthetic servicing/action fixture.** It is a 28 KB, three-table
SQLite database with 80 released natural-language/SQL examples, a permissive
enough benchmark licence for a derivative corpus (CC BY-SA 4.0), and explicit
keys/foreign keys. It exercises Object Types (`BankBranch`, `Customer`,
`Loan`), Links, aggregation and joins without accepting any lender-data terms.

For a richer *read-only* demonstration, model a deliberately small, separately
licensed extract of **UCI German Credit**. Do not make Home Credit, Lending
Club, Prosper, Fannie Mae, or Freddie Mac the default distributable fixture:
their size, account/registration requirements, or redistribution terms make
the repository harder to clone and share. None of the real-world sources
contains a decision-policy, authorization, approval, or idempotency trace;
their observed outcomes must not be converted into ODA Actions. Add actions
such as `place_servicing_hold` or `record_manual_review` only to a synthetic
overlay with explicit policy and audit fields.

## Comparison

| Candidate | Relational structure and practical size | NL question / SQL corpus | Reuse caveat | ODA fit |
|---|---|---|---|---|
| **Spider `loan_1`** | `bank`, `customer`, `loan`; released SQLite is 28 KB. Three PKs and FKs from customer/loan to bank plus loan to customer. | **Yes:** 80 released examples across the public train/dev JSON; each pairs `question`, `db_id`, and gold `query`. | Spider is CC BY-SA 4.0; preserve attribution/share-alike. It is a benchmark-created banking example, not lender operational data. | **Best first example.** A compact T-Box, links and Modeled SQL evaluation; use a synthetic mutation layer for Actions. [Spider][Spider] [format][Spider-format] |
| **UCI Statlog (German Credit Data)** | 1,000 instances, 20 features, no missing values; original symbolic and numeric variants are effectively one wide application/risk table. | No released NL-to-SQL corpus. It is a classification dataset, including good/bad risk label and a cost matrix. | CC BY 4.0. UCI warns that the later South German Credit dataset corrects serious coding/background defects in Statlog. | **Good secondary, read-only example:** `CreditApplication` and risk features; too flat for Links or servicing Actions. [UCI][UCI] [correction][UCI-corrected] |
| **Home Credit Default Risk** | 10 CSVs; 2.68 GB / 346 columns in the competition release. Application rows link to bureau credits and monthly bureau/POS/card balances, prior applications and instalment history. | No official NL-to-SQL benchmark found. | Kaggle competition data is subject to competition rules and requires account/sign-in/rule acceptance. | Rich applicant/application/credit-history ontology, but too large and encumbered for a committed fixture; observed default target is not an Action. [competition data][HC] |
| **LendingClub** | No current first-party public LoanStats download, schema, size, or redistribution licence was verifiable in this review. | No first-party NL-to-SQL corpus found. | Do not use Kaggle/GitHub mirrors as a supposedly authoritative distributable source. | **Do not select** until LendingClub supplies a current dataset and terms. [Investor Relations][LC] |
| **Fannie Mae Single-Family Loan Performance** | Static origination plus monthly performance through payoff, liquidation, or REO. The current historical layout has 108 fields (including LTV, UPB, delinquency, modification and foreclosure/ADR facts); delivery is multi-year rather than a fixed small archive. | No official NL-to-SQL benchmark found. | Registration/terms constrain redistribution and external commercial use. | Strong mortgage-origination/servicing lifecycle model; use only by a deployment that has accepted the source terms. No underwriting/servicing-action rationale. [programme][FM] [layout][FM-layout] |
| **Freddie Mac Single-Family Loan-Level** | Quarterly origination plus matching monthly performance files; ~56 million mortgages, 1999-01-01 through 2026-03-31. | No official NL-to-SQL benchmark found. | Free limited non-commercial/academic use under terms; commercial redistribution requires a licence. Data is unaudited and may change. | Best large-scale lifecycle/loss model, but an unsuitable repository fixture. Treat delinquency/prepayment/REO as facts, never operational commands. [dataset][FMC] [guide][FMC-guide] |
| **Prosper exports** | `Loan` has listing/loan keys, amounts/rates, grade, DTI, term and status; mutable `LoanPerformance` provides cycles, DPD, balances, defaults and observation date. Export size is account/entitlement-dependent, not a fixed public artifact. | No official NL-to-SQL benchmark found. | Data export access requires a valid account/API credentials; monthly loan-level data requires a Data License Agreement, and terms prohibit public row-level display/publication. | Strong status-transition model but unsuitable for redistribution; events are evidence, not approved Actions. [access terms][Prosper-access] [schema][Prosper-schema] |

## Text-to-SQL coverage and limits

Spider’s official release is the only directly usable credit-shaped subset
verified here. The benchmark owner documents 10,181 questions, 5,693 distinct
SQL queries, 200 multi-table databases and 138 domains, and its repository
defines the question/SQL and PK/FK metadata format. [Spider][Spider]
[format][Spider-format] The `loan_1` figures above
were counted from the official downloadable archive (training and development
JSON only); hidden test questions should not become an ODA acceptance fixture.

SParC and CoSQL reuse Spider databases and are useful *after* `loan_1`:
SParC supplies multi-turn SQL interactions and CoSQL adds clarification and
unanswerable turns. Both remain read-query supervision, not authority to
mutate loans. BIRD supplies a larger SQLite/question/SQL corpus but its
official overview does not identify a credit/lending subset; therefore it is
not an actionable candidate without separately inspecting the released corpus.
[SParC][SParC] [CoSQL][CoSQL] [BIRD][BIRD]

## Modeling outline

For `loan_1`, retain all three tables as Object Types rather than flattening
them: a branch owns customers and loans, while a loan belongs to its customer.
Expose loan amount/type and customer credit score as Properties; use bank
customer counts only as a stored fact, not as an inferred count. Test Modeled
SQL against the released question/SQL pairs (aggregate, filter, join) but
translate physical names to business names before evaluation. Add synthetic
`ServicingCase` / `Review` objects if the example needs Action lifecycle tests;
their actions must be separately permissioned and audited under ODA's Action
contract.

## Primary sources

[HC]: https://www.kaggle.com/competitions/home-credit-default-risk/data
[LC]: https://ir.lendingclub.com/
[FM]: https://capitalmarkets.fanniemae.com/credit-risk-transfer/single-family-credit-risk-transfer/fannie-mae-single-family-loan-performance-data
[FM-layout]: https://capitalmarkets.fanniemae.com/sites/capmrkt/files/2024-07/crt-file-layout-and-glossary.pdf
[FMC]: https://www.freddiemac.com/research/datasets/sf-loanlevel-dataset
[FMC-guide]: https://www.freddiemac.com/fmac-resources/research/pdf/user_guide.pdf
[Prosper-access]: https://help.prosper.com/hc/en-us/articles/210013083-Where-can-I-download-data-about-loans-through-Prosper
[Prosper-schema]: https://www.prosper.com/Downloads/Services/Documentation/ProsperDataExport_Details.html
[UCI]: https://archive.ics.uci.edu/dataset/144/statlog%2Bgerman%2Bcredit%2Bdata
[UCI-corrected]: https://archive.ics.uci.edu/dataset/573/south%2Bgerman%2Bcredit%2B
[Spider]: https://yale-lily.github.io/spider
[Spider-format]: https://github.com/taoyds/spider/blob/master/README.md
[SParC]: https://yale-lily.github.io/sparc
[CoSQL]: https://yale-lily.github.io/cosql
[BIRD]: https://github.com/AlibabaResearch/DAMO-ConvAI/tree/main/bird
