# Spec: follows, listener accounts, saved shows, and DJ picks

**Status: 📋 Planned, not started** (written 2026-12-15). Nothing below is built.

> ## ⛔ Do these first
>
> 1. **Move the site to `concert.wyxr.org` before any of this work starts.** The plan is in
>    [`FEATURES.md` §3](../FEATURES.md#planned-move-to-concertwyxrorg). Personal feed URLs,
>    share links, public profile URLs and the email sending domain all bake in the hostname;
>    building them on the old name means every listener's subscribed calendar points at a
>    redirect from day one.
> 2. **Decide the hosting question (Render vs. AWS) before Phase 2.** Not a blocker for
>    Phase 1. See [Hosting](#hosting-render-vs-aws) — the short version is: move before
>    listener data exists or not at all, never in the middle.

## What this is

Four things, in the order they ship:

1. **Follow a venue or neighborhood** — no login. A filtered view and a filtered calendar
   feed.
2. **Accounts and saved shows** — email magic-link sign-in, a heart on every show, a
   personal calendar feed, and an archive of past shows.
3. **Email** — reminders, a weekly digest, and an alert when a saved show is cancelled or
   moved.
4. **Public pages and DJ picks** — an opt-in public list per person, a DJ badge, and an
   embed for a DJ's page on wyxr.org. Then a year-end recap.

Rollout: DJs and staff first, then the public. **Everything is built public-ready**; the
staff-only period is an allowlist on sign-up, not a different build.

## Decisions (settled with Robby, 2026-12-15)

| Topic | Decision |
|---|---|
| Sign-in | Email magic link only. No passwords, no Google sign-in at launch. |
| Accounts | Built into this app (users table in our Postgres). No hosted auth service. |
| Sending email | A transactional email service, from `shows@wyxr.org`. Robby controls DNS. |
| Mailchimp | Stays the newsletter tool only. Sign-up carries an opt-in checkbox that adds the address to the Mailchimp audience. |
| Follows before accounts | Stored in the browser; copied into the account at first sign-in. |
| Archive | A saved show moves to the archive automatically once its date passes. |
| "Did you go?" | Asked on the site on return and in the weekly digest. Plus a favourite star. The year-end recap uses the stars. |
| Listener pages | Private by default. A listener may opt in to a public page. |
| WYXR Picks | Unchanged. `is_featured` stays the station's flag and the main pick signal. |
| DJ picks | Live on the DJ's own public page (same page type as a listener, with a DJ badge). **Not** shown on homepage cards. |
| DJ embed | A DJ's list is available as an embed and a feed for their page on wyxr.org. |
| DJ badge | An admin marks an account as a DJ and attaches the show name and wyxr.org show link. |
| Moderation | An admin can hide any public page. Station-sounding names are blocked. |
| Cancellation alerts | Admin-confirmed only. The system flags likely cancellations for review; it never emails on its own inference. |
| Email timing | Reminder 10am Central the day of the show. Digest Thursday morning, next seven days. |
| Age and deletion | 13 and over. Self-serve account deletion. A separate unsubscribe per email type. |

## What exists today (checked 2026-12-15)

- **No user concept.** `backend/auth.py` is one shared `ADMIN_PASSWORD` and a signed token.
- **No outbound email** anywhere in `backend/`, `src/` or `scripts/`.
- **`src/generate_ics.py` is reusable.** `generate_ics(events, build_date)` takes any event
  list. Today it only writes the static `docs/calendar.ics` at build time.
- **`/e/<id>`** (`backend/event_page.py`) is the pattern for server-rendered public pages,
  proxied through a `vercel.json` rewrite.
- **Events have no status.** There is `is_active` (soft delete) but nothing that says
  "cancelled" or "postponed".
- **Past events are kept by the build** (`src/main.py`), but two paths hard-delete rows:
  Admin → Tools → Prune (`db.delete_events_before`) and `scripts/cleanup_duplicates.py`.
- **Nothing may frame the site.** `vercel.json` sends `frame-ancestors 'self'` and
  `X-Frame-Options: SAMEORIGIN`, so an embed needs its own route with its own headers.
- **Neighborhood chips exist** in `docs/index.html` (`activeNeighborhood`), but the filter
  is not in the URL and there is no venue filter.

---

## Phase 1 — Follow a venue or neighborhood (no login)

**Effort: 3–4 days.** Independent of everything else; can ship right after the domain move.

### What the listener gets

- A **Follow** control on each venue (in the event modal) and each neighborhood chip.
- A **Following** view on the homepage: only shows at followed venues/neighborhoods.
- A **Subscribe** link that adds those shows to their calendar app and keeps updating.
- Shareable filtered URLs: `/?venue=<id>`, `/?neighborhood=<name>`.

### How

- **Storage:** `localStorage` key `wyxr_follows` → `{venues: [venue_id…], neighborhoods: […]}`.
  Venue ids come from the DB `venues` table, never the display name (names get renamed and
  aliased; see `dev/database.md`).
- **Live filtered feed:** new Flask route
  `GET /feeds/calendar.ics?venue=<id>&venue=<id>&neighborhood=<name>`, reached through a
  Vercel rewrite like `/e/:id`. It queries upcoming active events (180 days, matching
  `calendar.ics`), filters, and returns `generate_ics(...)`.
  - Validate every `venue` as a UUID before the query (same rule as `/e/<id>`).
  - Cap the number of filter values (say 25) and send
    `Cache-Control: public, s-maxage=3600` so calendar-app polling is absorbed by Vercel's
    edge and does not reach Render.
  - **UIDs stay `wyxr-event-<id>@concert-calendar.wyxr.org`** — the old domain, on purpose.
    Tripwire: the UID format must match the modal's per-event `.ics` and the static feed.
- **Frontend:** venue and neighborhood filters move into the URL query string; the Following
  view is a third state of the existing chip row.
- **This is the "more granular feeds"** the public footer was waiting for (feeds were hidden
  2026-12-11). The Subscribe link lives inside the Following view, not back in the footer.
  `/feed.xml` stays admin-only.

### Not in Phase 1

Following an artist. Artist is not a field — it would have to be parsed out of titles. Park
it until there is a reason.

---

## Phase 2 — Accounts, saved shows, personal feed, archive

**Effort: 6–8 days.** DJs and staff only at first, via an allowlist.

### Sign-in flow

1. Listener enters an email. `POST /api/auth/request-link`.
2. We store a hashed single-use token (15-minute expiry) and email a link.
3. The link hits `GET /api/auth/verify?token=…`, which creates the user if new, starts a
   session, and redirects to the homepage.
4. First sign-in asks for: display name, the 13+ confirmation, and the newsletter opt-in.

Rules:

- The response to step 1 is **identical whether or not the address has an account** (no
  account enumeration).
- Rate limit by hashed IP **and** by address, reusing the `/api/submissions` limiter pattern.
- Tokens are stored hashed. Sessions are rows in a table, so one person's session can be
  revoked without logging everyone out (admin uses a global epoch; that is too blunt here).
- **Staff-only period:** env var `ACCOUNT_SIGNUP_MODE=allowlist` plus an allowlist of
  addresses or `@wyxr.org`. Flip to `open` for the public launch.

### ⚠️ Design decision to settle at the start of Phase 2: where the session lives

The API is on a different origin (`…onrender.com`) from the site, so a cookie set by the
API is a third-party cookie and Safari drops it. Two options:

- **(Recommended) First-party cookie through a Vercel rewrite.** Rewrite `/api/auth/*` and
  `/api/me/*` to Render so the browser sees them as same-origin. Session is an `HttpOnly`,
  `Secure`, `SameSite=Lax` cookie. JavaScript cannot read it, which matters on a page that
  renders untrusted scraper text. Mutating routes accept JSON only and check `Origin`.
- **Bearer token in `localStorage`**, like admin's pattern. Simpler, but any XSS on the
  page steals a 90-day listener session.

Either way: **these are a separate auth path from admin.** A listener session must never
satisfy `require_auth` / `require_bearer_auth`. Add a distinct `require_user` decorator and
a test that proves a listener token is rejected on every `/api/admin/*` route.

### Data model

All new DDL goes through `_ddl_cursor()` **and** is registered in `_SCHEMA_TABLES` /
`_SCHEMA_COLUMNS` (tripwire — unregistered DDL is silently skipped forever).

```
users
  id uuid pk · email citext unique · display_name text · handle text unique null
  role text ('listener' | 'dj' | 'staff') · dj_show_name text · dj_show_url text
  is_public bool default false · is_hidden bool default false   -- admin moderation
  feed_token text unique          -- unguessable; regenerable
  pref_reminders bool · pref_digest bool · pref_alerts bool
  newsletter_opt_in bool · created_at · last_login_at

login_tokens     token_hash pk · email · expires_at · used_at
user_sessions    token_hash pk · user_id fk · created_at · expires_at · last_seen_at

saved_events
  user_id fk · event_id uuid null fk → events ON DELETE SET NULL
  saved_at · went bool null · is_favorite bool default false
  snap_title · snap_venue · snap_date      -- copied at save time
  unique (user_id, event_id)

follows          user_id fk · kind ('venue' | 'neighborhood') · venue_id null · neighborhood null
```

### ⚠️ Keeping saved shows alive

A saved show must survive the two paths that delete event rows.

- **Snapshot columns** (`snap_title`, `snap_venue`, `snap_date`) mean the archive still
  reads correctly after a row is pruned. The FK is `ON DELETE SET NULL`, never `CASCADE`.
- **Duplicate cleanup must repoint saves to the surviving row before deleting.** Add that
  step to `scripts/cleanup_duplicates.py` and to any admin merge path, alongside the
  existing "check the doomed row holds no field its survivor lacks" rule.
- **Admin → Prune** should warn with a count of saved shows it would orphan.

### Routes

```
POST   /api/auth/request-link        POST   /api/auth/logout
GET    /api/auth/verify              GET    /api/me
PATCH  /api/me                       DELETE /api/me            -- self-serve deletion
GET    /api/me/saved                 PUT    /api/me/saved/<event_id>
DELETE /api/me/saved/<event_id>      PATCH  /api/me/saved/<event_id>   -- went / favourite
GET    /api/me/follows               PUT    /api/me/follows    -- replaces the set
POST   /api/me/feed-token/rotate
GET    /u/feed/<feed_token>.ics                                -- personal calendar feed
```

- **Personal feed** = saved shows + shows matching follows, through `generate_ics`. Same UID
  rule as Phase 1. `Cache-Control: private, max-age=3600`. The token is a secret: keep it
  out of logs and GA4, and never put it in a page a crawler can reach.
- **Set expectations in the UI:** Google Calendar refreshes a subscribed feed roughly once
  or twice a day. A newly saved show will not appear instantly.

### Frontend (`docs/index.html`)

- A heart on each card and in the modal. Optimistic toggle, same shape as the existing
  admin Picks toggle.
- **My shows** view with two tabs: Upcoming and Archive.
- Archive rows show "Did you go?" (yes / no) and a star.
- A small account menu in the header: sign in, settings, sign out.
- First sign-in merges `wyxr_follows` from `localStorage` into `/api/me/follows`.
- All three escaping helpers apply — `display_name` is untrusted input everywhere it
  renders, including the server-rendered pages in Phase 4.

---

## Phase 3 — Email: reminders, digest, cancellation alerts

**Effort: 4–5 days**, plus DNS records Robby adds for the sending domain.

### Sending

- A transactional email service (Resend or Postmark; **or Amazon SES if the AWS move
  happens** — decide together with hosting). Verify the request format and auth before the
  first call, per the workflow rule in `CLAUDE.md`.
- From `shows@wyxr.org`. Needs SPF, DKIM and DMARC records on `wyxr.org`. Check that adding
  them does not disturb the existing Google Workspace / Mailchimp records.
- Every email carries a one-click unsubscribe for **that email type** (`List-Unsubscribe`
  header and a footer link), and a link to account settings.
- New secret: the provider's API key, on Render and in GitHub Secrets. Never committed.

### The three emails

| Email | When | Who |
|---|---|---|
| **Reminder** | 10am Central, day of show | Anyone who saved the show, `pref_reminders` on |
| **Weekly digest** | Thursday morning | `pref_digest` on. Saved shows in the next seven days, new shows at followed venues/neighborhoods, and "Did you go?" for last week's saved shows |
| **Alert** | When an admin confirms a change | Anyone who saved the show, `pref_alerts` on |

A digest with nothing in it is not sent.

### Scheduling

A scheduled GitHub Actions workflow calls a key-protected endpoint (or runs a script with
`DATABASE_URL`). GitHub's cron can run late by many minutes; that is acceptable for all
three. **Idempotency is required** — an `email_log (user_id, kind, event_id, period)` table
with a unique constraint, so a retried or double-fired job cannot send twice.

### Cancellations

- New `events` columns: `status` (`scheduled` | `cancelled` | `postponed` | `moved`),
  `status_note`, `status_changed_at`.
- **Set only by an admin**, in the admin Events page. This is a manual edit, so the build
  must never overwrite it (existing rule: scrapers defer to manual edits). Verify that the
  merge path in `src/main.py` leaves `status` alone.
- A cancelled show **stays visible** with a badge instead of disappearing — on the homepage,
  `/e/<id>`, and in feeds (`STATUS:CANCELLED` in the ICS).
- **Likely-cancellation flags:** when a scraper source ran successfully and a future show
  it previously returned is now missing, flag it in the admin for review. This needs a
  per-event "last seen by its source" timestamp — check whether one exists before adding
  it. A failed or empty scrape must never raise flags.
- The alert email goes out when the admin saves the status change, with a confirm step that
  shows how many people will be emailed.

---

## Phase 4 — Public pages, DJ picks, embed

**Effort: 4–5 days.**

### Public pages

- `concert.wyxr.org/u/<handle>` — server-rendered by Flask through a Vercel rewrite, like
  `/e/<id>`. Shows upcoming saved shows; optionally starred past shows.
- **Off by default.** Turning it on requires choosing a handle and seeing exactly what
  becomes public. The email address is never shown.
- **Handles:** lowercase letters, digits, hyphens; 3–30 characters; a reserved list
  (`wyxr`, `admin`, `staff`, `picks`, `feed`, `api`, show names…) and a block on
  station-sounding names for non-staff accounts.
- **Moderation:** a Users tab in admin — search, hide a page (`is_hidden`), set role, attach
  DJ show name and link. Every action goes to the existing audit log.
- Public pages get `noindex` unless the account is a DJ.

### DJ picks

- A DJ's page is the same page with a badge, the show name, and a link to the show on
  wyxr.org.
- DJ picks **do not** appear on homepage cards and do not touch `is_featured`.
- A **DJs** index page (`/djs`) lists DJ pages. Listener pages are reachable by link only.

### Embed and feeds for wyxr.org

- `GET /embed/u/<handle>` — a minimal, self-contained page meant for an `<iframe>`. It is
  served with its **own** headers: `frame-ancestors https://wyxr.org https://www.wyxr.org`
  and no `X-Frame-Options`. The site-wide `frame-ancestors 'self'` stays as it is.
- Also per public page: `/u/<handle>.ics` and `/u/<handle>.xml` (RSS), for places an iframe
  will not go.
- Re-run `scripts/test_security_headers.py` after adding the embed route.
- **Open:** how wyxr.org show pages accept custom HTML (iframe allowed, or RSS widget only)
  decides which of these the DJs actually use.

---

## Phase 5 — Year-end recap

**Effort: 2–3 days.** Only meaningful after accounts have been live for a while.

- Per listener: "your year in Memphis shows" from `went` and `is_favorite` — count, venues,
  starred shows. A shareable card, reusing the Share-to-story canvas code.
- Station-wide: most-saved and most-starred local shows of the year, **as totals only** —
  never who saved what.

---

## Hosting: Render vs. AWS

Robby is considering consolidating apps onto AWS for cost. No written plan for that was
found in this repo (searched 2026-12-15).

- **This spec is host-agnostic.** It needs an always-on Python process and Postgres.
- **An always-on process is required.** The Slack flyer pipeline runs in background
  threads, and personal feeds are polled around the clock. A scale-to-zero or
  function-per-request setup breaks both. `gunicorn preload_app=True` and the `/` health
  route are load-bearing (see `CLAUDE.md`).
- **AWS is unlikely to be cheaper for this app alone.** The saving only appears if several
  apps share one instance, and it is paid for in upkeep: OS patching, TLS, deploys,
  database backups — all things Render does today.
- **Sequencing:** if the move happens, do it **before Phase 2**. After Phase 2 the database
  holds listener email addresses, and a migration becomes a personal-data move.
- **If AWS wins**, use SES for Phase 3 email rather than adding another vendor.

## Privacy and abuse

- A list of where someone will be on a given night is sensitive. Private by default;
  unguessable, rotatable feed tokens; nothing public without an explicit opt-in.
- Needs a short privacy page before public launch: what is stored, what it is used for,
  how to delete it. `DELETE /api/me` removes the user, sessions, saves and follows.
- Newsletter opt-in is unticked by default and separate from account email.
- The audit log records admin actions on accounts, never listener activity.
- Listener data is never written to `data/events.json` or any committed artifact.

## Testing

- New suites join `test_before_push.sh` (the expected count rises above `26/26` — update
  `dev/testing.md` and `CLAUDE.md` with the new number).
- Anything that sends email or mutates accounts must be stubbed in tests — the suite runs
  against the real app with `.env` loaded.
- Required cases: listener token rejected on admin routes; no account enumeration; token
  single-use and expiry; display name and handle through every escaping path; feed-token
  rotation invalidates the old URL; save survives a duplicate merge; digest idempotency.

## Still open

1. Render or AWS — and with it, the email provider.
2. Session storage: first-party cookie through Vercel (recommended) or bearer token.
3. How wyxr.org show pages take an embed.
4. Who at WYXR owns the Users tab day to day (hiding pages, granting DJ badges).
5. Whether `saved_events` needs a per-show note or multiple named lists. Left out for now.

## Effort summary

| Phase | Work | Days |
|---|---|---|
| 0 | Domain move (separate plan) | — |
| 1 | Follow venue / neighborhood, filtered feeds | 3–4 |
| 2 | Accounts, saves, personal feed, archive | 6–8 |
| 3 | Reminders, digest, cancellation alerts | 4–5 |
| 4 | Public pages, DJ picks, embed | 4–5 |
| 5 | Year-end recap | 2–3 |

About four to five weeks of build in total. Each phase ships on its own.
