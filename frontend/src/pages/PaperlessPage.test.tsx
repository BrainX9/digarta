import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AdminInstanceInfo, ConnectionInfo, PaperlessOverview } from "@/api/client";
import { CSRF_HEADER } from "@/api/csrf";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

const ID = "0190a000-0000-7000-8000-0000000000c1";
const TOKEN = "a".repeat(40); // synthetic placeholder in the shape of a Paperless-ngx token
const INSTANCE_URL = `/api/v1/paperless/instances/${ID}/connection`;
const ADMIN_URL = "/api/v1/admin/paperless-instances";

const NO_METADATA: ConnectionInfo["metadata"] = {
  refreshed_at: null,
  error: null,
  refreshing: false,
  counts: { correspondents: 0, document_types: 0, tags: 0, custom_fields: 0 },
};

const CONNECTED: ConnectionInfo = {
  paperless_username: "alice",
  paperless_version: "3.5.1",
  checked_at: "2026-12-02T09:00:00Z",
  last_error: null,
  updated_at: "2026-12-02T09:00:00Z",
  metadata: {
    refreshed_at: "2026-12-02T09:01:00Z",
    error: null,
    refreshing: false,
    counts: { correspondents: 12, document_types: 8, tags: 30, custom_fields: 3 },
  },
};

function overview(connection: ConnectionInfo | null, encryption = true): PaperlessOverview {
  return {
    encryption_available: encryption,
    instances: [{ id: ID, name: "Home", base_url: "http://paperless:8000", connection }],
  };
}

const ADMIN_INSTANCE: AdminInstanceInfo = {
  id: ID,
  name: "Home",
  base_url: "http://paperless:8000",
  connections: 2,
  created_at: "2026-12-01T09:00:00Z",
  updated_at: "2026-12-01T09:00:00Z",
  target_status: null,
};

type Handlers = Parameters<typeof mockApi>[0];

