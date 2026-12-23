# CLAUDE.md — PLCA HOA Backend

Last updated: September 2026

## Project Overview

This repo powers two production services for Plantation Lakes Community Association (PLCA), an HOA spanning Waller and Grimes Counties, Texas.

- **hoa-backend** — public-facing Flask API answering resident questions via a Carrd-embedded chatbot
- **hoa-admin** — protected admin console (Flask + Jinja2). Committee members read, search and flag the governing documents and propose revised language on flags; the Board decides each proposal on the Board Decisions page; board/superuser maintain the clause database (edits, approvals, users). See THE LAW below.

**hoa-admin has a local dev environment** (`dev/`, added Sept 2026): a local Supabase stack in Docker seeded from a copy of production, run with `dev/dev.sh` — see [dev/README.md](dev/README.md). Test UI/UX changes there before pushing; pushing to `main` still deploys straight to production. **`../hoa-backend-dev/` is the Carrd BACKUP service** (owner, Oct 2026): same Supabase database, its own Render service. Any change to the answer logic here (`ask_gpt.py`, the `/ask` path in `app.py`) must be mirrored there in the same session — copy `ask_gpt.py` across, run its tests and a live `/ask` through its Flask test client, commit, push (Render deploys both). Data fixes need no mirroring; the database is shared.

---

## Repository & Deployment

- **GitHub repo**: tmasters2876/hoa-backend (single repo, two Render services)
- **Branch**: main — push to GitHub triggers auto-deploy on Render
- **hoa-backend Render service**: public API, start command `python app.py`, port 5000
- **hoa-admin Render service**: admin console, start command `python admin_app.py`, port assigned dynamically via `PORT` env var, URL: hoa-admin.onrender.com
- **Local dev**:
  - Admin sandbox (local Supabase, DEV badge): `cd dev && ./dev.sh up && ./dev.sh seed && ./dev.sh run` → port 5052 — [dev/README.md](dev/README.md)
  - Admin against production data (rare; be careful): port 5051, `python admin_app.py` with the prod `.env`
  - Backend: port 5000
  - Always use full venv path: `/Users/thomasmasters/Projects/.venv/bin/python3`
  - Never use system `python3` (aliased to Homebrew)

---

## Tech Stack

| Layer | Technology |
|---|---|
| Language | Python 3.13 |
| Framework | Flask |
| Database | Supabase (PostgreSQL + pgvector) |
| Embeddings | OpenAI text-embedding-ada-002 |
| Chat model | GPT-4o (via ask_gpt.py) |
| Auth | bcrypt (rounds=12) + Flask sessions |
| PDF verification | pdfplumber + rapidfuzz |
| Email | `mailer.py` — off / file (DEV outbox) / SMTP (`MAIL_BACKEND`), see Email below |
| Hosting | Render (two services) |
| Version control | GitHub |

---

## Key Files

```
hoa-backend/
├── app.py               — public Flask API (Carrd calls this)
├── admin_app.py         — admin console (~1963 lines)
├── ask_gpt.py           — HOA answer logic (full-corpus GPT-4o approach)
├── services.py          — shared Supabase + OpenAI clients
├── mailer.py            — outbound email: off | file (dev/mail outbox) | smtp; logs every attempt to email_log
├── requirements.txt
├── render.yaml          — Render deployment config
├── CLAUDE.md
├── dev/                 — local DEV environment: dev.sh, seed_from_prod.py, supabase/ (config + schema migration)
├── tests/               — offline pytest suite (mocked Supabase/OpenAI); run from the workspace .venv
└── templates/
    ├── admin_base.html
    ├── admin_index.html          (includes the Help & Reference panel — keep in sync with features)
    ├── admin_guide.html          (renders MEMBER_WORKFLOW.md; mermaid ELK renderer + workflow-lane tints)
    ├── admin_login.html          (Forgot your password? link when email is on)
    ├── admin_forgot.html         (request a reset link by username or email)
    ├── admin_reset.html          (choose a new password from a one-hour link)
    ├── admin_dev_mail.html       (DEV-only Outbox: every email the sandbox would have sent)
    ├── admin_users.html
    ├── admin_pending.html        (Live Queue + History tabs)
    ├── admin_audit.html
    ├── admin_search.html
    ├── admin_flags.html
    ├── admin_flag_detail.html
    ├── admin_change_password.html
    ├── admin_questions.html      (resident question log, board+)
    ├── admin_clause_detail.html  (clause permalink pages)
    ├── admin_my_submissions.html (board+ since Sept 2026)
    ├── admin_board.html          (Board Decisions: queue + decided, board+)
    └── admin_tags.html           (tag management, superuser)
```

