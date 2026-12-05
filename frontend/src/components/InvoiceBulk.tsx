import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";

import {
  invoicesQueryKey,
  localToday,
  retryBulkOperation,
  startBulkOperation,
  useBulkOperation,
  type BulkAction,
  type BulkStart,
  type InvoiceFilter,
  type InvoiceItem,
  type InvoiceKey,
} from "@/api/invoices";
import { Button } from "@/components/ui/button";

/** Chosen invoices, or "all filtered" minus exclusions (0.4.0). */
export type Selection =
  | { mode: "items"; keys: Map<string, InvoiceKey> }
  | { mode: "all"; exclude: Map<string, InvoiceKey> };

export const EMPTY_SELECTION: Selection = { mode: "items", keys: new Map() };

export const keyOf = (item: InvoiceKey) => `${item.instance_id}/${String(item.paperless_id)}`;

const asKey = (item: InvoiceItem): InvoiceKey => ({
  instance_id: item.instance_id,
  paperless_id: item.paperless_id,
});

export function isSelected(selection: Selection, item: InvoiceItem): boolean {
  return selection.mode === "items"
    ? selection.keys.has(keyOf(item))
    : !selection.exclude.has(keyOf(item));
}

export function selectedCount(selection: Selection, total: number): number {
  return selection.mode === "items" ? selection.keys.size : total - selection.exclude.size;
}

/** The selection with ``items`` switched on or off. */
export function toggle(selection: Selection, items: InvoiceItem[], on: boolean): Selection {
  const map = new Map(selection.mode === "items" ? selection.keys : selection.exclude);
  // In "all" mode the map holds exclusions: choosing an invoice removes it from there.
  const add = selection.mode === "items" ? on : !on;
  for (const item of items) {
    if (add) map.set(keyOf(item), asKey(item));
    else map.delete(keyOf(item));
  }
  return selection.mode === "items" ? { mode: "items", keys: map } : { mode: "all", exclude: map };
}

/** Header checkbox for the current page: checked, partly checked or empty. */
export function PageCheckbox({
  selection,
  items,
  onChange,
}: {
  selection: Selection;
  items: InvoiceItem[];
  onChange: (next: Selection) => void;
}) {
  const { t } = useTranslation();
  const ref = useRef<HTMLInputElement>(null);
  const chosen = items.filter((item) => isSelected(selection, item)).length;
  const all = items.length > 0 && chosen === items.length;
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = chosen > 0 && !all;
  }, [chosen, all]);
  return (
    <input
      ref={ref}
      type="checkbox"
      className="h-4 w-4"
      aria-label={t("invoices.bulk.selectPage")}
      checked={all}
      onChange={() => {
        onChange(toggle(selection, items, !all));
      }}
    />
  );
}

function errorText(t: TFunction, code: string): string {
  return t(`invoices.bulk.errors.${code}`, {
    defaultValue: t(`invoices.errors.${code}`, { defaultValue: t("invoices.bulk.errors.error") }),
  });
}