function api(state: () => PaperlessOverview, extra: Handlers = {}, me: object = ALICE) {
  return mockApi({
    "GET /api/v1/auth/me": () => json(me),
    "GET /api/v1/meta": () => json(META),
    "GET /api/v1/paperless/instances": () => json(state()),
    "GET /api/v1/admin/settings/tasks": () => json({ preview: "thumbnail" }),
    ...extra,
  });
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Paperless page for users", () => {
  it("is reachable from the navigation and shows a missing connection", async () => {
    api(() => overview(null));
    const { router } = await renderApp("/");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("link", { name: "Paperless" }));
    expect(router.state.location.pathname).toBe("/paperless");
    const card = await screen.findByRole("region", { name: "Home" });
    expect(within(card).getByText("Not connected.")).toBeInTheDocument();
    expect(within(card).getByText("http://paperless:8000")).toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: "Check again" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Manage instances" })).not.toBeInTheDocument();
  });

  it("saves a token with CSRF, clears the field and shows the connection", async () => {
    document.cookie = "digarta_csrf=csrf-123; path=/";
    let state = overview(null);
    const requests = api(() => state, {
      [`PUT ${INSTANCE_URL}`]: () => {
        state = overview(CONNECTED);
        return json(CONNECTED);
      },
    });
    await renderApp("/paperless");
    const user = userEvent.setup();
    const field = await screen.findByLabelText("Your API token");
    expect(field).toHaveAttribute("type", "password");
    await user.type(field, ` ${TOKEN} `);
    await user.click(screen.getByRole("button", { name: "Save and check" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Connection works.");
    expect(
      await screen.findByText("Connected as alice (Paperless-ngx 3.5.1)."),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Replace API token")).toHaveValue("");
    const put = requests.find((r) => r.method === "PUT");
    expect(put?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    expect(await put?.json()).toEqual({ token: TOKEN });
    expect(screen.queryByDisplayValue(TOKEN)).not.toBeInTheDocument();
  });

  it.each([
    [409, { detail: "token_rejected" }, "rejected the token"],
    [409, { detail: "target_blocked" }, "DIGARTA_OUTBOUND_ALLOWED_PRIVATE"],
    [502, { detail: "tls_error" }, "secure connection failed"],
    [503, { detail: "encryption_unavailable" }, "no encryption key"],
    [500, { detail: "boom" }, "Something went wrong"],
  ])("explains a failed save (%i %o)", async (status, body, message) => {
    api(() => overview(null), { [`PUT ${INSTANCE_URL}`]: () => json(body, status) });
    await renderApp("/paperless");
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Your API token"), "wrong");
    await user.click(screen.getByRole("button", { name: "Save and check" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(screen.getByLabelText("Your API token")).toHaveValue("wrong");
  });

  it("reports too many checks", async () => {
    api(() => overview(null), {
      [`PUT ${INSTANCE_URL}`]: () => json({ detail: "x" }, 429, { "Retry-After": "300" }),
    });
    await renderApp("/paperless");
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Your API token"), "t");
    await user.click(screen.getByRole("button", { name: "Save and check" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("about 5 min");
  });

  it("checks again and shows a failed check", async () => {
    const failed = { ...CONNECTED, last_error: "token_rejected" };
    let state = overview(CONNECTED);
    api(() => state, {
      [`POST ${INSTANCE_URL}/check`]: () => {
        state = overview(failed);
        return json(failed);
      },
    });
    await renderApp("/paperless");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Check again" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("rejected the token");
    expect(
      await screen.findByText(/Last check failed: Paperless-ngx rejected/),
    ).toBeInTheDocument();
  });

  it("shows unknown error codes with a generic text", async () => {
    api(() => overview({ ...CONNECTED, last_error: "something_new" }), {
      [`POST ${INSTANCE_URL}/check`]: () => json({ detail: "x" }, 429, { "Retry-After": "x" }),
    });
    await renderApp("/paperless");
    expect(await screen.findByText(/Last check failed: Something went wrong/)).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Check again" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("about 1 min");
  });

  it("removes the connection after confirmation", async () => {
    let state = overview(CONNECTED);
    const requests = api(() => state, {
      [`DELETE ${INSTANCE_URL}`]: () => {
        state = overview(null);
        return new Response(null, { status: 204 });
      },
    });
    await renderApp("/paperless");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Remove connection" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "Remove connection" }));
    expect(screen.getByText("Remove your connection to Home?")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Connection removed.");
    expect(await screen.findByText("Not connected.")).toBeInTheDocument();
    expect(requests.filter((r) => r.method === "DELETE")).toHaveLength(1);
  });

  it("reports a failed removal", async () => {
    api(() => overview(CONNECTED), {
      [`DELETE ${INSTANCE_URL}`]: () => json({ detail: "x" }, 500),
    });
    await renderApp("/paperless");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Remove connection" }));
    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong");
  });

  it("shows a connection without a user name", async () => {
    api(() => overview({ ...CONNECTED, paperless_username: null }));
    await renderApp("/paperless");
    expect(await screen.findByText("Connected (Paperless-ngx 3.5.1).")).toBeInTheDocument();
  });

  it("disables tokens without an encryption key", async () => {
    api(() => overview({ ...CONNECTED, checked_at: null, paperless_username: null }, false));
    await renderApp("/paperless");
    expect(await screen.findByRole("alert")).toHaveTextContent("DIGARTA_SECRET_KEY_FILE");
    expect(screen.getByLabelText("Replace API token")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Check again" })).toBeDisabled();
    expect(screen.getByText("Not checked yet.")).toBeInTheDocument();
  });

  it("shows empty and error states", async () => {
    api(() => ({ encryption_available: true, instances: [] }));
    await renderApp("/paperless");
    expect(await screen.findByText(/Ask an administrator/)).toBeInTheDocument();
  });

  it("shows a load error", async () => {
    mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      "GET /api/v1/paperless/instances": () => json({ detail: "x" }, 500),
    });
    await renderApp("/paperless");
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  });
});

describe("Paperless page for admins", () => {
  const ADMIN = { ...ALICE, role: "admin" } as const;

  function adminApi(instances: () => AdminInstanceInfo[], extra: Handlers = {}) {
    return api(
      () => ({ encryption_available: true, instances: [] }),
      { [`GET ${ADMIN_URL}`]: () => json(instances()), ...extra },
      ADMIN,
    );
  }

  it("adds an instance and shows a hint when it cannot be contacted yet", async () => {
    let instances: AdminInstanceInfo[] = [];
    const requests = adminApi(() => instances, {
      [`POST ${ADMIN_URL}`]: () => {
        instances = [ADMIN_INSTANCE];
        return json({ ...ADMIN_INSTANCE, target_status: "target_blocked" }, 201);
      },
    });
    await renderApp("/admin/paperless");
    expect(await screen.findByLabelText("Address")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Name"), " Home ");
    await user.type(screen.getByLabelText("Address"), "http://paperless:8000");
    await user.click(screen.getByRole("button", { name: "Add instance" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Instance saved, but DIGARTA cannot connect to it yet",
    );
    expect(await screen.findByText("2 users connected")).toBeInTheDocument();
    const post = requests.find((r) => r.method === "POST");
    expect(await post?.json()).toEqual({ name: "Home", base_url: "http://paperless:8000" });
  });

  it.each([
    [409, "name_taken", "already exists"],
    [422, "invalid_url", "full address"],
    [500, "x", "could not be saved"],
  ])("explains a failed create (%i)", async (status, detail, message) => {
    adminApi(() => [], { [`POST ${ADMIN_URL}`]: () => json({ detail }, status) });
    await renderApp("/admin/paperless");
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Name"), "Home");
    await user.type(screen.getByLabelText("Address"), "http://p");
    await user.click(screen.getByRole("button", { name: "Add instance" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });

  it("edits an instance", async () => {
    let instances = [ADMIN_INSTANCE];
    const requests = adminApi(() => instances, {
      [`PATCH ${ADMIN_URL}/${ID}`]: () => {
        instances = [{ ...ADMIN_INSTANCE, name: "Archive" }];
        return json({ ...instances[0], target_status: "ok" });
      },
    });
    await renderApp("/admin/paperless");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Edit" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "Edit" }));
    const name = screen.getByLabelText("Name", { selector: `#edit-name-${ID}` });
    await user.clear(name);
    await user.type(name, "Archive");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Instance saved.");
    expect(await screen.findByText("Archive")).toBeInTheDocument();
    const patch = requests.find((r) => r.method === "PATCH");
    expect(await patch?.json()).toEqual({ name: "Archive", base_url: "http://paperless:8000" });
  });

  it("reports a failed edit", async () => {
    adminApi(() => [ADMIN_INSTANCE], {
      [`PATCH ${ADMIN_URL}/${ID}`]: () => json({ detail: "name_taken" }, 409),
    });
    await renderApp("/admin/paperless");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Edit" }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("already exists");
  });

  it("deletes an instance after confirmation", async () => {
    let instances = [ADMIN_INSTANCE];
    adminApi(() => instances, {
      [`DELETE ${ADMIN_URL}/${ID}`]: () => {
        instances = [];
        return new Response(null, { status: 204 });
      },
    });
    await renderApp("/admin/paperless");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Delete" }));
    expect(
      screen.getByText("Delete Home? 2 connection(s) will be removed as well."),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "Delete" }));
    await user.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => {
      expect(screen.queryByText("2 users connected")).not.toBeInTheDocument();
    });
  });

  it("reports a failed delete and a load error", async () => {
    mockApi({
      "GET /api/v1/auth/me": () => json(ADMIN),
      "GET /api/v1/meta": () => json(META),
      "GET /api/v1/paperless/instances": () => json(overview(null)),
      [`GET ${ADMIN_URL}`]: () => json([ADMIN_INSTANCE]),
      [`DELETE ${ADMIN_URL}/${ID}`]: () => json({ detail: "x" }, 500),
    });
    await renderApp("/admin/paperless");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Delete" }));
    await user.click(screen.getByRole("button", { name: "Delete" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be saved");
  });

  it("shows when the instances cannot be loaded", async () => {
    adminApi(() => {
      throw new Error("network");
    });
    await renderApp("/admin/paperless");
    expect(
      await screen.findByText("The Paperless-ngx instances could not be loaded."),
    ).toBeInTheDocument();
  });
});

describe("invoice settings", () => {
  const ADMIN = { ...ALICE, role: "admin" } as const;
  const SETTINGS_URL = `${ADMIN_URL}/${ID}/invoice-settings`;
  const BASE = {
    instance_id: ID,
    connected: true,
    document_type_ids: [],
    only_open: true,
    fields: { paid: null, payment_method: null, amount: null, paid_on: null },
    document_types: [
      { id: 2, name: "Rechnung" },
      { id: 3, name: "Mahnung" },
    ],
    custom_fields: [
      { id: 7, name: "Bezahlt", data_type: "boolean" },
      { id: 9, name: "Betrag", data_type: "monetary" },
    ],
    updated_at: null,
  };

  function settingsApi(extra: Handlers = {}, settings: object = BASE) {
    return api(
      () => ({ encryption_available: true, instances: [] }),
      {
        [`GET ${ADMIN_URL}`]: () => json([ADMIN_INSTANCE]),
        [`GET ${SETTINGS_URL}`]: () => json(settings),
        ...extra,
      },
      ADMIN,
    );
  }

  it("saves document types, the open filter and fields", async () => {
    const requests = settingsApi({
      // A real save changes updated_at; the confirmation must stay visible anyway.
      [`PUT ${SETTINGS_URL}`]: () =>
        json({ ...BASE, document_type_ids: [2], updated_at: "2026-12-30T10:00:00Z" }),
    });
    await renderApp("/admin/invoices");
    const user = userEvent.setup();
    await user.click(await screen.findByLabelText("Rechnung"));
    await user.click(screen.getByLabelText("Fetch open invoices only"));
    await user.selectOptions(screen.getByLabelText("Paid"), "7");
    expect(screen.getByLabelText("Amount")).toHaveTextContent("Betrag (#9)");
    await user.click(screen.getByRole("button", { name: "Save settings" }));
    expect(await screen.findByText("Settings saved.")).toBeInTheDocument();
    const put = requests.find((r) => r.method === "PUT");
    expect(await put?.json()).toEqual({
      document_type_ids: [2],
      only_open: false,
      fields: { paid: 7, payment_method: null, amount: null, paid_on: null },
    });
  });

  it("creates a field and reports refusals", async () => {
    let status = 200;
    settingsApi({
      [`POST ${SETTINGS_URL}/fields/payment_method`]: () =>
        status === 200
          ? json({
              ...BASE,
              fields: { ...BASE.fields, payment_method: 42 },
              custom_fields: [
                ...BASE.custom_fields,
                { id: 42, name: "Zahlungsart", data_type: "select" },
              ],
            })
          : json({ detail: "permission_denied" }, 409),
      [`PUT ${SETTINGS_URL}`]: () => json({ detail: "wrong_field" }, 409),
    });
    await renderApp("/admin/invoices");
    const user = userEvent.setup();
    const buttons = await screen.findAllByRole("button", { name: "Create in Paperless" });
    await user.click(buttons[1] as HTMLElement);
    expect(await screen.findByText(/Field created in Paperless-ngx/)).toBeInTheDocument();
    expect(screen.getByLabelText("Payment method")).toHaveValue("42");
    status = 409;
    await user.click(buttons[1] as HTMLElement);
    expect(await screen.findByRole("alert")).toHaveTextContent("may not create custom fields");
    await user.click(screen.getByRole("button", { name: "Save settings" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("wrong type");
  });

  it("chooses a yes/no invoice field of any name, never creates it (0.10.0)", async () => {
    const withField = {
      ...BASE,
      custom_fields: [
        ...BASE.custom_fields,
        { id: 21, name: "Zahlungsaufforderung", data_type: "boolean" },
        { id: 22, name: "Notiz", data_type: "string" },
      ],
    };
    let answer: () => Response = () =>
      json({ ...withField, fields: { ...withField.fields, invoice: 21 } });
    const requests = settingsApi({ [`PUT ${SETTINGS_URL}`]: () => answer() }, withField);
    await renderApp("/admin/invoices");
    const user = userEvent.setup();
    const select = await screen.findByLabelText("Invoice field (yes/no)");
    expect(select).toHaveAccessibleDescription(/OR this field is yes/);
    // Only yes/no fields are offered; the text field is not.
    expect(
      within(select)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["– none –", "Bezahlt (#7)", "Zahlungsaufforderung (#21)"]);
    // Seven field roles, but only six can be created in Paperless-ngx.
    expect(screen.getAllByRole("button", { name: "Create in Paperless" })).toHaveLength(6);
    await user.selectOptions(select, "21");
    await user.click(screen.getByRole("button", { name: "Save settings" }));
    expect(await screen.findByText("Settings saved.")).toBeInTheDocument();
    const put = requests.find((r) => r.method === "PUT");
    expect(((await put?.json()) as { fields: { invoice: number } }).fields.invoice).toBe(21);

    answer = () => json({ detail: "same_field" }, 409);
    await user.click(screen.getByRole("button", { name: "Save settings" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("cannot be the same field");
  });

  it("warns about a deleted or retyped field", async () => {
    settingsApi(
      {},
      {
        ...BASE,
        fields: { ...BASE.fields, invoice: 21, amount: 9 },
        field_problems: { invoice: "missing", amount: "wrong_type" },
      },
    );
    await renderApp("/admin/invoices");
    expect(await screen.findByText(/#21\) is no longer visible/)).toBeInTheDocument();
    expect(screen.getByText(/invoices are recognised by document type only/)).toBeInTheDocument();
    expect(screen.getByText(/#9\) now has another type/)).toBeInTheDocument();
  });

  it("asks for an own connection first, and reports load errors", async () => {
    settingsApi({}, { ...BASE, connected: false });
    const view = await renderApp("/admin/invoices");
    expect(await screen.findByText(/Connect your own account/)).toBeInTheDocument();
    view.unmount();
    settingsApi({ [`GET ${SETTINGS_URL}`]: () => json({ detail: "x" }, 500) });
    await renderApp("/admin/invoices");
    expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
  });
});

describe("administration", () => {
  const ADMIN = { ...ALICE, role: "admin" } as const;
  const OTHER = { ...ADMIN_INSTANCE, id: "0190a000-0000-7000-8000-0000000000c2", name: "Büro" };

  it("chooses the instance for the invoice settings", async () => {
    const settings = (id: string) => ({
      instance_id: id,
      connected: id === ID,
      document_type_ids: [],
      only_open: true,
      fields: { paid: null, payment_method: null, amount: null, paid_on: null },
      document_types: [],
      custom_fields: [],
      updated_at: null,
    });
    api(
      () => ({ encryption_available: true, instances: [] }),
      {
        [`GET ${ADMIN_URL}`]: () => json([ADMIN_INSTANCE, OTHER]),
        [`GET ${ADMIN_URL}/${ID}/invoice-settings`]: () => json(settings(ID)),
        [`GET ${ADMIN_URL}/${OTHER.id}/invoice-settings`]: () => json(settings(OTHER.id)),
      },
      ADMIN,
    );
    await renderApp("/admin/invoices");
    const user = userEvent.setup();
    expect(await screen.findByText("No document types in Paperless-ngx.")).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Instance"), OTHER.id);
    expect(await screen.findByText(/Connect your own account/)).toBeInTheDocument();
  });

  it("explains a missing instance and redirects unknown sections", async () => {
    api(
      () => ({ encryption_available: true, instances: [] }),
      { [`GET ${ADMIN_URL}`]: () => json([]) },
      ADMIN,
    );
    const { router } = await renderApp("/admin/unknown");
    expect(await screen.findByRole("heading", { name: "Administration" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/admin/paperless");
    const sections = screen.getByRole("navigation", { name: "Administration sections" });
    await userEvent
      .setup()
      .click(within(sections).getByRole("link", { name: "Invoices and tasks" }));
    expect(await screen.findByText(/Add an instance under/)).toBeInTheDocument();
  });
});

describe("Paperless metadata", () => {
  it("shows counts and refreshes on request while polling", async () => {
    document.cookie = "digarta_csrf=csrf-123; path=/";
    let state = overview(CONNECTED);
    const requests = api(() => state, {
      [`POST ${INSTANCE_URL.replace("/connection", "/metadata/refresh")}`]: () => {
        state = overview({ ...CONNECTED, metadata: { ...CONNECTED.metadata, refreshing: true } });
        return json(state.instances[0]?.connection, 202);
      },
    });
    await renderApp("/paperless");
    expect(
      await screen.findByText(
        /12 correspondents, 8 document types, 30 tags, 3 custom fields\. As of/,
      ),
    ).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Update now" }));
    expect(await screen.findByText("Loading metadata from Paperless-ngx…")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Update now" })).toBeDisabled();
    const post = requests.find((r) => r.url.endsWith("/metadata/refresh"));
    expect(post?.headers.get(CSRF_HEADER)).toBe("csrf-123");

    state = overview({
      ...CONNECTED,
      metadata: { ...CONNECTED.metadata, counts: { ...CONNECTED.metadata.counts, tags: 31 } },
    });
    expect(await screen.findByText(/31 tags/, {}, { timeout: 5000 })).toBeInTheDocument();
  });

  it("shows a missing cache, a pending first load and a failed update", async () => {
    let state = overview({ ...CONNECTED, metadata: NO_METADATA });
    api(() => state);
    const { queryClient } = await renderApp("/paperless");
    expect(await screen.findByText("Not loaded yet.")).toBeInTheDocument();

    state = overview({ ...CONNECTED, metadata: { ...NO_METADATA, refreshing: true } });
    await queryClient.invalidateQueries();
    expect(await screen.findByText("Loading metadata from Paperless-ngx…")).toBeInTheDocument();
    expect(screen.queryByText("Not loaded yet.")).not.toBeInTheDocument();

    state = overview({
      ...CONNECTED,
      metadata: { ...CONNECTED.metadata, error: "token_rejected" },
    });
    await queryClient.invalidateQueries();
    expect(
      await screen.findByText(/Last update failed: Paperless-ngx rejected the token/),
    ).toBeInTheDocument();
  });

  it.each([
    [429, { detail: "x" }, { "Retry-After": "90" }, "about 2 min"],
    [503, { detail: "encryption_unavailable" }, {}, "no encryption key"],
    [500, { detail: "x" }, {}, "Something went wrong"],
  ])("explains a refused update (%i)", async (status, body, headers, message) => {
    api(() => overview(CONNECTED), {
      [`POST ${INSTANCE_URL.replace("/connection", "/metadata/refresh")}`]: () =>
        json(body, status, headers),
    });
    await renderApp("/paperless");
    await userEvent.setup().click(await screen.findByRole("button", { name: "Update now" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });

  it("reports a network failure", async () => {
    api(() => overview(CONNECTED), {
      [`POST ${INSTANCE_URL.replace("/connection", "/metadata/refresh")}`]: () => {
        throw new Error("offline");
      },
    });
    await renderApp("/paperless");
    await userEvent.setup().click(await screen.findByRole("button", { name: "Update now" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong");
  });
});
