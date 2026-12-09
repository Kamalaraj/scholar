# Scholar

**Research briefs, written by a team of agents you direct.**

You write a question. A planner agent drafts a research plan, and you edit and approve it. Parallel research agents search and read the web, and a writer agent produces a cited report. Every step streams live to the page. Nothing expensive runs until you approve the plan.

![The finished report, with numbered citations and the sources panel](docs/phase-reports/phase-8/report-1280-light.png)

<!-- Demo GIF: record one brief end to end on the production URL and add it here. -->

| Plan board | Phone (375 px) |
| --- | --- |
| ![Editable plan cards before research starts](docs/phase-reports/phase-8/plan-1280-light.png) | ![The report on a phone in dark mode](docs/phase-reports/phase-8/report-375-dark.png) |

## What it does

- **Brief → Plan → Research → Writing → Report**, shown as named stages in a progress rail.
- **Human in the loop:** the plan is a board of editable cards. You can edit, add, delete, reorder (drag or `Alt+↑/↓`), or ask for a new plan with feedback.
- **Research floor:** one lane per question, and source cards land in it as agents find them.
- **Cited report:** every `[n]` is a button that opens its source. Citations with no matching source are removed before you see them. You can export the report as Markdown or PDF.
- **Survives reloads and restarts:** events are stored with a sequence number and replayed, so reloading mid-run loses nothing. On restart, runs that were in progress resume from the LangGraph checkpoint or fail with a clear reason.
- **Library, cancel, retry, daily limit,** light and dark themes, works at 375 px, WCAG 2.2 AA.

## Architecture

```mermaid
flowchart LR
  B[Browser] -->|Clerk session| V[Next.js on Vercel]
  B -->|"REST + SSE, Authorization: Bearer"| API[FastAPI on Render]
  API -->|verify JWT via JWKS| C[Clerk]
  API --> G[LangGraph pipeline]
  G -->|llama-3.3-70b / llama-3.1-8b| Q[Groq]
  G -->|search| T[Tavily]
  G -->|"fetch pages (SSRF-guarded)"| W[Web]
  API --> DB[(Neon Postgres 17 + pgvector)]
  G -->|AsyncPostgresSaver checkpoints| DB
```

### Agent graph

Generated from the compiled graph with `draw_mermaid()`:

```mermaid
graph TD;
  __start__([start]) --> planner
  planner --> human_review
  human_review -. replan .-> planner
  human_review -. "approve: one Send per question" .-> searcher
  subgraph research [research, one branch per question, max 3 in parallel]
    searcher --> reader
  end
  reader --> writer
  writer --> finalize
  finalize --> __end__([end])
```

- `human_review` calls `interrupt()`. The run waits in `awaiting_approval` until `POST /runs/{id}/plan` resumes it with the edited items (`Command(resume=...)`).
- Research branches fan out with `Send`, and findings merge through `operator.add` reducers.
- Web page text reaches the reader inside delimiters as untrusted data. Agents have no tools that change data or send messages.

## Stack

| Layer | Choice |
| --- | --- |
| Frontend | Next.js (App Router), TypeScript strict, Tailwind v4, shadcn/ui, TanStack Query, dnd-kit, react-markdown |
| Auth | Clerk; FastAPI verifies the session JWT (RS256, `iss`, `azp`, `exp`) against Clerk's JWKS with PyJWT |
| Backend | FastAPI, Python 3.12, uv, Pydantic v2, SQLAlchemy 2 async + Alembic, sse-starlette |
| Agents | LangGraph + LangChain, Groq, Tavily, httpx + trafilatura |
| Data | Postgres 17 + pgvector, LangGraph `AsyncPostgresSaver` |
| Quality | pytest, Vitest, Playwright + axe, ruff, mypy strict, ESLint, GitHub Actions |
| Hosting | Vercel, Render, Neon, optional Langfuse tracing |

## Run it locally

Prerequisites: Docker, [uv](https://docs.astral.sh/uv/), Node 20+, a Clerk development instance. Groq and Tavily keys are only needed for real runs.

```bash
cp .env.example .env     # fill in the Clerk keys; set LLM_PROVIDER=fake and SEARCH_PROVIDER=fake to run free
make install
make db-up               # Postgres 17 + pgvector on :5434
make migrate
make dev                 # backend :8000, frontend :3000
```

Or run everything in containers: `make docker-up`.

In fake mode the agents use scripted models and fixture pages. You get the full journey with no paid API calls.

| Command | What it runs |
| --- | --- |
| `make lint` | ruff, ruff format, mypy strict, ESLint, `tsc` |
| `make test` | pytest and Vitest |
| `make e2e` | Playwright suite, including axe accessibility checks (stack running) |
| `make types` | Regenerates `frontend/lib/api-types.ts` from the OpenAPI spec |
| `cd backend && uv run python scripts/run_research.py "question"` | One run from the terminal |

More detail: [backend/README.md](backend/README.md), [frontend/README.md](frontend/README.md). Deployment: [docs/DEPLOY.md](docs/DEPLOY.md).

## Design decisions

- **A research desk, not a chat.** The output is a document, so the UI is built around a brief, a plan, lanes and a report. There are no message bubbles or pinned input. See [docs/DESIGN_PLAN.md](docs/DESIGN_PLAN.md).
- **Approve before spending.** Planning is cheap, and search plus reading is not, so the graph stops at an `interrupt()` until you approve.
- **Events are the source of truth for the UI.** Each event gets a per-run `seq` and is written to Postgres before it is published. The SSE endpoint replays after `after_seq`, then follows live, so reconnects have no gaps and no duplicates. Writer tokens are batched every ~100 ms.
- **One status machine.** Every run status change goes through a single transition function with tests for each allowed and forbidden move.
- **Fake mode everywhere.** `LLM_PROVIDER=fake` and `SEARCH_PROVIDER=fake` make tests, CI and the browser checks run at every phase gate deterministic and free.
- **Security from the start.** The fetch tool blocks private, loopback and metadata IPs and rechecks after every redirect. Other users' runs return 404. The token is sent in the header and never in a URL, even for SSE. There's a strict CSP, and Markdown is rendered without raw HTML.
- **Cost limits.** Each run has a token budget and a 10-minute timeout, there are at most 3 parallel branches, Groq calls retry with backoff, and each user gets a daily run limit.

## Measured numbers

| Run | Time | Tokens |
| --- | --- | --- |
| Quick (3 questions), Groq + Tavily | 22.9 s | 11,806 |
| Deep (6 questions) | not measured yet | not measured yet |

Quality at the last audit: 196 pytest tests (85% coverage on `app/`), 58 Vitest tests, 36 Playwright specs, zero axe violations, no Critical or High audit findings ([docs/audits](docs/audits)).

## How it was built

Ten phases, each closed by a gate: automated checks, scripted browser checks run through Playwright MCP, and a security and quality mini-audit. See [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) and the [phase reports](docs/phase-reports).
