# Design notes

This file explains the decisions behind the KYB agent, in plain English.

## The overall shape

```
you type a company ─► agent loop (Claude picks tools) ─► code checks coverage ─► risk.py rates ─► Claude writes narrative ─► report + audit log
```

Claude is good at deciding what to look up next and at writing a readable summary. It is not a reliable place for a compliance decision. So the LLM gathers facts and writes prose, and **code** makes sure every check ran and sets the rating.

## Why a local copy of the sanctions data

The agent used to call the OpenSanctions API. It now reads the bulk file (`targets.simple.csv`) loaded into SQLite.

- **No per-call cost or rate limit.** One screening runs 5 to 20 checks, and the eval runs about 1,000.
- **Repeatable.** Every result is tied to a known version of the data. The report and the audit log record the data date, so you can show what the list said on the day.
- **Explainable.** We control the matching, so every hit says *why* it matched.

The cost is **freshness**. Sanctions lists change daily, so the local copy has to be refreshed. The report shows the data date and warns when it is more than 2 days old (`stale_after_days` in `config.toml`). The date used is the newest `last_seen` in the file, which is when OpenSanctions produced the export, not when you happened to load it.

## Which sanctions lists are screened, and why

OpenSanctions' "sanctions" collection bundles 94 datasets from around the world. A UK firm is not bound by most of them, and some actively mislead. For example, Russia's counter-sanctions against US citizens ("Russia Personal Sanctions Targeting US Citizens") listed a "John S. Kennedy". That made a Tesco director a possible match and the whole Tesco screening a REFER.

The agent now screens only the lists in `allowed_datasets` (`config.toml`). The names are taken exactly from the `dataset` column of the bulk file:

| List | Entities | Why |
|---|---|---|
| UK FCDO Sanctions List | 6,655 | The UK sanctions list. Legally binding on a UK firm. |
| UK HMT/OFSI Investment Bans | 11 | UK restrictions on investing in certain (mainly Russian) firms. |
| UN Security Council Consolidated Sanctions | 1,002 | UN sanctions, which the UK implements. |
| EU Financial Sanctions Files (FSF) | 7,881 | The EU's financial sanctions list. |
| EU Council Official Journal Sanctioned Entities | 9,607 | The EU's legal source. It carries new designations sooner than the FSF. |
| US OFAC Specially Designated Nationals (SDN) List | 20,599 | The main US list. Relevant to anyone dealing in dollars or with US counterparties. |

Together they cover 27,295 of the 74,545 entities in the file.

Left out on purpose:
- **UN Security Council 1718 Designated Vessels List:** vessels only, which we never screen.
- **US OFAC Consolidated (non-SDN) List:** a different, narrower set of OFAC programmes.
- **US Trade Consolidated Screening List:** a bundle of US export-control lists, not sanctions.

How it works:
- **The loader drops every entity that isn't on at least one allowed list.** It keeps the full `dataset` value on every row, and records in the database's metadata which lists it was built from.
- **Each match shows which allowed lists the entity is on.**
- **Each report prints the lists actually screened.** These are read from the database, not the config. If someone edits `allowed_datasets` without rerunning the loader, the report says so.
- **A misspelt list name in the config stops the loader** rather than silently screening fewer lists.

## How a name is matched

### 1. Normalising (`matching.py`)

Both the list and the query go through the same `normalise()`:

- **Transliterate to ASCII** with `anyascii`, so "José" becomes "jose" and "Зелинский" becomes "zelinskiy". This also makes Cyrillic aliases comparable with Latin spellings. (`anyascii` was chosen over `unidecode` because unidecode is GPL-licensed.)
- Lowercase, turn punctuation into spaces, and collapse whitespace.
- Drop company suffixes as whole words: ltd, limited, llc, plc, inc, llp, jsc, pjsc, co. So "Acme Ltd" and "ACME LIMITED" become the same name.
- For **people only**, drop titles (Mr, Dr, Sir...). Companies House writes names like "AKHONDI-ASL, Aziz, Mr." Titles are kept for companies, so "Dr Martens" stays "dr martens".

### 2. Blocking: finding candidates quickly

There are about 270,000 list names. Scoring every one would be slow, so the loader also builds a **tokens table** (one row per word per name, indexed on the word). A query only looks at list names that share at least one meaningful word with it.

