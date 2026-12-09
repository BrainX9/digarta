import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import type { Automation, AutomationTest } from "@/api/automations";
import type { PaperlessMetadataView, PaperlessOverview } from "@/api/client";
import { CSRF_HEADER } from "@/api/csrf";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

const INSTANCE = "0190a000-0000-7000-8000-0000000000c1";
const KEY = "0190a000-0000-7000-8000-0000000000a1";
const MODEL = "0190a000-0000-7000-8000-0000000000f1";
const RULES = "/api/v1/rules/automations";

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

const METADATA = {
  status: { refreshed_at: "2026-12-02T09:00:00Z", error: null, refreshing: false, counts: {} },
  correspondents: [{ id: 1, name: "ACME" }],
  document_types: [{ id: 2, name: "Rechnung" }],
  tags: [{ id: 4, name: "Scan", color: null, is_inbox_tag: false, parent: null }],
  custom_fields: [],
  task_field: null,
} as unknown as PaperlessMetadataView;

const KEYS = [
  {
    id: KEY,
    name: "Scanner",
    prefix: "dgk_abcd",
    scopes: ["documents:upload"],
    status: "active",
    created_at: "2026-12-01T10:00:00Z",
    expires_at: null,
    last_used_at: null,
    revoked_at: null,
  },
];

const MODELS = [
  {
    id: MODEL,
    display_name: "Lokales Modell",
    provider_name: "Ollama",
    external: false,
    privacy_class: 1,
  },
];

function rule(id: string, position: number, overrides: Partial<Automation> = {}): Automation {
  return {
    id,
    position,
    enabled: true,
    name: `Regel ${String(position)}`,
    conditions: [{ kind: "api_key", id: KEY }],
    actions: {
      privacy_class: 2,
      instance_id: INSTANCE,
      consequences: [{ kind: "add_tags", ids: [4] }],
      suggest: { mode: "ai", model_id: MODEL },
      auto_approve: { enabled: false, document_types: [] },
      auto_export: true,
    },
    valid: true,
    last_run_at: null,
    last_status: null,
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
    version: 1,
    ...overrides,
  };
}

function api(
  rules: () => Automation[],
  allowed: boolean,
  extra: Parameters<typeof mockApi>[0] = {},
) {
  return mockApi({
    "GET /api/v1/auth/me": () => json({ ...ALICE, automation_allowed: allowed }),
    "GET /api/v1/meta": () => json(META),
    "GET /api/v1/paperless/instances": () => json(OVERVIEW),
    [`GET /api/v1/paperless/instances/${INSTANCE}/metadata`]: () => json(METADATA),
    "GET /api/v1/api-keys": () => json(KEYS),
    "GET /api/v1/ai/models": () => json(MODELS),
    "GET /api/v1/documents": () =>
      json({
        items: [
          {
            id: "d1",
            filename: "scan.pdf",
            kind: "pdf",
            state: "READY_FOR_ANALYSIS",
            size_bytes: 1,
            sha256: "a".repeat(64),
            source: "api",
            created_at: "2026-12-02T09:00:00Z",
            updated_at: "2026-12-02T09:00:00Z",
            attempt: 0,
            retryable: false,
            revision: 0,
            purged: false,
            privacy_class: 1,
          },
        ],
        next_before: null,
      }),
    [`GET ${RULES}`]: () => json(rules()),
    ...extra,
  });
}

beforeEach(() => {
  document.cookie = "digarta_csrf=csrf-123; path=/";
});

