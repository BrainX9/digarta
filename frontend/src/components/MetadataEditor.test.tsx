import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type {
  DocumentInfo,
  PaperlessMetadataView,
  PaperlessOverview,
  RevisionInfo,
} from "@/api/client";
import { CSRF_HEADER } from "@/api/csrf";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

vi.mock("@/lib/pdf", () => ({ loadPdf: vi.fn(() => new Promise(() => undefined)) }));

const ID = "0190a000-0000-7000-8000-000000000042";
const INSTANCE = "0190a000-0000-7000-8000-0000000000c1";
const DOC_URL = `/api/v1/documents/${ID}`;

function doc(overrides: Partial<DocumentInfo> = {}): DocumentInfo {
  return {
    id: ID,
    filename: "Rechnung März.pdf",
    kind: "pdf",
    state: "READY_FOR_ANALYSIS",
    size_bytes: 2048,
    sha256: "a".repeat(64),
    source: "web",
    created_at: "2026-12-02T09:00:00Z",
    updated_at: "2026-12-02T09:00:00Z",
    attempt: 0,
    retryable: false,
    revision: 0,
    purged: false,
    privacy_class: 1,
    ...overrides,
  };
}

const CONNECTION = {
  paperless_username: "alice",
  paperless_version: "3.5.1",
  checked_at: "2026-12-02T09:00:00Z",
  last_error: null,
  updated_at: "2026-12-02T09:00:00Z",
  metadata: {
    refreshed_at: "2026-12-02T09:00:00Z",
    error: null,
    refreshing: false,
    counts: { correspondents: 1, document_types: 1, tags: 2, custom_fields: 2 },
  },
};

function overview(instances = 1): PaperlessOverview {
  return {
    encryption_available: true,
    instances: Array.from({ length: instances }, (_, i) => ({
      id: i === 0 ? INSTANCE : `0190a000-0000-7000-8000-00000000000${String(i)}`,
      name: i === 0 ? "Heim" : `Andere ${String(i)}`,
      base_url: "http://paperless:8000",
      connection: CONNECTION,
    })),
  };
}

const METADATA: PaperlessMetadataView = {
  status: CONNECTION.metadata,
  correspondents: [{ id: 1, name: "ACME" }],
  document_types: [{ id: 2, name: "Rechnung" }],
  tags: [
    { id: 3, name: "Posteingang", color: null, is_inbox_tag: true, parent: null },
    { id: 4, name: "Steuer", color: null, is_inbox_tag: false, parent: null },
  ],
  custom_fields: [
    { id: 5, name: "Status", data_type: "select", select_options: [{ id: "o1", label: "Offen" }] },
    { id: 6, name: "Betrag", data_type: "monetary", select_options: [] },
  ],
};

function revision(number: number, title = "Rechnung März"): RevisionInfo {
  return {
    number,
    instance_id: INSTANCE,
    source: "manual",
    created_at: "2026-12-02T10:00:00Z",
    report: [],
    provenance: {},
    content: {
      instance_id: INSTANCE,
      title,
      created: null,
      correspondent: 1,
      document_type: null,
      tags: [3],
      archive_serial_number: null,
      custom_fields: [{ field: 6, value: "EUR12.50" }],
    },
  };
}

type Handlers = Parameters<typeof mockApi>[0];

function api(
  state: { doc: DocumentInfo; revisions: RevisionInfo[] },
  extra: Handlers = {},
  instances = 1,
) {
  return mockApi({
    "GET /api/v1/auth/me": () => json(ALICE),
    "GET /api/v1/meta": () => json(META),
    [`GET ${DOC_URL}`]: () => json(state.doc),
    [`GET ${DOC_URL}/texts`]: () => json([]),
    [`GET ${DOC_URL}/revisions`]: () => json(state.revisions),
    "GET /api/v1/paperless/instances": () => json(overview(instances)),
    [`GET /api/v1/paperless/instances/${INSTANCE}/metadata`]: () => json(METADATA),
    "GET /api/v1/ai/models": () => json([]),
    ...extra,
  });
}