- **Very common words are skipped.** These are legal forms and filler ("company", "the", "trading", "group", "ooo"...), plus any word found in more than 1,000 list names ("al", "muhammad", "obshchestvo"...). Without this, "Muhammad X" would pull thousands of candidates.
- **Fallback for common-only names.** If a name has fewer than two usable words (e.g. "Mohammed Ali"), the rarest of its common words are used anyway, so it is never left unchecked.
- **Fallback for typos.** If a query word does not exist anywhere in the list (e.g. "Rostselash"), it is probably misspelt. The closest real list words starting with the same letter ("rostselmash") are used to find candidates instead.

The old design looked only at names with the **same first word**. That missed every reordered name ("Sidorov Ivan") and every typo in the first word.

### 3. Scoring: why two scorers

Each candidate gets two `rapidfuzz` scores:

- **token_sort_ratio** sorts the words, then compares the characters. It handles reordering and small typos. It drops sharply when one name has extra words, so "Ahmed Sultan" vs "Ahmed Jasim Hussein Sultan" scores only about 60.
- **token_set_ratio** compares the shared words separately from the extra ones. It gives 100 when one name's words all appear in the other, which is exactly the missing or extra middle name case.

The final score is the higher of the two. But token_set_ratio is dangerous on its own: "Sberbank" vs "Sberbank Capital" also scores 100. So it only counts when:

- **at least two words matched**, and
- **every word of the shorter name was found** in the longer one. Otherwise "Property Management ACS" would score 90 against "Pacific Real Estate Property Management Company" while its distinctive word "ACS" is ignored.

Words are aligned one to one. Two words match if they are identical, or if both have 4+ letters and are at least 80% similar (one typo). Single letters (initials, the "A" in "S.A.") never count as matching words.

Hard rules on top:

- **People need two matching words** (e.g. first name and surname). If either name has only one word ("Madonna"), it must match exactly.
- **Companies:** one shared word is never enough ("Logistics AB" vs "Abel Logistics").
- **The same words in a different order** always score 100.
- **Entity type is respected.** People are only compared with `Person` entries. Companies are only compared with `Company`, `Organization` and `LegalEntity` entries. Vessels, aircraft and crypto wallets are never compared.

Each match reports the matched words, both scores and the final score, so a reviewer can see why it fired.

### 4. Thresholds and the trade-off

Thresholds were tuned on the **dev** set only (`eval/tune.py`). Both are **88** (`config.toml`).

On dev, recall and false positives were flat across roughly 86 to 90 for people and 80 to 92 for companies. 88 sits in the middle of both flat ranges, so small changes in the data shouldn't tip it over an edge. Above about 92, recall falls quickly (typos and middle-name cases are lost). Below about 84, false alarms climb.

After restricting to the six lists, the thresholds were re-checked on the new dev set and left unchanged: 97.8% recall, 0.6% false positives.

The trade-off favours **catching sanctioned parties over avoiding false alarms**. A missed sanctioned party is a regulatory breach. A false alarm costs a few minutes of an analyst's time, and date of birth (below) takes the sting out of most of them.

## The middle-name decision (strict overlap guard)

token_set_ratio only counts when every word of the shorter name is found in the longer one: the **strict** guard. A looser version would let it count whenever any two words match. Both were measured on the dev set:

| Dev set | Strict (kept) | Loose |
|---|---|---|
| Recall overall | 97.8% | 97.8% |
| Middle name removed | 100% | 100% |
| Extra middle name | 100% | 100% |
| False positive rate (clean names) | 0.6% | 0.6% |
| Extra matches shown to reviewers | 0 | +40 (36 weak, 4 possible), all for other listed people |
| Time per person check | 11.2 ms | 11.2 ms |

The loose guard caught nothing extra. The earlier middle-name misses had a different cause: on very common names such as "Ahmed Sultan", more than five listed people tied on score and the expected one fell outside the top five. Now that dates of birth are passed, the right person ranks first as a strong match. Loose only added noise, so **strict was kept**.

## How date of birth is used

Companies House gives month and year of birth for officers and individual PSCs. The list often has a full date, a year, or several dates. Each person match is sorted into:

| Tier | Meaning | Rating effect |
|---|---|---|
| **strong** | name matches and a list date of birth agrees (year, plus month when both sides have one) | HIGH |
| **possible** | name matches, but there is nothing to compare (no DOB on the list, or none from Companies House) | REFER |
| **weak** | name matches but every list DOB conflicts, so probably a different person | listed only |

