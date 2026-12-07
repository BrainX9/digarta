import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { DocumentInfo } from "@/api/client";
import { CSRF_HEADER } from "@/api/csrf";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

vi.mock("@/lib/pdf", () => ({ loadPdf: vi.fn(() => new Promise(() => undefined)) }));

const ID = "0190a000-0000-7000-8000-000000000042";
const INSTANCE = "0190a000-0000-7000-8000-0000000000c1";

const DOC: DocumentInfo = {
  id: ID,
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
};

beforeEach(() => {
  document.cookie = "digarta_csrf=csrf-123; path=/";
});

describe("automation log", () => {
  it("shows what the automation did, with reasons", async () => {
    mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      [`GET /api/v1/documents/${ID}`]: () => json(DOC),
      [`GET /api/v1/documents/${ID}/texts`]: () => json([]),
      "GET /api/v1/paperless/instances": () =>
        json({ encryption_available: true, instances: [] }),
      "GET /api/v1/ai/models": () => json([]),
      [`GET /api/v1/rules/automations/runs/${ID}`]: () =>
        json({
          status: "stopped",
          created_at: "2026-12-02T09:00:00Z",
          updated_at: "2026-12-02T09:01:00Z",
          steps: [
            { step: "intake", at: "2026-12-02T09:00:00Z", status: "done", privacy_class: 1 },
            { step: "plan", at: "2026-12-02T09:01:00Z", status: "done", privacy_class: 1 },
            {
              step: "suggest",
              at: "2026-12-02T09:01:00Z",
              status: "stopped",
              reason: "privacy_class",
            },
          ],
        }),
    });
    await renderApp(`/documents/${ID}`);
    const log = await screen.findByRole("region", { name: /Automation/ }, { timeout: 5000 });
    expect(within(log).getByRole("heading")).toHaveTextContent("Automation · stopped");
    expect(within(log).getByText("Upload: done")).toBeInTheDocument();
    expect(within(log).getByText("class 1")).toBeInTheDocument();
    expect(within(log).getByText("Suggestion: stopped")).toBeInTheDocument();
    expect(
      within(log).getByText("(the model may not see documents of this class)"),
    ).toBeInTheDocument();
  });
});

describe("default tag (admin)", () => {
  it("saves the default tag of an instance", async () => {
    let saved = { enabled: false, name: "" };
    const requests = mockApi({
      "GET /api/v1/auth/me": () => json({ ...ALICE, role: "admin" }),
      "GET /api/v1/meta": () => json(META),
      "GET /api/v1/paperless/instances": () =>
        json({ encryption_available: true, instances: [] }),
      "GET /api/v1/admin/paperless-instances": () =>
        json([
          {
            id: INSTANCE,
            name: "Heim",
            base_url: "http://paperless:8000",
            created_at: "2026-12-01T10:00:00Z",
            updated_at: "2026-12-01T10:00:00Z",
            connection_count: 1,
          },
        ]),
      [`GET /api/v1/admin/paperless-instances/${INSTANCE}/default-tag`]: () => json(saved),
      [`PUT /api/v1/admin/paperless-instances/${INSTANCE}/default-tag`]: async (
        request: Request,
      ) => {
        saved = (await request.json()) as typeof saved;
        return json(saved);
      },
    });
    await renderApp("/admin/paperless");
    const user = userEvent.setup();
    const box = await screen.findByRole("checkbox", { name: "Use a default tag" });
    await user.click(box);
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled(); // a name is required when enabled
    await user.type(screen.getByLabelText("Tag name"), "Aus DIGARTA");
    await user.click(save);
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    const put = requests.find((r) => r.method === "PUT");
    expect(put?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    expect(await put?.json()).toEqual({ enabled: true, name: "Aus DIGARTA" });
  });
});
