"""Portable strftime for no-padding format codes, plus the shared time parser.

``%-d`` / ``%-I`` (day and hour without a leading zero) are a glibc extension.
They work on Render, which is Linux, and they are what the codebase has always
used — but they are not portable: BSD libc, which macOS uses, and the Windows
CRT do not accept them. On Windows the equivalent is ``%#d``, and there is no
spelling that works everywhere.

Rather than hand-build every string, ``strftime_nopad`` expands just the
no-padding codes itself and hands the rest to the platform's strftime. Call
sites keep their original format strings.

    strftime_nopad(dt, "%A, %B %-d")   -> "Monday, August 3"
    strftime_nopad(dt, "%-I:%M %p")    -> "7:30 PM"
"""

import re
from datetime import datetime, timedelta

# Each entry renders the field with no padding. Values are always digits, so
# substituting them into the format string cannot introduce a new directive.
_NOPAD_CODES = {
    "d": lambda t: str(t.day),
    "m": lambda t: str(t.month),
    "y": lambda t: str(t.year % 100),
    "H": lambda t: str(t.hour),
    "I": lambda t: str(t.hour % 12 or 12),
    "M": lambda t: str(t.minute),
    "S": lambda t: str(t.second),
    "j": lambda t: str(t.timetuple().tm_yday),
}


def strftime_nopad(value, fmt: str) -> str:
    """Like value.strftime(fmt), but %-<code> works on every platform.

    `value` may be a date or a datetime; time-of-day codes naturally require a
    datetime. Unknown directives are passed through to strftime untouched, so
    this stays a drop-in replacement.
    """
    out = []
    i = 0
    while i < len(fmt):
        if fmt[i] != "%":
            out.append(fmt[i])
            i += 1
            continue

        nxt = fmt[i + 1:i + 2]
        if nxt == "%":
            out.append("%%")
            i += 2
            continue

        code = fmt[i + 2:i + 3]
        if nxt == "-" and code in _NOPAD_CODES:
            out.append(_NOPAD_CODES[code](value))
            i += 3
            continue

        # Any other directive (including an unrecognised %-X) goes through as-is.
        out.append(fmt[i:i + 2])
        i += 2

    return value.strftime("".join(out))


def format_event_time(value) -> str:
    """The calendar's canonical time-of-day string: "7 PM", "7:30 PM".

    Twelve-hour, no leading zero, and a whole hour drops its ":00". This exact
    incantation was repeated at eleven call sites across the scrapers and the
    backend; they all delegate here now.
    """
    return strftime_nopad(value, "%-I:%M %p").replace(":00 ", " ")


# Applied when an event has no parseable start time. These mirror the values
# the event modal's calendar buttons use in docs/index.html — the iCalendar
# feed, the event permalink page and the modal must never disagree about when a
# show is. The duration is a drawing aid for calendar apps only; structured data
# goes through ``schema_end_date``, which never estimates.
DEFAULT_START_HOUR = 20
DEFAULT_DURATION_HOURS = 3


_TIME_TOKEN = re.compile(
    r"(?<![\d:])(\d{1,2})(?::(\d{2}))?(?::\d{2})?\s*(a\.?\s?m\.?|p\.?\s?m\.?)?(?!\d)",
    re.IGNORECASE,
)
# Words that say a time is NOT when the music starts.
_PRE_LABEL = re.compile(r"\b(doors?|sign[\s-]?ups?)\b", re.IGNORECASE)
# Words that say a time IS when the music starts.
_MAIN_LABEL = re.compile(
    r"\b(show|music|bands?|performances?|mic|sets?|starts?|concert|live)\b", re.IGNORECASE
)
# "7 PM (doors)" / "6 PM doors": a label written after the time.
_PRE_SUFFIX = re.compile(r"^\s*\(?\s*doors?(?:\s+open)?\s*\)?\s*(?:$|[,;|])", re.IGNORECASE)
_RANGE_JOIN = re.compile(r"^\s*(?:-|\u2013|\u2014|to|til+|until|thru|through)\s*$", re.IGNORECASE)
_RANGE_OPEN_END = re.compile(
    r"^\s*(?:-|\u2013|\u2014|to|til+|until)\s*(late|close)\b", re.IGNORECASE
)
_SEPARATORS = ",;|(/"
_SHORT_WORDS_MAX = 12


