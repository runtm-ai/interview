# INFRA — From local MVP to production

> ⚠️ The README expects this at `infra/architecture.md`. Move it there before submitting.

The MVP (see `SPEC.md`) runs as a single FastAPI process with SQLite, local disk and an
in-process worker. Each of those was chosen so it can be swapped for a production
component **without changing the API or data model**. This doc covers that path and
how the design holds up under the README's load scenarios.

---

## 1. Target architecture

```
              ┌──────────────┐
 Browser ───▶ │ CDN (static) │  React build
   │          └──────────────┘
   │  HTTPS / WebSocket
   ▼
┌──────────────────┐   presigned PUT/GET   ┌───────────────────────┐
│ API (FastAPI)     │◀────────────────────▶│ Object storage (S3)    │
│ stateless, N pods │                      │ raw files + extracted  │
└──────┬───────────┘                      └───────────▲───────────┘
       │ SQL                  enqueue                  │
       ▼                        │                      │
┌──────────────────┐     ┌──────▼───────┐       ┌──────┴───────────────┐
│ Postgres          │◀───│ Queue (SQS)  │──────▶│ Workers (autoscaled) │
│ + pgvector        │    │ + DLQ        │       │ extract / embed /     │
│ metadata, chunks  │    └──────────────┘       │ agent runs            │
└──────────────────┘                            └──────┬───────────────┘
       ▲                                               │ code exec requests
       │ pub/sub (Redis) for live updates               ▼
       │                                        ┌───────────────────────┐
       └────────────────────────────────────────│ Sandbox pool (gVisor / │
                                                │ Firecracker microVMs)  │
                                                └───────────────────────┘
```

## 2. Component choices

| Concern | MVP | Production | Reasoning |
|---|---|---|---|
| Hosting | `uvicorn` locally | Containers on ECS Fargate or Kubernetes (EKS); API and workers as separate services | Scale the API and workers on different signals (RPS vs queue depth) |
| File storage | Local disk | S3, **presigned direct uploads** from the browser (multipart for large files) | Keeps large uploads off the API; S3 events kick off extraction |
| Database | SQLite | Managed Postgres (RDS/Aurora), read replicas | Relational fits workspaces/membership; one DB to operate |
| Search | FTS5 | Postgres FTS + `pgvector` (hybrid) to start; move to OpenSearch/Turbopuffer when one workspace gets past ~10M chunks | Don't run a second datastore until numbers force it |
| Jobs | Thread polling a `jobs` table | SQS (or Redis + a worker framework) with retries, visibility timeouts, a DLQ, and idempotent handlers keyed by `job_id` | Survives restarts; backpressure; poison-message isolation |
| Live collaboration | 3s polling | WebSocket/SSE gateway + Redis pub/sub on `workspace:{id}` channels | Push "doc ready", "new message" and "run finished" events |
| LLM | Direct Anthropic API calls | Same, plus per-workspace rate limits, prompt caching for shared document context, streaming responses, and usage tracking | Cost and latency control |
| Auth | Header stub | OIDC (Auth0/Cognito/WorkOS), JWT at the API, membership checks unchanged | The authorization layer already exists in the MVP |
| Secrets | `.env` | AWS Secrets Manager / SSM | |
| Observability | Logs | Structured logs, OpenTelemetry traces (API → queue → worker → LLM), queue-depth and job-latency dashboards, alerts on DLQ | |

## 3. Sandboxing agent-generated code

The MVP agent does **not** execute code. When it does (e.g. Python for analyzing an XLSX):

- **Isolation:** each execution runs in a fresh, short-lived sandbox. Use gVisor-backed
  containers or Firecracker microVMs (not plain Docker — a shared kernel is too weak for
  untrusted code). Hosted alternative: a managed code-execution sandbox from the LLM
  provider, or a vendor such as E2B/Modal.
- **Resource limits:** CPU (e.g. 1 vCPU), memory (e.g. 1–2 GB), wall clock (e.g. 60s),
  pids limit, disk quota on a tmpfs scratch dir, output size cap.
- **Network:** no egress by default. If needed, allow only a proxy with an allowlist. No
  access to instance metadata, the DB or internal services.
- **Data access:** mount only the specific workspace files for that run, read-only,
  copied in via short-lived presigned URLs. No credentials in the sandbox.
- **Filesystem:** read-only root image with a pinned set of libs (pandas, openpyxl,
  matplotlib); writable `/tmp` only; outputs collected from `/out` and uploaded to S3 by
  the orchestrator, not by the sandbox.
- **Cleanup:** destroy the sandbox after each run (or at the end of the agent session); a
  reaper kills anything past its TTL; never reuse a sandbox across workspaces.
- **Audit:** log code, stdout/stderr, resource usage and the artifacts produced for each run.

## 4. Load scenarios from the README

| Scenario | What breaks first in the MVP | Production answer |
|---|---|---|
| **100k users** | Single process, SQLite write lock | Stateless API pods behind a load balancer, Postgres with pooling (PgBouncer), cache hot reads (membership, doc lists), per-user/workspace rate limits |
| **5 GB files** | Upload through the API into memory/disk; extraction in one pass | Browser → S3 multipart upload with presigned URLs; resumable; extraction streams page by page; per-page sub-jobs fan out; partial results become searchable as they land; size/page caps per plan |
| **Concurrent uploads** | One worker thread; SQLite contention | Queue + autoscaled workers (on queue depth); idempotent jobs; per-workspace concurrency limits so one tenant can't starve others; content-hash dedupe |
| **Live collaboration** | Polling | WebSocket/SSE + Redis pub/sub; optimistic UI; per-chat ordering by server timestamp/sequence; presence later |
| **1M documents in one workspace** | FTS over all chunks, full doc lists, "chat with all docs" | Pagination everywhere; search index partitioned by workspace (and sharded beyond that); hybrid retrieval with reranking instead of stuffing context; agent narrows with metadata filters first; async bulk ops |

## 5. Rollout steps (ordered)
1. Postgres + S3 behind the existing `Storage`/DB interfaces; Alembic migrations.
2. Move jobs to SQS with workers as a separate deployment.
3. Real auth (OIDC) replacing the header stub.
4. SSE/WebSocket for live updates.
5. Embeddings + hybrid search.
6. Code-execution sandbox for the agent.
7. Observability, cost dashboards, per-tenant quotas.
