import assert from 'node:assert/strict';
import test from 'node:test';
import {
  filterRows,
  paginateRows,
  sortRows,
  toggleSort,
  validateTransitionNote,
} from '@/lib/ui/table-utils';

test('Stage 7E: toggleSort cycles asc -> desc -> null cleanly', () => {
  const s1 = toggleSort(null, 'rating');
  assert.deepEqual(s1, { key: 'rating', direction: 'asc' });
  const s2 = toggleSort(s1, 'rating');
  assert.deepEqual(s2, { key: 'rating', direction: 'desc' });
  const s3 = toggleSort(s2, 'rating');
  assert.equal(s3, null);
  const s4 = toggleSort(s1, 'name');
  assert.deepEqual(s4, { key: 'name', direction: 'asc' });
});

test('Stage 7E: sortRows sorts numbers, dates, and strings accurately with nulls last', () => {
  const rows = [
    { id: 'A', kva: 1000, ts: '2026-07-02T00:00:00Z' },
    { id: 'B', kva: 250, ts: null },
    { id: 'C', kva: null, ts: '2026-07-01T00:00:00Z' },
    { id: 'D', kva: 500, ts: '2026-07-03T00:00:00Z' },
  ];
  const byNumAsc = sortRows(rows, { key: 'kva', direction: 'asc' }, (r) => r.kva, 'number');
  assert.deepEqual(byNumAsc.map((r) => r.id), ['B', 'D', 'A', 'C']);

  const byNumDesc = sortRows(rows, { key: 'kva', direction: 'desc' }, (r) => r.kva, 'number');
  assert.deepEqual(byNumDesc.map((r) => r.id), ['A', 'D', 'B', 'C']);

  const byDateAsc = sortRows(rows, { key: 'ts', direction: 'asc' }, (r) => r.ts, 'date');
  assert.deepEqual(byDateAsc.map((r) => r.id), ['C', 'A', 'D', 'B']);
});

test('Stage 7E: filterRows and paginateRows respect exact boundaries', () => {
  const rows = Array.from({ length: 12 }, (_, i) => ({ id: `TX-${i + 1}`, name: i < 3 ? 'Substation Alpha' : 'Feeder Beta' }));
  const filtered = filterRows(rows, 'alpha', (r) => `${r.id} ${r.name}`);
  assert.equal(filtered.length, 3);

  const p0 = paginateRows(rows, 0, 5);
  assert.equal(p0.items.length, 5);
  assert.equal(p0.pageCount, 3);
  assert.equal(p0.hasPrev, false);
  assert.equal(p0.hasNext, true);
  assert.equal(p0.startIndex, 0);
  assert.equal(p0.endIndex, 5);

  const pLast = paginateRows(rows, 99, 5); // clamps cleanly
  assert.equal(pLast.pageIndex, 2);
  assert.equal(pLast.items.length, 2);
  assert.equal(pLast.hasPrev, true);
  assert.equal(pLast.hasNext, false);

  const pEmpty = paginateRows([], 0, 5);
  assert.equal(pEmpty.total, 0);
  assert.equal(pEmpty.pageCount, 1);
  assert.equal(pEmpty.hasNext, false);
});

test('Stage 7E: validateTransitionNote enforces rationale on required transitions', () => {
  assert.equal(validateTransitionNote('ACKNOWLEDGED', ''), null);
  assert.equal(validateTransitionNote('UNDER_REVIEW', ''), null);
  assert.ok(validateTransitionNote('DISMISSED', 'no')?.includes('at least 5 characters'));
  assert.ok(validateTransitionNote('RESOLVED', '   ')?.includes('at least 5 characters'));
  assert.ok(validateTransitionNote('ACTION_PLANNED', '')?.includes('at least 5 characters'));
  assert.equal(validateTransitionNote('RESOLVED', 'Verified RTD calibration on site.'), null);
});