Weak matches are **shown, not dropped**. A wrong DOB on a list is possible, so a human should still see them. For companies there is no DOB: an identical normalised name is strong, and a similar name is possible.

The agent is asked to pass the DOB. Code also fills it in from the Companies House record if the agent forgets, so DOB matching never depends on the LLM remembering.

## Why the rating is set by code

`risk.py` takes the structured findings and returns a rating plus a list of reasons. Each reason names the rule that triggered it, its effect and the evidence.

- **Same facts, same rating, every time.** An LLM can rate the same company differently on two runs, or be talked out of a HIGH by the wording of a tool result.
- **Auditable.** "Why was this MEDIUM?" is answered by the reasons list, not by a paragraph of prose.
- **Easy to change.** The rules' points and outcomes live in `config.toml`.

Rules:

| Rule | Effect |
|---|---|
| strong sanctions match | sets HIGH |
| possible sanctions match | sets REFER |
| weak sanctions match | listed, no effect |
| dissolved, closed, converted-closed, removed or in liquidation | sets **NOT ACTIVE** |
| administration, receivership, voluntary arrangement, insolvency proceedings | sets HIGH |
| insolvency history | +30 |
| accounts overdue | +20 |
| confirmation statement overdue | +20 |
| incorporated in the last 12 months | +20 |
| registered office in dispute | +25 |
| registered office undeliverable | +25 |
| no PSCs **and** no PSC exemption **and** no PSC statement | +30 |
| a check failed / no company identified | sets INCOMPLETE |

Points: 20+ is MEDIUM and 50+ is HIGH. When several outcomes apply, the most severe wins: LOW < MEDIUM < NOT ACTIVE < REFER < INCOMPLETE < HIGH. A confirmed sanctions hit matters more than an unfinished check, which matters more than a possible match awaiting review.

**NOT ACTIVE** is an outcome, not a risk rating. A dissolved company can't be onboarded as a trading customer, so calling it "HIGH risk" would mix two different questions.
- The company and its officers are **still screened**, because the people may run other companies.
- A **strong sanctions hit still shows as HIGH**, because a hit outranks everything.
- A **possible match (REFER) or a failed check (INCOMPLETE) also still shows**, so nothing needing a human is hidden.
- NOT ACTIVE **replaces the points bands**: overdue filings on a dissolved company don't turn it into "HIGH". Those reasons are still listed.

Companies in administration, receivership or a voluntary arrangement often keep trading while insolvent, so they stay a HIGH rating rather than NOT ACTIVE.

**The LLM writes the narrative only.** It is told the rating and reasons are fixed and not to state a rating. The rating, reasons and sanctions results at the top of the report are printed by code, not by Claude.

**Code also guarantees coverage.** After the loop, code checks that the company, every current officer and every screenable PSC had a successful sanctions check (matched on the same words, in any order and ignoring titles). It screens anyone missed and fetches PSC exemptions or statements if the agent skipped them. These calls are marked `called_by = code` in the audit log. A super-secure PSC has no name to screen, and the report says so.

## What the audit log records

`data/audit.db` holds two tables.

- **runs**: one row per screening, with:
  - start and finish times and the input
  - the company number
  - the sanctions data date and load date
  - the rating and reasons (JSON)
  - the report as text and as JSON (the full `KYBReport` Pydantic model)
  - `review_status` (pending / cleared / escalated), the review time and a note
- **tool_calls**: every tool call, with its order, time, who made it (agent or code), the input, the full output, whether it failed, and how long it took.

Every result is a Pydantic model (`models.py`), so the audit log, the risk rules and the report all read the same fields.

## Companies House details

- **Only current officers** (no `resigned_on`) and **current PSCs** (no `ceased_on`). Every page is fetched, 100 at a time, so large companies are not cut off. Tesco has 75 officer records, of which 12 are current.
- **Secretaries are screened too.** The old version only screened directors.
- **Corporate PSCs and other legal-person PSCs** are screened as companies.
- A **404** from the PSC statements endpoint means "no statements", not an error.
- **Every request has a 15-second timeout.** 429 and 5xx responses are retried up to 5 times, waiting for `Retry-After` or 1, 2, 4, 8 seconds.
- **Search:** a company number is looked up directly. A name is only auto-selected if exactly one result matches it after normalising. Otherwise the run stops and lists the options.

## Latest evaluation results

