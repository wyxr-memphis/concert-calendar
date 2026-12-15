# Feature Requests — WYXR Memphis Concert Calendar

Planning doc for upcoming features.

---

## Pending Fixes & New Sources

### New Venues to Add
- **Beale Street venues** — Blues City Cafe, Rum Boogie Cafe, Silky O'Sullivan's, Alfred's on Beale (nightly live music, not currently tracked)
- **Loflin Yard** — live music events, not currently tracked
- **Wiseacre Brewing** — hosts live music, not currently tracked
- **The Halloran Centre** — currently an Orpheum alias but has its own event calendar

### Venues to Research
- **DKDC** — currently marked as manual_only (Instagram), explore alternatives
- **B-Side** — currently marked as manual_only (socials), explore alternatives

---

## Completed

- ~~Share to story~~ — 2026-12-03: the event modal makes a branded 9:16 story card (flyer layout or date-leaf poster) and hands it to the phone's share sheet for Instagram, TikTok and Facebook; the permalink is copied for a link sticker. See `dev/frontend.md` ("Story card")
- ~~Edit / Delete Events~~ — Full admin CRUD via PostgreSQL + Flask API
- ~~Star / Feature Events~~ — Featured toggle, gold border + "WYXR Pick" badge
- ~~Import Transparency~~ — Scraper dashboard with status cards, run logs, trigger build
- ~~HTML Entity Decoding~~ — `html.unescape()` on all text after collection
- ~~HTTP Retry Logic~~ — `get_with_retry()` with 2 retries, 3s backoff
- ~~Date Parsing Consolidation~~ — Shared `date_utils.parse_date_text()`
- ~~Naive Timestamp Fix~~ — `datetime.now(ZoneInfo("UTC"))`
- ~~Interactive Calendar~~ — 6-month lookahead, month navigation, text search, neighborhood chip filtering
- ~~Neighborhood Filtering~~ — Venues table with neighborhood mapping, admin UI management, merge duplicates
- ~~Extended Date Range~~ — Venue scrapers use 6-month range (SCRAPER_END_DATE) for interactive calendar
- ~~Nashoba Live~~ — Added with Elfsight scraper
- ~~Lafayette's Music Room~~ — Switched from broken generic to Elfsight scraper
- ~~Growlers~~ — Custom SeeTickets scraper at 901growlers.com
- ~~Graceland Soundstage~~ — Custom Wix scraper at gracelandlive.com/shows
- ~~Per-Source Scraper Status~~ — Expandable cards with run history, DB event counts, build timeline (moved from public page to admin)
- ~~B.B. King's~~ — manual_only again 2026-10-28: the rebuilt Webflow site has no dated calendar (house bands only); `bbkings` parser deleted
- ~~Cloudflare proxy fallback~~ — 2026-10-28: `get_with_retry` refetches a Cloudflare-blocked response through ScraperAPI; Hotel Pontotoc re-enabled via `requires_proxy`
- ~~Eventim waiting room~~ — 2026-10-28: `_eventim_get` polls through Cloudflare's queue instead of giving up (Hernando's was dark 39 of 40 builds)
- ~~Landers Center 406~~ — 2026-10-28: `plain_user_agent` per-venue header set; parser reports non-music count
- ~~Lafayette's / Nashoba~~ — 2026-10-28: Elfsight API read directly, no venue-page fetch (removed a 1-in-5 Cloudflare 403)
- ~~Crosstown Brewing Co.~~ — closed; removed 2026-10-28
- ~~Overton Park Shell~~ — Custom Squarespace scraper (`_parse_overton_shell()` in venue_scrapers.py)
- ~~Email Signup / Mailchimp (#17)~~ — "📧 Subscribe" button in header opens dark modal with Mailchimp iframe form (wyxr.us19.list-manage.com). sessionStorage tracks signed-up state.
- ~~Event Submission Form (#18)~~ — `/submit.html` public form + `POST /api/submissions` endpoint + admin review queue. Optional flyer upload (2026-07-30): the browser downscales to 1600px, the server re-encodes and holds the bytes in Postgres, and the image reaches Cloudinary **only on approval** — so anonymous submissions can't consume the free-tier quota. Rate limited to 5/hour per hashed IP. Optional doors time, ticket link, ticket price, and genre (2026-10-02) — carried onto the event on approve.
- ~~Sponsor Callout (#19)~~ — Inline promo cards between day sections + Calendar Sponsor banner above event list. Full admin UI in Sponsors tab. DB tables: `sponsors`, `calendar_sponsor`.
- ~~iCal / webcal Subscribe Feed~~ — `docs/calendar.ics` (180-day window), generated each build by `src/generate_ics.py`, advertised as `webcal://concert-calendar.wyxr.org/calendar.ics`. UTC instants (no VTIMEZONE), UIDs shared with the modal's per-event export.
- ~~Per-Event Deep Links + OG Unfurls~~ — `#event=<id>` opens a show's modal (Back closes it); `/e/<id>` is a server-rendered permalink page with per-event `og:` tags and `MusicEvent` JSON-LD, proxied through Vercel to Render. "Copy link" button in the modal.
- ~~Fund Drive Mode~~ — Admin → Sponsors → Fund Drive toggles a date-bounded banner under the header with the live fund-drive percent (read from wyxr.org's public thermometer endpoint, cached 60 s with last-good fallback) and a Donate button. Settings in `admin_settings.pledge_drive`; no new tables. (2026-09-12)
- ~~Pick toggle on the public calendar~~ — A logged-in admin sees `☆ Mark as WYXR Pick` in the event modal and a ★ on every row of the public page; optimistic update with write-through to the local cache, reverts on failure, audit-logged like the admin star. Same `PATCH /api/admin/events/<id>/featured` route. Anonymous visitors make no admin request. (2026-10-02)
- ~~SEO Basics~~ — `MusicEvent` JSON-LD on `thisweek.html` (server-rendered, so crawlable), `WebSite`/`RadioStation` on the homepage plus a client-injected `ItemList`, `sitemap.xml` + `robots.txt`, `<link rel="alternate">` feed discovery, `<h1>` and a skip link.

---

## 3. Custom Domain

**Status: ✅ Implemented** — calendar lives at `concert-calendar.wyxr.org`.

### Planned: move to `concert.wyxr.org`

**Status: 📋 Planned, not scheduled** (written 2026-12-13). Nothing below has been done.
The outside-the-repo settings (Vercel, Render, DNS) were not inspected when this was
written — confirm each one before relying on it.

**Why it is low effort:** the API hostname (`concert-calendar-api.onrender.com`) does not
change, the CSP in `vercel.json` uses `'self'`, and RSS item GUIDs carry no domain. The work
is one DNS record, two dashboard settings, and ~45 hardcoded references in ~15 source files.
The other ~1,400 hits for the old name are generated files (`feed.xml`, `sitemap.xml`,
`calendar.ics`, `picks.xml`) that the next build rewrites.

**The old domain stays attached to Vercel indefinitely**, as a 308 redirect. Existing
`webcal://` subscribers, RSS readers, shared `/e/<id>` links and printed material all keep
pointing at it.

#### ⛔ Do not rename these two

- **ICS UID domain** — `UID_DOMAIN` in `src/generate_ics.py` and the matching template string
  in `docs/index.html` (`wyxr-event-<id>@concert-calendar.wyxr.org`). Calendar apps key on
  UID, so changing it duplicates every event for every subscriber. It is an identifier, not
  a link; it keeps the old name permanently. A blanket find-and-replace will hit it.
- **RSS namespace URI** — `WYXR_NS` in `src/generate_rss.py`. Also an identifier; changing it
  can break anything parsing the feed's custom tags.

#### Step 1 — before the cutover (outside the repo)

1. **DNS:** add a `concert` CNAME pointing at Vercel, wherever `wyxr.org` DNS is managed.
2. **Vercel:** add `concert.wyxr.org` to the project and wait for the certificate. Leave
   `concert-calendar.wyxr.org` as primary for now.
3. **Render:** add `https://concert.wyxr.org` to the `ALLOWED_ORIGINS` env var, **alongside**
   the old origin. Miss this and the new domain loads with no events and admin breaks (CORS).
4. Check: `https://concert.wyxr.org/` shows events, admin login works, `/e/<id>` renders.

#### Step 2 — the code change (one PR)

- **Site base constants:** `SITE_BASE` in `src/generate_html.py`, `src/generate_rss.py`,
  `src/generate_ics.py`, `src/generate_sitemap.py`; `DEFAULT_SITE_BASE` in
  `backend/event_page.py`; the `SITE_BASE_URL` default in `backend/app.py`; `SITE_ORIGIN` in
  `docs/index.html`. Worth pulling the four generator copies into one constant in
  `src/config.py` while here.
- **Page metadata:** canonical, `og:url`, `og:image`, `twitter:image` and JSON-LD in
  `docs/index.html`, `docs/submit.html` and the `thisweek` template in
  `src/generate_html.py`; the `Sitemap:` line in `docs/robots.txt` (generated by
  `generate_sitemap.py`).
- **Links:** the `webcal://` subscribe link in `docs/index.html` (currently inside the
  commented-out footer markup), the `<docs>` and sponsor fallback links in `src/generate_rss.py`, the Slack
  `admin_url` and the API-key error message in `backend/app.py`.
- **Smaller items:** the scraper User-Agent strings in `src/sources/venue_scrapers.py` (four
  copies), `FRONTEND_URL` in `scripts/nightly_health_check.py`, and fixtures in
  `scripts/test_ics_feed.py`, `test_event_page.py`, `test_deeplink_browser.py`,
  `test_story_share_browser.py`. The UID assertion in `test_ics_feed.py` keeps the old name.
- **Docs:** `CLAUDE.md`, `README.md`, `dev/feeds-and-seo.md`, `dev/slack-pipeline.md`,
  `dev/images.md`, and §3 above.
- If `SITE_BASE_URL` is set on Render, update it there too.

Run `./test_before_push.sh` (expect `26/26`) and `scripts/test_security_headers.py`.

#### Step 3 — cutover

1. Merge, trigger a build, wait for it to finish.
2. **Vercel:** make `concert.wyxr.org` primary and set `concert-calendar.wyxr.org` to
   redirect to it.
3. Verify with `curl -I` (no `-L`): the old domain 308s for `/`, `/thisweek`, `/e/<id>`,
   `/feed.xml` and `/calendar.ics`; the new `sitemap.xml` and canonical tags name the new
   domain; a `/e/<id>` link unfurls in Slack.

#### Step 4 — afterwards

- **Google:** add the new property in Search Console, submit the new sitemap, file a Change
  of Address. Check the GA4 stream is not filtered by hostname.
- **Everywhere else the URL lives:** wyxr.org links, the Slack app config, Mailchimp
  templates, social bios, printed material. The redirect covers what gets missed.
- **The wyxr.org WordPress theme hardcodes the old name** (found 2026-12-15): repo
  `wyxr-memphis/wyxr-wp-nitro`, `wp-content/themes/wyxr/shortcodes/concert_calendar.php` —
  the "generic link" list and the homepage picks block's links. Update it in that repo.
- Leave the old origin in `ALLOWED_ORIGINS` until nothing is served from it directly.

#### Known costs

- Some calendar clients follow redirects poorly, so a few `webcal://` subscribers may need to
  re-subscribe. This is the main reason the old domain is never removed.
- Search rankings may wobble for a few weeks while Google re-indexes, and previews for
  already-shared `/e/<id>` links will re-scrape.

---

## Follows, Listener Accounts, Saved Shows & DJ Picks

**Status: 📋 Planned, not started** (written 2026-12-15). Full spec:
[`dev/spec-accounts-and-follows.md`](dev/spec-accounts-and-follows.md).

⛔ **The move to `concert.wyxr.org` (§3 above) comes first** — feed URLs, share links and the
email sending domain all bake in the hostname.

Five phases, each shippable alone: (1) follow a venue or neighborhood with no login, plus
filtered calendar feeds; (2) magic-link accounts, saved shows, a personal feed and an
archive — DJs and staff first; (3) reminders, a weekly digest and admin-confirmed
cancellation alerts; (4) opt-in public pages, DJ picks on wyxr.org show pages and sharing to
Instagram; (5) a
year-end recap. WYXR Picks (`is_featured`) is unchanged.

---

## 9. Venue Link Enhancement

**Problem:** Venue names in the event listing don't link to the venue's own calendar. Users who want to see a venue's full schedule have no way to navigate there.

**Implementation:**
- Venue `calendar_url` data already exists in `config.py`
- Pass venue URL map to `generate_html.py`
- Render venue as a separate `<a>` tag when a venue URL is known

**Effort:** Low-Medium

---

## 11. JSON-LD Parser Consolidation

**Problem:** Two near-identical JSON-LD event parsers exist in `venue_scrapers.py` (`_try_jsonld` / `_jsonld_to_event`) and `artifacts.py` (`_parse_jsonld_event`). Bugs fixed in one copy aren't fixed in the other.

**Fix:** Create shared `src/jsonld_utils.py` with `parse_jsonld_events(soup) -> List[Event]`.

**Effort:** Medium

---

## 14. Genre / Category Tags

**Problem:** All events look the same — a jazz show and a punk show are indistinguishable.

**Implementation:**
- `genre` field already exists in the `events` DB table (schema.sql) but is not in the Python `Event` model or UI
- Add `genre` to the `Event` dataclass and `db.py` queries
- Extract from Ticketmaster API classification data
- Infer from MUSIC_KEYWORDS matches
- Display as colored tag/pill

**Effort:** Medium

---

## 15. Price / Ticket Info

**Problem:** Users can't tell free shows from $50+ shows without clicking through.

**Implementation:**
- `ticket_price` field already exists in the `events` DB table (schema.sql) but is not in the Python `Event` model or UI
- Add `ticket_price` to the `Event` dataclass and `db.py` queries
- Extract from Ticketmaster `priceRanges` field
- Display as "Free", "$10", "$15-25" etc.

**Effort:** Medium

---

## 16. Event Deduplication Improvements

**Problem:** Events from multiple sources (Ticketmaster, scrapers, artifacts, admin) often describe the same show. Near-duplicates slip through — e.g., "Dale Watson" vs "Dale Watson & His Lone Stars". Artifact imports via Claude Vision are especially prone to creating duplicates.

**Implementation:**
- Fuzzy matching on artist names (token overlap or Levenshtein)
- Check artifact imports against existing DB events for same date+venue before inserting
- Admin UI: surface potential duplicates for manual merge/dismiss

**Effort:** Medium

**Status update (2026-08-20):** largely addressed. Event identity is now the shared
`compute_dedup_key` (`src/models.py`), stored as a column and enforced by the partial unique
index `idx_events_dedup_key`, with every dedup path canonicalizing the venue through the DB
`venues` table. What remains of this item is the *fuzzy* half — near-duplicate artist names
("Dale Watson" vs "Dale Watson & His Lone Stars") and an admin UI to review them.

**Status update (2026-10-04): imports now update a duplicate instead of dropping it.** The
Slack flyer flow, Admin → Import → Confirm and Submission Approve all run
`find_fuzzy_duplicate` and fill the existing row's *blank* fields (image, time, ticket link,
price, description) via `enrich_event` — fill-only, `source` untouched, manual rows included.
The Slack reply gained 🔄 "existing events updated" and ℹ️ "already on the calendar" sections.
See `dev/database.md` → "Fill-only enrichment on import". Follow-ups:
- `POST /api/admin/events` (Edit & Approve) still returns the existing row silently on a
  `dedup_key` collision — give it the same merge treatment.
- The Vision prompt extracts only title/venue/date/time, so a Slack merge can add an image and
  a time but never a price, doors time or description. Extending the prompt would let a gig
  poster fill those too.
- A joined bill title ("Foxy Brown Live: The Memphis Edition: Foxy Brown") still scores below
  the 0.8 fuzzy bar against a lone Ticketmaster "Foxy Brown" row; that remains the ⚠️ per-act
  warning rather than a merge. (Two shared acts *do* merge since the same-day follow-up below;
  one shared act is deliberately not enough, so a lone-act Ticketmaster row stays a warning.)

**Follow-up (2026-10-04, same day):** the first live test missed — a show's own poster named
it differently from the venue's month schedule (titles scored 0.53), and an earlier upload had
been filed under "38104 Bar DKDC". `find_fuzzy_duplicate` now also matches on a **shared bill**
(≥ 2 acts in common, from the Vision `lineup` or `split_title_acts`) and compares venues by
**containment after `clean_venue_text`** strips zip codes and street addresses; Vision venues
are cleaned the same way before storage. See `dev/database.md` → "Fill-only enrichment on import".

---

## New Since the Roadmap

Pulled from [`REVIEW.md`](REVIEW.md) — the August 2026 full-codebase review, which carries a
per-item status layer and the detailed reasoning behind these (venue-by-venue scraper
approach in its §5, Instagram feasibility in its §6). Still pending:

- **New venues** — Lamplighter Lounge and Young Avenue Deli. Neither is in `src/config.py`
  or `_SEED_VENUES`; Lamplighter already has rows in the DB from Slack uploads but no
  scraper, so its coverage depends on someone photographing a flyer.
  ⚠️ **Railgarten and Black Lodge are permanently closed** (confirmed 2026-08-20) — do not
  add them. `REVIEW.md` §5 recommended both before they closed. Neither has any events or a
  `venues` row in the database, so nothing needs cleaning up.
- **"Tonight" Slack post** — the bot already has `chat:write` in the channel; a morning
  message listing tonight's shows. Highest value per line of code.
- **Weekly email digest** — Mailchimp audience and this-week data both exist.
- **Instagram posts ingestion** — ⛔ **abandoned 2026-08-27** (tested, then dropped).
  The Meta app exists and its token authenticates, but `business_discovery` returns
  `(#10) Application does not have permission for this action` for every account, our own
  included. It needs **Advanced Access** to `instagram_basic`, which only Meta App Review
  grants — and review expects a per-user OAuth consent flow this tool does not have.
  Dropped because the Slack screenshot pipeline already covers these venues: this would
  have removed a DJ's screenshot step, not added a capability. See `REVIEW.md` §6 for the
  full finding, and `scripts/check_instagram_access.py` to re-test in one command if Meta's
  policy changes. Stories were never automatable either.
- **Remaining security-audit items (issue #15)** — security headers (no CSP/HSTS/
  X-Frame-Options), `app.run(debug=True)`, magic-byte MIME validation, Slack webhook
  processing when the signing secret is unset.
- **Embeddable widget** for wyxr.org; **visual unification** of `thisweek.html` with the
  slate palette; **accessibility** beyond the h1/skip-link pass.

---

## Priority

| # | Feature | Effort | Value | Status |
|---|---------|--------|-------|--------|
| 9 | Venue link enhancement | Low-Med | Medium | Pending |
| 11 | JSON-LD parser consolidation | Medium | Medium | Pending — code quality |
| 14 | Genre / category tags | Medium | Medium | Pending |
| 15 | Price / ticket info | Medium | Medium | Pending |
| 16 | Fuzzy near-duplicate merge UI | Medium | Medium | Pending — exact dedup shipped |
| 3 | Move to `concert.wyxr.org` | Low | Medium | Planned — not scheduled |
| — | Follows, accounts, saved shows, DJ picks | High | High | Planned — after the domain move; see `dev/spec-accounts-and-follows.md` |
| — | New venues (Lamplighter, Young Ave Deli) | Medium | High | Pending |
| — | "Tonight" Slack post | Low | Medium | Pending |
| — | iCal subscribe feed | Low-Med | High | ✅ Shipped 2026-08-20 |
| — | Per-event deep links + OG unfurls | Medium | High | ✅ Shipped 2026-08-20 |
| — | SEO basics (JSON-LD, sitemap, feed links) | Low | High | ✅ Shipped 2026-08-20 |
