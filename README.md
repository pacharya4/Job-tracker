# Job Application Tracker

A personal, email-driven job application tracker that reads your Gmail (read-only) and uses Gemini AI to automatically classify and track your job applications.

## Features

- **Read-only Gmail ingestion**: OAuth 2.0 with `gmail.readonly` scope — never modifies your emails
- **Two-stage pipeline**: Cheap local pre-filter + LLM extraction (cost-controlled)
- **Smart matching**: Links follow-up emails to existing applications via thread, job ID, or company+role
- **Review queue**: Low-confidence extractions flagged for manual review
- **Manual overrides**: Edit any field, with lock protection against future sync overwrites
- **Full audit trail**: Every email event and manual edit is logged

## Quick Start

### 1. Setup
```bash
cd job-tracker
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env with your GEMINI_API_KEY and MY_EMAIL
python setup_db.py
```

### 2. Run Tests (offline, no API key needed for pre-filter tests)
```bash
pytest tests/ -v
```

### 3. Run Pipeline Against Sample Data
```bash
python scripts/run_sync.py --sample
```

### 4. Start Dashboard
```bash
python scripts/run_ui.py
# Open http://localhost:5050
```

### 5. Connect Gmail (Phase 3)
```bash
# See docs/gmail_oauth_setup.md for step-by-step instructions
python scripts/run_sync.py --backfill
```

### 6. Schedule Automatic Sync (Phase 4)
```bash
# Install and load launchd plist for 15-minute sync
./scheduling/install_schedule.sh

# Uninstall / stop scheduled sync
./scheduling/uninstall_schedule.sh
```

## Project Structure

```
job-tracker/
├── config.py              # Settings from .env
├── schema.sql             # SQLite DDL
├── setup_db.py            # DB initialization
├── ingestion/             # Gmail API client + sync
├── prefilter/             # Local rules + PII redaction
├── extractor/             # Gemini LLM extraction
├── matcher/               # Entity matching engine
├── storage/               # Database operations
├── ui/                    # Flask + htmx dashboard
├── prompts/               # LLM prompt templates
├── tests/                 # Test suite + sample emails
├── scripts/               # CLI entry points
└── scheduling/            # launchd plist
```

## Privacy & Security

- **Read-only**: The app NEVER sends, deletes, or modifies emails
- **Secrets**: All credentials stored in `.env` (gitignored)
- **PII redaction**: Phone numbers and addresses stripped before LLM calls
- **Prompt injection defense**: Email content wrapped in explicit delimiters
- **Data stays local**: SQLite database on your machine; only redacted email text goes to Gemini API
