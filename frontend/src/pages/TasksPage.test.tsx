import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import type { TaskItem, TaskList } from "@/api/tasks";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

const HOME = "0190a000-0000-7000-8000-0000000000c1";

function item(id: number, kind: TaskItem["kind"], overrides: Partial<TaskItem> = {}): TaskItem {
  return {
    instance_id: HOME,
    instance_name: "Heim",
    paperless_id: id,
    paperless_url: `http://paperless/documents/${String(id)}/details`,
    title: `Dokument ${String(id)}`,
    correspondent: { id: 1, name: "Musterbank AG" },
    document_type: { id: 2, name: "Rechnung" },
    created: "2026-11-30",
    kind,
    due_on: null,
    due_state: "none",
    status: "open",
    done_at: null,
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

type State = { items: TaskItem[]; showInvoices: boolean };

function list(state: State): TaskList {
  const items = state.showInvoices ? state.items : state.items.filter((i) => i.kind !== "invoice");
  return {
    items,
    total: items.length,
    page: 1,
    page_size: 25,
    show_invoices: state.showInvoices,
    correspondents: [{ id: 1, name: "Musterbank AG" }],
    document_types: [{ id: 2, name: "Rechnung" }],
    syncs: [SYNCED],
  };
}

function api(state: State, complete: (id: number) => Response) {
  return mockApi({
    "GET /api/v1/auth/me": () => json(ALICE),
    "GET /api/v1/meta": () => json(META),
    "GET /api/v1/tasks": () => json(list(state)),
    "PUT /api/v1/tasks/view": async (request: Request) => {
      const body = (await request.json()) as { show_invoices: boolean };
      state.showInvoices = body.show_invoices;
      return json(body);
    },
    [`POST /api/v1/tasks/${HOME}/1/complete`]: () => complete(1),
    [`POST /api/v1/tasks/${HOME}/2/complete`]: () => complete(2),
  });
}

beforeEach(() => {
  document.cookie = "digarta_csrf=csrf-123; path=/";
  window.localStorage.clear();
});

describe("tasks page", () => {
  it("lists tasks and open invoices with the right actions", async () => {
    const state: State = {
      showInvoices: true,
      items: [
        item(1, "task", { document_type: { id: 3, name: "Brief" } }),
        item(2, "both", { due_on: "2026-11-01", due_state: "overdue" }),
        item(3, "invoice"),
      ],
    };
    api(state, () => json({ changed: true }));
    await renderApp("/tasks");
    expect(await screen.findByRole("link", { name: "Tasks" })).toHaveAttribute("href", "/tasks");
    const rows = (await screen.findAllByRole("row")).slice(1);
    expect(rows).toHaveLength(3);
    const [task, both, invoice] = rows as [HTMLElement, HTMLElement, HTMLElement];
    expect(within(task).getByText("Task")).toBeInTheDocument();
    expect(within(task).getByRole("button", { name: 'Mark "Dokument 1" as done' })).toBeEnabled();
    expect(within(task).queryByRole("link", { name: /Edit invoice/ })).toBeNull();
    // 0.6.5: the title opens the detail view; Paperless-ngx is a secondary icon link.
    expect(within(task).getByRole("link", { name: 'Open "Dokument 1"' })).toHaveAttribute(
      "href",
      `/tasks/${HOME}/1`,
    );
    expect(
      within(task).getByRole("link", { name: 'Open "Dokument 1" in Paperless-ngx (new tab)' }),
    ).toHaveAttribute("href", "http://paperless/documents/1/details");
    expect(within(both).getByText("Task · open invoice")).toBeInTheDocument();
    expect(within(both).getByText(/Overdue/)).toBeInTheDocument();
    expect(within(both).getByRole("button", { name: /as done/ })).toBeInTheDocument();
    expect(
      within(both).getByRole("link", { name: 'Edit invoice "Dokument 2"' }),
    ).toBeInTheDocument();
    // An open invoice is only shown, with a link to the invoice editor; no done button.
    expect(within(invoice).queryByRole("button")).toBeNull();
    expect(
      within(invoice).getByRole("link", { name: 'Edit invoice "Dokument 3"' }),
    ).toHaveAttribute("href", `/invoices/${HOME}/3`);
  });

  it("stores the choice to hide open invoices", async () => {
    const state: State = { showInvoices: true, items: [item(1, "task"), item(3, "invoice")] };
    const requests = api(state, () => json({ changed: true }));
    await renderApp("/tasks");
    const toggle = await screen.findByRole("checkbox", { name: "Show open invoices" });
    expect(toggle).toBeChecked();
    expect(await screen.findAllByRole("row")).toHaveLength(3);
    await userEvent.setup().click(toggle);
    expect(await screen.findByRole("checkbox", { name: "Show open invoices" })).not.toBeChecked();
    expect(await screen.findAllByRole("row")).toHaveLength(2);
    expect(requests.some((r) => r.method === "PUT" && r.url.endsWith("/api/v1/tasks/view"))).toBe(
      true,
    );
  });

  it("marks a task as done without a dialog and reports a refusal honestly", async () => {
    const state: State = { showInvoices: true, items: [item(1, "task"), item(2, "task")] };
    const requests = api(state, (id) => {
      if (id === 2) return json({ detail: "permission_denied" }, 409);
      state.items = state.items.filter((i) => i.paperless_id !== id);
      return json({ changed: true });
    });
    await renderApp("/tasks");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: 'Mark "Dokument 1" as done' }));
    expect(requests.filter((r) => r.method === "POST")).toHaveLength(1);
    expect(await screen.findAllByRole("row")).toHaveLength(2);
    expect(screen.queryByRole("alertdialog")).toBeNull();

    await user.click(screen.getByRole("button", { name: 'Mark "Dokument 2" as done' }));
    expect(
      await screen.findByText(
        'Your Paperless-ngx account may not change "Dokument 2". The task is still open.',
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: 'Mark "Dokument 2" as done' })).toBeEnabled();
  });

  it("explains when nothing is set up", async () => {
    mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      "GET /api/v1/tasks": () => json({ ...list({ items: [], showInvoices: true }), syncs: [] }),
    });
    await renderApp("/tasks");
    expect(await screen.findByText(/No task field and no invoice type/)).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("keeps filters, sort order and page in the URL (0.6.5)", async () => {
    const state: State = { showInvoices: true, items: [item(1, "task")] };
    const requests = api(state, () => json({ changed: true }));
    const { router } = await renderApp("/tasks");
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText("Correspondent"), "1");
    await user.click(screen.getByRole("button", { name: /Due/ }));
    expect(router.state.location.search).toBe("?correspondent=1&sort=due");
    const last = new URL(
      requests.filter((r) => r.url.includes("/api/v1/tasks?")).at(-1)?.url ?? "",
    );
    expect(last.searchParams.get("correspondent")).toBe("1");
    expect(last.searchParams.get("sort")).toBe("due");

    await user.click(screen.getByRole("link", { name: 'Open "Dokument 1"' }));
    expect(router.state.location.pathname).toBe(`/tasks/${HOME}/1`);
    expect(router.state.location.state).toEqual({ search: "?correspondent=1&sort=due" });
  });

  it("reads filters from the URL", async () => {
    const state: State = { showInvoices: true, items: [item(1, "task")] };
    const requests = api(state, () => json({ changed: true }));
    const { router } = await renderApp("/");
    await router.navigate("/tasks?document_type=2&page=3&correspondent=x");
    expect(await screen.findByLabelText("Document type")).toHaveValue("2");
    const last = new URL(
      requests.filter((r) => r.url.includes("/api/v1/tasks?")).at(-1)?.url ?? "",
    );
    expect(last.searchParams.get("document_type")).toBe("2");
    expect(last.searchParams.get("page")).toBe("3");
    expect(last.searchParams.has("correspondent")).toBe(false); // invalid values are ignored
  });

  it("filters by status and shows done tasks without a done button (0.7.0)", async () => {
    const state: State = {
      showInvoices: true,
      items: [item(5, "task", { status: "done", done_at: "2026-12-06T15:30:00Z", title: "" })],
    };
    const requests = api(state, () => json({ changed: true }));
    const { router } = await renderApp("/tasks");
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText("Status"), "done");
    expect(router.state.location.search).toBe("?status=done");
    const last = new URL(
      requests.filter((r) => r.url.includes("/api/v1/tasks?")).at(-1)?.url ?? "",
    );
    expect(last.searchParams.get("status")).toBe("done");
    expect(await screen.findByRole("link", { name: 'Open "Document #5"' })).toBeVisible();
    expect(screen.getByText(/Done on/)).toBeVisible();
    expect(screen.queryByRole("button", { name: /Mark .* as done|Done/ })).not.toBeInTheDocument();
  });
});
