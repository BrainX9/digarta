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
      wasmUrl: PDF_OPTIONS.wasmUrl,
      cMapUrl: PDF_OPTIONS.cMapUrl,
      cMapPacked: true,
      standardFontDataUrl: PDF_OPTIONS.standardFontDataUrl,
    });
    expect(PDF_OPTIONS.enableScripting).toBe(false);
  });

  it("loads the decoders for scanned pages from DIGARTA itself (0.8.0)", () => {
    // Without wasmUrl, PDF.js cannot decode JBIG2, CCITT fax or JPEG 2000 images.
    expect(PDF_OPTIONS.wasmUrl).toMatch(/^\/assets\/pdfjs-\d+\.\d+\.\d+\/wasm\/$/);
    expect(PDF_OPTIONS.cMapUrl).toMatch(/^\/assets\/pdfjs-[\d.]+\/cmaps\/$/);
    expect(PDF_OPTIONS.standardFontDataUrl).toMatch(/^\/assets\/pdfjs-[\d.]+\/standard_fonts\/$/);
  });
});
