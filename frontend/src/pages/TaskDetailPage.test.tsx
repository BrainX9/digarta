import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import type { PaperlessMetadataView } from "@/api/client";
import { CSRF_HEADER } from "@/api/csrf";
import type { SaveTaskBody, TaskDetail, TaskList } from "@/api/tasks";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

const HOME = "0190a000-0000-7000-8000-0000000000c1";
const URL = `/api/v1/tasks/${HOME}/1`;
const TASK_FIELD = 12;
const DUE_FIELD = 14;

const METADATA: PaperlessMetadataView = {
  status: {
    refreshed_at: "2026-12-02T09:00:00Z",
    error: null,
    refreshing: false,
    counts: { correspondents: 1, document_types: 1, tags: 2, custom_fields: 4 },
  },
  correspondents: [{ id: 1, name: "Stadtwerke" }],
  document_types: [{ id: 2, name: "Rechnung" }],
  tags: [
    { id: 3, name: "Wichtig", color: null, is_inbox_tag: false, parent: null },
    { id: 4, name: "Privat", color: null, is_inbox_tag: false, parent: null },
  ],
  custom_fields: [
    { id: 9, name: "Betrag", data_type: "monetary", select_options: [] },
    { id: TASK_FIELD, name: "Task", data_type: "boolean", select_options: [] },
    { id: DUE_FIELD, name: "Zahlungsziel", data_type: "date", select_options: [] },
    { id: 15, name: "Notiz", data_type: "string", select_options: [] },
  ],
  task_field: TASK_FIELD,
};

function task(overrides: Partial<TaskDetail> = {}): TaskDetail {
  return {
    instance_id: HOME,
    instance_name: "Heim",
    paperless_id: 1,
    paperless_url: "http://paperless/documents/1/details",
    modified: "2026-12-01T10:00:00Z",
    title: "Stromrechnung",
    created: "2026-11-30",
    correspondent: 1,
    document_type: 2,
    tags: [3],
    archive_serial_number: null,
    added: "2026-11-30T08:00:00Z",
    custom_fields: [
      { field: 9, value: "EUR12.50" },
      { field: TASK_FIELD, value: true },
      { field: DUE_FIELD, value: "2026-12-20" },
    ],
    locked_fields: [],
    task_field: TASK_FIELD,
    due_field: DUE_FIELD,
    is_invoice: true,
    is_open: true,
    preview: "thumbnail",
    ...overrides,
  };
}

const EMPTY_LIST: TaskList = {
  items: [],
  total: 0,
  page: 1,
  page_size: 25,
  show_invoices: true,
  correspondents: [],
  document_types: [],
  syncs: [],
};

type Handlers = Parameters<typeof mockApi>[0];

function api(current: () => TaskDetail | Response, extra: Handlers = {}) {
  return mockApi({
    "GET /api/v1/auth/me": () => json(ALICE),
    "GET /api/v1/meta": () => json(META),
    [`GET /api/v1/paperless/instances/${HOME}/metadata`]: () => json(METADATA),
    [`GET ${URL}`]: () => {
      const value = current();
      return value instanceof Response ? value : json(value);
    },
    "GET /api/v1/tasks": () => json(EMPTY_LIST),
    [`GET ${URL}/notes`]: () => json({ notes: [] }),
    [`GET ${URL}/history`]: () =>
      json({ status: null, flagged_at: null, done_at: null, events: [] }),
    ...extra,
  });
}

async function body(request: Request | undefined): Promise<SaveTaskBody> {
  if (!request) throw new Error("no request");
  return (await request.json()) as SaveTaskBody;
}

beforeEach(() => {
  document.cookie = "digarta_csrf=csrf-123; path=/";
});

