import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import {
  attachmentsQueryKey,
  documentsQueryKey,
  importAttachment,
  type ImportResult,
} from "@/api/queries";
import { api } from "@/api/client";
import { Button } from "@/components/ui/button";
import { formatBytes } from "@/lib/format";

type Failure = Exclude<ImportResult, { kind: "ok" }>;

/** PDF attachments of an e-mail document can be taken over as separate documents (ADR-0010). */
export function EmailAttachments({ documentId }: { documentId: string }) {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState<number | null>(null);
  const [failure, setFailure] = useState<{ position: number; result: Failure } | null>(null);
  const attachments = useQuery({
    queryKey: attachmentsQueryKey(documentId),
    queryFn: async () => {
      const { data, response } = await api.GET("/api/v1/documents/{document_id}/attachments", {
        params: { path: { document_id: documentId } },
      });
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });

  async function take(position: number) {
    setBusy(position);
    setFailure(null);
    const result = await importAttachment(documentId, position);
    setBusy(null);
    if (result.kind !== "ok") setFailure({ position, result });
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: attachmentsQueryKey(documentId) }),
      queryClient.invalidateQueries({ queryKey: documentsQueryKey }),
    ]);
  }

  if (attachments.isPending) {
    return <p className="text-sm text-slate-600">{t("status.loading")}</p>;
  }
  if (attachments.isError) {
    return (
      <p role="alert" className="text-sm text-red-800">
        {t("documents.attachments.loadError")}
      </p>
    );
  }
  if (attachments.data.length === 0) {
    return <p className="text-sm text-slate-600">{t("documents.attachments.none")}</p>;
  }
  return (
    <ul aria-label={t("documents.attachments.title")} className="space-y-2">
      {attachments.data.map((item) => (
        <li key={item.position} className="flex flex-wrap items-center gap-3 text-sm">
          <span className={item.supported ? "text-slate-900" : "text-slate-500"}>
            {item.filename ?? t("documents.list.untitled")}
          </span>
          <span className="text-slate-500">{formatBytes(item.size_bytes, i18n.language)}</span>
          {!item.supported && (
            <span className="text-slate-500 italic">{t("documents.attachments.unsupported")}</span>
          )}
          {item.supported && item.child_document_id && (
            <span className="text-green-800">{t("documents.attachments.imported")}</span>
          )}
          {item.supported && !item.child_document_id && (
            <Button
              size="sm"
              variant="outline"
              disabled={busy !== null}
              onClick={() => void take(item.position)}
            >
              {t("documents.attachments.import")}
            </Button>
          )}
          {failure?.position === item.position && (
            <span role="alert" className="text-red-800">
              {t(`documents.attachments.errors.${failure.result.kind}`)}
            </span>
          )}
        </li>
      ))}
    </ul>
  );
}
