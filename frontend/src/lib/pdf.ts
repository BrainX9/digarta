import type { PDFDocumentLoadingTask } from "pdfjs-dist";

/**
 * PDF.js options for the preview (#23). Only the core renderer is used: no viewer, no
 * annotation layer (links are not clickable), no scripting, no XFA forms. WebAssembly
 * decoders are disabled, so the strict CSP needs no 'wasm-unsafe-eval'; PDF.js 6 itself
 * never uses eval. The document is fetched from the same origin with the session cookie.
 *
 * 0.8.0: ``wasmUrl`` points to the JavaScript fallback decoders. Without it PDF.js cannot
 * decode JBIG2, CCITT fax (G3/G4) or JPEG 2000 images, the usual formats of scanned pages,
 * and such pages stayed empty. CMaps and standard fonts come from the same place.
 */
export const PDF_OPTIONS = {
  enableScripting: false,
  enableXfa: false,
  useWasm: false,
  isEvalSupported: false,
  wasmUrl: `${__PDFJS_ASSETS__}wasm/`,
  cMapUrl: `${__PDFJS_ASSETS__}cmaps/`,
  cMapPacked: true,
  standardFontDataUrl: `${__PDFJS_ASSETS__}standard_fonts/`,
} as const;

/**
 * Loads PDF.js on demand (separate chunk) with its worker served from the same origin.
 * The returned task resolves to the document; ``destroy()`` releases it and the worker.
 */
export async function loadPdf(url: string): Promise<PDFDocumentLoadingTask> {
  const [pdfjs, worker] = await Promise.all([
    import("pdfjs-dist"),
    import("pdfjs-dist/build/pdf.worker.min.mjs?url"),
  ]);
  pdfjs.GlobalWorkerOptions.workerSrc = worker.default;
  return pdfjs.getDocument({ url, ...PDF_OPTIONS });
}