---

## Architecture

### hoa-backend (public API)

`POST /ask` accepts `{ question, mode?, tags?, output_format? }` and delegates to `answer_question()` in `ask_gpt.py`. Returns JSON if `output_format == "json"`, otherwise HTML/markdown text.

**Rate limit (2026-12-23, after a $146 OpenAI credit drain):** `/ask` is public with open CORS and can cost ~$0.17 per question, so `rate_limit.AskLimiter` (in-memory; one process per Render service) checks every request before `answer_question()` runs: per visitor per minute (`ASK_PER_IP_PER_MINUTE`, default 5), per visitor per day (`ASK_PER_IP_PER_DAY`, 30), and all visitors per day (`ASK_GLOBAL_PER_DAY`, 100). The visitor is the first `X-Forwarded-For` entry. A blocked request gets HTTP 429 with a polite "try again in a few minutes" and never calls OpenAI or logs a question; Render's log shows `[ask] rate-limited (<limit>)`. The real peak so far was 10 questions in a day. `rate_limit.py` is an identical copy in `../hoa-backend-dev`. Tests: `tests/test_rate_limit.py`. Run tests with `pytest tests` (the root `test_summary_query.py` is a live script, not a test).

`POST /log` forwards question/answer/ip to a hardcoded Google Apps Script URL for logging (not configurable via env var).

### ask_gpt.py — Full-Corpus Approach (with relevance pre-filter)

**Vector search was removed** from the resident-facing path in favor of full-corpus prompting; **a lightweight keyword/tag relevance pre-filter was added** (April 2026) to cut prompt size without reintroducing embeddings.

1. `get_all_clauses()` — fetches all `status='approved'` clauses (including `tags`) from Supabase using paginated `range()` calls (page size 1000). Cached in `_clause_cache` (module-level global) for the lifetime of the process.
2. `filter_relevant_clauses(question, all_clauses, tags=None, min_results=15, min_score=2)` — scores each clause by keyword overlap with the question plus a higher-weighted match against the clause's `tags` array (and any explicit `tags` the caller passes, currently inert from Carrd). Returns the relevant subset sorted by score desc / precedence asc. **Safety net**: if fewer than `min_results` clauses clear `min_score`, returns the complete unfiltered corpus — this is what keeps vague ("Tell me about the HOA") or likely-uncovered (e.g. "chickens") questions from losing context. Validated against the live corpus: narrow questions (fences, solar panels, paint) cut the prompt 79–98%. Gated behind `ENABLE_CLAUSE_PREFILTER` (default `true`; set `false` in Render env vars for an instant disable, no redeploy).
3. `format_all_clauses_for_gpt()` — sorts clauses by `precedence_level` (lower = higher authority), applies `DOC_SHORT` abbreviation map to save tokens, truncates each clause to 400 chars, formats as `[clause_id|doc_short|citation]\nsummary | FULL TEXT: clause_text`. Receives the **filtered** subset from step 2, not necessarily the full corpus.
4. `answer_question()` — sends the (possibly filtered) formatted corpus + system prompt to `gpt-4o` at temperature 0.1. GPT cites clauses using `[CLAUSE_ID]` bracket notation.
5. Post-processing (order matters — do not change) **operates on the FULL, unfiltered corpus** (`all_clauses`, not the filtered subset) — this is deliberate: it's what keeps `replace_bracketed_id()` able to resolve any clause GPT might cite, rather than silently dropping citations for clauses outside the filtered set:
   - Normalize malformed brackets: `[WALLS_01|BG2022|Page 13]` → `[WALLS_01]`
   - Capture `raw_cited_ids` from cleaned response ← **must be here, before link injection**
   - Replace `[CLAUSE_ID]` with HTML `<a>` links using `DOC_SHORT_DISPLAY` map for friendly document names
   - Cap Texas Property Code to 1 display result; keyword-scored fallback if no cited clauses
