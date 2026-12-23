"""Memphis Concert Calendar — Render Backend API.

Flask application serving public and admin API endpoints.
Connects to PostgreSQL on Render.

Run locally:
    DATABASE_URL=... ADMIN_PASSWORD=... ADMIN_SECRET_KEY=... flask --app backend.app run

Deploy on Render:
    Set environment variables in Render dashboard.
    Start command: gunicorn backend.app:app
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from typing import Optional
from zoneinfo import ZoneInfo

from flask import Flask, request, jsonify, make_response
from flask_cors import CORS, cross_origin
from flask_compress import Compress
import requests as http_requests

from backend.event_page import render_event_page, render_missing_page, safe_http_url
import backend.pledge_drive as pledge_drive
from backend.images import (
    MAX_SUBMISSION_IMAGE_BYTES,
    ImageUploadError,
    sanitize_submitted_image,
    upload_image,
)
from backend.db import (
    init_db,
    log_admin_action,
    get_admin_audit_log,
    bump_admin_token_epoch,
    get_cursor,
    get_active_events,
    get_event_by_id,
    get_all_events,
    create_event,
    update_event,
    soft_delete_event,
    toggle_featured,
    toggle_wyxr_presents,
    bulk_action,
    bulk_insert_events,
    is_fuzzy_duplicate,
    find_fuzzy_duplicate,
    enrich_event,
    delete_events_before,
    get_scrape_logs,
    get_scraper_status_summary,
    get_all_venues,
    get_unmapped_venues,
    dismiss_venue_name,
    get_venue_by_id,
    create_venue,
    delete_venue,
    merge_venues,
    normalize_venue_from_db,
    get_neighborhoods_with_counts,
    backfill_neighborhoods,
    create_submission,
    get_submissions,
    get_submission_by_id,
    get_submission_image,
    clear_submission_image,
    count_recent_submissions,
    update_submission_status,
    delete_submission,
    get_pending_submission_count,
    get_active_sponsors,
    get_all_sponsors,
    get_sponsor_by_id,
    create_sponsor,
    update_sponsor,
    delete_sponsor,
    get_active_calendar_sponsor,
    get_all_calendar_sponsors,
    get_calendar_sponsor_by_id,
    create_calendar_sponsor,
    update_calendar_sponsor,
    delete_calendar_sponsor,
    get_api_key,
    create_api_key,
    list_api_keys,
    update_api_key,
    log_api_request,
    get_api_key_usage,
    get_v1_events,
    create_api_key_request,
    list_api_key_requests,
    update_api_key_request,
    health_events_14d,
    health_recent_build_logs,
    health_submissions,
    health_ticketmaster,
)
from src.date_utils import ISSUE_LAST_YEAR, ISSUE_WEEKDAY_MISMATCH
from src.time_format import format_event_time, format_time_of_day, split_start_time, strftime_nopad
from backend.auth import (
    ADMIN_PASSWORD,
    SECRET_KEY_IS_EPHEMERAL,
    create_token,
    current_token,
    invalidate_epoch_cache,
    require_auth,
    require_bearer_auth,
)

app = Flask(__name__)

# CORS: allow Vercel frontend and localhost
ALLOWED_ORIGINS = os.environ.get("ALLOWED_ORIGINS", "http://localhost:3000").split(",")
CORS(app, origins=ALLOWED_ORIGINS, supports_credentials=True)

# Gzip/brotli compression for JSON responses (~70% reduction)
Compress(app)

# Bound request bodies so no endpoint reads an unbounded upload into memory.
# Generous enough for admin artifact uploads; the public submit form enforces a
# much tighter per-image cap of its own.
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024


# ---------------------------------------------------------------------------
# Security headers
# ---------------------------------------------------------------------------

# Sent on every response. Two policies, because this app serves two very
# different things: JSON on /api/* and real HTML on /e/<id>.
#
# The HTML policy can afford to be strict. The event page has an inline
# <style> block (hence style-src 'unsafe-inline') and one
# <script type="application/ld+json"> — a *data* block, which CSP does not treat
# as script — so script-src can be 'none' outright. img-src has to allow any
# https origin: event images come from Cloudinary, from the legacy Vercel path,
# and from arbitrary venue-site URLs the scrapers collected.
_CSP_HTML = "; ".join([
    "default-src 'none'",
    "img-src https: data:",
    "style-src 'unsafe-inline' https://fonts.googleapis.com",
    "font-src https://fonts.gstatic.com",
    "script-src 'none'",
    "frame-ancestors 'none'",
    "base-uri 'none'",
    "form-action 'none'",
])

# API responses render nothing, so everything is denied.
_CSP_API = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"

_SECURITY_HEADERS = {
    # Stop a browser from second-guessing our Content-Type. Without it, a
    # response we label application/json but which happens to start with markup
    # can be sniffed as HTML and executed on this origin.
    "X-Content-Type-Options": "nosniff",
    # No part of this API is meant to be framed.
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    # Nothing here uses these, so deny them rather than inherit a default.
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
}


# Requests that mutate state and are worth being able to reconstruct later.
# GETs are excluded: they are the overwhelming majority of admin traffic and
# reading a list is not an action anyone needs to answer for.
_AUDITED_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


@app.after_request
def _audit_admin_actions(resp):
    """Record state-changing admin requests.

    Logged from one place rather than per route, so a route added later is
    covered without anyone remembering to instrument it. Only requests that
    actually authenticated are recorded — a 401 is a failed attempt, not an
    action, and logging those would let an unauthenticated caller write rows.

    The actor is always "admin": there is a single shared password. What the log
    answers is *when* something changed and from where, not who.
    """
    try:
        if (request.method in _AUDITED_METHODS
                and request.path.startswith("/api/admin/")
                and resp.status_code != 401):
            log_admin_action(
                method=request.method,
                path=request.full_path.rstrip("?"),
                status_code=resp.status_code,
                ip_hash=_hash_ip(_client_ip()),
                user_agent=request.headers.get("User-Agent"),
            )
    except Exception as e:
        print(f"[audit] hook failed: {e}", flush=True)
    return resp


@app.after_request
def _add_security_headers(resp):
    """Attach security headers without clobbering anything a route set itself.

    Routes that need their own value (the event page sets its own
    Cache-Control, for instance) keep it — this only fills in what is absent.
    """
    for header, value in _SECURITY_HEADERS.items():
        resp.headers.setdefault(header, value)

    # HSTS is only meaningful over TLS, and asserting it from a local http
    # dev server would pin localhost to https in the developer's browser.
    if request.is_secure:
        resp.headers.setdefault(
            "Strict-Transport-Security", "max-age=63072000; includeSubDomains"
        )

    if "Content-Security-Policy" not in resp.headers:
        content_type = (resp.headers.get("Content-Type") or "").lower()
        resp.headers["Content-Security-Policy"] = (
            _CSP_HTML if content_type.startswith("text/html") else _CSP_API
        )

    return resp


@app.errorhandler(413)
def _payload_too_large(_e):
    return jsonify({"success": False, "errors": ["That upload is too large."]}), 413


# ---------------------------------------------------------------------------
# Startup — DB init is deferred so the app can bind the port immediately.
# Render's port scanner needs a fast response; a slow DB connect can cause
# "No open HTTP ports detected" → restart loops.
# ---------------------------------------------------------------------------

_db_ready = False
# When init_db() had to defer a migration step (schema lock held by a build in
# flight), don't retry on every request — each attempt can wait up to the DDL
# lock_timeout. Retry at most this often, and serve on the existing schema in
# between.
DB_INIT_RETRY_SECONDS = 60
_db_retry_after = 0.0

print("[startup] App loaded (DB init deferred to first request)", flush=True)


@app.before_request
def _ensure_db():
    global _db_ready, _db_retry_after
    if _db_ready:
        return
    # Skip DB init for health/root check — must respond instantly
    if request.path in ("/health", "/"):
        return
    if time.monotonic() < _db_retry_after:
        return
    try:
        print("[startup] Connecting to database...", flush=True)
        if init_db():
            _db_ready = True
            print("[startup] Database initialized OK", flush=True)
        else:
            # Schema not current yet: a migration step is waiting on a lock
            # another process holds. Keep _db_ready False and try again later.
            _db_retry_after = time.monotonic() + DB_INIT_RETRY_SECONDS
            print(
                f"[startup] Schema migration deferred; retrying in {DB_INIT_RETRY_SECONDS}s",
                flush=True,
            )
    except Exception as e:
        # Leave _db_ready False so the next request retries initialization
        print(f"[startup] WARNING: Could not initialize database: {e}", flush=True)


# A deliberately conservative address check: one @, a dotted domain with a
# 2+ character TLD, no whitespace, and a length cap. Full RFC 5322 is far more
# permissive than anything worth accepting from a public form, and the previous
# check ('@' in value) accepted "@" itself.
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,}$")

MAX_EMAIL_LENGTH = 254  # RFC 5321 limit on a forward path


def is_valid_email(value) -> bool:
    """True if the value is plausibly a deliverable email address."""
    if not value or not isinstance(value, str):
        return False
    candidate = value.strip()
    if len(candidate) > MAX_EMAIL_LENGTH or ".." in candidate:
        return False
    return bool(_EMAIL_RE.match(candidate))


# ---------------------------------------------------------------------------
# JSON serialization helper
# ---------------------------------------------------------------------------

def serialize_event(row):
    """Convert a database row (RealDictRow) to a JSON-safe dict."""
    if row is None:
        return None
    d = dict(row)
    for key, val in d.items():
        if hasattr(val, "isoformat"):
            d[key] = val.isoformat()
        elif isinstance(val, uuid.UUID):
            d[key] = str(val)
    return d


def serialize_list(rows):
    return [serialize_event(r) for r in rows]


# ---------------------------------------------------------------------------
# Public Endpoints
# ---------------------------------------------------------------------------

@app.route("/api/events", methods=["GET"])
def public_events():
    """Get active events for the public calendar."""
    start_date = request.args.get("start_date")
    end_date = request.args.get("end_date")
    featured_only = request.args.get("featured_only", "").lower() == "true"

    events = get_active_events(
        start_date=start_date,
        end_date=end_date,
        featured_only=featured_only,
    )
    resp = jsonify(serialize_list(events))
    resp.headers["Cache-Control"] = "public, max-age=120, stale-while-revalidate=300"
    return resp


@app.route("/api/events/<event_id>", methods=["GET"])
def public_event_detail(event_id):
    """Get a single event by ID (must be active)."""
    event = get_event_by_id(event_id)
    if not event or not event.get("is_active", True):
        return jsonify({"error": "Event not found"}), 404
    return jsonify(serialize_event(event))


@app.route("/api/neighborhoods", methods=["GET"])
def public_neighborhoods():
    """Get neighborhoods with event counts."""
    rows = get_neighborhoods_with_counts()
    resp = jsonify([
        {"name": r["neighborhood"], "event_count": r["event_count"]}
        for r in rows
    ])
    resp.headers["Cache-Control"] = "public, max-age=120, stale-while-revalidate=300"
    return resp


# ---------------------------------------------------------------------------
# Public submission rate limiting
# ---------------------------------------------------------------------------

# Per hashed IP, per hour. Deliberately a single limit covering submissions with
# and without an image: at the same threshold a separate image counter would
# never bind, since every allowed submission may carry one.
SUBMISSIONS_PER_HOUR = 5


def _client_ip():
    """Best-effort client IP.

    request.remote_addr is Render's proxy, not the submitter — there is no
    ProxyFix configured, so using it directly would put every submitter in one
    bucket and let the first few lock out everyone. Prefer the leftmost
    X-Forwarded-For entry, which is the original client.
    """
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    return request.remote_addr or ""


def _hash_ip(ip):
    """Salted SHA-256 of an IP — enough to count repeats, not to identify.

    Falls back to ADMIN_SECRET_KEY so a missing SUBMISSION_IP_SALT can't
    silently turn rate limiting into a no-op (an unsalted constant would still
    work, but a shared salt across deploys is the safer default).
    """
    if not ip:
        return None
    salt = os.environ.get("SUBMISSION_IP_SALT") or os.environ.get("ADMIN_SECRET_KEY", "")
    return hashlib.sha256(f"{salt}:{ip}".encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Slack Notifications
# ---------------------------------------------------------------------------

def _notify_slack_new_submission(artist_name, venue, event_date, event_time, submitter_name, description=None, has_image=False,
                                 doors_time=None, ticket_url=None, ticket_price=None, genre=None):
    """Post a new submission notification to Slack. Fails silently."""
    webhook_url = os.environ.get("SLACK_WEBHOOK_URL")
    if not webhook_url:
        return

    # The form posts a 24-hour "19:30"; the channel reads in am/pm like the
    # rest of the calendar.
    pretty_time = format_time_of_day(event_time)
    time_str = f" at {pretty_time}" if pretty_time else ""
    pretty_doors = format_time_of_day(doors_time)
    if pretty_doors:
        time_str += f" (doors {pretty_doors})"
    extra_lines = ""
    if genre:
        extra_lines += f"\n*Genre:* {genre}"
    if ticket_price:
        extra_lines += f"\n*Price:* {ticket_price}"
    if ticket_url:
        extra_lines += f"\n*Tickets:* {ticket_url}"
    desc_str = f"\n> {description}" if description else ""
    admin_url = "https://concert-calendar.wyxr.org/admin/#submissions"

    image_str = "\n:paperclip: *Includes an image* — review before approving" if has_image else ""

    text = (
        f":musical_note: *New event submission needs review*\n"
        f"*Artist:* {artist_name}\n"
        f"*Venue:* {venue}\n"
        f"*Date:* {event_date}{time_str}"
        f"{extra_lines}\n"
        f"*Submitted by:* {submitter_name}"
        f"{desc_str}{image_str}\n"
        f"<{admin_url}|Review in Admin UI>"
    )

    try:
        http_requests.post(webhook_url, json={"text": text}, timeout=5)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Public Submission Endpoint
# ---------------------------------------------------------------------------

@app.route("/api/submissions", methods=["POST"])
def public_submit_event():
    """Accept a community event submission."""
    body = request.get_json(silent=True) or {}

    # Honeypot check — silently discard but return success
    if body.get("website", "").strip():
        return jsonify({
            "success": True,
            "message": "Event submitted successfully. It will appear on the calendar after review.",
        })

    # Rate limit before decoding anything, so a flood is cheap to reject.
    ip_hash = _hash_ip(_client_ip())
    if ip_hash and count_recent_submissions(ip_hash, within_hours=1) >= SUBMISSIONS_PER_HOUR:
        return jsonify({
            "success": False,
            "errors": [
                f"You've submitted {SUBMISSIONS_PER_HOUR} events in the past hour. "
                "Please try again later."
            ],
        }), 429

    # Validation
    errors = []
    artist_name = (body.get("artist_name") or "").strip()
    venue = (body.get("venue") or "").strip()
    event_date = (body.get("event_date") or "").strip()
    event_time = (body.get("event_time") or "").strip() or None
    description = (body.get("description") or "").strip() or None
    submitter_name = (body.get("submitter_name") or "").strip()
    submitter_email = (body.get("submitter_email") or "").strip()
    # Optional event details — mirror the admin editor's fields. All untrusted.
    doors_time = (body.get("doors_time") or "").strip() or None
    ticket_url = (body.get("ticket_url") or "").strip() or None
    ticket_price = (body.get("ticket_price") or "").strip() or None
    genre = (body.get("genre") or "").strip() or None

    if not artist_name:
        errors.append("Artist / band name is required")
    elif len(artist_name) > 200:
        errors.append("Artist name must be 200 characters or less")

    if not venue:
        errors.append("Venue is required")
    elif len(venue) > 200:
        errors.append("Venue must be 200 characters or less")

    if not event_date:
        errors.append("Event date is required")
    else:
        try:
            from datetime import date as _date
            parsed_date = _date.fromisoformat(event_date)
            if parsed_date < _date.today():
                errors.append("Event date must be today or in the future")
        except ValueError:
            errors.append("Invalid date format")

    if not submitter_name:
        errors.append("Your name is required")
    elif len(submitter_name) > 100:
        errors.append("Name must be 100 characters or less")

    if not submitter_email:
        errors.append("Email is required")
    elif not is_valid_email(submitter_email):
        errors.append("Please enter a valid email address")

    if description and len(description) > 500:
        errors.append("Description must be 500 characters or less")

    # <input type="time"> posts HH:MM; anything else is a hand-crafted request.
    for label, value in (("Time", event_time), ("Doors time", doors_time)):
        if value and not re.fullmatch(r"\d{2}:\d{2}(:\d{2})?", value):
            errors.append(f"{label} must be in HH:MM format")

    if ticket_url:
        if len(ticket_url) > 2000:
            errors.append("Ticket link must be 2000 characters or less")
        elif not safe_http_url(ticket_url):
            errors.append("Ticket link must start with http:// or https://")

    if ticket_price and len(ticket_price) > 100:
        errors.append("Ticket price must be 100 characters or less")

    if genre and len(genre) > 100:
        errors.append("Genre must be 100 characters or less")

    # Optional flyer image, sent as a base64 data URL. Held in Postgres — it is
    # NOT uploaded to Cloudinary here. Anonymous submissions must never consume
    # the image quota; that only happens when an admin approves.
    image_bytes = None
    image_mime = None
    raw_image = (body.get("image_data") or "").strip()
    if raw_image:
        if not body.get("image_rights_confirmed"):
            errors.append(
                "Please confirm you have permission to share the image, or remove it"
            )
        else:
            try:
                if "," in raw_image and raw_image.startswith("data:"):
                    raw_image = raw_image.split(",", 1)[1]
                decoded = base64.b64decode(raw_image, validate=True)
            except Exception:
                errors.append("The image could not be read — try attaching it again")
                decoded = None

            if decoded is not None:
                if len(decoded) > MAX_SUBMISSION_IMAGE_BYTES:
                    errors.append(
                        f"Image must be under {MAX_SUBMISSION_IMAGE_BYTES // (1024 * 1024)} MB"
                    )
                else:
                    try:
                        image_bytes, image_mime = sanitize_submitted_image(decoded)
                    except ImageUploadError as exc:
                        errors.append(str(exc))

    if errors:
        return jsonify({"success": False, "errors": errors}), 400

    # Save
    create_submission({
        "artist_name": artist_name,
        "venue": venue,
        "event_date": event_date,
        "event_time": event_time,
        "description": description,
        "submitter_name": submitter_name,
        "submitter_email": submitter_email,
        "honeypot": body.get("website", ""),
        "image_data": image_bytes,
        "image_mime": image_mime,
        "image_filename": (body.get("image_filename") or "")[:255] or None,
        "image_rights_confirmed": bool(image_bytes and body.get("image_rights_confirmed")),
        "submitter_ip_hash": ip_hash,
        "doors_time": doors_time,
        "ticket_url": ticket_url,
        "ticket_price": ticket_price,
        "genre": genre,
    })

    _notify_slack_new_submission(
        artist_name, venue, event_date, event_time, submitter_name, description,
        has_image=bool(image_bytes),
        doors_time=doors_time, ticket_url=ticket_url, ticket_price=ticket_price, genre=genre,
    )

    return jsonify({
        "success": True,
        "message": "Event submitted successfully. It will appear on the calendar after review.",
    })


# ---------------------------------------------------------------------------
# Auth Endpoints
# ---------------------------------------------------------------------------

# Failed-login throttling.
#
# One shared password protects every admin route, so an unthrottled login is an
# open offline-speed guessing oracle. Kept in process memory rather than a table:
# gunicorn runs a single worker by default (WEB_CONCURRENCY), so this is
# effectively global, and it avoids adding schema DDL to the boot path — see the
# lock-timeout incident in CLAUDE.md. With N workers the effective ceiling is
# N x LOGIN_MAX_ATTEMPTS, still far better than unlimited.
LOGIN_MAX_ATTEMPTS = 10
LOGIN_WINDOW_SECONDS = 15 * 60
_login_attempts = {}  # ip_hash -> [monotonic timestamps of failures]


def _login_attempts_remaining(ip_hash):
    """Failures still allowed for this client inside the window."""
    if not ip_hash:
        return LOGIN_MAX_ATTEMPTS
    cutoff = time.monotonic() - LOGIN_WINDOW_SECONDS
    recent = [t for t in _login_attempts.get(ip_hash, []) if t > cutoff]
    if recent:
        _login_attempts[ip_hash] = recent
    else:
        _login_attempts.pop(ip_hash, None)
    return LOGIN_MAX_ATTEMPTS - len(recent)


def _record_login_failure(ip_hash):
    if not ip_hash:
        return
    _login_attempts.setdefault(ip_hash, []).append(time.monotonic())
    # Bound total memory: drop buckets that have fully aged out. The dict is
    # keyed by hashed IP, so a distributed attack could otherwise grow it.
    if len(_login_attempts) > 4096:
        cutoff = time.monotonic() - LOGIN_WINDOW_SECONDS
        for key in [k for k, v in _login_attempts.items() if not any(t > cutoff for t in v)]:
            _login_attempts.pop(key, None)


@app.route("/api/admin/login", methods=["POST"])
def admin_login():
    """Authenticate with admin password, return JWT."""
    if not ADMIN_PASSWORD:
        return jsonify({"error": "ADMIN_PASSWORD not configured"}), 500

    ip_hash = _hash_ip(_client_ip())
    if _login_attempts_remaining(ip_hash) <= 0:
        resp = jsonify({
            "error": "Too many failed login attempts. Try again later.",
        })
        resp.status_code = 429
        resp.headers["Retry-After"] = str(LOGIN_WINDOW_SECONDS)
        return resp

    body = request.get_json(silent=True) or {}
    password = body.get("password", "")
    if not isinstance(password, str):
        password = ""

    # Compare as bytes. hmac.compare_digest rejects str arguments that are not
    # ASCII-only with a TypeError, so a non-ASCII password produced a 500
    # instead of a 401.
    if not hmac.compare_digest(
        password.encode("utf-8"), ADMIN_PASSWORD.encode("utf-8")
    ):
        _record_login_failure(ip_hash)
        return jsonify({"error": "Invalid password"}), 401

    # Successful login clears the client's failure budget.
    if ip_hash:
        _login_attempts.pop(ip_hash, None)

    token = create_token()
    resp = make_response(jsonify({"ok": True, "token": token}))
    resp.set_cookie(
        "admin_token", token,
        httponly=True, secure=True, samesite="None",
        max_age=8 * 60 * 60, path="/",
    )
    return resp


@app.route("/api/admin/logout", methods=["POST"])
def admin_logout():
    """Clear admin token cookie."""
    resp = make_response(jsonify({"ok": True}))
    resp.set_cookie(
        "admin_token", "",
        httponly=True, secure=True, samesite="None",
        max_age=0, path="/",
    )
    return resp


@app.route("/api/admin/me", methods=["GET"])
@require_auth
def admin_me():
    """Check if the current token is valid, and hand it back to the caller.

    The token is echoed so a tab holding only the httponly cookie can seed its
    own Authorization header. sessionStorage is per-tab, but the cookie is not:
    opening /admin/edit?id=... in a new tab (the Slack bot's reply links do
    exactly that) gave a page that loaded fine on the cookie while every
    @require_bearer_auth route — all four upload endpoints — answered "Not
    authenticated", with no way out, since /admin/login.html bounces straight
    back whenever the cookie is still valid.

    This does not weaken the CSRF guard the Bearer requirement exists for: a
    cross-site page can send this credentialed GET but cannot read the response,
    because CORS only exposes it to ALLOWED_ORIGINS. It cannot learn the token,
    so it still cannot forge the header.
    """
    return jsonify({"ok": True, "user": "admin", "token": current_token()})


# ---------------------------------------------------------------------------
# Admin Event Endpoints
# ---------------------------------------------------------------------------

@app.route("/api/admin/events", methods=["GET"])
@require_auth
def admin_events_list():
    """List all events for admin (including inactive)."""
    start_date = request.args.get("start_date")
    end_date = request.args.get("end_date")
    include_inactive = request.args.get("include_inactive", "true").lower() != "false"

    events = get_all_events(
        start_date=start_date,
        end_date=end_date,
        include_inactive=include_inactive,
    )
    return jsonify(serialize_list(events))


@app.route("/api/admin/events", methods=["POST"])
@require_auth
def admin_events_create():
    """Create a new event."""
    body = request.get_json(silent=True) or {}

    if not body.get("title") or not body.get("date"):
        return jsonify({"error": "title and date are required"}), 400

    body.setdefault("source", "manual")
    body.setdefault("is_featured", False)
    body.setdefault("is_active", True)

    event = create_event(body)
    return jsonify(serialize_event(event)), 201


@app.route("/api/admin/events/<event_id>", methods=["PUT"])
@require_auth
def admin_events_update(event_id):
    """Full update of an event. Promotes source to 'manual' (admin-edited = protected)."""
    body = request.get_json(silent=True) or {}

    existing = get_event_by_id(event_id)
    if not existing:
        return jsonify({"error": "Event not found"}), 404

    # Admin edits promote event to "manual" source (protected from scraper overwrite)
    body["source"] = "manual"

    event = update_event(event_id, body)
    return jsonify(serialize_event(event))


@app.route("/api/admin/events/<event_id>", methods=["DELETE"])
@require_auth
def admin_events_delete(event_id):
    """Soft-delete an event (set is_active=false)."""
    existing = get_event_by_id(event_id)
    if not existing:
        return jsonify({"error": "Event not found"}), 404

    event = soft_delete_event(event_id)
    return jsonify({"ok": True, "event": serialize_event(event)})


@app.route("/api/admin/events/<event_id>/featured", methods=["PATCH"])
@require_auth
def admin_events_toggle_featured(event_id):
    """Toggle featured status."""
    body = request.get_json(silent=True) or {}
    is_featured = body.get("is_featured", False)

    existing = get_event_by_id(event_id)
    if not existing:
        return jsonify({"error": "Event not found"}), 404

    event = toggle_featured(event_id, is_featured)
    return jsonify(serialize_event(event))


@app.route("/api/admin/events/<event_id>/presents", methods=["PATCH"])
@require_auth
def admin_events_toggle_presents(event_id):
    """Toggle WYXR Presents status."""
    body = request.get_json(silent=True) or {}
    is_wyxr_presents = body.get("is_wyxr_presents", False)

    existing = get_event_by_id(event_id)
    if not existing:
        return jsonify({"error": "Event not found"}), 404

    event = toggle_wyxr_presents(event_id, is_wyxr_presents)
    return jsonify(serialize_event(event))


@app.route("/api/admin/events/bulk", methods=["POST"])
@require_auth
def admin_events_bulk():
    """Bulk operations on events."""
    body = request.get_json(silent=True) or {}
    action = body.get("action")
    ids = body.get("ids", [])

    if action not in ("feature", "unfeature", "presents", "unpresents", "deactivate"):
        return jsonify({"error": "action must be feature, unfeature, presents, unpresents, or deactivate"}), 400

    if not ids:
        return jsonify({"error": "ids array is required"}), 400

    count, skipped = bulk_action(action, ids)
    payload = {"ok": True, "affected": count}
    if skipped:
        # Report rather than swallow: a malformed id means the caller sent
        # something unexpected, and it used to 500 the whole request.
        payload["skipped"] = len(skipped)
    return jsonify(payload)


# ---------------------------------------------------------------------------
# Public Venue List (for submit form)
# ---------------------------------------------------------------------------

@app.route("/api/venues", methods=["GET"])
def public_venues_list():
    """Public list of venue names for the submit form autocomplete."""
    venues = get_all_venues()
    return jsonify([v["name"] for v in venues])


# Admin Venue Endpoints
# ---------------------------------------------------------------------------

@app.route("/api/admin/venues", methods=["GET"])
@require_auth
def admin_venues_list():
    """List all venues with neighborhoods and event counts."""
    venues = get_all_venues()
    return jsonify(serialize_list(venues))


@app.route("/api/admin/venues/unmapped", methods=["GET"])
@require_auth
def admin_venues_unmapped():
    """List venue names from events that aren't in the venues table."""
    rows = get_unmapped_venues()
    return jsonify(serialize_list(rows))


