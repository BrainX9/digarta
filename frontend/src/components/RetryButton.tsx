import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import type { DocumentInfo } from "@/api/client";
import { documentsQueryKey, retryDocument, type RetryResult } from "@/api/queries";
import { Button } from "@/components/ui/button";

type Failure = Exclude<RetryResult, { kind: "ok" }>;

/** Retries the failed stage of a document (ADR-0003); shown only when the API allows it. */
export function RetryButton({ document }: { document: DocumentInfo }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);

  if (!document.retryable) return null;

  async function retry() {
    setBusy(true);
    setFailure(null);
    const result = await retryDocument(document.id);
    setBusy(false);
    if (result.kind !== "ok") setFailure(result);
    await queryClient.invalidateQueries({ queryKey: documentsQueryKey });
  }

  return (
    <span className="mt-2 flex flex-wrap items-center gap-2">
      <Button size="sm" variant="outline" disabled={busy} onClick={() => void retry()}>
        {t("documents.retry.button")}
      </Button>
      {failure && (
        <span role="alert" className="text-xs text-red-800">
          {failure.kind === "throttled"
            ? t("documents.retry.errors.throttled", {
                count: Math.max(1, Math.ceil(failure.retryAfterSeconds / 60)),
              })
            : t(`documents.retry.errors.${failure.kind}`)}
        </span>
      )}
    </span>
  );
}