6. `check_instant_whimsy()` — intercepts creator/developer and fantasy keyword questions, returns canned response, skips GPT entirely.

Unit tests for `filter_relevant_clauses()` live in `tests/test_ask_gpt.py` (pure function, no Supabase mocking needed).

**"Other as approved by the ARC" rule in system prompt (owner, Oct 2026)**: when a document lists approved items and includes "Other as approved by ARC", an unnamed item is NOT prohibited — it requires ARC approval. The bot must say so and may call something prohibited only when the document names it (fences: barbed wire, chain link). Added after the bot told a resident T-post fences were "prohibited"; the WALLS_01 plain summary was restated to carry the same logic.

**CCR delegation rule in system prompt**: When a CCR delegates to Builders Guidelines ("per the Builder Guidelines" / "as approved by the ARC"), Builders Guidelines governs that topic. GPT cites both documents.

**Citation grouping**: GPT groups related rules in one paragraph with a single citation at the end — not one citation per sentence.

**Admin search**: `admin_app.py` `/admin/search` calls `answer_question(output_format="json")` — do not re-add old `fetch_matching_clauses` imports.

### hoa-admin (admin console)

**Committee Member Guide** (`/admin/guide`) renders `MEMBER_WORKFLOW.md` in-console; the `.md` is the single source of truth (it is also what GitHub shows). Its workflow diagram is a mermaid flowchart with three subgraph lanes — `COMMITTEE`, `BOARD`, `COMMUNITY` — rendered with mermaid's **ELK** layout (`flowchart.defaultRenderer = "elk"` in `admin_guide.html`): dagre pushes the lanes sideways and crosses arrows as soon as there is a loop-back edge, ELK keeps them stacked with orthogonal arrows. ELK ignores mermaid `style` on subgraphs, so the lane tints live in `admin_guide.html` CSS keyed on the lane ids (`flowchart-BOARD-…`); the `style` lines in the `.md` cover dagre renders (GitHub). Keep the diagram free of `-.->` loop-backs — the resubmit path is carried by the Rejected node's label. Tests: `tests/test_guide_workflow.py`.

All routes protected by `@login_required`. Session expires 8 hours. `SECRET_KEY` required in env (no default). `ProxyFix` middleware captures real IPs via `X-Forwarded-For`.

**DEV mode** (`HOA_ENV=dev`, set only by `dev/dev.sh run`): `is_dev_mode()` exposes `dev_mode` to every template (DEV badge in the sidebar, login page and `<title>`); `assert_dev_supabase_is_local()` makes startup refuse a non-local `SUPABASE_URL`; Flask runs with debug/reloader and Jinja auto-reload on 127.0.0.1. Production never sets `HOA_ENV`, so none of this is active there. Tests: `tests/test_dev_mode.py`.

---

## Training videos (`training/`, Oct 2026)

Twelve narrated videos, one per sidebar section: member set 00–06, Board/admin set 10–14. Built by `training/build.py`
from `scripts/*.yaml` (words, owner-reviewed) + `capture.yaml` (browser directions) against the DEV sandbox; narration by
OpenAI TTS (voice `nova`, cheerful-professional style per owner); switchable caption track + `.vtt`; published to OneDrive `Plantation Lake Committee/Training/`.
**When a console page changes, update its `capture.yaml` entry (and the script if the words change), rebuild that video and
upload it before pushing — the Training clause above makes this a deploy gate (`training/sync.py`, `training/manifest.json`).**
See `training/README.md`.

