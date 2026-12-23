#!/usr/bin/env python3
"""Regression tests for event identity: date, title and venue normalization.

These three functions together produce ``events.dedup_key`` — the persisted
identity of an event — so a silent change in any of them corrupts dedup for
every row it touches. Each test below pins a bug that actually shipped:

  * parse_date_text dropped Jan-Mar shows from every December build, because a
    year-less "Jan 15" resolved to the current year and then failed the
    START_DATE window filter.
  * normalize_text stripped noise words without word boundaries, eating the
    insides of real names ("Tourist" -> "ist", "Toliver" -> "to r",
    "afternoon" -> "a ernoon", "drafts" -> "dra s").
  * normalize_venue_name matched aliases as bidirectional substrings, rewriting
    unrelated venues to the wrong canonical name ("Live" -> Graceland
    Soundstage, "Nashoba Valley Ski Area" -> Nashoba).

Runs offline — no database, no network.

Usage:
    python scripts/test_normalization.py
"""
import os
import sys
from datetime import date
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.config import normalize_venue_name, is_music_event  # noqa: E402
from src.date_utils import parse_date_text, parse_weekday, resolve_printed_date, resolve_yearless_date  # noqa: E402
from src.models import normalize_text  # noqa: E402
from src.sources.artifacts import _parse_vision_event, compose_show_title  # noqa: E402
from src.normalize import _artists_match  # noqa: E402
from src.time_format import (  # noqa: E402
    format_event_time,
    format_time_of_day,
    strftime_nopad,
)

FAILURES = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}" + (f"  — {detail}" if detail else ""))
    if not cond:
        FAILURES.append(label)


def eq(label, got, want):
    check(label, got == want, f"got {got!r}, want {want!r}" if got != want else "")


# ---------------------------------------------------------------------------
# 1.1  Year rollover
# ---------------------------------------------------------------------------

def test_december_build_keeps_january_shows():
    """The bug: a December build parsed "Jan 15" as *this* January and dropped it."""
    dec = date(2026, 12, 15)
    for text in ("Jan 15", "January 15", "1/15", "Wed Jan 15"):
        eq(f"December build: {text!r} -> next January",
           parse_date_text(text, dec), date(2027, 1, 15))
    eq("December build: 'Mar 3' -> next March",
       parse_date_text("Mar 3", dec), date(2027, 3, 3))


def test_near_dates_are_not_pushed_a_year_out():
    """A listing a few days stale must stay put, not jump 12 months."""
    dec = date(2026, 12, 15)
    eq("same month, days earlier, stays in current year",
       parse_date_text("Dec 2", dec), date(2026, 12, 2))
    eq("later this month stays in current year",
       parse_date_text("Dec 20", dec), date(2026, 12, 20))


def test_explicit_years_are_respected():
    dec = date(2026, 12, 15)
    eq("explicit year wins (abbrev month)",
       parse_date_text("Feb 12, 2026", dec), date(2026, 2, 12))
    eq("explicit year wins (ISO)",
       parse_date_text("2026-03-05", dec), date(2026, 3, 5))
    eq("explicit year wins (slashes)",
       parse_date_text("12/20/2026", date(2026, 6, 15)), date(2026, 12, 20))


def test_unparseable_and_impossible_dates():
    eq("junk returns None", parse_date_text("garbage", date(2026, 12, 15)), None)
    eq("empty returns None", parse_date_text("", date(2026, 12, 15)), None)
    eq("Feb 29 resolves to the leap year",
       resolve_yearless_date(2, 29, date(2027, 12, 1)), date(2028, 2, 29))


def test_admin_import_shares_the_rule():
    """backend/app.py's _normalize_date_iso must not re-implement the old bug."""
    os.environ.setdefault("ADMIN_PASSWORD", "test-only")
    import backend.app as app_mod

    today = date.today()
    got = app_mod._normalize_date_iso("Jan 15")
    check("admin import resolves a year-less date", got is not None, f"got {got!r}")
    if got:
        parsed = date.fromisoformat(got)
        check("admin import never lands in the past",
              parsed >= today, f"{parsed} < {today}")


# ---------------------------------------------------------------------------
# 1.2  Title normalization
# ---------------------------------------------------------------------------

