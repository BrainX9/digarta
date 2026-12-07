import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type {
  DocumentInfo,
  PaperlessMetadataView,
  PaperlessOverview,
  RevisionInfo,
} from "@/api/client";
import { CSRF_HEADER } from "@/api/csrf";
import type { RuleCandidate } from "@/api/rules";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

vi.mock("@/lib/pdf", () => ({ loadPdf: vi.fn(() => new Promise(() => undefined)) }));

const ID = "0190a000-0000-7000-8000-000000000042";
const INSTANCE = "0190a000-0000-7000-8000-0000000000c1";
const DOC_URL = `/api/v1/documents/${ID}`;

const METADATA = {
  status: { refreshed_at: "2026-12-02T09:00:00Z", error: null, refreshing: false, counts: {} },
  correspondents: [{ id: 1, name: "ACME" }],
  document_types: [{ id: 2, name: "Rechnung" }],
  tags: [
    { id: 3, name: "Posteingang", color: null, is_inbox_tag: true, parent: null },
    { id: 4, name: "Steuer", color: null, is_inbox_tag: false, parent: null },
  ],
  custom_fields: [],
  task_field: null,
} as unknown as PaperlessMetadataView;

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
          counts: {},
        },
      },
    },
  ],
} as unknown as PaperlessOverview;

function doc(revision: number): DocumentInfo {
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
    revision,
    purged: false,
    privacy_class: 1,
  };
}

function revision(number: number, overrides: Partial<RevisionInfo> = {}): RevisionInfo {
  return {
    number,
    instance_id: INSTANCE,
    source: "manual",
    created_at: "2026-12-02T10:00:00Z",
    report: [],
    provenance: {},
    content: {
      instance_id: INSTANCE,
      title: "Rechnung",
      created: null,
      correspondent: 1,
      document_type: 2,
      tags: [3, 4],
      archive_serial_number: null,
      custom_fields: [],
    },
    ...overrides,
  };
}

const CANDIDATE: RuleCandidate = {
  instance_id: INSTANCE,
  document_id: ID,
  conditions: [{ kind: "correspondent", id: 1 }],
  consequences: [
    { kind: "set_document_type", id: 2 },
    { kind: "add_tags", ids: [4] },
  ],
  privacy_class: 1,
};

function api(revisions: RevisionInfo[], extra: Parameters<typeof mockApi>[0] = {}) {
  return mockApi({
    "GET /api/v1/auth/me": () => json(ALICE),
    "GET /api/v1/meta": () => json(META),
    [`GET ${DOC_URL}`]: () => json(doc(revisions[0]?.number ?? 0)),
    [`GET ${DOC_URL}/texts`]: () => json([]),
    [`GET ${DOC_URL}/revisions`]: () => json(revisions),
    "GET /api/v1/paperless/instances": () => json(OVERVIEW),
    [`GET /api/v1/paperless/instances/${INSTANCE}/metadata`]: () => json(METADATA),
    "GET /api/v1/ai/models": () => json([]),
    "GET /api/v1/chat/models": () => json([]),
    [`GET ${DOC_URL}/chat`]: () => json([]),
    ...extra,
  });
}

beforeEach(() => {
  document.cookie = "digarta_csrf=csrf-123; path=/";
});

describe("remember as rule", () => {
  it("offers the correction as a rule and stores it only after confirmation", async () => {
    const requests = api([revision(2), revision(1, { source: "ai" })], {
      [`GET ${DOC_URL}/rule-candidate`]: () => json(CANDIDATE),
      "POST /api/v1/rules/learned": () => json({}, 201),
      "GET /api/v1/rules/learned": () => json([]),
    });
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    const prompt = (await screen.findByText("Remember as rule?", {}, { timeout: 5000 }))
      .parentElement as HTMLElement;
    expect(await within(prompt).findByText(/correspondent is ACME/)).toBeInTheDocument();
    expect(within(prompt).getByText(/document type Rechnung; tags Steuer/)).toBeInTheDocument();
    expect(requests.some((r) => r.method === "POST")).toBe(false);

    await user.click(within(prompt).getByRole("button", { name: "Review and save" }));
    await user.click(await within(prompt).findByRole("button", { name: "Save rule" }));
    expect(await screen.findByText("Rule saved.")).toBeInTheDocument();
    const post = requests.find((r) => r.method === "POST");
    expect(post?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    expect(await post?.json()).toEqual({
      instance_id: INSTANCE,
      document_id: ID,
      privacy_class: 1,
      conditions: CANDIDATE.conditions,
      consequences: CANDIDATE.consequences,
    });
  });

  it("can be declined and reports an existing rule", async () => {
    api([revision(2), revision(1)], {
      [`GET ${DOC_URL}/rule-candidate`]: () => json(CANDIDATE),
      "POST /api/v1/rules/learned": () =>
        json({ detail: "rule_exists", rule_id: "r1", problems: [] }, 409),
    });
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    await user.click(
      await screen.findByRole("button", { name: "Review and save" }, { timeout: 5000 }),
    );
    await user.click(await screen.findByRole("button", { name: "Save rule" }));
    expect(
      await screen.findByText(/A rule with exactly these conditions already exists./),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "No, thanks" }));
    expect(screen.queryByText("Remember as rule?")).not.toBeInTheDocument();
  });

  it("is not offered for an AI suggestion", async () => {
    const requests = api([revision(1, { source: "ai" })]);
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByLabelText("Title", {}, { timeout: 5000 })).toBeInTheDocument();
    expect(requests.some((r) => r.url.endsWith("/rule-candidate"))).toBe(false);
  });
});

