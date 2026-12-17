# Session handoff — neema multichannel + identity epic

Portable context for continuing work on another device (e.g. iPad via
claude.ai/code). The code is all in git; this file carries the "what we were
doing" that a fresh session otherwise wouldn't have.

Repo: `mosesmwicigi24-pixel/neema-ai`

## How to deploy

Develop locally and open a PR for review. Merging to main runs CI and builds.
Production requires approval for the exact release in GitHub Actions. The VPS
polls the signed web and API release record. See [Neema releases](NEEMA_RELEASES.md)
for dispatch, approval and health verification.

## How to verify

- **Web:** `cd apps/web && node_modules/.bin/tsc --noEmit` (exit 0) +
  `node_modules/.bin/next build` (Compiled successfully). `next build` does NOT
  run eslint, so pre-existing lint errors don't block.
- **Backend:** CI gates every PR (`.github/workflows/ci.yml`): the full pytest
  suite (~1,200 tests), a **ruff ratchet** (the finding count must never grow —
  baseline in `.ci/ruff-baseline.txt`), an alembic single-head + fresh-DB
  replay, and an import smoke test that catches crash-loops. Run the same
  things locally before pushing, exactly as CI does:

  ```
  cd apps/api
  pip install -r requirements-dev.txt
  DATABASE_URL=postgresql+asyncpg://neema:neema@127.0.0.1:5432/neema \
  DATABASE_URL_SYNC=postgresql+psycopg2://neema:neema@127.0.0.1:5432/neema \
  SECRET_KEY=ci-not-a-real-secret python -m pytest -q -rs
  ruff check . --output-format=json | python -c "import json,sys;print(len(json.load(sys.stdin)))"
  ```

  `python -m pytest`, never bare `pytest` — there is no conftest, so only the
  `-m` form puts `apps/api` on `sys.path`. One test needs a live Postgres and
  skips locally; CI's migrations job covers it. (If your local machine is stuck
  on Python 3.9 the suite won't run there; a remote session has 3.11+.)

## Earlier releases

- **Font switch** → Manrope / DM Serif Display / DM Mono across the admin UI.
- **Inbox polish** — channel-tab count badges no longer cropped; handoff/system
  events show in the Activity Log only (not inline in the thread).
- **Customer panel** recolored gold → dark navy; full country name instead of
  ISO code; human/agent reply bubbles are green (`#2ad113`); **Lead Pipeline**
  rendered as a horizontal gold stepper (goldenrod `#c89b3c` / `#a97c14`).
- **Facebook channel split** — FB page comments now use `channel="facebook"`
  (distinct from Messenger DMs = `messenger`); new **FB** inbox tab + MSG tab,
  wired through the `Channel` type, `META_CHANNELS`, and cross-channel chips.
- **Inbound Meta media** now captured (images were showing as `[fallback]`
  text) and **re-hosted** to `/var/neema/media` so Meta's expiring CDN links
  become permanent (`services/meta_media.py`, background off the webhook ack).

## Open / next

- After an approved web release, confirm the revision at `/api/health` and
  then reload the Neema dashboard.
- Review on the live site: the FB tab, inbound image rendering, and the Lead
  Pipeline stepper (gold shade + label spacing in the narrow sidebar).
- Media re-host + FB-channel changes affect **new** activity only; conversations
  captured before deploy keep their old channel / expired-CDN media.

## Guardrails still in effect

- Never paste secrets/tokens/full `.env` into chat; secrets live on the box
  `.env` only.
- Never push WIP to `main` without the gated fast-forward check above.
- Concurrent sessions share git worktrees — work in a dedicated worktree per
  branch to avoid mixing uncommitted files.
