# Stellarr Audit — September 2026

Scope: both backends (`backend/`, `backend-lambda/`), the frontend, Terraform, deploy scripts, Docker/Caddy, GitHub workflows and `scripts/`.

Every "fixed" item below was reproduced before the fix and re-checked after it. The harness used a moto DynamoDB server, a stub TMDB server and FastAPI's TestClient. It ran 30 Lambda checks and 9 Docker-backend checks against both the old and the new dependency pins. Terraform was checked with `terraform validate` (1.16.4) and the frontend with `npm run build`.

## Fixed on this branch

### High

| # | Finding | Where |
|---|---------|-------|
| 1 | **Login rate limiting never worked.** `record_failed_attempt` writes `ttl = :ttl`, but `TTL` is a DynamoDB reserved word [AWS, *DynamoDB reserved words*]. Every call failed with a ValidationException that was caught and ignored, so no failure was ever counted and `/api/auth/verify` accepted unlimited guesses. The live deployment has no WAF, so this limiter is the only brute-force protection. The fix uses an `#ttl` placeholder; `update_item` now accepts `expression_attribute_names`. | `backend-lambda/database.py`, `dynamodb_lite.py` |
| 2 | **The rate-limit IP was client-controlled.** The code used the first `X-Forwarded-For` entry. Lambda Function URLs truncate that header to its leftmost value, which the client controls [Speedrun, *Obtaining caller IP address with Lambda FURLs*, 2026]. A CloudFront Function now sets `X-Viewer-Ip` from `event.viewer.ip`, and the API prefers that header. | `terraform/frontend.tf`, `backend-lambda/main.py` |
| 3 | **The public Function URL bypassed CloudFront.** `authorization_type = "NONE"`, and nothing checked where requests came from. A direct caller could set `X-Viewer-Ip` to anything and defeat #2 (and would skip WAF, if it is ever enabled). CloudFront now sends a random `X-Origin-Verify` header to the Lambda origin, and middleware returns 403 without it. Enforcement starts only when `ORIGIN_VERIFY_SECRET` is set, so `terraform apply` and the code deploy can run in either order. | `terraform/lambda.tf`, `frontend.tf`, `main.py` |
| 4 | **Push endpoints trusted an unsigned token.** `get_user_from_token` decoded the name without checking the signature. `Bearer 1.<base64 name>.x` could subscribe, unsubscribe or probe any user without the password. The stored `endpoint` was any URL, which the Lambda later POSTs to (SSRF). Push routes now require a verified token. Endpoints must be `https://` hostnames (no IP literals, no localhost), and stored endpoints are re-checked before each send. | `backend-lambda/main.py` |
| 5 | **The TMDB API key leaked in error responses.** httpx errors include the full request URL, `?api_key=…` included. Both backends returned `str(e)` as the 500 detail, so requesting an unknown `tmdb_id` returned the key. Errors are now logged without the query string; the client gets 404 or 502. | `backend/main.py`, `backend-lambda/main.py` |
| 6 | **Docker ran with secrets published in this repo.** The compose files fell back to `change-me-in-production` / `changeme`, so anyone could log in or forge tokens. Both values are now required, and placeholder values are rejected at startup. | `docker-compose*.yml`, `backend/config.py` |

### Medium