describe("rules in the editor", () => {
  it("shows where values came from and the rule conflicts", async () => {
    api([
      revision(1, {
        source: "rules",
        provenance: {
          title: { source: "filename", rules: [] },
          correspondent: { source: "ai", rules: [] },
          document_type: { source: "rule", rules: ["r1"] },
          "tags.4": { source: "rule", rules: ["r1"] },
        },
        report: [{ field: "document_type", code: "rule_conflict", rules: ["r1", "r2"] }],
      }),
    ]);
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText("File name", {}, { timeout: 5000 })).toBeInTheDocument();
    expect(screen.getByText("AI")).toBeInTheDocument();
    expect(screen.getByText("Rule")).toHaveAttribute("title", "From 1 learned rule");
    expect(screen.getByText("Added by rules: Steuer")).toBeInTheDocument();
    expect(screen.getByText(/From your learned rules, without AI/)).toBeInTheDocument();
    expect(screen.getByText(/Your rules disagree here/)).toBeInTheDocument();
    expect(screen.getByText(/2 equally specific rules with different values/)).toBeInTheDocument();
  });

  it("makes a suggestion from rules and checks rules without changing anything", async () => {
    const requests = api([revision(1)], {
      [`POST ${DOC_URL}/suggestions/rules`]: () =>
        json({ detail: "no_matching_rules", errors: [] }, 409),
      "POST /api/v1/rules/learned/test": () =>
        json({
          matched: ["r1", "r2"],
          stale: { r3: ["unknown_tag:9"] },
          values: { document_type: 2 },
          tags: [4],
          conflicts: { correspondent: ["r1", "r2"] },
        }),
      [`GET ${DOC_URL}/rule-candidate`]: () => json(null),
    });
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    await user.click(
      await screen.findByRole("button", { name: "Suggestion from rules" }, { timeout: 5000 }),
    );
    expect(await screen.findByText("None of your rules fits this document.")).toBeInTheDocument();
    const post = requests.find((r) => r.url.endsWith("/suggestions/rules"));
    expect(await post?.json()).toEqual({ instance_id: INSTANCE });

    await user.click(screen.getByRole("button", { name: "Check rules" }));
    const result = await screen.findByText("2 rules apply.");
    const box = result.parentElement as HTMLElement;
    expect(within(box).getByText("Document type: Rechnung")).toBeInTheDocument();
    expect(within(box).getByText("Tags: Steuer")).toBeInTheDocument();
    expect(within(box).getByText("Disagreement on correspondent")).toBeInTheDocument();
    expect(within(box).getByText("1 stale rule is skipped.")).toBeInTheDocument();
  });
});

describe("rule editor", () => {
  it("builds every kind of condition and consequence", async () => {
    const metadata = {
      ...METADATA,
      custom_fields: [
        {
          id: 5,
          name: "Status",
          data_type: "select",
          select_options: [{ id: "o1", label: "Offen" }],
        },
        { id: 12, name: "Task", data_type: "boolean", select_options: [] },
      ],
      task_field: 12,
    };
    const requests = api([revision(2), revision(1)], {
      [`GET /api/v1/paperless/instances/${INSTANCE}/metadata`]: () => json(metadata),
      [`GET ${DOC_URL}/rule-candidate`]: () =>
        json({ ...CANDIDATE, conditions: [], consequences: [{ kind: "add_tags", ids: [4] }] }),
      "POST /api/v1/rules/learned": () => json({}, 201),
      "GET /api/v1/rules/learned": () => json([]),
    });
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    expect(
      await screen.findByText(/Choose at least one condition/, {}, { timeout: 5000 }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Review and save" }));
    const save = await screen.findByRole("button", { name: "Save rule" });
    expect(save).toBeDisabled(); // no condition yet

    const addCondition = screen.getByLabelText("Add condition…");
    await user.selectOptions(addCondition, "E-mail sender is");
    await user.type(
      screen.getByPlaceholderText("name@example.org or @example.org"),
      "@example.org",
    );
    await user.selectOptions(screen.getByLabelText("Add condition…"), "Document type is");
    await user.selectOptions(screen.getByLabelText("Document type is"), "Rechnung");
    await user.selectOptions(
      screen.getByLabelText("Add condition…"),
      "Title or file name contains",
    );
    await user.type(screen.getByPlaceholderText("Keyword"), "Strom");
    await user.selectOptions(screen.getByLabelText("Add consequence…"), "Set correspondent");
    await user.selectOptions(screen.getByLabelText("Set correspondent"), "ACME");
    await user.selectOptions(screen.getByLabelText("Add consequence…"), "Set field");
    await user.selectOptions(screen.getByLabelText("Set field"), "Status");
    await user.selectOptions(screen.getByLabelText("Status"), "Offen");
    await user.selectOptions(screen.getByLabelText("Add consequence…"), "Mark as task");
    await user.selectOptions(screen.getByLabelText("Privacy class"), "3");
    expect(screen.getByText(/Weaker than the source document/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Privacy class"), "1");
    await user.click(screen.getByRole("button", { name: "Save rule" }));
    expect(await screen.findByText("Rule saved.")).toBeInTheDocument();
    const post = requests.find((r) => r.method === "POST");
    expect(await post?.json()).toEqual({
      instance_id: INSTANCE,
      document_id: ID,
      privacy_class: 1,
      conditions: [
        { kind: "sender", value: "@example.org" },
        { kind: "document_type", id: 2 },
        { kind: "title_contains", text: "Strom" },
      ],
      consequences: [
        { kind: "add_tags", ids: [4] },
        { kind: "set_correspondent", id: 1 },
        { kind: "set_custom_field", field: 5, value: "o1" },
        { kind: "set_task", value: true },
      ],
    });
  });
});
