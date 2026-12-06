import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import {
  invoiceViewQueryKey,
  saveInvoiceView,
  type InvoiceColumn,
  type InvoiceView,
} from "@/api/invoices";
import { Button } from "@/components/ui/button";

/** "Adjust view": show, hide and reorder the invoice list columns (0.4.0). */
export function InvoiceColumns({ view, multiple }: { view: InvoiceView; multiple: boolean }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [order, setOrder] = useState<InvoiceColumn[]>([]);
  const [shown, setShown] = useState<Set<InvoiceColumn>>(new Set());
  const [failed, setFailed] = useState(false);
  // The instance column is offered only when there is more than one instance.
  const offered = (column: InvoiceColumn) => column !== "instance" || multiple;

  function start(columns: InvoiceColumn[]) {
    const rest = view.available.filter((c) => !columns.includes(c));
    setOrder([...columns, ...rest].filter(offered));
    setShown(new Set(columns));
  }

  function move(index: number, by: -1 | 1) {
    const next = [...order];
    const other = index + by;
    const a = next[index];
    const b = next[other];
    if (a === undefined || b === undefined) return;
    next[index] = b;
    next[other] = a;
    setOrder(next);
  }

  async function save(columns: InvoiceColumn[] | null) {
    const saved = await saveInvoiceView(columns);
    setFailed(saved === null);
    if (saved) {
      queryClient.setQueryData(invoiceViewQueryKey, saved);
      setOpen(false);
    }
  }

  if (!open) {
    return (
      <Button
        type="button"
        size="sm"
        variant="outline"
        aria-expanded={false}
        onClick={() => {
          start(view.columns);
          setFailed(false);
          setOpen(true);
        }}
      >
        {t("invoices.view.open")}
      </Button>
    );
  }
  // Hidden columns that are not offered (instance with one instance) are kept as they were.
  const kept = view.columns.filter((c) => !offered(c));
  return (
    <section
      aria-labelledby="invoice-view-title"
      className="mt-3 w-full rounded-md border border-slate-300 bg-white p-3 text-sm"
    >
      <h3 id="invoice-view-title" className="font-medium text-slate-900">
        {t("invoices.view.title")}
      </h3>
      <p className="mt-1 text-slate-600">{t("invoices.view.intro")}</p>
      <ol className="mt-2 space-y-1">
        {order.map((column, index) => (
          <li key={column} className="flex items-center gap-2">
            <input
              id={`column-${column}`}
              type="checkbox"
              className="h-4 w-4"
              checked={shown.has(column)}
              disabled={column === "title"}
              onChange={(event) => {
                const next = new Set(shown);
                if (event.target.checked) next.add(column);
                else next.delete(column);
                setShown(next);
              }}
            />
            <label htmlFor={`column-${column}`} className="flex-1">
              {t(`invoices.columns.${column}`)}
              {column === "title" && ` (${t("invoices.view.required")})`}
            </label>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              aria-label={t("invoices.view.up", { column: t(`invoices.columns.${column}`) })}
              disabled={index === 0}
              onClick={() => {
                move(index, -1);
              }}
            >
              ↑
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              aria-label={t("invoices.view.down", { column: t(`invoices.columns.${column}`) })}
              disabled={index === order.length - 1}
              onClick={() => {
                move(index, 1);
              }}
            >
              ↓
            </Button>
          </li>
        ))}
      </ol>
      {failed && (
        <p role="alert" className="mt-2 text-red-800">
          {t("invoices.view.failed")}
        </p>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        <Button
          type="button"
          size="sm"
          onClick={() => void save([...order.filter((c) => shown.has(c)), ...kept])}
        >
          {t("invoices.view.save")}
        </Button>
        <Button
          type="button"
          size="sm"
          variant="outline"
          onClick={() => {
            setOpen(false);
          }}
        >
          {t("invoices.view.cancel")}
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={() => void save(null)}>
          {t("invoices.view.reset")}
        </Button>
      </div>
    </section>
  );
}
