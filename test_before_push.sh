#!/bin/bash

# Pre-push test script - Run this before pushing to main
# Usage: ./test_before_push.sh

set -e

echo "🧪 Running pre-push checks..."
echo ""

# Color codes
GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

PASSED=0
FAILED=0

# Check 1: Environment variables
echo "1️⃣  Checking environment variables..."
if [ -f .env ]; then
    source .env
    if [ -z "$DATABASE_URL" ]; then
        echo -e "${RED}   ✗ DATABASE_URL not set${NC}"
        FAILED=$((FAILED + 1))
    else
        echo -e "${GREEN}   ✓ DATABASE_URL is set${NC}"
        PASSED=$((PASSED + 1))
    fi

    if [ -z "$ADMIN_PASSWORD" ]; then
        echo -e "${RED}   ✗ ADMIN_PASSWORD not set${NC}"
        FAILED=$((FAILED + 1))
    else
        echo -e "${GREEN}   ✓ ADMIN_PASSWORD is set${NC}"
        PASSED=$((PASSED + 1))
    fi
else
    echo -e "${YELLOW}   ⚠ No .env file found (using shell environment)${NC}"
fi
echo ""

# Check 2: Python dependencies
echo "2️⃣  Checking Python dependencies..."
if python3 -c "import flask, psycopg2, requests, bs4" 2>/dev/null; then
    echo -e "${GREEN}   ✓ All required Python packages installed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Missing Python packages${NC}"
    echo "   Run: pip3 install -r requirements.txt --break-system-packages"
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 3: Database connection
echo "3️⃣  Testing database connection..."
if [ -z "$DATABASE_URL" ]; then
    echo -e "${YELLOW}   ⚠ Skipped (no DATABASE_URL)${NC}"
else
    if python3 -c "from backend.db import init_db; init_db()" 2>/dev/null; then
        echo -e "${GREEN}   ✓ Database connection successful${NC}"
        PASSED=$((PASSED + 1))
    else
        echo -e "${RED}   ✗ Database connection failed${NC}"
        echo "   Check your DATABASE_URL format"
        FAILED=$((FAILED + 1))
    fi
fi
echo ""

# Check 4: No API keys in code
echo "4️⃣  Checking for exposed API keys..."
if git grep -iE "(api_key|secret_key|password)\s*=\s*['\"][^'\"]{10,}" src/ backend/ docs/ 2>/dev/null | grep -v ".example" | grep -v "settings.local.json"; then
    echo -e "${RED}   ✗ Found potential API keys in code!${NC}"
    echo "   Remove hardcoded secrets before pushing"
    FAILED=$((FAILED + 1))
else
    echo -e "${GREEN}   ✓ No exposed API keys found${NC}"
    PASSED=$((PASSED + 1))
fi
echo ""

# Check 5: Python syntax
echo "5️⃣  Checking Python syntax..."
SYNTAX_ERRORS=0
for file in $(find src/ backend/ -name "*.py" 2>/dev/null); do
    if ! python3 -m py_compile "$file" 2>/dev/null; then
        echo -e "${RED}   ✗ Syntax error in $file${NC}"
        SYNTAX_ERRORS=$((SYNTAX_ERRORS + 1))
    fi
done
if [ $SYNTAX_ERRORS -eq 0 ]; then
    echo -e "${GREEN}   ✓ All Python files have valid syntax${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Found $SYNTAX_ERRORS file(s) with syntax errors${NC}"
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 6: Health check regression tests (offline — no DB, no network)
echo "6️⃣  Running health check regression tests..."
if python3 scripts/test_health_check.py > /tmp/health_check_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ Health check regression tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Health check regression tests failed${NC}"
    tail -20 /tmp/health_check_tests.log | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 7: Normalization regression tests (offline — no DB, no network)
echo "7️⃣  Running normalization regression tests..."
if python3 scripts/test_normalization.py > /tmp/normalization_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ Normalization regression tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Normalization regression tests failed${NC}"
    tail -20 /tmp/normalization_tests.log | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 8: Front-end escaping regression tests (needs node; skipped if absent)
echo "8️⃣  Running front-end escaping tests..."
if ! command -v node > /dev/null 2>&1; then
    echo -e "${YELLOW}   ⚠ Skipped (node not installed)${NC}"
elif node scripts/test_escaping.mjs > /tmp/escaping_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ Escaping regression tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Escaping regression tests failed${NC}"
    tail -20 /tmp/escaping_tests.log | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 8b: GA4 destination_url shaping (needs node; skipped if absent)
echo "8️⃣b Running analytics URL tests..."
if ! command -v node > /dev/null 2>&1; then
    echo -e "${YELLOW}   ⚠ Skipped (node not installed)${NC}"
elif node scripts/test_analytics_url.mjs > /tmp/analytics_url_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ Analytics URL tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Analytics URL tests failed${NC}"
    tail -20 /tmp/analytics_url_tests.log | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 8c: event end times on the page (needs node; skipped if absent)