**Links in the console (Oct 2026):** `training/videos.yaml` maps each video to its title, audience, length, console pages
and the Google Drive archive id. The videos play **in the console**: `GET /admin/training/<number>` (`admin_training.html`,
`<video>` + `<track>` captions with a Captions button, role-gated like everything else) streams `<number>.mp4` /
`<number>.vtt` from the **private** `training` bucket of this project's Supabase Storage through one-hour signed URLs
minted per visit (`_training_media_urls`), so only a signed-in account of the right role ever gets a link; in DEV the
local stack has no bucket and the page shows a "not available" notice. `build.py publish` writes the web copies
(H.264 crf 23 capped at 2.5 Mb/s, ~7–31 MB each) and `build.py upload` pushes them; a rebuilt video replaces its object
in place so nothing in the console changes. `load_training_videos()` + `training_videos_for(role, endpoint)` feed a
"Watch the video" strip under every page's top bar (`admin_base.html`), a Training videos section at the top of Help &
Reference, and a "Prefer to watch?" index on the Guide. Board/superuser videos never render for members. Google Drive's
player never finished processing these files (2026-10-14), which is why the console hosts them; Drive keeps an archive
copy linked as "Also in Google Drive". Tests: `tests/test_training_videos.py`.

## Supabase Tables

### clauses (~712 rows as of April 2026)

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| clause_id | text | e.g. `DECL_27_08`, `BG_WALLS_01` |
| document | text | Full PDF filename or statute name |
| page | int | Source page number |
| citation | text | e.g. "Article VI, Section B" |
| clause_text | text | Verbatim source text |
| plain_summary | text | Plain-English summary |
| link | text | Google Drive URL or statutes.capitol.texas.gov |
| embedding | vector | text-embedding-ada-002, 1536 dims |
| tags | text[] | Postgres array e.g. `'{"FENCE","ARC"}'` |
| precedence_level | int | 1–9, lower = higher authority |
| status | text | 'approved' \| 'pending' \| 'deleted' |

**Only `status='approved'` clauses reach residents.**

### Document Hierarchy (precedence_level)

| Level | Document family |
|---|---|
| 1 | Texas Property Code |
| 2 | Declaration of CC&Rs (original + amendments) |
| 3 | Supplemental Amendments |
| 4 | Articles of Incorporation |
| 5 | Bylaws |
| 6 | Enforcement Resolutions |
| 7 | Clarifying Resolutions |
| 8 | Other Resolutions (fines, solar/flags, window coverings) |
| 9 | Builders Guidelines |

### Other tables
- `admin_users` — `id`, `username`, `password_hash` (bcrypt rounds=12), `is_active`, `must_change_password`, `role` ('superuser'|'board'|'member'; `is_approver` is a deprecated mirror), `email` (unique, nullable), `notify_flags` (flag-activity emails on/off; sql/005_email.sql), `notify_board` (Board-step emails on/off; sql/006_notify_board.sql)
- `password_resets` — one-hour reset links: `user_id`, `token_hash` (SHA-256; the token itself is never stored), `expires_at`, `used_at`, `requested_ip` (sql/005)
- `email_log` — every email sent/failed/skipped: `to_address`, `subject`, `kind`, `related_id`, `status`, `error` (sql/005)
- `pending_changes` — two-person approval workflow; fields: `clause_id`, `submitted_by`, `action` ('edit'|'add'|'delete'), `proposed_changes` (jsonb), `original_values` (jsonb), `status`, `reviewed_by`
- `clause_audit_log` — append-only, every clause action recorded, no deletes ever
- `user_activity_log` — login/logout/action tracking with real IPs
- `clause_flags` — CCR revision flags; `flag_type` (clause|topic), `cited_clause_ids` (text[]); lifecycle `open → in_review → awaiting_board → closed_changed | closed_no_change | closed_deferred`, plus `closed_committee` as the committee's own exit (labels: Open, In Discussion, Awaiting Board, Board Approved, Board Rejected, Deferred, Closed by committee — `FLAG_STATUS_LABELS`); proposal columns `proposal_current/text/source/updated_by/updated_at`, `submitted_by/at`, `decided_at` (sql/003_board_review.sql, sql/004_committee_close.sql). Open→In Discussion flips automatically on the first comment (audit action `flag_in_discussion`) or first saved proposal (recorded on the `flag_proposal_saved` row); there is no manual status route. Any member saves/submits/recalls/closes (reason required)/reopens; board+ decides via `/admin/flags/<id>/decide` or `/admin/board`. `closed_committee` never appears in the Board queue or history. Every lifecycle event is also an append-only system comment in the thread.
- `clause_flag_comments` — threaded append-only comments on flags
- RPC `match_clauses` — vector similarity search (used by embedding regeneration in admin; not used by answer pipeline)

