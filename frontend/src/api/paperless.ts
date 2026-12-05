import { useQuery } from "@tanstack/react-query";

import { api, type AdminInstanceInfo, type ConnectionInfo, type PaperlessOverview } from "./client";

export const paperlessQueryKey = ["paperless", "instances"] as const;
export const adminInstancesQueryKey = ["admin", "paperless-instances"] as const;

/** Error codes the backend returns for a failed token check (ADR-0011). */
export const CONNECTION_ERRORS = [
  "token_rejected",
  "unsupported_version",
  "invalid_url",
  "target_blocked",
  "https_required",
  "unresolvable",
  "unreachable",
  "timeout",
  "tls_error",
  "invalid_response",
  "token_unreadable",
  "encryption_unavailable",
  "refresh_failed",
  "pagination_ignored",
] as const;
export type ConnectionError = (typeof CONNECTION_ERRORS)[number];

export function isConnectionError(value: unknown): value is ConnectionError {
  return typeof value === "string" && (CONNECTION_ERRORS as readonly string[]).includes(value);
}

function detailOf(error: unknown): unknown {
  return (error as { detail?: unknown } | undefined)?.detail;
}

function retryAfter(response: Response): number {
  const seconds = Number(response.headers.get("Retry-After"));
  return Number.isFinite(seconds) ? seconds : 0;
}

/** While a metadata refresh is waiting or running, the overview refreshes itself. */
export const METADATA_POLL_MS = 3000;

export function usePaperless() {
  return useQuery({
    queryKey: paperlessQueryKey,
    refetchInterval: (query) =>
      query.state.data?.instances.some((i) => i.connection?.metadata.refreshing)
        ? METADATA_POLL_MS
        : false,
    queryFn: async (): Promise<PaperlessOverview> => {
      const { data, response } = await api.GET("/api/v1/paperless/instances");
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

export type ConnectionResult =
  | { kind: "ok"; connection: ConnectionInfo }
  | { kind: "failed"; code: ConnectionError }
  | { kind: "throttled"; retryAfterSeconds: number }
  | { kind: "error" };

export async function saveConnection(instanceId: string, token: string): Promise<ConnectionResult> {
  try {
    const { data, error, response } = await api.PUT(
      "/api/v1/paperless/instances/{instance_id}/connection",
      { params: { path: { instance_id: instanceId } }, body: { token } },
    );
    if (data) return { kind: "ok", connection: data };
    if (response.status === 429) {
      return { kind: "throttled", retryAfterSeconds: retryAfter(response) };
    }
    const detail = detailOf(error);
    return isConnectionError(detail) ? { kind: "failed", code: detail } : { kind: "error" };
  } catch {
    return { kind: "error" };
  }
}

/** Checks the stored token again; a failed check comes back as `ok` with `last_error`. */
export async function checkConnection(instanceId: string): Promise<ConnectionResult> {
  try {
    const { data, error, response } = await api.POST(
      "/api/v1/paperless/instances/{instance_id}/connection/check",
      { params: { path: { instance_id: instanceId } } },
    );
    if (data) return { kind: "ok", connection: data };
    if (response.status === 429) {
      return { kind: "throttled", retryAfterSeconds: retryAfter(response) };
    }
    const detail = detailOf(error);
    return isConnectionError(detail) ? { kind: "failed", code: detail } : { kind: "error" };
  } catch {
    return { kind: "error" };
  }
}

export type RefreshResult =
  | { kind: "ok" }
  | { kind: "throttled"; retryAfterSeconds: number }
  | { kind: "failed"; code: ConnectionError }
  | { kind: "error" };

/** Asks the worker to fetch the metadata again; the overview shows the progress. */
export async function refreshMetadata(instanceId: string): Promise<RefreshResult> {
  try {
    const { data, error, response } = await api.POST(
      "/api/v1/paperless/instances/{instance_id}/metadata/refresh",
      { params: { path: { instance_id: instanceId } } },
    );
    if (data) return { kind: "ok" };
    if (response.status === 429) {
      return { kind: "throttled", retryAfterSeconds: retryAfter(response) };
    }
    const detail = detailOf(error);
    return isConnectionError(detail) ? { kind: "failed", code: detail } : { kind: "error" };
  } catch {
    return { kind: "error" };
  }
}

/** Removes the user's own connection; `true` on success. */
export async function deleteConnection(instanceId: string): Promise<boolean> {
  try {
    const { response } = await api.DELETE("/api/v1/paperless/instances/{instance_id}/connection", {
      params: { path: { instance_id: instanceId } },
    });
    return response.ok;
  } catch {
    return false;
  }
}

export function useAdminInstances(enabled: boolean) {
  return useQuery({
    queryKey: adminInstancesQueryKey,
    enabled,
    queryFn: async (): Promise<AdminInstanceInfo[]> => {
      const { data, response } = await api.GET("/api/v1/admin/paperless-instances");
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

export type InstanceResult =
  | { kind: "ok"; instance: AdminInstanceInfo }
  | { kind: "name_taken" }
  | { kind: "invalid_url" }
  | { kind: "error" };

function instanceFailure(error: unknown): InstanceResult {
  const detail = detailOf(error);
  return detail === "name_taken" || detail === "invalid_url" ? { kind: detail } : { kind: "error" };
}

export async function createInstance(name: string, baseUrl: string): Promise<InstanceResult> {
  try {
    const { data, error } = await api.POST("/api/v1/admin/paperless-instances", {
      body: { name, base_url: baseUrl },
    });
    return data ? { kind: "ok", instance: data } : instanceFailure(error);
  } catch {
    return { kind: "error" };
  }
}

export async function updateInstance(
  id: string,
  changes: { name?: string; base_url?: string },
): Promise<InstanceResult> {
  try {
    const { data, error } = await api.PATCH("/api/v1/admin/paperless-instances/{instance_id}", {
      params: { path: { instance_id: id } },
      body: changes,
    });
    return data ? { kind: "ok", instance: data } : instanceFailure(error);
  } catch {
    return { kind: "error" };
  }
}

/** Removes an instance and every user's connection to it; `true` on success. */
export async function deleteInstance(id: string): Promise<boolean> {
  try {
    const { response } = await api.DELETE("/api/v1/admin/paperless-instances/{instance_id}", {
      params: { path: { instance_id: id } },
    });
    return response.ok;
  } catch {
    return false;
  }
}