def test_noise_words_only_strip_as_whole_words():
    """Every one of these was corrupted by the un-bounded strip regex."""
    for title, want in [
        ("Tourist", "tourist"),
        ("Showcase Showdown", "showcase showdown"),
        ("Olive Branch Boys", "olive branch boys"),
        ("Don Toliver: Octane", "don toliver octane"),
        ("An Afternoon in Havana", "an afternoon in havana"),
        ("Crafts & Drafts", "crafts drafts"),
        ("Blue Shift Ensemble", "blue shift ensemble"),
        ("Freakshow Open Stage", "freakshow open stage"),
        ("Mudshow", "mudshow"),
        ("PGA Tour: Masters Tournament", "pga masters tournament"),
        ("Greensky Afterparty", "greensky afterparty"),
        ("Loftys Comets", "loftys comets"),
    ]:
        eq(f"whole-word strip: {title!r}", normalize_text(title), want)


def test_noise_words_still_strip_when_standalone():
    """The feature the regex was there for must keep working."""
    eq("trailing 'Live' is dropped", normalize_text("The Beatles - Live"), "beatles")
    eq("'feat.' is dropped", normalize_text("Band feat. Guest"), "band guest")
    eq("'Presents' is dropped", normalize_text("Artist Presents Something"),
       "artist something")
    eq("bracketed room is dropped", normalize_text("Band [Small Room-Downstairs]"), "band")


def test_noise_strip_never_empties_a_title():
    """An event actually called "Live" must not normalize to the empty string."""
    for title in ("Live", "Show", "Concert", "Tour"):
        eq(f"{title!r} survives", normalize_text(title), title.lower())


# ---------------------------------------------------------------------------
# 1.3  One show, one title (Vision multi-act bills)
# ---------------------------------------------------------------------------

_MDR = ["General Labor", "Missed Dunks at Summer League", "Carry Ripple"]


def test_multi_act_bill_becomes_one_title():
    """A flyer for one night is one event; the acts ride in the title."""
    eq("named show lists its acts",
       compose_show_title("MDR Showcase", _MDR),
       "MDR Showcase: General Labor, Missed Dunks at Summer League, Carry Ripple")
    eq("unnamed bill is headliner w/ support",
       compose_show_title("", _MDR),
       "General Labor w/ Missed Dunks at Summer League, Carry Ripple")
    eq("single act is just the act", compose_show_title("", ["General Labor"]), "General Labor")
    eq("name with no acts is just the name", compose_show_title("MDR Showcase", []), "MDR Showcase")
    eq("name repeated as the only act is not doubled",
       compose_show_title("MDR Showcase", ["MDR Showcase"]), "MDR Showcase")
    eq("blanks and repeats are dropped",
       compose_show_title("", [" A ", "", "a", None, "B"]), "A w/ B")
    eq("a string lineup is accepted", compose_show_title("", "Solo Act"), "Solo Act")
    eq("nothing in, nothing out", compose_show_title(None, None), "")


def test_printed_date_uses_the_weekday():
    dec = date(2026, 12, 22)
    r = lambda *a: resolve_printed_date(*a, dec)  # noqa: E731
    eq("no year, no weekday: next January", r("1/23", "", ""), (date(2027, 1, 23), None))
    eq("weekday fits the coming date", r("1/23", "", "Saturday"), (date(2027, 1, 23), None))
    eq("weekday fits last year: old flyer", r("JAN 23RD", "", "FRIDAY"), (date(2026, 1, 23), "last_year"))
    eq("weekday fits neither", r("1/23", "", "Tue"), (date(2027, 1, 23), "weekday_mismatch"))
    eq("a guessed year is discarded", r("1/23/2026", "", "Sat"), (date(2027, 1, 23), None))
    eq("a printed year wins", r("1/23", "2027", "Friday"), (date(2027, 1, 23), "weekday_mismatch"))
    eq("two-digit printed year", r("1/23", "'27", ""), (date(2027, 1, 23), None))
    eq("this month still resolves", r("12/31", "", "Thursday"), (date(2026, 12, 31), None))
    eq("unreadable date", r("soon", "", "Friday"), (None, None))
    for text, want in (("Thurs", 3), ("Tues.", 1), ("Saturdays", 5), ("Wed", 2),
                       ("Fri & Sat", None), ("Jan 23", None), ("March 3", None), ("", None)):
        eq(f"weekday {text!r}", parse_weekday(text), want)

    ev = _parse_vision_event({"artists": ["A"], "venue": "Hi Tone", "date": "10/17/2026",
                              "weekday": "Saturday"}, Path("f.png"))
    eq("reply without a year key keeps the date's own year", ev.date, date(2026, 10, 17))


