import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import {
  DUE_FILTERS,
  invoicesQueryKey,
  invoiceViewQueryKey,
  PAGE_SIZES,
  saveInvoiceStatus,
  syncInvoices,
  useInvoices,
  useInvoiceView,
  type DueFilter,
  type InvoiceFilter,
  type InvoiceItem,
  type InvoiceColumn,
  type InvoiceList,
  type InvoiceView,
  type PageSize,
} from "@/api/invoices";
import {
  BulkBar,
  EMPTY_SELECTION,
  isSelected,
  PageCheckbox,
  toggle,
  type Selection,
} from "@/components/InvoiceBulk";
import { InvoiceColumns } from "@/components/InvoiceColumns";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { formatMoney } from "@/lib/format";
import { FILTER_GRID_CLASS, TITLE_CELL_CLASS } from "@/lib/layout";

const SELECT_CLASS =
  "flex h-9 w-full rounded-md border border-slate-300 bg-white px-2 text-sm text-slate-900";

const PAGE_SIZE_KEY = "digarta.invoices.pageSize";
const NOWRAP = new Set<InvoiceColumn>(["date", "amount", "due", "paid_on"]);
const DEFAULT_COLUMNS: InvoiceColumn[] = [
  "title",
  "correspondent",
  "type",
  "date",
  "amount",
  "due",
  "status",
  "method",
  "instance",
];

const STATUSES: readonly InvoiceFilter["paid"][] = ["all", "open", "paid"];

/** The remembered status filter; anything unknown (or no answer) means "all". */
function savedStatus(view: InvoiceView | undefined): InvoiceFilter["paid"] {
  return STATUSES.find((status) => status === view?.status) ?? "all";
}

function storedPageSize(): PageSize {
  const value = Number(window.localStorage.getItem(PAGE_SIZE_KEY));
  return PAGE_SIZES.find((size) => size === value) ?? PAGE_SIZES[0];
}

/** "1.234,56 €" for an exact decimal string, without going through a float sum. */
function formatTotal(amount: string, currency: string, locale: string): string {
  return new Intl.NumberFormat(locale, { style: "currency", currency }).format(
    amount as unknown as number,
  );
}

function OpenTotals({ data }: { data: InvoiceList }) {
  const { t, i18n } = useTranslation();
  if (data.open_totals.length === 0 && data.open_without_amount === 0) return null;
  return (
    <div
      aria-live="polite"
      className="mt-4 flex flex-wrap items-baseline gap-x-4 gap-y-1 rounded-md bg-slate-50 px-3 py-2 text-sm"
    >
      <span className="font-medium text-slate-900">{t("invoices.totals.label")}</span>
      {data.open_totals.map((total) => (
        <span key={total.currency} className="text-slate-900">
          <strong>{formatTotal(total.amount, total.currency, i18n.language)}</strong>{" "}
          <span className="text-slate-600">
            ({t("invoices.totals.count", { count: total.count })})
          </span>
        </span>
      ))}
      {data.open_totals.length === 0 && (
        <span className="text-slate-700">{t("invoices.totals.none")}</span>
      )}
      {data.open_without_amount > 0 && (
        <span className="text-amber-900">
          {t("invoices.totals.withoutAmount", { count: data.open_without_amount })}
        </span>
      )}
    </div>
  );
}

function DueCell({ item, format }: { item: InvoiceItem; format: (date: string) => string }) {
  const { t } = useTranslation();
  if (!item.due_on) return <>–</>;
  return (
    <>
      {format(item.due_on)}
      {item.due_state === "overdue" && (
        <span className="block text-xs font-medium text-red-800">
          ⚠ {t("invoices.due.overdue")}
        </span>
      )}
      {item.due_state === "today" && (
        <span className="block text-xs font-medium text-amber-900">
          ● {t("invoices.due.today")}
        </span>
      )}
    </>
  );
}

