import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { DocumentInfo, DocumentState } from "@/api/client";
import { CSRF_HEADER } from "@/api/csrf";
import openapi from "@/api/openapi.json";
import { UPLOAD_PATH } from "@/api/upload";
import de from "@/locales/de.json";
import en from "@/locales/en.json";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

function doc(index: number, overrides: Partial<DocumentInfo> = {}): DocumentInfo {
  return {
    id: `0190a000-0000-7000-8000-${String(index).padStart(12, "0")}`,
    filename: `scan-${String(index)}.pdf`,
    kind: "pdf",
    state: "RECEIVED",
    size_bytes: 1536,
    sha256: "a".repeat(64),
    source: "web",
    created_at: "2026-12-02T09:00:00Z",
    updated_at: "2026-12-02T09:00:00Z",
    attempt: 0,
    retryable: false,
    revision: 0,
    purged: false,
    privacy_class: 1,
    ...overrides,
  };
}

/** Scripted XMLHttpRequest: each send() answers with the next queued response. */
class FakeXhr {
  static instances: FakeXhr[] = [];
  static responses: { status: number; body?: unknown; headers?: Record<string, string> }[] = [];
  static hold = false;

  method = "";
  url = "";
  headers: Record<string, string> = {};
  body: FormData | null = null;
  status = 0;
  responseText = "";
  private responseHeaders: Record<string, string> = {};
  private listeners: Record<string, (() => void)[]> = {};
  upload = {
    listeners: [] as ((event: ProgressEvent) => void)[],
    addEventListener: (_: string, listener: (event: ProgressEvent) => void) => {
      this.upload.listeners.push(listener);
    },
  };

  open(method: string, url: string) {
    this.method = method;
    this.url = url;
  }

  setRequestHeader(name: string, value: string) {
    this.headers[name] = value;
  }

  getResponseHeader(name: string): string | null {
    return this.responseHeaders[name] ?? null;
  }

  addEventListener(type: string, listener: () => void) {
    (this.listeners[type] ??= []).push(listener);
  }

  send(body: FormData) {
    this.body = body;
    FakeXhr.instances.push(this);
    if (!FakeXhr.hold) this.respond();
  }

  progress(loaded: number, total: number) {
    for (const listener of this.upload.listeners) {
      listener({ lengthComputable: true, loaded, total } as ProgressEvent);
    }
  }

  respond() {
    const next = FakeXhr.responses.shift();
    if (!next) {
      this.emit("error");
      return;
    }
    this.status = next.status;
    this.responseText = next.body === undefined ? "" : JSON.stringify(next.body);
    this.responseHeaders = next.headers ?? {};
    this.emit("load");
  }

  emit(type: string) {
    for (const listener of this.listeners[type] ?? []) listener();
  }
}

function signedIn(pages: () => { items: DocumentInfo[]; next_before: string | null }) {
  return mockApi({
    "GET /api/v1/auth/me": () => json(ALICE),
    "GET /api/v1/meta": () => json({ ...META, upload_max_bytes: 1024 * 1024 }),
    "GET /api/v1/documents": () => json(pages()),
  });
}

function pdf(name = "scan.pdf", size = 2048): File {
  return new File([new Uint8Array(size).fill(65)], name, { type: "application/pdf" });
}

async function choose(...files: File[]) {
  const user = userEvent.setup();
  await user.upload(await screen.findByLabelText("Files to upload"), files);
  return user;
}