@app.route("/api/admin/venues", methods=["POST"])
@require_auth
def admin_venues_create():
    """Create a new venue."""
    body = request.get_json(silent=True) or {}
    if not body.get("name"):
        return jsonify({"error": "name is required"}), 400

    try:
        venue = create_venue(body)
        return jsonify(serialize_event(venue)), 201
    except Exception as e:
        if "duplicate key" in str(e).lower() or "unique" in str(e).lower():
            return jsonify({"error": "A venue with that name already exists"}), 409
        raise


@app.route("/api/admin/venues/<venue_id>", methods=["PUT"])
@require_auth
def admin_venues_update(venue_id):
    """Update a venue's name, neighborhood, or aliases."""
    body = request.get_json(silent=True) or {}

    # The venue row and its events are updated in one transaction — see
    # update_venue_with_propagation. Doing it here in two meant a rename could
    # commit while the event rewrite failed.
    from backend.db import update_venue_with_propagation

    venue = update_venue_with_propagation(venue_id, body)
    if not venue:
        return jsonify({"error": "Venue not found"}), 404

    return jsonify(serialize_event(venue))


@app.route("/api/admin/venues/<venue_id>", methods=["DELETE"])
@require_auth
def admin_venues_delete(venue_id):
    """Delete a venue."""
    venue = delete_venue(venue_id)
    if not venue:
        return jsonify({"error": "Venue not found"}), 404
    return jsonify({"ok": True, "venue": serialize_event(venue)})


