import { describe, expect, it, vi } from "vitest";

const getDocument = vi.hoisted(() => vi.fn(() => ({ promise: Promise.resolve("doc") })));
const options = vi.hoisted(() => ({ workerSrc: "" }));

vi.mock("pdfjs-dist", () => ({ getDocument, GlobalWorkerOptions: options }));
vi.mock("pdfjs-dist/build/pdf.worker.min.mjs?url", () => ({ default: "/assets/pdf.worker.mjs" }));

import { loadPdf, PDF_OPTIONS } from "./pdf";

describe("PDF.js loader", () => {
  it("renders without scripts, XFA, WebAssembly or eval, worker from the same origin", async () => {
    const task = await loadPdf("/api/v1/documents/x/preview");
    expect(await task.promise).toBe("doc");
    expect(options.workerSrc).toBe("/assets/pdf.worker.mjs");
    expect(getDocument).toHaveBeenCalledWith({
      url: "/api/v1/documents/x/preview",
      enableScripting: false,
      enableXfa: false,
      useWasm: false,
      isEvalSupported: false,
    });
    expect(PDF_OPTIONS.enableScripting).toBe(false);
  });
});