| # | Finding | Where |
|---|---------|-------|
| 7 | The episode webhook's TVDB reverse lookup always crashed. `asyncio.get_event_loop()` raises `RuntimeError` in FastAPI's worker thread, so Plex got a 500. It now uses `asyncio.run`. | `backend-lambda/main.py` |
| 8 | `find_by_tvdb_id` always returned `None`. It passed `filter_expression=` to a `query()` that had no such parameter, and the `TypeError` was swallowed. As a result, TVDB-based request matching (webhook steps 2 and 4) never worked on Lambda. | `backend-lambda/dynamodb_lite.py` |
| 9 | DynamoDB `Query` wasn't paginated. Reads stop at 1 MB per page, so a 12,000-item library came back as 7,891 IDs, and `clear=true` left stale rows behind. | `dynamodb_lite.py` |
| 10 | The Plex GUID cache was keyed on `hash(plex_guid)`. Python salts `str` hashes per process [Python docs, `object.__hash__` / `PYTHONHASHSEED`], so every cold start computed different keys and the cache never hit. It now uses a SHA-256 derived key. | `backend-lambda/database.py` |
| 11 | `media_type` wasn't validated. Any logged-in user could write or delete rows in other partitions of the single table, such as `PUSH#<name>`, `LIBRARY#movie` and `RATELIMIT#<ip>`. It is now restricted to `movie`/`tv` in both backends. | both `main.py` |
| 12 | `requested_by` came from the request body, so any user could redirect someone else's fulfillment notification. It now comes from the signed token. | `backend-lambda/main.py` |
| 13 | An empty `APP_SECRET_KEY` or `PRESHARED_PASSWORD` in Lambda meant an empty HMAC key, so anyone could forge tokens. Auth now fails closed with 503. | `backend-lambda/main.py` |
| 14 | `terraform apply` would put the placeholder code and layer back on both Lambdas: `deploy.sh` updates them outside Terraform, and nothing told Terraform to ignore that. Added `ignore_changes`. | `terraform/lambda.tf` |
| 15 | Vulnerable dependencies. python-multipart had 11 advisories and Starlette 7 (via FastAPI 0.109); python-dotenv also had one. `/webhook/plex` parses its multipart form before the token check, so those parsers were reachable without auth. Pins are bumped and `pip-audit` is now clean. | `requirements*.txt` |
| 16 | The Lambda layer build ignored pip failures: a trailing `\|\| true` applied to the whole `&&` chain, so a failed install shipped an empty layer. | `backend-lambda/deploy.sh` |
| 17 | Frontend: `refreshLibraryStatus` was undefined in `+page.svelte`. A failed request threw a ReferenceError, left the item stuck as "Requested" (persisted to localStorage) and showed no error. | `frontend/src/routes/+page.svelte` |
| 18 | Frontend: the service worker was only registered when the page loaded already logged in. After an in-session login, `serviceWorker.ready` never resolved and the push bell stayed disabled until a reload. | `+layout.svelte` |
| 19 | Frontend: if the library-status call failed at login (e.g. a cold-start timeout), trending was never loaded and the home screen stayed empty. | `+page.svelte` |

### Low

- `get_all_requests()` scanned the whole table (library, cache and push rows included) on every `/api/library-status` call, and `find_by_plex_guid` did the same on every webhook. Both now query only the `movie`/`tv` partitions.
- `/sync/library` issued one conditional update per library item. It now intersects the batch with the pending requests first, and skips malformed items instead of failing the whole batch.
- The Docker `add_request` returned success for duplicates (`INSERT OR IGNORE`). It now checks `rowcount`.
- The Docker healthcheck used `curl`, which `python:3.12-slim` doesn't include, so the container always reported unhealthy.
- WAF logs would record the query string, which carries feed, webhook and sync tokens. It is now redacted. This only takes effect if `enable_waf` is turned on.
- The VAPID subject was `mailto:admin@example.com`. It now uses `BASE_URL`.
- `compare_digest` on non-ASCII `str` input raised `TypeError` (a 500). Comparisons now use bytes.

## Open findings

These need a decision or live-environment testing, so they weren't changed.

### High

**A. The Docker deployment can't serve the current frontend.** The Docker backend is missing:

- `/api/auth/params`
- the challenge-response `/api/auth/verify`: it still expects `{password}`, so login fails
- every `/api/push/*` route
- a trending source: nginx answers `/trending-*.json` with `index.html`

On top of that, Caddy doesn't route `/webhook/*` or `/sync/*`, and the compose files don't pass `PLEX_WEBHOOK_TOKEN`. The choice is to port the Lambda auth, push and trending code to `backend/`, or to mark Docker unsupported.

### Medium

