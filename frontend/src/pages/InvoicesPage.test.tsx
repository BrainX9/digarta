import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import type { InvoiceItem, InvoiceList } from "@/api/invoices";
import { CSRF_HEADER } from "@/api/csrf";
import { formatMoney } from "@/lib/format";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

const HOME = "0190a000-0000-7000-8000-0000000000c1";
const WORK = "0190a000-0000-7000-8000-0000000000c2";

function item(id: number, overrides: Partial<InvoiceItem> = {}): InvoiceItem {
  return {
    instance_id: HOME,
    instance_name: "Heim",
    paperless_id: id,
    paperless_url: `http://paperless/documents/${String(id)}/details`,
    title: `Rechnung ${String(id)}`,
    correspondent: { id: 1, name: "Musterbank AG" },
    document_type: { id: 2, name: "Rechnung" },
    created: "2026-11-30",
    paid: false,
    amount: "EUR12.50",
    payment_method: "Bar",
    paid_on: null,
    ...overrides,
  };
}

const SYNCED = {
  instance_id: HOME,
  instance_name: "Heim",
  synced_at: "2026-12-04T09:00:00Z",
  syncing: false,
  error_code: null,
  truncated: false,
};

function api(list: (query: URLSearchParams) => InvoiceList, extra = {}) {
  return mockApi({
    "GET /api/v1/auth/me": () => json(ALICE),
    "GET /api/v1/meta": () => json(META),
    "GET /api/v1/invoices": (request) => json(list(new URL(request.url).searchParams)),
    ...extra,
  });
}

beforeEach(() => {
  document.cookie = "digarta_csrf=csrf-123; path=/";
});

describe("invoices page", () => {
  it("lists invoices, filters them and syncs", async () => {
    const all = [
      item(1),
      item(2, { paid: true, paid_on: "2026-12-01", correspondent: { id: 3, name: "Stadtwerke" } }),
      item(3, { instance_id: WORK, instance_name: "Büro", document_type: null, amount: null }),
    ];
    let syncing = false;
    const requests = api(
      (query) => ({
        items: all.filter(
          (i) =>
            (query.get("paid") !== "open" || !i.paid) &&
            (!query.get("correspondent") ||
              String(i.correspondent?.id) === query.get("correspondent")) &&
            (!query.get("instance") || i.instance_id === query.get("instance")),
        ),
        syncs: [
          { ...SYNCED, syncing },
          {
            ...SYNCED,
            instance_id: WORK,
            instance_name: "Büro",
            synced_at: null,
            error_code: "token_rejected",
            truncated: true,
          },
        ],
      }),
      {
        "POST /api/v1/invoices/sync": () => {
          syncing = true;
          return json([], 202);
        },
      },
    );
    await renderApp("/invoices");
    const table = await screen.findByRole("table");
    expect(within(table).getAllByRole("row")).toHaveLength(4);
    expect(within(table).getAllByText("Musterbank AG")).toHaveLength(2);
    expect(screen.getByText(/Paperless-ngx rejected your token/)).toBeInTheDocument();
    expect(screen.getByText(/cut to 10,000 entries/)).toBeInTheDocument();
    const user = userEvent.setup();
    await user.selectOptions(screen.getByLabelText("Status"), "open");
    expect(await screen.findAllByText("open")).toHaveLength(2);
    await user.selectOptions(screen.getByLabelText("Correspondent"), "3");
    expect(await screen.findByText("No invoices found.")).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Status"), "all");
    await user.selectOptions(screen.getByLabelText("Instance"), WORK);
    await user.selectOptions(screen.getByLabelText("Correspondent"), "");
    expect(await screen.findByText("Rechnung 3")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Sync with Paperless" }));
    expect(await screen.findByRole("button", { name: "Syncing…" })).toBeDisabled();
    const post = requests.find((r) => r.method === "POST");
    expect(post?.headers.get(CSRF_HEADER)).toBe("csrf-123");
  });

  it("explains when nothing is configured, and errors", async () => {
    api(() => ({ items: [], syncs: [] }));
    const view = await renderApp("/invoices");
    expect(await screen.findByText(/an administrator has to choose/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Sync with Paperless" })).not.toBeInTheDocument();
    view.unmount();

    api(() => ({ items: [], syncs: [SYNCED] }), {
      "POST /api/v1/invoices/sync": () => json({ detail: "x" }, 500),
    });
    const second = await renderApp("/invoices");
    expect(await screen.findByText("No invoices found.")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Sync with Paperless" }));
    expect(await screen.findByText("The sync could not be started.")).toBeInTheDocument();
    second.unmount();

    mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      "GET /api/v1/invoices": () => json({ detail: "x" }, 500),
    });
    await renderApp("/invoices");
    expect(await screen.findByText("The invoices could not be loaded.")).toBeInTheDocument();
  });

  it("formats Paperless-ngx amounts", () => {
    expect(formatMoney("EUR12.50", "de")).toMatch(/12,50\s€/);
    expect(formatMoney("12.5", "en")).toBe("12.50");
    expect(formatMoney("odd", "en")).toBe("odd");
    expect(formatMoney(null, "en")).toBe("–");
  });
});
