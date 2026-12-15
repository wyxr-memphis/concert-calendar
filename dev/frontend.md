# Frontend Internals (`docs/index.html`)

> Tripwires live in `CLAUDE.md`. This file is the detail behind them.

`docs/index.html` is **fully self-contained** — all CSS in one `<style>` block, all JS in one
`<script>` block at the bottom. No build step, no bundler, no separate CSS/JS files for the
public calendar. Admin pages have their own JS files under `docs/admin/`, and share one
stylesheet, `docs/admin/admin.css` (inks → roles → parts, the same tokens as the public page
plus the admin-only `--ok` status role; see "Admin" in `DESIGN.md`). Admin markup still has
inline `style=""` attributes for layout; their colours must be `var(--role)`, never hex, and a
form field's look comes from `admin.css`, so don't put border/padding/background inline on one.

## Structure

- CSS custom properties at `:root` in three layers (inks → roles → parts) — see
  [Style framework](#style-framework) below and `DESIGN.md`
- Subscribe modal: `#subscribeModal`, card class `.subscribe-modal-card` (paper surface, 2px red
  keyline, `--r-l` corners, `--scrim` overlay) — **reuse these patterns for any new modal**
- Event Detail Modal: `#eventModal` — opened by clicking any `[data-event-id]` element
- All JS lives inside one IIFE `(function() { 'use strict'; ... })()` after the markup
- Icons are an inline SVG sprite (`<svg class="icon-sprite">`, symbols `i-*`) at the top of
  `<body>`; in JS use the `icon(name, extraClass)` helper. No emoji or text glyphs as icons.
- Events are fetched from the **production Render API** at runtime — static, not server-rendered
- `allEvents` holds all fetched events; `eventsById` (`{id: event}`) is built in `showEvents()`
- Event rows use `data-event-id` + event delegation on `#eventList` (no per-row listeners)

## Style framework

The redesign (November 2026) replaced the dark WYXR-slate theme with one drawn from the
Concert Calendar logo. `DESIGN.md` is the full reference (palette, type ramp, components,
rules); `.impeccable/design.json` is its machine-readable sidecar. This is the working summary.

**Three layers, all in the `:root` block of the page's one `<style>`:**

| Layer | What | Rule |
|---|---|---|
| **Inks** `--ink-*` | The nine raw colours sampled from the logo (cream, cream-deep, paper, white, red, brick, marigold, oxblood, umber) | Nothing outside `:root` reads an ink |
| **Roles** | What a value is *for*: `--ground`, `--ground-sunk`, `--surface`, `--field`, `--text`, `--text-soft`, `--accent`, `--accent-text`, `--on-accent`, `--lit`, `--on-lit`, `--line`, `--rule`, `--focus`, `--scrim`, `--band`/`--on-band`, `--bright`; fonts `--font-display/-head/-body`; space `--s-1..8`; shape `--keyline`, `--r-s/m/l/pill`, `--tap`; motion `--ease-out`, `--t-fast/med/slow`; layout `--gutter`, `--rail-w`, `--leaf-col`, `--time-col`, `--bar-h`; `--z-*` | Components read only roles. To re-theme, change the role → ink mapping |
| **Parts** | The components, in page order | Add a part with existing roles before adding a role |

**The rules that are easy to break:**

- **Marigold (`--lit`) means "lit"** — a WYXR pick, the active filter, the marquee bulbs, a
  month-grid day with a pick, the fund-drive meter. Don't use it as a general accent.
- **Red under 24px is `--accent-text` (brick), never `--accent`.** Red on cream is 3.79:1: fine
  for fills, keylines and large display type, a WCAG failure for small text. Text on red is
  white (`--on-accent`); text on marigold is oxblood (`--on-lit`). Red on marigold is 2.75:1 —
  never put one on the other.
- **Flat ink.** No drop shadows, no gradient fills. The only `radial-gradient`s are hard-stop
  stamps and masks (marquee bulbs, ticket notches, leaf binding holes).
- **Fonts.** Inter for body/UI, Anybody for headings and act names (`font-stretch: 82%`).
  Irregardless (Adobe Fonts kit `tns0tde`, weight axis 300–800) is a poster face: the lockup
  words, leaf month/day, the marquee date — nothing else, and never body copy. Its weight is
  state: a day's leaf numeral rests at 400 and goes to 800 while that day is stuck at the top
  (`.day-section.is-current`).
- ⛔ **Buinton (the script in "Memphis", "Tonight", "See you at the show") is licensed for
  desktop use only.** It is never a webfont and the `.otf` must never be committed (the repo is
  public). The script exists only as outlined SVG words in `docs/brand/word-*.svg`. A new
  script word needs the designer, or `dev/brand/build_brand_assets.py --buinton <path>` on a
  machine that holds the licence.
- **The other public pages copy the ink + role block by hand** (`docs/submit.html`,
  `src/generate_html.py` → `thisweek.html`, `backend/event_page.py` → `/e/<id>`). Change an ink
  in `docs/index.html` and change it there too. `/e/<id>` has no Typekit and no JS (its CSP
  forbids both), so it uses Anybody + Inter only.

**Layout.** Phone-first, one column. From 1024px (`desktopMq`) a left rail (logo, month grid,
search, neighborhoods) and a stage capped at 880px, each day's tear-off leaf in its own sticky
column. From 1680px (`wideMq`) the event detail docks as a third column — see below.

**The sticky filter bar and `--bar-h`.** On a phone, day headings stick directly under the
filter bar, so CSS needs the bar's height: `syncBarHeight()` writes `--bar-h` (a
`ResizeObserver` keeps it current). Scrolling down *tucks* the chip row out of the stuck bar
(`.filter-bar.is-tucked`); it is clipped with `clip-path`, not removed, so nothing below the
bar moves. Any scroll up, focus inside the bar, an active neighborhood, the open month grid or
open search untucks it. If you add something to the bar, check `chipsHeight()` still measures
"everything under the month row".