beforeEach(() => {
  FakeXhr.instances = [];
  FakeXhr.responses = [];
  FakeXhr.hold = false;
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("documents page", () => {
  it("lists the user's documents with localised state badges", async () => {
    signedIn(() => ({
      items: [
        doc(2, { filename: null, kind: "eml", source: "api", size_bytes: 3 * 1024 * 1024 }),
        doc(1, { state: "FAILED" }),
      ],
      next_before: null,
    }));
    await renderApp("/");
    const rows = await screen.findAllByRole("row");
    expect(rows).toHaveLength(3);
    const first = within(rows[1] as HTMLElement);
    expect(first.getByText("Untitled")).toBeInTheDocument();
    expect(first.getByText("E-mail")).toBeInTheDocument();
    expect(first.getByText("3 MB")).toBeInTheDocument();
    expect(first.getByText("API")).toBeInTheDocument();
    expect(first.getByText("Received")).toBeInTheDocument();
    const second = within(rows[2] as HTMLElement);
    expect(second.getByText("scan-1.pdf")).toBeInTheDocument();
    expect(second.getByText("1.5 KB")).toBeInTheDocument();
    expect(second.getByText("Failed")).toHaveClass("bg-red-100");
  });

  it("shows an empty state and a load error", async () => {
    signedIn(() => ({ items: [], next_before: null }));
    await renderApp("/");
    expect(await screen.findByText("You have not uploaded any documents yet.")).toBeInTheDocument();
  });

  it("shows an error when the list cannot be loaded", async () => {
    mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      "GET /api/v1/documents": () => json({ detail: "boom" }, 500),
    });
    await renderApp("/");
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  });

  it("loads more pages with the cursor", async () => {
    const requests = mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      "GET /api/v1/documents": (request) =>
        new URL(request.url).searchParams.get("before")
          ? json({ items: [doc(1)], next_before: null })
          : json({ items: [doc(3), doc(2)], next_before: doc(2).id }),
    });
    await renderApp("/");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Load more" }));
    expect(await screen.findByText("scan-1.pdf")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
    const urls = requests.filter((r) => r.url.includes("/documents")).map((r) => new URL(r.url));
    expect(urls[0]?.searchParams.get("limit")).toBe("50");
    expect(urls[1]?.searchParams.get("before")).toBe(doc(2).id);
  });

  it("uploads a chosen file with the CSRF token and refreshes the list", async () => {
    document.cookie = "digarta_csrf=csrf-123; path=/";
    let items: DocumentInfo[] = [];
    signedIn(() => ({ items, next_before: null }));
    FakeXhr.hold = true;
    await renderApp("/");
    await choose(pdf("Rechnung.pdf"));

    const xhr = FakeXhr.instances[0];
    expect(xhr?.method).toBe("POST");
    expect(xhr?.url).toBe(UPLOAD_PATH);
    expect(xhr?.headers[CSRF_HEADER]).toBe("csrf-123");
    expect((xhr?.body?.get("file") as File).name).toBe("Rechnung.pdf");

    act(() => {
      xhr?.progress(512, 2048);
    });
    expect(await screen.findByText("Uploading… 25 %")).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: "Rechnung.pdf" })).toHaveAttribute(
      "value",
      "0.25",
    );

    items = [doc(9, { filename: "Rechnung.pdf" })];
    FakeXhr.responses.push({
      status: 201,
      body: { ...doc(9), state: "RECEIVED", duplicate: false },
    });
    act(() => {
      xhr?.respond();
    });
    const queue = screen.getByRole("list", { name: "Uploads" });
    expect(await within(queue).findByText("Uploaded")).toBeInTheDocument();
    expect(await screen.findByRole("cell", { name: "Rechnung.pdf" })).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Clear finished uploads" }));
    expect(screen.queryByRole("list", { name: "Uploads" })).not.toBeInTheDocument();
  });

  it("shows a repeated upload as already there, with a link (0.8.0)", async () => {
    signedIn(() => ({ items: [], next_before: null }));
    FakeXhr.responses.push({ status: 200, body: { ...doc(4), duplicate: true } });
    await renderApp("/");
    await choose(pdf());
    const queue = await screen.findByRole("list", { name: "Uploads" });
    expect(
      await within(queue).findByText("This file was already uploaded; nothing was created twice."),
    ).toBeInTheDocument();
    expect(within(queue).queryByRole("alert")).not.toBeInTheDocument();
    expect(within(queue).getByRole("link", { name: "Open the existing document" })).toHaveAttribute(
      "href",
      `/documents/${doc(4).id}`,
    );
  });

  it("accepts dropped files and uploads them one after another", async () => {
    signedIn(() => ({ items: [], next_before: null }));
    FakeXhr.hold = true;
    await renderApp("/");
    const zone = await screen.findByTestId("dropzone");
    fireEvent.dragOver(zone);
    expect(screen.getByText("Release to upload")).toBeInTheDocument();
    fireEvent.dragLeave(zone);
    fireEvent.drop(zone, { dataTransfer: { files: [pdf("a.pdf"), pdf("b.pdf")] } });

    await waitFor(() => {
      expect(FakeXhr.instances).toHaveLength(1);
    });
    expect(screen.getByText("Waiting")).toBeInTheDocument();
    FakeXhr.responses.push({ status: 201, body: doc(1) }, { status: 201, body: doc(2) });
    act(() => {
      FakeXhr.instances[0]?.respond();
    });
    await waitFor(() => {
      expect(FakeXhr.instances).toHaveLength(2);
    });
    expect((FakeXhr.instances[1]?.body?.get("file") as File).name).toBe("b.pdf");
    act(() => {
      FakeXhr.instances[1]?.respond();
    });
    const queue = screen.getByRole("list", { name: "Uploads" });
    await waitFor(() => {
      expect(within(queue).getAllByText("Uploaded")).toHaveLength(2);
    });
  });

  it.each([
    [{ status: 413, body: { detail: "file too large" } }, "larger than 1 MB"],
    [{ status: 415, body: {} }, "Only PDF files and e-mails"], // not retryable
    [{ status: 400, body: {} }, "upload was incomplete"],
    [{ status: 429, body: {}, headers: { "Retry-After": "90" } }, "try again in 2 minutes"],
    [{ status: 429, body: {}, headers: { "Retry-After": "soon" } }, "try again in 1 minute"],
    [{ status: 507, body: {} }, "running out of storage"],
    [{ status: 401, body: {} }, "session has expired"],
    [{ status: 403, body: {} }, "session has expired"],
    [{ status: 500, body: {} }, "upload failed"],
    [{ status: 201 }, "upload failed"], // created without a body
    [{ status: 409, body: "not json" }, "upload failed"],
  ])("explains a failed upload (%o)", async (response, message) => {
    signedIn(() => ({ items: [], next_before: null }));
    FakeXhr.responses.push(response);
    await renderApp("/");
    await choose(pdf());
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    const retryable =
      [400, 429, 507, 500, 201].includes(response.status) || message === "upload failed";
    expect(screen.queryByRole("button", { name: "Retry" }) !== null).toBe(retryable);
  });

  it("handles invalid JSON and network errors, and can retry", async () => {
    signedIn(() => ({ items: [], next_before: null }));
    FakeXhr.hold = true;
    await renderApp("/");
    const user = await choose(pdf());
    await waitFor(() => {
      expect(FakeXhr.instances).toHaveLength(1);
    });
    act(() => {
      FakeXhr.instances[0]?.emit("error");
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("upload failed");

    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => {
      expect(FakeXhr.instances).toHaveLength(2);
    });
    const retry = FakeXhr.instances[1];
    act(() => {
      if (retry) {
        retry.status = 201;
        retry.responseText = "{broken";
        retry.emit("load");
      }
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("upload failed");
    act(() => {
      FakeXhr.instances[1]?.emit("abort"); // a late abort after the answer changes nothing
    });

    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("rejects empty and oversized files without a request", async () => {
    signedIn(() => ({ items: [], next_before: null }));
    await renderApp("/");
    await screen.findByText(/Up to 1 MB per file/);
    await choose(pdf("empty.pdf", 0), pdf("huge.pdf", 2 * 1024 * 1024));
    const alerts = await screen.findAllByRole("alert");
    expect(alerts.map((a) => a.textContent)).toEqual([
      "The file is empty.",
      "The file is larger than 1 MB.",
    ]);
    expect(FakeXhr.instances).toHaveLength(0);
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  });

  it("opens the file dialog from the button", async () => {
    signedIn(() => ({ items: [], next_before: null }));
    await renderApp("/");
    const input = await screen.findByLabelText("Files to upload");
    const click = vi.spyOn(input, "click");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Choose files" }));
    expect(click).toHaveBeenCalled();
  });
});

describe("state labels", () => {
  it("cover every document state in both languages", () => {
    const states = openapi.components.schemas.DocumentState.enum as DocumentState[];
    expect(states).toHaveLength(13);
    for (const locale of [de, en]) {
      expect(Object.keys(locale.documents.states).sort()).toEqual([...states].sort());
    }
  });
});

describe("state badge", () => {
  it.each([
    ["FAILED", "bg-red-100"],
    ["COMPLETED", "bg-green-100"],
    ["REVIEW_REQUIRED", "bg-amber-100"],
    ["APPROVED", "bg-amber-100"],
    ["DISCARDED", "bg-slate-200"],
    ["OCR_PROCESSING", "bg-blue-100"],
  ] as const)("colours %s", async (state, tone) => {
    signedIn(() => ({ items: [doc(1, { state })], next_before: null }));
    await renderApp("/");
    expect(await screen.findByText(en.documents.states[state])).toHaveClass(tone);
  });
});

describe("processing progress", () => {
  it("polls while documents are being processed and stops afterwards", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let calls = 0;
      signedIn(() => {
        calls += 1;
        return {
          items: [doc(1, { state: calls < 2 ? "OCR_PENDING" : "READY_FOR_ANALYSIS" })],
          next_before: null,
        };
      });
      await renderApp("/");
      expect(await screen.findByText("Waiting for text recognition")).toBeInTheDocument();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5000);
      });
      expect(await screen.findByText("Ready for analysis")).toBeInTheDocument();
      const after = calls;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20000);
      });
      expect(calls).toBe(after); // nothing in progress: no more polling
    } finally {
      vi.useRealTimers();
    }
  });

  it("explains failed documents with the failed step", async () => {
    signedIn(() => ({
      items: [doc(1, { state: "FAILED", failed_stage: "ocr", error_code: "original_modified" })],
      next_before: null,
    }));
    await renderApp("/");
    expect(await screen.findByText(/was changed or is missing/)).toBeInTheDocument();
    expect(screen.getByText("Step: processing (text and OCR)")).toBeInTheDocument();
  });

  it("has a message for every error code and stage in both languages", () => {
    const codes = openapi.components.schemas.ErrorCode.enum;
    const stages = openapi.components.schemas.Stage.enum;
    for (const locale of [de, en]) {
      expect(Object.keys(locale.documents.errors).sort()).toEqual([...codes].sort());
      expect(Object.keys(locale.documents.stages).sort()).toEqual([...stages].sort());
    }
  });
});

