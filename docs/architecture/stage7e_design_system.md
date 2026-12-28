# GridPulse — Stage 7E: Design System & Reusable Component Foundation

> **Budget & Scope:** ₹0 budget, **zero new dependencies** added. All components reuse existing `tailwindcss@4`, `@base-ui/react`, `class-variance-authority`, `cn`, and `lucide-react`. No database, auth, or storage provider integration occurred.

## 1. Design Tokens (`app/globals.css`)
- **Semantic status tokens:** `--status-success*`, `--status-warning*`, `--status-info*`, `--status-error*` (paired foreground/background/border values with readable contrast).
- **Existing palette preserved:** `--background: #f5f7fb`, `--foreground: #0e1f3d`, `--accent: #6347f5`, `--border: #dde3ee`, `--input: #d2dae8`, `--ring: #6347f5`.
- **Accessibility defaults:** Global `:focus-visible` outline (`2px solid var(--ring)`, `outline-offset: 2px`) and `@media (prefers-reduced-motion: reduce)` disabling animations/transitions.

## 2. Reusable Component Library (`components/ui/`)
- **`button.tsx`** (existing, reused across all migrated views)
- **`input.tsx`** — `Input`, `Textarea`, `Select` with `aria-invalid`, focus-visible rings, and disabled states
- **`form-field.tsx`** — `FormField` linking explicit `<label htmlFor>`, required/optional marker, description (`aria-describedby`), and error (`role="alert"`, `aria-invalid`)
- **`card.tsx`** — `Card` (`<div>`), `CardHeader`, `CardTitle`, `CardDescription`, `CardContent`, `CardFooter`
- **`alert.tsx`** — `Alert` (`info`, `warning`, `error`, `success` with defaults `role="status"` / `"note"` / `"alert"`, overridable via `role`)
- **`skeleton.tsx`** — `Skeleton`, `LoadingPanel` (`role="status"`, `aria-live="polite"`)
- **`breadcrumbs.tsx`** — accessible `<nav aria-label="Breadcrumb">` with `aria-current="page"`
- **`data-table.tsx`** — typed `DataTable<T>` using `lib/ui/table-utils.ts` and `useId()` (semantic `<table>`, `<caption className="sr-only">`, `<th scope="col">`, `aria-sort`, numeric/date/string sorting with nulls last, collision-free search filter toolbar, pagination boundaries, empty state, responsive `overflow-x-auto`)

## 3. Integrated Pages & Views
- **`/reports`** ([reports-view.tsx](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/components/domain/reports-view.tsx)) — `Alert`, `Card`, `Button`, `DataTable` (preserves Stage 7D synthetic preview + real JSON/CSV/HTML downloads)
- **`/assets`** ([assets-view.tsx](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/components/domain/assets-view.tsx)) — `LoadingPanel`, `Card`, `DataTable` (sortable ID/name/class/numeric kVA/state/date UTC + filter), `Button` (server cursor pagination)
- **`/assets/[id]`** ([asset-detail-view.tsx](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/components/domain/asset-detail-view.tsx)) — `Breadcrumbs`, `LoadingPanel`
- **`/alerts`** ([alerts-view.tsx](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/components/domain/alerts-view.tsx)) — `LoadingPanel`, `FormField`, `Textarea`, `Button`, `Alert`, `Card`, `aria-pressed`, client-side `validateTransitionNote()`, `isSubmitting` duplicate-submission guard
- **`/dashboard`** ([dashboard-view.tsx](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/components/domain/dashboard-view.tsx)) — `LoadingPanel`, `Card`
- **`/analytics`** ([analytics-view.tsx](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/components/domain/analytics-view.tsx)) — `Card`
- **`/admin`** ([admin-status-view.tsx](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/components/domain/admin-status-view.tsx)) — `LoadingPanel`, `Card`, `DataTable`

## 4. Verification Limits
- Live interactive browser automation (Playwright/Chromium rendering checks across viewports) was **not** executed during this turn; static semantic markup, TypeScript strictness, ESLint, Next.js production build, and Node unit tests for table/form logic are verified.
