'use client';

import React, { useId, useMemo, useState } from 'react';
import { ArrowDown, ArrowUp, ArrowUpDown } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  filterRows,
  paginateRows,
  sortRows,
  toggleSort,
  type SortConfig,
  type SortValueType,
} from '@/lib/ui/table-utils';

export interface DataTableColumn<T> {
  key: string;
  header: string;
  render: (row: T) => React.ReactNode;
  sortValue?: (row: T) => string | number | null | undefined;
  sortType?: SortValueType;
  className?: string;
}

export function DataTable<T>({
  caption,
  rows,
  columns,
  getRowKey,
  searchPlaceholder = 'Filter records...',
  extractSearchText,
  pageSize = 25,
  emptyMessage = 'No matching records.',
  initialSort = null,
}: {
  caption: string;
  rows: readonly T[];
  columns: readonly DataTableColumn<T>[];
  getRowKey: (row: T) => string;
  searchPlaceholder?: string;
  extractSearchText?: (row: T) => string;
  pageSize?: number;
  emptyMessage?: string;
  initialSort?: SortConfig | null;
}) {
  const [query, setQuery] = useState('');
  const [sort, setSort] = useState<SortConfig | null>(initialSort);
  const [pageIndex, setPageIndex] = useState(0);
  const searchId = useId();

  const filtered = useMemo(
    () => (extractSearchText ? filterRows(rows, query, extractSearchText) : [...rows]),
    [rows, query, extractSearchText],
  );

  const sorted = useMemo(() => {
    if (!sort) return filtered;
    const col = columns.find((c) => c.key === sort.key);
    if (!col || !col.sortValue) return filtered;
    return sortRows(filtered, sort, (r) => col.sortValue!(r), col.sortType ?? 'string');
  }, [filtered, sort, columns]);

  const page = useMemo(() => paginateRows(sorted, pageIndex, pageSize), [sorted, pageIndex, pageSize]);

  const handleSort = (key: string) => {
    setSort((prev) => toggleSort(prev, key));
    setPageIndex(0);
  };

  return (
    <div className="space-y-3">
      {extractSearchText ? (
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 px-5 pt-4">
          <div className="w-full sm:max-w-xs">
            <label htmlFor={searchId} className="sr-only">
              {searchPlaceholder}
            </label>
            <Input
              id={searchId}
              type="search"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setPageIndex(0);
              }}
              placeholder={searchPlaceholder}
            />
          </div>
          <p className="text-xs text-muted-foreground">
            {page.total === 0
              ? '0 records'
              : `Showing ${page.startIndex + 1}–${page.endIndex} of ${page.total}`}
          </p>
        </div>
      ) : null}

      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm">
          <caption className="sr-only">{caption}</caption>
          <thead className="border-y border-border bg-secondary/70 text-xs uppercase tracking-wide text-muted-foreground">
            <tr>
              {columns.map((col) => {
                const isSorted = sort?.key === col.key;
                const ariaSort = col.sortValue
                  ? isSorted
                    ? sort!.direction === 'asc'
                      ? 'ascending'
                      : 'descending'
                    : 'none'
                  : undefined;
                return (
                  <th
                    key={col.key}
                    scope="col"
                    aria-sort={ariaSort}
                    className={`px-5 py-3 font-medium whitespace-nowrap ${col.className ?? ''}`}
                  >
                    {col.sortValue ? (
                      <button
                        type="button"
                        onClick={() => handleSort(col.key)}
                        className="inline-flex items-center gap-1 uppercase tracking-wide hover:text-foreground rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      >
                        {col.header}
                        {isSorted ? (
                          sort!.direction === 'asc' ? (
                            <ArrowUp className="h-3.5 w-3.5" aria-hidden="true" />
                          ) : (
                            <ArrowDown className="h-3.5 w-3.5" aria-hidden="true" />
                          )
                        ) : (
                          <ArrowUpDown className="h-3.5 w-3.5 opacity-60" aria-hidden="true" />
                        )}
                      </button>
                    ) : (
                      col.header
                    )}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody className="divide-y divide-border/60">
            {page.items.length === 0 ? (
              <tr>
                <td colSpan={columns.length} className="px-5 py-6 text-center text-xs text-muted-foreground">
                  {emptyMessage}
                </td>
              </tr>
            ) : (
              page.items.map((row) => (
                <tr key={getRowKey(row)} className="hover:bg-secondary/30">
                  {columns.map((col) => (
                    <td key={col.key} className={`px-5 py-3 ${col.className ?? ''}`}>
                      {col.render(row)}
                    </td>
                  ))}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {page.pageCount > 1 ? (
        <div className="flex flex-wrap items-center justify-between gap-2 px-5 pb-4 text-xs text-muted-foreground">
          <span>
            Page {page.pageIndex + 1} of {page.pageCount}
          </span>
          <div className="flex gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={!page.hasPrev}
              onClick={() => setPageIndex((p) => Math.max(0, p - 1))}
            >
              Previous
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={!page.hasNext}
              onClick={() => setPageIndex((p) => p + 1)}
            >
              Next
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
