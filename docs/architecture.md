# Architecture and design decisions

```mermaid
flowchart LR
  UI[Browser UI] --> API[Local Python API]
  API --> P[Profile and résumé ingestion]
  API --> J[Requirement analysis and scoring]
  API --> T[Evidence-checked DOCX editing]
  P --> S[(Local profile and job files)]
  J --> S
  T --> S
  P --> M[Model adapter]
  J --> M
  T --> M
  M --> C[Claude Code]
  M --> CAPI[Claude API]
  M --> OAPI[OpenAI API]
  M --> O[Local Ollama]
```

| Decision | Why | Trade-off |
| --- | --- | --- |
| Separate semantic matching from scoring | Models handle paraphrases and cross-language evidence; Python owns scoring and rejection rules | Ranking still depends on the quality of the extracted facts |
| Treat a résumé change as a proposal | Keep evidence checks and a human review step before use | Can reject useful edits; second model checks add time and are not independent ground truth |
| Modify Word XML on a copy | Preserve structure and existing styles without rebuilding the document | Font-metric checks estimate layout, not Word's final pagination |
| Store profiles locally | No database service to administer for a personal workstation | No public deployment or hardened multi-tenant access model |

## Code map

- `app.py` / `index.html`: HTTP request handling and interactive UI.
- `profiles.py`: résumé ingestion, profiles, and preference signals.
- `jobs.py`: requirement normalization, score factors, application tracking and CSV output.
- `decider.py` / `route.py`: model adapters and optional model-tier recommendations.
- `tailor.py`: evidence, protected fields, DOCX editing and line-length checks.

## What is and is not measured

The automated suite checks specific behaviors with controlled model responses and synthetic inputs. The repository also includes labeled fictional job and model-routing examples. It does not claim general LLM accuracy, hiring outcomes, real-world latency, or an independently verified security posture.
