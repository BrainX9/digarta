import { useQuery } from "@tanstack/react-query";

import { api, type CurrentUser, type InstanceMeta } from "./client";

export const meQueryKey = ["auth", "me"] as const;
export const metaQueryKey = ["meta"] as const;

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