**Jump to a day.** The month label is a toggle that opens a month grid (`renderMonthGrid`);
a day with shows is a button that scrolls to `#day-YYYY-MM-DD`. Open by default in the desktop
rail, closed on a phone. Fires GA `jump_to_date`.

**Brand assets** live in `docs/brand/` and are generated, not hand-edited:
`dev/brand/build_brand_assets.py` cuts `logo.svg`, `mascot.svg`, `note.svg`, `star.svg`,
`docs/favicon.svg` and the script words from the designer's Figma export
(`dev/brand/concert-calendar-logo.figma.svg`); `dev/brand/rasterize.sh` makes `og-image.png`,
`apple-touch-icon.png` and `favicon-32.png` with headless Chromium. ⚠️ `vercel.json` caches
images as immutable for 30 days — a changed asset needs a new filename or a `?v=` on every tag
that loads it.

## The three escaping helpers

Picking the wrong one is a live XSS bug. All three are near the bottom of the script.

| Helper | Use for | Why not the others |
|---|---|---|
| `esc()` | text **between tags** only | Sets `textContent` and reads `innerHTML` back, which encodes `&`, `<`, `>` but **leaves quotes** — so it does not terminate a quoted attribute |
| `escAttr()` | any value going into a **quoted attribute** | 136 of ~3100 event titles contain a quote character, so `esc()` in an attribute breaks on real data, not just on attacks |
| `safeUrl()` | any value reaching **`href` / `src`** | Escaping does not stop a `javascript:` URL. Scraper ticket URLs and OCR'd image URLs are untrusted. No-op for `http(s):`, returns `""` otherwise |

Compose them: `escAttr(safeUrl(cldImg(ev.image_url, 600)))`.

**Never strip markup with the detached-`innerHTML` idiom.** Assigning to `innerHTML` on a
detached div and reading `textContent` back looks safe because a detached element does not run
`<script>` — but the parser still **builds the nodes**, so `<img src=x onerror=…>` fires
immediately. Use `DOMParser` (its documents have no browsing context). This was a real sink in
`_buildCalendarData`, found only by driving the page in a browser.

`scripts/test_escaping.mjs` **extracts the helper sources from the shipped files** rather than
copying them, so it fails if the implementation regresses, and it asserts no attribute site
reverts to `esc()`.

## Event Detail Modal

- `openEventModal(eventId, triggerEl)` / `closeEventModal(method)` — module-scope functions
- `_buildCalendarData(ev)` — builds Google Calendar URL, Outlook.com URL, and Apple `.ics` Blob
- GA4: fires `modal_open`, `modal_close`, `add_to_calendar`, `external_link_click`, `share_event`,
  `share_story`
  (the page also fires `neighborhood_select` on chip clicks and `search` on settled queries;
  there are two synced search boxes — sticky filter bar and below the event list — and
  `search_location` says which one was typed into. Full table in `dev/sponsors-and-analytics.md`)