echo "8️⃣c Running event end time tests..."
if ! command -v node > /dev/null 2>&1; then
    echo -e "${YELLOW}   ⚠ Skipped (node not installed)${NC}"
elif node scripts/test_event_end_times.mjs > /tmp/event_end_times_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ Event end time tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Event end time tests failed${NC}"
    tail -20 /tmp/event_end_times_tests.log | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 9: Admin auth regression tests (offline — no DB, no network)
echo "9️⃣  Running admin auth regression tests..."
if python3 scripts/test_admin_auth.py > /tmp/admin_auth_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ Admin auth regression tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Admin auth regression tests failed${NC}"
    grep -E "^  FAIL|^FAILED" /tmp/admin_auth_tests.log | tail -20 | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 10: Ticketmaster pagination tests (offline — no network, no API key)
echo "🔟  Running Ticketmaster pagination tests..."
if python3 scripts/test_ticketmaster_pagination.py > /tmp/tm_pagination_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ Ticketmaster pagination tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Ticketmaster pagination tests failed${NC}"
    tail -20 /tmp/tm_pagination_tests.log | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 11: iCalendar feed tests (offline — no DB, no network)
echo "1️⃣1️⃣  Running iCalendar feed tests..."
if python3 scripts/test_ics_feed.py > /tmp/ics_feed_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ iCalendar feed tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ iCalendar feed tests failed${NC}"
    tail -20 /tmp/ics_feed_tests.log | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 12: Event permalink page tests (offline — no DB, no network)
echo "1️⃣2️⃣  Running event permalink page tests..."
if python3 scripts/test_event_page.py > /tmp/event_page_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ Event permalink page tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Event permalink page tests failed${NC}"
    tail -20 /tmp/event_page_tests.log | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 13: Pledge-drive banner tests (offline — no DB, no network)
echo "1️⃣3️⃣  Running pledge-drive banner tests..."
if python3 scripts/test_pledge_drive.py > /tmp/pledge_drive_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ Pledge-drive banner tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Pledge-drive banner tests failed${NC}"
    tail -20 /tmp/pledge_drive_tests.log | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 13c: Update-on-duplicate imports (offline — every DB helper stubbed)
echo "1️⃣3️⃣c Running import merge tests..."
if python3 scripts/test_import_merge.py > /tmp/import_merge_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ Import merge tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Import merge tests failed${NC}"
    grep -E "^  FAIL|^FAILED" /tmp/import_merge_tests.log | tail -20 | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 13b: Society Memphis scraper music filter (offline — no DB, no network)
echo "1️⃣3️⃣b Running Society Memphis scraper tests..."
if python3 scripts/test_society_scraper.py > /tmp/society_scraper_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ Society Memphis scraper tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Society Memphis scraper tests failed${NC}"
    tail -20 /tmp/society_scraper_tests.log | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 13d: MoSH scraper include-pattern filter (offline — no DB, no network)
echo "1️⃣3️⃣d Running MoSH scraper tests..."
if python3 scripts/test_mosh_scraper.py > /tmp/mosh_scraper_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ MoSH scraper tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ MoSH scraper tests failed${NC}"
    tail -20 /tmp/mosh_scraper_tests.log | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 13e: The Country Club scraper (offline — no DB, no network)
echo "1️⃣3️⃣e Running Country Club scraper tests..."
if python3 scripts/test_country_club_scraper.py > /tmp/country_club_scraper_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ Country Club scraper tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Country Club scraper tests failed${NC}"
    tail -20 /tmp/country_club_scraper_tests.log | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 13f: Gigwell scraper, Tin Roof (offline — no DB, no network)
echo "1️⃣3️⃣f Running Gigwell (Tin Roof) scraper tests..."
if python3 scripts/test_gigwell_scraper.py > /tmp/gigwell_scraper_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ Gigwell scraper tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Gigwell scraper tests failed${NC}"
    tail -20 /tmp/gigwell_scraper_tests.log | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 14: Browser XSS test (needs playwright + chromium; skips itself if absent)
echo "1️⃣4️⃣  Running browser XSS test..."
if python3 scripts/test_xss_browser.py > /tmp/xss_browser_tests.log 2>&1; then
    if grep -q "^SKIP:" /tmp/xss_browser_tests.log; then
        echo -e "${YELLOW}   ⚠ $(head -1 /tmp/xss_browser_tests.log)${NC}"
    else
        echo -e "${GREEN}   ✓ Browser XSS test passed${NC}"
        PASSED=$((PASSED + 1))
    fi
else
    echo -e "${RED}   ✗ Browser XSS test failed${NC}"
    grep -E "^  FAIL|^FAILED" /tmp/xss_browser_tests.log | tail -20 | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 15: Browser deep-link test (needs playwright + chromium; skips if absent)
