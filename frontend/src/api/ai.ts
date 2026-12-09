import { useQuery } from "@tanstack/react-query";

import { api, type DiscoveredModelInfo, type ModelInfo, type ProviderInfo } from "./client";
import type { components } from "./schema";

export const aiProvidersQueryKey = ["admin", "ai-providers"] as const;

export type ProviderKind = ProviderInfo["kind"];

export function useAIProviders() {
  return useQuery({
    queryKey: aiProvidersQueryKey,
    queryFn: async (): Promise<ProviderInfo[]> => {
      const { data, response } = await api.GET("/api/v1/admin/ai-providers");
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

/** `ok` with the value, or the backend's error code (`detail`), or `error`. */
export type AIResult<T> = { kind: "ok"; value: T } | { kind: "failed"; code: string };

function failed(error: unknown, status: number): { kind: "failed"; code: string } {
  const detail = (error as { detail?: unknown } | undefined)?.detail;
  if (status === 429) return { kind: "failed", code: "throttled" };
  return { kind: "failed", code: typeof detail === "string" ? detail : "error" };
}

async function attempt<T>(
  call: () => Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<AIResult<T>> {
  try {
    const { data, error, response } = await call();
    if (response.ok) return { kind: "ok", value: data as T };
    return failed(error, response.status);
  } catch {
    return { kind: "failed", code: "error" };
  }
}

export interface ProviderInput {
  name: string;
  kind: ProviderKind;
  base_url: string;
  external: boolean;
  api_key?: string;
}

export function createProvider(input: ProviderInput): Promise<AIResult<ProviderInfo>> {
  return attempt(() => api.POST("/api/v1/admin/ai-providers", { body: input }));
}

export function updateProvider(
  id: string,
  changes: {
    name?: string;
    base_url?: string;
    external?: boolean;
    enabled?: boolean;
    api_key?: string;
    clear_api_key?: boolean;
  },
): Promise<AIResult<ProviderInfo>> {
  return attempt(() =>
    api.PATCH("/api/v1/admin/ai-providers/{provider_id}", {
      params: { path: { provider_id: id } },
      body: { ...changes, clear_api_key: changes.clear_api_key ?? false },
    }),
  );
}

export function deleteProvider(id: string): Promise<AIResult<unknown>> {
  return attempt(() =>
    api.DELETE("/api/v1/admin/ai-providers/{provider_id}", {
      params: { path: { provider_id: id } },
    }),
  );
}

export function discoverModels(id: string): Promise<AIResult<DiscoveredModelInfo[]>> {
  return attempt(() =>
    api.POST("/api/v1/admin/ai-providers/{provider_id}/discover", {
      params: { path: { provider_id: id } },
    }),
  );
}

export interface ModelInput {
  name: string;
  display_name?: string;
  context_tokens?: number;
  max_output_tokens?: number;
  timeout_seconds?: number;
  structured_output?: ModelInfo["structured_output"];
}

export function addModel(providerId: string, input: ModelInput): Promise<AIResult<ModelInfo>> {
  return attempt(() =>
    api.POST("/api/v1/admin/ai-providers/{provider_id}/models", {
      params: { path: { provider_id: providerId } },
      body: input,
    }),
  );
}

export function updateModel(
  providerId: string,
  modelId: string,
  changes: Partial<Omit<ModelInput, "name">> & {
    enabled?: boolean;
    privacy_class?: 1 | 2 | 3;
    unclassify?: boolean;
    text_enabled?: boolean;
    ocr_enabled?: boolean;
  },
): Promise<AIResult<ModelInfo>> {
  return attempt(() =>
    api.PATCH("/api/v1/admin/ai-providers/{provider_id}/models/{model_id}", {
      params: { path: { provider_id: providerId, model_id: modelId } },
      body: changes,
    }),
  );
}

export type OcrTestResult = components["schemas"]["OcrTestResult"];

/** Sends a synthetic test image (never a document) to an OCR model (0.8.0). */
export function testOcrModel(
  providerId: string,
  modelId: string,
): Promise<AIResult<OcrTestResult>> {
  return attempt(() =>
    api.POST("/api/v1/admin/ai-providers/{provider_id}/models/{model_id}/ocr-test", {
      params: { path: { provider_id: providerId, model_id: modelId } },
    }),
  );
}

export function deleteModel(providerId: string, modelId: string): Promise<AIResult<unknown>> {
  return attempt(() =>
    api.DELETE("/api/v1/admin/ai-providers/{provider_id}/models/{model_id}", {
      params: { path: { provider_id: providerId, model_id: modelId } },
    }),
  );
}

export const aiSettingsQueryKey = ["admin", "settings", "ai"] as const;

export function useAISettings() {
  return useQuery({
    queryKey: aiSettingsQueryKey,
    queryFn: async () => {
      const { data, response } = await api.GET("/api/v1/admin/settings/ai");
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

/** The kill switch for external AI providers (FR-32). */
export function setExternalEnabled(enabled: boolean): Promise<AIResult<unknown>> {
  return attempt(() =>
    api.PUT("/api/v1/admin/settings/ai", { body: { external_enabled: enabled } }),
  );
}

/** Privacy class of new uploads (0.5.0, ADR-0014). */
export function setDefaultDocumentClass(value: 1 | 2 | 3): Promise<AIResult<unknown>> {
  return attempt(() =>
    api.PUT("/api/v1/admin/settings/ai", { body: { default_document_class: value } }),
  );
}
