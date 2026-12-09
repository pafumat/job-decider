# Job Decider

**An evidence-based assistant for deciding which jobs to apply for and tailoring a résumé without inventing experience.**

Paste a job description and upload a résumé. Job Decider compares requirements with your evidence, explains its recommendation, and can produce a tailored Word copy for you to review. It never submits an application.

> **Start here:** [Walk through a fictional case](docs/walkthrough.md) · [Read the architecture and trade-offs](docs/architecture.md) · [Run the app](#run-locally)

## What this project demonstrates

| Capability | Implementation |
| --- | --- |
| LLM orchestration | Claude Code or local Ollama, structured responses, fallback handling, and separate model checks on the Claude tailoring path ([`decider.py`](decider.py), [`tailor.py`](tailor.py)) |
| Explainable analytics | Requirement-level matching with extra weight for must-haves; configurable scoring factors and explicit rejection rules ([`jobs.py`](jobs.py), [`config.toml`](config.toml)) |
| Document engineering | PDF and DOCX text extraction, Word XML edits on a copy, evidence checks and font-metric estimates to avoid adding lines ([`profiles.py`](profiles.py), [`tailor.py`](tailor.py)) |
| Product workflow | Browser UI, editable preference signals, application status, follow-up prompts and CSV export ([`index.html`](index.html), [`app.py`](app.py)) |
| Quality and evaluation | Offline regression tests, fictional postings and expected labels. Tests cover ranking rules, rejected edits, file handling and HTTP flows ([`tests/`](tests/), [`samples/`](samples/)) |

## How it works

1. **Extract:** The model reads the posting and résumé text and classifies each requirement as met, partial or unmet.
2. **Rank:** Python combines those judgments with factors such as recency, seniority and competition. The result shows the factors rather than presenting a score as a probability of getting hired.
3. **Tailor:** The app proposes edits to a Word copy. Deterministic checks screen for unsupported claims, invented numbers and changes to locked fields. The Claude path adds a separate verification request to the same model; the local path relies on heuristics. You review the result before using it.
4. **Track:** Update the application status and record feedback. Repeated signals can update editable profile preferences; this is not model retraining.

## Run locally

Use Python 3.11+. For the full model-backed workflow, have Claude Code installed and signed in, or install Ollama and set `backend = "ollama"` and `model` to a model you have downloaded in `config.toml`. **The default Claude backend sends extracted résumé text to Claude during signup. Use a fictional résumé for the demo or switch to local Ollama before uploading.** Configure `[router]` separately if you want the optional prompt-model picker. Font discovery uses macOS paths; on other operating systems layout checks may be limited. Inspect the final Word document before sending it.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python app.py
```

Open `http://127.0.0.1:8765`. Create a profile with the [fictional demo résumé](samples/demo-resume.txt), then paste a fictional posting from `samples/jobs/`. For document editing, upload a fictional Word résumé instead; PDF is sufficient for grading, not editing.

**No model or account needed for tests:**

```bash
python -m unittest discover -s tests -q
```

The tests exercise model-dependent paths with controlled responses. The labeled samples are small, hand-authored examples, not a benchmark or evidence of real-world accuracy.

## Privacy and limitations

- Private profiles, résumés and outputs live under `data/` and are excluded from this repository. The portfolio build listens only on loopback and is **not** designed to be deployed as a public multi-user service.
- Removing a profile from the UI moves its files to `data/deleted/`. That does not erase them or existing backups under `data/backups/`.
- With the Claude backend, relevant job, profile and résumé text goes to the configured provider. To keep inference on your machine, configure Ollama with a locally available model.
- Checks reduce the chance of unsupported wording; they don’t guarantee factual correctness or exact rendering in every Word environment. The app is decision support, not an automated hiring or application system.