describe("task detail view", () => {
  it("shows the history with field names, origin and failures, never values", async () => {
    api(() => task(), {
      [`GET ${URL}/history`]: () =>
        json({
          status: "open",
          flagged_at: null,
          done_at: null,
          events: [
            {
              event: "done",
              outcome: "failure",
              origin: "digarta",
              by_me: true,
              fields: [],
              error_code: "conflict",
              created_at: "2026-12-08T10:00:00Z",
            },
            {
              event: "edited",
              outcome: "success",
              origin: "digarta",
              by_me: true,
              fields: ["title", "custom_fields.9"],
              error_code: null,
              created_at: "2026-12-07T10:00:00Z",
            },
            {
              event: "removed",
              outcome: "success",
              origin: "paperless",
              by_me: false,
              fields: [],
              error_code: null,
              created_at: "2026-12-06T10:00:00Z",
            },
          ],
        }),
    });
    await renderApp(`/tasks/${HOME}/1`);
    const history = (await screen.findByRole("heading", { name: "History" })).closest("div");
    if (!history) throw new Error("no history card");
    const card = within(history);
    expect(await card.findByText("Marked since: unknown (before version 0.7.0)")).toBeVisible();
    expect(card.getByText("failed: conflict")).toBeVisible();
    expect(card.getByText(/Fields: Title, Betrag/)).toBeVisible();
    expect(card.getByText("Marked as done in Paperless-ngx")).toBeVisible();
    expect(card.getByText("in Paperless-ngx (found by the sync)")).toBeVisible();
  });

  it("shows the document with status, due date, preview and the Paperless link", async () => {
    api(() => task());
    await renderApp(`/tasks/${HOME}/1`);
    expect(await screen.findByRole("heading", { name: "Stromrechnung" })).toBeInTheDocument();
    expect(screen.getByText("Open")).toBeInTheDocument();
    expect(screen.getByText(/Heim · Paperless document 1/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Done" })).toBeEnabled();
    expect(screen.getByRole("link", { name: /Open in Paperless-ngx/ })).toHaveAttribute(
      "href",
      "http://paperless/documents/1/details",
    );
    const due = await screen.findByLabelText("Due on");
    expect(due).toHaveValue("2026-12-20");
    expect(screen.getByText("Also the payment due date of the invoice.")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: 'Thumbnail of "Stromrechnung"' })).toHaveAttribute(
      "src",
      `${URL}/thumbnail`,
    );
    // Task and due date are not repeated among the custom fields.
    expect(screen.getByLabelText("Betrag")).toHaveValue("EUR12.50");
    expect(screen.queryByLabelText("Task")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("saves pending changes together with done, stays and can reopen", async () => {
    let current = task();
    const requests = api(() => current, {
      [`PUT ${URL}`]: async (request: Request) => {
        const sent = (await request.json()) as SaveTaskBody;
        const value = sent.custom_fields?.find((f) => f.field === TASK_FIELD)?.value;
        current = task({
          modified: `2026-12-07T10:00:0${String(requests.length)}Z`,
          title: sent.title,
          is_open: sent.task ?? value === true,
          custom_fields: sent.custom_fields ?? [],
        });
        return json({ task: current, changed: 2 });
      },
    });
    await renderApp(`/tasks/${HOME}/1`);
    const user = userEvent.setup();
    const title = await screen.findByLabelText("Title");
    await user.clear(title);
    await user.type(title, "Strom Dezember");
    await user.clear(screen.getByLabelText("Due on"));
    await user.type(screen.getByLabelText("Due on"), "2026-12-24");
    expect(screen.getByText('"Done" also saves your unsaved changes.')).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Done" }));

    expect(await screen.findByRole("status")).toHaveTextContent("Saved as done.");
    const puts = requests.filter((r) => r.method === "PUT");
    expect(puts).toHaveLength(1);
    expect(puts[0]?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    const sent = await body(puts[0]);
    expect(sent.task).toBe(false);
    expect(sent.title).toBe("Strom Dezember");
    expect(sent.modified).toBe("2026-12-01T10:00:00Z");
    expect(sent.custom_fields).toContainEqual({ field: DUE_FIELD, value: "2026-12-24" });
    expect(sent.custom_fields).toContainEqual({ field: 9, value: "EUR12.50" });
    expect(screen.getByRole("heading", { name: "Strom Dezember" })).toBeInTheDocument();

    await user.click(await screen.findByRole("button", { name: "Reopen" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Reopened.");
    const reopen = await body(requests.filter((r) => r.method === "PUT")[1]);
    expect(reopen.task).toBe(true);
    expect(screen.getByRole("button", { name: "Done" })).toBeInTheDocument();
  });

  it("saves the form alone and offers a reload after a conflict", async () => {
    let loads = 0;
    const requests = api(
      () => {
        loads += 1;
        return task({ modified: `2026-12-0${String(loads)}T10:00:00Z` });
      },
      { [`PUT ${URL}`]: () => json({ detail: "conflict" }, 409) },
    );
    await renderApp(`/tasks/${HOME}/1`);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("checkbox", { name: "Privat" }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/changed in Paperless-ngx meanwhile/);
    const sent = await body(requests.find((r) => r.method === "PUT"));
    expect(sent.task).toBeNull();
    expect(sent.tags).toEqual([3, 4]);

    await user.click(within(alert).getByRole("button", { name: "Reload" }));
    expect(await screen.findByRole("checkbox", { name: "Privat" })).not.toBeChecked();
    expect(loads).toBe(2);
  });

  it("shows field errors and cancels changes", async () => {
    api(() => task(), {
      [`PUT ${URL}`]: () =>
        json(
          {
            detail: {
              code: "invalid_metadata",
              errors: [{ field: "correspondent", code: "unknown_correspondent" }],
            },
          },
          409,
        ),
    });
    await renderApp(`/tasks/${HOME}/1`);
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText("Correspondent"), "");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Some values are not valid/);
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByLabelText("Correspondent")).toHaveValue("1");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("warns before leaving with unsaved changes", async () => {
    api(() => task());
    const { router } = await renderApp(`/tasks/${HOME}/1`, { search: "?sort=due" });
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Title"), " neu");
    await user.click(screen.getByRole("link", { name: "Back to tasks" }));
    const warning = await screen.findByText(/You have unsaved changes/);
    await user.click(screen.getByRole("button", { name: "Stay" }));
    expect(warning).not.toBeInTheDocument();
    expect(router.state.location.pathname).toBe(`/tasks/${HOME}/1`);

    await user.click(screen.getByRole("link", { name: "Back to tasks" }));
    await user.click(await screen.findByRole("button", { name: "Discard and leave" }));
    expect(router.state.location.pathname).toBe("/tasks");
    expect(router.state.location.search).toBe("?sort=due");
  });

  it("works without task field, due field and thumbnail", async () => {
    api(() =>
      task({
        task_field: null,
        due_field: null,
        is_invoice: false,
        is_open: false,
        preview: "link",
        locked_fields: [15],
        custom_fields: [{ field: 9, value: "EUR12.50" }],
      }),
    );
    await renderApp(`/tasks/${HOME}/1`);
    expect(await screen.findByText(/No task field is set up/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Done" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reopen" })).not.toBeInTheDocument();
    expect(screen.getByText(/No field for "Due on"/)).toBeInTheDocument();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
    expect(screen.getByText(/The preview is turned off/)).toBeInTheDocument();
    expect(await screen.findByText(/values DIGARTA cannot show/)).toBeInTheDocument();
    // A field with a value DIGARTA cannot show is never offered to add (it would be replaced).
    const add = screen.getByRole("combobox", { name: /Add field/ });
    expect(within(add).queryByRole("option", { name: "Notiz" })).not.toBeInTheDocument();
  });

  it("explains a document that is not the user's", async () => {
    api(() => json({ detail: "task not found" }, 404));
    await renderApp(`/tasks/${HOME}/1`);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /not among your tasks or transferred documents/,
    );
    expect(screen.getByRole("link", { name: "Back to tasks" })).toHaveAttribute("href", "/tasks");
  });
});
