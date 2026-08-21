// Tests the pure `age()` formatter embedded in video_summarizer/ui/index.html.
// The function is delimited by `// @age-start` / `// @age-end` comments and
// evaluated in isolation, so it must not reference anything else in the page.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const html = readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)), '../../video_summarizer/ui/index.html'), 'utf8');
const m = html.match(/\/\/ @age-start\n([\s\S]*?)\/\/ @age-end/);
assert.ok(m, 'index.html must contain an // @age-start … // @age-end block');
const age = new Function(`${m[1]}; return age;`)();

const NOW = new Date('2026-08-20T12:00:00');
const H = 3600e3, D = 24 * H;
const iso = ms => new Date(NOW - ms).toISOString();

test('upload date buckets (YYYYMMDD, relative to midnight of that day)', () => {
  const ymd = d => `${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, '0')}${String(d.getDate()).padStart(2, '0')}`;
  assert.equal(age(ymd(new Date('2026-08-20T00:00:00')), null, NOW), '12h ago');
  assert.equal(age(ymd(new Date('2026-08-17T00:00:00')), null, NOW), '3d ago');
  assert.equal(age(ymd(new Date('2026-07-30T00:00:00')), null, NOW), '3w ago');
  assert.equal(age(ymd(new Date('2026-05-01T00:00:00')), null, NOW), '3mo ago');
  assert.equal(age(ymd(new Date('2024-06-01T00:00:00')), null, NOW), '2y ago');
});

test('iso fallback buckets', () => {
  assert.equal(age(null, iso(20e3), NOW), 'just now');
  assert.equal(age(null, iso(5 * 60e3), NOW), '5m ago');
  assert.equal(age(null, iso(59 * 60e3), NOW), '59m ago');
  assert.equal(age(null, iso(H), NOW), '1h ago');
  assert.equal(age(null, iso(23 * H), NOW), '23h ago');
  assert.equal(age(null, iso(D), NOW), '1d ago');
  assert.equal(age(null, iso(13 * D), NOW), '13d ago');
  assert.equal(age(null, iso(14 * D), NOW), '2w ago');
  assert.equal(age(null, iso(55 * D), NOW), '7w ago');
  assert.equal(age(null, iso(56 * D), NOW), '1mo ago');
  assert.equal(age(null, iso(364 * D), NOW), '11mo ago');
  assert.equal(age(null, iso(366 * D), NOW), '1y ago');
  assert.equal(age(null, iso(3 * 365 * D), NOW), '3y ago');
});

test('published wins over fallback; garbage yields empty string', () => {
  assert.equal(age('20260817', iso(H), NOW), '3d ago');
  assert.equal(age('NA', null, NOW), '');
  assert.equal(age(null, null, NOW), '');
  assert.equal(age(undefined, undefined, NOW), '');
  assert.equal(age('2026081', null, NOW), '');
});

test('an ISO published_at wins over the YYYYMMDD fallback; the day is used only without it', () => {
  assert.equal(age(iso(5 * H), '20260820', NOW), '5h ago');
  assert.equal(age(iso(6 * H), null, NOW), '6h ago');
  assert.equal(age(null, '20260819', NOW), '1d ago');
  assert.equal(age('NA', '20260819', NOW), '1d ago');
  assert.equal(age('garbage', null, NOW), '');
});
