#!/usr/bin/env python3
"""End-to-end test for the story card: one show as a 9:16 image to share.

Drives docs/index.html in Chromium with the API stubbed. None of this can be
checked any other way: the card is drawn on a canvas, exported as a PNG, and
handed to navigator.share(), which exists only in a browser (and is stubbed
here, since headless Chromium has no share sheet).

What is worth guarding:

  * the shared file really is a 1080x1920 PNG, in both layouts
  * the copied link carries utm_ parameters and opens the show on the
    calendar page (the only page with analytics)
  * the share payload is files only — text or a url alongside makes Instagram
    drop the image
  * a flyer that will not load, or that taints the canvas, falls back to the
    poster layout instead of failing
  * a hostile title reaches the canvas and the preview's alt text inertly
  * Escape closes the sheet and leaves the show underneath open

Set STORY_TEST_DUMP to a directory to keep the rendered cards for a look.

Requires playwright and a Chromium build. Skips cleanly (exit 0) when either is
missing — check for the PASS lines, not just a zero exit.

Usage:
    python scripts/test_story_share_browser.py
"""
import base64
import http.server
import io
import json
import os
import socketserver
import struct
import sys
import threading
import zlib
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from browser_test_util import (  # noqa: E402
    Checker,
    SkipTest,
    find_chrome,
    require_playwright,
    serve_docs,
)

PORT = int(os.environ.get("STORY_TEST_PORT", "8791"))
# A second origin that serves an image with no CORS header. It has to be a
# real server: playwright's route.fulfill() adds Access-Control-Allow-Origin
# to a cross-origin response by itself, which would hide the case.
NOCORS_PORT = PORT + 1
DUMP = os.environ.get("STORY_TEST_DUMP", "")

FLYER = "bbbbbbbb-0000-4000-8000-00000000000a"
PLAIN = "bbbbbbbb-0000-4000-8000-00000000000b"
BROKEN = "bbbbbbbb-0000-4000-8000-00000000000c"
TAINTED = "bbbbbbbb-0000-4000-8000-00000000000d"

PAYLOAD_TITLE = '"><img src=x onerror="window.__storyXss=1"> & The Payloads'


def make_png(width, height):
    """A small striped PNG, so a drawn flyer is visibly not a flat fill."""
    rows = b""
    for y in range(height):
        rows += b"\x00"
        for x in range(width):
            rows += bytes(((x * 7) % 256, (y * 5) % 256, 96)) if (x // 8 + y // 8) % 2 \
                else bytes((213, 55, 39))

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    out = io.BytesIO()
    out.write(b"\x89PNG\r\n\x1a\n")
    out.write(chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)))
    out.write(chunk(b"IDAT", zlib.compress(rows)))
    out.write(chunk(b"IEND", b""))
    return out.getvalue()


def serve_without_cors(port, body):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    def _run():
        socketserver.TCPServer.allow_reuse_address = True
        with socketserver.TCPServer(("127.0.0.1", port), Handler) as httpd:
            httpd.serve_forever()

    threading.Thread(target=_run, daemon=True).start()


def build_events():
    day = (date.today() + timedelta(days=2)).isoformat()
    base = {
        "venue": "Hi Tone", "neighborhood": "Midtown", "date": day,
        "start_time": "8:00 PM", "doors_time": "7:00 PM", "ticket_url": "",
        "description": "", "is_active": True, "is_featured": False,
        "is_wyxr_presents": False,
    }
    return [
        dict(base, id=FLYER, title="Flyer Show with a Long Enough Name to Wrap",
             image_url="https://images.example.com/flyer.png", is_featured=True),
        dict(base, id=PLAIN, title=PAYLOAD_TITLE, image_url=""),
        dict(base, id=BROKEN, title="Broken Flyer Show",
             image_url="https://images.example.com/missing.png"),
        dict(base, id=TAINTED, title="No CORS Flyer Show",
             image_url=f"http://127.0.0.1:{NOCORS_PORT}/nocors.png"),
    ]