- One markup, three presentations: a bottom sheet under 1024px, a right drawer with a scrim
  from 1024px, and from 1680px a **docked, non-modal** third column (`syncModalMode()` sets
  `aria-modal="false"`, drops the scroll lock and the focus trap; the list stays live and the
  open row carries `.is-open`). `.detail-empty` fills the docked column before a show is opened.
- Accessibility: `role="dialog"`, `aria-modal`, focus trap (sheet/drawer only), focus returns
  to the trigger row, Escape closes in every mode
- The flyer image is letterboxed (`object-fit: contain`), never cropped — it is often the only
  place the whole bill is written down
- `_parseEventStartTime()` mirrors `time_format.parse_start_time` — see `dev/database.md`
  for why the two must agree. Defaults: 8 PM start, 3 hour duration, `America/Chicago` via
  `Intl.DateTimeFormat` `shortOffset` for Outlook ISO strings.

## Story card (Share to story)

The modal's **Share to story** button makes a 1080x1920 PNG of one show and hands it to the
phone's share sheet, where Instagram, TikTok and Facebook are all targets. Everything is
client-side: `renderStoryCard(ev)` draws on a canvas, `openStorySheet()` / `closeStorySheet()`
run the preview sheet (`#storyModal`, the subscribe card's classes, `--z-story` so it sits over
the event detail). Covered by `scripts/test_story_share_browser.py`.

**What the web cannot do, so don't try again:**

- **Open Instagram's story composer directly.** Music apps do that with the native
  `instagram-stories://` scheme, a pasteboard payload and a Meta App ID. A page has only the
  Web Share API: `navigator.share({ files })` opens the system sheet, and the visitor picks
  Instagram there. One implementation therefore covers every network.
- **Attach a link to a story.** The link sticker is added by hand. A tracked link to the show is
  copied to the clipboard in the same tap, the sheet says so, and the site's address is printed
  on the card.

**Two layouts.** With a flyer: the flyer whole (contained, never cropped) on a paper card, over
a blurred and darkened copy of itself, the mascot and "WYXR's Concert Calendar" above. Without one, or
when the flyer cannot be used: the logo lockup on cream and the date as a tear-off leaf.
`#storyPreview[data-layout]` says which one was drawn.

Things that will break it if changed carelessly:

- **`navigator.share()` must run straight from a tap** (Safari enforces it). Rendering waits on
  an image and fonts, so the first tap opens the sheet and draws; the second tap, on a button
  that already holds the `File`, shares. Don't collapse the two, and don't `await` anything
  before `navigator.share` in that handler — the clipboard write is deliberately not awaited.
- **The share payload is `{ files }` and nothing else.** With `text` or `url` beside it several
  apps, Instagram among them, keep the text and drop the image.
- **The flyer loads with `crossOrigin = 'anonymous'`.** Without CORS approval its pixels taint
  the canvas and `toBlob` throws. Cloudinary sends the header for what it serves; if that
  fails the raw source is tried, and if the host refuses, the poster layout is drawn. A
  tainted canvas stays tainted, so the poster always gets a fresh one.
- **The blur is a downscale, not `ctx.filter`** — Safari does not implement it. The flyer is
  drawn 27px wide and scaled back up.
- **Canvas takes `font-stretch` as a keyword only** (`semi-condensed`, `ultra-condensed`), not
  the percentages the CSS uses. Fonts are awaited with `document.fonts.load` under a 2.5s cap;
  a face that will not load falls through to the next in the stack.
- **Colours are read from the roles with `getComputedStyle`** — still no hex in the script.
- **`cldImg(src, 1080)` is a new derived asset per shared show.** It is only requested when
  someone opens the sheet. Don't pre-render cards for every row.
- **Text reaches the card through `fillText` and the preview through `img.alt` / `img.src`
  properties**, never an HTML string, so a scraped title is inert.
- **Escape and Tab are handled in the capture phase and stopped there**, because the event
  modal underneath listens for both on `document` and would close itself or steal focus.
  Closing the event modal (or Back) closes the sheet with it; the sheet never touches history.
