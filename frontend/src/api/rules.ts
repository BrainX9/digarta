import { useQuery } from "@tanstack/react-query";

import { api } from "./client";
import type { components } from "./schema";

/** Learned rules (0.7.0, ADR-0018): personal, per Paperless-ngx instance, created only after
 * the user confirmed them. */
export type LearnedRule = components["schemas"]["LearnedRuleInfo"];
export type RuleCandidate = components["schemas"]["RuleCandidateInfo"];
export type RuleTest = components["schemas"]["RuleTestInfo"];
export type Condition = LearnedRule["conditions"][number];
export type Consequence = LearnedRule["consequences"][number];
export type ConditionKind = Condition["kind"];
export type ConsequenceKind = Consequence["kind"];

export const CONDITION_KINDS: readonly ConditionKind[] = [
  "correspondent",
  "document_type",
  "title_contains",
  "text_contains",
  "sender",
];
export const CONSEQUENCE_KINDS: readonly ConsequenceKind[] = [
  "set_correspondent",
  "set_document_type",
  "add_tags",
  "set_custom_field",
  "set_task",
];

export const learnedRulesQueryKey = ["rules", "learned"] as const;

export function useLearnedRules() {
  return useQuery({
    queryKey: learnedRulesQueryKey,
    queryFn: async (): Promise<LearnedRule[]> => {
      const { data, response } = await api.GET("/api/v1/rules/learned");
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

export type RuleResult =
  | { kind: "ok"; rule: LearnedRule }
  | { kind: "error"; code: string; ruleId?: string | null; problems: string[] };

function failure(error: unknown, status: number): RuleResult {
  const body = (error ?? {}) as { detail?: unknown; rule_id?: string | null; problems?: string[] };
  if (typeof body.detail === "string") {
    return {
      kind: "error",
      code: body.detail,
      ruleId: body.rule_id ?? null,
      problems: Array.isArray(body.problems) ? body.problems : [],
    };
  }
  return { kind: "error", code: status === 404 ? "not_found" : "error", problems: [] };
}

export async function createRule(body: {
  instance_id: string;
  document_id?: string | null;
  privacy_class?: number | null;
  conditions: Condition[];
  consequences: Consequence[];
}): Promise<RuleResult> {
  try {
    const { data, error, response } = await api.POST("/api/v1/rules/learned", { body });
    return data ? { kind: "ok", rule: data } : failure(error, response.status);
  } catch {
    return { kind: "error", code: "error", problems: [] };
  }
}

export type ChangeRuleBody = components["schemas"]["ChangeLearnedRule"];

export async function changeRule(ruleId: string, body: ChangeRuleBody): Promise<RuleResult> {
  try {
    const { data, error, response } = await api.PUT("/api/v1/rules/learned/{rule_id}", {
      params: { path: { rule_id: ruleId } },
      body,
    });
    return data ? { kind: "ok", rule: data } : failure(error, response.status);
  } catch {
    return { kind: "error", code: "error", problems: [] };
  }
}

export async function deleteRule(ruleId: string): Promise<boolean> {
  try {
    const { response } = await api.DELETE("/api/v1/rules/learned/{rule_id}", {
      params: { path: { rule_id: ruleId } },
    });
    return response.status === 204;
  } catch {
    return false;
  }
}

export async function testRules(
  documentId: string,
  instanceId: string,
): Promise<RuleTest | { error: string }> {
  try {
    const { data, error, response } = await api.POST("/api/v1/rules/learned/test", {
      body: { document_id: documentId, instance_id: instanceId },
    });
    if (data) return data;
    const result = failure(error, response.status);
    return { error: result.kind === "error" ? result.code : "error" };
  } catch {
    return { error: "error" };
  }
}

export async function ruleCandidate(documentId: string): Promise<RuleCandidate | null> {
  try {
    const { data } = await api.GET("/api/v1/documents/{document_id}/rule-candidate", {
      params: { path: { document_id: documentId } },
    });
    return data ?? null;
  } catch {
    return null;
  }
}

export async function suggestFromRules(
  documentId: string,
  instanceId: string | undefined,
): Promise<{ kind: "ok" } | { kind: "error"; code: string }> {
  try {
    const { data, error, response } = await api.POST(
      "/api/v1/documents/{document_id}/suggestions/rules",
      {
        params: { path: { document_id: documentId } },
        body: instanceId ? { instance_id: instanceId } : {},
      },
    );
    if (data) return { kind: "ok" };
    const detail = (error as { detail?: unknown } | undefined)?.detail;
    return {
      kind: "error",
      code: typeof detail === "string" ? detail : response.status === 404 ? "not_found" : "error",
    };
  } catch {
    return { kind: "error", code: "error" };
  }
}
