import { fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import { toMonetary, type InvoiceDetail } from "@/api/invoices";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

const HOME = "0190a000-0000-7000-8000-0000000000c1";
const URL = `/api/v1/invoices/${HOME}/1`;

const DETAIL: InvoiceDetail = {
  instance_id: HOME,
  instance_name: "Heim",
  paperless_id: 1,
  paperless_url: "http://paperless/documents/1/details",
  title: "Rechnung 1",
  modified: "2026-12-01T10:00:00Z",
  correspondent: 1,
  custom_fields: [
    { field: 7, value: false },
    { field: 8, value: "o1" },
    { field: 11, value: "alt" },
    { field: 12, value: 3 },
  ],
  invoice_fields: { paid: 7, payment_method: 8, amount: 9, paid_on: 10 },
  field_definitions: [
    { id: 7, name: "Bezahlt", data_type: "boolean", options: [] },
    {
      id: 8,
      name: "Zahlungsart",
      data_type: "select",
      options: [
        { id: "o1", label: "Bar" },
        { id: "o2", label: "Karte" },
      ],
    },
    { id: 9, name: "Betrag", data_type: "monetary", options: [] },
    { id: 10, name: "Bezahlt am", data_type: "date", options: [] },
    { id: 11, name: "Notiz", data_type: "string", options: [] },
    { id: 12, name: "Anzahl", data_type: "integer", options: [] },
  ],
  single_instance: false,
  correspondents: [
    { id: 1, name: "Musterbank AG" },
    { id: 5, name: "Stadtwerke" },
  ],
};

function api(
  extra: Parameters<typeof mockApi>[0] = {},
  detail: () => Response = () => json(DETAIL),
) {
  return mockApi({
    "GET /api/v1/auth/me": () => json(ALICE),
    "GET /api/v1/meta": () => json(META),
    [`GET ${URL}`]: detail,
    "GET /api/v1/invoices": () => json({ items: [], syncs: [] }),
    ...extra,
  });
}

beforeEach(() => {
  document.cookie = "digarta_csrf=csrf-123; path=/";
});

describe("invoice edit page", () => {
  it("edits the invoice fields and other fields and saves", async () => {
    const requests = api({ [`PUT ${URL}`]: () => json(DETAIL) });
    const { router } = await renderApp(`/invoices/${HOME}/1`);
    const user = userEvent.setup();
    expect(await screen.findByRole("heading", { name: "Rechnung 1" })).toBeInTheDocument();
    expect(screen.getByText("Other fields")).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Correspondent"), "5");
    await user.selectOptions(screen.getByLabelText("Paid"), "yes");
    await user.selectOptions(screen.getByLabelText("Payment method"), "o2");
    const amount = screen.getByLabelText("Amount");
    await user.type(amount, "12,5");
    fireEvent.blur(amount);
    const paidOn = screen.getByLabelText("Paid on");
    fireEvent.blur(paidOn, { target: { value: "2026-12-03" } });
    const note = screen.getByLabelText("Notiz");
    await user.clear(note);
    await user.type(note, "neu");
    fireEvent.blur(note);
    const count = screen.getByLabelText("Anzahl");
    await user.clear(count);
    await user.type(count, "4");
    fireEvent.blur(count);
    await user.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByText(/Invoices|No invoices|an administrator/);
    expect(router.state.location.pathname).toBe("/invoices");
    const put = requests.find((r) => r.method === "PUT");
    expect(await put?.json()).toEqual({
      modified: "2026-12-01T10:00:00Z",
      correspondent: 5,
      custom_fields: [
        { field: 7, value: true },
        { field: 8, value: "o2" },
        { field: 9, value: "EUR12.50" },
        { field: 10, value: "2026-12-03" },
        { field: 11, value: "neu" },
        { field: 12, value: 4 },
      ],
    });
  });

  it("reports a conflict with reload, and invalid values", async () => {
    let answer = () => json({ detail: "conflict" }, 409);
    const requests = api({ [`PUT ${URL}`]: () => answer() });
    await renderApp(`/invoices/${HOME}/1`);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "changed in Paperless-ngx meanwhile",
    );
    await user.click(screen.getByRole("button", { name: "Reload" }));
    expect(
      requests.filter((r) => r.method === "GET" && r.url.endsWith("/1")).length,
    ).toBeGreaterThan(1);
    answer = () =>
      json(
        {
          detail: {
            code: "invalid_metadata",
            errors: [{ field: "custom_fields[0].value", code: "invalid_amount" }],
          },
        },
        409,
      );
    await user.click(await screen.findByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Some values are not valid");
    answer = () => json({ detail: "rejected" }, 409);
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("refused the values");
  });

  it("cancels, and explains a missing invoice", async () => {
    api();
    const { router, unmount } = await renderApp(`/invoices/${HOME}/1`);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Cancel" }));
    expect(router.state.location.pathname).toBe("/invoices");
    unmount();
    api({}, () => json({ detail: "invoice not found" }, 404));
    await renderApp(`/invoices/${HOME}/1`);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "not (or no longer) among your invoices",
    );
  });

  it("converts amounts", () => {
    expect(toMonetary("12,5")).toBe("EUR12.50");
    expect(toMonetary("CHF3.10")).toBe("CHF3.10");
    expect(toMonetary(" ")).toBeNull();
    expect(toMonetary("abc")).toBe("abc");
  });
});
