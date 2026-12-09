import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { DocumentInfo } from "@/api/client";
import { CSRF_HEADER } from "@/api/csrf";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

vi.mock("@/lib/pdf", () => ({ loadPdf: vi.fn(() => new Promise(() => undefined)) }));

const ID = "0190a000-0000-7000-8000-000000000042";
const DOC: DocumentInfo = {
  id: ID,
  filename: "scan.pdf",
  kind: "pdf",
  state: "REVIEW_REQUIRED",
  size_bytes: 1,
  sha256: "a".repeat(64),
  source: "api",
  created_at: "2026-12-02T09:00:00Z",
  updated_at: "2026-12-02T09:00:00Z",
  attempt: 0,
  retryable: false,
  revision: 1,
  purged: false,
  privacy_class: 1,
};
const MODELS = [
  {
    id: "m-local",
    display_name: "Lokales OCR",
    provider_name: "LM Studio",
    external: false,
    privacy_class: 1,
    blocked_reason: null,
  },
  {
    id: "m-cloud",
    display_name: "Cloud OCR",
    provider_name: "Hoster",
    external: true,
    privacy_class: 3,
    blocked_reason: "privacy_class",
  },
];
const RUN = {
  id: "r1",
  model_id: "m-local",
  scope: "missing",
  origin: "manual",
  pages_total: 2,
  created_at: "2026-12-02T09:05:00Z",
};

function api(extra: Parameters<typeof mockApi>[0] = {}) {
  return mockApi({
    "GET /api/v1/auth/me": () => json(ALICE),
    "GET /api/v1/meta": () => json(META),
    [`GET /api/v1/documents/${ID}`]: () => json(DOC),
    [`GET /api/v1/documents/${ID}/texts`]: () =>
      json([{ page: 1, source: "ocr_model", text: "Rechnung Nr. 4711" }]),
    "GET /api/v1/paperless/instances": () => json({ encryption_available: true, instances: [] }),
    "GET /api/v1/ai/models": () => json([]),
    [`GET /api/v1/rules/automations/runs/${ID}`]: () => json(null),
    "GET /api/v1/ai/ocr-models": () => json(MODELS),
    ...extra,
  });
}

beforeEach(() => {
  document.cookie = "digarta_csrf=csrf-123; path=/";
});

describe("OCR panel", () => {
  it("starts text recognition with an allowed model and shows the progress", async () => {
    let run: unknown = null;
    const requests = api({
      [`GET /api/v1/documents/${ID}/ocr`]: () => json(run),
      [`POST /api/v1/documents/${ID}/ocr`]: () => {
        run = { ...RUN, status: "running", pages_done: 1, error_code: null, finished_at: null };
        return json(run, 202);
      },
    });
    await renderApp(`/documents/${ID}`);
    const model = await screen.findByLabelText("OCR model");
    expect(screen.getByRole("option", { name: /Cloud OCR – not allowed/ })).toBeDisabled();
    expect(model).toHaveValue("m-local");
    expect(screen.getByText("OCR model", { selector: "span" })).toBeInTheDocument(); // text badge
    const user = userEvent.setup();
    await user.selectOptions(screen.getByLabelText("Pages"), "all");
    await user.click(screen.getByRole("button", { name: "Recognise text" }));
    expect(await screen.findByText("Recognising text: 1 of 2 pages")).toBeInTheDocument();
    const post = requests.find((r) => r.method === "POST");
    expect(post?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    expect(await post?.json()).toEqual({ model_id: "m-local", scope: "all" });
    expect(screen.getByRole("button", { name: "Recognise text" })).toBeDisabled();
  });

  it("explains refusals and a partial result", async () => {
    api({
      [`GET /api/v1/documents/${ID}/ocr`]: () =>
        json({
          ...RUN,
          status: "partial",
          pages_done: 1,
          error_code: "ocr_timeout",
          finished_at: "2026-12-02T09:06:00Z",
        }),
      [`POST /api/v1/documents/${ID}/ocr`]: () => json({ detail: "nothing_to_recognise" }, 409),
    });
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText(/Only 1 of 2 pages recognised \(timeout\)/)).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Recognise text" }));
    expect(await screen.findByText(/All pages have their own text layer/)).toBeInTheDocument();
  });

  it("stays hidden without OCR models", async () => {
    api({ "GET /api/v1/ai/ocr-models": () => json([]) });
    await renderApp(`/documents/${ID}`);
    expect(await screen.findByText("Rechnung Nr. 4711")).toBeInTheDocument();
    await waitFor(() => {
      expect(
        screen.queryByRole("heading", { name: "Text recognition with an OCR model" }),
      ).toBeNull();
    });
  });
});