@app.route("/api/admin/venues/merge", methods=["POST"])
@require_auth
def admin_venues_merge():
    """Merge two venues. keep_id absorbs merge_id."""
    body = request.get_json(silent=True) or {}
    keep_id = body.get("keep_id")
    merge_id = body.get("merge_id")

    if not keep_id or not merge_id:
        return jsonify({"error": "keep_id and merge_id are required"}), 400
    if keep_id == merge_id:
        return jsonify({"error": "Cannot merge a venue into itself"}), 400

    result = merge_venues(keep_id, merge_id)
    if not result:
        return jsonify({"error": "One or both venues not found"}), 404

    return jsonify({"ok": True, **result})


@app.route("/api/admin/venues/backfill", methods=["POST"])
@require_auth
def admin_venues_backfill():
    """Backfill neighborhoods on existing events based on venue names."""
    result = backfill_neighborhoods()
    return jsonify({"ok": True, **result})


@app.route("/api/admin/venues/dismiss", methods=["POST"])
@require_auth
def admin_venues_dismiss():
    """Dismiss an unmapped venue name (mark it as not a real venue).

    The name will re-appear if new events are imported with that venue name after this call.
    """
    data = request.get_json() or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    dismiss_venue_name(name)
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# Admin Submission Endpoints
# ---------------------------------------------------------------------------

@app.route("/api/admin/submissions", methods=["GET"])
@require_auth
def admin_submissions_list():
    """List submissions, optionally filtered by status."""
    status = request.args.get("status")
    submissions = get_submissions(status=status)
    return jsonify({
        "submissions": serialize_list(submissions),
        "count": len(submissions),
    })


@app.route("/api/admin/submissions/pending-count", methods=["GET"])
@require_auth
def admin_submissions_pending_count():
    """Get count of pending submissions (for badge)."""
    count = get_pending_submission_count()
    return jsonify({"count": count})


@app.route("/api/admin/submissions/<int:submission_id>/image", methods=["GET"])
@require_auth
def admin_submission_image(submission_id):
    """Serve a held submission image for admin review.

    Auth'd, so the admin UI fetches this with its Bearer token and renders the
    result via a blob URL — an <img src> can't carry the header itself.
    """
    found = get_submission_image(submission_id)
    if not found:
        return jsonify({"error": "No image for this submission"}), 404

    data, mime, _filename = found
    resp = make_response(data)
    resp.headers["Content-Type"] = mime or "image/jpeg"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


def _promote_submission_image(submission_id, sub):
    """Upload a held submission image to Cloudinary and free the held bytes.

    This is the only point where a public submission reaches Cloudinary — after
    a human approved it. Returns the delivery URL, or None if there was no
    image or the upload failed (never raises: a Cloudinary problem must not
    block approving the event).
    """
    found = get_submission_image(submission_id)
    if not found:
        return None

    data, _mime, filename = found
    name = filename or f"submission-{submission_id}.jpg"
    try:
        url = upload_image(data, name, "submissions")
    except ImageUploadError as exc:
        print(f"[submissions] image rejected on approve: {exc}", flush=True)
        return None

    if url:
        # Held bytes have served their purpose — don't leave them in Postgres.
        clear_submission_image(submission_id)
    else:
        print(f"[submissions] image upload failed for #{submission_id}", flush=True)
    return url


@app.route("/api/admin/submissions/<int:submission_id>/promote-image", methods=["POST"])
@require_auth
def admin_submission_promote_image(submission_id):
    """Upload a submission's image and return the URL, without approving.

    Used by the "Edit & Approve" flow, which needs the image_url to prefill the
    event edit form before the event exists.
    """
    sub = get_submission_by_id(submission_id)
    if not sub:
        return jsonify({"error": "Submission not found"}), 404

    url = _promote_submission_image(submission_id, sub)
    if not url:
        return jsonify({"error": "No image, or the upload failed"}), 502
    return jsonify({"ok": True, "image_url": url})


@app.route("/api/admin/submissions/<int:submission_id>/approve", methods=["POST"])
@require_auth
def admin_submission_approve(submission_id):
    """Approve a submission — creates a real event."""
    sub = get_submission_by_id(submission_id)
    if not sub:
        return jsonify({"error": "Submission not found"}), 404
    if sub["status"] != "pending":
        return jsonify({"error": f"Submission already {sub['status']}"}), 400

    # Create the event using the same logic as admin "Add Event"
    event_data = {
        "title": sub["artist_name"],
        "venue": sub["venue"],
        "date": sub["event_date"].isoformat() if hasattr(sub["event_date"], "isoformat") else sub["event_date"],
        "source": "submission",
        "is_active": True,
        "is_featured": False,
    }
    if sub.get("event_time"):
        event_data["start_time"] = format_time_of_day(sub["event_time"])
    if sub.get("doors_time"):
        event_data["doors_time"] = format_time_of_day(sub["doors_time"])
    if sub.get("description"):
        event_data["description"] = sub["description"]
    # Re-check the URL scheme on the way out, not just on the way in.
    if safe_http_url(sub.get("ticket_url")):
        event_data["ticket_url"] = sub["ticket_url"]
    if sub.get("ticket_price"):
        event_data["ticket_price"] = sub["ticket_price"]
    if sub.get("genre"):
        event_data["genre"] = sub["genre"]

    # Look up venue neighborhood from DB
    venue_match = normalize_venue_from_db(sub["venue"])
    if venue_match:
        event_data["venue"] = venue_match[0]  # canonical name
        if venue_match[1]:
            event_data["neighborhood"] = venue_match[1]

    # Is this show already on the calendar? Then the submission fills in what
    # the existing row is missing rather than being discarded on the dedup
    # index (which is what create_event's ON CONFLICT backstop used to do,
    # silently, while the UI said "Event created").
    existing = find_fuzzy_duplicate(
        event_data["title"], event_data["venue"], event_data["date"]
    )

    # Now — and only now — the submitted image goes to Cloudinary. Skipped when
    # the existing row already has one: the upload would be an orphan.
    if sub.get("has_image") and not (existing and existing.get("image_url")):
        image_url = _promote_submission_image(submission_id, sub)
        if image_url:
            event_data["image_url"] = image_url

    if existing:
        event, filled = enrich_event(existing["id"], event_data)
        event = event or existing
        update_submission_status(submission_id, "approved", created_event_id=str(event["id"]))
        payload = serialize_event(event)
        payload["merged_into_existing"] = True
        payload["filled"] = filled
        return jsonify(payload), 200

    event = create_event(event_data)
    event_id = str(event["id"]) if event else None

    # Mark submission as approved
    update_submission_status(submission_id, "approved", created_event_id=event_id)

    return jsonify(serialize_event(event)), 201


@app.route("/api/admin/submissions/<int:submission_id>/mark-approved", methods=["POST"])
@require_auth
def admin_submission_mark_approved(submission_id):
    """Mark a submission as approved without creating an event.

    Used by the "Edit & Approve" flow where the event is created
    separately via the event edit form.
    """
    sub = get_submission_by_id(submission_id)
    if not sub:
        return jsonify({"error": "Submission not found"}), 404

    created_event_id = (request.get_json(silent=True) or {}).get("event_id")
    update_submission_status(submission_id, "approved", created_event_id=created_event_id)
    return jsonify({"success": True, "message": "Submission marked as approved"})


@app.route("/api/admin/submissions/<int:submission_id>/reject", methods=["POST"])
@require_auth
def admin_submission_reject(submission_id):
    """Reject a submission (soft-delete)."""
    sub = get_submission_by_id(submission_id)
    if not sub:
        return jsonify({"error": "Submission not found"}), 404

    # Nothing was uploaded to Cloudinary, so rejecting just drops the held bytes.
    if sub.get("has_image"):
        clear_submission_image(submission_id)

    update_submission_status(submission_id, "rejected")
    return jsonify({"success": True, "message": "Submission rejected"})


@app.route("/api/admin/submissions/<int:submission_id>", methods=["DELETE"])
@require_auth
def admin_submission_delete(submission_id):
    """Hard-delete a submission."""
    sub = delete_submission(submission_id)
    if not sub:
        return jsonify({"error": "Submission not found"}), 404
    return jsonify({"success": True, "message": "Submission deleted"})


# ---------------------------------------------------------------------------
# Import/Upload Endpoints
# ---------------------------------------------------------------------------

@app.route("/api/admin/import/upload", methods=["POST"])
@require_bearer_auth
def admin_import_upload():
    """Upload HTML files and/or images for parsing.

    HTML files are parsed to extract event data.
    Image files are committed to the GitHub artifacts/ folder
    for processing by the daily build (Claude Vision API).
    Returns preview data (not saved to DB yet).
    """
    from bs4 import BeautifulSoup

    parsed_events = []
    uploaded_images = []

    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "No files uploaded"}), 400

    github_pat = os.environ.get("GITHUB_PAT", "")
    github_repo = os.environ.get("GITHUB_REPO", "wyxr-memphis/concert-calendar")

    for f in files:
        filename = f.filename or ""
        ext = os.path.splitext(filename)[1].lower()

        if ext in (".html", ".htm", ".mhtml"):
            # Parse HTML for events
            raw_content = f.read()
            if ext == ".mhtml":
                # MHTML uses quoted-printable encoding; extract the HTML part
                import email as _email
                try:
                    msg = _email.message_from_bytes(raw_content)
                    content = ""
                    for part in msg.walk():
                        if part.get_content_type() == "text/html":
                            payload = part.get_payload(decode=True)
                            if payload:
                                charset = part.get_content_charset("utf-8") or "utf-8"
                                content = payload.decode(charset, errors="replace")
                                break
                    if not content:
                        content = raw_content.decode("utf-8", errors="replace")
                except Exception:
                    content = raw_content.decode("utf-8", errors="replace")
            else:
                content = raw_content.decode("utf-8", errors="replace")
            soup = BeautifulSoup(content, "html.parser")
            events = _parse_html_events(soup, filename)
            parsed_events.extend(events)

        elif ext in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
            # Commit image to GitHub artifacts/ folder for build processing
            file_data = f.read()
            safe_name = "".join(c for c in filename if c.isalnum() or c in ".-_ ").strip()
            if not safe_name:
                safe_name = f"upload_{uuid.uuid4().hex[:8]}{ext}"

            if not github_pat:
                uploaded_images.append({
                    "filename": safe_name,
                    "status": "error",
                    "error": "GITHUB_PAT not configured",
                })
                continue

            github_path = f"artifacts/{safe_name}"
            api_url = f"https://api.github.com/repos/{github_repo}/contents/{github_path}"
            gh_headers = {
                "Authorization": f"Bearer {github_pat}",
                "Accept": "application/vnd.github.v3+json",
            }

            # Check if file already exists (to get SHA for update)
            sha = None
            existing = http_requests.get(api_url, headers=gh_headers, timeout=10)
            if existing.status_code == 200:
                sha = existing.json().get("sha")

            put_data = {
                "message": f"Upload artifact: {safe_name}",
                "content": base64.b64encode(file_data).decode("ascii"),
            }
            if sha:
                put_data["sha"] = sha

            resp = http_requests.put(api_url, headers=gh_headers, json=put_data, timeout=30)

            if resp.status_code in (200, 201):
                uploaded_images.append({
                    "filename": safe_name,
                    "status": "committed",
                })
            else:
                uploaded_images.append({
                    "filename": safe_name,
                    "status": "error",
                    "error": f"GitHub API returned {resp.status_code}",
                })

    return jsonify({
        "parsed_events": parsed_events,
        "uploaded_images": uploaded_images,
    })


