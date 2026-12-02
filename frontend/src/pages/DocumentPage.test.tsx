import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { DocumentInfo } from "@/api/client";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

const pdfMock = vi.hoisted(() => ({
  loadPdf: vi.fn(),
  render: vi.fn(),
  destroy: vi.fn(() => Promise.resolve()),
}));

vi.mock("@/lib/pdf", () => ({ loadPdf: pdfMock.loadPdf }));

const ID = "0190a000-0000-7000-8000-000000000042";

function doc(overrides: Partial<DocumentInfo> = {}): DocumentInfo {
  return {
    id: ID,
    filename: "rechnung.pdf",
    kind: "pdf",
    state: "READY_FOR_ANALYSIS",
    size_bytes: 2048,
    sha256: "a".repeat(64),
    source: "web",
    created_at: "2026-12-02T09:00:00Z",
    updated_at: "2026-12-02T09:00:00Z",
    ...overrides,
  };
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

function loadsPdf(pages = 2) {
  pdfMock.loadPdf.mockImplementation(() =>
    Promise.resolve({ promise: Promise.resolve(fakePdf(pages)), destroy: pdfMock.destroy }),
  );
}

function api(document: DocumentInfo | number, texts: unknown = []) {
  return mockApi({
    "GET /api/v1/auth/me": () => json(ALICE),
    "GET /api/v1/meta": () => json(META),
    [`GET /api/v1/documents/${ID}`]: () =>
      typeof document === "number" ? json({ detail: "x" }, document) : json(document),
    [`GET /api/v1/documents/${ID}/texts`]: () => json(texts),
  });
}

beforeEach(() => {
  pdfMock.loadPdf.mockReset();
  pdfMock.render.mockReset();
  pdfMock.destroy.mockClear();
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
    {} as CanvasRenderingContext2D,
  );
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("document page", () => {
  it("shows the preview pages and the text per page", async () => {
    loadsPdf(2);
    api(doc(), [
      { page: 1, source: "native", text: "Erste Seite Text" },
      { page: 2, source: "ocr", text: "Zweite Seite erkannt" },
    ]);
    const { unmount } = await renderApp(`/documents/${ID}`);
    expect(await screen.findByRole("heading", { name: "rechnung.pdf" })).toBeInTheDocument();
    expect(await screen.findByText("2 pages")).toBeInTheDocument();
    await waitFor(() => {
      expect(pdfMock.render).toHaveBeenCalledTimes(2);
    });
    expect(pdfMock.loadPdf).toHaveBeenCalledWith(`/api/v1/documents/${ID}/preview`);
    expect(screen.getAllByRole("figure")).toHaveLength(2);
    expect(await screen.findByText("Zweite Seite erkannt")).toBeInTheDocument();
    expect(screen.getByText("text recognition")).toBeInTheDocument(); // OCR marker on page 2
    unmount();
    expect(pdfMock.destroy).toHaveBeenCalled();
  });

  it("zooms in and out within the limits", async () => {
    loadsPdf(1);
    api(doc());
    await renderApp(`/documents/${ID}`);
    const user = userEvent.setup();
    expect(await screen.findByText("100 %")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    expect(screen.getByText("125 %")).toBeInTheDocument();
    for (let i = 0; i < 6; i += 1) {
      await user.click(screen.getByRole("button", { name: "Zoom out" })).catch(() => undefined);
    }
    expect(screen.getByText("50 %")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Zoom out" })).toBeDisabled();
    await waitFor(() => {
      expect(pdfMock.render.mock.calls.length).toBeGreaterThan(1); // re-rendered per zoom step
    });
  });

  it("reports a preview that cannot be displayed", async () => {
    pdfMock.loadPdf.mockRejectedValue(new Error("broken"));
    api(doc());
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText("The preview could not be displayed.")).toBeInTheDocument();
  });

  it("explains processing documents and polls them", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let calls = 0;
      mockApi({
        "GET /api/v1/auth/me": () => json(ALICE),
        "GET /api/v1/meta": () => json(META),
        [`GET /api/v1/documents/${ID}`]: () => {
          calls += 1;
          return json(doc({ kind: "eml", filename: "mail.eml", state: "OCR_PROCESSING" }));
        },
      });
      await renderApp(`/documents/${ID}`);
      expect(
        await screen.findByText("The preview is available once processing has finished."),
      ).toBeInTheDocument();
      expect(screen.getAllByText("The document is still being processed.")).toHaveLength(2);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5000);
      });
      expect(calls).toBeGreaterThan(1);
      expect(pdfMock.loadPdf).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows failures, links child documents to their e-mail and lists e-mail attachments", async () => {
    loadsPdf(1);
    mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      [`GET /api/v1/documents/${ID}`]: () =>
        json(
          doc({ state: "FAILED", failed_stage: "ocr", error_code: "pdf_invalid", parent_id: "p" }),
        ),
      [`GET /api/v1/documents/${ID}/texts`]: () => json([]),
    });
    const view = await renderApp(`/documents/${ID}`);
    expect(await screen.findByRole("alert")).toHaveTextContent("damaged");
    expect(screen.getByRole("link", { name: "Open the e-mail" })).toHaveAttribute(
      "href",
      "/documents/p",
    );
    expect(await screen.findByText("No text was found in this document.")).toBeInTheDocument();
    view.unmount();

    loadsPdf(1);
    mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      [`GET /api/v1/documents/${ID}`]: () => json(doc({ kind: "eml", filename: "mail.eml" })),
      [`GET /api/v1/documents/${ID}/texts`]: () => json([]),
      [`GET /api/v1/documents/${ID}/attachments`]: () => json([]),
    });
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText("This e-mail has no attachments.")).toBeInTheDocument();
  });

  it.each([
    [404, "Document not found"],
    [422, "Document not found"],
    [500, "The document could not be loaded."],
  ])("handles status %i", async (status, message) => {
    api(status);
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText(message)).toBeInTheDocument();
  });

  it("reports text that cannot be loaded", async () => {
    loadsPdf(1);
    mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      [`GET /api/v1/documents/${ID}`]: () => json(doc()),
      [`GET /api/v1/documents/${ID}/texts`]: () => json({ detail: "x" }, 500),
    });
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText("The text could not be loaded.")).toBeInTheDocument();
  });

  it("is reached from the documents list", async () => {
    loadsPdf(1);
    mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      "GET /api/v1/documents": () => json({ items: [doc()], next_before: null }),
      [`GET /api/v1/documents/${ID}`]: () => json(doc()),
      [`GET /api/v1/documents/${ID}/texts`]: () => json([]),
    });
    const { router } = await renderApp("/");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("link", { name: "rechnung.pdf" }));
    expect(router.state.location.pathname).toBe(`/documents/${ID}`);
    await user.click(await screen.findByRole("link", { name: "Back to documents" }));
    expect(router.state.location.pathname).toBe("/");
  });
});

describe("lazy page rendering", () => {
  it("renders a page only when it scrolls into view", async () => {
    const observed: { callback: IntersectionObserverCallback; disconnect: () => void }[] = [];
    class FakeObserver {
      constructor(public callback: IntersectionObserverCallback) {
        observed.push({ callback, disconnect: () => undefined });
      }
      observe() {
        return undefined;
      }
      disconnect() {
        return undefined;
      }
    }
    vi.stubGlobal("IntersectionObserver", FakeObserver);
    try {
      loadsPdf(3);
      api(doc());
      await renderApp(`/documents/${ID}`);
      expect(await screen.findByText("3 pages")).toBeInTheDocument();
      expect(pdfMock.render).not.toHaveBeenCalled();
      act(() => {
        observed[1]?.callback(
          [{ isIntersecting: true } as IntersectionObserverEntry],
          {} as IntersectionObserver,
        );
      });
      await waitFor(() => {
        expect(pdfMock.render).toHaveBeenCalledTimes(1);
      });
      expect(pdfMock.render.mock.calls[0]?.[0]).toBe(2);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
