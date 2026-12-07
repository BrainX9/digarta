import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { api } from "./client";
import { localToday, type PageSize } from "./invoices";
import type { components } from "./schema";

export type TaskList = components["schemas"]["TaskList"];
export type TaskItem = components["schemas"]["TaskItem"];
export type TaskFilter = {
  correspondent?: number | undefined;
  document_type?: number | undefined;
  instance?: string | undefined;
};
export type TaskQuery = TaskFilter & {
  sort: "created" | "due";
  page: number;
  page_size: PageSize;
};

export const tasksQueryKey = ["tasks"] as const;

/** Documents marked as tasks, plus open invoices if the user wants them (0.6.0, ADR-0015).
 * Whether invoices are shown is the user's stored choice (see ``saveShowInvoices``). */
export function useTasks(filter: TaskQuery) {
  const today = localToday();
  return useQuery({
    queryKey: [...tasksQueryKey, filter, today],
    placeholderData: keepPreviousData,
    queryFn: async (): Promise<TaskList> => {
      const query = {
        sort: filter.sort,
        page: filter.page,
        page_size: filter.page_size,
        today,
        ...(filter.correspondent !== undefined && { correspondent: filter.correspondent }),
        ...(filter.document_type !== undefined && { document_type: filter.document_type }),
        ...(filter.instance !== undefined && { instance: filter.instance }),
      };
      const { data, response } = await api.GET("/api/v1/tasks", { params: { query } });
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
    refetchInterval: (query) => (query.state.data?.syncs.some((s) => s.syncing) ? 3000 : false),
  });
}

export async function saveShowInvoices(value: boolean): Promise<boolean> {
  try {
    const { data } = await api.PUT("/api/v1/tasks/view", { body: { show_invoices: value } });
    return data !== undefined;
  } catch {
    return false;
  }
}

export type CompleteResult = { kind: "ok"; changed: boolean } | { kind: "error"; code: string };

/** Set the task field to false in Paperless-ngx (nothing else changes). */
export async function completeTask(item: TaskItem): Promise<CompleteResult> {
  try {
    const { data, error, response } = await api.POST(
      "/api/v1/tasks/{instance_id}/{paperless_id}/complete",
      { params: { path: { instance_id: item.instance_id, paperless_id: item.paperless_id } } },
    );
    if (data) return { kind: "ok", changed: data.changed };
    if (response.status === 404) return { kind: "error", code: "not_found" };
    const detail = (error as { detail?: unknown } | undefined)?.detail;
    return { kind: "error", code: typeof detail === "string" ? detail : "error" };
  } catch {
    return { kind: "error", code: "error" };
  }
}
