# 0008. Hosting the live system on free tiers

## Context

The live system needs four things: a public portal, an API that reads Postgres, a Postgres database, and something that runs the daily job. It has one maintainer and no budget, so every part has to cost nothing at this size and need no server I patch. The figures below are from each provider's pricing page as read on 2026-12-02; they change, so check them before relying on them.

## Decision

The live system runs on these services, set up from [docs/runbook.md](../runbook.md); this design has been in operation since 2026-12-02. Nothing in this repository deploys the API or the portal.

| Part | Service | Free allowance that matters here |
|---|---|---|
| Portal | [Vercel Hobby](https://vercel.com/docs/plans/hobby) | 1,000,000 function invocations and 100 GB transfer a month; personal, non-commercial use only |
| API | [Google Cloud Run](https://cloud.google.com/run/pricing), project `knot-shore`, `us-central1`, min 0 and max 1 instances | 2 million requests, 180,000 vCPU-seconds and 360,000 GiB-seconds a month |
| Database | [Neon](https://neon.com/docs/introduction/free-tier) Postgres 16 | 1 GB storage and 100 CU-hours a month per project; restore up to 6 hours back |
| Daily job | GitHub Actions in this repository | [free on standard runners for public repositories](https://docs.github.com/en/actions/reference/usage-limits-billing-and-administration) |

The API's own repository holds the workflow that deploys it to Cloud Run; it authenticates with workload identity federation, so no service account key exists to leak. The job and the API reach Neon with separate secrets: the job with the direct URL (`DATABASE_URL_DIRECT`), the API with the pooled URL of a read-only role (`DATABASE_URL`).

GitHub Pages was the other free option for the portal. It serves only static files: it cannot run the route the job calls to revalidate cached pages, cannot hold the secret that protects that route, and would need a full rebuild and deploy every day for the data to change.

## Consequences

- The running cost is zero at this size. The grocery and run tables hold about 10 kB per business date, so 1 GB is not the limit.
- Cloud Run at min 0 and Neon both scale to zero (Neon after 5 idle minutes), so the first request after a quiet spell is slow. The job wakes the API after each load, and the portal serves cached pages, so visitors rarely wait on a cold start.
- Max 1 Cloud Run instance caps both throughput and spend.
- Hobby's terms rule out commercial use, which suits a portfolio project and nothing more.
- GitHub pauses a scheduled workflow after 60 days without repository activity; the runbook covers turning it back on.
- Four providers means four consoles and four sets of settings. The runbook names each setting.
