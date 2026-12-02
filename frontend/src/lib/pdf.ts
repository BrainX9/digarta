import type { PDFDocumentLoadingTask } from "pdfjs-dist";

/**
 * PDF.js options for the preview (#23). Only the core renderer is used: no viewer, no
 * annotation layer (links are not clickable), no scripting, no XFA forms. WebAssembly
 * decoders are disabled, so the strict CSP needs no 'wasm-unsafe-eval'; PDF.js 6 itself
 * never uses eval. The document is fetched from the same origin with the session cookie.
 */
export const PDF_OPTIONS = {
  enableScripting: false,
  enableXfa: false,
  useWasm: false,
  isEvalSupported: false,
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
