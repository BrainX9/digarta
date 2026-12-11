import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { parseEvents, type ChatMessageInfo } from "@/api/chat";
import type { DocumentInfo, PaperlessMetadataView, RevisionInfo } from "@/api/client";
import { CSRF_HEADER } from "@/api/csrf";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

vi.mock("@/lib/pdf", () => ({ loadPdf: vi.fn(() => new Promise(() => undefined)) }));

const ID = "0190a000-0000-7000-8000-000000000042";
const INSTANCE = "0190a000-0000-7000-8000-0000000000c1";
const DOC_URL = `/api/v1/documents/${ID}`;
const MODELS = [
  { id: "m-local", display_name: "Qwen klein", provider_name: "Heim", external: false },
  { id: "m-cloud", display_name: "GPT", provider_name: "Cloud", external: true },
];
const METADATA: PaperlessMetadataView = {
  status: { refreshed_at: "2026-12-02T09:00:00Z", error: null, refreshing: false, counts: {} },
  correspondents: [{ id: 1, name: "Musterbank" }],
  document_types: [{ id: 2, name: "Rechnung" }],
  tags: [{ id: 3, name: "Steuer", color: null, is_inbox_tag: false, parent: null }],
  custom_fields: [
    { id: 5, name: "Status", data_type: "select", select_options: [{ id: "o1", label: "Offen" }] },
    { id: 6, name: "Betrag", data_type: "monetary", select_options: [] },
  ],
} as unknown as PaperlessMetadataView;

function doc(overrides: Partial<DocumentInfo> = {}): DocumentInfo {
  return {
    id: ID,
    filename: "Rechnung.pdf",
    kind: "pdf",
    state: "REVIEW_REQUIRED",
    size_bytes: 2048,
    sha256: "a".repeat(64),
    source: "web",
    created_at: "2026-12-02T09:00:00Z",
    updated_at: "2026-12-02T09:00:00Z",
    attempt: 0,
    retryable: false,
    revision: 1,
    purged: false,
    privacy_class: 1,
    ...overrides,
  };
}

const REVISION: RevisionInfo = {
  number: 1,
  instance_id: INSTANCE,
  source: "ai",
  created_at: "2026-12-02T10:00:00Z",
  report: [],
  provenance: {},
  content: {
    instance_id: INSTANCE,
    title: "Rechnung",
    created: null,
    correspondent: null,
    document_type: null,
    tags: [],
    archive_serial_number: null,
    custom_fields: [],
  },
};

function message(overrides: Partial<ChatMessageInfo>): ChatMessageInfo {
  return {
    id: "c1",
    role: "assistant",
    content: "",
    created_at: "2026-12-03T10:00:00Z",
    report: [],
    ...overrides,
  };
}

const OVERVIEW = {
  encryption_available: true,
  instances: [
    {
      id: INSTANCE,
      name: "Heim",
      base_url: "http://paperless:8000",
      connection: {
        paperless_username: "alice",
        paperless_version: "3.5.1",
        checked_at: "2026-12-02T09:00:00Z",
        last_error: null,
        updated_at: "2026-12-02T09:00:00Z",
        metadata: {
          refreshed_at: "2026-12-02T09:00:00Z",
          error: null,
          refreshing: false,
          counts: { correspondents: 1, document_types: 1, tags: 1, custom_fields: 2 },
        },
      },
    },
  ],
};

type Handlers = Parameters<typeof mockApi>[0];

function api(state: { doc: DocumentInfo; chat: ChatMessageInfo[] }, extra: Handlers = {}) {
  return mockApi({
    "GET /api/v1/auth/me": () => json(ALICE),
    "GET /api/v1/meta": () => json(META),
    [`GET ${DOC_URL}`]: () => json(state.doc),
    [`GET ${DOC_URL}/texts`]: () => json([]),
    [`GET ${DOC_URL}/revisions`]: () => json([REVISION]),
    [`GET ${DOC_URL}/chat`]: () => json(state.chat),
    "GET /api/v1/paperless/instances": () => json(OVERVIEW),
    [`GET /api/v1/paperless/instances/${INSTANCE}/metadata`]: () => json(METADATA),
    "GET /api/v1/ai/models": () => json(MODELS),
    ...extra,
  });
}

/** A streamed answer, split into chunks that cut through events and characters. */
function stream(text: string, size = 9): Response {
  const bytes = new TextEncoder().encode(text);
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (let i = 0; i < bytes.length; i += size) controller.enqueue(bytes.slice(i, i + size));
      controller.close();
    },
  });
  return new Response(body, { headers: { "Content-Type": "text/event-stream" } });
}

