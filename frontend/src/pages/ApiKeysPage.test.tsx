import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ApiKeyInfo, CreatedApiKey } from "@/api/client";
import { CSRF_HEADER } from "@/api/csrf";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

const KEY_ID = "0190a000-0000-7000-8000-0000000000aa";

const ACTIVE: ApiKeyInfo = {
  id: KEY_ID,
  name: "iPhone",
  prefix: "abcdefgh2345",
  scopes: ["upload"],
  status: "active",
  created_at: "2026-12-01T09:00:00Z",
  expires_at: "2027-12-01T09:00:00Z",
  last_used_at: null,
  revoked_at: null,
};

const CREATED: CreatedApiKey = {
  ...ACTIVE,
  id: "0190a000-0000-7000-8000-0000000000bb",
  name: "Mac",
  prefix: "zyxwvuts7654",
  key: `dgk_zyxwvuts7654_${"S".repeat(43)}`,
};

type Handlers = Parameters<typeof mockApi>[0];

function signedInApi(keys: () => ApiKeyInfo[], extra: Handlers = {}) {
  return mockApi({
    "GET /api/v1/auth/me": () => json(ALICE),
    "GET /api/v1/meta": () => json(META),
    "GET /api/v1/api-keys": () => json(keys()),
    ...extra,
  });
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("API keys page", () => {
  it("is reachable from the navigation and lists keys without the secret", async () => {
    signedInApi(() => [ACTIVE, { ...ACTIVE, id: "x", name: "Old", status: "revoked" }]);
    const { router } = await renderApp("/");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("link", { name: "API keys" }));
    expect(router.state.location.pathname).toBe("/api-keys");
    const rows = await screen.findAllByRole("row");
    expect(rows).toHaveLength(3);
    const active = within(rows[1] as HTMLElement);
    expect(active.getByText("iPhone")).toBeInTheDocument();
    expect(active.getByText("dgk_abcdefgh2345_…")).toBeInTheDocument();
    expect(active.getByText("Not used yet")).toBeInTheDocument();
    expect(active.getByText("Active")).toBeInTheDocument();
    expect(active.getByRole("button", { name: "Revoke" })).toBeInTheDocument();
    const revoked = within(rows[2] as HTMLElement);
    expect(revoked.getByText("Revoked")).toBeInTheDocument();
    expect(revoked.queryByRole("button")).not.toBeInTheDocument();
  });

  it("shows an empty state", async () => {
    signedInApi(() => []);
    await renderApp("/api-keys");
    expect(await screen.findByText("You have no API keys yet.")).toBeInTheDocument();
  });

  it("shows an error when keys cannot be loaded", async () => {
    mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      "GET /api/v1/api-keys": () => json({ detail: "boom" }, 500),
    });
    await renderApp("/api-keys");
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  });

  it("creates a key with CSRF token and shows it exactly once", async () => {
    document.cookie = "digarta_csrf=csrf-123; path=/";
    let keys: ApiKeyInfo[] = [];
    const requests = signedInApi(() => keys, {
      "POST /api/v1/api-keys": () => {
        keys = [CREATED];
        return json(CREATED, 201);
      },
    });
    await renderApp("/api-keys");
    const user = userEvent.setup(); // installs a clipboard stub
    const writeText = vi.spyOn(navigator.clipboard, "writeText");
    await user.type(await screen.findByLabelText("Name"), "  Mac ");
    await user.selectOptions(screen.getByLabelText("Expires"), "never");
    await user.click(screen.getByLabelText("May delete own documents"));
    await user.click(screen.getByRole("button", { name: "Create key" }));

    const field = await screen.findByLabelText("New API key");
    expect(field).toHaveValue(CREATED.key);
    const post = requests.find((r) => r.method === "POST");
    expect(post?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    expect(await post?.json()).toEqual({
      name: "Mac",
      expires_in_days: null,
      scopes: ["upload", "delete"],
    });
    expect(await screen.findByText("dgk_zyxwvuts7654_…")).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toHaveValue("");

    await user.click(screen.getByRole("button", { name: "Copy" }));
    expect(writeText).toHaveBeenCalledWith(CREATED.key);
    expect(await screen.findByRole("status")).toHaveTextContent("copied");

    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.queryByLabelText("New API key")).not.toBeInTheDocument();
    expect(screen.queryByDisplayValue(CREATED.key)).not.toBeInTheDocument();
  });

  it("reports when copying fails", async () => {
    signedInApi(() => [], { "POST /api/v1/api-keys": () => json(CREATED, 201) });
    await renderApp("/api-keys");
    const user = userEvent.setup();
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("denied"));
    await user.type(await screen.findByLabelText("Name"), "Mac");
    await user.click(screen.getByRole("button", { name: "Create key" }));
    await user.click(await screen.findByRole("button", { name: "Copy" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Copying failed");
  });

  it("validates the name without calling the API", async () => {
    const requests = signedInApi(() => []);
    await renderApp("/api-keys");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Create key" }));
    expect(await screen.findByText("Please enter a name.")).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toHaveAttribute("aria-invalid", "true");
    expect(requests.some((r) => r.method === "POST")).toBe(false);
  });

  it.each([
    [409, "maximum number of active keys"],
    [500, "could not be created"],
  ])("shows a message when creation fails with %i", async (status, message) => {
    signedInApi(() => [], { "POST /api/v1/api-keys": () => json({ detail: "x" }, status) });
    await renderApp("/api-keys");
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Name"), "Mac");
    await user.click(screen.getByRole("button", { name: "Create key" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });

  it("shows a message when the server is unreachable", async () => {
    signedInApi(() => [], {
      "POST /api/v1/api-keys": () => {
        throw new TypeError("network down");
      },
    });
    await renderApp("/api-keys");
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Name"), "Mac");
    await user.click(screen.getByRole("button", { name: "Create key" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be created");
  });

  it("revokes a key only after confirmation", async () => {
    document.cookie = "digarta_csrf=csrf-123; path=/";
    let keys: ApiKeyInfo[] = [ACTIVE];
    const requests = signedInApi(() => keys, {
      [`DELETE /api/v1/api-keys/${KEY_ID}`]: () => {
        keys = [{ ...ACTIVE, status: "revoked", revoked_at: "2026-12-02T09:00:00Z" }];
        return new Response(null, { status: 204 });
      },
    });
    await renderApp("/api-keys");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Revoke" }));
    expect(screen.getByText(/Revoke "iPhone"\?/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(requests.some((r) => r.method === "DELETE")).toBe(false);

    await user.click(screen.getByRole("button", { name: "Revoke" }));
    await user.click(screen.getByRole("button", { name: "Revoke now" }));
    expect(await screen.findByText("Revoked")).toBeInTheDocument();
    const revoke = requests.find((r) => r.method === "DELETE");
    expect(revoke?.headers.get(CSRF_HEADER)).toBe("csrf-123");
  });

  it.each([
    ["an error status", () => json({ detail: "x" }, 404)],
    [
      "a network error",
      () => {
        throw new TypeError("network down");
      },
    ],
  ])("reports a failed revocation (%s)", async (_label, handler) => {
    signedInApi(() => [ACTIVE], { [`DELETE /api/v1/api-keys/${KEY_ID}`]: handler });
    await renderApp("/api-keys");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Revoke" }));
    await user.click(screen.getByRole("button", { name: "Revoke now" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be revoked");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Revoke now" })).toBeEnabled();
    });
  });

  it("is protected", async () => {
    mockApi({
      "GET /api/v1/auth/me": () => json({ detail: "no" }, 401),
      "GET /api/v1/meta": () => json(META),
    });
    const { router } = await renderApp("/api-keys");
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/login");
    });
  });
});
