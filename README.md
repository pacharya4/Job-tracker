Email-Driven Job Application Tracker (V2)

An automated, multi-tenant job application tracker that syncs with Gmail in real time to filter, extract, and organize application updates—without manual spreadsheets.

Highlights

Real-Time Sync: Event-driven Gmail ingestion via users.watch + Google Cloud Pub/Sub (no polling).

3-Tier Email Filtering: Metadata filtering, deterministic ATS parsers, and a local ML classifier drop ~85–90% of inbox noise before calling an LLM.

Cost & Privacy First: Strips reply chains/HTML to cut token usage, redacts PII before LLM calls, and uses gmail.readonly scope.

Human-in-the-Loop: Low-confidence matches go to a Review Queue, and manual edits are protected by manual_lock.

Tech Stack

Backend: FastAPI, Python 3.11+, Redis + ARQ

Database: PostgreSQL 16 (SQLAlchemy + Alembic)

AI / NLP: Gemini Flash-Lite (google-genai), Pydantic v2, Presidio

Frontend: React / Next.js + Tailwind CSS

Infra: Docker, Google Cloud Pub/Sub
