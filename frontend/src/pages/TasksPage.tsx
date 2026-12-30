import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useSearchParams } from "react-router";

import { invoicesQueryKey, PAGE_SIZES, syncInvoices, type PageSize } from "@/api/invoices";
import {
  completeTask,
  saveShowInvoices,
  tasksQueryKey,
  useTasks,
  type TaskFilter,
  type TaskStatus,
  type TaskItem,
} from "@/api/tasks";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { FILTER_GRID_CLASS, TITLE_CELL_CLASS } from "@/lib/layout";

const SELECT_CLASS =
  "flex h-9 w-full rounded-md border border-slate-300 bg-white px-2 text-sm text-slate-900";
const PAGE_SIZE_KEY = "digarta.tasks.pageSize";

const KIND_STYLE: Record<TaskItem["kind"], string> = {
  task: "border-blue-700 bg-blue-50 text-blue-900",
  invoice: "border-amber-600 bg-amber-50 text-amber-950",
  both: "border-violet-700 bg-violet-50 text-violet-900",
};

function storedPageSize(): PageSize {
  const value = Number(window.localStorage.getItem(PAGE_SIZE_KEY));
  return PAGE_SIZES.find((size) => size === value) ?? PAGE_SIZES[0];
}

function itemKey(item: TaskItem) {
  return `${item.instance_id}-${String(item.paperless_id)}`;
}

function positive(value: string | null): number | undefined {
  const number = Number(value);
  return Number.isInteger(number) && number > 0 ? number : undefined;
}

/** Filters, sort order and page live in the URL (0.6.5), so "back" from a task keeps them. */
function useListState() {
  const [params, setParams] = useSearchParams();
  const filter: TaskFilter = {
    correspondent: positive(params.get("correspondent")),
    document_type: positive(params.get("document_type")),
    instance: params.get("instance") ?? undefined,
  };
  const sort: "created" | "due" = params.get("sort") === "due" ? "due" : "created";
  const raw = params.get("status");
  const status: TaskStatus = raw === "done" || raw === "all" ? raw : "open";
  const page = positive(params.get("page")) ?? 1;
  function write(next: {
    filter?: TaskFilter;
    status?: TaskStatus;
    sort?: "created" | "due";
    page?: number;
  }) {
    const merged = { ...filter, ...next.filter };
    const query = new URLSearchParams();
    if (merged.correspondent !== undefined)
      query.set("correspondent", String(merged.correspondent));
    if (merged.document_type !== undefined)
      query.set("document_type", String(merged.document_type));
    if (merged.instance) query.set("instance", merged.instance);
    const nextStatus = next.status ?? status;
    if (nextStatus !== "open") query.set("status", nextStatus);
    if ((next.sort ?? sort) === "due") query.set("sort", "due");
    const nextPage = next.page ?? 1;
    if (nextPage > 1) query.set("page", String(nextPage));
    setParams(query, { replace: true });
  }
  return { filter, status, sort, page, write };
}

/** Documents that still need an action: marked tasks and, if wanted, open invoices
 * (0.6.0, ADR-0015). "Done" sets only the task field to false, without a dialog. */
