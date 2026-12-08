import { useQuery } from "@tanstack/react-query";

import { api } from "./client";
import type { components } from "./schema";

/** Automation rules (0.7.0, ADR-0019): configured by their owner, acting on own uploads. */
export type Automation = components["schemas"]["AutomationInfo"];
export type AutomationBody = components["schemas"]["AutomationBody"];
export type AutomationActions = components["schemas"]["Actions"];
export type AutomationCondition = AutomationBody["conditions"][number];
export type AutomationTest = components["schemas"]["AutomationTestInfo"];
export type ChangeAutomationBody = components["schemas"]["ChangeAutomation"];
export type AdminUser = components["schemas"]["UserInfo"];

export const AUTOMATION_CONDITION_KINDS: readonly AutomationCondition["kind"][] = [
  "source",
  "api_key",
  "file_kind",
  "title_contains",
  "text_contains",
  "sender",
  "missing_text",
];
export const SENSITIVE = ["lower_class", "ai", "ocr", "approve", "export"] as const;

export const automationsQueryKey = ["rules", "automations"] as const;

export function useAutomations() {
  return useQuery({
    queryKey: automationsQueryKey,
    queryFn: async (): Promise<Automation[]> => {
      const { data, response } = await api.GET("/api/v1/rules/automations");
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

export type AutomationResult =
  { kind: "ok"; automation: Automation } | { kind: "error"; code: string; problems: string[] };

function failure(error: unknown, status: number): { code: string; problems: string[] } {
  const body = (error ?? {}) as { detail?: unknown; problems?: unknown };
  if (typeof body.detail === "string") {
    return {
      code: body.detail,
      problems: Array.isArray(body.problems) ? (body.problems as string[]) : [],
    };
  }
  return {
    code: status === 422 ? "invalid_rule" : status === 404 ? "not_found" : "error",
    problems: [],
  };
}

export async function createAutomation(body: AutomationBody): Promise<AutomationResult> {
  try {
    const { data, error, response } = await api.POST("/api/v1/rules/automations", { body });
    return data
      ? { kind: "ok", automation: data }
      : { kind: "error", ...failure(error, response.status) };
  } catch {
    return { kind: "error", code: "error", problems: [] };
  }
}

export async function changeAutomation(
  ruleId: string,
  body: ChangeAutomationBody,
): Promise<AutomationResult> {
  try {
    const { data, error, response } = await api.PUT("/api/v1/rules/automations/{rule_id}", {
      params: { path: { rule_id: ruleId } },
      body,
    });
    return data
      ? { kind: "ok", automation: data }
      : { kind: "error", ...failure(error, response.status) };
  } catch {
    return { kind: "error", code: "error", problems: [] };
  }
}

export async function deleteAutomation(ruleId: string): Promise<boolean> {
  try {
    const { response } = await api.DELETE("/api/v1/rules/automations/{rule_id}", {
      params: { path: { rule_id: ruleId } },
    });
    return response.status === 204;
  } catch {
    return false;
  }
}

export async function orderAutomations(ids: string[]): Promise<boolean> {
  try {
    const { data } = await api.PUT("/api/v1/rules/automations/order", { body: { ids } });
    return data !== undefined;
  } catch {
    return false;
  }
}

export async function testAutomations(
  documentId: string,
): Promise<AutomationTest | { error: string }> {
  try {
    const { data, response } = await api.POST("/api/v1/rules/automations/test", {
      body: { document_id: documentId },
    });
    return data ?? { error: response.status === 404 ? "not_found" : "error" };
  } catch {
    return { error: "error" };
  }
}

export const adminUsersQueryKey = ["admin", "users"] as const;

export function useAdminUsers() {
  return useQuery({
    queryKey: adminUsersQueryKey,
    queryFn: async (): Promise<AdminUser[]> => {
      const { data, response } = await api.GET("/api/v1/admin/users");
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

export async function setAutomationAllowed(userId: string, allowed: boolean): Promise<boolean> {
  try {
    const { data } = await api.PUT("/api/v1/admin/users/{user_id}/automation", {
      params: { path: { user_id: userId } },
      body: { allowed },
    });
    return data !== undefined;
  } catch {
    return false;
  }
}

export type AutomationRun = components["schemas"]["AutomationRunInfo"];

/** The automation log of one document (null: no automation acted on it). */
export function useAutomationRun(documentId: string, state: string) {
  return useQuery({
    queryKey: ["documents", documentId, "automation", state],
    queryFn: async (): Promise<AutomationRun | null> => {
      const { data, response } = await api.GET("/api/v1/rules/automations/runs/{document_id}", {
        params: { path: { document_id: documentId } },
      });
      if (response.status !== 200) throw new Error(`unexpected status ${String(response.status)}`);
      return data ?? null;
    },
  });
}

export type DefaultTag = components["schemas"]["DefaultTagInfo"];

export function useDefaultTag(instanceId: string) {
  return useQuery({
    queryKey: ["admin", "default-tag", instanceId],
    enabled: instanceId !== "",
    queryFn: async (): Promise<DefaultTag> => {
      const { data, response } = await api.GET(
        "/api/v1/admin/paperless-instances/{instance_id}/default-tag",
        { params: { path: { instance_id: instanceId } } },
      );
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

export async function saveDefaultTag(
  instanceId: string,
  body: DefaultTag,
): Promise<DefaultTag | { error: string }> {
  try {
    const { data, error } = await api.PUT(
      "/api/v1/admin/paperless-instances/{instance_id}/default-tag",
      { params: { path: { instance_id: instanceId } }, body },
    );
    if (data) return data;
    const detail = (error as { detail?: unknown } | undefined)?.detail;
    return { error: typeof detail === "string" ? detail : "error" };
  } catch {
    return { error: "error" };
  }
}
