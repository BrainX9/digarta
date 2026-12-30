import type { PDFDocumentProxy } from "pdfjs-dist";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { loadPdf } from "@/lib/pdf";

const ZOOM_STEPS = [0.5, 0.75, 1, 1.25, 1.5, 2] as const;
const DEFAULT_ZOOM = 2; // index of 1 (fit to width)

interface PdfPreviewProps {
  /** A DIGARTA document (``/api/v1/documents/{id}/preview``) … */
  documentId?: string;
  /** … or any same-origin URL that answers with a PDF (0.10.0: the invoice document). */
  url?: string;
  /** Offer a full screen button (0.10.0); the browser must support the Fullscreen API. */
  fullscreen?: boolean;
  /** The message for a failed load, by HTTP status if there was one. */
  errorText?: (status: number | undefined) => string;
}

/** Renders every page of a preview PDF onto a canvas (no text or link layer). */
export function PdfPreview({ documentId, url, fullscreen = false, errorText }: PdfPreviewProps) {
  const { t } = useTranslation();
  const source = url ?? `/api/v1/documents/${documentId ?? ""}/preview`;
  const [pdf, setPdf] = useState<PDFDocumentProxy | null>(null);
  const [failed, setFailed] = useState<{ status: number | undefined } | null>(null);
  const [zoom, setZoom] = useState(DEFAULT_ZOOM);
  const frame = useRef<HTMLDivElement>(null);
  const [isFull, setIsFull] = useState(false);
  const canFullscreen = fullscreen && typeof document !== "undefined" && document.fullscreenEnabled;

  useEffect(() => {
    if (!canFullscreen) return;
    const onChange = () => {
      setIsFull(document.fullscreenElement === frame.current && frame.current !== null);
    };
    document.addEventListener("fullscreenchange", onChange);
    return () => {
      document.removeEventListener("fullscreenchange", onChange);
    };
  }, [canFullscreen]);

  useEffect(() => {
    let cancelled = false;
    let task: { destroy: () => Promise<void> } | null = null;
    void loadPdf(source)
      .then((loading) => {
        task = loading;
        if (cancelled) {
          void loading.destroy();
          return null;
        }
        return loading.promise;
      })
      .then(
        (document) => {
          if (document && !cancelled) setPdf(document);
        },
        (error: unknown) => {
          const status = (error as { status?: unknown } | null)?.status;
          if (!cancelled) setFailed({ status: typeof status === "number" ? status : undefined });
        },
      );
    return () => {
      cancelled = true;
      void task?.destroy();
    };
  }, [source]);

  function toggleFullscreen() {
    if (document.fullscreenElement) void document.exitFullscreen();
    else void frame.current?.requestFullscreen();
  }

  if (failed) {
    return (
      <p role="alert" className="text-sm text-red-800">
        {errorText ? errorText(failed.status) : t("documents.detail.previewError")}
      </p>
    );
  }
  if (!pdf) return <p className="text-sm text-slate-600">{t("status.loading")}</p>;

  const scale = ZOOM_STEPS[zoom] ?? 1;
  return (
    <div ref={frame} className={isFull ? "flex h-full flex-col bg-white p-4" : undefined}>
      <div className="mb-3 flex items-center gap-2 text-sm">
        <Button
          size="sm"
          variant="outline"
          aria-label={t("documents.detail.zoomOut")}
          disabled={zoom === 0}
          onClick={() => {
            setZoom(zoom - 1);
          }}
        >
          −
        </Button>
        <span aria-live="polite">{Math.round(scale * 100)} %</span>
        <Button
          size="sm"
          variant="outline"
          aria-label={t("documents.detail.zoomIn")}
          disabled={zoom === ZOOM_STEPS.length - 1}
          onClick={() => {
            setZoom(zoom + 1);
          }}
        >
          +
        </Button>
        <span className="ml-auto text-slate-600">
          {t("documents.detail.pages", { count: pdf.numPages })}
        </span>
        {canFullscreen && (
          <Button size="sm" variant="outline" onClick={toggleFullscreen}>
            {isFull ? t("documents.detail.exitFullscreen") : t("documents.detail.fullscreen")}
          </Button>
        )}
      </div>
      <div
        className={`space-y-4 overflow-auto rounded-md bg-slate-200 p-4 ${isFull ? "min-h-0 flex-1" : "max-h-[80vh]"}`}
      >
        {Array.from({ length: pdf.numPages }, (_, index) => (
          // The key renders the pages again for the new width when full screen changes.
          <PdfPage
            key={`${String(index)}-${String(isFull)}`}
            pdf={pdf}
            number={index + 1}
            scale={scale}
          />
        ))}
      </div>
    </div>
  );
}

function PdfPage({ pdf, number, scale }: { pdf: PDFDocumentProxy; number: number; scale: number }) {
  const { t } = useTranslation();
  const canvas = useRef<HTMLCanvasElement>(null);
  const [visible, setVisible] = useState(typeof IntersectionObserver === "undefined");
  const [broken, setBroken] = useState(false);

  // Render a page only once it scrolls into view.
  useEffect(() => {
    const element = canvas.current;
    if (visible || !element) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) setVisible(true);
      },
      { rootMargin: "400px" },
    );
    observer.observe(element);
    return () => {
      observer.disconnect();
    };
  }, [visible]);

  useEffect(() => {
    const element = canvas.current;
    if (!visible || !element) return;
    let cancelled = false;
    let task: { cancel: () => void } | null = null;
    // 0.8.0: a page that cannot be drawn gets a note; the other pages stay visible.
    const failed = (error: unknown) => {
      const name = (error as { name?: unknown } | null)?.name;
      if (!cancelled && name !== "RenderingCancelledException") setBroken(true);
    };
    pdf.getPage(number).then((page) => {
      if (cancelled) return;
      const width = element.parentElement?.clientWidth ?? 800;
      const base = page.getViewport({ scale: 1 });
      const viewport = page.getViewport({ scale: (Math.max(width, 300) / base.width) * scale });
      const ratio = window.devicePixelRatio || 1;
      element.width = Math.floor(viewport.width * ratio);
      element.height = Math.floor(viewport.height * ratio);
      element.style.width = `${String(Math.floor(viewport.width))}px`;
      const context = element.getContext("2d");
      if (!context) return;
      const render = page.render({
        canvas: element,
        canvasContext: context,
        viewport,
        transform: ratio === 1 ? undefined : [ratio, 0, 0, ratio, 0, 0],
      });
      task = render;
      render.promise.catch(failed); // a cancel when zooming or leaving the page is no failure
    }, failed);
    return () => {
      cancelled = true;
      task?.cancel();
    };
  }, [pdf, number, scale, visible]);

  return (
    <figure aria-label={t("documents.detail.page", { number })}>
      <canvas
        ref={canvas}
        aria-hidden="true"
        // Shrinks with the screen (a phone turned upright) until the page is drawn again.
        className="mx-auto block h-auto max-w-full bg-white shadow"
      />
      {broken && (
        <figcaption role="alert" className="mt-1 text-center text-sm text-red-800">
          {t("documents.detail.pageError", { number })}
        </figcaption>
      )}
    </figure>
  );
}
