import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import {
  invoicesQueryKey,
  syncInvoices,
  useInvoices,
  type InvoiceFilter,
  type InvoiceItem,
} from "@/api/invoices";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { formatMoney } from "@/lib/format";

const SELECT_CLASS =
  "flex h-9 w-full rounded-md border border-slate-300 bg-white px-2 text-sm text-slate-900";

const COLUMNS = [
  "title",
  "correspondent",
  "type",
  "date",
  "amount",
  "status",
  "method",
  "instance",
] as const;

function unique(items: InvoiceItem[], key: "correspondent" | "document_type") {
  const seen = new Map<number, string>();
  for (const item of items) {
    const value = item[key];
    if (value) seen.set(value.id, value.name);
  }
  return [...seen.entries()].sort((a, b) => a[1].localeCompare(b[1]));
}

/** Invoices from the user's own Paperless-ngx connections (FR-58, ADR-0013). */
export function InvoicesPage() {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const [filter, setFilter] = useState<InvoiceFilter>({ paid: "all" });
  const all = useInvoices({ paid: "all" });
  const invoices = useInvoices(filter);
  const [syncFailed, setSyncFailed] = useState(false);
  const date = new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium" });
  const dateTime = new Intl.DateTimeFormat(i18n.language, {
    dateStyle: "medium",
    timeStyle: "short",
  });

  async function onSync() {
    setSyncFailed(!(await syncInvoices()));
    await queryClient.invalidateQueries({ queryKey: invoicesQueryKey });
  }

  const syncs = all.data?.syncs ?? [];
  const items = invoices.data?.items ?? [];
  const options = all.data?.items ?? [];
  const syncing = syncs.some((s) => s.syncing);

  return (
    <Card>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <CardTitle>{t("invoices.title")}</CardTitle>
        {syncs.length > 0 && (
          <Button type="button" size="sm" disabled={syncing} onClick={() => void onSync()}>
            {syncing ? t("invoices.syncing") : t("invoices.sync")}
          </Button>
        )}
      </div>
      {(all.isError || invoices.isError) && (
        <p role="alert" className="mt-3 text-sm text-red-800">
          {t("invoices.loadError")}
        </p>
      )}
      {syncFailed && (
        <p role="alert" className="mt-3 text-sm text-red-800">
          {t("invoices.syncFailed")}
        </p>
      )}
      {all.data && syncs.length === 0 && (
        <p className="mt-3 text-sm text-slate-700">{t("invoices.notConfigured")}</p>
      )}
      <ul className="mt-2 space-y-1 text-xs text-slate-600">
        {syncs.map((s) => (
          <li key={s.instance_id}>
            {s.instance_name}:{" "}
            {s.error_code
              ? t(`invoices.errors.${s.error_code}`, {
                  defaultValue: t("invoices.errors.sync_failed"),
                })
              : s.synced_at
                ? t("invoices.syncedAt", { when: dateTime.format(new Date(s.synced_at)) })
                : t("invoices.neverSynced")}
            {s.truncated && ` ${t("invoices.truncated")}`}
          </li>
        ))}
      </ul>
      {syncs.length > 0 && (
        <div className="mt-4 grid gap-3 sm:grid-cols-4">
          <div className="space-y-1">
            <Label htmlFor="filter-paid">{t("invoices.filter.paid")}</Label>
            <select
              id="filter-paid"
              className={SELECT_CLASS}
              value={filter.paid}
              onChange={(event) => {
                setFilter({ ...filter, paid: event.target.value as InvoiceFilter["paid"] });
              }}
            >
              <option value="all">{t("invoices.filter.all")}</option>
              <option value="open">{t("invoices.filter.open")}</option>
              <option value="paid">{t("invoices.filter.paidOnly")}</option>
            </select>
          </div>
          {(["correspondent", "document_type"] as const).map((key) => (
            <div key={key} className="space-y-1">
              <Label htmlFor={`filter-${key}`}>{t(`invoices.filter.${key}`)}</Label>
              <select
                id={`filter-${key}`}
                className={SELECT_CLASS}
                value={filter[key] ?? ""}
                onChange={(event) => {
                  setFilter({
                    ...filter,
                    [key]: event.target.value ? Number(event.target.value) : undefined,
                  });
                }}
              >
                <option value="">{t("invoices.filter.all")}</option>
                {unique(options, key).map(([id, name]) => (
                  <option key={id} value={id}>
                    {name}
                  </option>
                ))}
              </select>
            </div>
          ))}
          {syncs.length > 1 && (
            <div className="space-y-1">
              <Label htmlFor="filter-instance">{t("invoices.filter.instance")}</Label>
              <select
                id="filter-instance"
                className={SELECT_CLASS}
                value={filter.instance ?? ""}
                onChange={(event) => {
                  setFilter({ ...filter, instance: event.target.value || undefined });
                }}
              >
                <option value="">{t("invoices.filter.all")}</option>
                {syncs.map((s) => (
                  <option key={s.instance_id} value={s.instance_id}>
                    {s.instance_name}
                  </option>
                ))}
              </select>
            </div>
          )}
        </div>
      )}
      {invoices.data && syncs.length > 0 && items.length === 0 && (
        <p className="mt-4 text-sm text-slate-700">{t("invoices.empty")}</p>
      )}
      {items.length > 0 && (
        <div className="mt-4 overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-200 text-slate-600">
              <tr>
                {COLUMNS.map((column) => (
                  <th key={column} scope="col" className="py-2 pr-4 font-medium">
                    {t(`invoices.columns.${column}`)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr
                  key={`${item.instance_id}-${String(item.paperless_id)}`}
                  className="border-b border-slate-100"
                >
                  <td className="py-2 pr-4 text-slate-900">
                    <Link
                      className="text-blue-900 underline"
                      to={`/invoices/${item.instance_id}/${String(item.paperless_id)}`}
                    >
                      {item.title}
                    </Link>
                  </td>
                  <td className="py-2 pr-4">{item.correspondent?.name ?? "–"}</td>
                  <td className="py-2 pr-4">{item.document_type?.name ?? "–"}</td>
                  <td className="py-2 pr-4 whitespace-nowrap">
                    {item.created ? date.format(new Date(item.created)) : "–"}
                  </td>
                  <td className="py-2 pr-4 whitespace-nowrap">
                    {formatMoney(item.amount, i18n.language)}
                  </td>
                  <td className="py-2 pr-4">
                    {item.paid ? (
                      <span className="text-green-800">
                        {t("invoices.paid")}
                        {item.paid_on && ` (${date.format(new Date(item.paid_on))})`}
                      </span>
                    ) : (
                      <span className="text-amber-900">{t("invoices.open")}</span>
                    )}
                  </td>
                  <td className="py-2 pr-4">{item.payment_method ?? "–"}</td>
                  <td className="py-2 pr-4">{item.instance_name}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