- **B. Secrets in local Terraform state.** The S3 backend block is commented out, so `terraform.tfstate` on the deployer's disk holds the password, the TMDB key, `APP_SECRET_KEY` and the VAPID private key. `terraform_data.vapid_keys` isn't marked sensitive, so the first plan prints the private key, and `deploy.sh` runs `apply -auto-approve`.
- **C. The SPA fallback hides API errors.** `custom_error_response` turns every 403/404 into a 200 serving `index.html`: API 404s, `/list/*`, and WAF blocks included. Sonarr, Radarr, `plex-sync` and the frontend then receive HTML. The fix is a CloudFront Function that does the rewrite on the default behavior only.
- **D. Push subscriptions are keyed by the self-chosen display name.** One device per name, and anyone logging in as "Alice" can overwrite or remove Alice's subscription. Disabling push and logging out never call `pushSubscription.unsubscribe()`, so the browser keeps receiving pushes, and after a reload the bell shows a state the server doesn't have. Suggest keying rows by endpoint.
- **E. No request-volume limit in front of the API.** There is no WAF, and the API Lambda has no reserved concurrency. The fixed limiter blocks an IP after 5 failures, but only per IP, and each blocked request still costs a Lambda invocation and a DynamoDB read. Options: set `reserved_concurrent_executions`, which requires spare account concurrency (new accounts often have none), or enable the WAF rate rule (about $8/month).
- **F. Frontend library-status race.** A late `/api/library-status` response can overwrite an optimistic request. The 24-hour cache check returns the cached value on both branches, and status only refreshes at login or cold start.
- **G. No security headers** (CSP, HSTS, `frame-ancestors`) on CloudFront or Caddy. The bearer token lives in localStorage for 30 days and can't be revoked short of rotating `APP_SECRET_KEY`. There is no XSS sink today; this is defence in depth.

### Low

- **H. Repo hygiene.** `website/terraform/backend-setup/terraform.tfstate` is committed: AWS account ID and ARNs, no credentials. `.gitignore` only covers top-level Terraform paths, and `scripts/.envrc` is tracked with an empty `PLEX_TOKEN=`.
- **I. Tokens in logs.** Caddy logs full URIs including `?token=`, and `plex-sync.py` prints `requests` exceptions that include the tokenized URL.
- **J. IAM.** Both Lambdas share one role, so the API can overwrite the trending JSON and the cache warmer can read every secret and write to DynamoDB.
- **K. Backups.** DynamoDB has no point-in-time recovery or deletion protection.
- **L. GitHub Actions.** Actions are pinned by tag, not SHA. `deploy-docs.yml` runs `npm ci` in the same job that holds `id-token: write`.
- **M. Deploy scripts.**
  - `deploy.sh` hard-codes `us-east-1` even though `aws_region` is a variable.
  - The WAF log group is created in the default provider's region, but CLOUDFRONT-scope logging needs us-east-1. This is latent while WAF is off.
  - It runs `init -upgrade` while `.terraform.lock.hcl` is gitignored.
- **N. Frontend dependencies.** `npm audit` reports 14 advisories (6 high) in kit, devalue, rollup, vite/esbuild and svelte. They concern SSR, the dev server or build tooling, which the static SPA doesn't run in production. `npm update` (kit ≥ 2.70.2) needs no major bump; Svelte 5 and Vite 6+ are a separate upgrade.
- **O. Frontend correctness.**
  - Search and trending only ever fetch page 1 (20 items).
  - Stale search responses can overwrite newer ones.
  - Removing the last item on the last page leaves an empty page.
  - `formatDate` is hard-coded to `en-US`.
  - `user-scalable=no` blocks zoom.
- **P. Auth design notes.**
  - The origin is used as the PBKDF2 salt but not checked on the server.
  - A captured hash can be replayed within the 5-minute window.
  - Clients whose clock is off by more than 5 minutes can't log in.
- **Q. Search is slow on Lambda.** It makes two sequential DynamoDB `GetItem` calls per result (about 40 round trips per page). `BatchGetItem`, or relying on the frontend's cached library status, would cut that.
- **R. Episode fallback.** An episode webhook without `grandparentGuid` treats the episode's TMDB ID as the show's.

## Deploy notes

- Deploy the code and run `terraform apply` in either order. The origin check activates once Lambda has `ORIGIN_VERIFY_SECRET`. The spoofable `X-Forwarded-For` fallback stays in use until the CloudFront Function is live.
- Push subscriptions stored with invalid endpoints are deleted on their next send.
- Plex GUID cache rows written under the old `hash()` keys are orphaned and harmless. They can be deleted by querying `media_type = PLEX_GUID_CACHE`.

## References

- AWS, *Reserved words in DynamoDB*: https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/ReservedWords.html
- Speedrun (No Backspace Crew), *Obtaining caller IP address with Lambda FURLs*, 2026-03-06: https://speedrun.nobackspacecrew.com/blog/2026/03/06/obtaining-caller-ip-address-with-lambda-furls.html
- Python documentation, `object.__hash__` and `PYTHONHASHSEED`: https://docs.python.org/3/reference/datamodel.html#object.__hash__