class TidyTime(tuple):
    """What a free-text start time says, split into parts.

    ``start``  the one clock time to show for the show ("9 PM"), or None
    ``doors``  doors time ("8:30 PM"), or None
    ``until``  end of a range ("6 PM", "late", "close"), or None
    ``label``  a short word written instead of a time ("Late", "Early")
    ``note``   anything else worth keeping ("Sign-up 7:30 PM", "Doors at dusk")
    ``start_hm`` / ``doors_hm``  (hour, minute) on a 24-hour clock
    """

    __slots__ = ()
    _fields = ("start", "doors", "until", "label", "note", "start_hm", "doors_hm")

    def __new__(cls, start=None, doors=None, until=None, label=None, note=None,
                start_hm=None, doors_hm=None):
        return tuple.__new__(cls, (start, doors, until, label, note, start_hm, doors_hm))

    start = property(lambda self: self[0])
    doors = property(lambda self: self[1])
    until = property(lambda self: self[2])
    label = property(lambda self: self[3])
    note = property(lambda self: self[4])
    start_hm = property(lambda self: self[5])
    doors_hm = property(lambda self: self[6])


def _clock(hour: int, minute: int) -> str:
    meridiem = "AM" if hour < 12 else "PM"
    h12 = hour % 12 or 12
    return f"{h12} {meridiem}" if minute == 0 else f"{h12}:{minute:02d} {meridiem}"


def _to_24(hour, meridiem):
    if meridiem == "am":
        return 0 if hour == 12 else hour
    if meridiem == "pm":
        return hour if hour == 12 else hour + 12
    # No meridiem: a bare number on a concert listing is the evening.
    return hour + 12 if hour < 12 else hour


def tidy_start_time(value) -> TidyTime:
    """Read a free-text start time into one clean show time plus its extras.

    Scrapers, flyer reads and community submissions hand us text like
    "Doors 8:30 PM, Music at 9 PM", "4-6pm", "8 PM (Doors 7:30 PM)" or
    "9 PM - Late". The calendar shows one short time per row, so:

    - when doors and the music are both given, the music/show time wins and
      the doors time is kept as ``doors``;
    - a range starts at its first time ("4-6pm" is 4 PM, ending 6 PM), and a
      start written without am/pm takes the end's ("4-6pm") unless that would
      put the start after the end ("11-2pm" is 11 AM);
    - a lone doors time ("Doors @ 7", "7 PM (doors)") is kept as ``doors``
      with no ``start``;
    - a time with no am/pm is the evening, as ``parse_start_time`` always has.

    Mirrors ``_tidyStartTime`` in ``docs/index.html``; keep the two in step.
    """
    if not value:
        return TidyTime()
    text = str(value).replace("\u202f", " ").replace("\u00a0", " ").strip()
    if not text:
        return TidyTime()

    tokens = []
    for m in _TIME_TOKEN.finditer(text):
        hour = int(m.group(1))
        minute = int(m.group(2) or 0)
        mer = (m.group(3) or "").lower().replace(".", "").replace(" ", "") or None
        if minute > 59 or hour > 23 or (mer and not 1 <= hour <= 12):
            continue
        tokens.append({"h": hour, "m": minute, "mer": mer, "s": m.start(), "e": m.end(),
                       "kind": None, "end_of": None, "range_end": None, "open_end": None})

    if not tokens:
        words = text.strip(" .")
        if words and len(words) <= _SHORT_WORDS_MAX:
            return TidyTime(label=words[0].upper() + words[1:])
        return TidyTime(note=text)

    # Labels and ranges.
    for i, tok in enumerate(tokens):
        prev_end = tokens[i - 1]["e"] if i else 0
        before = text[prev_end:tok["s"]]
        cut = max(before.rfind(c) for c in _SEPARATORS)
        lead = before[cut + 1:] if cut >= 0 else before
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        after = text[tok["e"]:nxt["s"] if nxt else len(text)]

        if i and tokens[i - 1]["range_end"] is tok:
            continue
        pre = _PRE_LABEL.search(lead)
        if pre:
            tok["kind"] = "signup" if pre.group(1).lower().startswith("sign") else "doors"
        elif _MAIN_LABEL.search(lead):
            tok["kind"] = "main"
        elif _PRE_SUFFIX.match(text[tok["e"]:]):
            tok["kind"] = "doors"

        if nxt is not None and _RANGE_JOIN.match(after):
            tok["range_end"] = nxt
            nxt["end_of"] = tok
        else:
            open_end = _RANGE_OPEN_END.match(after)
            if open_end:
                tok["open_end"] = open_end.group(1).lower()

    # Hours on a 24-hour clock.
    for tok in tokens:
        if tok["end_of"] is not None:
            continue
        end = tok["range_end"]
        mer = tok["mer"]
        if mer is None and end is not None and end["mer"]:
            mer = end["mer"]
            start24 = _to_24(tok["h"], mer)
            end24 = _to_24(end["h"], end["mer"])
            if start24 * 60 + tok["m"] > end24 * 60 + end["m"]:
                mer = "am" if mer == "pm" else "pm"
        tok["h24"] = _to_24(tok["h"], mer)
        if end is not None:
            e24 = _to_24(end["h"], end["mer"])
            if end["mer"] is None and e24 * 60 + end["m"] <= tok["h24"] * 60 + tok["m"]:
                e24 = (e24 + 12) % 24
            end["h24"] = e24

    heads = [t for t in tokens if t["end_of"] is None]
    main = next((t for t in heads if t["kind"] == "main"), None) \
        or next((t for t in heads if t["kind"] is None), None)
    doors = next((t for t in heads if t["kind"] == "doors"), None)
    signup = next((t for t in heads if t["kind"] == "signup"), None)

    start = _clock(main["h24"], main["m"]) if main else None
    until = None
    if main is not None:
        if main["range_end"] is not None:
            until = _clock(main["range_end"]["h24"], main["range_end"]["m"])
        elif main["open_end"]:
            until = main["open_end"]
    note = f"Sign-up {_clock(signup['h24'], signup['m'])}" if signup else None
    return TidyTime(
        start=start,
        doors=_clock(doors["h24"], doors["m"]) if doors else None,
        until=until,
        note=note,
        start_hm=(main["h24"], main["m"]) if main else None,
        doors_hm=(doors["h24"], doors["m"]) if doors else None,
    )