/** Selection bar, confirmation and result of a bulk status change. */
export function BulkBar({
  selection,
  total,
  filter,
  onChange,
}: {
  selection: Selection;
  total: number;
  filter: InvoiceFilter;
  onChange: (next: Selection) => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [confirm, setConfirm] = useState<BulkAction | null>(null);
  const [operationId, setOperationId] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const operation = useBulkOperation(operationId);
  const count = selectedCount(selection, total);
  const finished = operation.data?.finished === true;

  useEffect(() => {
    if (finished) void queryClient.invalidateQueries({ queryKey: invoicesQueryKey });
  }, [finished, queryClient]);

  function started(result: BulkStart) {
    if (result.kind === "ok") {
      setOperationId(result.operation.id);
      onChange(EMPTY_SELECTION);
      setProblem(null);
    } else {
      setProblem(
        result.code === "selection_changed"
          ? t("invoices.bulk.errors.selection_changed", { count: result.count ?? 0 })
          : errorText(t, result.code),
      );
    }
  }

  async function onConfirm(action: BulkAction) {
    setBusy(true);
    const body =
      selection.mode === "items"
        ? { action, items: [...selection.keys.values()], expected_count: count }
        : {
            action,
            filter: {
              paid: filter.paid,
              due: filter.due ?? "all",
              correspondent: filter.correspondent ?? null,
              document_type: filter.document_type ?? null,
              instance: filter.instance ?? null,
              today: localToday(),
            },
            exclude: [...selection.exclude.values()],
            expected_count: count,
          };
    started(await startBulkOperation(body));
    setConfirm(null);
    setBusy(false);
  }

  async function onRetry(id: string) {
    setBusy(true);
    started(await retryBulkOperation(id));
    setBusy(false);
  }

  const result = operation.data;
  return (
    <>
      {count > 0 && (
        <div
          role="region"
          aria-label={t("invoices.bulk.label")}
          className="mt-4 flex flex-wrap items-center gap-2 rounded-md border border-blue-200 bg-blue-50 px-3 py-2 text-sm"
        >
          <span className="font-medium text-slate-900">
            {selection.mode === "all"
              ? t("invoices.bulk.allSelected", { count })
              : t("invoices.bulk.selected", { count })}
          </span>
          {selection.mode === "items" && total > count && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() => {
                onChange({ mode: "all", exclude: new Map() });
              }}
            >
              {t("invoices.bulk.selectAll", { count: total })}
            </Button>
          )}
          <Button
            type="button"
            size="sm"
            variant="ghost"
            onClick={() => {
              onChange(EMPTY_SELECTION);
              setConfirm(null);
            }}
          >
            {t("invoices.bulk.clear")}
          </Button>
          <span className="flex-1" />
          {(["paid", "open"] as const).map((action) => (
            <Button
              key={action}
              type="button"
              size="sm"
              variant="outline"
              disabled={busy || result?.finished === false}
              onClick={() => {
                setConfirm(action);
              }}
            >
              {t(`invoices.bulk.mark.${action}`)}
            </Button>
          ))}
        </div>
      )}
      {confirm && count > 0 && (
        <div
          role="alertdialog"
          aria-labelledby="bulk-confirm-text"
          className="mt-2 rounded-md border border-slate-300 bg-white p-3 text-sm"
        >
          <p id="bulk-confirm-text" className="text-slate-900">
            {t(`invoices.bulk.confirm.${confirm}`, { count })}{" "}
            {selection.mode === "all" ? t("invoices.bulk.scopeAll") : t("invoices.bulk.scopeItems")}{" "}
            {t("invoices.bulk.confirm.sync")}
          </p>
          <div className="mt-2 flex gap-2">
            <Button type="button" size="sm" disabled={busy} onClick={() => void onConfirm(confirm)}>
              {t(`invoices.bulk.mark.${confirm}`)}
            </Button>
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => {
                setConfirm(null);
              }}
            >
              {t("invoices.bulk.cancel")}
            </Button>
          </div>
        </div>
      )}
      {problem && (
        <p role="alert" className="mt-2 text-sm text-red-800">
          {problem}
        </p>
      )}
      {result && (
        <div
          role="status"
          className={`mt-2 rounded-md p-3 text-sm ${
            !result.finished
              ? "bg-slate-50 text-slate-800"
              : result.failed > 0
                ? "bg-amber-50 text-amber-950"
                : "bg-green-50 text-green-900"
          }`}
        >
          {!result.finished ? (
            <p>
              {t("invoices.bulk.progress", {
                done: result.total - result.pending,
                total: result.total,
              })}
            </p>
          ) : (
            <>
              <p className="font-medium">
                {result.failed > 0 ? t("invoices.bulk.partial") : t("invoices.bulk.done")}{" "}
                {t("invoices.bulk.summary", {
                  updated: result.updated,
                  unchanged: result.unchanged,
                  failed: result.failed,
                })}
              </p>
              {result.failed_items.length > 0 && (
                <>
                  <ul className="mt-2 list-disc space-y-0.5 pl-5">
                    {result.failed_items.map((f) => (
                      <li key={`${f.instance_id}/${String(f.paperless_id)}`}>
                        {f.title || `#${String(f.paperless_id)}`}: {errorText(t, f.error_code)}
                      </li>
                    ))}
                  </ul>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="mt-2"
                    disabled={busy}
                    onClick={() => void onRetry(result.id)}
                  >
                    {t("invoices.bulk.retry")}
                  </Button>
                </>
              )}
            </>
          )}
        </div>
      )}
    </>
  );
}
