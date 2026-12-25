import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { parseLog, preview, nestedJson } from './app.mjs';

const payload = { text: 'first\nsecond 雪', nested: { values: [null, false, 3] }, html: '<script>alert(1)</script>' };
const raw = `[tool.result] [intuit] [2026-09-17T07:39:15Z] [${JSON.stringify(payload)}]`;
const entries = parseLog(`${raw}\r\n\n[command] [interpreter] [time] [running: [compile-time expression]]\nmalformed {\n`);
assert.equal(entries.length, 3);
assert.deepEqual(entries[0].data, payload);
assert.equal(preview(entries[0]), payload.text);
assert.equal(entries[1].message, 'running: [compile-time expression]');
assert.equal(entries[1].line, 3);
assert.equal(entries[2].json, false);
assert.equal(entries[2].raw, 'malformed {');
assert.deepEqual(parseLog(JSON.stringify(payload, null, 2))[0].data, payload);
assert.deepEqual(parseLog('[1, null, false]')[0].data, [1, null, false]);
assert.equal(parseLog('{"a":1}\n{"a":2}').length, 2);
assert.equal(parseLog('null')[0].data, null);
assert.deepEqual(parseLog(' \n'), []);
assert.deepEqual(nestedJson('{"result":[false,0]}'), { result: [false, 0] });
assert.equal(nestedJson('[not json]'), null);
assert.equal(nestedJson('hello'), null);
if (process.argv[2]) {
  const actual = parseLog(readFileSync(process.argv[2], 'utf8'));
  assert.ok(actual.length > 0);
  assert.ok(actual.every(entry => entry.timestamp && entry.origin));
  assert.ok(actual.some(entry => entry.json));
  console.log(`Verified ${actual.length} real log entries.`);
}
console.log('Parser checks passed.');
