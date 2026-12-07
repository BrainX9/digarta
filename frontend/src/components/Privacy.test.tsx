import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ChatMessageInfo } from "@/api/chat";
import type {
  AvailableModel,
  DocumentInfo,
  PaperlessMetadataView,
  RevisionInfo,
} from "@/api/client";
import { preselect } from "@/components/Privacy";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

vi.mock("@/lib/pdf", () => ({ loadPdf: vi.fn(() => new Promise(() => undefined)) }));

const ID = "0190a000-0000-7000-8000-000000000042";
const INSTANCE = "0190a000-0000-7000-8000-0000000000c1";
const DOC_URL = `/api/v1/documents/${ID}`;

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

function model(id: string, privacyClass: 1 | 2 | 3 | null, blocked: string | null): AvailableModel {
  return {
    id,
    display_name: `Modell ${id}`,
    provider_name: "Anbieter",
    external: privacyClass === 3,
    privacy_class: privacyClass,
    blocked_reason: blocked as "privacy_class" | "model_unclassified" | null,
  };
}

const MIXED = [
  model("a", 1, null),
  model("b", 3, "privacy_class"),
  model("c", null, "model_unclassified"),
];

function api(state: { doc: DocumentInfo; models: AvailableModel[] }, extra: Handlers = {}) {
  return mockApi({
    "GET /api/v1/auth/me": () => json(ALICE),
    "GET /api/v1/meta": () => json(META),
    [`GET ${DOC_URL}`]: () => json(state.doc),
    [`GET ${DOC_URL}/texts`]: () => json([]),
    [`GET ${DOC_URL}/revisions`]: () => json([REVISION]),
    [`GET ${DOC_URL}/chat`]: () => json([] as ChatMessageInfo[]),
    "GET /api/v1/paperless/instances": () => json(OVERVIEW),
    [`GET /api/v1/paperless/instances/${INSTANCE}/metadata`]: () => json(METADATA),
    "GET /api/v1/ai/models": () => json(state.models),
    ...extra,
  });
}

beforeEach(() => {
  document.cookie = "digarta_csrf=csrf-123; path=/";
  window.localStorage.clear();
});

describe("privacy classes", () => {
  it("shows the class and lets the owner raise and lower it", async () => {
    const state = { doc: doc({ privacy_class: 2 }), models: MIXED };
    const bodies: unknown[] = [];
    let fail = false;
    const requests = api(state, {
      [`PUT ${DOC_URL}/privacy-class`]: async (request: Request) => {
        const body = (await request.json()) as { privacy_class: 1 | 2 | 3 };
        bodies.push(body);
        if (fail) return json({ detail: "session_required" }, 403);
        state.doc = doc({ privacy_class: body.privacy_class });
        return json(state.doc);
      },
    });
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    expect(
      await screen.findAllByText("Class 2 · medium protection", {}, { timeout: 8000 }),
    ).not.toHaveLength(0);
    const select = screen.getByLabelText("Change privacy class");
    await user.selectOptions(select, "1"); // raising: at once
    expect(bodies.at(-1)).toEqual({ privacy_class: 1, confirm_downgrade: false });
    expect(await screen.findAllByText("Class 1 · high protection")).not.toHaveLength(0);
    await user.selectOptions(screen.getByLabelText("Change privacy class"), "3");
    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveTextContent("from class 1 to class 3");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(bodies).toHaveLength(1);
    await user.selectOptions(screen.getByLabelText("Change privacy class"), "3");
    await user.click(screen.getByRole("button", { name: "Lower protection" }));
    expect(bodies.at(-1)).toEqual({ privacy_class: 3, confirm_downgrade: true });
    fail = true;
    await user.selectOptions(screen.getByLabelText("Change privacy class"), "2");
    expect(await screen.findByText(/needs a signed-in session/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Change privacy class"), "3");
    expect(requests.some((r) => r.url.includes("document_id="))).toBe(true);
  }, 20_000);

  it("greys out blocked models with the reason and preselects only allowed ones", async () => {
    window.localStorage.setItem("digarta.ai.lastModel", "b"); // blocked now: not taken
    api({ doc: doc({ state: "READY_FOR_ANALYSIS", revision: 0 }), models: MIXED });
    await renderApp(`/documents/${ID}`);
    const [picker] = await screen.findAllByLabelText<HTMLSelectElement>(
      "AI model",
      {},
      { timeout: 8000 },
    );
    if (!picker) throw new Error("no picker");
    expect(picker.value).toBe("a");
    const options = within(picker).getAllByRole<HTMLOptionElement>("option");
    expect(options.map((o) => [o.value, o.disabled])).toEqual([
      ["a", false],
      ["b", true],
      ["c", true],
    ]);
    expect(
      within(picker)
        .getAllByRole("group")
        .map((g) => g.getAttribute("label")),
    ).toEqual(["Class 1 · high protection", "Class 3 · low protection", "Not classified"]);
    const [summary] = screen.getAllByText("2 models not allowed for this document");
    if (!summary) throw new Error("no summary");
    await userEvent.setup().click(summary);
    expect(
      screen.getAllByText(
        /this class 3 model does not meet the requirements of a class 1 document/,
      ),
    ).not.toHaveLength(0);
    expect(screen.getAllByText(/not classified by an administrator yet/)).not.toHaveLength(0);
  }, 20_000);

  it("explains when no model is allowed", async () => {
    api({
      doc: doc({ state: "READY_FOR_ANALYSIS", revision: 0 }),
      models: [model("b", 3, "privacy_class")],
    });
    await renderApp(`/documents/${ID}`);
    expect(
      await screen.findAllByText(
        /No AI model is allowed for a document of class 1/,
        {},
        { timeout: 8000 },
      ),
    ).not.toHaveLength(0);
    expect(screen.getByRole("button", { name: "Create suggestion" })).toBeDisabled();
  }, 20_000);

  it("keeps the remembered model when it is allowed", () => {
    window.localStorage.setItem("digarta.ai.lastModel", "d");
    const models = [model("a", 1, null), model("d", 2, null)];
    expect(preselect(models, "")).toBe("d");
    expect(preselect(models, "a")).toBe("a");
    expect(preselect([], "")).toBe("");
  });
});

describe("instance choice", () => {
  it("asks again when the saved instance is gone, never reassigning it", async () => {
    const GONE = "0190a000-0000-7000-8000-0000000000c9";
    api(
      { doc: doc(), models: MIXED },
      {
        [`GET ${DOC_URL}/revisions`]: () =>
          json([
            { ...REVISION, instance_id: GONE, content: { ...REVISION.content, instance_id: GONE } },
          ]),
      },
    );
    await renderApp(`/documents/${ID}`);
    expect(
      await screen.findByText(/no longer available to you/, {}, { timeout: 5000 }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Paperless-ngx instance")).toHaveValue("");
  }, 20_000);

  it("shows the choice with several instances", async () => {
    const second = {
      ...OVERVIEW.instances[0],
      id: "0190a000-0000-7000-8000-0000000000c2",
      name: "Büro",
    };
    api(
      { doc: doc(), models: MIXED },
      {
        "GET /api/v1/paperless/instances": () =>
          json({ ...OVERVIEW, instances: [...OVERVIEW.instances, second] }),
      },
    );
    await renderApp(`/documents/${ID}`);
    expect(
      await screen.findByLabelText("Paperless-ngx instance", {}, { timeout: 5000 }),
    ).toHaveValue(INSTANCE);
  }, 20_000);
});
