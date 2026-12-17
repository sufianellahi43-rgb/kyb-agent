# KYB Agent

A Python agent that runs Know Your Business (KYB) screening on a UK company. Give it a company name or number and it:

1. Finds the company on **Companies House**. It only picks a company when the name matches exactly (ignoring case, punctuation and suffixes like Ltd/PLC). Otherwise it lists the options and asks you to rerun with a company number.
2. Pulls the company profile and checks for red flags: status, incorporation date, insolvency history, overdue accounts or confirmation statement, and registered office in dispute or undeliverable. It also pulls **all** current officers and **all** current persons with significant control (PSCs), including corporate PSCs, following every page of results. It checks PSC exemptions (e.g. listed on a UK regulated market) and PSC statements too.
3. Screens the company, every current officer and every current PSC against a **local copy of six sanctions lists** taken from OpenSanctions: the UK FCDO Sanctions List, UK HMT/OFSI Investment Bans, the UN Security Council Consolidated list, the EU Financial Sanctions Files, the EU Council Official Journal list and the US OFAC SDN list. Matching tolerates typos, accents, reordered names and missing or extra middle names. For people, the Companies House date of birth sorts each hit into **strong / possible / weak**. Every report names the lists it screened.
4. Sets a **risk rating in code** (LOW / MEDIUM / HIGH / REFER, or INCOMPLETE), using rules in `risk.py` and weights in `config.toml`. Dissolved, closed or wound-up companies get the outcome **NOT ACTIVE** instead of a rating, but they are still screened, and a strong sanctions hit still shows as HIGH. Claude writes the narrative only. It cannot change the rating.
5. Saves every run (inputs, every tool call and result, the rating, its reasons and the report) to an **audit log** with a human review status.

It runs on its own agent loop, written directly against the Anthropic Messages API with no agent framework. Claude decides which tools to call. Code then checks that nobody was missed, screens anyone the agent skipped, and computes the rating.

See [DESIGN.md](DESIGN.md) for why it works the way it does, and for the latest evaluation results.

## Setup

1. Install Python 3.11+ and the libraries:
   ```
   py -m pip install -r requirements.txt
   ```
2. Copy `.env.example` to `.env` and fill in your keys:
   ```
   ANTHROPIC_API_KEY=...
   COMPANIES_HOUSE_API_KEY=...
   ```
   - Anthropic: https://console.anthropic.com
   - Companies House: https://developer.company-information.service.gov.uk

   `.env` is in `.gitignore`, so it is never uploaded to GitHub.
3. Download the OpenSanctions sanctions bulk file (`targets.simple.csv`) from https://www.opensanctions.org/datasets/sanctions/ and save it as `data/targets.simple.csv`.
4. Build the local sanctions database (takes about 15 seconds):
   ```
   py load_sanctions.py
   ```
   It only loads entities on the lists in `allowed_datasets` (`config.toml`), and prints how many came from each list. Rerun steps 3 and 4 regularly, and after changing `allowed_datasets`. The report warns you when the data is more than 2 days old. `data/` is in `.gitignore`.

On Windows use `py`. `python` may open the Microsoft Store instead.

## Run it

```
py kyb_agent.py
```

Type a company name (e.g. `Tesco PLC`) or a company number (e.g. `00445790`). The agent prints each tool call as it runs, then the report. The top of the report (company facts, rating, reasons and sanctions results) comes from code. The narrative underneath is written by Claude.

## Review and audit

Every run is saved to `data/audit.db` with `review_status = pending`.

```
py audit.py list                          # recent runs
py audit.py show 12                       # one run's report and every tool call
py audit.py review 12 cleared "DOB differs, different person"
py audit.py review 12 escalated "Possible match, sent to MLRO"
```

## Tests

```
py -m pytest
```

The tests use a small made-up sanctions list and fake Companies House responses, so they need no keys or network. They cover name normalisation, matching (middle names, reordering, typos, accents, single-word names, entity types), the date-of-birth logic, every risk rule, 429 retries, pagination and the coverage check.

## Evaluation

The eval measures how well sanctions matching works, separately from the agent.

```
py eval/build_testset.py                            # builds the dev and test files (fixed seed)
py eval/tune.py                                     # threshold sweep, dev set only
py eval/run_eval.py --split dev --show-errors 20    # work on the dev set
py eval/run_eval.py --split test --label final      # final report only
```

- `build_testset.py` writes `eval/testset_dev.json`, `eval/testset_test.json` and `eval/testset_test.sha256`. The JSON files are in `.gitignore`, because the script and its seed can rebuild them.
- `run_eval.py` refuses to run on a test file whose hash has changed, and never prints individual test-set errors.
- Results are saved in `eval/results/` with a timestamp. Tune on `dev`, and run `test` once at the end.

## Settings

`config.toml` holds the lists to screen (`allowed_datasets`), the matching thresholds, the data freshness limit and every risk rule's points or outcome. Change values there, not in the code. After changing `allowed_datasets`, rerun `load_sanctions.py`. Until you do, reports warn that the config and the database differ.

## Files

| File | What it does |
|---|---|
| `kyb_agent.py` | Agent loop, tool definitions, coverage check, report |
| `companies_house.py` | Companies House calls (timeouts, 429 backoff, pagination) |
| `sanctions.py` | Sanctions matching: blocking, scoring, date-of-birth tiers |
| `matching.py` | Name normalisation shared by the loader, matcher and eval |
| `load_sanctions.py` | Builds `data/sanctions.db` from the OpenSanctions CSV |
| `risk.py` | Deterministic risk rating |
| `models.py` | Pydantic models for every tool result and the report |
| `audit.py` | Audit log and review status |
| `config.py`, `config.toml` | Settings |
| `eval/` | Test set builder, threshold tuning, evaluation |
| `tests/` | pytest tests |

## Tech used

Python, the Anthropic API with tool use, the Companies House public data API, OpenSanctions bulk data in SQLite, `rapidfuzz`, `anyascii`, `pydantic`, `requests`, `python-dotenv` and `pytest`.