export function TasksPage() {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const location = useLocation();
  const { filter, status, sort, page, write } = useListState();
  const [pageSize, setPageSize] = useState<PageSize>(storedPageSize);
  const tasks = useTasks({ ...filter, status, sort, page, page_size: pageSize });
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [syncFailed, setSyncFailed] = useState(false);
  const date = new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium" });
  const formatDate = (value: string) => date.format(new Date(value));
  const formatDateTime = (value: string) => date.format(new Date(value));
  // Tasks imported from before 0.7.0 have no title until they are opened once.
  const titleOf = (item: TaskItem) =>
    item.title || t("tasks.untitled", { id: String(item.paperless_id) });

  function setFilter(next: TaskFilter) {
    write({ filter: next });
  }

  function setPage(next: number) {
    write({ page: next });
  }

  async function refresh() {
    await queryClient.invalidateQueries({ queryKey: tasksQueryKey });
    await queryClient.invalidateQueries({ queryKey: invoicesQueryKey });
  }

  async function onSync() {
    setSyncFailed(!(await syncInvoices()));
    await refresh();
  }

  async function onShowInvoices(value: boolean) {
    setMessage(null);
    if (!(await saveShowInvoices(value))) setMessage(t("tasks.errors.error"));
    setPage(1);
    await queryClient.invalidateQueries({ queryKey: tasksQueryKey });
  }

  async function onDone(item: TaskItem) {
    setBusy(itemKey(item));
    setMessage(null);
    const result = await completeTask(item);
    setBusy(null);
    if (result.kind === "error") {
      setMessage(
        t(`tasks.errors.${result.code}`, {
          title: item.title,
          defaultValue: t("tasks.errors.error"),
        }),
      );
    }
    await refresh();
  }

  const data = tasks.data;
  const syncs = data?.syncs ?? [];
  const items = data?.items ?? [];
  const syncing = syncs.some((s) => s.syncing);
  const multiple = syncs.length > 1;
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  const shownPage = data?.page ?? page;

  return (
    <Card>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <CardTitle>{t("tasks.title")}</CardTitle>
        {syncs.length > 0 && (
          <Button type="button" size="sm" disabled={syncing} onClick={() => void onSync()}>
            {syncing ? t("invoices.syncing") : t("invoices.sync")}
          </Button>
        )}
      </div>
      <p className="mt-1 text-sm text-slate-700">{t("tasks.intro")}</p>
      {tasks.isError && (
        <p role="alert" className="mt-3 text-sm text-red-800">
          {t("tasks.loadError")}
        </p>
      )}
      {syncFailed && (
        <p role="alert" className="mt-3 text-sm text-red-800">
          {t("invoices.syncFailed")}
        </p>
      )}
      {message && (
        <p role="alert" className="mt-3 rounded-md bg-red-50 p-2 text-sm text-red-800">
          {message}
        </p>
      )}
      {data && syncs.length === 0 && (
        <p className="mt-3 text-sm text-slate-700">{t("tasks.notConfigured")}</p>
      )}
      {syncs.length > 0 && (
        <div className={`mt-4 ${FILTER_GRID_CLASS} items-end`}>
          <div className="space-y-1">
            <Label htmlFor="task-filter-status">{t("tasks.status.label")}</Label>
            <select
              id="task-filter-status"
              className={SELECT_CLASS}
              value={status}
              onChange={(event) => {
                write({ status: event.target.value as TaskStatus });
              }}
            >
              {(["open", "done", "all"] as const).map((value) => (
                <option key={value} value={value}>
                  {t(`tasks.status.${value}`)}
                </option>
              ))}
            </select>
          </div>
          <label className="flex h-9 items-center gap-2 text-sm text-slate-900">
            <input
              type="checkbox"
              className="h-4 w-4"
              checked={data?.show_invoices ?? true}
              onChange={(event) => void onShowInvoices(event.target.checked)}
            />
            {t("tasks.showInvoices")}
          </label>
          {(["correspondent", "document_type"] as const).map((key) => (
            <div key={key} className="space-y-1">
              <Label htmlFor={`task-filter-${key}`}>{t(`invoices.filter.${key}`)}</Label>
              <select
                id={`task-filter-${key}`}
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
              <Label htmlFor="task-filter-instance">{t("invoices.filter.instance")}</Label>
              <select
                id="task-filter-instance"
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
      {data && syncs.length > 0 && items.length === 0 && (
        <p className="mt-4 text-sm text-slate-700">
          {t(
            status === "done"
              ? "tasks.emptyDone"
              : status === "all"
                ? "tasks.emptyAll"
                : "tasks.empty",
          )}
        </p>
      )}
      {items.length > 0 && (
        <div className="relative mt-4 overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-200 text-slate-600">
              <tr>
                <th scope="col" className="py-2 pr-4 font-medium">
                  {t("invoices.columns.title")}
                </th>
                <th scope="col" className="py-2 pr-4 font-medium">
                  {t("tasks.columns.kind")}
                </th>
                <th scope="col" className="py-2 pr-4 font-medium">
                  {t("invoices.columns.correspondent")}
                </th>
                <th scope="col" className="py-2 pr-4 font-medium">
                  {t("invoices.columns.type")}
                </th>
                <th scope="col" className="py-2 pr-4 font-medium">
                  {t("invoices.columns.date")}
                </th>
                <th
                  scope="col"
                  className="py-2 pr-4 font-medium"
                  aria-sort={sort === "due" ? "ascending" : "none"}
                >
                  <button
                    type="button"
                    className="inline-flex items-center gap-1 underline decoration-dotted"
                    title={t(sort === "due" ? "invoices.sort.byCreated" : "invoices.sort.byDue")}
                    onClick={() => {
                      write({ sort: sort === "due" ? "created" : "due" });
                    }}
                  >
                    {t("invoices.columns.due")}
                    <span aria-hidden="true">{sort === "due" ? "▲" : "↕"}</span>
                  </button>
                </th>
                {multiple && (
                  <th scope="col" className="py-2 pr-4 font-medium">
                    {t("invoices.columns.instance")}
                  </th>
                )}
                <th scope="col" className="py-2 font-medium">
                  <span className="sr-only">{t("tasks.columns.actions")}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr
                  key={itemKey(item)}
                  className={`border-b border-slate-100 ${item.status !== "done" && item.due_state === "overdue" ? "bg-red-50" : ""}`}
                >
                  <td className={`py-2 pr-4 ${TITLE_CELL_CLASS}`}>
                    <span className="inline-flex items-baseline gap-1.5">
                      <Link
                        className="text-blue-900 underline"
                        to={`/tasks/${item.instance_id}/${String(item.paperless_id)}`}
                        state={{ search: location.search }}
                        aria-label={t("tasks.openFor", { title: titleOf(item) })}
                      >
                        {titleOf(item)}
                      </Link>
                      <a
                        className="text-slate-500 hover:text-blue-900"
                        href={item.paperless_url}
                        target="_blank"
                        rel="noreferrer noopener"
                        title={t("tasks.opensPaperless")}
                        aria-label={t("tasks.openPaperlessFor", { title: item.title })}
                      >
                        <span aria-hidden="true">↗</span>
                      </a>
                    </span>
                  </td>
                  <td className="py-2 pr-4">
                    <span
                      className={`inline-block rounded border px-1.5 py-0.5 text-xs font-medium whitespace-nowrap ${KIND_STYLE[item.kind]}`}
                    >
                      {t(`tasks.kind.${item.kind}`)}
                    </span>
                  </td>
                  <td className="py-2 pr-4">{item.correspondent?.name ?? "–"}</td>
                  <td className="py-2 pr-4">{item.document_type?.name ?? "–"}</td>
                  <td className="py-2 pr-4 whitespace-nowrap">
                    {item.created ? formatDate(item.created) : "–"}
                  </td>
                  <td className="py-2 pr-4 whitespace-nowrap">
                    {item.due_on ? formatDate(item.due_on) : "–"}
                    {item.status !== "done" && item.due_state === "overdue" && (
                      <span className="block text-xs font-medium text-red-800">
                        ⚠ {t("invoices.due.overdue")}
                      </span>
                    )}
                    {item.status !== "done" && item.due_state === "today" && (
                      <span className="block text-xs font-medium text-amber-900">
                        ● {t("invoices.due.today")}
                      </span>
                    )}
                  </td>
                  {multiple && <td className="py-2 pr-4">{item.instance_name}</td>}
                  <td className="py-2">
                    <div className="flex flex-wrap justify-end gap-2">
                      {item.kind !== "task" && (
                        <Link
                          className="inline-flex h-8 items-center rounded-md border border-slate-300 px-2 text-sm whitespace-nowrap text-slate-900"
                          to={`/invoices/${item.instance_id}/${String(item.paperless_id)}`}
                          aria-label={t("tasks.editInvoiceFor", { title: item.title })}
                        >
                          {t("tasks.editInvoice")}
                        </Link>
                      )}
                      {item.status === "done" && (
                        <span className="inline-flex h-8 items-center rounded border border-emerald-300 bg-emerald-50 px-2 text-xs font-medium whitespace-nowrap text-emerald-900">
                          {item.done_at
                            ? t("tasks.doneOn", { date: formatDateTime(item.done_at) })
                            : t("tasks.doneLabel")}
                        </span>
                      )}
                      {item.status !== "done" && item.kind !== "invoice" && (
                        <Button
                          type="button"
                          size="sm"
                          disabled={busy !== null}
                          aria-label={t("tasks.doneFor", { title: item.title })}
                          onClick={() => void onDone(item)}
                        >
                          {busy === itemKey(item) ? t("tasks.saving") : t("tasks.done")}
                        </Button>
                      )}
                    </div>
                  </td>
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
            <Label htmlFor="task-page-size">{t("invoices.pages.size")}</Label>
            <select
              id="task-page-size"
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