---

## THE LAW — Role Mandate (do not deviate)

**This mandate is the constitution of this tool (ratified by the owner, July 2026; canonical copy in [README.md](README.md)). Every feature, permission, and change must serve it. If a proposed change conflicts with it, the change is wrong — not the mandate.**

The tool has exactly two missions: **Revision** (support the Document Revision Committee in reviewing the current governing documents and building the new ones) and **Accuracy** (keep the clause database accurate, because it powers the front-end HOA search tool the community uses).

1. **`member` — the Document Revision Committee.** Community volunteers + a board member + an ARC member revising the governing documents. They review current clauses, flag and discuss what should change, and propose revised language in the flag thread (workflow: [MEMBER_WORKFLOW.md](MEMBER_WORKFLOW.md)). **They revise the documents, never the database** (owner amendment, Sept 2026): no edit forms, Add/Delete Clause, My Submissions, pending/decided changes, change history, embeddings, source verification or Search Test — routes are gated with `db_change_required` (board+) and template surfaces with `can_edit_db`. They can never approve anything and never see accuracy tooling.
2. **`board` — the accuracy reviewer and the Board's decision seat.** Records the Board's decision on each committee proposal from the Board Decisions page (`/admin/board`; approve → community vote, reject with required reason, defer — Sept 2026). Also reviews the tool itself for accuracy: Resident Questions, flagging/correcting database inaccuracies, closing flags, decision history. Includes everything member can do.
3. **`superuser` — final approval authority.** No clause change reaches residents without a superuser approving it; deletions require a *second* superuser. Self-approval of edits is a warned, audited, break-glass exception — never the norm. Also: user/role/tag management, imports/exports, audit log.

**The Final Approval clause (amended Sept 2026):** in ALL member-facing language (MEMBER_WORKFLOW.md / the in-console Guide, the Help panel as non-superusers see it, My Submissions, any future member surface) the approval step is described in **governance terms only**: the committee proposes, the **HOA Board approves or rejects**, and a Board-approved proposal is **advanced to the community for the final vote**; rejections record the reason so the member can revise and resubmit. Canonical sequence: *Committee Review → Committee Proposal → Board Approval / Rejection → Community Vote*. Never expose the tool's internal mechanics — which console role applies a change, how many approvers, reviewer identities on decided items, or superuser/board tooling. (Until Sept 2026 the clause allowed only the bare phrase "final approval"; the owner amended it so the Guide can name the Board and the community vote.)

### The Accuracy clause (amended by the owner, October 2026)

The approval workflow protects the database from **changes**: new or revised rules that the Board adopts after the committee → Board → attorney → community-vote path. It is not a gate on **capturing what already exists**. When a clause of the current, recorded governing documents is missing from the database, the owner — acting as the tool's developer, not as a committee member — adds it immediately, because it already governs the community and the search tool is wrong without it. These additions go through the console's add-clause route as the owner with self-approval, so they are audited like everything else, and the text is verified against the source page before it is sent. The same clause covers **mismatches in existing content**: a wrong page number is corrected through the update route with self-approval, and ingestion artifacts — duplicate rows, table-of-contents stubs, OCR noise — are removed through the accuracy-delete route (`POST /admin/clauses/<id>/accuracy-delete`, superuser, reason required, full row written to the audit log first). Deletions of *rules* still need a second superuser; deletions of *artifacts* do not. The `plca clauses` and `plca cleanup` tools in `~/Projects/plca-revision` are the instruments for this; every change is verified against the recorded documents before it is sent and listed in a change report.

Everyone else follows the process: the Board adds amendments that have been properly adopted; the committee revises the documents through flags; and the owner, when acting as a committee member, follows the committee process like anyone else.

### The Training clause (owner, October 2026)

**The training videos are part of the product and part of every production deployment.** A console change is not done — and must not be promoted to production — until the training video for every page it touches has been rebuilt, uploaded, and recorded, so that the Help & Reference panel, the console itself and the videos are always 100% in sync. There is no "later", no "cosmetic", and no deviation: if a page the viewer sees changed, its video is rebuilt before the push.