echo "1️⃣5️⃣  Running browser deep-link test..."
if python3 scripts/test_deeplink_browser.py > /tmp/deeplink_tests.log 2>&1; then
    if grep -q "^SKIP:" /tmp/deeplink_tests.log; then
        echo -e "${YELLOW}   ⚠ $(head -1 /tmp/deeplink_tests.log)${NC}"
    else
        echo -e "${GREEN}   ✓ Browser deep-link test passed${NC}"
        PASSED=$((PASSED + 1))
    fi
else
    echo -e "${RED}   ✗ Browser deep-link test failed${NC}"
    grep -E "^  FAIL|^FAILED" /tmp/deeplink_tests.log | tail -20 | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 16: Admin hover-card test (needs playwright + chromium; skips if absent)
echo "1️⃣6️⃣  Running admin hover-card test..."
if python3 scripts/test_admin_hover_browser.py > /tmp/admin_hover_tests.log 2>&1; then
    if grep -q "^SKIP:" /tmp/admin_hover_tests.log; then
        echo -e "${YELLOW}   ⚠ $(head -1 /tmp/admin_hover_tests.log)${NC}"
    else
        echo -e "${GREEN}   ✓ Admin hover-card test passed${NC}"
        PASSED=$((PASSED + 1))
    fi
else
    echo -e "${RED}   ✗ Admin hover-card test failed${NC}"
    grep -E "^  FAIL|^FAILED" /tmp/admin_hover_tests.log | tail -20 | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 16b: Public-page WYXR Pick toggle (needs playwright + chromium; skips if absent)
echo "1️⃣6️⃣b Running public pick-toggle browser test..."
if python3 scripts/test_pick_toggle_browser.py > /tmp/pick_toggle_tests.log 2>&1; then
    if grep -q "^SKIP:" /tmp/pick_toggle_tests.log; then
        echo -e "${YELLOW}   ⚠ $(head -1 /tmp/pick_toggle_tests.log)${NC}"
    else
        echo -e "${GREEN}   ✓ Public pick-toggle browser test passed${NC}"
        PASSED=$((PASSED + 1))
    fi
else
    echo -e "${RED}   ✗ Public pick-toggle browser test failed${NC}"
    grep -E "^  FAIL|^FAILED" /tmp/pick_toggle_tests.log | tail -20 | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 16c: Story-card share sheet (needs playwright + chromium; skips if absent)
echo "1️⃣6️⃣c Running story-card browser test..."
if python3 scripts/test_story_share_browser.py > /tmp/story_share_tests.log 2>&1; then
    if grep -q "^SKIP:" /tmp/story_share_tests.log; then
        echo -e "${YELLOW}   ⚠ $(head -1 /tmp/story_share_tests.log)${NC}"
    else
        echo -e "${GREEN}   ✓ Story-card browser test passed${NC}"
        PASSED=$((PASSED + 1))
    fi
else
    echo -e "${RED}   ✗ Story-card browser test failed${NC}"
    grep -E "^  FAIL|^FAILED" /tmp/story_share_tests.log | tail -20 | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 17: Security headers (browser half needs chromium; skips itself if absent)
echo "1️⃣7️⃣  Running security header tests..."
if python3 scripts/test_security_headers.py > /tmp/security_headers_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ Security header tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Security header tests failed${NC}"
    grep -E "^  FAIL|^  -" /tmp/security_headers_tests.log | tail -20 | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 18: Cloudflare proxy fallback + Eventim queue poll (offline — no network, no key)
echo "1️⃣8️⃣  Running Cloudflare fallback tests..."
if python3 scripts/test_cloudflare_fallback.py > /tmp/cloudflare_fallback_tests.log 2>&1; then
    echo -e "${GREEN}   ✓ Cloudflare fallback tests passed${NC}"
    PASSED=$((PASSED + 1))
else
    echo -e "${RED}   ✗ Cloudflare fallback tests failed${NC}"
    grep -E "^  FAIL|^FAILED" /tmp/cloudflare_fallback_tests.log | tail -20 | sed 's/^/     /'
    FAILED=$((FAILED + 1))
fi
echo ""

# Check 19: Git status
echo "1️⃣9️⃣  Checking git status..."
if git diff --quiet && git diff --staged --quiet; then
    echo -e "${YELLOW}   ⚠ No changes to commit${NC}"
else
    CHANGED=$(git diff --name-only --staged | wc -l)
    echo -e "${GREEN}   ✓ $CHANGED file(s) staged for commit${NC}"
    PASSED=$((PASSED + 1))
fi
echo ""

# Summary
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
if [ $FAILED -eq 0 ]; then
    echo -e "${GREEN}✅ All checks passed! ($PASSED/$((PASSED+FAILED)))${NC}"
    echo ""
    echo "Ready to push? Run:"
    echo "  git push origin main"
    echo ""
    exit 0
else
    echo -e "${RED}❌ Some checks failed ($FAILED failed, $PASSED passed)${NC}"
    echo ""
    echo "Fix the issues above before pushing."
    echo ""
    exit 1
fi
