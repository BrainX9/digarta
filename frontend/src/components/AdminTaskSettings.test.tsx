import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

const ADMIN = { ...ALICE, role: "admin" } as const;
const SETTINGS = "/api/v1/admin/settings/tasks";

beforeEach(() => {
  document.cookie = "digarta_csrf=csrf-123; path=/";
});

function api(put: (preview: string) => Response) {
  let preview = "thumbnail";
  return mockApi({
    "GET /api/v1/auth/me": () => json(ADMIN),
    "GET /api/v1/meta": () => json(META),
    "GET /api/v1/admin/paperless-instances": () => json([]),
    [`GET ${SETTINGS}`]: () => json({ preview }),
    [`PUT ${SETTINGS}`]: async (request: Request) => {
      const body = (await request.json()) as { preview: string };
      const response = put(body.preview);
      if (response.ok) preview = body.preview;
      return response;
    },
  });
}

describe("task settings (admin)", () => {
  it("switches the preview to a link only", async () => {
    const requests = api((preview) => json({ preview }));
    await renderApp("/admin/invoices");
    const thumbnail = await screen.findByRole("radio", { name: /Thumbnail/ });
    expect(thumbnail).toBeChecked();
    await userEvent
      .setup()
      .click(screen.getByRole("radio", { name: /Link to Paperless-ngx only/ }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
    expect(screen.getByRole("radio", { name: /Link to Paperless-ngx only/ })).toBeChecked();
    expect(requests.some((r) => r.method === "PUT" && r.url.endsWith(SETTINGS))).toBe(true);
  });

  it("reports a refused change", async () => {
    api(() => json({ detail: "x" }, 500));
    await renderApp("/admin/invoices");
    await userEvent
      .setup()
      .click(await screen.findByRole("radio", { name: /Link to Paperless-ngx only/ }));
    expect(await screen.findByText("The setting could not be saved.")).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Thumbnail/ })).toBeChecked();
  });
});