The pipeline, in order, for every change that reaches `main`:

1. Change the console (route, template, Guide markdown). Update the Help & Reference panel in the same change (standing rule).
2. Update the video's directions: `training/capture.yaml` for what the browser shows, `training/scripts/<video>.yaml` if the words change.
3. Rebuild against the DEV sandbox: `training/build.py all NN` (setup → capture → voice → render). Capture, voice and render each fingerprint the files the video shows (`covers` in `training/videos.yaml`), its script and its capture plan; render refuses to run on a stale capture.
4. Upload: `training/build.py upload NN` — refuses a stale render, writes the web copy, pushes `NN.mp4` + `NN.vtt` to the private `training` bucket, and records the fingerprint in `training/manifest.json`.
5. Gate: `python training/sync.py` (and `pytest`) must pass. It is run by the git pre-push hook (`.githooks/pre-push`; `git config core.hooksPath .githooks` once per clone), by the test suite (`test_every_video_is_current_with_the_console`), and by Render's build command, so a stale video **blocks the deploy**.
6. Commit the manifest with the change and push. Render deploys console and videos together.

A new page gets a new video entry (`videos.yaml`: number, title, audience, pages, covers) and a new script before it ships. A removed page removes its video. `training/README.md` has the operator detail.

**No live clause in the approval queue (owner rule, 2026-10-03):** an approved clause must never have an open `pending_changes` row — a Reject there deletes it. Immediate-apply paths close their pending row in the same request; `plca db health` must pass after every programmatic write; before adding a route that touches `clauses`, read the approve/reject handlers first.

**Derived rules:** every new feature must serve Revision, Accuracy, or tool administration; no path may let a member-proposed change reach residents without superuser approval; member-facing surfaces obey the Final Approval clause (governance terms only, never internal mechanics); deliberation (flags/comments) stays append-only; every state-changing action is audit-logged; the Help & Reference panel ships updated with every user-visible change.; **the training videos ship with every console change** (Training clause — `training/sync.py` gates pytest, the pre-push hook and the Render build).

## Authentication & User Roles

Three hierarchical tiers stored in the `admin_users.role` column (July 2026 Roles Rebuild — see `sql/002_roles.sql`); each tier includes everything below it and maps 1:1 to THE LAW above:

1. **member** — browse and read clauses, Search, flags + comments, Guide, change own password (no database changes of any kind — see THE LAW)
2. **board** — everything member can do, plus: submit clause edits/adds/deletes and re-embed (the database-maintenance workflow), My Submissions, close flags, resident questions, pending history; set via the role dropdown on the Users page (superusers only)
3. **superuser** — full access: approvals, add/delete/deactivate users, reset passwords, audit log, tag management, self-approve pending changes (with warning), set roles