def test_vision_parser_builds_the_joined_title():
    src = Path("flyer.png")
    ev = _parse_vision_event(
        {"event_name": "MDR Showcase", "artists": _MDR,
         "venue": "The Green Room at Crosstown", "date": "10/17/2026", "time": "7 PM"},
        src,
    )
    check("current schema parses", ev is not None)
    eq("title is joined", ev.artist,
       "MDR Showcase: General Labor, Missed Dunks at Summer League, Carry Ripple")
    eq("lineup is kept for the per-act dup check", ev.lineup, _MDR)
    eq("event_name is kept", ev.event_name, "MDR Showcase")
    eq("date parsed", ev.date, date(2026, 10, 17))

    legacy = _parse_vision_event({"artist": "Legacy Band", "venue": "Hi Tone",
                                  "date": "10/17/2026"}, src)
    check("legacy single-artist reply still parses", legacy is not None)
    eq("legacy title", legacy.artist, "Legacy Band")

    check("no acts and no name is dropped",
          _parse_vision_event({"event_name": "", "artists": [], "date": "10/17/2026"}, src) is None)


def test_joined_titles_survive_dedup_normalization():
    """The separators must not mangle the dedup key: ':' and '/' become spaces,
    and the whole-word noise strip must leave 'showcase' alone."""
    eq("named show key",
       normalize_text("MDR Showcase: General Labor, Carry Ripple"),
       "mdr showcase general labor carry ripple")
    eq("w/ is harmless", normalize_text("General Labor w/ Carry Ripple"),
       "general labor w carry ripple")


# ---------------------------------------------------------------------------
# 1.2 (related)  Fuzzy artist matching
# ---------------------------------------------------------------------------

def test_placeholder_titles_do_not_swallow_real_acts():
    check("'Live Music' does not match a named act",
          not _artists_match("Live Music", "Memphis Music Collective"))
    check("'TBA' does not match a named act",
          not _artists_match("TBA", "Some Real Band"))
    check("identical placeholders still match",
          _artists_match("Live Music", "Live Music"))


def test_real_acts_still_match():
    check("guest-list suffix still matches",
          _artists_match("Lucero", "Lucero with special guests"))
    check("'Live' suffix still matches", _artists_match("Demola", "Demola Live"))
    check("spacing difference still matches", _artists_match("Slamhound", "Slam Hound"))
    check("distinct acts do not match",
          not _artists_match("The Beatles", "The Rolling Stones"))
    check("substring must land on a word boundary",
          not _artists_match("music", "musical youth"))


# ---------------------------------------------------------------------------
# 1.3  Venue canonicalization
# ---------------------------------------------------------------------------

def test_loose_names_are_not_rewritten():
    """Each of these was silently rewritten to an unrelated venue."""
    for name in ("Live", "Nashoba Valley Ski Area", "Bside Bistro",
                 "Some Brand New Venue"):
        eq(f"passes through: {name!r}", normalize_venue_name(name), name)


def test_known_venues_still_canonicalize():
    for name, want in [
        ("Hi-Tone", "Hi Tone"),
        ("hi tone café", "Hi Tone"),
        ("Hi-Tone Cafe, Memphis, TN", "Hi Tone"),
        ("Huey's (Midtown)", "Huey's"),
        ("Hueys (Downtown)", "Huey's"),
        ("Huey’s", "Huey's"),                       # curly apostrophe
        ("Grind City Amp", "Grind City Amphitheater"),
        ("Halloran Centre at The Orpheum", "Orpheum Theatre"),
        ("The Green Room at Crosstown Arts", "Crosstown Arts"),
        ("FedEx Forum", "FedExForum"),
        ("B.B. King's Blues Club", "B.B. King's Blues Club"),
        ("A Foreigners Journey To Boston LIVE @ Minglewood Hall Memphis",
         "Minglewood Hall"),
        ("WYXR Stereo Sessions / MEMPHO Listening Lab", "Memphis Listening Lab"),
        ("Memphis Listening Lab at Crosstown Concourse", "Memphis Listening Lab"),
        ("Crosstown Concourse", "Crosstown Arts"),
    ]:
        eq(f"canonicalizes: {name!r}", normalize_venue_name(name), want)


def test_listening_sessions_count_as_music():
    # Memphis Listening Lab bills record playback, not acts: none of these
    # carries a genre word, so a music filter would otherwise drop them all.
    for title in ["HiFi Friday", "Hi-Fi Friday with DJ Kid Kut",
                  "WYXR Stereo Sessions: KWICK", "Stereo Sessions: Wanda Lott",
                  "Gunter Gaupp Listening Session", "Album Listening Party"]:
        eq(f"is music: {title!r}", is_music_event(title), True)
    eq("non-music still excluded", is_music_event("Trivia Night"), False)