def _normalize_date_iso(date_str):
    """Convert a human-readable date string to ISO YYYY-MM-DD format."""
    if not date_str:
        return None
    # Already ISO
    if re.match(r'^\d{4}-\d{2}-\d{2}$', date_str.strip()):
        return date_str.strip()
    # Strip any trailing time like " - 7:00 PM"
    cleaned = re.sub(r'\s*[-–]?\s*\d{1,2}:\d{2}\s*(?:AM|PM)', '', date_str, flags=re.IGNORECASE).strip()
    # Try parsing. The format list stays deliberately tight — this path feeds
    # the DB directly, so a loose regex fallback would let junk through.
    from src.date_utils import resolve_yearless_date

    for fmt in ('%b %d', '%B %d', '%b %d %Y', '%B %d %Y', '%m/%d/%Y', '%m/%d/%y'):
        try:
            dt = datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
        if dt.year == 1900:
            # No year in the source text. Resolve it with the same New Year
            # rollover rule the scrapers use, against today's real date — a
            # "Jan 15" flyer imported in December belongs to next January.
            resolved = resolve_yearless_date(dt.month, dt.day, date.today())
            if resolved is None:
                continue
            return resolved.strftime('%Y-%m-%d')
        return dt.strftime('%Y-%m-%d')
    return None  # reject unparseable dates rather than pass bad data to DB


@app.route("/api/admin/import/confirm", methods=["POST"])
@require_auth
def admin_import_confirm():
    """Confirm and save parsed events to the database."""
    body = request.get_json(silent=True) or {}
    events_to_import = body.get("events", [])

    if not events_to_import:
        return jsonify({"error": "No events to import"}), 400

    valid = []
    skipped = []  # bad dates only — duplicates are merged, not skipped
    for evt in events_to_import:
        evt.setdefault("source", "artifact")
        evt.setdefault("is_featured", False)
        evt.setdefault("is_active", True)
        iso_date = _normalize_date_iso(evt.get("date", ""))
        if not iso_date:
            skipped.append(evt.get("title", "?"))
            continue
        evt["date"] = iso_date
        valid.append(evt)

    if not valid:
        return jsonify({"error": "No events with valid dates to import", "skipped": skipped}), 400

    # New shows insert; a show already on the calendar has its blank fields
    # (image, time, ticket link, …) filled from the import instead of being
    # dropped. Nothing already stored is replaced.
    result = _import_or_enrich(valid)

    return jsonify({
        "ok": True,
        "imported": len(result["inserted"]),
        "updated": [row.get("title") for row, _filled in result["updated"]],
        "duplicates": [row.get("title") for row in result["unchanged"]],
        "skipped": skipped,
    })


def _handle_image_upload(folder):
    """Shared body for the admin image-upload routes.

    Reads the "image" file part, hands it to Cloudinary, and returns the
    {ok, filename, image_url} shape all three routes have always returned — so
    the admin frontend needs no changes.
    """
    f = request.files.get("image")
    if not f:
        return jsonify({"error": "No image file provided"}), 400

    filename = f.filename or ""
    file_data = f.read()

    try:
        image_url = upload_image(file_data, filename, folder)
    except ImageUploadError as exc:
        return jsonify({"error": str(exc)}), 400

    if not image_url:
        return jsonify({"error": "Image upload failed"}), 502

    return jsonify({
        "ok": True,
        "filename": image_url.rsplit("/", 1)[-1],
        "image_url": image_url,
    })


@app.route("/api/admin/import/image", methods=["POST"])
@require_bearer_auth
def admin_import_image():
    """Single event image upload — hosted on Cloudinary.

    Returns image_url pointing at the CDN. The frontend (edit.html) reads
    data.image_url and populates the form field. Unlike the old GitHub-commit
    path, the URL resolves immediately.
    """
    return _handle_image_upload("event-images")


# ---------------------------------------------------------------------------
# Scraper Status Endpoints
# ---------------------------------------------------------------------------

@app.route("/api/admin/scraper/logs", methods=["GET"])
@require_auth
def admin_scraper_logs():
    """Get recent scrape log entries."""
    limit = request.args.get("limit", 20, type=int)
    scraper_name = request.args.get("scraper_name")

    logs = get_scrape_logs(limit=limit, scraper_name=scraper_name)
    return jsonify(serialize_list(logs))


@app.route("/api/admin/scraper/status", methods=["GET"])
@require_auth
def admin_scraper_status():
    """Get scraper status dashboard summary."""
    summary = get_scraper_status_summary()
    return jsonify(summary)


# ---------------------------------------------------------------------------
# Sponsor Endpoints
# ---------------------------------------------------------------------------

@app.route("/api/sponsors", methods=["GET"])
def public_sponsors():
    """Get active sponsors for today (public, no auth)."""
    from datetime import date
    today = date.today()
    sponsors = get_active_sponsors(today)
    resp = jsonify(serialize_list(sponsors))
    resp.headers["Cache-Control"] = "public, max-age=120, stale-while-revalidate=300"
    return resp


@app.route("/api/admin/sponsors", methods=["GET"])
@require_auth
def admin_sponsors_list():
    """List all sponsors for admin view."""
    sponsors = get_all_sponsors()
    return jsonify(serialize_list(sponsors))


@app.route("/api/admin/sponsors", methods=["POST"])
@require_auth
def admin_sponsors_create():
    """Create a new sponsor."""
    body = request.get_json(silent=True) or {}
    required = ["name", "image_url", "display_after_date", "start_date", "end_date"]
    for field in required:
        if not body.get(field):
            return jsonify({"error": f"{field} is required"}), 400
    sponsor = create_sponsor(body)
    return jsonify(serialize_event(sponsor)), 201


@app.route("/api/admin/sponsors/<sponsor_id>", methods=["PUT"])
@require_auth
def admin_sponsors_update(sponsor_id):
    """Update a sponsor."""
    body = request.get_json(silent=True) or {}
    sponsor = get_sponsor_by_id(sponsor_id)
    if not sponsor:
        return jsonify({"error": "Sponsor not found"}), 404
    updated = update_sponsor(sponsor_id, body)
    return jsonify(serialize_event(updated))


@app.route("/api/admin/sponsors/<sponsor_id>", methods=["DELETE"])
@require_auth
def admin_sponsors_delete(sponsor_id):
    """Hard-delete a sponsor."""
    sponsor = delete_sponsor(sponsor_id)
    if not sponsor:
        return jsonify({"error": "Sponsor not found"}), 404
    return jsonify({"ok": True})


@app.route("/api/admin/sponsors/upload-image", methods=["POST"])
@require_bearer_auth
def admin_sponsors_upload_image():
    """Upload a sponsor image to Cloudinary."""
    return _handle_image_upload("sponsors")


# ---------------------------------------------------------------------------
# Calendar Sponsor Endpoints
# ---------------------------------------------------------------------------

@app.route("/api/calendar-sponsor", methods=["GET"])
def public_calendar_sponsor():
    """Get the active calendar sponsor for today (public, no auth)."""
    from datetime import date
    today = date.today()
    sponsor = get_active_calendar_sponsor(today)
    resp = jsonify(serialize_event(sponsor) if sponsor else {})
    resp.headers["Cache-Control"] = "public, max-age=120, stale-while-revalidate=300"
    return resp


@app.route("/api/admin/calendar-sponsor", methods=["GET"])
@require_auth
def admin_calendar_sponsor_list():
    """List all calendar sponsors for admin view."""
    sponsors = get_all_calendar_sponsors()
    return jsonify(serialize_list(sponsors))


@app.route("/api/admin/calendar-sponsor", methods=["POST"])
@require_auth
def admin_calendar_sponsor_create():
    """Create a new calendar sponsor. Returns 409 if date range overlaps an existing active record."""
    body = request.get_json(silent=True) or {}
    required = ["name", "image_url", "start_date", "end_date"]
    for field in required:
        if not body.get(field):
            return jsonify({"error": f"{field} is required"}), 400

    # Singleton enforcement: check for overlapping active records
    with get_cursor(commit=False) as cur:
        cur.execute(
            """SELECT id, name FROM calendar_sponsor
               WHERE is_active = true
                 AND start_date <= %s
                 AND end_date >= %s""",
            (body["end_date"], body["start_date"]),
        )
        overlap = cur.fetchone()
    if overlap:
        return jsonify({"error": f"Date range overlaps existing active sponsor \"{overlap['name']}\". Deactivate or delete it first."}), 409

    sponsor = create_calendar_sponsor(body)
    return jsonify(serialize_event(sponsor)), 201


@app.route("/api/admin/calendar-sponsor/<sponsor_id>", methods=["PUT"])
@require_auth
def admin_calendar_sponsor_update(sponsor_id):
    """Update a calendar sponsor."""
    body = request.get_json(silent=True) or {}
    sponsor = get_calendar_sponsor_by_id(sponsor_id)
    if not sponsor:
        return jsonify({"error": "Calendar sponsor not found"}), 404
    updated = update_calendar_sponsor(sponsor_id, body)
    return jsonify(serialize_event(updated))


@app.route("/api/admin/calendar-sponsor/<sponsor_id>", methods=["DELETE"])
@require_auth
def admin_calendar_sponsor_delete(sponsor_id):
    """Hard-delete a calendar sponsor."""
    sponsor = delete_calendar_sponsor(sponsor_id)
    if not sponsor:
        return jsonify({"error": "Calendar sponsor not found"}), 404
    return jsonify({"ok": True})


@app.route("/api/admin/calendar-sponsor/upload-image", methods=["POST"])
@require_bearer_auth
def admin_calendar_sponsor_upload_image():
    """Upload a calendar sponsor image to Cloudinary."""
    return _handle_image_upload("sponsors")


# ---------------------------------------------------------------------------
# Pledge Drive Endpoints
# ---------------------------------------------------------------------------
# Settings are one JSON blob in admin_settings (no DDL). The percentage is read
# from wyxr.org's public thermometer endpoint and cached per worker — see
# backend/pledge_drive.py. The password-protected editor page on wyxr.org is
# deliberately not referenced anywhere in this codebase.

@app.route("/api/pledge-drive", methods=["GET"])
def public_pledge_drive():
    """Pledge-drive banner state for the homepage (public, no auth).

    Returns {"active": false} without touching wyxr.org when the drive is off
    or outside its date window."""
    from datetime import date
    today = date.today()
    settings = pledge_drive.load_settings()
    pct = pledge_drive.fetch_percentage() if pledge_drive.is_active(settings, today) else None
    resp = jsonify(pledge_drive.public_payload(settings, pct, today))
    resp.headers["Cache-Control"] = "public, max-age=60, stale-while-revalidate=300"
    return resp


@app.route("/api/admin/pledge-drive", methods=["GET"])
@require_auth
def admin_pledge_drive_get():
    """Raw settings plus the live percentage, so admins can preview."""
    from datetime import date
    settings = pledge_drive.load_settings()
    return jsonify(pledge_drive.admin_payload(
        settings, pledge_drive.fetch_percentage(), date.today()))


@app.route("/api/admin/pledge-drive", methods=["PUT"])
@require_auth
def admin_pledge_drive_update():
    """Replace the pledge-drive settings. JSON body, so @require_auth is the
    right guard (a JSON PUT always preflights)."""
    from datetime import date
    body = request.get_json(silent=True)
    try:
        settings = pledge_drive.validate_settings(body)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    pledge_drive.save_settings(settings)
    return jsonify(pledge_drive.admin_payload(
        settings, pledge_drive.fetch_percentage(), date.today()))


# ---------------------------------------------------------------------------
# HTML parsing helpers for import
# ---------------------------------------------------------------------------