def split_start_time(start_time, doors_time=None):
    """The (start_time, doors_time) to store for an incoming listing.

    Only rewrites what is unambiguous: a doors time and a show time written
    together ("Doors 8:30 PM, Music at 9 PM") become start "9 PM" and doors
    "8:30 PM", and a 24-hour clock ("13:00:00") becomes "1 PM". Ranges and
    words are stored as written; the page tidies those when it shows them, so
    nothing a listing said is thrown away. An existing doors_time is kept.
    """
    if not start_time:
        return start_time, doors_time
    raw = str(start_time).strip()
    t = tidy_start_time(raw)
    if t.start and t.doors:
        return t.start, doors_time or t.doors
    if t.start and re.fullmatch(r"\d{1,2}:\d{2}:\d{2}", raw):
        return t.start, doors_time
    return start_time, doors_time


def parse_start_time(value):
    """Best-effort "7:30 PM" -> (19, 30). Falls back to the default hour.

    Reads the time through ``tidy_start_time``, so a range starts at its first
    time ("4-6pm" is 16:00), a listing with doors and a show time is the show
    time, and a lone doors time is the doors time. A bad parse must never move
    a show to the wrong day, so anything that does not yield a valid hour
    returns the default rather than guessing.

    Mirrors ``_parseEventStartTime`` in ``docs/index.html``; keep the two in
    step, including the "a bare number on a concert listing is the evening"
    rule.
    """
    t = tidy_start_time(value)
    hm = t.start_hm or t.doors_hm
    if hm:
        return hm
    return DEFAULT_START_HOUR, 0


def schema_end_date(day, value, tz) -> str:
    """The schema.org ``endDate`` for a show on ``day`` listed as ``value``.

    Listings almost never say when a show ends, and this is published to search
    engines as fact, so nothing is estimated here:

    - an end time written in the listing ("9 PM - 1 AM") is used exactly, with
      its Central offset, on the next day when it runs past midnight;
    - otherwise the value is the show's own date with no time. Google's event
      docs ask for the date alone when a time is not known.

    ``DEFAULT_DURATION_HOURS`` is deliberately not used: calendar apps need a
    block of time to draw, a search result does not.

    Mirrors ``_jsonLdEndDate`` in ``docs/index.html``; change both or neither.
    """
    t = tidy_start_time(value)
    end_hm = tidy_start_time(t.until).start_hm
    if not t.start_hm or not end_hm or end_hm == t.start_hm:
        return day.isoformat()
    end_day = day + timedelta(days=1) if end_hm < t.start_hm else day
    return datetime(
        end_day.year, end_day.month, end_day.day, *end_hm, tzinfo=tz
    ).isoformat()


def format_time_of_day(value) -> str:
    """Render a submitted start time as "7 PM" / "7:30 PM".

    Accepts what the submissions table and the public form actually hand us: a
    ``datetime.time``/``datetime`` from psycopg2, or the ``HH:MM``/``HH:MM:SS``
    string an ``<input type="time">`` posts. The string case cannot go through
    ``parse_start_time`` — that helper reads a bare "7:30" on a concert listing
    as the evening, which is right for a scraped flyer and wrong for a form
    field where "07:30" means the morning.

    Anything that does not look like a 24-hour clock value is returned as-is,
    so an already-formatted "7:30 PM" survives untouched.
    """
    if not value:
        return ""

    if hasattr(value, "strftime"):
        return format_event_time(value)

    text = str(value).strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2}(?:\.\d+)?)?", text)
    if not m:
        return text

    hour, minute = int(m.group(1)), int(m.group(2))
    if hour > 23 or minute > 59:
        return text

    meridiem = "AM" if hour < 12 else "PM"
    hour = hour % 12 or 12
    return f"{hour} {meridiem}" if minute == 0 else f"{hour}:{minute:02d} {meridiem}"
