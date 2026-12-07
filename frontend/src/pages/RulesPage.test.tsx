import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import type { PaperlessMetadataView, PaperlessOverview } from "@/api/client";
import { CSRF_HEADER } from "@/api/csrf";
import type { LearnedRule } from "@/api/rules";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

const INSTANCE = "0190a000-0000-7000-8000-0000000000c1";
const RULES = "/api/v1/rules/learned";

const METADATA = {
  status: { refreshed_at: "2026-12-02T09:00:00Z", error: null, refreshing: false, counts: {} },
  correspondents: [{ id: 1, name: "Musterbank" }],
  document_types: [
    { id: 2, name: "Rechnung" },
    { id: 9, name: "Mahnung" },
  ],
  tags: [{ id: 4, name: "Geschäftlich", color: null, is_inbox_tag: false, parent: null }],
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
          counts: { correspondents: 1, document_types: 2, tags: 1, custom_fields: 0 },
        },
      },
    },
  ],
} as unknown as PaperlessOverview;

function rule(id: string, overrides: Partial<LearnedRule> = {}): LearnedRule {
  return {
    id,
    instance_id: INSTANCE,
    enabled: true,
    privacy_class: 1,
    conditions: [{ kind: "correspondent", id: 1 }],
    consequences: [
      { kind: "set_document_type", id: 2 },
      { kind: "add_tags", ids: [4] },
    ],
    problems: [],
    source_document_id: null,
    applied_count: 3,
    last_applied_at: "2026-12-05T10:00:00Z",
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
    version: 1,
    ...overrides,
  };
}

function api(rules: () => LearnedRule[], extra: Parameters<typeof mockApi>[0] = {}) {
  return mockApi({
    "GET /api/v1/auth/me": () => json(ALICE),
    "GET /api/v1/meta": () => json(META),
    "GET /api/v1/paperless/instances": () => json(OVERVIEW),
    [`GET /api/v1/paperless/instances/${INSTANCE}/metadata`]: () => json(METADATA),
    [`GET ${RULES}`]: () => json(rules()),
    ...extra,
  });
}

beforeEach(() => {
  document.cookie = "digarta_csrf=csrf-123; path=/";
});

describe("learned rules page", () => {
  it("shows rules in words, with status, use and stale reasons", async () => {
    api(() => [
      rule("r1"),
      rule("r2", {
        conditions: [{ kind: "text_contains", text: "<img src=x onerror=alert(1)>" }],
        consequences: [{ kind: "add_tags", ids: [77] }],
        problems: ["unknown_tag:77"],
        applied_count: 0,
        last_applied_at: null,
      }),
    ]);
    await renderApp("/rules");
    const items = await screen.findAllByRole("listitem");
    const [first, stale] = items as [HTMLElement, HTMLElement];
    expect(await within(first).findByText(/correspondent is Musterbank/)).toBeInTheDocument();
    expect(
      within(first).getByText(/document type Rechnung; tags Geschäftlich/),
    ).toBeInTheDocument();
    expect(within(first).getByText("Active")).toBeInTheDocument();
    expect(within(first).getByText(/applied 3 times/)).toBeInTheDocument();
    expect(within(stale).getByText("Stale")).toBeInTheDocument();
    expect(within(stale).getByText("Tag #77 no longer exists.")).toBeInTheDocument();
    // A keyword is shown as text, never as markup.
    expect(
      within(stale).getByText(/text contains "<img src=x onerror=alert\(1\)>"/),
    ).toBeInTheDocument();
    expect(document.querySelector("img")).toBeNull();
  });

  it("filters by status and search", async () => {
    api(() => [
      rule("r1"),
      rule("r2", { enabled: false, conditions: [{ kind: "sender", value: "@example.org" }] }),
    ]);
    await renderApp("/rules");
    const user = userEvent.setup();
    expect(await screen.findAllByRole("listitem")).toHaveLength(2);
    await user.selectOptions(screen.getByLabelText("Status"), "Disabled");
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
    expect(screen.getByText(/e-mail sender is @example.org/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Status"), "All");
    await user.type(screen.getByLabelText("Search"), "musterbank");
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
  });

  it("disables, lowers the class only after a confirmation and deletes", async () => {
    let rules = [rule("r1")];
    const requests = api(() => rules, {
      [`PUT ${RULES}/r1`]: async (request: Request) => {
        const body = (await request.json()) as Partial<LearnedRule>;
        const current = rules[0] as LearnedRule;
        rules = [
          {
            ...current,
            ...("enabled" in body ? { enabled: body.enabled } : {}),
            ...(body.privacy_class ? { privacy_class: body.privacy_class } : {}),
            version: current.version + 1,
          },
        ];
        return json(rules[0]);
      },
      [`DELETE ${RULES}/r1`]: () => {
        rules = [];
        return new Response(null, { status: 204 });
      },
    });
    await renderApp("/rules");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Disable" }));
    expect(await screen.findByRole("button", { name: "Enable" })).toBeInTheDocument();
    expect(within(screen.getByRole("listitem")).getByText("Disabled")).toBeInTheDocument();
    const put = requests.find((r) => r.method === "PUT");
    expect(put?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    expect(await put?.json()).toEqual({ version: 1, enabled: false, confirm_lower: false });

    await user.selectOptions(screen.getByRole("combobox", { name: "Privacy class" }), "3");
    const dialog = screen.getByRole("alertdialog", { name: "Lower the rule's protection" });
    expect(requests.filter((r) => r.method === "PUT")).toHaveLength(1); // not sent yet
    await user.click(within(dialog).getByRole("button", { name: "Yes, lower the protection" }));
    const lowered = requests.filter((r) => r.method === "PUT")[1];
    expect(await lowered?.json()).toEqual({ version: 2, privacy_class: 3, confirm_lower: true });

    await user.click(await screen.findByRole("button", { name: "Delete" }));
    await user.click(
      within(screen.getByRole("alertdialog", { name: "Delete this rule for good?" })).getByRole(
        "button",
        { name: "Delete" },
      ),
    );
    expect(await screen.findByText(/No rules yet/)).toBeInTheDocument();
  });

  it("edits a rule and reports a duplicate", async () => {
    const requests = api(() => [rule("r1")], {
      [`PUT ${RULES}/r1`]: () => json({ detail: "rule_exists", rule_id: "r9", problems: [] }, 409),
    });
    await renderApp("/rules");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Edit" }));
    await user.selectOptions(await screen.findByLabelText("Set document type"), "Mahnung");
    await user.selectOptions(screen.getByLabelText("Add condition…"), "Text contains");
    await user.type(screen.getByPlaceholderText("Keyword"), "Mahnstufe");
    await user.click(screen.getByRole("button", { name: "Save" }));
    const put = requests.find((r) => r.method === "PUT");
    expect(await put?.json()).toEqual({
      version: 1,
      conditions: [
        { kind: "correspondent", id: 1 },
        { kind: "text_contains", text: "Mahnstufe" },
      ],
      consequences: [
        { kind: "set_document_type", id: 9 },
        { kind: "add_tags", ids: [4] },
      ],
      privacy_class: 1,
      confirm_lower: false,
    });
    expect(
      await screen.findByText("A rule with exactly these conditions already exists."),
    ).toBeInTheDocument();
  });
});
