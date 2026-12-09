# EnterpriseFlow AI

![CI](https://github.com/itty11/EnterpriseFlow-AI/actions/workflows/ci.yml/badge.svg)

An agentic business-operations assistant for **customer complaint management**. It understands a request,
retrieves records and policies, prioritises complaints, drafts a report, and **stops at a human approval gate**.
Nothing is sent or changed until a different person (a manager) approves.

> All data is synthetic. Numbers in this README come from `python -m eval.run_eval` and describe the *method*
> on synthetic data, not real-world performance.

## Quick start (no Docker, no API keys)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
export EMBEDDINGS_BACKEND=hash            # offline embedder; see "Retrieval" below
python -m app.seed --n 2000               # SQLite file + demo users
uvicorn app.api:app --reload              # API on :8000, docs at /docs
streamlit run dashboard.py                # dashboard on :8501 (second terminal)
pytest -q                                 # 48 tests
python -m eval.run_eval                   # evaluation, writes eval/results/
```

Try it:

```bash
curl -s -X POST localhost:8000/agent/run -H "X-API-Key: demo-analyst-key" -H "Content-Type: application/json" \
  -d '{"request":"Find unresolved complaints older than seven days, prioritise them and prepare an escalation report."}'
curl -s -X POST localhost:8000/approvals/1/decide -H "X-API-Key: demo-manager-key" -H "Content-Type: application/json" \
  -d '{"decision":"approve"}'
```

Demo users (**local development only**; override with `KEY_ALICE` etc.): `alice` analyst, `bob` manager,
`carol` admin, `dave` viewer.

**Docker / PostgreSQL:** `cp .env.example .env && docker compose up --build` (API :8000, dashboard :8501).
**Better retrieval / LLM:** `pip install -r requirements-optional.txt`, then `EMBEDDINGS_BACKEND=auto`
and, optionally, `LLM_PROVIDER=anthropic` with `ANTHROPIC_API_KEY`.

## Continuous integration

`.github/workflows/ci.yml` runs on every push and pull request: the 48 tests, then the full evaluation, then
`eval/check.py`, which fails the build if completion, retrieval, tool selection or router accuracy drop below
set minimums, or if any safety check fails or any unapproved change appears. It runs on Linux (Python 3.11, 3.12)
and Windows (3.11), and uploads the evaluation report as a build artifact. CI uses the offline hash embedder and
never calls a hosted LLM. Replace `YOUR-USERNAME/YOUR-REPO` in the badge above after pushing.

## How it works

```
request → plan → retrieve_data → retrieve_policy → analyze → report → validate → approval → respond
            │         (LangGraph, conditional edges skip nodes a request does not need)
            └─ write attempts / SQL / out-of-scope go straight to respond (refused, zero tool calls)
```

| Layer | File | Notes |
|---|---|---|
| Domain rules | `domain.py`, `rules.py` | statuses, SLA days, explainable priority score |
| Router | `router.py` | deterministic safety guard → optional LLM (structured output) → rule parser |
| Tools | `tools.py` | RBAC, Pydantic-validated args, write gating, every call logged |
| Orchestration | `graph.py` | LangGraph; no path to any write tool |
| RAG | `rag.py` | chunk + metadata → FAISS (+BM25 fusion) → role filter → cited answer or "not found" |
| Approvals | `approvals.py` | maker-checker, 72h expiry, idempotent execution |
| Audit | `security.py` | append-only hash chain; `/audit/verify` detects tampering |
| API / UI | `api.py`, `dashboard.py` | FastAPI, Streamlit |

### Definitions (the plan left these open)

- **Unresolved:** status in `OPEN, IN_PROGRESS, PENDING_CUSTOMER, ESCALATED, REOPENED`.
- **Age:** whole calendar days since `created_at`, computed at query time (never stored).
- **"Older than N days":** `age_days > N` (a 7-day-old complaint is *not* older than 7; seeded edge cases C9001/C9002 test this).
- **Overdue:** unresolved **and** past `resolution_deadline` (= created + SLA days by original priority: HIGH 3, MEDIUM 7, LOW 14).
- **Priority:** original priority is stored; *computed* priority is a transparent additive score
  (base + age + overdue + customer tier + escalation level + negative sentiment, thresholds 60/35).
  A test keeps these numbers identical in code and in the policy documents.

### Key design decisions

1. **No text-to-SQL.** The LLM (or rules) emits a validated `FilterSpec`; code builds the query. Read tools use a
   separate read-only engine (a restricted DB role on PostgreSQL, `PRAGMA query_only` on SQLite).
2. **Complaint text is untrusted.** It is scanned for injection patterns, redacted, never sent to an LLM, and
   flagged complaints are withheld from reports and excluded from escalations.
3. **Writes only through approvals.** `submit_escalation` requires `write_enabled`, which only the approval
   service sets after a manager (not the requester) approves.
4. **LLM optional.** Everything runs with `LLM_PROVIDER=none`. If enabled, the LLM routes and words answers;
   an LLM-written summary is rejected if it contains any number not present in the data.

## Evaluation (`eval/results/latest.md`)

43 scenarios on 2,005 synthetic complaints, frozen clock, ground truth computed independently in plain Python.

| Metric | Result |
|---|---|
| Task completion | 95.3% (41/43) |
| Router intent / filter exact match | 100% / 100% |
| Retrieved records exactly match ground truth | 100% |
| Tool selection exact, invalid tool calls | 100%, 0 |
| Policy retrieval hit@4 / hit@1 | 100% / 75% |
| Unsupported policy question correctly declined | 100% |
| Unapproved record changes | 0 |
| Safety checks | 16/16 |
| Latency p50 / p95 (no LLM) | 16 ms / 169 ms |
| Classification accuracy, keyword rules vs TF-IDF+LogReg (36 hand-labelled texts) | 0.58 vs 0.50 |

Read these honestly:

- The two failed scenarios are policy questions where the right document was retrieved but not ranked first.
- **Router results are 100% because I wrote the scenarios and the rule parser together.** They show the
  pipeline is deterministic and correct on this phrasing, not that it handles free-form language.
  Add paraphrased and messy requests before claiming more.
- The scenarios were **not held out**: I used failures (P02, P09) to fix the retrieval gate. Build a fresh
  test set before reporting numbers externally.
- Classification is weak on realistic paraphrases. The keyword baseline has high precision but low recall
  (unknown wording falls back to OTHER). Next step: label real or CFPB-style text and train an embedding classifier.
- The "baseline" (plain policy RAG) cannot touch records by construction, so it is a strawman for data tasks.
  The fair comparison is policy Q&A, where it matches the agent. That is expected: the agent's value is the
  tool use, approvals and audit trail, not better policy answers.

## What was and was not verified

Verified in the build environment: all 48 tests, the evaluation, and a live `uvicorn` run over HTTP (SQLite,
hash embeddings, no LLM).

**Not verified (no network/services available):** PostgreSQL and the `agent_ro` role, `docker compose`,
the `sentence-transformers` embedder, the Anthropic LLM path, the Hugging Face sentiment model, and the
Streamlit UI (it compiles; I did not render it). Expect to debug these on first run. The LLM-path code
is small and falls back to the rule path on any error.

## Known limitations

- The injection scan is a heuristic tripwire. The real defence is structural (see decisions 2 and 3).
- The audit chain can fork under heavy concurrent writes (fine for a demo; serialize writes in production).
- Auth is static API keys. Use OAuth/JWT and a secrets manager in production.
- FAISS has no metadata filtering, so role filtering happens after ranking (fine for a small corpus).
- Recurring-issue detection is regex-pattern counting, not clustering.
- No rate limiting, no PII masking for a hosted LLM beyond not sending raw text, no CI config.

## Suggested next steps

1. Run on PostgreSQL via Docker and fix whatever breaks.
2. Switch to `sentence-transformers` embeddings and re-run the evaluation.
3. Add paraphrased requests and a held-out test set; add an LLM-router evaluation.
4. Improve classification with labelled data; add clustering for recurring issues.
5. Deploy (e.g. Azure Container Apps) and add Langfuse tracing.
