import { useQuery } from "@tanstack/react-query";

import type { components } from "./schema";

import {
  api,
  type AvailableModel,
  type DocumentInfo,
  type FieldErrorInfo,
  type PaperlessMetadataView,
  type RevisionContent,
  type RevisionInfo,
} from "./client";

export const revisionsQueryKey = (documentId: string) =>
  ["documents", documentId, "revisions"] as const;
export const metadataQueryKey = (instanceId: string) =>
  ["paperless", "metadata", instanceId] as const;

/** Conflicts the backend reports for revisions and approvals (ADR-0003, #28). */
export const REVISION_CONFLICTS = [
  "wrong_state",
  "revision_outdated",
  "not_connected",
  "metadata_unavailable",
  "too_many_revisions",
  "original_modified",
  "metadata_changed",
  "conflict",
  "encryption_unavailable",
  "model_unavailable",
  "external_disabled",
  "instance_required",
] as const;
export type RevisionConflict = (typeof REVISION_CONFLICTS)[number];

function isConflict(value: unknown): value is RevisionConflict {
  return typeof value === "string" && (REVISION_CONFLICTS as readonly string[]).includes(value);
}

function problemOf(error: unknown): { detail: unknown; errors: FieldErrorInfo[] } {
  const body = error as { detail?: unknown; errors?: FieldErrorInfo[] } | undefined;
  return { detail: body?.detail, errors: Array.isArray(body?.errors) ? body.errors : [] };
}

