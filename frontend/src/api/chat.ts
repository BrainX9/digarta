import { useQuery } from "@tanstack/react-query";

import { api } from "./client";
import { CSRF_HEADER, readCsrfToken } from "./csrf";
import type { components } from "./schema";

export type ChatMessageInfo = components["schemas"]["ChatMessageInfo"];

export const chatQueryKey = (documentId: string) => ["documents", documentId, "chat"] as const;

/** The chat history of a document; only its owner sees it (#35). */
export function useChat(documentId: string) {
  return useQuery({
    queryKey: chatQueryKey(documentId),
    queryFn: async (): Promise<ChatMessageInfo[]> => {
      const { data, response } = await api.GET("/api/v1/documents/{document_id}/chat", {
        params: { path: { document_id: documentId } },
      });
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

export type ChatEvent =
  | { kind: "message"; message: ChatMessageInfo }
  | { kind: "delta"; text: string }
  | { kind: "done"; message: ChatMessageInfo }
  | { kind: "error"; code: string };

export type ChatResult =
  { kind: "ok" } | { kind: "conflict"; reason: string } | { kind: "throttled" } | { kind: "error" };

/** Splits server-sent events; returns the complete ones and the unfinished rest. */
export function parseEvents(buffer: string): { events: ChatEvent[]; rest: string } {
  const blocks = buffer.split("\n\n");
  const rest = blocks.pop() ?? "";
  const events: ChatEvent[] = [];
  for (const block of blocks) {
    let name = "";
    let data = "";
    for (const line of block.split("\n")) {
      if (line.startsWith("event: ")) name = line.slice(7);
      else if (line.startsWith("data: ")) data += line.slice(6);
    }
    if (!data) continue;
    const payload = JSON.parse(data) as Record<string, unknown>;
    if (name === "delta")
      events.push({ kind: "delta", text: typeof payload.text === "string" ? payload.text : "" });
    else if (name === "error")
      events.push({ kind: "error", code: typeof payload.code === "string" ? payload.code : "" });
    else if (name === "message" || name === "done")
      events.push({ kind: name, message: payload as unknown as ChatMessageInfo });
  }
  return { events, rest };
}

/** Sends a chat message and reports the streamed answer piece by piece (#35). */
export async function sendChatMessage(
  documentId: string,
  body: { model_id: string; message: string; instance_id?: string },
  onEvent: (event: ChatEvent) => void,
): Promise<ChatResult> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "text/event-stream",
  };
  const token = readCsrfToken();
  if (token) headers[CSRF_HEADER] = token;
  try {
    const response = await globalThis.fetch(
      new Request(
        `${window.location.origin}/api/v1/documents/${encodeURIComponent(documentId)}/chat`,
        { method: "POST", credentials: "same-origin", headers, body: JSON.stringify(body) },
      ),
    );
    if (response.status === 429) return { kind: "throttled" };
    if (response.status === 409) {
      const problem = (await response.json()) as { detail?: unknown };
      return { kind: "conflict", reason: String(problem.detail) };
    }
    if (!response.ok || !response.body) return { kind: "error" };
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      const parsed = parseEvents(buffer + value);
      buffer = parsed.rest;
      parsed.events.forEach(onEvent);
    }
    parseEvents(buffer + "\n\n").events.forEach(onEvent);
    return { kind: "ok" };
  } catch {
    return { kind: "error" };
  }
}

export type ApplyResult =
  { kind: "ok"; revision: number } | { kind: "conflict"; reason: string } | { kind: "error" };

/** Turns a chat proposal into a revision (source chat); never an approval. */
export async function applyChatProposal(
  documentId: string,
  messageId: string,
): Promise<ApplyResult> {
  try {
    const { data, error, response } = await api.POST(
      "/api/v1/documents/{document_id}/chat/{message_id}/apply",
      { params: { path: { document_id: documentId, message_id: messageId } } },
    );
    if (data) return { kind: "ok", revision: data.revision.number };
    const detail = (error as { detail?: unknown } | undefined)?.detail;
    if (response.status === 409 && typeof detail === "string")
      return { kind: "conflict", reason: detail };
    return { kind: "error" };
  } catch {
    return { kind: "error" };
  }
}

/** Declines an answer's proposal (0.8.0); true when DIGARTA stored it. */
export async function rejectChatProposal(documentId: string, messageId: string): Promise<boolean> {
  try {
    const { response } = await api.POST(
      "/api/v1/documents/{document_id}/chat/{message_id}/reject",
      { params: { path: { document_id: documentId, message_id: messageId } } },
    );
    return response.ok;
  } catch {
    return false;
  }
}
