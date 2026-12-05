import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { CSRF_HEADER } from "@/api/csrf";
import { insecureOrigin } from "@/pages/LoginPage";
import { LANGUAGE_STORAGE_KEY } from "@/i18n";
import { ALICE, anonymousApi, json, META, mockApi, renderApp } from "@/test/render";

async function fillLogin(username = "alice", password = "correct horse battery") {
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText("Username"), username);
  await user.type(screen.getByLabelText("Password"), password);
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  return user;
}

describe("authentication", () => {
  it("redirects to the login page without a session", async () => {
    anonymousApi();
    const { router } = await renderApp("/");
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/login");
  });

  it("signs in and shows the current user", async () => {
    const requests = anonymousApi({ "POST /api/v1/auth/login": () => json(ALICE) });
    const { router } = await renderApp("/login");
    await fillLogin();
    expect(await screen.findByText("Signed in as Alice Example")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Documents" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/");
    const login = requests.find((r) => r.method === "POST");
    expect(await login?.json()).toEqual({ username: "alice", password: "correct horse battery" });
  });

  it("returns to the originally requested page", async () => {
    anonymousApi({ "POST /api/v1/auth/login": () => json(ALICE) });
    const { router } = await renderApp("/login", { from: "/somewhere" });
    await fillLogin();
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/somewhere");
    });
  });

  it("ignores redirect targets outside the app", async () => {
    anonymousApi({ "POST /api/v1/auth/login": () => json(ALICE) });
    const { router } = await renderApp("/login", { from: "//evil.example" });
    await fillLogin();
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/");
    });
  });

  it("shows an error for wrong credentials", async () => {
    anonymousApi({ "POST /api/v1/auth/login": () => json({ detail: "invalid" }, 401) });
    await renderApp("/login");
    await fillLogin("alice", "wrong");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Username or password is incorrect.",
    );
  });

  it("shows the waiting time when throttled", async () => {
    anonymousApi({
      "POST /api/v1/auth/login": () => json({ detail: "too many" }, 429, { "Retry-After": "90" }),
    });
    await renderApp("/login");
    await fillLogin();
    expect(await screen.findByRole("alert")).toHaveTextContent("try again in 2 minutes");
  });

  it("shows a generic error when the server is unreachable", async () => {
    anonymousApi({
      "POST /api/v1/auth/login": () => {
        throw new TypeError("network down");
      },
    });
    await renderApp("/login");
    await fillLogin();
    expect(await screen.findByRole("alert")).toHaveTextContent("Sign-in is currently not possible");
  });

  it("validates required fields without calling the API", async () => {
    const requests = anonymousApi();
    await renderApp("/login");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("Please enter your username.")).toBeInTheDocument();
    expect(screen.getByText("Please enter your password.")).toBeInTheDocument();
    expect(screen.getByLabelText("Username")).toHaveAttribute("aria-invalid", "true");
    expect(requests.some((r) => r.method === "POST")).toBe(false);
  });

  it("signs out with the CSRF token and returns to the login page", async () => {
    document.cookie = "digarta_csrf=csrf-123; path=/";
    const requests = mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      "POST /api/v1/auth/logout": () => new Response(null, { status: 204 }),
    });
    const { router } = await renderApp("/");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/login");
    const logout = requests.find((r) => r.method === "POST");
    expect(logout?.headers.get(CSRF_HEADER)).toBe("csrf-123");
  });

  it("sends a signed-in user away from the login page", async () => {
    mockApi({ "GET /api/v1/auth/me": () => json(ALICE), "GET /api/v1/meta": () => json(META) });
    const { router } = await renderApp("/login");
    expect(await screen.findByText("Signed in as Alice Example")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/");
  });

  it("protects unknown paths as well", async () => {
    anonymousApi();
    const { router } = await renderApp("/does/not/exist");
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/login");
    });
  });
});

describe("layout", () => {
  it("shows version and source link in the footer (FR-55)", async () => {
    anonymousApi();
    await renderApp("/login");
    expect(await screen.findByText("Version 0.1.0")).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "Source code (AGPL-3.0)" });
    expect(link).toHaveAttribute("href", META.source_url);
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("shows admins a newer release in the footer", async () => {
    const update = (available: boolean) => ({
      enabled: true,
      current: "0.3.0",
      latest: available ? "0.4.0" : "0.3.0",
      update_available: available,
      release_url: available ? "https://github.com/BrainX9/digarta/releases/tag/v0.4.0" : null,
      checked_at: "2026-12-05T09:00:00Z",
    });
    const requests = mockApi({
      "GET /api/v1/auth/me": () => json({ ...ALICE, role: "admin" }),
      "GET /api/v1/meta": () => json(META),
      "GET /api/v1/admin/update": () => json(update(true)),
      "GET /api/v1/documents": () => json({ items: [], next_cursor: null }),
    });
    const view = await renderApp("/");
    const link = await screen.findByRole("link", {
      name: "Update available: 0.4.0 (release notes)",
    });
    expect(link).toHaveAttribute("href", "https://github.com/BrainX9/digarta/releases/tag/v0.4.0");
    view.unmount();

    mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      "GET /api/v1/admin/update": () => json(update(true)),
      "GET /api/v1/documents": () => json({ items: [], next_cursor: null }),
    });
    await renderApp("/");
    expect(await screen.findByText("Version 0.1.0")).toBeInTheDocument();
    expect(screen.queryByText(/Update available/)).not.toBeInTheDocument();
    expect(requests.filter((r) => r.url.includes("/admin/update"))).toHaveLength(1);
  });

  it("shows nothing when the update check fails", async () => {
    mockApi({
      "GET /api/v1/auth/me": () => json({ ...ALICE, role: "admin" }),
      "GET /api/v1/meta": () => json(META),
      "GET /api/v1/admin/update": () => json({ detail: "x" }, 500),
      "GET /api/v1/documents": () => json({ items: [], next_cursor: null }),
    });
    await renderApp("/");
    expect(await screen.findByText("Version 0.1.0")).toBeInTheDocument();
    expect(screen.queryByText(/Update available/)).not.toBeInTheDocument();
  });

  it("switches the language and remembers the choice", async () => {
    anonymousApi();
    await renderApp("/login");
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText("Language"), "de");
    expect(await screen.findByRole("heading", { name: "Anmelden" })).toBeInTheDocument();
    expect(screen.getByLabelText("Benutzername")).toBeInTheDocument();
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe("de");
    expect(document.documentElement.lang).toBe("de");
  });
});

describe("HTTPS hint", () => {
  it("warns only for plain HTTP on another host", () => {
    expect(insecureOrigin({ protocol: "http:", hostname: "192.168.2.2" })).toBe(true);
    expect(insecureOrigin({ protocol: "https:", hostname: "digarta.example.org" })).toBe(false);
    expect(insecureOrigin({ protocol: "http:", hostname: "localhost" })).toBe(false);
  });
});