/** Invoices from the user's own Paperless-ngx connections (FR-58, ADR-0013). */
export function InvoicesPage() {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  // Until the user picks a status here, the one they chose last time applies (0.9.0).
  const [chosen, setFilterState] = useState<Partial<InvoiceFilter>>({ due: "all" });
  const [sortChoice, setSort] = useState<"created" | "due">("created");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState<PageSize>(storedPageSize);
  const [statusNotSaved, setStatusNotSaved] = useState(false);
  const view = useInvoiceView();
  const filter: InvoiceFilter = { ...chosen, paid: chosen.paid ?? savedStatus(view.data) };
  const columns = view.data?.columns ?? DEFAULT_COLUMNS;
  // No sorting by a column that is not shown: without "due" the list is sorted by date.
  const sort = columns.includes("due") ? sortChoice : "created";
  // Wait for the saved status, so the list is not loaded twice; without it the default applies.
  const invoices = useInvoices({ ...filter, sort, page, page_size: pageSize }, !view.isPending);
  const [selection, setSelection] = useState<Selection>(EMPTY_SELECTION);
  function setFilter(next: InvoiceFilter) {
    setFilterState(next);
    setSelection(EMPTY_SELECTION); // a new filter is a new scope
    setPage(1); // a new filter starts on the first page
  }
  async function setStatus(paid: InvoiceFilter["paid"]) {
    setFilter({ ...filter, paid });
    const saved = await saveInvoiceStatus(paid);
    setStatusNotSaved(saved === null); // the filter applies anyway, only not remembered
    if (saved) queryClient.setQueryData(invoiceViewQueryKey, saved);
  }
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

  const data = invoices.data;
  const syncs = data?.syncs ?? [];
  const items = data?.items ?? [];
  const syncing = syncs.some((s) => s.syncing);
  const multiple = syncs.length > 1; // the instance is shown only with more than one
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  const shownPage = data?.page ?? page;
  const formatDate = (value: string) => date.format(new Date(value));

  // Columns the user chose (0.4.0); the instance only appears with more than one instance.
  const visible = columns.filter((column) => column !== "instance" || multiple);
  const showPaidOn = visible.includes("paid_on");

  function cell(column: InvoiceColumn, item: InvoiceItem) {
    switch (column) {
      case "title":
        return (
          <Link
            className="text-blue-900 underline"
            to={`/invoices/${item.instance_id}/${String(item.paperless_id)}`}
          >
            {item.title}
          </Link>
        );
      case "correspondent":
        return item.correspondent?.name ?? "–";
      case "type":
        return item.document_type?.name ?? "–";
      case "date":
        return item.created ? formatDate(item.created) : "–";
      case "amount":
        return formatMoney(item.amount, i18n.language);
      case "due":
        return <DueCell item={item} format={formatDate} />;
      case "status":
        return item.paid ? (
          <span className="text-green-800">
            {t("invoices.paid")}
            {!showPaidOn && item.paid_on && ` (${formatDate(item.paid_on)})`}
          </span>
        ) : (
          <span className="text-amber-900">{t("invoices.open")}</span>
        );
      case "method":
        return item.payment_method ?? "–";
      case "paid_on":
        return item.paid_on ? formatDate(item.paid_on) : "–";
      case "instance":
        return item.instance_name;
    }
  }

  return (
    <Card>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <CardTitle>{t("invoices.title")}</CardTitle>
        {syncs.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {view.data && <InvoiceColumns view={view.data} multiple={multiple} />}
            <Button type="button" size="sm" disabled={syncing} onClick={() => void onSync()}>
              {syncing ? t("invoices.syncing") : t("invoices.sync")}
            </Button>
          </div>
        )}
      </div>
      {invoices.isError && (
        <p role="alert" className="mt-3 text-sm text-red-800">
          {t("invoices.loadError")}
        </p>
      )}
      {syncFailed && (
        <p role="alert" className="mt-3 text-sm text-red-800">
          {t("invoices.syncFailed")}
        </p>
      )}
      {data && syncs.length === 0 && (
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
        <div className={`mt-4 ${FILTER_GRID_CLASS}`}>
          <div className="space-y-1">
            <Label htmlFor="filter-paid">{t("invoices.filter.paid")}</Label>
            <select
              id="filter-paid"
              className={SELECT_CLASS}
              value={filter.paid}
              onChange={(event) => {
                void setStatus(event.target.value as InvoiceFilter["paid"]);
              }}
            >
              <option value="all">{t("invoices.filter.all")}</option>
              <option value="open">{t("invoices.filter.open")}</option>
              <option value="paid">{t("invoices.filter.paidOnly")}</option>
            </select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="filter-due">{t("invoices.filter.due")}</Label>
            <select
              id="filter-due"
              className={SELECT_CLASS}
              value={filter.due ?? "all"}
              onChange={(event) => {
                setFilter({ ...filter, due: event.target.value as DueFilter });
              }}
            >
              {DUE_FILTERS.map((value) => (
                <option key={value} value={value}>
                  {t(`invoices.filter.${value === "all" ? "dueAll" : value}`)}
                </option>
              ))}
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
                {(key === "correspondent"
                  ? (data?.correspondents ?? [])
                  : (data?.document_types ?? [])
                ).map(({ id, name }) => (
                  <option key={id} value={id}>
                    {name}
                  </option>
                ))}
              </select>
            </div>
          ))}
          {multiple && (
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
      {statusNotSaved && (
        <p role="status" className="mt-2 text-xs text-amber-900">
          {t("invoices.filter.statusNotSaved")}
        </p>
      )}
      {data && syncs.length > 0 && <OpenTotals data={data} />}
      {data && syncs.length > 0 && (
        <BulkBar selection={selection} total={data.total} filter={filter} onChange={setSelection} />
      )}
      {data && syncs.length > 0 && items.length === 0 && (
        <p className="mt-4 text-sm text-slate-700">{t("invoices.empty")}</p>
      )}
      {items.length > 0 && (
        <div className="relative mt-4 overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-200 text-slate-600">
              <tr>
                <th scope="col" className="py-2 pr-3">
                  <PageCheckbox selection={selection} items={items} onChange={setSelection} />
                </th>
                {visible.map((column) =>
                  column === "due" ? (
                    <th
                      key={column}
                      scope="col"
                      className="py-2 pr-4 font-medium"
                      aria-sort={sort === "due" ? "ascending" : "none"}
                    >
                      <button
                        type="button"
                        className="inline-flex items-center gap-1 underline decoration-dotted"
                        title={t(
                          sort === "due" ? "invoices.sort.byCreated" : "invoices.sort.byDue",
                        )}
                        onClick={() => {
                          setSort(sort === "due" ? "created" : "due");
                          setPage(1);
                        }}
                      >
                        {t("invoices.columns.due")}
                        <span aria-hidden="true">{sort === "due" ? "▲" : "↕"}</span>
                      </button>
                    </th>
                  ) : (
                    <th key={column} scope="col" className="py-2 pr-4 font-medium">
                      {t(`invoices.columns.${column}`)}
                    </th>
                  ),
                )}
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr
                  key={`${item.instance_id}-${String(item.paperless_id)}`}
                  className={`border-b border-slate-100 ${item.due_state === "overdue" ? "bg-red-50" : ""}`}
                >
                  <td className="py-2 pr-3">
                    <input
                      type="checkbox"
                      className="h-4 w-4"
                      aria-label={t("invoices.bulk.selectOne", { title: item.title })}
                      checked={isSelected(selection, item)}
                      onChange={(event) => {
                        setSelection(toggle(selection, [item], event.target.checked));
                      }}
                    />
                  </td>
                  {visible.map((column) => (
                    <td
                      key={column}
                      className={`py-2 pr-4 ${NOWRAP.has(column) ? "whitespace-nowrap" : ""} ${column === "title" ? TITLE_CELL_CLASS : ""}`}
                    >
                      {cell(column, item)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data && data.total > 0 && (
        <nav
          aria-label={t("invoices.pages.label")}
          className="mt-4 flex flex-wrap items-center justify-between gap-3 text-sm"
        >
          <span className="text-slate-700">
            {t("invoices.pages.summary", { page: shownPage, pages, total: data.total })}
          </span>
          <div className="flex flex-wrap items-center gap-2">
            <Label htmlFor="page-size">{t("invoices.pages.size")}</Label>
            <select
              id="page-size"
              className={`${SELECT_CLASS} w-20`}
              value={pageSize}
              onChange={(event) => {
                const size = Number(event.target.value) as PageSize;
                window.localStorage.setItem(PAGE_SIZE_KEY, String(size));
                setPageSize(size);
                setPage(1);
              }}
            >
              {PAGE_SIZES.map((size) => (
                <option key={size} value={size}>
                  {size}
                </option>
              ))}
            </select>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={shownPage <= 1}
              onClick={() => {
                setPage(shownPage - 1);
              }}
            >
              {t("invoices.pages.previous")}
            </Button>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={shownPage >= pages}
              onClick={() => {
                setPage(shownPage + 1);
              }}
            >
              {t("invoices.pages.next")}
            </Button>
          </div>
        </nav>
      )}
    </Card>
  );
}