describe("automations", () => {
  it("lists automations in words and in order", async () => {
    api(
      () => [
        rule("a", 1),
        rule("b", 2, {
          enabled: false,
          conditions: [{ kind: "text_contains", text: "<b>Gehalt</b>" }],
        }),
      ],
      true,
    );
    await renderApp("/rules/automations");
    const items = await screen.findAllByRole("listitem");
    const [first, second] = items as [HTMLElement, HTMLElement];
    expect(within(first).getByText("1. Regel 1")).toBeInTheDocument();
    expect(await within(first).findByText(/API key "Scanner"/)).toBeInTheDocument();
    expect(
      await within(first).findByText(
        /class 2; instance Heim; 1 metadata consequence; AI suggestion with Lokales Modell; transfer automatically/,
      ),
    ).toBeInTheDocument();
    expect(within(second).getByText("Disabled")).toBeInTheDocument();
    expect(within(second).getByText(/text contains "<b>Gehalt<\/b>"/)).toBeInTheDocument(); // text, not markup
    expect(within(first).getByRole("button", { name: 'Move "Regel 1" up' })).toBeDisabled();
  });

  it("creates an automation and explains a missing permission", async () => {
    let created = false;
    const requests = api(() => [], false, {
      [`POST ${RULES}`]: () => {
        if (!created) {
          created = true;
          return json({ detail: "not_allowed", problems: ["lower_class"] }, 403);
        }
        return json(rule("a", 1), 201);
      },
    });
    await renderApp("/rules/automations");
    const user = userEvent.setup();
    expect(
      await screen.findByText(/does not have the "automation" permission/),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "New automation" }));
    // Without the permission the sensitive switches are off.
    expect(screen.getByRole("radio", { name: "with AI" })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: /Approve the revision/ })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: /Transfer to Paperless/ })).toBeDisabled();

    await user.type(screen.getByLabelText("Name"), "Scanner");
    await user.selectOptions(screen.getByLabelText("Add condition…"), "API key");
    await user.selectOptions(screen.getByLabelText("API key"), "Scanner (dgk_abcd…)");
    await user.selectOptions(screen.getByLabelText("Add condition…"), "Text contains");
    await user.type(screen.getByPlaceholderText("Keyword"), "Gehalt");
    await user.selectOptions(screen.getByLabelText("Privacy class"), "Class 3");
    expect(screen.getByRole("note")).toHaveTextContent(/depends on content/);
    await user.selectOptions(screen.getByLabelText("Paperless-ngx instance"), "Heim");
    await user.selectOptions(await screen.findByLabelText("Add consequence…"), "Add tags");
    await user.click(screen.getByLabelText("Scan"));
    await user.click(screen.getByRole("radio", { name: "from learned rules (no AI)" }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(
      await screen.findByText(
        /Your account needs the "automation" permission for: lowering the class/,
      ),
    ).toBeInTheDocument();
    const post = requests.find((r) => r.method === "POST");
    expect(post?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    expect(await post?.json()).toEqual({
      name: "Scanner",
      conditions: [
        { kind: "api_key", id: KEY },
        { kind: "text_contains", text: "Gehalt" },
      ],
      actions: {
        privacy_class: 3,
        instance_id: INSTANCE,
        consequences: [{ kind: "add_tags", ids: [4] }],
        ocr: null,
        suggest: { mode: "rules", model_id: null },
        auto_approve: { enabled: false, document_types: [] },
        auto_export: false,
      },
    });
  });

  it("reorders, disables and deletes", async () => {
    let rules = [rule("a", 1), rule("b", 2)];
    const requests = api(() => rules, true, {
      [`PUT ${RULES}/order`]: async (request: Request) => {
        const body = (await request.json()) as { ids: string[] };
        rules = body.ids.map((id, i) => ({
          ...(rules.find((r) => r.id === id) as Automation),
          position: i + 1,
        }));
        return json(rules);
      },
      [`PUT ${RULES}/b`]: async (request: Request) => {
        const body = (await request.json()) as { enabled: boolean };
        rules = rules.map((r) => (r.id === "b" ? { ...r, enabled: body.enabled, version: 2 } : r));
        return json(rules.find((r) => r.id === "b"));
      },
      [`DELETE ${RULES}/a`]: () => {
        rules = rules.filter((r) => r.id !== "a");
        return new Response(null, { status: 204 });
      },
    });
    await renderApp("/rules/automations");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: 'Move "Regel 2" up' }));
    expect(await screen.findByText("1. Regel 2")).toBeInTheDocument();
    const order = requests.find((r) => r.url.endsWith("/order"));
    expect(await order?.json()).toEqual({ ids: ["b", "a"] });

    const [moved] = screen.getAllByRole("listitem") as [HTMLElement];
    await user.click(within(moved).getByRole("button", { name: "Disable" }));
    expect(await within(moved).findByText("Disabled")).toBeInTheDocument();
    const put = requests.find((r) => r.url.endsWith(`${RULES}/b`));
    expect(await put?.json()).toEqual({ version: 1, enabled: false });

    const other = screen.getAllByRole("listitem")[1] as HTMLElement;
    await user.click(within(other).getByRole("button", { name: "Delete" }));
    await user.click(within(other).getByRole("alertdialog").querySelector("button") as HTMLElement);
    expect(await screen.findByText("1. Regel 2")).toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
  });

  it("tests against a document without changing anything", async () => {
    const report: AutomationTest = {
      matched: ["a"],
      pending: [],
      base_class: 1,
      privacy_class: 2,
      privacy_rules: ["a"],
      instance_id: INSTANCE,
      consequences: [],
      tags: [4],
      suggest: "ai",
      model: "Lokales Modell",
      model_problem: "privacy_class",
      auto_approve: false,
      auto_export: true,
      allowed: true,
      blocked: [{ rule: "a", action: "approve", reason: "not_allowed" }],
      problems: {},
    };
    const requests = api(() => [rule("a", 1)], true, {
      [`POST ${RULES}/test`]: () => json(report),
    });
    await renderApp("/rules/automations");
    const user = userEvent.setup();
    await screen.findByRole("option", { name: "scan.pdf" }); // the documents are loaded
    await user.selectOptions(screen.getByLabelText("Document"), "scan.pdf");
    await user.click(screen.getByRole("button", { name: "Test" }));
    const result = await screen.findByRole("status");
    expect(within(result).getByText("Matches: Regel 1")).toBeInTheDocument();
    expect(within(result).getByText("Privacy class: 2 (default 1)")).toBeInTheDocument();
    expect(within(result).getByText(/the model's class is not sufficient/)).toBeInTheDocument();
    expect(within(result).getByText(/It would be transferred automatically/)).toBeInTheDocument();
    expect(within(result).getByText(/automatic approval lacks the permission/)).toBeInTheDocument();
    expect(await requests.find((r) => r.url.endsWith("/test"))?.json()).toEqual({
      document_id: "d1",
    });
    expect(requests.filter((r) => r.method !== "GET" && !r.url.endsWith("/test"))).toHaveLength(0);
  });
});