function sse(name: string, data: unknown): string {
  return `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;
}

const USER = message({ id: "u1", role: "user", content: "Korrespondent ist die Musterbank" });
const ANSWER = message({
  id: "a1",
  content: "Erledigt – Korrespondent gesetzt.",
  base_revision: 1,
  proposal: {
    title: "Rechnung Musterbank",
    correspondent: 1,
    tags: [3],
    custom_fields: { "5": "o1", "6": "EUR12.50" },
  },
  report: [{ field: "tags[1]", code: "unknown_tag" }],
  ai_external: false,
});

beforeEach(() => {
  document.cookie = "digarta_csrf=csrf-123; path=/";
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("chat", () => {
  it("streams the answer, shows the proposal and applies it", async () => {
    const state = { doc: doc(), chat: [] as ChatMessageInfo[] };
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const requests = api(state, {
      [`POST ${DOC_URL}/chat`]: async () => {
        await gate;
        state.chat = [USER, ANSWER];
        return stream(
          sse("message", USER) +
            sse("delta", { text: "Erledigt – " }) +
            sse("delta", { text: "Korrespondent gesetzt." }) +
            sse("done", ANSWER),
        );
      },
      [`POST ${DOC_URL}/chat/a1/apply`]: () => {
        state.chat = [USER, { ...ANSWER, applied_revision: 2 }];
        return json({ document: doc({ revision: 2 }), revision: REVISION, created: true }, 201);
      },
    });
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    const panel = await screen.findByRole("region", { name: "Refine in a chat" });
    await user.type(
      within(panel).getByLabelText("Your message"),
      "Korrespondent ist die Musterbank",
    );
    await user.click(within(panel).getByRole("button", { name: "Send" }));
    expect(
      await within(panel).findByRole("button", { name: "The AI is answering…" }),
    ).toBeDisabled();
    const history = within(panel).getByRole("list", { name: "Chat history" });
    expect(within(history).getByText("Korrespondent ist die Musterbank")).toBeInTheDocument();
    release();
    const card = await within(panel).findByRole("region", { name: "Proposed changes" });
    expect(within(card).getByText("open")).toBeInTheDocument(); // status badge (0.8.0)
    // One row per field: field | before | new.
    const row = (field: string) => within(card).getByRole("row", { name: new RegExp(`^${field}`) });
    expect(row("Correspondent")).toHaveTextContent(/Musterbank$/);
    expect(row("Title")).toHaveTextContent(/Rechnung Musterbank$/);
    expect(row("Tags")).toHaveTextContent(/Steuer$/);
    expect(row("Status")).toHaveTextContent(/Offen$/);
    expect(row("Betrag")).toHaveTextContent(/EUR12\.50$/);
    expect(within(card).getByRole("button", { name: "Reject" })).toBeEnabled();
    expect(within(panel).getByText(/Left out because not valid: tags\[1\]/)).toBeInTheDocument();
    const post = requests.find((r) => r.url.endsWith("/chat") && r.method === "POST");
    expect(post?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    expect(await post?.json()).toEqual({
      model_id: "m-local",
      message: "Korrespondent ist die Musterbank",
      instance_id: INSTANCE,
    });
    expect(within(panel).getByLabelText("Your message")).toHaveValue("");

    await user.click(within(panel).getByRole("button", { name: "Apply" }));
    expect(await within(panel).findByText("applied (revision 2)")).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: "Apply" })).not.toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: "Reject" })).not.toBeInTheDocument();
  });

  it("shows the live text while it streams", async () => {
    const state = { doc: doc(), chat: [] as ChatMessageInfo[] };
    let push: (text: string) => void = () => undefined;
    let close: () => void = () => undefined;
    api(state, {
      [`POST ${DOC_URL}/chat`]: () => {
        const encoder = new TextEncoder();
        const body = new ReadableStream<Uint8Array>({
          start(controller) {
            push = (text) => {
              controller.enqueue(encoder.encode(text));
            };
            close = () => {
              controller.close();
            };
          },
        });
        return new Response(body, { headers: { "Content-Type": "text/event-stream" } });
      },
    });
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    const panel = await screen.findByRole("region", { name: "Refine in a chat" });
    await user.type(within(panel).getByLabelText("Your message"), "Hallo");
    await user.click(within(panel).getByRole("button", { name: "Send" }));
    push(sse("message", message({ id: "u", role: "user", content: "Hallo" })));
    push(sse("delta", { text: "Guten " }));
    expect(await within(panel).findByText("Guten")).toBeInTheDocument();
    push(sse("delta", { text: "Tag" }));
    expect(await within(panel).findByText("Guten Tag")).toBeInTheDocument();
    state.chat = [
      message({ id: "u", role: "user", content: "Hallo" }),
      message({ id: "a", content: "Guten Tag" }),
    ];
    push(sse("done", message({ id: "a", content: "Guten Tag" })));
    close();
    expect(await within(panel).findByRole("button", { name: "Send" })).toBeInTheDocument();
  });

  it("reports refusals, errors and external answers", async () => {
    const state = {
      doc: doc(),
      chat: [
        message({ id: "u", role: "user", content: "x" }),
        message({ id: "e", error_code: "ai_timeout" }),
        message({ id: "x", content: "Extern", ai_external: true, proposal: { title: "T" } }),
      ],
    };
    let reply: () => Response = () => json({ detail: "chat_busy" }, 409);
    api(state, {
      [`POST ${DOC_URL}/chat`]: () => reply(),
      [`POST ${DOC_URL}/chat/x/apply`]: () => json({ detail: "invalid_metadata", errors: [] }, 409),
    });
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    const panel = await screen.findByRole("region", { name: "Refine in a chat" });
    expect(
      await within(panel).findByText(/did not answer in time|timed out|time/i),
    ).toBeInTheDocument();
    expect(within(panel).getByText(/Answered by an external model/)).toBeInTheDocument();
    await user.click(within(panel).getByRole("button", { name: "Apply" }));
    expect(await within(panel).findByRole("alert")).toHaveTextContent(
      "no longer match Paperless-ngx",
    );

    await user.selectOptions(within(panel).getByLabelText("AI model for the chat"), "m-cloud");
    expect(within(panel).getByText(/document text is sent to this provider/)).toBeInTheDocument();
    await user.type(within(panel).getByLabelText("Your message"), "Hallo");
    await user.click(within(panel).getByRole("button", { name: "Send" }));
    expect(await within(panel).findByRole("alert")).toHaveTextContent("still answering");
    reply = () => json({ detail: "slow down" }, 429);
    await user.click(within(panel).getByRole("button", { name: "Send" }));
    expect(await within(panel).findByRole("alert")).toHaveTextContent("Too many requests");
    reply = () => stream(sse("error", { code: "ai_unavailable", message: null }));
    await user.click(within(panel).getByRole("button", { name: "Send" }));
    expect(await within(panel).findByText(/could not be reached/)).toBeInTheDocument();
    reply = () => json({ detail: "boom" }, 500);
    await user.type(within(panel).getByLabelText("Your message"), "Nochmal");
    await user.click(within(panel).getByRole("button", { name: "Send" }));
    expect(await within(panel).findByText(/Something went wrong/)).toBeInTheDocument();
  });

  it("shows the previous value next to the new one and can reject a proposal (0.8.0)", async () => {
    const proposal = message({
      id: "c9",
      content: "Neuer Titel und Korrespondent",
      instance_id: INSTANCE,
      proposal: { title: "Rechnung Musterbank", correspondent: 1 },
    });
    const state = { doc: doc(), chat: [proposal] };
    const requests = api(state, {
      [`POST ${DOC_URL}/chat/c9/reject`]: () => {
        state.chat = [{ ...proposal, rejected_at: "2026-12-09T10:00:00Z" }];
        return json(state.chat[0]);
      },
    });
    await renderApp(`/documents/${ID}`);
    const card = await screen.findByRole("region", { name: "Proposed changes" });
    const title = within(card).getByRole("row", { name: /^Title/ });
    expect(
      within(title)
        .getAllByRole("cell")
        .map((cell) => cell.textContent),
    ).toEqual(["Rechnung", "Rechnung Musterbank"]);
    const correspondent = within(card).getByRole("row", { name: /^Correspondent/ });
    expect(
      within(correspondent)
        .getAllByRole("cell")
        .map((c) => c.textContent),
    ).toEqual(["– none –", "Musterbank"]);
    const user = userEvent.setup();
    await user.click(within(card).getByRole("button", { name: "Reject" }));
    expect(await within(card).findByText("rejected")).toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: "Apply" })).not.toBeInTheDocument();
    const post = requests.find((r) => r.url.endsWith("/reject"));
    expect(post?.headers.get(CSRF_HEADER)).toBe("csrf-123");
  });

  it("is hidden without models and history, and read-only when not editable", async () => {
    api({ doc: doc(), chat: [] }, { "GET /api/v1/ai/models": () => json([]) });
    await renderApp(`/documents/${ID}`);
    await screen.findByText("Metadata for Paperless-ngx");
    expect(screen.queryByRole("region", { name: "Refine in a chat" })).not.toBeInTheDocument();
  });

  it("parses events split anywhere", () => {
    const text = sse("delta", { text: "a" }) + "event: done\ndata: " + JSON.stringify(ANSWER);
    const first = parseEvents(text);
    expect(first.events).toEqual([{ kind: "delta", text: "a" }]);
    expect(parseEvents(first.rest + "\n\n").events).toEqual([{ kind: "done", message: ANSWER }]);
    expect(parseEvents("event: x\n\n").events).toEqual([]);
    expect(parseEvents('event: delta\ndata: {"text": 1}\n\n').events).toEqual([
      { kind: "delta", text: "" },
    ]);
  });
});
