import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import type { DocumentInfo } from "@/api/client";
import {
  ocrRunQueryKey,
  startOcr,
  useOcrModels,
  useOcrRun,
  type OcrRunInfo,
  type OcrScope,
} from "@/api/revisions";
import { SELECT_CLASS } from "@/components/MetadataEditor";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";

const STARTABLE: ReadonlySet<DocumentInfo["state"]> = new Set([
  "READY_FOR_ANALYSIS",
  "REVIEW_REQUIRED",
]);
const ACTIVE = new Set(["queued", "running"]);

/** Recognise the text of a PDF's pages with an OCR model (0.8.0, ADR-0023). The original
 * stays unchanged; the privacy class decides which models may receive the page images. */
export function OcrPanel({ document }: { document: DocumentInfo }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const models = useOcrModels(document.id).data ?? [];
  const run = useOcrRun(document.id).data ?? null;
  const [modelId, setModelId] = useState("");
  const [scope, setScope] = useState<OcrScope>("missing");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const previous = useRef<string | null>(null);

  // When a run finishes, the page texts changed: load them again.
  useEffect(() => {
    const status = run?.status ?? null;
    if (previous.current && ACTIVE.has(previous.current) && status && !ACTIVE.has(status)) {
      void queryClient.invalidateQueries({ queryKey: ["documents", document.id, "texts"] });
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
    }
    previous.current = status;
  }, [run?.status, document.id, queryClient]);

  if (document.kind !== "pdf" || (models.length === 0 && run === null)) return null;
  const usable = models.filter((m) => m.blocked_reason == null);
  const chosen = modelId || usable[0]?.id || "";
  const running = run !== null && ACTIVE.has(run.status);
  const canStart = STARTABLE.has(document.state) && !running && chosen !== "";

  async function onStart() {
    setBusy(true);
    setError(null);
    const result = await startOcr(document.id, chosen, scope);
    setBusy(false);
    if (result.kind === "error") {
      setError(t(`ocr.errors.${result.code}`, { defaultValue: t("ocr.errors.error") }));
      return;
    }
    await queryClient.invalidateQueries({ queryKey: ocrRunQueryKey(document.id) });
  }

  return (
    <section
      aria-labelledby="ocr-heading"
      className="mb-4 space-y-2 rounded-md border border-slate-200 p-3"
    >
      <h3 id="ocr-heading" className="text-sm font-medium text-slate-900">
        {t("ocr.title")}
      </h3>
      <p className="text-xs text-slate-600">{t("ocr.intro")}</p>
      {models.length > 0 && STARTABLE.has(document.state) && (
        <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
          <div className="flex-1 space-y-1">
            <Label htmlFor="ocr-model">{t("ocr.model")}</Label>
            <select
              id="ocr-model"
              className={SELECT_CLASS}
              value={chosen}
              onChange={(event) => {
                setModelId(event.target.value);
              }}
            >
              {models.map((model) => (
                <option key={model.id} value={model.id} disabled={model.blocked_reason != null}>
                  {model.display_name}
                  {model.blocked_reason ? ` – ${t("ocr.blocked")}` : ""}
                </option>
              ))}
            </select>
          </div>
          <div className="flex-1 space-y-1">
            <Label htmlFor="ocr-scope">{t("ocr.scopeLabel")}</Label>
            <select
              id="ocr-scope"
              className={SELECT_CLASS}
              value={scope}
              onChange={(event) => {
                setScope(event.target.value as OcrScope);
              }}
            >
              <option value="missing">{t("ocr.scope.missing")}</option>
              <option value="all">{t("ocr.scope.all")}</option>
            </select>
          </div>
          <Button type="button" disabled={busy || !canStart} onClick={() => void onStart()}>
            {t("ocr.start")}
          </Button>
        </div>
      )}
      {run && <RunStatus run={run} />}
      {error && (
        <p role="alert" className="text-sm text-red-800">
          {error}
        </p>
      )}
    </section>
  );
}

function RunStatus({ run }: { run: OcrRunInfo }) {
  const { t } = useTranslation();
  const failed = ["failed", "refused", "partial"].includes(run.status);
  return (
    <p
      role={failed ? "alert" : "status"}
      className={`text-sm ${failed ? "text-amber-900" : "text-slate-700"}`}
    >
      {t(`ocr.status.${run.status as "done"}`, {
        done: run.pages_done,
        total: run.pages_total,
        defaultValue: run.status,
      })}
      {run.error_code &&
        ` (${t(`ocr.errors.${run.error_code}`, { defaultValue: run.error_code })})`}
    </p>
  );
}