describe("admin users", () => {
  it("switches the automation permission", async () => {
    let allowed = false;
    const requests = mockApi({
      "GET /api/v1/auth/me": () => json({ ...ALICE, role: "admin", automation_allowed: false }),
      "GET /api/v1/meta": () => json(META),
      "GET /api/v1/admin/users": () =>
        json([
          {
            id: "u1",
            username: "bob",
            display_name: "Bob Example",
            role: "user",
            is_active: true,
            automation_allowed: allowed,
          },
        ]),
      "PUT /api/v1/admin/users/u1/automation": async (request: Request) => {
        allowed = ((await request.json()) as { allowed: boolean }).allowed;
        return json({
          id: "u1",
          username: "bob",
          display_name: "Bob Example",
          role: "user",
          is_active: true,
          automation_allowed: allowed,
        });
      },
    });
    await renderApp("/admin/users");
    const user = userEvent.setup();
    const box = await screen.findByRole("checkbox", { name: "Allow automation for Bob Example" });
    expect(box).not.toBeChecked();
    await user.click(box);
    expect(
      await screen.findByRole("checkbox", { name: "Allow automation for Bob Example" }),
    ).toBeChecked();
    expect(await requests.find((r) => r.method === "PUT")?.json()).toEqual({ allowed: true });
  });
});