def _parse_html_events(soup, source_filename):
    """Extract events from parsed HTML. Returns list of dicts."""
    events = []

    # Strategy 1: JSON-LD structured data
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string)
            items = data if isinstance(data, list) else [data]
            for item in items:
                if item.get("@type") in ("Event", "MusicEvent"):
                    evt = _parse_jsonld_event(item, source_filename)
                    if evt:
                        events.append(evt)
        except (json.JSONDecodeError, Exception):
            continue

    if events:
        return events

    # Strategy 2: Common event listing patterns
    selectors = [
        ".event-item", ".event-card", ".event-listing",
        "[class*='event-item']", "[class*='eventItem']",
        "article[class*='event']",
        ".tribe-events-list-event", ".eventlist-event",
    ]
    for selector in selectors:
        listings = soup.select(selector)
        if listings:
            for listing in listings:
                title_el = listing.select_one("h2, h3, h4, [class*='title']")
                date_el = listing.select_one("time, [class*='date']")
                venue_el = listing.select_one("[class*='venue'], [class*='location']")

                title = title_el.get_text(strip=True) if title_el else ""
                if not title:
                    continue

                event_date = None
                if date_el:
                    dt_attr = date_el.get("datetime")
                    if dt_attr:
                        try:
                            event_date = datetime.fromisoformat(
                                dt_attr.replace("Z", "+00:00")
                            ).date().isoformat()
                        except ValueError:
                            pass
                    if not event_date:
                        event_date = date_el.get_text(strip=True)

                venue = venue_el.get_text(strip=True) if venue_el else ""

                events.append({
                    "title": title,
                    "venue": venue,
                    "date": event_date or "",
                    "source": f"import ({source_filename})",
                })

            if events:
                return events

    # Strategy 3: Bandsintown-style links
    event_links = soup.find_all("a", href=lambda h: h and "/e/" in str(h))
    for link in event_links:
        text = link.get_text(separator="|", strip=True)
        parts = [p.strip() for p in text.split("|") if p.strip()]
        if len(parts) >= 3:
            date_str = None
            time_str = None
            for part in parts:
                if re.search(r'(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d', part):
                    # Extract time if present: "Feb 23 - 7:00 PM"
                    time_match = re.search(r'(\d{1,2}:\d{2}\s*(?:AM|PM))', part, re.IGNORECASE)
                    if time_match:
                        time_str = time_match.group(1)
                        date_str = re.sub(r'\s*[-–]?\s*\d{1,2}:\d{2}\s*(?:AM|PM)', '', part, flags=re.IGNORECASE).strip()
                    else:
                        date_str = part
                    break

            evt = {
                "title": parts[0],
                "venue": parts[1] if len(parts) > 2 else "",
                "date": date_str or "",
                "ticket_url": link.get("href", ""),
                "source": f"import ({source_filename})",
            }
            if time_str:
                evt["start_time"] = time_str
            events.append(evt)

    return events


def _parse_jsonld_event(data, source_filename):
    """Parse a JSON-LD Event object into a dict."""
    name = data.get("name", "").strip()
    start_date = data.get("startDate", "")
    if not name or not start_date:
        return None

    try:
        dt = datetime.fromisoformat(start_date.replace("Z", "+00:00"))
        event_date = dt.date().isoformat()
        time_str = format_event_time(dt)
    except ValueError:
        event_date = start_date
        time_str = None

    location = data.get("location", {})
    venue = location.get("name", "") if isinstance(location, dict) else ""
    url = data.get("url")

    result = {
        "title": name,
        "venue": venue,
        "date": event_date,
        "source": f"import ({source_filename})",
    }
    if time_str:
        result["start_time"] = time_str
    if url:
        result["ticket_url"] = url
    return result


# ---------------------------------------------------------------------------
# Prune Old Events
# ---------------------------------------------------------------------------

@app.route("/api/admin/events/prune", methods=["POST"])
@require_auth
def admin_events_prune():
    """Delete events older than today from PostgreSQL."""
    from datetime import date as _date

    today = _date.today().isoformat()
    db_deleted = delete_events_before(today)

    return jsonify({
        "ok": True,
        "deleted": db_deleted,
        "before_date": today,
    })


# ---------------------------------------------------------------------------
# Build Trigger
# ---------------------------------------------------------------------------

@app.route("/api/admin/build/trigger", methods=["POST"])
@require_auth
def admin_trigger_build():
    """Trigger the daily build workflow via GitHub Actions API."""

    github_pat = os.environ.get("GITHUB_PAT", "")
    github_repo = os.environ.get("GITHUB_REPO", "wyxr-memphis/concert-calendar")

    if not github_pat:
        return jsonify({"error": "GITHUB_PAT not configured"}), 500

    resp = http_requests.post(
        f"https://api.github.com/repos/{github_repo}/actions/workflows/daily.yml/dispatches",
        headers={
            "Authorization": f"Bearer {github_pat}",
            "Accept": "application/vnd.github.v3+json",
        },
        json={"ref": "main"},
        timeout=10,
    )

    if resp.status_code == 204:
        return jsonify({"ok": True, "message": "Build triggered"})
    else:
        return jsonify({"error": f"GitHub API returned {resp.status_code}"}), 502


# ---------------------------------------------------------------------------
# Slack Event Handler — image uploads → Claude Vision → DB insert → rebuild
# ---------------------------------------------------------------------------

_SLACK_BOT_TOKEN = os.environ.get("SLACK_BOT_TOKEN", "")
_SLACK_SIGNING_SECRET = os.environ.get("SLACK_SIGNING_SECRET", "")
_SLACK_CHANNEL_ID = os.environ.get("SLACK_CHANNEL_ID", "")

# How far back to look for the message carrying an uploaded file. The caption is
# what authorises processing, so a window too small means the upload is silently
# ignored — anything said in the channel after the upload pushes it out.
SLACK_HISTORY_PAGE_SIZE = 50
SLACK_HISTORY_MAX_PAGES = 4

# File ids already claimed for processing, so a redelivered file_shared event
# cannot start a second Vision extraction of the same flyer. In process memory:
# gunicorn runs a single worker by default, and the retry-header check above
# handles the common case regardless.
_slack_seen_files = {}  # file_id -> monotonic timestamp of the claim
_slack_seen_lock = threading.Lock()
SLACK_FILE_CLAIM_TTL_SECONDS = 60 * 60


def _claim_slack_file(file_id):
    """Claim a file id for processing. False if it was already claimed."""
    now = time.monotonic()
    with _slack_seen_lock:
        for stale in [
            fid for fid, ts in _slack_seen_files.items()
            if now - ts > SLACK_FILE_CLAIM_TTL_SECONDS
        ]:
            _slack_seen_files.pop(stale, None)
        if file_id in _slack_seen_files:
            return False
        _slack_seen_files[file_id] = now
        return True

# Public site origin, used to build admin deep-links in Slack replies.
_SITE_BASE = os.environ.get("SITE_BASE_URL", "https://concert-calendar.wyxr.org").rstrip("/")


def _canonical_venue(venue: str) -> str:
    """Canonical, display-cased venue name.

    Uses the DB venues table first — the same authority _event_dedup_key uses,
    and the only one that collapses "Lamplighter Lounge, Memphis, TN" onto
    "Lamplighter Lounge". Falls back to the config alias map, then to the raw
    string, so an unknown venue is passed through rather than dropped.
    """
    try:
        canon = normalize_venue_from_db(venue)
        if canon and canon[0]:
            return str(canon[0]).strip()
    except Exception:
        pass
    try:
        from src.config import normalize_venue_name
        return normalize_venue_name(venue or "").strip()
    except Exception:
        return (venue or "").strip()


# Human words for the columns a merge can fill, for Slack replies and the
# admin status line ("added image, time").
_FILLED_LABELS = {
    "image_url": "image",
    "start_time": "time",
    "doors_time": "doors time",
    "ticket_url": "ticket link",
    "ticket_price": "price",
    "description": "description",
    "genre": "genre",
    "neighborhood": "neighborhood",
}


def _describe_filled(filled) -> str:
    return ", ".join(_FILLED_LABELS.get(f, f) for f in filled)


def _import_or_enrich(event_dicts):
    """Insert the events that are new; fill the blanks on the ones that exist.

    Shared by the Slack flyer flow and Admin → Import → Confirm. Each dict must
    already carry a normalized title/venue/ISO date. For every event:

      * ``find_fuzzy_duplicate`` finds the active row already describing that
        show (exact dedup_key first, then same-night fuzzy title+venue);
      * a match is passed to ``enrich_event``, which writes only the columns
        the stored row has blank — image, time, ticket link, price,
        description — and never title/venue/date/source. The row lands in
        ``updated`` (something was filled) or ``unchanged`` (nothing to add);
      * no match → inserted in one ``bulk_insert_events`` call at the end.

    Returns ``{"inserted": [rows], "updated": [(row, filled)], "unchanged": [rows]}``.
    """
    to_insert, updated, unchanged = [], [], []
    for d in event_dicts:
        # "_lineup" is the show's acts when the caller has them separately
        # (Vision does); it never reaches the DB — bulk_insert_events and
        # enrich_event write only their column allowlists.
        match = find_fuzzy_duplicate(
            d.get("title", ""), d.get("venue", ""), d.get("date", ""),
            lineup=d.get("_lineup"),
        )
        if not match:
            to_insert.append(d)
            continue
        row, filled = enrich_event(match["id"], d)
        if row is None:
            unchanged.append(match)
        elif filled:
            updated.append((row, filled))
        else:
            unchanged.append(row)
    inserted = bulk_insert_events(to_insert) if to_insert else []
    return {"inserted": inserted, "updated": updated, "unchanged": unchanged}


# Venue strings that mean "I could not tell" — Claude Vision returns one of
# these when the flyer never prints its own venue name (a venue's own monthly
# schedule usually doesn't). They must never reach the calendar as a venue.
_VENUE_PLACEHOLDERS = {
    "",
    "unknown",
    "unknown venue",
    "venue tba",
    "venue tbd",
    "tba",
    "tbd",
    "n/a",
    "na",
    "none",
    "not specified",
    "unspecified",
}

# Filler that can sit between the trigger phrase and the venue name in a
# caption: "add to calendar for the Lamplighter" → "lamplighter".
_CAPTION_VENUE_FILLER = re.compile(r"^(?:for|at|venue|is|the)\b[\s:@,–—-]*")


def _is_placeholder_venue(venue: str) -> bool:
    """True when a venue string carries no actual venue information."""
    return (venue or "").strip().lower().strip(".") in _VENUE_PLACEHOLDERS


def _venue_hint_from_caption(caption: str) -> Optional[str]:
    """Venue named in the Slack caption, e.g. "add to calendar B-Side".

    Resolved strictly against the DB venues table (names + aliases) so leftover
    caption chatter can't invent a venue. Trailing words are trimmed one at a
    time, which lets "add to calendar b-side thanks!" still match "b-side".
    Returns the canonical venue name, or None if nothing in the caption names a
    known venue.
    """
    lowered = (caption or "").lower()
    if "add to calendar" not in lowered:
        return None
    rest = lowered.split("add to calendar", 1)[1]
    rest = rest.strip().strip(":;,.@–—-").strip()
    rest = _CAPTION_VENUE_FILLER.sub("", rest).strip()
    if not rest:
        return None

    words = rest.split()
    for n in range(len(words), 0, -1):
        candidate = " ".join(words[:n]).strip(":;,.!?@–—-")
        if not candidate:
            continue
        try:
            canon = normalize_venue_from_db(candidate)
        except Exception:
            return None
        if canon and canon[0]:
            return str(canon[0]).strip()
    return None


