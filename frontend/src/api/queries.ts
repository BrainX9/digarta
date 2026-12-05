import { useInfiniteQuery, useQuery } from "@tanstack/react-query";

import {
  api,
  type ApiKeyInfo,
  type CreatedApiKey,
  type CurrentUser,
  type DocumentInfo,
  type InstanceMeta,
} from "./client";
import type { components } from "./schema";

export const meQueryKey = ["auth", "me"] as const;
export const metaQueryKey = ["meta"] as const;
export const apiKeysQueryKey = ["api-keys"] as const;
export const documentsQueryKey = ["documents"] as const;
export const attachmentsQueryKey = (documentId: string) =>
  ["documents", documentId, "attachments"] as const;

/** The signed-in user, or `null` without a valid session. */
export function useCurrentUser() {
  return useQuery({
    queryKey: meQueryKey,
    queryFn: async (): Promise<CurrentUser | null> => {
      const { data, response } = await api.GET("/api/v1/auth/me");
      if (response.status === 401) return null;
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
    retry: false,
    staleTime: 60_000,
  });
}

/** Version and source link of this instance (FR-55). */
export function useInstanceMeta() {
  return useQuery({
    queryKey: metaQueryKey,
    queryFn: async (): Promise<InstanceMeta> => {
      const { data, response } = await api.GET("/api/v1/meta");
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
    staleTime: Infinity,
  });
}

export type UpdateStatus = components["schemas"]["UpdateStatus"];

/** Newer stable release for admins (checked by the server at most once a day). */
export function useUpdateStatus(enabled: boolean) {
  return useQuery({
    queryKey: ["admin", "update"] as const,
    enabled,
    queryFn: async (): Promise<UpdateStatus | null> => {
      const { data } = await api.GET("/api/v1/admin/update");
      return data ?? null;
    },
    retry: false,
    staleTime: 60 * 60 * 1000,
  });
}

export type LoginResult =
  | { kind: "ok"; user: CurrentUser }
  | { kind: "invalid" }
  | { kind: "throttled"; retryAfterSeconds: number }
  | { kind: "error" };

export async function login(username: string, password: string): Promise<LoginResult> {
  try {
    const { data, response } = await api.POST("/api/v1/auth/login", {
      body: { username, password },
    });
    if (data) return { kind: "ok", user: data };
    if (response.status === 401) return { kind: "invalid" };
    if (response.status === 429) {
      const retryAfter = Number(response.headers.get("Retry-After"));
      return { kind: "throttled", retryAfterSeconds: Number.isFinite(retryAfter) ? retryAfter : 0 };
    }
    return { kind: "error" };
  } catch {
    return { kind: "error" };
  }
}

export async function logout(): Promise<void> {
  await api.POST("/api/v1/auth/logout");
}

/** The signed-in user's API keys: active ones and recently revoked or expired ones. */
export function useApiKeys() {
  return useQuery({
    queryKey: apiKeysQueryKey,
    queryFn: async (): Promise<ApiKeyInfo[]> => {
      const { data, response } = await api.GET("/api/v1/api-keys");
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

export type ExpiryDays = 30 | 90 | 365 | null;

export type CreateApiKeyResult =
  { kind: "ok"; key: CreatedApiKey } | { kind: "limit" } | { kind: "error" };

export async function createApiKey(
  name: string,
  expiresInDays: ExpiryDays,
  allowDelete = false,
): Promise<CreateApiKeyResult> {
  try {
    const { data, response } = await api.POST("/api/v1/api-keys", {
      body: {
        name,
        expires_in_days: expiresInDays,
        scopes: allowDelete ? ["upload", "delete"] : ["upload"],
      },
    });
    if (data) return { kind: "ok", key: data };
    return response.status === 409 ? { kind: "limit" } : { kind: "error" };
  } catch {
    return { kind: "error" };
  }
}

/** Revokes one of the user's keys; `true` on success. */
export async function revokeApiKey(id: string): Promise<boolean> {
  try {
    const { response } = await api.DELETE("/api/v1/api-keys/{key_id}", {
      params: { path: { key_id: id } },
    });
    return response.ok;
  } catch {
    return false;
  }
}

const DOCUMENT_PAGE_SIZE = 50;
/** While any document is in one of these states, the list refreshes itself. */
export const IN_PROGRESS_STATES: ReadonlySet<DocumentInfo["state"]> = new Set([
  "OCR_PENDING",
  "OCR_PROCESSING",
  "AI_PROCESSING",
  "EXPORTING",
  "EXPORT_VERIFYING",
  "RECONCILING",
]);
export const DOCUMENT_POLL_MS = 5000;

/** The signed-in user's documents, newest first, loaded page by page. */
export function useDocuments() {
  return useInfiniteQuery({
    queryKey: documentsQueryKey,
    initialPageParam: undefined as string | undefined,
    queryFn: async ({
      pageParam,
    }): Promise<{ items: DocumentInfo[]; next_before?: string | null }> => {
      const { data, response } = await api.GET("/api/v1/documents", {
        params: {
          query: pageParam
            ? { limit: DOCUMENT_PAGE_SIZE, before: pageParam }
            : { limit: DOCUMENT_PAGE_SIZE },
        },
      });
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
    getNextPageParam: (lastPage) => lastPage.next_before ?? undefined,
    // Poll only while background work is pending or running; otherwise stay quiet.
    refetchInterval: (query) =>
      query.state.data?.pages.some((page) =>
        page.items.some((item) => IN_PROGRESS_STATES.has(item.state)),
      )
        ? DOCUMENT_POLL_MS
        : false,
  });
}

export type ImportResult =
  | { kind: "ok" }
  | { kind: "duplicate" | "already_imported" | "unsupported" | "not_ready" | "unavailable" }
  | { kind: "error" };

const IMPORT_CONFLICTS = new Set([
  "duplicate",
  "already_imported",
  "unsupported",
  "not_ready",
  "unavailable",
]);

/** Take a PDF attachment of an e-mail over as a separate document. */
export async function importAttachment(
  documentId: string,
  position: number,
): Promise<ImportResult> {
  try {
    const { data, error, response } = await api.POST(
      "/api/v1/documents/{document_id}/attachments/{position}/import",
      { params: { path: { document_id: documentId, position } } },
    );
    if (data) return { kind: "ok" };
    const detail = (error as { detail?: unknown } | undefined)?.detail;
    if (response.status === 409 && typeof detail === "string" && IMPORT_CONFLICTS.has(detail)) {
      return { kind: detail as Exclude<ImportResult["kind"], "ok" | "error"> };
    }
    return { kind: "error" };
  } catch {
    return { kind: "error" };
  }
}

export type RetryResult =
  | { kind: "ok" }
  | { kind: "not_failed" | "not_retryable" | "conflict" }
  | { kind: "throttled"; retryAfterSeconds: number }
  | { kind: "error" };

const RETRY_CONFLICTS = new Set(["not_failed", "not_retryable", "conflict"]);

/** Retry the failed stage of a document; the document returns to the stage's entry state. */
export async function retryDocument(documentId: string): Promise<RetryResult> {
  try {
    const { data, error, response } = await api.POST("/api/v1/documents/{document_id}/retry", {
      params: { path: { document_id: documentId } },
    });
    if (data) return { kind: "ok" };
    if (response.status === 429) {
      const retryAfter = Number(response.headers.get("Retry-After"));
      return { kind: "throttled", retryAfterSeconds: Number.isFinite(retryAfter) ? retryAfter : 0 };
    }
    const detail = (error as { detail?: unknown } | undefined)?.detail;
    if (response.status === 409 && typeof detail === "string" && RETRY_CONFLICTS.has(detail)) {
      return { kind: detail as Exclude<RetryResult["kind"], "ok" | "throttled" | "error"> };
    }
    return { kind: "error" };
  } catch {
    return { kind: "error" };
  }
}

export type DeleteResult = { kind: "ok" } | { kind: "export_running" } | { kind: "error" };

/** Deletes the document in DIGARTA only (0.2.0); Paperless-ngx is never changed. */
export async function deleteDocument(documentId: string): Promise<DeleteResult> {
  try {
    const { response } = await api.DELETE("/api/v1/documents/{document_id}", {
      params: { path: { document_id: documentId } },
    });
    if (response.status === 204) return { kind: "ok" };
    if (response.status === 409) return { kind: "export_running" };
    return { kind: "error" };
  } catch {
    return { kind: "error" };
  }
}