export function useRevisions(documentId: string, revision: number) {
  return useQuery({
    queryKey: [...revisionsQueryKey(documentId), revision],
    enabled: revision > 0,
    queryFn: async (): Promise<RevisionInfo[]> => {
      const { data, response } = await api.GET("/api/v1/documents/{document_id}/revisions", {
        params: { path: { document_id: documentId } },
      });
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

export function usePaperlessMetadata(instanceId: string) {
  return useQuery({
    queryKey: metadataQueryKey(instanceId),
    enabled: instanceId !== "",
    queryFn: async (): Promise<PaperlessMetadataView> => {
      const { data, response } = await api.GET(
        "/api/v1/paperless/instances/{instance_id}/metadata",
        { params: { path: { instance_id: instanceId } } },
      );
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

export type ChangeResult =
  | { kind: "ok"; document: DocumentInfo; created: boolean }
  | { kind: "invalid"; errors: FieldErrorInfo[] }
  | { kind: "conflict"; reason: RevisionConflict; errors: FieldErrorInfo[] }
  | { kind: "error" };

function failure(status: number, error: unknown): ChangeResult {
  const { detail, errors } = problemOf(error);
  if (status === 422) return { kind: "invalid", errors };
  if (status === 409 && isConflict(detail)) return { kind: "conflict", reason: detail, errors };
  return { kind: "error" };
}

export async function saveRevision(
  documentId: string,
  baseRevision: number,
  content: RevisionContent,
): Promise<ChangeResult> {
  try {
    const { data, error, response } = await api.POST("/api/v1/documents/{document_id}/revisions", {
      params: { path: { document_id: documentId } },
      body: { base_revision: baseRevision, content },
    });
    if (data) return { kind: "ok", document: data.document, created: data.created };
    return failure(response.status, error);
  } catch {
    return { kind: "error" };
  }
}

export async function approveRevision(documentId: string, revision: number): Promise<ChangeResult> {
  try {
    const { data, error, response } = await api.POST("/api/v1/documents/{document_id}/approval", {
      params: { path: { document_id: documentId } },
      body: { revision },
    });
    if (data) return { kind: "ok", document: data, created: false };
    return failure(response.status, error);
  } catch {
    return { kind: "error" };
  }
}

export async function revokeApproval(documentId: string): Promise<ChangeResult> {
  try {
    const { data, error, response } = await api.DELETE("/api/v1/documents/{document_id}/approval", {
      params: { path: { document_id: documentId } },
    });
    if (data) return { kind: "ok", document: data, created: false };
    return failure(response.status, error);
  } catch {
    return { kind: "error" };
  }
}

/** Starts the transfer of the approved revision to Paperless-ngx (#29). */
export async function startExport(documentId: string): Promise<ChangeResult> {
  try {
    const { data, error, response } = await api.POST("/api/v1/documents/{document_id}/export", {
      params: { path: { document_id: documentId } },
    });
    if (data) return { kind: "ok", document: data, created: false };
    if (response.status === 503) {
      return { kind: "conflict", reason: "encryption_unavailable", errors: [] };
    }
    return failure(response.status, error);
  } catch {
    return { kind: "error" };
  }
}

export const aiModelsQueryKey = ["ai", "models"] as const;

/** Enabled models of enabled providers that every user may choose (#31); with a document,
 * each says whether the privacy policy allows it for that document (0.5.0). */
export function useAIModels(documentId?: string) {
  return useQuery({
    queryKey: [...aiModelsQueryKey, documentId ?? null],
    queryFn: async (): Promise<AvailableModel[]> => {
      const { data, response } = await api.GET("/api/v1/ai/models", {
        params: { query: documentId ? { document_id: documentId } : {} },
      });
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

export const ocrModelsQueryKey = ["ai", "ocr-models"] as const;

/** OCR models a user may choose (0.8.0); with a document, each says whether it may see it. */
export function useOcrModels(documentId?: string) {
  return useQuery({
    queryKey: [...ocrModelsQueryKey, documentId ?? null],
    queryFn: async (): Promise<AvailableModel[]> => {
      const { data, response } = await api.GET("/api/v1/ai/ocr-models", {
        params: { query: documentId ? { document_id: documentId } : {} },
      });
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

export type OcrRunInfo = components["schemas"]["OcrRunInfo"];
export type OcrScope = "missing" | "all";

export function ocrRunQueryKey(documentId: string) {
  return ["documents", documentId, "ocr"] as const;
}

/** The document's latest OCR run; polled while it is queued or running. */
export function useOcrRun(documentId: string) {
  return useQuery({
    queryKey: ocrRunQueryKey(documentId),
    queryFn: async (): Promise<OcrRunInfo | null> => {
      const { data, response } = await api.GET("/api/v1/documents/{document_id}/ocr", {
        params: { path: { document_id: documentId } },
      });
      if (!response.ok) throw new Error(`unexpected status ${String(response.status)}`);
      return data ?? null;
    },
    refetchInterval: (query) =>
      query.state.data && ["queued", "running"].includes(query.state.data.status) ? 3000 : false,
  });
}

export type OcrStartResult = { kind: "ok"; run: OcrRunInfo } | { kind: "error"; code: string };

/** Starts text recognition with an OCR model (0.8.0). */
export async function startOcr(
  documentId: string,
  modelId: string,
  scope: OcrScope,
): Promise<OcrStartResult> {
  try {
    const { data, error } = await api.POST("/api/v1/documents/{document_id}/ocr", {
      params: { path: { document_id: documentId } },
      body: { model_id: modelId, scope },
    });
    if (data) return { kind: "ok", run: data };
    const detail = (error as { detail?: unknown } | undefined)?.detail;
    return { kind: "error", code: typeof detail === "string" ? detail : "error" };
  } catch {
    return { kind: "error", code: "error" };
  }
}

/** Asks an AI model for metadata; the result becomes a revision (#32). */
export async function startSuggestion(
  documentId: string,
  modelId: string,
  instanceId: string | undefined,
): Promise<ChangeResult> {
  try {
    const { data, error, response } = await api.POST(
      "/api/v1/documents/{document_id}/suggestions",
      {
        params: { path: { document_id: documentId } },
        body: { model_id: modelId, ...(instanceId ? { instance_id: instanceId } : {}) },
      },
    );
    if (data) return { kind: "ok", document: data, created: false };
    if (response.status === 429) return { kind: "conflict", reason: "conflict", errors: [] };
    return failure(response.status, error);
  } catch {
    return { kind: "error" };
  }
}

/** Change the privacy class of an own document; lowering needs ``confirm`` (0.5.0). */
export async function setDocumentPrivacyClass(
  documentId: string,
  value: 1 | 2 | 3,
  confirm: boolean,
): Promise<string> {
  try {
    const { data, error } = await api.PUT("/api/v1/documents/{document_id}/privacy-class", {
      params: { path: { document_id: documentId } },
      body: { privacy_class: value, confirm_downgrade: confirm },
    });
    if (data) return "ok";
    const detail = (error as { detail?: unknown } | undefined)?.detail;
    return typeof detail === "string" ? detail : "error";
  } catch {
    return "error";
  }
}

export type CorrespondentResult =
  | { kind: "ok"; id: number; name: string; created: boolean; revision: number }
  | { kind: "error"; code: string; id?: number };

/** Create the correspondent in Paperless-ngx with the user's own token (or use the one of
 * that name) and set it in a new revision (0.6.0, ADR-0016). */
export async function createCorrespondent(
  documentId: string,
  baseRevision: number,
  name: string,
): Promise<CorrespondentResult> {
  try {
    const { data, error, response } = await api.POST(
      "/api/v1/documents/{document_id}/correspondents",
      {
        params: { path: { document_id: documentId } },
        body: { name, base_revision: baseRevision },
      },
    );
    if (data) {
      return {
        kind: "ok",
        id: data.correspondent,
        name: data.correspondent_name,
        created: data.correspondent_created,
        revision: data.revision.number,
      };
    }
    const body = error as { detail?: unknown; correspondent?: unknown } | undefined;
    const code =
      response.status === 404
        ? "not_found"
        : typeof body?.detail === "string"
          ? body.detail
          : "error";
    return {
      kind: "error",
      code,
      ...(typeof body?.correspondent === "number" && { id: body.correspondent }),
    };
  } catch {
    return { kind: "error", code: "error" };
  }
}