def _slack_escape(text: str) -> str:
    """Escape the three characters Slack treats as markup control chars.

    Without this an artist name containing & or <> breaks the surrounding
    <url|label> link.
    """
    return (
        (text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _verify_slack_signature(raw_body: str, headers) -> bool:
    """Verify Slack request signature using HMAC-SHA256."""
    if not _SLACK_SIGNING_SECRET:
        return False

    timestamp = headers.get("X-Slack-Request-Timestamp", "")
    slack_sig = headers.get("X-Slack-Signature", "")

    if not timestamp or not slack_sig:
        return False

    import time as _time
    try:
        if abs(_time.time() - float(timestamp)) > 300:
            return False
    except (ValueError, TypeError):
        return False

    sig_basestring = f"v0:{timestamp}:{raw_body}"
    expected = "v0=" + hmac.new(
        _SLACK_SIGNING_SECRET.encode(),
        sig_basestring.encode(),
        hashlib.sha256,
    ).hexdigest()

    return hmac.compare_digest(expected, slack_sig)


def _slack_post_message(channel_id: str, text: str):
    """Post a message to a Slack channel via chat.postMessage. Fails silently."""
    if not _SLACK_BOT_TOKEN:
        return
    try:
        http_requests.post(
            "https://slack.com/api/chat.postMessage",
            headers={"Authorization": f"Bearer {_SLACK_BOT_TOKEN}"},
            json={"channel": channel_id, "text": text},
            timeout=10,
        )
    except Exception:
        pass


_SLACK_MAX_DATE_LINES = 5


def _slack_date_line(event, today: date) -> str:
    """One reply line saying which date was read off a flyer and what is wrong with it."""
    read_as = strftime_nopad(event.date, "%a, %b %-d, %Y")
    line = f"• *{_slack_escape(event.artist)}* — I read this as {read_as}"
    if event.date_issue == ISSUE_LAST_YEAR:
        coming = event.date.replace(year=event.date.year + 1)
        return (
            f"{line}, which has passed. {strftime_nopad(coming, '%b %-d, %Y')} is a "
            f"{strftime_nopad(coming, '%A')}, but the flyer says {event.printed_weekday}. "
            "Is this an old flyer?"
        )
    if event.date_issue == ISSUE_WEEKDAY_MISMATCH:
        line += f" (the flyer says {event.printed_weekday}, which doesn't match)"
    if event.date < today:
        return f"{line}, which has passed."
    return f"{line}, which is more than 6 months out."


def _slack_date_lines(events, today: date) -> list:
    lines = [_slack_date_line(e, today) for e in events[:_SLACK_MAX_DATE_LINES]]
    if len(events) > _SLACK_MAX_DATE_LINES:
        lines.append(f"• …and {len(events) - _SLACK_MAX_DATE_LINES} more")
    return lines


def _process_slack_image(file_id: str, channel_id: str):
    """Background thread: download Slack image, extract events via Claude Vision, save, rebuild."""
    try:
        # 1. Get file info
        resp = http_requests.get(
            "https://slack.com/api/files.info",
            headers={"Authorization": f"Bearer {_SLACK_BOT_TOKEN}"},
            params={"file": file_id},
            timeout=10,
        )
        file_info = resp.json().get("file", {})
        download_url = file_info.get("url_private_download") or file_info.get("url_private")
        mimetype = file_info.get("mimetype", "image/jpeg")
        filename = file_info.get("name", "slack_upload.jpg")
        print(f"[slack] file info: name={filename} mimetype={mimetype} url={'yes' if download_url else 'no'}", flush=True)

        if not download_url:
            _slack_post_message(channel_id, "⚠️ Could not retrieve image URL from Slack.")
            return

        # Find message caption via channel history (initial_comment is empty for
        # UI uploads). A limit of 10 silently dropped uploads in a busy channel:
        # anything said after the upload pushes it out of the window, and the
        # caption is what authorises processing at all. Page back further.
        caption = ""
        cursor = None
        for _ in range(SLACK_HISTORY_MAX_PAGES):
            params = {"channel": channel_id, "limit": SLACK_HISTORY_PAGE_SIZE}
            if cursor:
                params["cursor"] = cursor
            history_resp = http_requests.get(
                "https://slack.com/api/conversations.history",
                headers={"Authorization": f"Bearer {_SLACK_BOT_TOKEN}"},
                params=params,
                timeout=10,
            )
            payload = history_resp.json()
            for msg in payload.get("messages", []):
                if any(f.get("id") == file_id for f in msg.get("files", [])):
                    caption = (msg.get("text") or "").lower()
                    break
            if caption:
                break
            cursor = (payload.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                break
        print(f"[slack] caption={caption!r}", flush=True)

        # Only process if caption contains "add to calendar"
        if "add to calendar" not in caption:
            print(f"[slack] ignoring — no 'add to calendar' in caption", flush=True)
            return

        if not mimetype.startswith("image/"):
            return  # Not an image, ignore silently

        # 2. Download the image
        img_resp = http_requests.get(
            download_url,
            headers={"Authorization": f"Bearer {_SLACK_BOT_TOKEN}"},
            timeout=30,
        )
        if img_resp.status_code != 200:
            _slack_post_message(channel_id, "⚠️ Could not download image from Slack.")
            return

        image_bytes = img_resp.content

        # 3. Extract events via Claude Vision
        from src.sources.artifacts import extract_events_from_image_bytes
        from src.config import START_DATE, SCRAPER_END_DATE
        events = extract_events_from_image_bytes(image_bytes, filename, mimetype)

        if not events:
            _slack_post_message(
                channel_id,
                "⚠️ No events could be extracted from that image. Try the admin UI for manual entry.",
            )
            return

        # 4. Resolve the venue before anything keys off it.
        #
        # A venue's own monthly schedule usually never prints the venue name, so
        # Vision comes back with "Unknown Venue" for every act on it. Naming the
        # venue in the caption ("add to calendar B-Side") fixes that, and when a
        # caption names a known venue it wins for the whole image — one flyer is
        # one venue.
        venue_hint = _venue_hint_from_caption(caption)
        if venue_hint:
            print(f"[slack] caption names venue {venue_hint!r} — applying to all events", flush=True)
            for event in events:
                event.venue = venue_hint

        # Without a hint, a placeholder venue can't be inserted — "Unknown Venue"
        # on the public calendar is worse than not adding the show.
        unknown_venue = [e for e in events if _is_placeholder_venue(e.venue)]
        if unknown_venue:
            events = [e for e in events if not _is_placeholder_venue(e.venue)]
            print(
                f"[slack] {len(unknown_venue)} event(s) had no identifiable venue "
                f"and no caption venue — skipped",
                flush=True,
            )
        if not events:
            _slack_post_message(
                channel_id,
                "⚠️ Couldn't tell which venue this flyer is for — nothing was added.\n"
                "Re-upload it with the venue in the caption, like "
                "`add to calendar B-Side`.",
            )
            return

        # 5. Filter to date range. Shows already on the calendar are NOT dropped
        # here any more: _import_or_enrich below fills their blank fields
        # (the flyer image, a start time) and the reply reports them under
        # "existing events updated" instead of pretending they weren't seen.
        events_to_insert = []
        out_of_range = []
        for event in events:
            if not (START_DATE <= event.date <= SCRAPER_END_DATE):
                out_of_range.append(event)
                continue
            events_to_insert.append(event)

        if not events_to_insert:
            msg = "\n".join(
                ["⚠️ Nothing added — no upcoming dates on that image:"]
                + _slack_date_lines(out_of_range, START_DATE)
                + [f"If a date is wrong, add the show in the <{_SITE_BASE}/admin/edit|admin editor>."]
            )
            if unknown_venue:
                msg += (
                    f"\n({len(unknown_venue)} more had no identifiable venue — name the "
                    "venue in the caption, like `add to calendar B-Side`.)"
                )
            _slack_post_message(channel_id, msg)
            return

        # 5b. A multi-act bill is now one event with a joined title ("MDR
        # Showcase: General Labor, …"). That title scores far below the fuzzy
        # bar against a lone act name, so a Ticketmaster "General Labor" row on
        # the same night would no longer be caught above. Check each act on its
        # own and warn — don't skip, since the joined row is usually the one the
        # DJ wants; they merge via the edit link in the reply.
        overlaps = []
        for event in events_to_insert:
            parts = list(event.lineup or [])
            if event.event_name:
                parts.append(event.event_name)
            for part in parts:
                if part == event.artist:
                    continue  # already checked as the title above
                try:
                    if is_fuzzy_duplicate(part, event.venue, event.date.isoformat()):
                        overlaps.append(part)
                except Exception as exc:  # advisory only — never block the insert
                    print(f"[slack] per-act dup check failed for {part!r}: {exc}", flush=True)

        # 6. Host the uploaded image so it can be shown alongside the event —
        # but ONLY when the image depicts a single show. What must be avoided is
        # a venue's month-long schedule thumbnailing the whole flyer onto every
        # row. A gig poster for one night is fine: since 2026-10 Vision returns
        # a multi-act bill as ONE event with a joined title, but the same-venue,
        # same-date test below is kept rather than "exactly one event" so a
        # flyer that lists two shows on one night at one venue still gets its
        # image, and so an off-spec per-act reply still behaves.
        #
        # Keyed on everything extracted (not events_to_insert) so a schedule is
        # still excluded when only one of its shows happens to be new.
        #
        # Slack's url_private needs bot-token auth, so we re-host it publicly.
        # Failure is non-fatal — events still insert without an image.
        hosted_url = None
        distinct_shows = {(_canonical_venue(e.venue).lower(), e.date) for e in events}
        if len(distinct_shows) == 1:
            try:
                hosted_url = upload_image(image_bytes, filename, "event-images")
            except ImageUploadError as exc:
                print(f"[slack] image rejected: {exc}", flush=True)
            if hosted_url:
                print(
                    f"[slack] hosted image at {hosted_url} "
                    f"({len(events)} act(s), one show)",
                    flush=True,
                )
        else:
            print(
                f"[slack] image spans {len(distinct_shows)} venue/date combinations "
                f"— not attaching image to individual events",
                flush=True,
            )

        # Insert into DB
        event_dicts = []
        for e in events_to_insert:
            d = {
                "title": e.artist,
                # Store the canonical name. Vision sometimes returns
                # "Lamplighter Lounge, Memphis, TN", which would otherwise
                # persist as a second venue string on the calendar and in the
                # venue filter even though it dedups to the same key.
                "venue": _canonical_venue(e.venue),
                "date": e.date.isoformat(),
                "source": "artifact",
                "is_active": True,
                "is_featured": False,
            }
            if e.time:
                # "Doors 8 PM, Show 9 PM" off a flyer is stored as start
                # "9 PM" plus doors "8 PM" (time_format.split_start_time).
                start, doors = split_start_time(e.time)
                d["start_time"] = start
                if doors:
                    d["doors_time"] = doors
            if hosted_url:
                d["image_url"] = hosted_url
            if e.lineup:
                d["_lineup"] = list(e.lineup)  # for the shared-bill match only
            event_dicts.append(d)

        # New shows insert; shows already on the calendar get their blank
        # fields filled from this upload (fill-only — nothing stored is
        # replaced). Keep the rows so the reply can deep-link each one to its
        # admin edit page. ON CONFLICT DO NOTHING means a row that collided on
        # a concurrent insert returns nothing, so `inserted` can be shorter
        # than the new events.
        result = _import_or_enrich(event_dicts)
        inserted = result["inserted"]
        updated = result["updated"]
        unchanged = result["unchanged"]
        inserted_ids = {
            (row.get("title"), row.get("venue"), str(row.get("date"))): row.get("id")
            for row in inserted
        }

        if not inserted and not updated:
            n_same = len(unchanged)
            msg = (
                f"ℹ️ Nothing new — {n_same} event{'s' if n_same != 1 else ''} on that image "
                f"{'are' if n_same != 1 else 'is'} already on the calendar with nothing to add."
            )
            if unknown_venue:
                msg += (
                    f"\n({len(unknown_venue)} more had no identifiable venue — name the "
                    "venue in the caption, like `add to calendar B-Side`.)"
                )
            _slack_post_message(channel_id, msg)
            return

        # 7. Trigger GitHub Actions rebuild
        github_pat = os.environ.get("GITHUB_PAT", "")
        github_repo = os.environ.get("GITHUB_REPO", "wyxr-memphis/concert-calendar")
        build_triggered = False
        if github_pat:
            build_resp = http_requests.post(
                f"https://api.github.com/repos/{github_repo}/actions/workflows/daily.yml/dispatches",
                headers={
                    "Authorization": f"Bearer {github_pat}",
                    "Accept": "application/vnd.github.v3+json",
                },
                json={"ref": "main"},
                timeout=10,
            )
            build_triggered = build_resp.status_code == 204

        # 8. Post results back to Slack
        lines = []
        n = len(inserted)
        if inserted:
            lines.append(f"✅ *{n} event{'s' if n != 1 else ''} added from image:*")
        for e in events_to_insert:
            # Must match what was stored, which is the canonical venue.
            venue = _canonical_venue(e.venue)
            event_id = inserted_ids.get((e.artist, venue, e.date.isoformat()))
            if not event_id:
                continue  # merged into an existing row, or collided on insert
            date_str = strftime_nopad(e.date, "%a %b %-d")
            # /admin/edit (no .html) — vercel.json sets cleanUrls, so the
            # .html form would 308-redirect here.
            edit_url = f"{_SITE_BASE}/admin/edit?id={event_id}"
            # Slack mrkdwn link: <url|label>
            lines.append(
                f"• <{edit_url}|{_slack_escape(e.artist)}> — {venue} — {date_str}"
            )
        if updated:
            n_up = len(updated)
            lines.append(
                f"🔄 *{n_up} existing event{'s' if n_up != 1 else ''} updated:*"
            )
            for row, filled in updated:
                # The STORED title/venue, not the OCR'd one — the row the DJ
                # will see in the editor is the one that already existed.
                row_date = row.get("date")
                date_str = (
                    strftime_nopad(row_date, "%a %b %-d")
                    if hasattr(row_date, "strftime") else str(row_date)
                )
                edit_url = f"{_SITE_BASE}/admin/edit?id={row.get('id')}"
                lines.append(
                    f"• <{edit_url}|{_slack_escape(row.get('title') or '')}> — "
                    f"{_slack_escape(row.get('venue') or '')} — {date_str} "
                    f"(added {_describe_filled(filled)})"
                )
        if unchanged:
            n_same = len(unchanged)
            lines.append(
                f"ℹ️ {n_same} event{'s' if n_same != 1 else ''} already on the calendar "
                "— nothing new to add."
            )
        lines.append("\n_Titles link to the admin editor._")
        if overlaps:
            names = ", ".join(f"\"{_slack_escape(n)}\"" for n in dict.fromkeys(overlaps))
            lines.append(
                f"⚠️ {names} may already be on the calendar for that night — "
                "check for a duplicate."
            )
        for e in events_to_insert:
            if e.date_issue:
                lines.append(
                    f"⚠️ Check the date: the flyer says {e.printed_weekday} for "
                    f"{_slack_escape(e.artist)}, but "
                    f"{strftime_nopad(e.date, '%b %-d, %Y')} is a {strftime_nopad(e.date, '%A')}."
                )
        # Ordinary past dates on a month schedule are expected; only mention
        # shows skipped because the weekday points at last year.
        last_year = [e for e in out_of_range if e.date_issue == ISSUE_LAST_YEAR]
        if last_year:
            lines.append("⚠️ Not added:")
            lines.extend(_slack_date_lines(last_year, START_DATE))
        if unknown_venue:
            lines.append(
                f"⚠️ Skipped {len(unknown_venue)} event(s) with no identifiable venue. "
                "Name the venue in the caption (`add to calendar B-Side`) to include them."
            )
        if build_triggered:
            lines.append("📅 Calendar rebuild triggered — live in ~2 minutes")

        _slack_post_message(channel_id, "\n".join(lines))

    except Exception as exc:
        # The full exception goes to the Render logs, which are access
        # controlled. The channel gets a generic line: #wyxr-concert-calendar
        # has the whole station in it, and an exception string here has
        # previously carried connection strings, file paths and API responses.
        print(f"[slack] Error processing image: {exc!r}", flush=True)
        try:
            _slack_post_message(
                channel_id,
                "⚠️ Something went wrong processing that image. "
                "The error has been logged — try again, or add the event in the admin UI.",
            )
        except Exception:
            pass


@app.route("/api/slack/events", methods=["POST"])
def slack_events():
    """Handle Slack event webhook (file uploads → Claude Vision → DB insert → rebuild)."""
    raw_body_bytes = request.get_data()
    raw_body = raw_body_bytes.decode("utf-8", errors="replace")

    # Verify Slack request signature before processing any payload
    if not _verify_slack_signature(raw_body, request.headers):
        return jsonify({"error": "Invalid signature"}), 403

    try:
        body = json.loads(raw_body) if raw_body else {}
    except json.JSONDecodeError:
        return jsonify({"error": "Invalid JSON"}), 400

    # URL verification challenge (sent by Slack during app setup)
    if body.get("type") == "url_verification":
        return jsonify({"challenge": body.get("challenge")})

    # Handle file_shared event — caption check happens inside background thread via files.info
    event = body.get("event", {})
    event_type = event.get("type")
    print(f"[slack] event type={event_type} keys={list(event.keys())}", flush=True)

    if event_type == "file_shared":
        channel_id = event.get("channel_id") or event.get("channel")
        file_id = event.get("file_id")
        print(f"[slack] file_shared channel_id={channel_id} file_id={file_id} expected={_SLACK_CHANNEL_ID}", flush=True)

        # Slack redelivers an event when it does not see a 2xx quickly enough.
        # Vision extraction runs in a background thread, so a redelivery would
        # start a second extraction of the same flyer and insert it twice — the
        # fuzzy-duplicate check was the only thing standing in the way.
        retry_num = request.headers.get("X-Slack-Retry-Num")
        if retry_num:
            print(
                f"[slack] ignoring retry #{retry_num} "
                f"(reason={request.headers.get('X-Slack-Retry-Reason')}) for file {file_id}",
                flush=True,
            )
            return jsonify({"ok": True})

        if _SLACK_CHANNEL_ID and channel_id != _SLACK_CHANNEL_ID:
            print(f"[slack] ignoring — channel mismatch", flush=True)
            return jsonify({"ok": True})

        if file_id and channel_id:
            # Slack can also deliver file_shared more than once without marking
            # it a retry, so claim the file id before starting work.
            if not _claim_slack_file(file_id):
                print(f"[slack] ignoring — file {file_id} already being processed", flush=True)
                return jsonify({"ok": True})
            print(f"[slack] starting background thread for file {file_id}", flush=True)
            threading.Thread(
                target=_process_slack_image,
                args=(file_id, channel_id),
                daemon=True,
            ).start()

    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# Public API v1 — key-authenticated, CORS open
# ---------------------------------------------------------------------------

def _validate_api_key(req):
    """Returns (key_row, None) on success or (None, error_response) on failure."""
    key = req.headers.get("X-API-Key") or req.args.get("api_key")
    if not key:
        return None, ({"error": "Missing API key. Get one at concert-calendar.wyxr.org/api."}, 401)
    row = get_api_key(key)
    if not row or not row["is_active"]:
        return None, ({"error": "Invalid or revoked API key."}, 401)
    return row, None


def _log_api_request_async(key_id, key_prefix, endpoint, query_params, ip, status_code, duration_ms):
    """Fire-and-forget: log an API request in the background."""
    threading.Thread(
        target=log_api_request,
        args=(key_id, key_prefix, endpoint, query_params, ip, status_code, duration_ms),
        daemon=True,
    ).start()


@app.route("/api/v1/events", methods=["GET"])
@cross_origin()
def v1_events():
    """Authenticated public events API with extended filters."""
    import time as _time
    t0 = _time.time()

    key_row, err = _validate_api_key(request)
    if err:
        return jsonify(err[0]), err[1]

    start_date = request.args.get("start_date")
    end_date = request.args.get("end_date")
    featured_only = request.args.get("featured_only", "").lower() == "true"
    neighborhood = request.args.get("neighborhood")
    venue = request.args.get("venue")
    limit = request.args.get("limit", 100, type=int)

    events = get_v1_events(
        start_date=start_date,
        end_date=end_date,
        featured_only=featured_only,
        neighborhood=neighborhood,
        venue=venue,
        limit=limit,
    )

    duration_ms = int((_time.time() - t0) * 1000)
    _log_api_request_async(
        str(key_row["id"]),
        key_row.get("key_prefix"),
        "/api/v1/events",
        request.query_string.decode()[:500],
        request.remote_addr,
        200,
        duration_ms,
    )

    resp = jsonify(serialize_list(events))
    resp.headers["Cache-Control"] = "public, max-age=300"
    return resp


@app.route("/api/v1/venues", methods=["GET"])
@cross_origin()
def v1_venues():
    """Authenticated venues list."""
    key_row, err = _validate_api_key(request)
    if err:
        return jsonify(err[0]), err[1]

    venues = get_all_venues()
    data = [
        {
            "name": v["name"],
            "neighborhood": v.get("neighborhood"),
        }
        for v in venues
    ]
    _log_api_request_async(
        str(key_row["id"]), key_row.get("key_prefix"),
        "/api/v1/venues", "", request.remote_addr, 200, 0,
    )
    return jsonify(data)


@app.route("/api/v1/neighborhoods", methods=["GET"])
@cross_origin()
def v1_neighborhoods():
    """Authenticated neighborhoods list."""
    key_row, err = _validate_api_key(request)
    if err:
        return jsonify(err[0]), err[1]

    rows = get_neighborhoods_with_counts()
    _log_api_request_async(
        str(key_row["id"]), key_row.get("key_prefix"),
        "/api/v1/neighborhoods", "", request.remote_addr, 200, 0,
    )
    resp = jsonify([
        {"name": r["neighborhood"], "event_count": r["event_count"]}
        for r in rows
    ])
    return resp


# ---------------------------------------------------------------------------
# Admin API Key Endpoints
# ---------------------------------------------------------------------------

@app.route("/api/admin/api-keys", methods=["GET"])
@require_auth
def admin_api_keys_list():
    """List all API keys."""
    keys = list_api_keys()
    result = []
    for k in keys:
        d = serialize_event(k)
        # The plaintext is not in the database at all any more — key_prefix is
        # stored alongside the hash purely so a key is identifiable in this list.
        d["key_display"] = (d.get("key_prefix") or "") + "..." if d.get("key_prefix") else "—"
        d.pop("key_hash", None)
        result.append(d)
    return jsonify(result)


@app.route("/api/admin/api-keys", methods=["POST"])
@require_auth
def admin_api_keys_create():
    """Create a new API key."""
    body = request.get_json(silent=True) or {}
    name = (body.get("name") or "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400

    row = create_api_key(
        name=name,
        email=(body.get("email") or "").strip() or None,
        notes=(body.get("notes") or "").strip() or None,
    )
    d = serialize_event(row)
    d.pop("key_hash", None)
    # create_api_key puts the plaintext in "key". It was never stored, so this
    # response is genuinely the only chance to read it.
    return jsonify(d), 201


@app.route("/api/admin/api-keys/<key_id>", methods=["PUT"])
@require_auth
def admin_api_keys_update(key_id):
    """Update name/email/notes/is_active on an API key."""
    body = request.get_json(silent=True) or {}
    allowed = ["name", "email", "notes", "is_active"]
    kwargs = {k: body[k] for k in allowed if k in body}
    row = update_api_key(key_id, **kwargs)
    if not row:
        return jsonify({"error": "API key not found"}), 404
    d = serialize_event(row)
    d["key_display"] = (d.get("key_prefix") or "") + "..." if d.get("key_prefix") else "—"
    d.pop("key_hash", None)
    return jsonify(d)


@app.route("/api/admin/api-keys/<key_id>", methods=["DELETE"])
@require_auth
def admin_api_keys_revoke(key_id):
    """Revoke an API key (set is_active=false)."""
    row = update_api_key(key_id, is_active=False)
    if not row:
        return jsonify({"error": "API key not found"}), 404
    return jsonify({"ok": True})


@app.route("/api/admin/api-keys/<key_id>/usage", methods=["GET"])
@require_auth
def admin_api_keys_usage(key_id):
    """Usage stats for an API key: requests/day last 30 days."""
    days = request.args.get("days", 30, type=int)
    rows = get_api_key_usage(key_id, days=days)
    return jsonify([
        {"day": r["day"].isoformat(), "requests": r["requests"]}
        for r in rows
    ])


# ---------------------------------------------------------------------------
# Public API Key Request Endpoint
# ---------------------------------------------------------------------------

@app.route("/api/request-key", methods=["POST"])
@cross_origin()
def public_request_api_key():
    """Accept a public API key request (pending admin approval)."""
    body = request.get_json(silent=True) or {}

    name = (body.get("name") or "").strip()
    email = (body.get("email") or "").strip()
    company = (body.get("company") or "").strip() or None
    use_case = (body.get("use_case") or "").strip() or None

    errors = []
    if not name:
        errors.append("Name is required")
    if not is_valid_email(email):
        errors.append("A valid email is required")
    if errors:
        return jsonify({"error": ", ".join(errors)}), 400

    create_api_key_request(name=name, email=email, company=company, use_case=use_case)
    return jsonify({"ok": True}), 201


# ---------------------------------------------------------------------------
# Admin API Key Request Endpoints
# ---------------------------------------------------------------------------

@app.route("/api/admin/api-key-requests", methods=["GET"])
@require_auth
def admin_api_key_requests_list():
    """List API key requests, optionally filtered by status."""
    status = request.args.get("status")
    rows = list_api_key_requests(status=status)
    return jsonify(serialize_list(rows))


@app.route("/api/admin/api-key-requests/<request_id>/approve", methods=["POST"])
@require_auth
def admin_api_key_requests_approve(request_id):
    """Approve a key request — generates a real key and emails the requester."""
    rows = list_api_key_requests()
    req = next((r for r in rows if str(r["id"]) == request_id), None)
    if not req:
        return jsonify({"error": "Request not found"}), 404
    if req["status"] != "pending":
        return jsonify({"error": f"Request already {req['status']}"}), 400

    key_row = create_api_key(
        name=req["name"],
        email=req["email"],
        notes=f"Company: {req['company'] or '—'}  Use case: {req['use_case'] or '—'}",
    )
    update_api_key_request(request_id, "approved", api_key_id=str(key_row["id"]))
    d = serialize_event(key_row)
    d.pop("key_hash", None)
    # The admin UI reads data.key.key — the one-time plaintext.
    return jsonify({"ok": True, "key": d}), 201


@app.route("/api/admin/api-key-requests/<request_id>/reject", methods=["POST"])
@require_auth
def admin_api_key_requests_reject(request_id):
    """Reject an API key request."""
    update_api_key_request(request_id, "rejected")
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# Admin health-check — signed read-only aggregation for the nightly audit runner
# ---------------------------------------------------------------------------

def require_health_token(fn):
    """Bearer-token auth for the nightly audit runner.

    Separate from the JWT @require_auth decorator: that one is for interactive
    admin sessions; this one is for a sandboxed server-to-server caller that
    cannot hold a JWT and cannot reach Postgres directly.
    """
    @wraps(fn)
    def wrapper(*args, **kwargs):
        expected = os.environ.get("HEALTH_CHECK_TOKEN")
        if not expected:
            return jsonify({"error": "health endpoint not configured"}), 503
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return jsonify({"error": "unauthorized"}), 401
        provided = auth_header[7:]
        if not secrets.compare_digest(provided, expected):
            return jsonify({"error": "unauthorized"}), 401
        return fn(*args, **kwargs)
    return wrapper


def _now_z():
    """UTC ISO 8601 with a Z suffix."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _iso_z(dt):
    """Serialize an aware datetime as ISO 8601 with a Z suffix; None passes through."""
    if dt is None:
        return None
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


# Synthetic entries written to scrape_logs.details.sources[] by src/main.py
# that aren't actual data fetchers — "Database" is the post-merge count,
# "Events JSON" is its fallback, "Venue Websites" is a wrapper around the
# individual venue runs. Excluded from the scrapers block.
_SYNTHETIC_SOURCE_NAMES = {"Database", "Events JSON", "Venue Websites"}


def _expected_scraper_source_names():
    """Source names that should appear in scrape_logs.details.sources[].

    Matches the literal source_name values emitted by src/sources/*.py on
    success (scraper:ticketmaster, artifact, Venue: <canonical>), so the
    runner can tell "never logged" from "recently succeeded." Venues with
    scraper='manual_only' are skipped — they don't run.
    """
    from src.config import VENUES
    names = {"scraper:ticketmaster", "artifact"}
    for v in VENUES.values():
        if v.get("scraper") == "manual_only":
            continue
        names.add(f"Venue: {v['name']}")
    return names


def _canonical_source_name(name):
    """Map a logged source name onto the name we'd emit for it today.

    Venue scrapers are logged as "Venue: <display name>", and renaming a venue
    changes that string — so old build logs carry a name no longer in VENUES.
    Resolving through the venue's aliases folds those onto the current name
    instead of leaving a frozen entry that ages into a false staleness alert.

    Returns (canonical_name, is_retired). is_retired means "nothing will run
    this again", which happens two ways: the venue is gone from VENUES entirely,
    or it is still configured but switched to scraper='manual_only'. Both leave
    entries in old build logs that no future build will refresh, so both must be
    retired — otherwise the entry ages past the staleness threshold and warns
    every day until it falls out of the 30-build window, and it inflates the
    "N/M clean" denominator with a scraper that cannot run. Retired is a real
    signal either way and stays visible in the report rather than being dropped.
    """
    if not name.startswith("Venue: "):
        return name, False
    from src.config import VENUES, resolve_venue_name
    canonical = resolve_venue_name(name[len("Venue: "):])
    if canonical is None:
        return name, True
    # _expected_scraper_source_names() already skips manual_only venues, so
    # without this the two disagree and the venue is counted but never logged.
    disabled = any(v["name"] == canonical and v.get("scraper") == "manual_only"
                   for v in VENUES.values())
    return f"Venue: {canonical}", disabled


def _health_scrapers():
    """Most recent per-source run extracted from calendar-build logs.

    scrape_logs stores one row per entire build (scraper_name='calendar-build')
    with per-source results nested in the details JSONB — mirrors what the
    admin Scrapers tab already does via get_scraper_status_summary().
    """
    recent = health_recent_build_logs(limit=30)
    now_utc = datetime.now(timezone.utc)
    per_source = {}

    for log in recent:
        details = log.get("details")
        if not details:
            continue
        if isinstance(details, str):
            try:
                details = json.loads(details)
            except Exception:
                continue
        for src in details.get("sources", []):
            logged_name = src.get("name") or ""
            if not logged_name or logged_name in _SYNTHETIC_SOURCE_NAMES:
                continue
            name, retired = _canonical_source_name(logged_name)
            # Logs are walked newest-first, so the first hit for a name is its
            # most recent run — a renamed venue keeps the newer entry.
            if name in per_source:
                continue
            started = log.get("started_at")
            hours = round((now_utc - started).total_seconds() / 3600.0, 1) if started else None
            # events_found is the pre-date-filter parse count; "events" is what
            # survived the 6-month window. A scraper that parsed fine but had
            # everything filtered out is working, so staleness/zero checks read
            # events_found. Older log rows only carry "events".
            found = src.get("events_found")
            if found is None:
                found = src.get("events")
            per_source[name] = {
                "name": name,
                "last_run_at": _iso_z(started),
                "last_run_status": "success" if src.get("success") else "failed",
                "last_result_count": found,
                "last_result_count_after_filter": src.get("events"),
                "hours_since_last_run": hours,
                "retired": retired,
            }

    for name in _expected_scraper_source_names():
        if name not in per_source:
            per_source[name] = {
                "name": name,
                "last_run_at": None,
                "last_run_status": None,
                "last_result_count": None,
                "last_result_count_after_filter": None,
                "hours_since_last_run": None,
                "retired": False,
            }

    return sorted(per_source.values(), key=lambda x: x["name"])


_PUBLIC_SUMMARY_CACHE = {"data": None, "expires_at": 0.0}
_PUBLIC_SUMMARY_TTL_SEC = 60

# Thresholds — calibrated against scripts/nightly_health_check.py so the
# public page doesn't go red over the same noise the Slack alert tolerates.
# "error" is reserved for user-visible breakage; a single flaky venue
# scraper is "degraded," not "error."
_SCRAPER_STALE_HOURS = 36
_LAST_BUILD_STALE_HOURS = 36
_TM_DEGRADED_ERRORS = 1
_TM_ERROR_ERRORS = 5


def _sanitize_scraper_status(s):
    if s["last_run_status"] == "failed":
        return "failed"
    if s["last_run_status"] is None:
        return "unknown"
    hrs = s.get("hours_since_last_run")
    if hrs is not None and hrs > _SCRAPER_STALE_HOURS:
        return "stale"
    return "ok"


def _derive_overall_status(scrapers, tm, events, last_build_age_hours):
    if events["total"] == 0:
        return "error"
    if last_build_age_hours is not None and last_build_age_hours > _LAST_BUILD_STALE_HOURS:
        return "error"
    if (tm["errors_24h"] or 0) >= _TM_ERROR_ERRORS:
        return "error"
    if scrapers and all(s["status"] == "failed" for s in scrapers):
        return "error"
    if any(s["status"] in ("failed", "stale", "unknown") for s in scrapers):
        return "degraded"
    if (tm["errors_24h"] or 0) >= _TM_DEGRADED_ERRORS:
        return "degraded"
    return "ok"


def _public_summary_payload():
    events = health_events_14d()
    raw_scrapers = _health_scrapers()
    tm = health_ticketmaster()
    # Retired sources are names left behind in old build logs by a rename or a
    # removed venue — nothing runs them, so they'd sit permanently "stale" and
    # hold the whole page at "degraded". The Slack report lists them instead.
    scrapers = [
        {
            "name": s["name"],
            "last_run_at": s["last_run_at"],
            "status": _sanitize_scraper_status(s),
        }
        for s in raw_scrapers
        if not s.get("retired")
    ]
    last_build_row = (health_recent_build_logs(1) or [{}])[0]
    last_build_started = last_build_row.get("started_at")
    last_build_age_hours = None
    if last_build_started is not None:
        last_build_age_hours = (
            datetime.now(timezone.utc) - last_build_started
        ).total_seconds() / 3600.0
    return {
        "api_status": _derive_overall_status(scrapers, tm, events, last_build_age_hours),
        "generated_at": _now_z(),
        "last_build_at": _iso_z(last_build_started),
        "upcoming_events_14d": {
            "total": events["total"],
            "by_day": events["by_day"],
        },
        "scrapers": scrapers,
        "ticketmaster": {
            "errors_24h": tm["errors_24h"],
            "last_success": tm["last_successful_run_at"],
        },
    }


@app.route("/api/health/summary", methods=["GET"])
@cross_origin(origins="*")
def public_health_summary():
    import time
    now = time.time()
    if _PUBLIC_SUMMARY_CACHE["data"] and _PUBLIC_SUMMARY_CACHE["expires_at"] > now:
        return jsonify(_PUBLIC_SUMMARY_CACHE["data"])
    try:
        payload = _public_summary_payload()
    except Exception:
        app.logger.exception("public health summary failed")
        return jsonify({"api_status": "error", "generated_at": _now_z()}), 503
    _PUBLIC_SUMMARY_CACHE["data"] = payload
    _PUBLIC_SUMMARY_CACHE["expires_at"] = now + _PUBLIC_SUMMARY_TTL_SEC
    return jsonify(payload)


@app.route("/api/admin/health-check", methods=["GET"])
@require_health_token
def admin_health_check():
    blocks = {}
    errors = []

    # Each block runs in isolation so one failing query doesn't kill the rest.
    # The response body never carries the exception message, query text, or
    # traceback — only the block name + exception class.
    for block_name, fn in (
        ("events_14d", health_events_14d),
        ("scrapers", _health_scrapers),
        ("submissions", health_submissions),
        ("ticketmaster", health_ticketmaster),
    ):
        try:
            blocks[block_name] = fn()
        except Exception as e:
            app.logger.exception("health-check: %s block failed", block_name)
            errors.append(f"{block_name}: {type(e).__name__}")

    if errors:
        return jsonify({
            "error": "; ".join(errors),
            "partial": blocks,
            "generated_at": _now_z(),
        }), 500

    return jsonify({"generated_at": _now_z(), **blocks})


# ---------------------------------------------------------------------------
# Admin session control and audit log
# ---------------------------------------------------------------------------

@app.route("/api/admin/revoke-sessions", methods=["POST"])
@require_bearer_auth
def admin_revoke_sessions():
    """Invalidate every admin token, including the caller's own.

    For a leaked or forgotten session. The previous remedy was rotating
    ADMIN_SECRET_KEY on Render, which needs a redeploy and dashboard access.

    Deliberately require_bearer_auth, not require_auth: this is a
    state-changing action worth protecting from a cross-site POST even though
    it takes no body.
    """
    try:
        epoch = bump_admin_token_epoch()
    except Exception as e:
        print(f"[auth] Could not bump the token epoch: {e}", flush=True)
        return jsonify({"error": "Could not revoke sessions — try again"}), 503

    # Stop honouring old tokens in this worker immediately rather than after the
    # cache TTL; the others pick it up within TOKEN_EPOCH_CACHE_SECONDS.
    invalidate_epoch_cache()
    return jsonify({
        "ok": True,
        "epoch": epoch,
        "message": "All admin sessions revoked. You will need to log in again.",
    })


@app.route("/api/admin/audit-log", methods=["GET"])
@require_auth
def admin_audit_log():
    """Recent state-changing admin actions, newest first."""
    try:
        limit = int(request.args.get("limit", 200))
    except (TypeError, ValueError):
        limit = 200
    return jsonify(serialize_list(get_admin_audit_log(limit=limit)))


# ---------------------------------------------------------------------------
# Public event permalinks
# ---------------------------------------------------------------------------

@app.route("/e/<event_id>", methods=["GET", "HEAD"])
def event_permalink(event_id):
    """Server-rendered page for a single event, for sharing and for crawlers.

    Reached as ``concert-calendar.wyxr.org/e/<id>`` — Vercel rewrites that path
    here (see ``vercel.json``) so the shared link stays on the public domain
    while the HTML is rendered from the database, always current.

    The id is validated as a UUID *before* it reaches the query: passing a
    non-UUID string to a ``uuid`` column raises, and a raised error inside a
    cursor block leaves the transaction poisoned for the next statement.
    """
    try:
        uuid.UUID(str(event_id))
    except (ValueError, AttributeError, TypeError):
        return _event_page_response(render_missing_page(_SITE_BASE), 404)

    try:
        row = get_event_by_id(event_id)
    except Exception as e:
        # Transient Postgres timeouts happen; do not tell the reader the show
        # was deleted when the query simply failed, and do not let a crawler
        # index the failure.
        print(f"[event_page] lookup failed for {event_id}: {e}")
        return _event_page_response(
            render_missing_page(
                _SITE_BASE,
                heading="Temporarily unavailable",
                message="We could not load this show just now. Please try again.",
            ),
            503,
        )

    if not row or not row.get("is_active", True):
        return _event_page_response(render_missing_page(_SITE_BASE), 404)

    html_body = render_event_page(serialize_event(row), _SITE_BASE)
    return _event_page_response(html_body, 200)


def _event_page_response(html_body, status):
    resp = make_response(html_body, status)
    resp.headers["Content-Type"] = "text/html; charset=utf-8"
    if status == 200:
        # Long enough that an unfurl storm (a link pasted in a busy channel)
        # hits the CDN rather than the database; short enough that an admin
        # correction shows up quickly.
        resp.headers["Cache-Control"] = "public, max-age=300, s-maxage=900, stale-while-revalidate=3600"
    else:
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Robots-Tag"] = "noindex"
    return resp


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------

@app.route("/health", methods=["GET"])
@app.route("/", methods=["GET", "HEAD"])
def health():
    # status stays "ok" whenever the process can serve traffic — Render's health
    # check hits "/" and a non-200 here takes the service out of rotation.
    # Misconfiguration that degrades behaviour without stopping it is reported
    # in "warnings" instead.
    payload = {"status": "ok"}
    warnings = []
    if SECRET_KEY_IS_EPHEMERAL:
        warnings.append(
            "ADMIN_SECRET_KEY is not set — admin tokens are signed with a "
            "per-process random key, so sessions break on restart and across workers."
        )
    if warnings:
        payload["warnings"] = warnings
    return jsonify(payload)




if __name__ == "__main__":
    # Never default to the Werkzeug debugger: it exposes an interactive Python
    # console on any traceback. Production runs under gunicorn and never reaches
    # this branch, but a stray `python -m backend.app` on a public host would.
    debug = os.environ.get("FLASK_DEBUG", "").lower() in ("1", "true", "yes")
    app.run(debug=debug, port=int(os.environ.get("PORT", 5000)))
