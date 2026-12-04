import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import type { DocumentInfo } from "@/api/client";
import { deleteDocument, documentsQueryKey, type DeleteResult } from "@/api/queries";
import { Button } from "@/components/ui/button";

const EXPORT_RUNNING: ReadonlySet<DocumentInfo["state"]> = new Set([
  "EXPORTING",
  "EXPORT_VERIFYING",
  "RECONCILING",
]);

/** Deletes a document in DIGARTA after confirmation; never while a transfer runs. */
export function DeleteButton({
  document,
  onDeleted,
}: {
  document: DocumentInfo;
  onDeleted?: () => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<Exclude<DeleteResult["kind"], "ok"> | null>(null);

  if (EXPORT_RUNNING.has(document.state)) return null;

  async function confirm() {
    setBusy(true);
    setFailure(null);
    const result = await deleteDocument(document.id);
    setBusy(false);
    if (result.kind !== "ok") {
      setFailure(result.kind);
      return;
    }
    setConfirming(false);
    onDeleted?.();
    await queryClient.invalidateQueries({ queryKey: documentsQueryKey });
  }

  return (
    <span className="mt-2 flex flex-col gap-2">
      {!confirming ? (
        <Button
          size="sm"
          variant="outline"
          className="self-start"
          onClick={() => {
            setConfirming(true);
          }}
        >
          {t("documents.delete.button")}
        </Button>
      ) : (
        <span
          role="dialog"
          aria-label={t("documents.delete.title")}
          className="block rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-900"
        >
          <span className="block font-medium">{t("documents.delete.title")}</span>
          <span className="mt-1 block">
            {t(
              document.paperless_document_id
                ? "documents.delete.hintTransferred"
                : "documents.delete.hint",
            )}
          </span>
          <span className="mt-2 flex gap-2">
            <Button size="sm" disabled={busy} onClick={() => void confirm()}>
              {t("documents.delete.confirm")}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                setConfirming(false);
                setFailure(null);
              }}
            >
              {t("documents.delete.cancel")}
            </Button>
          </span>
        </span>
      )}
      {failure && (
        <span role="alert" className="text-xs text-red-800">
          {t(`documents.delete.errors.${failure}`)}
        </span>
      )}
    </span>
  );
}