**The test set.** It was built with seed 2027 from the six allowed lists only (`eval/build_testset.py`). It holds 320 sanctioned names: 130 people, 130 companies and 60 with accents. Each has realistic variations:
- exact
- extra middle name
- middle name removed
- reordered
- one typo
- accents removed
- company suffix changed or removed
- **first name reduced to an initial** ("J. Smith")

There are **660 clean names**:
- 298 current officers of 50 large UK companies
- 76 officers of small UK companies
- 130 small UK company names
- 156 harder made-up names that share a first name or surname with sanctioned people, e.g. a sanctioned surname with a *different* sanctioned first name

A made-up clean name was dropped if any listed person's name contains both its words, since a match would then be correct. People are screened with a date of birth, as the agent does:
- sanctioned names: the list's own month and year
- real officers: their Companies House date of birth
- made-up names: a random one

The set is split by entity into dev (1,058 names) and test (1,067 names). The test file's SHA-256 is saved in `eval/testset_test.sha256`.

**Process.** All tuning and the strict/loose comparison used dev only. The test set was run **once**, after all matching and rating code was final, and individual test errors were never looked at. (The only change afterwards was pointing `eval/tune.py` at the dev file, which can't affect the result.)

| Final, test set (1,067 names) | Result |
|---|---|
| **Recall** | **97.8%** (724 of 740) |
| people / companies | 96.2% / 100% |
| exact, extra middle, middle removed, reordered, typo, accents | 100% each |
| suffix changed / removed | 100% / 100% |
| **first name → initial** | **78.1%** (all 16 misses are this variation) |
| Hits by tier | 638 strong, 86 possible |
| **False positive rate** | **0.9%** (3 of 327 clean names) |
| people / companies | 1.2% / 0% |
| UK large-company officers | 0.7% |
| UK small-company officers | 5.4% (2 of 37) |
| hard made-up names / UK company names | 0% / 0% |
| False alerts by tier | 3 weak (date of birth conflicts), so no false REFER or HIGH |
| Time per check | avg 17.4 ms, p95 57.7 ms |

**Limitations of these numbers:**
- **The variations are synthetic.** Real misspellings, transliterations and aliases are messier than one random typo or a dropped middle name, so real-world recall will be lower.
- **The sample is modest.** About 330 clean names per split means one name is about 0.3 percentage points, and the small-company officer group is only 37 names. The false positive rate is a rough estimate, not a guarantee.
- **The dates of birth are idealised.** True positives use the list's own date of birth, so they almost always come out "strong". In real life a director's Companies House date can be missing or differ from the list.
- **Clean names were checked against the list with exact words only.** A few near-misses (e.g. a one-letter spelling difference from a listed person) remain, and count as false positives.
- **The previous baseline** (66.8% recall, first-word matching) was measured on the old test set drawn from all 94 lists. It isn't directly comparable. Its results are kept in `eval/results/` for reference.

## Known limitations

- **Nicknames and short forms.** "Ken Murphy" vs "Kenneth Murphy" or "Bob" vs "Robert" are not linked. A nickname table would fix this.
- **Non-Latin scripts.** Transliteration has several valid spellings (Aleksandr / Alexander / Oleksandr). Typo tolerance covers some of this, but not all. Arabic names with many spelling variants (Mohammed / Muhammad / Mhmd) are only partly covered.
- **Typos in the first letter**, or in a word that happens to be another real list word, can be missed by the typo fallback.
- **First names reduced to an initial** ("J. Smith", "T. Raad"). Initials are ignored when counting matching words, so "T. Raad" is left with a single real word. A one-word person name must match exactly, so these are missed: 78% recall on the test set, and every miss in the final eval was this case. Names with a middle name still match ("I. Petrovich Sidorov" keeps two real words). Fixing this would need a rule that lets an initial match the first letter of a list first name, plus a check on what that does to false positives. It was deliberately not changed in this round.
- **Data freshness.** The local copy is only as current as your last download. The report warns after 2 days, but nothing downloads the file automatically.
- **List coverage.** Only the six lists above are screened. A party sanctioned only by another country (e.g. Switzerland, Canada, Australia) will not be flagged. Review `allowed_datasets` when your obligations change.
- **Matches are capped at 5 per check**, with a count of the others.
- **Thresholds and common-word cut-off were tuned before the list restriction.** They were re-checked on the new dev set but not re-tuned.
- **Same person, two records.** Companies House can list one person as both an officer and a PSC under slightly different names. They are then screened twice. That's harmless, but noisy.
- **Companies House data is self-reported** and not verified by Companies House.
