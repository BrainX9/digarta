import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

const EMPTY_LIST = {
  items: [],
  total: 0,
  page: 1,
  page_size: 25,
  syncs: [],
  correspondents: [],
  document_types: [],
  open_totals: [],
  open_without_amount: 0,
  show_invoices: false,
};

function api() {
  return mockApi({
    "GET /api/v1/auth/me": () => json(ALICE),
    "GET /api/v1/meta": () => json(META),
    "GET /api/v1/tasks": () => json(EMPTY_LIST),
    "GET /api/v1/invoices": () => json(EMPTY_LIST),
    "GET /api/v1/invoices/view": () =>
      json({ columns: ["title"], is_default: true, default_columns: ["title"], available: [] }),
  });
}

describe("page width (0.9.0)", () => {
  it.each(["/tasks", "/invoices"])("uses the wide container on %s", async (path) => {
    api();
    await renderApp(path);
    const main = await screen.findByRole("main");
    expect(main).toHaveClass("max-w-[120rem]");
    expect(main).not.toHaveClass("max-w-5xl");
    expect(screen.getByRole("contentinfo").firstElementChild).toHaveClass("max-w-[120rem]");
  });

  it("keeps the narrow container on other pages", async () => {
    api();
    await renderApp("/");
    const main = await screen.findByRole("main");
    expect(main).toHaveClass("max-w-5xl");
    expect(main).not.toHaveClass("max-w-[120rem]");
  });

  it("lets the main navigation wrap on narrow screens", async () => {
    api();
    await renderApp("/");
    expect(await screen.findByRole("navigation", { name: "Main navigation" })).toHaveClass(
      "flex-wrap",
    );
  });
});
