# KYB Agent

> **Status: In progress: not yet tested against the live APIs.**

A small Python agent that runs Know Your Business (KYB) screening on a UK company. Give it a company name and it:

1. Finds the company on **Companies House**.
2. Pulls its profile (status, incorporation date, overdue accounts, insolvency history), its current directors, and its current persons with significant control (owners).
3. Checks the company and every current director and owner against sanctions and PEP lists using **OpenSanctions**.
4. Writes a short report covering who was checked, any red flags, possible matches that need human review, and a risk rating of LOW, MEDIUM, HIGH, or INCOMPLETE.

It runs on my own agent loop, written directly against the Anthropic Messages API with no agent framework. Claude decides which tool to call next. The loop runs that tool, sends back the result (or the error), and repeats until the report is finished, up to 20 turns. If any check fails, the agent is told to mark the screening INCOMPLETE instead of guessing.

## Setup

1. Install Python 3, then install the libraries:
   ```
   pip install -r requirements.txt
   ```
2. Copy `.env.example` to a new file called `.env` and fill in your keys:
   ```
   ANTHROPIC_API_KEY=...
   COMPANIES_HOUSE_API_KEY=...
   OPENSANCTIONS_API_KEY=...
   ```
   - Anthropic: https://console.anthropic.com
   - Companies House: https://developer.company-information.service.gov.uk
   - OpenSanctions: https://www.opensanctions.org/api/

   `.env` is listed in `.gitignore`, so it is never uploaded to GitHub.

## Run it

```
python kyb_agent.py
```

Type a company name when prompted. The agent prints each tool call as it happens, then the final report.

## Tech used

- Python
- Anthropic API (`anthropic`), with tool use
- Companies House public data API
- OpenSanctions matching API
- `requests` and `python-dotenv`
