/**
 * GridPulse — Pure Data-Table Sorting, Filtering & Pagination Helpers (Stage 7E)
 * Zero DOM/React dependencies so behavior is directly testable under Node.
 */

export type SortDirection = 'asc' | 'desc';

export type SortValueType = 'string' | 'number' | 'date';

export interface SortConfig<K extends string = string> {
  key: K;
  direction: SortDirection;
}

export function toggleSort<K extends string>(
  current: SortConfig<K> | null,
  key: K,
): SortConfig<K> | null {
  if (!current || current.key !== key) {
    return { key, direction: 'asc' };
  }
  if (current.direction === 'asc') {
    return { key, direction: 'desc' };
  }
  return null;
}

export function sortRows<T, K extends string>(
  rows: readonly T[],
  sort: SortConfig<K> | null,
  getValue: (row: T, key: K) => string | number | null | undefined,
  valueType: SortValueType = 'string',
): T[] {
  if (!sort) return [...rows];
  const factor = sort.direction === 'asc' ? 1 : -1;

  return [...rows].sort((a, b) => {
    const va = getValue(a, sort.key);
    const vb = getValue(b, sort.key);

    // Null/undefined always sort to the end regardless of direction.
    const aNull = va === null || va === undefined || va === '';
    const bNull = vb === null || vb === undefined || vb === '';
    if (aNull && bNull) return 0;
    if (aNull) return 1;
    if (bNull) return -1;

    if (valueType === 'number') {
      const na = typeof va === 'number' ? va : Number(va);
      const nb = typeof vb === 'number' ? vb : Number(vb);
      if (Number.isNaN(na) && Number.isNaN(nb)) return 0;
      if (Number.isNaN(na)) return 1;
      if (Number.isNaN(nb)) return -1;
      return (na - nb) * factor;
    }

    if (valueType === 'date') {
      const ta = typeof va === 'number' ? va : Date.parse(String(va));
      const tb = typeof vb === 'number' ? vb : Date.parse(String(vb));
      if (Number.isNaN(ta) && Number.isNaN(tb)) return 0;
      if (Number.isNaN(ta)) return 1;
      if (Number.isNaN(tb)) return -1;
      return (ta - tb) * factor;
    }

    return String(va).localeCompare(String(vb), undefined, { sensitivity: 'base' }) * factor;
  });
}

export function filterRows<T>(
  rows: readonly T[],
  query: string,
  extractSearchText: (row: T) => string,
): T[] {
  const cleaned = query.trim().toLowerCase();
  if (!cleaned) return [...rows];
  return rows.filter((row) => extractSearchText(row).toLowerCase().includes(cleaned));
}

export interface SlicePageResult<T> {
  items: T[];
  pageIndex: number;
  pageCount: number;
  pageSize: number;
  total: number;
  startIndex: number;
  endIndex: number;
  hasPrev: boolean;
  hasNext: boolean;
}

export function paginateRows<T>(
  rows: readonly T[],
  pageIndex: number,
  pageSize: number,
): SlicePageResult<T> {
  const safeSize = Number.isInteger(pageSize) && pageSize > 0 ? pageSize : 25;
  const total = rows.length;
  const pageCount = Math.max(1, Math.ceil(total / safeSize));
  const safeIndex = Math.min(Math.max(0, Math.floor(pageIndex)), pageCount - 1);
  const start = safeIndex * safeSize;
  const end = Math.min(start + safeSize, total);
  return {
    items: rows.slice(start, end),
    pageIndex: safeIndex,
    pageCount,
    pageSize: safeSize,
    total,
    startIndex: start,
    endIndex: end,
    hasPrev: safeIndex > 0,
    hasNext: safeIndex + 1 < pageCount,
  };
}

export function validateTransitionNote(
  targetState: string,
  note: string,
): string | null {
  const requiresNote =
    targetState === 'ACTION_PLANNED' ||
    targetState === 'RESOLVED' ||
    targetState === 'DISMISSED';
  if (requiresNote && note.trim().length < 5) {
    return `A documented rationale (at least 5 characters) is required before transitioning to ${targetState.replaceAll('_', ' ')}.`;
  }
  return null;
}
