import { CSRF_HEADER, readCsrfToken } from "./csrf";
import type { UploadedDocument } from "./client";

export const UPLOAD_PATH = "/api/v1/documents/upload";

export type UploadResult =
  | { kind: "ok"; document: UploadedDocument }
  | { kind: "duplicate"; documentId: string }
  | { kind: "tooLarge" }
  | { kind: "unsupported" }
  | { kind: "malformed" }
  | { kind: "throttled"; retryAfterSeconds: number }
  | { kind: "storageFull" }
  | { kind: "unauthorized" }
  | { kind: "error" };

function parse(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function toResult(xhr: XMLHttpRequest): UploadResult {
  const body = parse(xhr.responseText) as Record<string, unknown> | null;
  switch (xhr.status) {
    case 202:
      return body
        ? { kind: "ok", document: body as unknown as UploadedDocument }
        : { kind: "error" };
    case 409:
      return typeof body?.document_id === "string"
        ? { kind: "duplicate", documentId: body.document_id }
        : { kind: "error" };
    case 413:
      return { kind: "tooLarge" };
    case 415:
      return { kind: "unsupported" };
    case 400:
      return { kind: "malformed" };
    case 429: {
      const retryAfter = Number(xhr.getResponseHeader("Retry-After"));
      return { kind: "throttled", retryAfterSeconds: Number.isFinite(retryAfter) ? retryAfter : 0 };
    }
    case 507:
      return { kind: "storageFull" };
    case 401:
    case 403:
      return { kind: "unauthorized" };
    default:
      return { kind: "error" };
  }
}

/**
 * Uploads one file as multipart/form-data. XMLHttpRequest instead of fetch, because fetch
 * reports no upload progress; every other API call goes through the typed openapi-fetch client.
 */
export function uploadFile(
  file: File,
  onProgress: (fraction: number) => void,
): Promise<UploadResult> {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", UPLOAD_PATH);
    const token = readCsrfToken();
    if (token) xhr.setRequestHeader(CSRF_HEADER, token);
    xhr.upload.addEventListener("progress", (event) => {
      if (event.lengthComputable && event.total > 0) onProgress(event.loaded / event.total);
    });
    xhr.addEventListener("load", () => {
      resolve(toResult(xhr));
    });
    xhr.addEventListener("error", () => {
      resolve({ kind: "error" });
    });
    xhr.addEventListener("abort", () => {
      resolve({ kind: "error" });
    });
    const form = new FormData();
    form.append("file", file, file.name);
    xhr.send(form);
  });
}
