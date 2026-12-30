import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { toMonetary, type InvoiceDetail } from "@/api/invoices";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

const pdfMock = vi.hoisted(() => ({
  loadPdf: vi.fn(),
  render: vi.fn(),
  destroy: vi.fn(() => Promise.resolve()),
}));

vi.mock("@/lib/pdf", () => ({ loadPdf: pdfMock.loadPdf }));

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
  preview: "thumbnail",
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

function fakePdf(pages: number) {
  return {
    numPages: pages,
    getPage: (number: number) =>
      Promise.resolve({
        getViewport: ({ scale }: { scale: number }) => ({
          width: 600 * scale,
          height: 800 * scale,
        }),
        render: (options: unknown) => {
          pdfMock.render(number, options);
          return { promise: Promise.resolve(), cancel: vi.fn() };
        },
      }),
  };
}

function loadsPdf(pages = 3) {
  pdfMock.loadPdf.mockImplementation(() =>
    Promise.resolve({ promise: Promise.resolve(fakePdf(pages)), destroy: pdfMock.destroy }),
  );
}

function failsWith(status: number) {
  pdfMock.loadPdf.mockImplementation(() =>
    Promise.resolve({
      promise: Promise.reject(Object.assign(new Error("Unexpected server response"), { status })),
      destroy: pdfMock.destroy,
    }),
  );
}

beforeEach(() => {
  document.cookie = "digarta_csrf=csrf-123; path=/";
  pdfMock.loadPdf.mockReset();
  pdfMock.render.mockReset();
  loadsPdf();
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
    {} as CanvasRenderingContext2D,
  );
});

afterEach(() => {
  vi.restoreAllMocks();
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

describe("invoice document (0.10.0)", () => {
  const DOCUMENT_URL = `/api/v1/invoices/${HOME}/1/document`;

  it("shows every page of the document next to the invoice, loaded once", async () => {
    api();
    await renderApp(`/invoices/${HOME}/1`);
    expect(await screen.findByRole("heading", { name: "Rechnung 1" })).toBeInTheDocument();
    const card = screen.getByRole("region", { name: "Document" });
    expect(await within(card).findByText("3 pages")).toBeInTheDocument();
    expect(within(card).getAllByRole("figure")).toHaveLength(3);
    expect(pdfMock.loadPdf).toHaveBeenCalledTimes(1);
    expect(pdfMock.loadPdf).toHaveBeenCalledWith(DOCUMENT_URL);
    expect(within(card).getByRole("link", { name: "Open in Paperless-ngx" })).toHaveAttribute(
      "href",
      DETAIL.paperless_url,
    );
    expect(within(card).getByRole("button", { name: "Zoom in" })).toBeInTheDocument();
    // The invoice stays editable next to it.
    expect(screen.getByLabelText("Paid")).toBeInTheDocument();
  });

  it.each([
    [415, /has no PDF of this document/],
    [404, /not available/],
    [409, /could not be loaded/],
  ])("explains a failed load (%s) and keeps the invoice usable", async (status, text) => {
    failsWith(status);
    api();
    await renderApp(`/invoices/${HOME}/1`);
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
    expect(screen.getByLabelText("Paid")).toBeInTheDocument();
  });

  it("shows only a link when admins turned previews off", async () => {
    api({}, () => json({ ...DETAIL, preview: "link" }));
    await renderApp(`/invoices/${HOME}/1`);
    expect(await screen.findByText(/Admins turned the preview off/)).toBeInTheDocument();
    expect(pdfMock.loadPdf).not.toHaveBeenCalled();
  });

  it("opens the document in full screen where the browser can", async () => {
    Object.defineProperty(document, "fullscreenEnabled", { configurable: true, value: true });
    const request = vi.fn(() => Promise.resolve());
    HTMLElement.prototype.requestFullscreen = request;
    try {
      api();
      await renderApp(`/invoices/${HOME}/1`);
      const user = userEvent.setup();
      await user.click(await screen.findByRole("button", { name: "Full screen" }));
      expect(request).toHaveBeenCalledTimes(1);
    } finally {
      Object.defineProperty(document, "fullscreenEnabled", { configurable: true, value: false });
    }
  });
});
