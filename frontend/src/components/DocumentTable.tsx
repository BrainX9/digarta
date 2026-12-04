import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import type { DocumentInfo } from "@/api/client";
import { useDocuments } from "@/api/queries";
import { EmailAttachments } from "@/components/EmailAttachments";
import { DeleteButton } from "@/components/DeleteButton";
import { RetryButton } from "@/components/RetryButton";
import { StateBadge } from "@/components/StateBadge";
import { Button } from "@/components/ui/button";
import { formatBytes } from "@/lib/format";

export function DocumentTable() {
  const { t, i18n } = useTranslation();
  const documents = useDocuments();
  const dateTime = new Intl.DateTimeFormat(i18n.language, {
    dateStyle: "medium",
    timeStyle: "short",
  });

  if (documents.isPending) {
    return <p className="mt-4 text-sm text-slate-600">{t("status.loading")}</p>;
  }
  if (documents.isError) {
    return (
      <p role="alert" className="mt-4 text-sm text-red-800">
        {t("documents.list.loadError")}
      </p>
    );
  }
  const items = documents.data.pages.flatMap((page) => page.items);
  if (items.length === 0) {
    return <p className="mt-4 text-sm text-slate-600">{t("documents.list.empty")}</p>;
  }

  return (
    <>
      <div className="mt-4 overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-slate-200 text-slate-600">
            <tr>
              {(["name", "kind", "size", "uploaded", "source", "state"] as const).map((column) => (
                <th key={column} scope="col" className="py-2 pr-4 font-medium">
                  {t(`documents.list.columns.${column}`)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {items.map((document) => (
              <DocumentRow key={document.id} document={document} dateTime={dateTime} />
            ))}
          </tbody>
        </table>
      </div>
      {documents.hasNextPage && (
        <Button
          variant="outline"
          className="mt-4"
          disabled={documents.isFetchingNextPage}
          onClick={() => void documents.fetchNextPage()}
        >
          {t("documents.list.loadMore")}
        </Button>
      )}
    </>
  );
}

// Attachments are known once the e-mail has been processed (same rule as the backend).
const ATTACHMENTS_UNKNOWN = new Set<DocumentInfo["state"]>([
  "RECEIVED",
  "OCR_PENDING",
  "OCR_PROCESSING",
  "FAILED",
  "DISCARDED",
]);

function DocumentRow({
  document,
  dateTime,
}: {
  document: DocumentInfo;
  dateTime: Intl.DateTimeFormat;
}) {
  const { t, i18n } = useTranslation();
  const [open, setOpen] = useState(false);
  const hasAttachments = document.kind === "eml" && !ATTACHMENTS_UNKNOWN.has(document.state);
  return (
    <>
      <tr className="border-b border-slate-100">
        <td className="max-w-xs py-3 pr-4 text-slate-900">
          <Link
            to={`/documents/${document.id}`}
            className="block truncate text-blue-900 underline-offset-2 hover:underline"
          >
            {document.filename ?? <span className="italic">{t("documents.list.untitled")}</span>}
          </Link>
          {document.parent_id && (
            <span className="block text-xs text-slate-600">{t("documents.list.fromEmail")}</span>
          )}
          {hasAttachments && (
            <Button
              variant="ghost"
              size="sm"
              className="mt-1 -ml-3"
              aria-expanded={open}
              onClick={() => {
                setOpen(!open);
              }}
            >
              {t(open ? "documents.attachments.hide" : "documents.attachments.show")}
            </Button>
          )}
        </td>
        <td className="py-3 pr-4">{t(`documents.list.kinds.${document.kind}`)}</td>
        <td className="py-3 pr-4 whitespace-nowrap">
          {formatBytes(document.size_bytes, i18n.language)}
        </td>
        <td className="py-3 pr-4 whitespace-nowrap">
          {dateTime.format(new Date(document.created_at))}
        </td>
        <td className="py-3 pr-4">{t(`documents.list.sources.${document.source}`)}</td>
        <td className="py-3">
          <StateBadge state={document.state} />
          {document.state === "FAILED" && document.error_code && (
            <p className="mt-1 max-w-xs text-xs text-red-800">
              {t(`documents.errors.${document.error_code}`)}
              {document.failed_stage && (
                <span className="block text-slate-600">
                  {t("documents.failedStage", {
                    stage: t(`documents.stages.${document.failed_stage}`),
                  })}
                </span>
              )}
            </p>
          )}
          {document.state === "FAILED" && <RetryButton document={document} />}
          <DeleteButton document={document} />
        </td>
      </tr>
      {open && (
        <tr className="border-b border-slate-100 bg-slate-50">
          <td colSpan={6} className="px-4 py-3">
            <EmailAttachments documentId={document.id} />
          </td>
        </tr>
      )}
    </>
  );
}
