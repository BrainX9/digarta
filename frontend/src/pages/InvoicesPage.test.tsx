import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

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
    "GET /api/v1/invoices/view": () => json(view()),
    "PUT /api/v1/invoices/view/status": async (request: Request) =>
      json(view(DEFAULTS, ((await request.json()) as { status: string }).status)),
    ...extra,
  });
}

const ALL_COLUMNS = [
  "title",
  "correspondent",
  "type",
  "date",
  "amount",
  "due",
  "status",
  "method",
  "paid_on",
  "instance",
] as const;
const DEFAULTS = ALL_COLUMNS.filter((c) => c !== "paid_on");

function view(columns: readonly string[] = DEFAULTS, status = "all") {
  return {
    columns,
    is_default: columns === DEFAULTS,
    default_columns: DEFAULTS,
    available: ALL_COLUMNS,
    status,
  };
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

  it("changes the paid status of chosen invoices in bulk", async () => {
    const OP = "0190a000-0000-7000-8000-0000000000f1";
    const RETRY = "0190a000-0000-7000-8000-0000000000f2";
    const operation = (id: string, more = {}) => ({
      id,
      action: "paid",
      created_at: "2026-12-05T09:00:00Z",
      finished: false,
      total: 2,
      pending: 2,
      updated: 0,
      unchanged: 0,
      failed: 0,
      failed_items: [],
      ...more,
    });
    let polls = 0;
    let starts = 0;
    const requests = api(
      (query) =>
        page([item(1), item(2), item(3)], [SYNCED], {
          total: 30,
          page: Number(query.get("page")),
        }),
      {
        "POST /api/v1/invoice-operations": () => {
          starts += 1;
          return starts === 1
            ? json({ detail: { code: "selection_changed", count: 1 } }, 409)
            : json(operation(OP), 202);
        },
        [`GET /api/v1/invoice-operations/${OP}`]: () => {
          polls += 1;
          return json(
            polls < 2
              ? operation(OP, { pending: 1, updated: 1 })
              : operation(OP, {
                  finished: true,
                  pending: 0,
                  updated: 1,
                  failed: 1,
                  failed_items: [
                    {
                      instance_id: HOME,
                      paperless_id: 2,
                      title: "Rechnung 2",
                      error_code: "timeout",
                    },
                  ],
                }),
          );
        },
        [`POST /api/v1/invoice-operations/${OP}/retry`]: () =>
          json(operation(RETRY, { total: 1, pending: 1 }), 202),
        [`GET /api/v1/invoice-operations/${RETRY}`]: () =>
          json(operation(RETRY, { total: 1, pending: 0, updated: 1, finished: true })),
      },
    );
    await renderApp("/invoices");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("checkbox", { name: "Select Rechnung 1" }));
    await user.click(screen.getByRole("checkbox", { name: "Select Rechnung 2" }));
    expect(screen.getByText("2 invoices selected")).toBeInTheDocument();
    const pageBox = screen.getByRole("checkbox", { name: "Select this page" });
    expect((pageBox as HTMLInputElement).indeterminate).toBe(true);
    // the choice survives a page change
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("Page 2 of 2 · 30 invoices")).toBeInTheDocument();
    expect(screen.getByText("2 invoices selected")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Mark as paid" }));
    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveTextContent("Mark the 2 selected invoices as paid?");
    expect(dialog).toHaveTextContent("Paperless-ngx");
    await user.click(within(dialog).getByRole("button", { name: "Mark as paid" }));
    expect(await screen.findByText(/it now has 1 invoices/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Mark as paid" }));
    await user.click(
      within(screen.getByRole("alertdialog")).getByRole("button", { name: "Mark as paid" }),
    );
    const post = requests.filter((r) => r.method === "POST").at(-1);
    const body = (await post?.json()) as { items: unknown[]; expected_count: number };
    expect(body.expected_count).toBe(2);
    expect(body.items).toHaveLength(2);
    expect(post?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    expect(await screen.findByText(/Updating in Paperless-ngx/)).toBeInTheDocument();
    expect(
      await screen.findByText(/Not everything worked/, {}, { timeout: 4000 }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Rechnung 2: Paperless-ngx did not answer in time/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/invoices selected/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Retry the failed ones" }));
    expect(await screen.findByText(/Done\./)).toBeInTheDocument();
  });

  it("selects all filtered invoices with exclusions and resets on a filter change", async () => {
    const requests = api(() => page([item(1), item(2)], [SYNCED], { total: 137 }), {
      "POST /api/v1/invoice-operations": () => json({ detail: "operation_running" }, 409),
    });
    await renderApp("/invoices");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("checkbox", { name: "Select this page" }));
    expect(screen.getByText("2 invoices selected")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Select all 137 filtered invoices" }));
    expect(screen.getByText("All filtered invoices selected (137)")).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: "Select Rechnung 1" }));
    expect(screen.getByText("All filtered invoices selected (136)")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Mark as open" }));
    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveTextContent("Mark the 136 selected invoices as open?");
    expect(dialog).toHaveTextContent("all invoices matching the current filters");
    await user.click(within(dialog).getByRole("button", { name: "Mark as open" }));
    expect(await screen.findByText(/A bulk change is still running/)).toBeInTheDocument();
    const body = (await requests
      .filter((r) => r.method === "POST")
      .at(-1)
      ?.json()) as {
      filter: { paid: string };
      exclude: unknown[];
      expected_count: number;
    };
    expect(body.filter.paid).toBe("all");
    expect(body.exclude).toHaveLength(1);
    expect(body.expected_count).toBe(136);

    await user.click(screen.getByRole("checkbox", { name: "Select Rechnung 1" }));
    await user.click(screen.getByRole("button", { name: "Mark as open" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: "Select this page" }));
    expect(screen.getByText("All filtered invoices selected (135)")).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: "Select this page" }));
    await user.selectOptions(screen.getByLabelText("Status"), "open");
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: "Select Rechnung 2" }));
    await user.click(screen.getByRole("button", { name: "Clear selection" }));
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument();
  });

  it("lets the user choose, order and reset the columns", async () => {
    let saved: unknown = "none";
    let fail = false;
    const requests = api(() => page([item(1, { paid: true, paid_on: "2026-12-01" })], [SYNCED]), {
      "PUT /api/v1/invoices/view": async (request: Request) => {
        saved = ((await request.json()) as { columns: unknown }).columns;
        if (fail) return json({ detail: "x" }, 500);
        return json(view((saved as string[] | null) ?? DEFAULTS));
      },
    });
    await renderApp("/invoices");
    const user = userEvent.setup();
    expect(await screen.findByRole("columnheader", { name: "Amount" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Adjust view" }));
    const dialog = screen.getByRole("region", { name: "Columns of the invoice list" });
    expect(within(dialog).getByRole("checkbox", { name: "Title (always shown)" })).toBeDisabled();
    // one instance: the instance column is not offered
    expect(within(dialog).queryByRole("checkbox", { name: "Instance" })).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("checkbox", { name: "Amount" }));
    await user.click(within(dialog).getByRole("checkbox", { name: "Paid on" }));
    await user.click(within(dialog).getByRole("checkbox", { name: "Due on" }));
    await user.click(within(dialog).getByRole("button", { name: "Move Status up" }));
    await user.click(within(dialog).getByRole("button", { name: "Move Title down" }));
    await user.click(within(dialog).getByRole("button", { name: "Save view" }));
    expect(saved).toEqual([
      "correspondent",
      "title",
      "type",
      "date",
      "status",
      "method",
      "paid_on",
      "instance",
    ]);
    expect(screen.queryByRole("columnheader", { name: "Amount" })).not.toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Paid on" })).toBeInTheDocument();
    // the paid date moved to its own column; no sorting by the hidden due date
    expect(screen.getByRole("cell", { name: "paid" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Due on/ })).not.toBeInTheDocument();
    const last = new URL(requests.filter((r) => r.method === "GET").at(-1)?.url ?? "http://x");
    expect(last.searchParams.get("sort")).toBe("created");

    await user.click(screen.getByRole("button", { name: "Adjust view" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(
      screen.queryByRole("region", { name: "Columns of the invoice list" }),
    ).not.toBeInTheDocument();
    fail = true;
    await user.click(screen.getByRole("button", { name: "Adjust view" }));
    await user.click(screen.getByRole("button", { name: "Save view" }));
    expect(await screen.findByText("The view could not be saved.")).toBeInTheDocument();
    fail = false;
    await user.click(screen.getByRole("button", { name: "Restore default" }));
    expect(saved).toBeNull();
    expect(await screen.findByRole("columnheader", { name: "Amount" })).toBeInTheDocument();
  });

  it("offers the instance column only with several instances", async () => {
    api(() => page([item(1)], [SYNCED, { ...SYNCED, instance_id: WORK, instance_name: "Büro" }]));
    await renderApp("/invoices");
    expect(await screen.findByRole("columnheader", { name: "Instance" })).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Adjust view" }));
    expect(screen.getByRole("checkbox", { name: "Instance" })).toBeInTheDocument();
  });

  it("formats Paperless-ngx amounts", () => {
    expect(formatMoney("EUR12.50", "de")).toMatch(/12,50\s€/);
    expect(formatMoney("12.5", "en")).toBe("12.50");
    expect(formatMoney("odd", "en")).toBe("odd");
    expect(formatMoney(null, "en")).toBe("–");
  });
});

describe("remembered status filter (0.9.0)", () => {
  function statusApi(stored: unknown, fail = false) {
    const saved: unknown[] = [];
    const requests = api(() => page([item(1)], [SYNCED]), {
      "GET /api/v1/invoices/view": () => json({ ...view(), status: stored }),
      "PUT /api/v1/invoices/view/status": async (request: Request) => {
        const body = (await request.json()) as { status: string };
        saved.push(body.status);
        if (fail) return json({ detail: "x" }, 500);
        stored = body.status;
        return json(view(DEFAULTS, body.status));
      },
    });
    const lists = () =>
      requests
        .filter((r) => r.method === "GET" && new URL(r.url).pathname === "/api/v1/invoices")
        .map((r) => new URL(r.url).searchParams.get("paid"));
    return { requests, saved, lists };
  }

  it("restores the saved status and loads the list only once with it", async () => {
    const { lists, saved } = statusApi("open");
    await renderApp("/invoices");
    expect(await screen.findByRole("link", { name: "Rechnung 1" })).toBeInTheDocument();
    expect(screen.getByLabelText("Status")).toHaveValue("open");
    expect(lists()).toEqual(["open"]);
    expect(saved).toEqual([]); // restoring is not a change
  });

  it("saves a change and a reset, with CSRF, and keeps it for the next visit", async () => {
    const { requests, saved, lists } = statusApi("all");
    const { router } = await renderApp("/invoices");
    const user = userEvent.setup();
    await screen.findByRole("link", { name: "Rechnung 1" });
    await user.selectOptions(screen.getByLabelText("Status"), "paid");
    await vi.waitFor(() => {
      expect(saved).toEqual(["paid"]);
    });
    const put = requests.find((r) => r.method === "PUT");
    expect(put?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    expect(lists().at(-1)).toBe("paid");

    // Leaving and coming back (same app session) shows the remembered status.
    await router.navigate("/");
    await router.navigate("/invoices");
    expect(await screen.findByLabelText("Status")).toHaveValue("paid");

    await user.selectOptions(screen.getByLabelText("Status"), "all");
    await vi.waitFor(() => {
      expect(saved).toEqual(["paid", "all"]);
    });
    expect(lists().at(-1)).toBe("all");
    expect(screen.queryByText(/could not be saved/)).not.toBeInTheDocument();
  });

  it.each([["overdue"], [null], [undefined]])(
    "falls back to all for an unusable stored value (%s)",
    async (stored) => {
      const { lists } = statusApi(stored);
      await renderApp("/invoices");
      await screen.findByRole("link", { name: "Rechnung 1" });
      expect(screen.getByLabelText("Status")).toHaveValue("all");
      expect(lists()).toEqual(["all"]);
    },
  );

  it("still filters when saving fails and says so", async () => {
    const { lists } = statusApi("all", true);
    await renderApp("/invoices");
    const user = userEvent.setup();
    await screen.findByRole("link", { name: "Rechnung 1" });
    await user.selectOptions(screen.getByLabelText("Status"), "open");
    expect(await screen.findByText(/could not be saved/)).toBeInTheDocument();
    expect(lists().at(-1)).toBe("open");
    expect(screen.getByLabelText("Status")).toHaveValue("open");
  });
});
