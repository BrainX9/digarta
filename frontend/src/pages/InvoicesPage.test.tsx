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
    due_on: null,
    due_state: "none",
    ...overrides,
  };
}

function page(items: InvoiceItem[], syncs: InvoiceList["syncs"], more: Partial<InvoiceList> = {}) {
  return {
    items,
    total: items.length,
    page: 1,
    page_size: 25,
    open_totals: [],
    open_without_amount: 0,
    correspondents: [
      { id: 1, name: "Musterbank AG" },
      { id: 3, name: "Stadtwerke" },
    ],
    document_types: [{ id: 2, name: "Rechnung" }],
    syncs,
    ...more,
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
      (query) =>
        page(
          all.filter(
            (i) =>
              (query.get("paid") !== "open" || !i.paid) &&
              (!query.get("correspondent") ||
                String(i.correspondent?.id) === query.get("correspondent")) &&
              (!query.get("instance") || i.instance_id === query.get("instance")),
          ),
          [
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
        ),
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
    api(() => page([], []));
    const view = await renderApp("/invoices");
    expect(await screen.findByText(/an administrator has to choose/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Sync with Paperless" })).not.toBeInTheDocument();
    view.unmount();

    api(() => page([], [SYNCED]), {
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

  it("pages, sums open invoices and shows due dates for one instance", async () => {
    window.localStorage.removeItem("digarta.invoices.pageSize");
    const requests = api((query) =>
      page(
        [
          item(1, { due_on: "2026-12-01", due_state: "overdue" }),
          item(2, { due_on: "2026-12-05", due_state: "today" }),
          item(3, { due_on: "2026-12-20", due_state: "upcoming" }),
        ],
        [SYNCED],
        {
          total: 60,
          page: Number(query.get("page")),
          page_size: Number(query.get("page_size")),
          open_totals: [
            { currency: "EUR", amount: "1234.50", count: 56 },
            { currency: "USD", amount: "7.00", count: 1 },
          ],
          open_without_amount: 2,
        },
      ),
    );
    await renderApp("/invoices");
    expect(await screen.findByText("Page 1 of 3 · 60 invoices")).toBeInTheDocument();
    expect(screen.getByText("€1,234.50")).toBeInTheDocument();
    expect(screen.getByText("$7.00")).toBeInTheDocument();
    expect(screen.getByText("2 open invoices without an amount")).toBeInTheDocument();
    expect(screen.getByText("⚠ Overdue")).toBeInTheDocument();
    expect(screen.getByText("● Due today")).toBeInTheDocument();
    // one instance: neither column nor filter
    expect(screen.queryByLabelText("Instance")).not.toBeInTheDocument();
    expect(screen.queryByRole("columnheader", { name: "Instance" })).not.toBeInTheDocument();
    const last = () => new URL(requests.at(-1)?.url ?? "http://x").searchParams;
    expect(last().get("today")).toMatch(/^\d{4}-\d{2}-\d{2}$/);

    const user = userEvent.setup();
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("Page 2 of 3 · 60 invoices")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Due on/ }));
    expect(last().get("sort")).toBe("due");
    expect(last().get("page")).toBe("1");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.selectOptions(screen.getByLabelText("Due"), "overdue");
    expect(last().get("due")).toBe("overdue");
    expect(last().get("page")).toBe("1");
    await user.selectOptions(screen.getByLabelText("Per page"), "50");
    expect(await screen.findByText("Page 1 of 2 · 60 invoices")).toBeInTheDocument();
    expect(window.localStorage.getItem("digarta.invoices.pageSize")).toBe("50");
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByRole("button", { name: "Next" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Previous" }));
    await user.click(screen.getByRole("button", { name: /Due on/ }));
    expect(last().get("sort")).toBe("created");
  });

  it("shows no sum line without open amounts", async () => {
    window.localStorage.setItem("digarta.invoices.pageSize", "100");
    const requests = api(() => page([item(1, { paid: true })], [SYNCED]));
    await renderApp("/invoices");
    expect(await screen.findByText("Rechnung 1")).toBeInTheDocument();
    expect(screen.queryByText("Open:")).not.toBeInTheDocument();
    expect(new URL(requests.at(-1)?.url ?? "http://x").searchParams.get("page_size")).toBe("100");
  });

  it("says when only invoices without an amount are open", async () => {
    api(() => page([item(1, { amount: null })], [SYNCED], { open_without_amount: 1 }));
    await renderApp("/invoices");
    expect(await screen.findByText("No open amounts.")).toBeInTheDocument();
    expect(screen.getByText("1 open invoice without an amount")).toBeInTheDocument();
  });

  it("formats Paperless-ngx amounts", () => {
    expect(formatMoney("EUR12.50", "de")).toMatch(/12,50\s€/);
    expect(formatMoney("12.5", "en")).toBe("12.50");
    expect(formatMoney("odd", "en")).toBe("odd");
    expect(formatMoney(null, "en")).toBe("–");
  });
});
