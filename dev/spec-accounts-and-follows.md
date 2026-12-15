# Spec: follows, listener accounts, saved shows, and DJ picks

**Status: 📋 Planned, not started** (written 2026-12-15). Nothing below is built.

> ## ⛔ Do these first
>
> 1. **Move the site to `concert.wyxr.org` before any of this work starts.** The plan is in
>    [`FEATURES.md` §3](../FEATURES.md#planned-move-to-concertwyxrorg). Personal feed URLs,
>    share links, public profile URLs and the email sending domain all bake in the hostname;
>    building them on the old name means every listener's subscribed calendar points at a
>    redirect from day one.
>    The move also touches the **wyxr.org WordPress theme** (repo `wyxr-memphis/wyxr-wp-nitro`,
>    `wp-content/themes/wyxr/shortcodes/concert_calendar.php`), which hardcodes
>    `concert-calendar.wyxr.org` — the domain plan in `FEATURES.md` does not list it yet.
> 2. **Start the Amazon SES setup now — it gates Phase 2, not just Phase 3.** Magic-link
>    sign-in cannot work until the app can send email, and AWS's production-access approval
>    has a wait nobody here controls. See [SES setup checklist](#ses-setup-checklist).
>    Robby is starting this the week of 2026-12-15.
> 3. **Hosting is settled for this build: stay on Render.** AWS is revisited in 2027 if
>    Render gets expensive. See [Hosting](#hosting-render-now-aws-maybe-later).

## What this is

Four things, in the order they ship:

1. **Follow a venue or neighborhood** — no login. A filtered view and a filtered calendar
   feed.
2. **Accounts and saved shows** — email magic-link sign-in, a heart on every show, a
   personal calendar feed, and an archive of past shows.
3. **Email** — reminders, a weekly digest, and an alert when a saved show is cancelled or
   moved.
4. **Public pages and DJ picks** — an opt-in public list per person, a DJ badge, the DJ's
   list on their wyxr.org show page, and sharing to Instagram. Then a year-end recap.

Rollout: DJs and staff first, then the public. **Everything is built public-ready**; the
staff-only period is an allowlist on sign-up, not a different build.

## Decisions (settled with Robby, 2026-12-15)

| Topic | Decision |
|---|---|
| Sign-in | Email magic link only. No passwords, no Google sign-in at launch. |
| Accounts | Built into this app (users table in our Postgres). No hosted auth service. |
| Hosting | Stay on Render for this build. Revisit AWS in 2027. |
| Sending email | Amazon SES, called from Render, from `shows@wyxr.org`. Robby controls DNS. |
| Mailchimp | Stays the newsletter tool only. Sign-up carries an opt-in checkbox that adds the address to the Mailchimp audience. |
| Follows before accounts | Stored in the browser; copied into the account at first sign-in. |
| Archive | A saved show moves to the archive automatically once its date passes. |
| "Did you go?" | Asked on the site on return and in the weekly digest. Plus a favourite star. The year-end recap uses the stars. |
| Listener pages | Private by default. A listener may opt in to a public page. |
| WYXR Picks | Unchanged. `is_featured` stays the station's flag and the main pick signal. |
| DJ picks | Live on the DJ's own public page (same page type as a listener, with a DJ badge). **Not** shown on homepage cards. |
| DJ list on wyxr.org | The existing `[concert_calendar]` WordPress shortcode gains a per-DJ mode, fed by the keyed API. No iframe. |
| Sharing to social | A listener can share their calendar: a 9:16 story card for Instagram plus a tracked link. |
| Who moderates | All WYXR staff — anyone with admin access gets the Users tab. |
| Admin sign-in | Magic link, same as listeners — no password. The shared admin password is retired after a side-by-side overlap. Each staff member signs in as themselves, and one sign-in covers the calendar and the admin. The audit log names the person. |
| WordPress change | Gabe Martin (web developer) makes the `wyxr-wp-nitro` shortcode change. |
| Lists and notes | One saved list per person. Each saved show can carry a private note. |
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
  `X-Frame-Options: SAMEORIGIN`. Nothing in this spec needs that to change.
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

**Effort: 8–10 days**, including moving admin to individual sign-in. DJs and staff only at
first, via an allowlist.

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
- **Needs working email first** — see the SES setup checklist in Phase 3.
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

Either way: **a listener session must never open the admin.** `/api/admin/*` requires a
session whose user has `is_admin` — see the next section. Add a `require_user` decorator for
listener routes and a test that proves a non-admin session is rejected on every
`/api/admin/*` route.

### Admin sign-in moves to individual accounts

**Today:** one shared `ADMIN_PASSWORD`. `admin_audit_log` already has an `actor` column, but
with one password it cannot say who did what.

**After:** a staff member signs in with their own email, the same way a listener does. If
their account has `is_admin`, the admin pages and the homepage admin controls (marking WYXR
Picks, Edit) work. One sign-in, everything.

- `require_auth` / `require_bearer_auth` change from "holds a token signed with the shared
  secret" to "has a live session **and** `users.is_admin` is true". `is_admin` is read from
  the database on each request (short cache, like the token epoch), so removing someone's
  access takes effect within seconds — no password rotation when a person leaves.
- **`admin_audit_log.actor` records the user** (id and email) on every admin request. The
  Users tab shows who granted or removed admin, and who hid a page.
- **Admin sessions stay short** — 8 hours, as now — even though listener sessions last 90
  days. An admin whose session has aged past 8 hours is still signed in as a listener and
  is asked to re-confirm by email before the admin opens.
- **First admin:** an env var `ADMIN_BOOTSTRAP_EMAILS` on Render grants `is_admin` at first
  sign-in. After that, admins grant it to each other in the Users tab. The last admin cannot
  be removed. Admin can only be granted to an `@wyxr.org` address.
- **Cutover:** run both for a short overlap (shared password and individual sign-in), confirm
  every staff member has signed in, then delete `ADMIN_PASSWORD` from Render and remove the
  password route. `POST /api/admin/revoke-sessions` keeps working, now per-user or global.
- **Break-glass:** if email sending is down, nobody can sign in. Keep an emergency path that
  is **off unless an env var is set on Render** (a one-time sign-in link printed to the
  Render log for a bootstrap address). Never a standing password.
- **Tests:** `scripts/test_admin_auth.py` and the suites that set `ADMIN_PASSWORD` move to
  the new sign-in. Everything that mutates state stays stubbed.
- The CSRF rule is unchanged: a state-mutating route that reads form data needs
  `@require_bearer_auth` — which matters more if the session becomes a cookie (see above).

**Decided 2026-12-15: magic link for admins too, no password.** Admin can only be granted
to `@wyxr.org` addresses, so admin security rests on the station's own mailboxes. If a
second factor is ever wanted, add it as magic link *plus* a code — not a password instead.

### Data model

All new DDL goes through `_ddl_cursor()` **and** is registered in `_SCHEMA_TABLES` /
`_SCHEMA_COLUMNS` (tripwire — unregistered DDL is silently skipped forever).

```
users
  id uuid pk · email citext unique · display_name text · handle text unique null
  is_dj bool default false · dj_show_name text · dj_show_url text
  is_admin bool default false     -- full admin access; see "Admin sign-in" below
  is_public bool default false · is_hidden bool default false   -- admin moderation
  feed_token text unique          -- unguessable; regenerable
  pref_reminders bool · pref_digest bool · pref_alerts bool
  newsletter_opt_in bool · created_at · last_login_at

login_tokens     token_hash pk · email · expires_at · used_at
user_sessions    token_hash pk · user_id fk · created_at · expires_at · last_seen_at

saved_events
  user_id fk · event_id uuid null fk → events ON DELETE SET NULL
  saved_at · went bool null · is_favorite bool default false
  note text null                           -- private; see below
  snap_title · snap_venue · snap_date      -- copied at save time
  unique (user_id, event_id)

follows          user_id fk · kind ('venue' | 'neighborhood') · venue_id null · neighborhood null
```

### Private notes

A saved show can carry one short private note ("meeting Sam at 8", "buy tickets Friday").

- Plain text, capped at 280 characters, edited from My shows and the event modal.
- **Private always.** It appears in My shows and in the owner's personal calendar feed (in
  the event description). It never appears on a public page, in `/u/<handle>.ics` or
  `.xml`, in the keyed API that feeds wyxr.org, or on a story card. Add a test for each of
  those five outputs.
- It is untrusted text like everything else a person types: `esc()` in HTML, `_esc()` in
  the ICS.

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
DELETE /api/me/saved/<event_id>      PATCH  /api/me/saved/<event_id>   -- went / favourite / note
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

- **Amazon SES**, called over its HTTPS API from Render. SES does not care where the app is
  hosted, and it means no vendor change if the app moves to AWS later. Verify the request
  format and auth before the first call, per the workflow rule in `CLAUDE.md`.
- **SES setup has lead time and gates Phase 2** — see the checklist below. A new SES account
  is in a sandbox that can only mail verified addresses until AWS approves production
  access. The app also needs a small bounce/complaint handler (SES → SNS → a key-protected
  endpoint) that stops mailing an address after a hard bounce or complaint.
- Use an IAM user that can only send from `shows@wyxr.org` — not a root or admin key.
- From `shows@wyxr.org`. Needs SPF, DKIM and DMARC records on `wyxr.org`. Check that adding
  them does not disturb the existing Google Workspace / Mailchimp records.
- Every email carries a one-click unsubscribe for **that email type** (`List-Unsubscribe`
  header and a footer link), and a link to account settings.
- New secrets: the SES IAM key pair, on Render and in GitHub Secrets. Never committed.

### SES setup checklist

Do this **before Phase 2 starts** — the sign-in link is the first email the app sends. None
of it needs code from this repo. Confirm each step against AWS's current console; this list
was written from general knowledge of SES, not checked against the live service.

1. **AWS account:** use (or create) the station's AWS account, not a personal one. Pick one
   region and stay in it — SES identities and approval are per region.
2. **Verify the domain `wyxr.org` in SES.** SES gives DKIM records (three CNAMEs) to add in
   DNS. Also set a custom MAIL FROM subdomain (for example `mail.wyxr.org`) with its MX and
   SPF records, so SPF aligns.
3. **Check the existing records before adding anything.** `wyxr.org` already sends through
   Google Workspace and Mailchimp. DKIM CNAMEs are additive and safe. **Do not replace the
   existing SPF record on the root domain** — the custom MAIL FROM subdomain carries its
   own. If there is no DMARC record yet, add one at `p=none` first and tighten later.
   **One SPF record and one DMARC record per name — never two.** Two SPF records on
   `wyxr.org` make both fail. SES does not need a second one: its SPF record goes on the
   MAIL FROM subdomain, which is a different hostname. DMARC lives only at
   `_dmarc.wyxr.org`; if one exists, add nothing. DKIM is the exception — any number can
   coexist, each under its own name. So this setup is **additions only**: three DKIM CNAMEs,
   plus one MX and one SPF TXT on the new subdomain. Nothing existing is edited or deleted.
   (To authorise another sender on the root domain later, edit the one existing SPF record
   to include it — do not add a second.)
4. **Make `shows@wyxr.org` a real mailbox or group** that someone reads. Replies and AWS's
   own notices go there.
5. **Request production access** (leaving the sandbox). AWS asks for the use case, how
   recipients opted in, and how bounces and complaints are handled. Answer plainly:
   transactional mail only — sign-in links, reminders and alerts for shows a listener
   saved, a weekly digest they opted into — every message has one-click unsubscribe, and
   hard bounces and complaints suppress the address automatically. Volume is small:
   hundreds a day at most.
6. **Turn on the account-level suppression list** for bounces and complaints.
7. **Create an IAM user for the app** whose policy allows sending only, only from
   `shows@wyxr.org`. Save its key pair straight into Render env vars and GitHub Secrets —
   never into chat, a doc, or this repo.
8. **Send a test** from the SES console to a `@wyxr.org` address and to a personal Gmail;
   confirm it lands in the inbox and that the headers show SPF, DKIM and DMARC passing.

Until step 5 is approved, SES still delivers to verified addresses — enough to build and
test sign-in with staff mailboxes.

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

## Phase 4 — Public pages, DJ picks, wyxr.org, social sharing

**Effort: 6–7 days** (4–5 here, plus about a day in the WordPress theme and a day for the
story card).

### Public pages

- `concert.wyxr.org/u/<handle>` — server-rendered by Flask through a Vercel rewrite, like
  `/e/<id>`. Shows upcoming saved shows; optionally starred past shows.
- **Off by default.** Turning it on requires choosing a handle and seeing exactly what
  becomes public. The email address is never shown. "Public" means reachable by anyone with
  the link; it does not mean listed anywhere (only DJs are listed).
- **Handles:** lowercase letters, digits, hyphens; 3–30 characters; a reserved list
  (`wyxr`, `admin`, `staff`, `picks`, `feed`, `api`, show names…) and a block on
  station-sounding names for non-staff accounts.
- **Moderation:** a Users tab in admin — search, hide a page (`is_hidden`), set DJ / admin, attach
  DJ show name and link. **Open to all WYXR staff** — every account with `is_admin`. Every
  action goes to the audit log under that person's name.
- Public pages get `noindex` unless the account is a DJ.

### DJ picks

- A DJ's page is the same page with a badge, the show name, and a link to the show on
  wyxr.org.
- DJ picks **do not** appear on homepage cards and do not touch `is_featured`.
- A **DJs** index page (`/djs`) lists DJ pages. Listener pages are reachable by link only.

### DJ lists on wyxr.org

**How the homepage does it today (checked 2026-12-15):** wyxr.org is WordPress. The "WYXR
Picks" block on the homepage is the theme's `[concert_calendar]` shortcode
(`wyxr-wp-nitro` → `wp-content/themes/wyxr/shortcodes/concert_calendar.php`). The
**WordPress server** calls `https://concert-calendar-api.onrender.com/api/v1/events` with
an `X-API-Key` header, caches the answer for an hour in a transient, and prints plain HTML.
The visitor's browser never talks to our API. It is not an iframe.

So a DJ's list goes on their show page the same way:

- **Our side:** a new keyed route `GET /api/v1/users/<handle>/events` returning the same
  event shape as `/api/v1/events`, for public, non-hidden pages only (404 otherwise). It
  reuses `_validate_api_key` and the request log.
- **WordPress side:** a `list="<handle>"` attribute on the existing shortcode, e.g.
  `[concert_calendar list="jayb" compact="1" count="6"]`, with the block's heading and "see
  all" link pointing at `concert.wyxr.org/u/<handle>`. This is a change in the
  `wyxr-wp-nitro` repo, shipped separately from this one.
- A newly saved show takes up to an hour to appear on wyxr.org (the transient cache).
- **No iframe and no CSP exception are needed.** `frame-ancestors 'self'` stays untouched.
- Also per public page, for anywhere WordPress is not involved: `/u/<handle>.ics` and
  `/u/<handle>.xml` (RSS).

### Sharing a calendar to social (Instagram first)

Builds on the existing **Share to story** card for a single show (`dev/frontend.md` →
"Story card") — same canvas code, same sheet, same constraints.

- A **Share my calendar** button in My shows. If the page is still private, the first tap
  explains that sharing makes it public and asks for a handle.
- **Story card:** a 1080×1920 PNG — the Concert Calendar header, the person's display name,
  their next shows (date, title, venue; cap around six, then "+N more"), and
  `concert.wyxr.org/u/<handle>` printed on the card so it is readable even without a link
  sticker.
- **Same Instagram rules as the single-show card** (tripwire in `CLAUDE.md`): the card is
  rendered when the sheet opens and shared on the second tap; the share payload is the file
  only — adding `text` or `url` makes Instagram drop the image. Instagram cannot be handed a
  link, so the sheet **copies a tracked link** for the person to paste into a link sticker:
  `/u/<handle>?utm_source=story&utm_medium=social&utm_campaign=share_calendar`.
- **Everywhere else** (Messages, Facebook, Bluesky): a plain Copy link / native share of the
  page URL. `/u/<handle>` carries `og:` tags so it unfurls with a title and the standard
  social card. A per-person generated preview image is a later nicety, not launch scope.
- Display name and show titles are untrusted text drawn onto a canvas — no HTML path, but
  cap lengths so one long title cannot break the layout.
- GA4: a `share_calendar` event alongside the existing `share_story`.

---

## Phase 5 — Year-end recap

**Effort: 2–3 days.** Only meaningful after accounts have been live for a while.

- Per listener: "your year in Memphis shows" from `went` and `is_favorite` — count, venues,
  starred shows. A shareable card, reusing the Share-to-story canvas code.
- Station-wide: most-saved and most-starred local shows of the year, **as totals only** —
  never who saved what.

---

## Hosting: Render now, AWS maybe later

**Decided 2026-12-15: build this on Render.** Robby may consolidate apps onto AWS in 2027
if Render gets expensive. No written AWS plan was found in this repo.

- **Nothing here ties the app to Render.** It needs an always-on Python process and
  Postgres, and both exist on AWS.
- **An always-on process is required wherever it runs.** The Slack flyer pipeline uses
  background threads, and personal feeds are polled around the clock. Scale-to-zero or
  function-per-request hosting breaks both. `gunicorn preload_app=True` and the `/` health
  route are load-bearing (see `CLAUDE.md`).
- **A later move is safe but heavier than today's would be.** By then the database holds
  listener email addresses, so it is a personal-data migration: dump and restore over an
  encrypted connection, a short read-only window, and the old database deleted afterwards.
- **What makes a later move cheap — build these in now:**
  - The API base URL is never baked into anything a listener keeps. Feed URLs, share links
    and email links all use `concert.wyxr.org` paths that Vercel rewrites to the API, so
    the API can change hosts without breaking a single subscribed calendar.
  - Email already runs on SES, so it does not move at all.
  - The WordPress shortcode takes `api_base` as an attribute — one setting to change.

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

1. Session storage: first-party cookie through Vercel (recommended) or bearer token.
2. Gabe is available whenever Phase 4 gets close. **To do then:** write him a short brief
   (or a ready-to-run prompt) for the `list="<handle>"` shortcode change, once the
   `/api/v1/users/<handle>/events` route exists and its response shape is final.

## Effort summary

| Phase | Work | Days |
|---|---|---|
| 0 | Domain move (separate plan) | — |
| 1 | Follow venue / neighborhood, filtered feeds | 3–4 |
| 2 | Accounts, saves, personal feed, archive, individual admin sign-in | 8–10 |
| 3 | Reminders, digest, cancellation alerts | 4–5 |
| 4 | Public pages, DJ picks, wyxr.org shortcode, social sharing | 6–7 |
| 5 | Year-end recap | 2–3 |

About five to six weeks of build in total. Each phase ships on its own.