def test_empty_venue_is_safe():
    eq("empty string", normalize_venue_name(""), "")
    eq("None", normalize_venue_name(None), "")


# ---------------------------------------------------------------------------
# 1.11  Portable strftime
# ---------------------------------------------------------------------------

def test_nopad_matches_platform_strftime():
    """%-d / %-I are a glibc extension; the helper must reproduce them exactly.

    Render runs glibc, so the existing output is the contract. This box is
    Linux too, which makes a direct comparison possible — the point of the
    helper is that the same strings come out on macOS and Windows, where the
    native codes are unsupported.
    """
    from datetime import datetime

    formats = ["%-I:%M %p", "%A, %B %-d", "%a %b %-d", "%B %-d, %Y",
               "%A, %B %-d, %Y", "%-m/%-d", "%-H:%M", "%Y-%m-%d"]
    moments = [
        datetime(2026, 1, 1, 0, 0),
        datetime(2026, 8, 3, 12, 0),
        datetime(2026, 8, 13, 19, 30),
        datetime(2026, 12, 31, 23, 59),
        datetime(2026, 3, 9, 9, 5),
    ]
    for moment in moments:
        for fmt in formats:
            eq(f"{moment:%Y-%m-%d %H:%M} {fmt!r}",
               strftime_nopad(moment, fmt), moment.strftime(fmt))


def test_nopad_literal_percent():
    from datetime import date as _date
    eq("%% stays a literal percent",
       strftime_nopad(_date(2026, 8, 3), "100%% on %-d"), "100% on 3")


def test_event_time_formatting():
    """The time string used on every event row and in the RSS feed."""
    from datetime import datetime
    for hour, minute, want in [
        (19, 0, "7 PM"), (19, 30, "7:30 PM"), (12, 0, "12 PM"),
        (0, 0, "12 AM"), (0, 30, "12:30 AM"), (10, 0, "10 AM"),
        (9, 5, "9:05 AM"), (23, 59, "11:59 PM"),
    ]:
        eq(f"{hour:02d}:{minute:02d}",
           format_event_time(datetime(2026, 8, 3, hour, minute)), want)


def test_submitted_time_formatting():
    """A submitted time never reaches a human as a 24-hour clock value.

    ``<input type="time">`` posts "19:30"; psycopg2 returns a ``time``. Both
    the Slack review notification and the event created on approval must read
    "7:30 PM". The morning cases are the point of not reusing
    ``parse_start_time`` here — it would read "07:30" as the evening.
    """
    from datetime import time as _time
    for value, want in [
        ("19:30", "7:30 PM"), ("19:30:00", "7:30 PM"), ("20:00", "8 PM"),
        ("07:30", "7:30 AM"), ("00:00", "12 AM"), ("12:00", "12 PM"),
        ("00:15", "12:15 AM"), ("23:59", "11:59 PM"),
        (_time(19, 30), "7:30 PM"), (_time(20, 0), "8 PM"),
        # Not a clock value: passed through rather than mangled.
        ("7:30 PM", "7:30 PM"), ("doors at 8", "doors at 8"), ("25:00", "25:00"),
        (None, ""), ("", ""),
    ]:
        eq(f"submitted {value!r}", format_time_of_day(value), want)


def main():
    print("Normalization regression tests (offline)")
    for fn in (
        test_december_build_keeps_january_shows,
        test_near_dates_are_not_pushed_a_year_out,
        test_explicit_years_are_respected,
        test_unparseable_and_impossible_dates,
        test_admin_import_shares_the_rule,
        test_noise_words_only_strip_as_whole_words,
        test_noise_words_still_strip_when_standalone,
        test_noise_strip_never_empties_a_title,
        test_multi_act_bill_becomes_one_title,
        test_printed_date_uses_the_weekday,
        test_vision_parser_builds_the_joined_title,
        test_joined_titles_survive_dedup_normalization,
        test_placeholder_titles_do_not_swallow_real_acts,
        test_real_acts_still_match,
        test_loose_names_are_not_rewritten,
        test_known_venues_still_canonicalize,
        test_listening_sessions_count_as_music,
        test_empty_venue_is_safe,
        test_nopad_matches_platform_strftime,
        test_nopad_literal_percent,
        test_event_time_formatting,
        test_submitted_time_formatting,
    ):
        fn()

    print()
    if FAILURES:
        print(f"FAILED ({len(FAILURES)}): " + ", ".join(FAILURES))
        return 1
    print("All normalization regression tests passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