describe("e-mail attachments", () => {
  const MAIL = doc(5, { kind: "eml", filename: "mail.eml", state: "READY_FOR_ANALYSIS" });
  const ATTACHMENTS = [
    {
      position: 1,
      filename: "rechnung.pdf",
      content_type: "application/pdf",
      size_bytes: 2048,
      supported: true,
      child_document_id: null,
    },
    {
      position: 2,
      filename: "logo.png",
      content_type: "image/png",
      size_bytes: 100,
      supported: false,
      child_document_id: null,
    },
  ];
  const path = `/api/v1/documents/${MAIL.id}/attachments`;

  function mailApi(extra: Parameters<typeof mockApi>[0] = {}, attachments = ATTACHMENTS) {
    return mockApi({
      "GET /api/v1/auth/me": () => json(ALICE),
      "GET /api/v1/meta": () => json(META),
      "GET /api/v1/documents": () =>
        json({
          items: [
            MAIL,
            doc(6, { parent_id: MAIL.id, source: "email", filename: "child.pdf" }),
            doc(7, { kind: "eml", filename: "pending.eml", state: "OCR_PENDING" }),
          ],
          next_before: null,
        }),
      [`GET ${path}`]: () => json(attachments),
      ...extra,
    });
  }

  it("lists attachments and takes a PDF over", async () => {
    document.cookie = "digarta_csrf=csrf-123; path=/";
    let imported = false;
    const requests = mailApi({
      [`GET ${path}`]: () =>
        json([
          { ...ATTACHMENTS[0], child_document_id: imported ? doc(8).id : null },
          ATTACHMENTS[1],
        ]),
      [`POST ${path}/1/import`]: () => {
        imported = true;
        return json(doc(8), 202);
      },
    });
    await renderApp("/");
    expect(await screen.findByText("Attachment of an e-mail")).toBeInTheDocument();
    expect(screen.getByText("E-mail attachment")).toBeInTheDocument();
    // Only processed e-mails offer attachments.
    expect(screen.getAllByRole("button", { name: "Show attachments" })).toHaveLength(1);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Show attachments" }));
    const list = await screen.findByRole("list", { name: "Attachments" });
    expect(within(list).getByText("not supported yet")).toBeInTheDocument();
    await user.click(within(list).getByRole("button", { name: "Take over as document" }));
    expect(await within(list).findByText("Taken over as a document")).toBeInTheDocument();
    const post = requests.find((r) => r.method === "POST");
    expect(post?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    await user.click(screen.getByRole("button", { name: "Hide attachments" }));
    expect(screen.queryByRole("list", { name: "Attachments" })).not.toBeInTheDocument();
  });

  it.each([
    [json({ detail: "duplicate", document_id: "x" }, 409), "already uploaded this file"],
    [json({ detail: "unavailable" }, 409), "no longer available"],
    [json({ detail: "something" }, 409), "could not be taken over"],
    [json({ detail: "nope" }, 404), "could not be taken over"],
  ])("explains a failed take-over (%#)", async (response, message) => {
    mailApi({ [`POST ${path}/1/import`]: () => response });
    await renderApp("/");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Show attachments" }));
    await user.click(await screen.findByRole("button", { name: "Take over as document" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });

  it("handles network errors, empty lists and load errors", async () => {
    mailApi({
      [`POST ${path}/1/import`]: () => {
        throw new TypeError("network down");
      },
    });
    const view = await renderApp("/");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Show attachments" }));
    await user.click(await screen.findByRole("button", { name: "Take over as document" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be taken over");
    view.unmount();

    mailApi({}, []);
    const empty = await renderApp("/");
    await user.click(await screen.findByRole("button", { name: "Show attachments" }));
    expect(await screen.findByText("This e-mail has no attachments.")).toBeInTheDocument();
    empty.unmount();

    mailApi({ [`GET ${path}`]: () => json({ detail: "x" }, 500) });
    await renderApp("/");
    await user.click(await screen.findByRole("button", { name: "Show attachments" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  });
});
