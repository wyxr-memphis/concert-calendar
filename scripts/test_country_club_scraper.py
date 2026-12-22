#!/usr/bin/env python3
"""Regression tests for The Country Club scraper.

Offline — no database, no network. ``get_with_retry`` is stubbed with the markup
countryclub901.com served on 2026-12-22, with dates moved into the scrape window.

What these protect:
  * start times: the site stamps Central time as UTC, so 20:00+00:00 is 8 PM;
  * the spotlight and list cards are both read, and a repeat is collapsed;
  * past events still on the homepage are filtered, not reported as breakage;
  * ticket link and poster come from the event page, and a failed event page
    keeps the event;
  * the private Memphis Country Club is not mistaken for this venue.
"""

import json
import os
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost/unused")

import requests  # noqa: E402
from src.config import VENUES, START_DATE, normalize_venue_name  # noqa: E402
from src.sources import venue_scrapers as vs  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    if cond:
        print(f"  PASS {name}")
    else:
        print(f"  FAIL {name} {detail}")
        FAILURES.append(name)


VENUE = VENUES["country_club"]
HOME = VENUE["calendar_url"]
BASE = "https://countryclub901.com/events/"
TIX = "https://901tix.ticketsauce.com/e/cowboy-mouth"
POSTER = "https://countryclub901.com/wp-content/uploads/2026/12/cowboy-mouth-poster3.jpg"
SOON = START_DATE + timedelta(days=10)
PAST = START_DATE - timedelta(days=30)


def spotlight(title, slug, day, clock="20:00:00"):
    return (f'<section class="tccev tccev--spotlight"><div class="tccev__inner">'
            f'<a class="tccev__poster" href="{BASE}{slug}/"><img src="x.webp"/></a>'
            f'<h2 class="tccev__name"><a href="{BASE}{slug}/">{title}</a></h2>'
            f'<p class="tccev__performers">The {title}</p><p class="tccev__when">'
            f'<time datetime="{day}T{clock}+00:00">x</time><span>8 PM</span></p>'
            f'</div></section>')


def listed(title, slug, day, clock="20:00:00"):
    return (f'<li class="tccev__event"><a class="tccev__link" href="{BASE}{slug}/">'
            f'<time class="tccev__date" datetime="{day}T{clock}+00:00">x</time>'
            f'<h3 class="tccev__name">{title}</h3></a></li>')


def detail(status="EventScheduled", offers=True):
    graph = {"@context": "https://schema.org", "@graph": [{"@type": "WebPage"}]}
    event = {"@type": "Event", "name": "Cowboy Mouth", "image": [POSTER],
             "eventStatus": f"https://schema.org/{status}",
             "location": {"@type": "Place", "name": "countryclub901.com"},
             "offers": [{"@type": "Offer", "price": "20.00", "url": TIX}] if offers else []}
    return "".join(f'<script type="application/ld+json">{json.dumps(d)}</script>'
                   for d in (graph, event))


class FakeResp:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        if self.text is None:
            raise requests.exceptions.HTTPError("500 Server Error")


def run(home, page=None):
    """Drive the real dispatcher; returns (result, event pages requested)."""
    fetched = []

    def fake(url, **_):
        if url == HOME:
            return FakeResp(home)
        fetched.append(url)
        return FakeResp(page)

    real = vs.get_with_retry
    vs.get_with_retry = fake
    try:
        return vs._scrape_venue("country_club", VENUE), fetched
    finally:
        vs.get_with_retry = real


print("Homepage as served: past spotlight, one upcoming show")
res, fetched = run(spotlight("Neon Mooners", "neon-mooners", PAST)
                   + listed("Cowboy Mouth", "cowboy-mouth", SOON), detail())
check("one event kept, one filtered",
      len(res.events) == 1 and res.events_found == 2 and res.events_filtered == 1)
check("no error reported", res.success and not res.error_message, res.error_message)
e = res.events[0]
check("title, venue, date",
      (e.artist, e.venue, e.date) == ("Cowboy Mouth", "The Country Club", SOON))
check("20:00+00:00 is 8 PM, not converted from UTC", e.time == "8 PM", e.time)
check("ticket link from the event page", e.url == TIX, e.url)
check("poster from the event page", e.image_url == POSTER, e.image_url)
check("source tag", e.source == "scraper:the_country_club", e.source)
check("past event's page is not fetched", fetched == [BASE + "cowboy-mouth/"], fetched)

print("Card variations")
res, _ = run(spotlight("Cowboy Mouth", "cowboy-mouth", SOON)
             + listed("Cowboy Mouth", "cowboy-mouth", SOON), detail())
check("spotlight repeated in the list is one event", len(res.events) == 1)
res, _ = run(listed("Late Show", "late", SOON, "21:30:00"), detail())
check("minutes and late start keep the date",
      (res.events[0].time, res.events[0].date) == ("9:30 PM", SOON))
res, _ = run(listed("TBA", "tba", SOON, "00:00:00"), detail())
check("midnight means no time", res.events[0].time is None, res.events[0].time)

print("Event page problems")
res, _ = run(listed("Cowboy Mouth", "cowboy-mouth", SOON), None)
check("failed event page keeps the event, linked to the venue's page",
      res.success and len(res.events) == 1 and res.events[0].url == BASE + "cowboy-mouth/")
res, _ = run(listed("Cowboy Mouth", "cowboy-mouth", SOON), detail(offers=False))
check("no ticket offer falls back to the event page",
      res.events[0].url == BASE + "cowboy-mouth/")
res, _ = run(listed("Cowboy Mouth", "cowboy-mouth", SOON), detail("EventCancelled"))
check("cancelled show dropped", not res.events and res.events_filtered == 1)

print("Broken homepage")
res, _ = run("<main></main>")
check("no cards is reported", res.events_found == 0 and bool(res.error_message))
res, _ = run(None)
check("HTTP error fails the source", not res.success)

print("Venue identity")
check("alias resolves", normalize_venue_name("Country Club 901") == "The Country Club")
check("Memphis Country Club is a different place",
      normalize_venue_name("Memphis Country Club") == "Memphis Country Club",
      normalize_venue_name("Memphis Country Club"))

if FAILURES:
    print(f"\nFAILED: {len(FAILURES)} check(s)")
    sys.exit(1)
print("\nAll Country Club scraper checks passed")