# Replaces the platform pieces headless Chromium lacks, and records what the
# page hands them. Runs before any page script.
STUBS = """
window.__shared = [];
window.__copied = [];
window.__canShare = true;
navigator.canShare = (data) => window.__canShare && !!(data && data.files && data.files.length);
navigator.share = async (data) => {
    const file = data.files && data.files[0];
    const entry = { keys: Object.keys(data).sort(), count: (data.files || []).length };
    if (file) {
        entry.name = file.name;
        entry.type = file.type;
        entry.size = file.size;
        const bmp = await createImageBitmap(file);
        entry.width = bmp.width;
        entry.height = bmp.height;
        const buf = new Uint8Array(await file.arrayBuffer());
        let bin = '';
        for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
        entry.b64 = btoa(bin);
    }
    window.__shared.push(entry);
};
Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: async (text) => { window.__copied.push(text); } },
});
"""


def main():
    try:
        sync_playwright = require_playwright()
        chrome = find_chrome()
    except SkipTest as e:
        print(f"SKIP: {e}")
        return 0

    print("Browser story-card test (offline, stubbed API and share sheet)")
    events = build_events()
    flyer_png = make_png(240, 300)
    base = serve_docs(PORT)
    serve_without_cors(NOCORS_PORT, flyer_png)
    check = Checker()

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome)
        page = browser.new_page(viewport={"width": 390, "height": 844})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: d.dismiss())
        page.add_init_script(STUBS)

        def route_api(route):
            url = route.request.url
            if "/api/events" in url:
                body = json.dumps(events)
            elif "/api/calendar-sponsor" in url:
                body = "{}"
            elif "/api/pledge-drive" in url:
                body = '{"active": false}'
            else:
                body = "[]"
            route.fulfill(status=200, content_type="application/json", body=body)

        image_requests = []

        def route_image(route):
            # Covers both the Cloudinary fetch URL (the source is URL-encoded
            # inside it) and the raw source the page falls back to.
            url = route.request.url
            image_requests.append(url)
            if "missing.png" in url or "nocors.png" in url:
                # For nocors.png this is Cloudinary failing, which sends the
                # page to the source itself: the second server, no CORS.
                route.fulfill(status=404, body="")
            else:
                route.fulfill(status=200, content_type="image/png", body=flyer_png,
                              headers={"Access-Control-Allow-Origin": "*"})

        page.route("**/concert-calendar-api.onrender.com/**", route_api)
        page.route("**/res.cloudinary.com/**", route_image)
        page.route("**/images.example.com/**", route_image)

        page.goto(f"{base}/index.html", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3000)
        for _ in range(2):
            if page.locator(f'[data-event-id="{FLYER}"]').count():
                break
            page.locator("#nextMonth").click()
            page.wait_for_timeout(700)

        def sheet_open():
            return page.locator("#storyModal.open").count() > 0

        def open_story(event_id):
            if sheet_open():
                page.keyboard.press("Escape")
                page.wait_for_timeout(200)
            if page.locator("#eventModal.open").count():
                page.keyboard.press("Escape")
                page.wait_for_timeout(500)
            page.locator(f'[data-event-id="{event_id}"]').first.click()
            page.wait_for_timeout(500)
            page.locator(".event-modal-story-btn").click()
            page.wait_for_selector("#storyPreview img", timeout=20000)
            page.wait_for_timeout(200)

        def share():
            before = page.evaluate("window.__shared.length")
            page.locator("#storyShareBtn").click()
            page.wait_for_function(f"window.__shared.length > {before}", timeout=10000)
            return page.evaluate("window.__shared[window.__shared.length - 1]")

        def dump(name, entry):
            if DUMP:
                os.makedirs(DUMP, exist_ok=True)
                with open(os.path.join(DUMP, name), "wb") as f:
                    f.write(base64.b64decode(entry["b64"]))

        # -------------------------------------------------------------------
        check.section("the button")
        page.locator(f'[data-event-id="{FLYER}"]').first.click()
        page.wait_for_timeout(500)
        check.equals("one Share to story button in the modal",
                     page.locator("#eventModalActions .event-modal-story-btn").count(), 1)
        check("Copy link is still there",
              page.locator("#eventModalActions button", has_text="Copy link").count() == 1)
        check("sheet is closed until asked for", not sheet_open())

        # -------------------------------------------------------------------
        check.section("a show with a flyer")
        open_story(FLYER)
        check("sheet opened", sheet_open())
        check.equals("flyer layout", page.locator("#storyPreview").get_attribute("data-layout"), "flyer")
        check("flyer came through Cloudinary at story width",
              any("res.cloudinary.com" in u and "w_1080" in u for u in image_requests),
              "; ".join(image_requests[-3:]))
        check("Share is offered", page.locator("#storyShareBtn").is_visible())
        check("Save image is offered too", page.locator("#storySaveBtn").is_visible())
        check("preview is a blob image",
              (page.locator("#storyPreview img").get_attribute("src") or "").startswith("blob:"))
        entry = share()
        dump("flyer.png", entry)
        check.equals("shared payload is files only", entry["keys"], ["files"])
        check.equals("exactly one file", entry["count"], 1)
        check.equals("it is a PNG", entry["type"], "image/png")
        check.equals("1080 wide", entry["width"], 1080)
        check.equals("1920 tall", entry["height"], 1920)
        check("named for the show", entry["name"].startswith("concert-calendar-flyer-show"), entry["name"])
        story_link = ("https://concert-calendar.wyxr.org/?utm_source=story&utm_medium=social"
                      f"&utm_campaign=share_to_story&utm_content={FLYER}#event={FLYER}")
        check.equals("tracked link copied for the link sticker",
                     page.evaluate("window.__copied"), [story_link])

        check.section("closing the sheet")
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        check("Escape closed the sheet", not sheet_open())
        check("the show underneath stayed open", page.locator("#eventModal.open").count() == 1)
        check.equals("hash still names the show", page.evaluate("location.hash"), f"#event={FLYER}")
        check("focus returned to the button",
              page.evaluate("document.activeElement.classList.contains('event-modal-story-btn')"))
        check("preview was emptied", page.locator("#storyPreview img").count() == 0)

        # -------------------------------------------------------------------
        check.section("a show with no flyer, and a hostile title")
        open_story(PLAIN)
        check.equals("poster layout", page.locator("#storyPreview").get_attribute("data-layout"), "poster")
        entry = share()
        dump("poster.png", entry)
        check.equals("1080 wide", entry["width"], 1080)
        check.equals("1920 tall", entry["height"], 1920)
        check("payload title did not execute", not page.evaluate("window.__storyXss"))
        check("payload stayed text in the alt",
              "onerror" in (page.locator("#storyPreview img").get_attribute("alt") or ""))
        check.equals("no element was parsed out of the title",
                     page.locator("#storyModal img").count(), 1)
        name = entry["name"]
        check("filename is slugged", all(c.isalnum() or c in "-." for c in name), name)

        # -------------------------------------------------------------------
        check.section("a flyer that will not load")
        open_story(BROKEN)
        check.equals("falls back to the poster",
                     page.locator("#storyPreview").get_attribute("data-layout"), "poster")
        entry = share()
        check.equals("still a full-size card", [entry["width"], entry["height"]], [1080, 1920])

        check.section("a flyer whose host sends no CORS header")
        open_story(TAINTED)
        check.equals("falls back to the poster",
                     page.locator("#storyPreview").get_attribute("data-layout"), "poster")
        entry = share()
        check.equals("the card still exports", [entry["width"], entry["height"]], [1080, 1920])

        # -------------------------------------------------------------------
        check.section("a browser with no file sharing")
        page.evaluate("window.__canShare = false")
        open_story(FLYER)
        check("Share is hidden", not page.locator("#storyShareBtn").is_visible())
        check("Save image is the primary button",
              "btn--solid" in (page.locator("#storySaveBtn").get_attribute("class") or ""))
        check("Save image downloads the PNG",
              (page.locator("#storySaveBtn").get_attribute("download") or "").endswith(".png"))
        check("hint explains saving",
              "Save the image" in (page.locator("#storyModalHint").text_content() or ""))

        check.section("closing the show closes the sheet")
        page.go_back()
        page.wait_for_timeout(600)
        check("sheet closed with the show", not sheet_open())
        check("show closed", page.locator("#eventModal.open").count() == 0)

        check.section("the copied link opens the show")
        page.goto(f"{base}/index.html?" + story_link.split("?", 1)[1],
                  wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3000)
        check("the show's detail opened from the story link",
              page.locator("#eventModal.open").count() == 1)
        check("utm parameters are still on the landing URL",
              "utm_campaign=share_to_story" in page.evaluate("location.search"))

        check("no uncaught page errors", not errors, "; ".join(errors[:2]))
        browser.close()

    return check.report("story-card")


if __name__ == "__main__":
    sys.exit(main())
