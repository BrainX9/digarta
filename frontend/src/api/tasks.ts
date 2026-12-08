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
export type TaskStatus = "open" | "done" | "all";
export type TaskQuery = TaskFilter & {
  status: TaskStatus;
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
        status: filter.status,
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

// --- Task detail view (0.6.5, ADR-0017) ---------------------------------------------------

export type TaskDetail = components["schemas"]["TaskDetailInfo"];
export type SaveTaskBody = components["schemas"]["SaveTask"];
export type TaskPreview = TaskDetail["preview"];

export function taskQueryKey(instanceId: string, paperlessId: string) {
  return [...tasksQueryKey, "detail", instanceId, paperlessId] as const;
}

/** One document as Paperless-ngx has it now (live, with the user's own token). */
export function useTask(instanceId: string, paperlessId: string) {
  return useQuery({
    queryKey: taskQueryKey(instanceId, paperlessId),
    queryFn: async (): Promise<TaskDetail | { error: string }> => {
      const { data, error, response } = await api.GET(
        "/api/v1/tasks/{instance_id}/{paperless_id}",
        { params: { path: { instance_id: instanceId, paperless_id: Number(paperlessId) } } },
      );
      if (data) return data;
      if (response.status === 404) return { error: "not_found" };
      const detail = (error as { detail?: unknown } | undefined)?.detail;
      return { error: typeof detail === "string" ? detail : "error" };
    },
    staleTime: Infinity,
    retry: false,
  });
}

export type SaveTaskResult =
  | { kind: "ok"; task: TaskDetail; changed: number }
  | { kind: "invalid"; errors: { field: string; code: string }[] }
  | { kind: "error"; code: string };

/** Write the form; ``task`` false = done, true = reopen, all in one request. */
export async function saveTask(
  instanceId: string,
  paperlessId: number,
  body: SaveTaskBody,
): Promise<SaveTaskResult> {
  try {
    const { data, error, response } = await api.PUT("/api/v1/tasks/{instance_id}/{paperless_id}", {
      params: { path: { instance_id: instanceId, paperless_id: paperlessId } },
      body,
    });
    if (data) return { kind: "ok", task: data.task, changed: data.changed };
    if (response.status === 404) return { kind: "error", code: "not_found" };
    const detail = (error as { detail?: unknown } | undefined)?.detail;
    if (detail && typeof detail === "object" && "errors" in detail) {
      return {
        kind: "invalid",
        errors: (detail as { errors: { field: string; code: string }[] }).errors,
      };
    }
    return { kind: "error", code: typeof detail === "string" ? detail : "error" };
  } catch {
    return { kind: "error", code: "error" };
  }
}

export function thumbnailUrl(instanceId: string, paperlessId: number): string {
  return `/api/v1/tasks/${encodeURIComponent(instanceId)}/${String(paperlessId)}/thumbnail`;
}

export const taskSettingsQueryKey = ["admin", "task-settings"] as const;

export function useTaskSettings() {
  return useQuery({
    queryKey: taskSettingsQueryKey,
    queryFn: async () => {
      const { data, response } = await api.GET("/api/v1/admin/settings/tasks");
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

export async function saveTaskPreview(preview: TaskPreview): Promise<TaskPreview | null> {
  try {
    const { data } = await api.PUT("/api/v1/admin/settings/tasks", { body: { preview } });
    return data?.preview ?? null;
  } catch {
    return null;
  }
}

// --- Paperless-ngx notes (0.6.5, ADR-0017) ------------------------------------------------

export type Note = components["schemas"]["NoteInfo"];
export const MAX_NOTE_LENGTH = 10_000;

export function notesQueryKey(instanceId: string, paperlessId: string) {
  return [...taskQueryKey(instanceId, paperlessId), "notes"] as const;
}

export function useNotes(instanceId: string, paperlessId: string) {
  return useQuery({
    queryKey: notesQueryKey(instanceId, paperlessId),
    queryFn: async (): Promise<Note[] | { error: string }> => {
      const { data, error } = await api.GET("/api/v1/tasks/{instance_id}/{paperless_id}/notes", {
        params: { path: { instance_id: instanceId, paperless_id: Number(paperlessId) } },
      });
      if (data) return data.notes;
      const detail = (error as { detail?: unknown } | undefined)?.detail;
      return { error: typeof detail === "string" ? detail : "error" };
    },
    staleTime: Infinity,
    retry: false,
  });
}

export type NotesResult = { kind: "ok"; notes: Note[] } | { kind: "error"; code: string };

function noteFailure(status: number, error: unknown): NotesResult {
  const detail = (error as { detail?: unknown } | undefined)?.detail;
  if (typeof detail === "string" && detail !== "note not found" && detail !== "task not found") {
    return { kind: "error", code: detail };
  }
  return { kind: "error", code: status === 404 ? "not_found" : "error" };
}

/** Create a Markdown note in Paperless-ngx (separate from the form). */
export async function addNote(
  instanceId: string,
  paperlessId: number,
  text: string,
): Promise<NotesResult> {
  try {
    const { data, error, response } = await api.POST(
      "/api/v1/tasks/{instance_id}/{paperless_id}/notes",
      {
        params: { path: { instance_id: instanceId, paperless_id: paperlessId } },
        body: { text },
      },
    );
    return data ? { kind: "ok", notes: data.notes } : noteFailure(response.status, error);
  } catch {
    return { kind: "error", code: "error" };
  }
}

/** Delete one of the user's own notes (the server checks the author again). */
export async function deleteNote(
  instanceId: string,
  paperlessId: number,
  noteId: number,
): Promise<NotesResult> {
  try {
    const { data, error, response } = await api.DELETE(
      "/api/v1/tasks/{instance_id}/{paperless_id}/notes/{note_id}",
      {
        params: {
          path: { instance_id: instanceId, paperless_id: paperlessId, note_id: noteId },
        },
      },
    );
    return data ? { kind: "ok", notes: data.notes } : noteFailure(response.status, error);
  } catch {
    return { kind: "error", code: "error" };
  }
}

// --- Task history (0.7.0, ADR-0021) ---------------------------------------------------------

export type TaskHistory = components["schemas"]["TaskHistoryInfo"];
export type TaskEvent = components["schemas"]["TaskEventInfo"];

export function useTaskHistory(instanceId: string, paperlessId: string) {
  return useQuery({
    queryKey: [...taskQueryKey(instanceId, paperlessId), "history"],
    queryFn: async (): Promise<TaskHistory> => {
      const { data, response } = await api.GET(
        "/api/v1/tasks/{instance_id}/{paperless_id}/history",
        { params: { path: { instance_id: instanceId, paperless_id: Number(paperlessId) } } },
      );
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}