- **In-app browsers (Instagram's, Facebook's) have no file sharing.** There the sheet shows
  only Save image, and the preview is a real `<img>` so press-and-hold can save it.
- **The copied link is `/?utm_source=story&utm_medium=social&utm_campaign=share_to_story&utm_content=<id>#event=<id>`,
  not `/e/<id>`.** The permalink page's CSP forbids all script, so it has no GA4 and a tap
  from a story would go uncounted; the calendar page reads the `utm_` parameters by itself.
  Copy link still copies `/e/<id>`, because that one has to unfurl. The cost: a link to a
  show that has since passed lands on the calendar with nothing open, where `/e/<id>` would
  say so.
- `/e/<id>` has no button: its CSP forbids all script.

## Listen live (credit strip)

The credit strip puts the WYXR and Where's the Music Memphis links at the left and a
**Listen live** toggle (`#listenLiveBtn`) at the right; body's dock `padding-right` keeps it
clear of the docked detail panel. What's on air shows only in a tooltip (`#nowPlaying`, a
`position: fixed` sibling of the strip) that follows the cursor over the button, or sits
under it on keyboard focus. Set up in `initListenLive()`.

- **Stream:** the same StreamGuys AAC stream as the Listen Live button on wyxr.org. One
  `Audio` element, created on the first click with `preload = 'none'`, so a visit that never
  presses play opens no stream. Pausing drops the `src`, so the next play is live rather than
  wherever the buffer stopped.
- **Now playing:** `nowplaying.wyxr.org/recent-tracks.json` (repo
  `spinitron-now-playing-bridge`), polled every 30s only while the tab is visible. The tooltip shows
  the song and artist when `nowPlaying` is set, then `On air: <show> with <DJ>`. The DJ comes
  from `onAir.hosts`; shows logged under the station's own `WYXR` Spinitron account carry no
  DJ name, so those read `On air: <show>` alone. `DJ: Staff` only when no show is scheduled.
  Feed fields are untrusted: **`textContent` only.**
- **CSP:** the stream host is in `media-src` and the feed host in `connect-src` (`vercel.json`).
  If either host moves (the Lightsail consolidation), change both the URL in the page and the
  CSP, then re-run `scripts/test_security_headers.py`.
- **Button state** follows the audio element's own `play`, `pause` and `ended` events, so a
  pause from headphones, the lock screen or a dropped stream shows on the button too.
- **GA4:** fires `listen_live` once per press, on the first `playing` event (audio really
  started), never for a press whose stream fails. `event_label: 'concert_calendar'` tells it
  apart from wyxr.org's header button (`event_label: 'header'`).

## Deep links

The page keeps the URL in step with the modal. Three distinct paths, all covered by
`scripts/test_deeplink_browser.py`:

| How the modal opened | What closing it must do |
|---|---|
| clicked a row (we pushed an entry) | `history.back()` — and the browser's Back must close the modal |
| clicked another row while docked (≥1680px) | nothing extra: opening `replaceState`s our existing entry, so a session of browsing is still **one** entry to pop |
| loaded straight onto `#event=…` | `replaceState` to strip the hash **in place**; `back()` would leave the site |
| a Back/Forward navigation | neither push nor pop — `_emSuppressHistory` guards it, or Back becomes an inescapable loop |

`syncModalToHash()` runs at the end of `showEvents()`, because `eventsById` does not exist any
earlier. The modal's **Copy link** button copies the `/e/<id>` permalink, not `location.href` —
the hash URL does not unfurl.

## Admin mode on the public page

A logged-in admin can toggle **WYXR Pick** (`events.is_featured`) from the public calendar:
a `☆ Mark as WYXR Pick` button in the event modal and a ★ on every row. Public visitors see
none of it — the markup is byte-identical to before unless `adminMode` is true. Covered by
`scripts/test_pick_toggle_browser.py`.

The modal also gets an **Edit event** link beside the pick button, to
`/admin/edit.html?id=<id>&return=public`. The editor honours only the literal `return=public`
(never a URL from the query, so no open redirect): Save goes to `/#event=<id>`, which reopens
the show; Cancel and Back point there too; Deactivate goes to `/`. Before redirecting it
removes `wyxr_events_cache`, or the stale-while-revalidate cache would paint the old version
first. The link has its own class, `.event-modal-btn-edit`, **not** `.event-modal-btn-admin`:
`syncAdminButton()` and the test's strict locator both expect exactly one element with that
class. `dropAdminMode()` removes both.

