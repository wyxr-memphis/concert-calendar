#!/usr/bin/env python3
"""Regression tests for the Gigwell scraper (Tin Roof Memphis).

Offline — no database, no network. ``get_with_retry`` is stubbed with gigs
shaped like api.gigwell.com's on 2026-12-26, moved into the scrape window.

What these protect:
  * UTC start times become Central ones, on the Central date;
  * basketball nights are filtered, DJ and cover-band nights are not;
  * the profile's capitalization wins only for the same name;
  * an empty feed and an HTTP error are both reported.
"""

import os
import sys
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost/unused")

import requests  # noqa: E402
from src.config import VENUES, START_DATE, SCRAPER_END_DATE, normalize_venue_name  # noqa: E402
from src.sources import venue_scrapers as vs  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'} {name} {'' if cond else detail}")
    if not cond:
        FAILURES.append(name)


VENUE = VENUES["tin_roof"]
SOON = START_DATE + timedelta(days=10)
TIX = "https://tickets.lineleap.com/e/f4kkWuPLc0xb5dGhRUgj"


def gig(title, day=SOON, clock=time(22, 30), ticket=None):
    start = datetime.combine(day, clock, ZoneInfo("America/Chicago")).astimezone(timezone.utc)
    return {"artistTitle": title, "artists": [title], "ticketUrl": ticket, "rsvpUrl": "",
            "startDateTime": start.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "eventTimeZone": "America/Chicago"}


class FakeResp:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        if self.payload is None:
            raise requests.exceptions.HTTPError("500 Server Error")

    def json(self):
        return self.payload


def run(gigs, profiles=()):
    """Drive the real dispatcher; returns (result, query params sent)."""
    sent = {}

    def fake(url, params=None, **_):
        sent.update(params or {})
        return FakeResp(None if gigs is None
                        else {"results": gigs, "profiles": [{"title": p} for p in profiles]})

    real = vs.get_with_retry
    vs.get_with_retry = fake
    try:
        return vs._scrape_venue("tin_roof", VENUE), sent
    finally:
        vs.get_with_retry = real


print("Listings")
res, sent = run([gig("Rodell Mccord", clock=time(19, 0)), gig("DJ Bori"), gig("Last Call Legend"),
                 gig("New Year's Eve", clock=time(18, 0), ticket=TIX),
                 gig("Grizzles Home Game Mondays", clock=time(16, 0))],
                ["Rodell McCord", "Airro Mac"])
by = {e.artist: e for e in res.events}
check("basketball night filtered, the rest kept",
      set(by) == {"Rodell McCord", "DJ Bori", "Last Call Legend", "New Year's Eve"}, set(by))
check("counts", (res.events_found, res.events_filtered) == (5, 1))
check("no error reported", res.success and not res.error_message, res.error_message)
check("10:30 PM Central stays on its own date",
      (by["DJ Bori"].time, by["DJ Bori"].date) == ("10:30 PM", SOON))
check("ticket link used", by["New Year's Eve"].url == TIX)
check("no ticket link falls back to the calendar page",
      by["DJ Bori"].url == VENUE["calendar_url"])
check("venue and source tag",
      (by["DJ Bori"].venue, by["DJ Bori"].source)
      == ("Tin Roof Memphis", "scraper:tin_roof_memphis"), by["DJ Bori"].source)
check("asks for this venue's agency only", sent.get("agencies") == "315643", sent)

print("Edges")
res, _ = run([gig("Early", START_DATE - timedelta(days=1)), gig("Last Night", SCRAPER_END_DATE),
              gig("Later", SCRAPER_END_DATE + timedelta(days=1))])
check("window applied to Central dates", [e.artist for e in res.events] == ["Last Night"])
res, _ = run([gig("Bad", ticket="javascript:alert(1)")])
check("non-http ticket link refused", res.events[0].url == VENUE["calendar_url"])
res, _ = run([{"artistTitle": "No Date", "startDateTime": None}, gig("Good")])
check("one malformed gig does not lose the rest", [e.artist for e in res.events] == ["Good"])
res, _ = run([gig("Grizzles Home Game Mondays")])
check("all-filtered feed is not breakage", res.success and not res.error_message)
res, _ = run([])
check("empty feed is reported", bool(res.error_message))
res, _ = run(None)
check("HTTP error fails the source", not res.success)

print("Venue identity")
check("alias resolves", normalize_venue_name("Tin Roof") == "Tin Roof Memphis",
      normalize_venue_name("Tin Roof"))

if FAILURES:
    print(f"\nFAILED: {len(FAILURES)} check(s)")
    sys.exit(1)
print("\nAll Gigwell scraper checks passed")
