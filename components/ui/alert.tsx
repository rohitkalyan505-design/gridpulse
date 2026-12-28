import React from 'react';
import { cn } from 'cn';

export type AlertVariant = 'info' | 'warning' | 'error' | 'success';

const VARIANT_CLASSES: Record<AlertVariant, string> = {
  info: 'border-[var(--status-info-border)] bg-[var(--status-info-bg)] text-[var(--status-info)]',
  warning: 'border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] text-[var(--status-warning)]',
  error: 'border-[var(--status-error-border)] bg-[var(--status-error-bg)] text-[var(--status-error)]',
  success: 'border-[var(--status-success-border)] bg-[var(--status-success-bg)] text-[var(--status-success)]',
};

export function Alert({
  variant = 'info',
  title,
  children,
  className,
  role,
}: {
  variant?: AlertVariant;
  title?: string;
  children: React.ReactNode;
  className?: string;
  role?: 'alert' | 'status' | 'note' | 'region';
}) {
  const effectiveRole =
    role ?? (variant === 'error' ? 'alert' : variant === 'warning' ? 'note' : 'status');
  return (
    <div
      role={effectiveRole}
      className={cn(
        'rounded-xl border px-4 py-3 text-xs leading-relaxed',
        VARIANT_CLASSES[variant],
        className,
      )}
    >
      {title ? <p className="font-semibold text-sm mb-0.5">{title}</p> : null}
      <div>{children}</div>
    </div>
  );
}