**How the page knows.** `/admin/` shares this origin, so a tab that logged in carries
`sessionStorage.admin_token`. Other tabs don't (`sessionStorage` is per-tab), so
`admin-common.js` also writes a non-secret `localStorage.wyxr_admin_hint = '1'` whenever it
stores a token and removes it whenever it clears one (`login.html` and the revoke-sessions
path do the same). At script start the page evaluates `_adminMaybe` synchronously from those
two keys. **If neither is set, no admin request is made at all** — anonymous visitors must
never pay a `/api/admin/me` round-trip (or wake Render) for this. If one is set,
`detectAdminMode()` sends one credentialed `GET /api/admin/me`: 200 → admin mode on and the
echoed token is stored for this tab; 401/403 → token and hint cleared, page stays anonymous;
network error → hint left alone (a cold start is not a logout).

Safari/Firefox block the cross-site cookie, so there a *new* tab can't hydrate and shows no
controls until you visit `/admin/` in that tab. Same limitation the admin UI already has.

Things that will break it if changed carelessly:

- **A 401 never redirects.** This is the public page; `dropAdminMode()` removes the controls
  in place and shows a notice. Don't reuse `AdminAPI.apiJSON`, which redirects to the login.
- **`fetchFreshEvents` busts the HTTP cache whenever `_adminMaybe` is true.** `/api/events` is
  `max-age=120`; without this, a reload within two minutes of a toggle re-renders the stale
  copy and the star visibly reverts. It has to be the synchronous pre-check, not `adminMode`,
  because `/me` resolves after the first fetch has already gone out.
- **`togglePick()` writes through to `wyxr_events_cache`** on the optimistic apply *and* on
  the revert, so a reload shows the same state the admin just saw.
- **It never calls `openEventModal`/`closeEventModal` or touches history.** Badges are
  re-rendered in place via `renderModalBadges(ev)`. After `renderEvents()` rebuilds the rows,
  `_emLastFocused` is re-pointed at the new row, or closing the modal would focus a detached
  node and drop focus to `<body>`.
- **The row star sits inside `li[role=button]`.** The delegated click handler must check
  `[data-pick-toggle]` first and stop; the keydown handler must return for it, or Enter on the
  star also opens the modal (`closest()` walks up to the row).
- **`rowStar()` interpolates only `e.id` and `e.title`, both through `escAttr`.** It is the
  one piece of admin-only HTML built as a string; keep it that way.

## Cloudinary URL handling

`cldImg()` must handle three URL shapes — see `dev/images.md`.

## Admin event list — the hover preview card (`docs/admin/index.html`)

Hovering a row in Admin → Events shows the whole event record in a floating card, so an
editor scanning the list does not have to open the edit page to see the details. Everything
it shows is already in the browser — `/api/admin/events` is a `SELECT *` — so the card costs
no extra request.

Things that will break it if changed carelessly:

- **It renders eleven scraper- and OCR-sourced fields into the admin origin.** That is the
  same origin holding `sessionStorage.admin_token`, and the origin where interpolated API
  key names were once a live stored-XSS vector (see `dev/security.md`). Every value goes
  through `esc()`, and the thumbnail through `escAttr(safeUrl(...))`.
- **Test the safe value, not the raw one, before emitting the `<img>`.** `safeUrl()` collapses
  a `javascript:` URL to `''`, and `src=""` resolves back to the admin page itself — which
  renders a broken-image box rather than nothing.
- **`hcThumb()` only splices a transform into URLs we already host.** Fetch-wrapping a remote
  scraper image would bill a derived Cloudinary asset for every row an editor happens to hover
  past — a far higher rate than the public page's per-view cost. See `dev/images.md`.
- **The card is `pointer-events: none`.** It tracks the cursor, so anything that makes it
  hit-testable will steal the row click that opens the edit page.
- **Listeners are delegated once on the `tbody`**, guarded by `dataset.hoverWired` —
  `renderTable()` replaces the rows on every filter, search keystroke, and page change, and
  per-row listeners would pile up.
- **Hover is disabled under `(hover: none)`.** iOS synthesizes a `mouseover` on tap, which
  would flash the card over the row at the moment you meant to open it.

`scripts/test_admin_hover_browser.py` drives all of this in Chromium against an event whose
every field is an attack payload.