**The DB `role` column is the single source of truth.** Enforcement is per-request in `login_required` (deactivation/deletion/role changes take effect on the user's next request, not at next login). Route gates use `role_required("<min_role>")`; `superuser_required` is an alias for `role_required("superuser")`. Permission checks and UI visibility derive from the role context (`is_superuser`/`is_approver`/`role` template vars) — never hardcode names in templates.

**Break-glass**: if roles are ever wrong in the DB, fix with one Supabase UPDATE (`UPDATE admin_users SET role='superuser' WHERE username='...'`). `LEGACY_SUPERUSERS` in `admin_app.py` is only a mid-session fallback for Supabase outages, not a permission source. The `is_approver` column is a deprecated mirror kept in sync as a rollback aid — drop it in a later cleanup.

Brute-force protection: 5 failed attempts = 15-minute lockout (keyed on username + IP). Deletions require a second superuser — no self-approval on deletes.

---

## Environment Variables

### hoa-backend
```
OPENAI_API_KEY
SUPABASE_URL
SUPABASE_SERVICE_ROLE_KEY
OPENAI_CHAT_MODEL          (default: gpt-4o)
OPENAI_EMBEDDING_MODEL     (default: text-embedding-ada-002)
ENABLE_CLAUSE_PREFILTER    (default: true; set "false" to disable the relevance pre-filter instantly)
ENABLE_QUESTION_LOG        (default: true; "false" stops resident_questions inserts)
ASK_PER_IP_PER_MINUTE      (default: 5)   /ask rate limits — see Architecture
ASK_PER_IP_PER_DAY         (default: 30)
ASK_GLOBAL_PER_DAY         (default: 100)
```

### hoa-admin
```
OPENAI_API_KEY
SUPABASE_URL
SUPABASE_SERVICE_ROLE_KEY
SECRET_KEY                 (Flask session encryption — required, no default)
OPENAI_EMBEDDING_MODEL     (default: text-embedding-ada-002)
HOA_ENV                    (unset in production; "dev" = local sandbox, see dev/README.md)
MAIL_BACKEND               (default off; "file" = DEV outbox in dev/mail; "smtp" = real sending)
SMTP_HOST / SMTP_PORT / SMTP_USER / SMTP_PASSWORD / SMTP_FROM / SMTP_TLS   (only for MAIL_BACKEND=smtp)
HOA_BASE_URL               (absolute URL used in emailed links; defaults to the request host)
```

### Email (merged to main 2026-10-01; sql/005 applied in prod; Gmail SMTP via Render env vars)

`mailer.send_email()` is the single door; everything it does is recorded in `email_log`. With `MAIL_BACKEND` unset the console behaves exactly as before: no Forgot link, no emails, Account keeps addresses for later. Production has `MAIL_BACKEND=smtp`; the first prod test is the owner setting an email under Account and using Forgot password, then reading `email_log`.

- **Forgot password** (`/forgot`, `/reset/<token>`): by username or email, same reply either way, 5 requests per 15 minutes per identifier+IP, one-hour single-use link, hash-only storage; a reset clears `must_change_password` and signs the user out everywhere.
- **Account email + two switches** (`POST /admin/users/me/email`, any role; `POST /admin/users/<id>/set-email`, superuser, with optional `notify_flags`/`notify_board` = "0"/"1"): audited as `user_email_set`.
- **Flag notifications** (`_notify_flag_event`, routing in `notification_recipients`, unit-tested). Two switches per account: `notify_flags` (flag activity) and `notify_board` (Board steps). New flag → everyone with flag activity on; comment/proposal/decision/close/reopen → the thread (flagger + commenters) with flag activity on; submitted/recalled → Board-and-up with Board steps on, plus thread members with flag activity on. The actor gets a copy as a receipt under the same switches (owner decisions 2026-10-01/02). The Board members currently have flag activity off and Board steps on. Sent on a thread in production, synchronously under TESTING/`MAIL_SYNC=1`.
- **DEV Outbox** (`/admin/dev/mail`): only when `HOA_ENV=dev` and `MAIL_BACKEND=file`; `dev.sh run` sets both. Every DEV account has `<username>@plca.dev`.
- Tests: `tests/test_email.py`.

---

## Data & SQL Patterns

**Postgres array syntax** — always use curly-brace syntax in Supabase SQL editor:
```sql
'{"tag1","tag2"}'   -- CORRECT
["tag1","tag2"]     -- WRONG — throws 22P02 malformed array literal
```

**Embedding regeneration** — only needed when `clause_text` changes. Tag-only or `plain_summary`-only changes do NOT require regeneration.

**match_source column** — administrative ingestion record only. `ask_gpt.py` does not use it. No need to update for search behavior changes.

**Google Drive links** — Drive URLs use file IDs, not filenames. Fixing a `document` name typo does not require any Drive-side change.

**Texas statutory links** — use `statutes.capitol.texas.gov` as canonical `link` for Texas Property Code clauses.

**Before any destructive SQL** — always `SELECT` first. The `clause_audit_log` has no delete — preserve it.

**DOC_SHORT maps** — `DOC_SHORT` (in `format_all_clauses_for_gpt`) and `DOC_SHORT_DISPLAY` (in `answer_question`) must both be updated when new documents are added to Supabase.

---

## Git Workflow

```
main branch → push to GitHub → Render auto-deploys both services
```

After Claude Code sessions, always verify changes were committed AND pushed:
```bash
git add .
git commit -m "description"
git push origin main
```

Push rejected (non-fast-forward):
```bash
git pull origin main --rebase
git push origin main
```

---

## Common Fixes

### Login fails locally
```bash
# Check SECRET_KEY is in .env
lsof -i :5051   # kill old processes
/Users/thomasmasters/Projects/.venv/bin/python3 admin_app.py
```

### bcrypt not found
```bash
/Users/thomasmasters/Projects/.venv/bin/pip install bcrypt
```

### Password reset
```bash
cat > /tmp/gen_hash.py << 'EOF'
import bcrypt
password = b'NEW_PASSWORD'
print(bcrypt.hashpw(password, bcrypt.gensalt(rounds=12)).decode())
EOF
/Users/thomasmasters/Projects/.venv/bin/python3 /tmp/gen_hash.py
```
Then in Supabase SQL editor:
```sql
UPDATE admin_users SET password_hash = '$2b$12$...' WHERE username = 'username';
```
Then: `rm /tmp/gen_hash.py`

---

## Pending / On-Hold Work

| Item | Status | Notes |
|---|---|---|
| Mixed-case tag audit | UI task now | `/admin/tags` (superuser) lists tags with mixed-case badges; rename to UPPERCASE from the page — no SQL needed |
| UTC timestamp cleanup | Pending | Remove broken central_time filter; display clean UTC with label |
| Help panel update | Done (July 2026) | **Standing rule: the Help & Reference panel in admin_index.html is a core part of the console — update it with every user-visible change** |
| sql/003_board_review.sql | Applied in prod (2026-09-24, verified via information_schema) and in the DEV stack | adds awaiting_board status + proposal/submission/decision columns |
| sql/004_committee_close.sql | Applied in prod (2026-09-25) and in the DEV stack | adds the closed_committee status |
| Drop `is_approver` column | Pending | Deprecated mirror of `role`; drop after roles have been stable a few weeks |
| sql/006_notify_board.sql | Applied in prod (MCP apply_migration) and DEV, 2026-10-02 | `notify_board` switch on admin_users; default true |
| sql/005_email.sql | Applied in prod and DEV (2026-10-01, verified via the API) | email + notify_flags on admin_users, password_resets, email_log. email-notifications merged to main 2026-10-01; MAIL_BACKEND=smtp + SMTP_* set in Render by the owner. **Sender chosen 2026-10-01: Gmail SMTP**, account `notification.pladmin@gmail.com`, display name `PLA_Notification`, smtp.gmail.com:587 STARTTLS with a Google App Password (never the account password) |
| MFA | On hold | Decision pending: Supabase Auth (GoTrue already in the stack; TOTP + email OTP) vs an external IdP (Entra/Google via OIDC). Either sits in front of the existing admin_users roles. pyotp-only TOTP remains the fallback |

---

## Notes for Claude Sessions

- Always read relevant source files before making changes
- Never modify `app.py` or `ask_gpt.py` without confirming it won't break Carrd search
- Test hoa-backend changes locally before pushing; test hoa-admin UI/UX changes in the local sandbox (`dev/dev.sh run`, seeded from prod) — pushing to `main` still deploys direct to prod
- Both services deploy from the same repo on push
- Always `SELECT` before any `INSERT` to check for existing rows
- Mac is Apple Silicon (arm64) running macOS
- The `admin_users.role` column is the single source of truth for permissions (see Authentication & User Roles) — do not hardcode names in templates
- Token concern (partially addressed by the `filter_relevant_clauses()` pre-filter): the corpus is still fetched/cached in full, and vague/broad questions still fall back to the complete corpus by design — if it keeps growing, revisit `min_results`/`min_score` in `ask_gpt.py` or reconsider the admin-side embeddings/`match_clauses` RPC for the resident-facing pipeline too

## Agent skills

### Issue tracker

Issues and specs live as local markdown files under `.scratch/<feature>/` in this repo (no GitHub Issues). See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`), recorded as a `Status:` line in each issue file. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the repo root, created lazily by `/domain-modeling`. See `docs/agents/domain.md`.