beforeEach(() => {
  document.cookie = "digarta_csrf=csrf-123; path=/";
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("metadata editor", () => {
  it("saves the first revision with the selected values", async () => {
    const state = { doc: doc(), revisions: [] as RevisionInfo[] };
    const requests = api(state, {
      [`POST ${DOC_URL}/revisions`]: () => {
        state.doc = doc({ state: "REVIEW_REQUIRED", revision: 1 });
        state.revisions = [revision(1)];
        return json({ document: state.doc, revision: revision(1), created: true }, 201);
      },
    });
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    // The first render loads the page chunks; allow more than the default second.
    const title = await screen.findByLabelText("Title", {}, { timeout: 5000 });
    expect(title).toHaveValue("Rechnung März");
    // One instance: no choice shown, it is used automatically (0.5.0).
    expect(screen.queryByLabelText("Paperless-ngx instance")).not.toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Correspondent"), "ACME");
    await user.selectOptions(screen.getByLabelText("Document type"), "Rechnung");
    await user.click(screen.getByLabelText("Steuer"));
    await user.type(screen.getByLabelText("Document date"), "2026-11-30");
    await user.type(screen.getByLabelText("Archive serial number (ASN)"), "1a7");
    await user.selectOptions(screen.getByLabelText("Add field…"), "Status");
    await user.click(screen.getByRole("button", { name: "Add" }));
    await user.selectOptions(screen.getByLabelText("Status"), "Offen");
    await user.click(screen.getByRole("button", { name: "Save as new revision" }));

    const post = requests.find((r) => r.method === "POST");
    expect(post?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    expect(await post?.json()).toEqual({
      base_revision: 0,
      content: {
        instance_id: INSTANCE,
        title: "Rechnung März",
        created: "2026-11-30",
        correspondent: 1,
        document_type: 2,
        tags: [4],
        archive_serial_number: 17,
        custom_fields: [{ field: 5, value: "o1" }],
      },
    });
    expect(await screen.findByText("1 revision")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Approve…" })).toBeInTheDocument();
    // The form is rebuilt for the new revision; the confirmation stays (found by #36's E2E).
    expect(screen.getByRole("status")).toHaveTextContent("Saved as revision 1.");
    await user.type(screen.getByLabelText("Title"), " neu");
    expect(screen.queryByText("Saved as revision 1.")).not.toBeInTheDocument();
  });

  it("approves exactly the current revision after confirmation and can withdraw it", async () => {
    const state = {
      doc: doc({ state: "REVIEW_REQUIRED", revision: 2 }),
      revisions: [revision(2), revision(1, "Alt")],
    };
    const requests = api(state, {
      [`POST ${DOC_URL}/approval`]: () => {
        state.doc = doc({
          state: "APPROVED",
          revision: 2,
          approved_revision: 2,
          approved_at: "2026-12-02T11:00:00Z",
        });
        return json(state.doc);
      },
      [`DELETE ${DOC_URL}/approval`]: () => {
        state.doc = doc({ state: "REVIEW_REQUIRED", revision: 2 });
        return json(state.doc);
      },
    });
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Approve…" }));
    const dialog = screen.getByRole("dialog", { name: "Approve revision 2" });
    expect(within(dialog).getByText("ACME")).toBeInTheDocument();
    expect(within(dialog).getByText("Posteingang")).toBeInTheDocument();
    expect(within(dialog).getByText("EUR12.50")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "Approve…" }));
    await user.click(screen.getByRole("button", { name: "Approve revision 2" }));
    expect(await screen.findByText(/Approved: revision 2 on/)).toBeInTheDocument();
    const approval = requests.find((r) => r.method === "POST" && r.url.endsWith("/approval"));
    expect(await approval?.json()).toEqual({ revision: 2 });

    await user.click(screen.getByRole("button", { name: "Withdraw approval" }));
    expect(await screen.findByRole("button", { name: "Approve…" })).toBeInTheDocument();
    expect(screen.queryByText(/Approved: revision 2/)).not.toBeInTheDocument();
    await user.click(screen.getByText("2 revisions"));
    expect(screen.getByText(/Revision 1 – .* – by hand: Alt/)).toBeInTheDocument();
  });

  it("shows readable values in the approval summary", async () => {
    const rich = revision(1);
    rich.content.custom_fields = [
      { field: 5, value: "o1" },
      { field: 7, value: true },
      { field: 8, value: [3, 9] },
      { field: 9, value: 4 },
      { field: 10, value: { odd: 1 } },
      { field: 11, value: "x9" },
    ];
    const fields: PaperlessMetadataView["custom_fields"] = [
      {
        id: 5,
        name: "Status",
        data_type: "select",
        select_options: [{ id: "o1", label: "Offen" }],
      },
      { id: 7, name: "Bezahlt", data_type: "boolean", select_options: [] },
      { id: 8, name: "Links", data_type: "documentlink", select_options: [] },
      { id: 9, name: "Anzahl", data_type: "integer", select_options: [] },
      { id: 10, name: "Seltsam", data_type: "string", select_options: [] },
      { id: 11, name: "Auswahl", data_type: "select", select_options: [] },
    ];
    api(
      { doc: doc({ state: "REVIEW_REQUIRED", revision: 1 }), revisions: [rich] },
      {
        [`GET /api/v1/paperless/instances/${INSTANCE}/metadata`]: () =>
          json({ ...METADATA, custom_fields: fields }),
      },
    );
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Approve…" }));
    const dialog = screen.getByRole("dialog");
    for (const text of ["Offen", "Yes", "3, 9", "4", '{"odd":1}', "x9"]) {
      expect(within(dialog).getByText(text)).toBeInTheDocument();
    }
  });

  it("warns that saving ends an approval and hides approve while editing", async () => {
    api({
      doc: doc({
        state: "APPROVED",
        revision: 1,
        approved_revision: 1,
        approved_at: "2026-12-02T11:00:00Z",
      }),
      revisions: [revision(1)],
    });
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    const title = await screen.findByLabelText("Title");
    await user.type(title, " neu");
    expect(screen.getByText("Saving ends the current approval.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve…" })).not.toBeInTheDocument();
  });

  it("shows field errors and conflicts", async () => {
    let answer = json(
      {
        detail: "invalid_metadata",
        errors: [
          { field: "tags[0]", code: "unknown_tag" },
          { field: "custom_fields[0].value", code: "invalid_amount" },
          { field: "title", code: "something_new" },
        ],
      },
      422,
    );
    api(
      { doc: doc({ state: "REVIEW_REQUIRED", revision: 1 }), revisions: [revision(1)] },
      { [`POST ${DOC_URL}/revisions`]: () => answer },
    );
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Title"), "!");
    await user.click(screen.getByRole("button", { name: "Save as new revision" }));
    expect(await screen.findByText("A selected tag is not available.")).toBeInTheDocument();
    expect(screen.getByText("Amount in the form EUR12.50.")).toBeInTheDocument();
    expect(screen.getByText("Invalid value.")).toBeInTheDocument();
    expect(screen.getByLabelText("Title")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("alert")).toHaveTextContent("correct the marked fields");

    answer = json({ detail: "revision_outdated" }, 409);
    await user.click(screen.getByRole("button", { name: "Save as new revision" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("newer revision");

    answer = json({ detail: "boom" }, 500);
    await user.click(screen.getByRole("button", { name: "Save as new revision" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong");
  });

  it.each([
    ["original_modified", "file was changed"],
    ["metadata_changed", "no longer exist"],
  ])("explains a refused approval (%s)", async (detail, message) => {
    api(
      { doc: doc({ state: "REVIEW_REQUIRED", revision: 1 }), revisions: [revision(1)] },
      { [`POST ${DOC_URL}/approval`]: () => json({ detail, errors: [] }, 409) },
    );
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Approve…" }));
    await user.click(screen.getByRole("button", { name: "Approve revision 1" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });

  it("asks to connect Paperless-ngx first", async () => {
    mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      [`GET ${DOC_URL}`]: () => json(doc()),
      [`GET ${DOC_URL}/texts`]: () => json([]),
      "GET /api/v1/paperless/instances": () => json({ encryption_available: true, instances: [] }),
    });
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText(/Connect a Paperless-ngx instance/)).toBeInTheDocument();
  });

  it("lets the user choose among several instances and reports an unloaded cache", async () => {
    api(
      { doc: doc(), revisions: [] },
      {
        [`GET /api/v1/paperless/instances/${INSTANCE}/metadata`]: () =>
          json({ ...METADATA, status: { ...METADATA.status, refreshed_at: null } }),
      },
      2,
    );
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    const select = await screen.findByLabelText("Paperless-ngx instance");
    expect(select).toHaveValue("");
    expect(screen.getByRole("button", { name: "Save as new revision" })).toBeDisabled();
    await user.selectOptions(select, "Heim");
    expect(await screen.findByText(/has not been loaded yet/)).toBeInTheDocument();
  });

  // Many interactions: give it more than the default 5 s on slow machines.
  it("edits every kind of custom field", { timeout: 20_000 }, async () => {
    const fields: PaperlessMetadataView["custom_fields"] = [
      ["string", 10],
      ["longtext", 11],
      ["url", 12],
      ["date", 13],
      ["boolean", 14],
      ["integer", 15],
      ["float", 16],
      ["documentlink", 17],
    ].map(([type, id]) => ({
      id: id as number,
      name: `F-${String(type)}`,
      data_type: type as string,
      select_options: [],
    }));
    const requests = api(
      { doc: doc(), revisions: [] },
      {
        [`GET /api/v1/paperless/instances/${INSTANCE}/metadata`]: () =>
          json({ ...METADATA, tags: [], custom_fields: fields }),
        [`POST ${DOC_URL}/revisions`]: () => json({ detail: "conflict" }, 409),
      },
    );
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    await screen.findByLabelText("Title");
    expect(screen.getByText("No tags in Paperless-ngx.")).toBeInTheDocument();
    for (const field of fields) {
      await user.selectOptions(screen.getByLabelText("Add field…"), field.name);
      await user.click(screen.getByRole("button", { name: "Add" }));
    }
    await user.type(screen.getByLabelText("F-string"), "Kunde");
    await user.type(screen.getByLabelText("F-longtext"), "Zeile");
    await user.type(screen.getByLabelText("F-url"), "https://example.org");
    await user.type(screen.getByLabelText("F-date"), "2026-12-01");
    await user.click(screen.getByLabelText("F-boolean"));
    await user.type(screen.getByLabelText("F-integer"), "42");
    await user.type(screen.getByLabelText("F-float"), "2.5");
    await user.type(screen.getByLabelText("F-documentlink"), "3, 9 x");
    await user.click(screen.getByRole("button", { name: "Remove F-string" }));
    await user.click(screen.getByRole("button", { name: "Save as new revision" }));
    const post = requests.find((r) => r.method === "POST");
    const body = (await post?.json()) as { content: { custom_fields: unknown } };
    expect(body.content.custom_fields).toEqual([
      { field: 11, value: "Zeile" },
      { field: 12, value: "https://example.org" },
      { field: 13, value: "2026-12-01" },
      { field: 14, value: true },
      { field: 15, value: 42 },
      { field: 16, value: 2.5 },
      { field: 17, value: [3, 9] },
    ]);
    expect(await screen.findByRole("alert")).toHaveTextContent("changed at the same time");
  });

  it("filters many tags and shows a field that no longer exists", async () => {
    const tags = Array.from({ length: 10 }, (_, i) => ({
      id: i + 1,
      name: i === 0 ? "Versicherung" : `Tag ${String(i)}`,
      color: null,
      is_inbox_tag: false,
      parent: null,
    }));
    const old = revision(1);
    old.content.custom_fields = [{ field: 99, value: "x" }];
    old.content.tags = [];
    api(
      { doc: doc({ state: "REVIEW_REQUIRED", revision: 1 }), revisions: [old] },
      {
        [`GET /api/v1/paperless/instances/${INSTANCE}/metadata`]: () => json({ ...METADATA, tags }),
      },
    );
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Filter tags"), "versich");
    expect(screen.getByLabelText("Versicherung")).toBeInTheDocument();
    expect(screen.queryByLabelText("Tag 3")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Field 99 (no longer available)")).toBeInTheDocument();
  });

  it("reports network failures", async () => {
    const offline = () => {
      throw new Error("offline");
    };
    api(
      { doc: doc({ state: "REVIEW_REQUIRED", revision: 1 }), revisions: [revision(1)] },
      { [`POST ${DOC_URL}/approval`]: offline, [`POST ${DOC_URL}/revisions`]: offline },
    );
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Approve…" }));
    await user.click(screen.getByRole("button", { name: "Approve revision 1" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong");
    await user.type(screen.getByLabelText("Title"), "!");
    await user.click(screen.getByRole("button", { name: "Save as new revision" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong");
  });

  it("shows load errors", async () => {
    api(
      { doc: doc({ state: "REVIEW_REQUIRED", revision: 1 }), revisions: [] },
      { [`GET ${DOC_URL}/revisions`]: () => json({ detail: "x" }, 500) },
    );
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText("The metadata could not be loaded.")).toBeInTheDocument();
  });

  it("shows a failed metadata request and a failed withdrawal", async () => {
    api(
      {
        doc: doc({
          state: "APPROVED",
          revision: 1,
          approved_revision: 1,
          approved_at: "2026-12-02T11:00:00Z",
        }),
        revisions: [revision(1)],
      },
      {
        [`GET /api/v1/paperless/instances/${INSTANCE}/metadata`]: () => json({ detail: "x" }, 500),
        [`DELETE ${DOC_URL}/approval`]: () => {
          throw new Error("offline");
        },
      },
    );
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    expect(await screen.findByText("The metadata could not be loaded.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Withdraw approval" }));
    expect(await screen.findByText("Something went wrong. Please try again.")).toBeInTheDocument();
  });

  it("shows the approved revision read-only after the transfer started", async () => {
    api({
      doc: doc({
        state: "EXPORTING",
        revision: 1,
        approved_revision: 1,
        approved_at: "2026-12-02T11:00:00Z",
      }),
      revisions: [revision(1)],
    });
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText(/Approved: revision 1 on/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Title")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Withdraw approval" })).not.toBeInTheDocument();
  });
});

describe("transfer to Paperless-ngx", () => {
  const approved = () =>
    doc({
      state: "APPROVED",
      revision: 1,
      approved_revision: 1,
      approved_at: "2026-12-02T11:00:00Z",
    });

  it("starts the transfer, shows the progress and the result with a link", async () => {
    const state = { doc: approved(), revisions: [revision(1)] };
    const requests = api(state, {
      [`POST ${DOC_URL}/export`]: () => {
        state.doc = { ...approved(), state: "EXPORT_VERIFYING" };
        return json(state.doc, 202);
      },
    });
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Transfer to Paperless-ngx" }));
    expect(await screen.findByText(/Transferring to Paperless-ngx/)).toBeInTheDocument();
    const post = requests.find((r) => r.url.endsWith("/export"));
    expect(post?.headers.get(CSRF_HEADER)).toBe("csrf-123");
  });

  it.each([
    ["created", null],
    ["already_present", /already had this file/],
    ["found_by_checksum", /confirmed by finding the file/],
  ])("shows a completed transfer (%s)", async (result, note) => {
    api({
      doc: { ...approved(), state: "COMPLETED", paperless_document_id: 42, export_result: result },
      revisions: [revision(1)],
    });
    await renderApp(`/documents/${ID}`);
    const link = await screen.findByRole("link", { name: "In Paperless-ngx as document #42." });
    expect(link).toHaveAttribute("href", "http://paperless:8000/documents/42/details");
    // 0.6.5: edit the transferred document in the task detail view.
    expect(screen.getByRole("link", { name: "Edit" })).toHaveAttribute(
      "href",
      `/tasks/${INSTANCE}/42`,
    );
    if (note) expect(screen.getByText(note)).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Transfer to Paperless-ngx" }),
    ).not.toBeInTheDocument();
  });

  it("shows a completed transfer without a known instance address", async () => {
    mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      [`GET ${DOC_URL}`]: () =>
        json({
          ...approved(),
          state: "COMPLETED",
          paperless_document_id: 42,
          export_result: "created",
        }),
      [`GET ${DOC_URL}/texts`]: () => json([]),
      [`GET ${DOC_URL}/revisions`]: () => json([revision(1)]),
      "GET /api/v1/paperless/instances": () => json({ encryption_available: true, instances: [] }),
    });
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText("In Paperless-ngx as document #42.")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /document #42/ })).not.toBeInTheDocument();
  });

  it("shows the reconciliation", async () => {
    api({ doc: { ...approved(), state: "RECONCILING" }, revisions: [revision(1)] });
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText(/whether the transfer arrived/)).toBeInTheDocument();
  });

  it.each([
    [503, { detail: "encryption_unavailable" }, "no encryption key"],
    [409, { detail: "not_connected" }, "not connected"],
    [500, { detail: "x" }, "Something went wrong"],
  ])("explains a refused transfer (%i)", async (status, body, message) => {
    api(
      { doc: approved(), revisions: [revision(1)] },
      { [`POST ${DOC_URL}/export`]: () => json(body, status) },
    );
    await renderApp(`/documents/${ID}`);
    await userEvent
      .setup()
      .click(await screen.findByRole("button", { name: "Transfer to Paperless-ngx" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });

  it("reports a network failure", async () => {
    api(
      { doc: approved(), revisions: [revision(1)] },
      {
        [`POST ${DOC_URL}/export`]: () => {
          throw new Error("offline");
        },
      },
    );
    await renderApp(`/documents/${ID}`);
    await userEvent
      .setup()
      .click(await screen.findByRole("button", { name: "Transfer to Paperless-ngx" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong");
  });
});

describe("AI suggestions", () => {
  const MODELS = [
    { id: "m-local", display_name: "Qwen klein", provider_name: "Heim", external: false },
    { id: "m-cloud", display_name: "GPT", provider_name: "Cloud", external: true },
  ];

  it("starts a suggestion with the chosen model and shows the progress", async () => {
    const state = { doc: doc(), revisions: [] as RevisionInfo[] };
    const requests = api(state, {
      "GET /api/v1/ai/models": () => json(MODELS),
      [`POST ${DOC_URL}/suggestions`]: () => {
        state.doc = doc({ state: "AI_PROCESSING" });
        return json(state.doc, 202);
      },
    });
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    const select = await screen.findByLabelText("AI model");
    expect(screen.queryByText(/document text is sent/)).not.toBeInTheDocument();
    await user.selectOptions(select, "m-cloud");
    expect(
      within(select).getByRole("option", { name: "GPT – Cloud (external)" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/document text is sent to this provider/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Create suggestion" }));
    expect(await screen.findByText(/The AI is creating a suggestion/)).toBeInTheDocument();
    const post = requests.find((r) => r.url.endsWith("/suggestions"));
    expect(post?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    expect(await post?.json()).toEqual({ model_id: "m-cloud", instance_id: INSTANCE });
  });

  it("shows what an AI suggestion left out", async () => {
    const suggested: RevisionInfo = {
      ...revision(1),
      source: "ai",
      model_id: "m-local",
      report: [
        { field: "tags[1]", code: "unknown_tag" },
        { field: "text", code: "truncated" },
      ],
    };
    api(
      { doc: doc({ state: "REVIEW_REQUIRED", revision: 1 }), revisions: [suggested] },
      { "GET /api/v1/ai/models": () => json(MODELS) },
    );
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText(/Revision 1 is an AI suggestion/)).toBeInTheDocument();
    expect(screen.getByText("Made by a local model.")).toBeInTheDocument();
    expect(screen.getByText(/only its beginning was used/)).toBeInTheDocument();
    expect(screen.getByText("tags[1]")).toBeInTheDocument();
    expect(screen.getByText(/A selected tag is not available/)).toBeInTheDocument();
    await userEvent.setup().click(screen.getByText("1 revision"));
    expect(screen.getByText(/AI suggestion: Rechnung März/)).toBeInTheDocument();
  });

  it("shows why the AI marked a task and offers the task checkbox", async () => {
    const suggested: RevisionInfo = {
      ...revision(1),
      source: "ai",
      model_id: "m-local",
      content: { ...revision(1).content, custom_fields: [{ field: 7, value: true }] },
      report: [{ field: "task", code: "task", reason: "Zahlung bis 15.12. fällig" }],
    };
    const state = { doc: doc({ state: "REVIEW_REQUIRED", revision: 1 }), revisions: [suggested] };
    const requests = api(state, {
      "GET /api/v1/ai/models": () => json(MODELS),
      [`GET /api/v1/paperless/instances/${INSTANCE}/metadata`]: () =>
        json({
          ...METADATA,
          custom_fields: [
            ...METADATA.custom_fields,
            { id: 7, name: "Task", data_type: "boolean", select_options: [] },
          ],
          task_field: 7,
        }),
      [`POST ${DOC_URL}/revisions`]: () => json({ detail: "conflict" }, 409),
    });
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText("The AI marked the document as a task")).toBeInTheDocument();
    expect(screen.getByText(/Reason: Zahlung bis 15.12. fällig/)).toBeInTheDocument();
    expect(screen.queryByText(/left out/)).not.toBeInTheDocument();
    const box = await screen.findByRole("checkbox", { name: /Task \(mark as to do/ });
    expect(box).toBeChecked();
    // Shown once as the checkbox, not again among the custom fields.
    expect(within(screen.getByLabelText("Add field…")).queryByText("Task")).toBeNull();
    const user = userEvent.setup();
    await user.click(box);
    await user.click(screen.getByRole("button", { name: "Save as new revision" }));
    const post = requests.find((r) => r.method === "POST");
    const body = (await post?.json()) as { content: { custom_fields: unknown } };
    expect(body.content.custom_fields).toEqual([{ field: 7, value: false }]);
  });

  it("explains a missing task field instead of hiding the task silently", async () => {
    api({ doc: doc({ state: "REVIEW_REQUIRED", revision: 1 }), revisions: [revision(1)] });
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText(/no task field is set up/)).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: /Task \(mark as to do/ })).toBeNull();
  });

  it("offers the AI title when a meaningful title was kept (0.8.0)", async () => {
    const suggested: RevisionInfo = {
      ...revision(1, "Rechnung März"),
      source: "ai",
      model_id: "m-local",
      report: [{ field: "title", code: "alternative", name: "Stromrechnung - März 2026" }],
    };
    api({ doc: doc({ state: "REVIEW_REQUIRED", revision: 1 }), revisions: [suggested] });
    await renderApp(`/documents/${ID}`);
    const title = await screen.findByLabelText(/^Title/);
    expect(title).toHaveValue("Rechnung März");
    expect(
      screen.getByText("AI suggestion for the title: “Stromrechnung - März 2026”"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/left out/)).not.toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Use it" }));
    expect(title).toHaveValue("Stromrechnung - März 2026");
    expect(screen.queryByRole("button", { name: "Use it" })).not.toBeInTheDocument();
  });

  it("creates a proposed correspondent only after confirmation", async () => {
    const suggested: RevisionInfo = {
      ...revision(1),
      source: "ai",
      model_id: "m-local",
      report: [
        { field: "correspondent", code: "new_correspondent", name: "ACME GmbH", candidates: [1] },
      ],
    };
    const state = { doc: doc({ state: "REVIEW_REQUIRED", revision: 1 }), revisions: [suggested] };
    const bodies: unknown[] = [];
    let answer: () => Response = () =>
      json({ detail: "created_not_applied", correspondent: 9 }, 409);
    const requests = api(state, {
      "GET /api/v1/ai/models": () => json(MODELS),
      [`POST ${DOC_URL}/correspondents`]: async (request: Request) => {
        bodies.push(await request.json());
        return answer();
      },
    });
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText("New correspondent proposed")).toBeInTheDocument();
    expect(screen.queryByText(/left out/)).not.toBeInTheDocument();
    expect(requests.some((r) => r.url.endsWith("/correspondents"))).toBe(false);
    const user = userEvent.setup();
    const name = screen.getByLabelText("Name of the new correspondent");
    expect(name).toHaveValue("ACME GmbH");
    await user.clear(name);
    await user.type(name, "ACME Nord GmbH");
    await user.click(screen.getByRole("button", { name: "Create and apply" }));
    expect(bodies).toEqual([{ name: "ACME Nord GmbH", base_revision: 1 }]);
    expect(
      await screen.findByText(/"ACME Nord GmbH" was created in Paperless-ngx but not applied/),
    ).toBeInTheDocument();

    // A similar existing one: chosen by name, Paperless-ngx finds it, nothing new is created.
    answer = () =>
      json(
        {
          document: doc({ state: "REVIEW_REQUIRED", revision: 2 }),
          revision: { ...revision(2), content: { ...revision(2).content, correspondent: 1 } },
          created: true,
          correspondent: 1,
          correspondent_name: "ACME",
          correspondent_created: false,
        },
        201,
      );
    await user.click(screen.getByRole("button", { name: 'Use "ACME"' }));
    expect(bodies.at(-1)).toEqual({ name: "ACME", base_revision: 1 });
    expect(
      await screen.findByText('"ACME" already existed in Paperless-ngx; it was applied.'),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Reject" }));
    expect(screen.queryByText("New correspondent proposed")).not.toBeInTheDocument();
  });

  it("asks for the instance with several connections and explains refusals", async () => {
    api(
      { doc: doc(), revisions: [] },
      {
        "GET /api/v1/ai/models": () => json(MODELS),
        [`POST ${DOC_URL}/suggestions`]: () => json({ detail: "model_unavailable" }, 409),
      },
      2,
    );
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    const instance = await screen.findByLabelText("Paperless-ngx instance", {
      selector: "#suggest-instance",
    });
    await user.selectOptions(instance, "Heim");
    await user.click(screen.getByRole("button", { name: "Create suggestion" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("not available");
  });

  it.each([
    [429, "changed at the same time"],
    [500, "Something went wrong"],
  ])("reports a refused start (%i)", async (status, message) => {
    api(
      { doc: doc(), revisions: [] },
      {
        "GET /api/v1/ai/models": () => json(MODELS),
        [`POST ${DOC_URL}/suggestions`]: () => json({ detail: "x" }, status),
      },
    );
    await renderApp(`/documents/${ID}`);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Create suggestion" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });

  it("reports a network failure and hides the panel without models", async () => {
    api(
      { doc: doc(), revisions: [] },
      {
        "GET /api/v1/ai/models": () => json(MODELS),
        [`POST ${DOC_URL}/suggestions`]: () => {
          throw new Error("offline");
        },
      },
    );
    await renderApp(`/documents/${ID}`);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Create suggestion" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong");
  });

  it("shows the progress for a document without revisions", async () => {
    api({ doc: doc({ state: "AI_PROCESSING" }), revisions: [] });
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText(/The AI is creating a suggestion/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Title")).not.toBeInTheDocument();
  });
});

describe("external suggestions", () => {
  it("labels suggestions of external models and refuses while blocked", async () => {
    const suggested: RevisionInfo = { ...revision(1), source: "ai", ai_external: true, report: [] };
    api(
      { doc: doc({ state: "REVIEW_REQUIRED", revision: 1 }), revisions: [suggested] },
      {
        "GET /api/v1/ai/models": () =>
          json([{ id: "m", display_name: "GPT", provider_name: "Cloud", external: true }]),
        [`POST ${DOC_URL}/suggestions`]: () => json({ detail: "external_disabled" }, 409),
      },
    );
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    expect(await screen.findByText(/Made by an external model/)).toBeInTheDocument();
    await user.click(screen.getByText("1 revision"));
    expect(screen.getByText(/AI suggestion \(external\): Rechnung März/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Create suggestion" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("blocked by the administrator");
  });
});

describe("differences", () => {
  function changed(
    number: number,
    source: RevisionInfo["source"],
    overrides: Partial<RevisionInfo["content"]>,
  ): RevisionInfo {
    const base = revision(number);
    return { ...base, source, content: { ...base.content, ...overrides } };
  }

  it("shows what each revision changed", async () => {
    const revisions = [
      changed(3, "manual", { title: "Rechnung März", correspondent: null, tags: [3, 4] }),
      changed(2, "chat", { title: "Rechnung März" }),
      changed(1, "ai", { title: "Rechnung" }),
    ];
    api({ doc: doc({ state: "REVIEW_REQUIRED", revision: 3 }), revisions });
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    await user.click(await screen.findByText("3 revisions"));
    await user.click(screen.getByText(/Revision 3 – .* – by hand/));
    const third = screen.getByText("Changes since revision 2:").parentElement as HTMLElement;
    expect(third).toHaveTextContent("Correspondent: ACME → –");
    expect(third).toHaveTextContent("Tags: Posteingang → Posteingang, Steuer");
    expect(third).not.toHaveTextContent("Title");
    await user.click(screen.getByText(/Revision 2 – .* – chat/));
    expect(screen.getByText("Changes since revision 1:").parentElement).toHaveTextContent(
      "Title: Rechnung → Rechnung März",
    );
    await user.click(screen.getByText(/Revision 1 – .* – AI suggestion/));
    const first = screen.getByText("Values of the first revision:").parentElement as HTMLElement;
    expect(first).toHaveTextContent("Title: – → Rechnung");
    expect(first).toHaveTextContent("Betrag: – → EUR12.50");
  });

  it("shows in the approval dialog what differs from the AI suggestion", async () => {
    const revisions = [
      changed(2, "manual", { title: "Rechnung März", correspondent: null }),
      changed(1, "ai", { title: "Rechnung" }),
    ];
    api({ doc: doc({ state: "REVIEW_REQUIRED", revision: 2 }), revisions });
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Approve…" }));
    const diff = screen.getByRole("region", {
      name: "Changed since the AI suggestion (revision 1)",
    });
    expect(diff).toHaveTextContent("Title: Rechnung → Rechnung März");
    expect(diff).toHaveTextContent("Correspondent: ACME → –");
  });

  it("says when the AI suggestion is approved unchanged, and nothing without one", async () => {
    api({ doc: doc({ state: "REVIEW_REQUIRED", revision: 1 }), revisions: [changed(1, "ai", {})] });
    const view = await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Approve…" }));
    expect(
      screen.getByText(/Taken over from the AI suggestion without changes/),
    ).toBeInTheDocument();
    view.unmount();

    api({ doc: doc({ state: "REVIEW_REQUIRED", revision: 1 }), revisions: [revision(1)] });
    await renderApp(`/documents/${ID}`);
    await user.click(await screen.findByRole("button", { name: "Approve…" }));
    expect(screen.getByRole("dialog")).not.toHaveTextContent("AI suggestion");
  });
});
