/**
 * Tests for the event end times docs/index.html publishes: the calendar
 * buttons (Google, Outlook, .ics) and the schema.org endDate.
 *
 * On 2026-12-27 a 10 PM show on Dec 31 ended "20261232T010000": the hour rolled
 * past midnight but the day did not roll into the next month.
 *
 * The helper sources are extracted from the shipped page rather than copied,
 * so this fails if the real implementation regresses.
 *
 * Runs offline. Node only — no npm dependencies, no browser.
 *
 * Usage:
 *     node scripts/test_event_end_times.mjs
 */
import fs from 'fs';
import path from 'path';
import url from 'url';

const ROOT = path.dirname(path.dirname(url.fileURLToPath(import.meta.url)));
const source = fs.readFileSync(path.join(ROOT, 'docs/index.html'), 'utf8');

/** Extract a top-level `function name(...) { ... }` by brace matching. */
function grabFunction(name) {
    const start = source.indexOf(`function ${name}(`);
    if (start < 0) throw new Error(`${name}() not found in docs/index.html`);
    let depth = 0, started = false, i = start;
    for (; i < source.length; i++) {
        if (source[i] === '{') { depth++; started = true; }
        else if (source[i] === '}') {
            depth--;
            if (started && depth === 0) { i++; break; }
        }
    }
    return source.slice(start, i);
}

const constants = source.match(/^\s*const _TT_\w+ = .*;$/gm).join('\n');
const functions = ['_ttClock', '_ttTo24', '_tidyStartTime', '_parseEventStartTime', '_padZ',
    '_chicagoISO', '_buildCalendarData', '_jsonLdEndDate'].map(grabFunction).join('\n');
class DOMParserStub {
    parseFromString() { return { body: { textContent: '' } }; }
}
const { build, endDate } = new Function('DOMParser',
    `${constants}\n${functions}\nreturn { build: _buildCalendarData, endDate: _jsonLdEndDate };`
)(DOMParserStub);

let failures = 0;
function check(label, actual, expected) {
    const ok = actual === expected;
    if (!ok) failures++;
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${label}${ok ? '' : `\n        expected ${expected}\n        actual   ${actual}`}`);
}

console.log('Calendar buttons: three hours after the start, across midnight');
for (const [date, start_time, end, iso] of [
    ['2026-12-31', '10 PM', '20270101T010000', '2027-01-01T01:00:00-06:00'],
    ['2026-12-31', '9:30 PM', '20270101T003000', '2027-01-01T00:30:00-06:00'],
    ['2026-12-31', '9 PM', '20270101T000000', '2027-01-01T00:00:00-06:00'],
    ['2026-12-31', '8 PM', '20261231T230000', '2026-12-31T23:00:00-06:00'],
    ['2027-01-31', '10 PM', '20270201T010000', '2027-02-01T01:00:00-06:00'],
    ['2027-02-28', '11 PM', '20270301T020000', '2027-03-01T02:00:00-06:00'],
    ['2028-02-28', '11 PM', '20280229T020000', '2028-02-29T02:00:00-06:00'],
    ['2027-04-30', '10 PM', '20270501T010000', '2027-05-01T01:00:00-05:00'],
    ['2027-04-15', '10 PM', '20270416T010000', '2027-04-16T01:00:00-05:00'],
]) {
    const cal = build({ id: 'x', title: 'T', venue: 'V', date, start_time });
    const label = `${date} ${start_time}`;
    check(`${label} Google`, new URL(cal.gcalUrl).searchParams.get('dates').split('/')[1], end);
    check(`${label} Outlook`, new URL(cal.outlookUrl).searchParams.get('enddt'), iso);
    check(`${label} .ics`, (await cal.icsBlob.text()).match(/^DTEND[^:]*:(.*?)\r?$/m)[1], end);
}

console.log('Structured data endDate: the listed end, else the date');
for (const [date, start_time, expected] of [
    ['2026-12-31', '9 PM - 1 AM', '2027-01-01T01:00:00-06:00'],
    ['2027-03-13', '9 PM - 1 AM', '2027-03-14T01:00:00-06:00'],
    ['2026-07-15', '4-6pm', '2026-07-15T18:00:00-05:00'],
    ['2026-12-31', '10 PM', '2026-12-31'],
    ['2026-12-28', '9 PM - Late', '2026-12-28'],
    ['2026-12-28', null, '2026-12-28'],
]) {
    check(`${date} ${start_time}`, endDate({ date, start_time }), expected);
}

if (failures) {
    console.log(`\n${failures} check(s) failed.`);
    process.exit(1);
}
console.log('\nAll event end time tests passed.');
