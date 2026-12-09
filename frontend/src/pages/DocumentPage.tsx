import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

import { AutomationLog } from "@/components/AutomationLog";
import { Link, useNavigate, useParams } from "react-router";

import { api, type DocumentInfo } from "@/api/client";
import { DOCUMENT_POLL_MS, IN_PROGRESS_STATES } from "@/api/queries";
import { EmailAttachments } from "@/components/EmailAttachments";
import { EDITABLE_STATES, MetadataEditor } from "@/components/MetadataEditor";
import { OcrPanel } from "@/components/OcrPanel";
import { PdfPreview } from "@/components/PdfPreview";
import { DeleteButton } from "@/components/DeleteButton";
import { RetryButton } from "@/components/RetryButton";
import { DocumentPrivacy } from "@/components/Privacy";
import { StateBadge } from "@/components/StateBadge";
import { Card, CardTitle } from "@/components/ui/card";
import { formatBytes } from "@/lib/format";

export function DocumentPage() {
  const { id = "" } = useParams();
  const { t } = useTranslation();
  const document = useQuery({
    queryKey: ["documents", id],
    queryFn: async (): Promise<DocumentInfo | null> => {
      const { data, response } = await api.GET("/api/v1/documents/{document_id}", {
        params: { path: { document_id: id } },
      });
      if (response.status === 404 || response.status === 422) return null;
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
    refetchInterval: (query) =>
      query.state.data && IN_PROGRESS_STATES.has(query.state.data.state) ? DOCUMENT_POLL_MS : false,
  });

  if (document.isPending) return <p className="text-sm text-slate-600">{t("status.loading")}</p>;
  if (document.isError) {
    return (
      <p role="alert" className="text-sm text-red-800">
        {t("documents.detail.loadError")}
      </p>
    );
  }
  if (document.data === null) {
    return (
      <Card>
        <CardTitle>{t("documents.detail.notFound")}</CardTitle>
        <Link to="/" className="mt-4 inline-block text-sm text-blue-900 underline">
          {t("documents.detail.back")}
        </Link>
      </Card>
    );
  }
  return <DocumentView document={document.data} />;
}

function DocumentView({ document }: { document: DocumentInfo }) {
  const navigate = useNavigate();
  const { t, i18n } = useTranslation();
  const processing = IN_PROGRESS_STATES.has(document.state) || document.state === "RECEIVED";
  // PDFs can always be previewed; e-mails only once their body PDF exists.
  const previewable = document.kind === "pdf" || (!processing && document.state !== "FAILED");
  return (
    <div className="space-y-6">
      <Link to="/" className="text-sm text-blue-900 underline">
        {t("documents.detail.back")}
      </Link>
      <Card>
        <CardTitle>{document.filename ?? t("documents.list.untitled")}</CardTitle>
        <p className="mt-2 flex flex-wrap items-center gap-3 text-sm text-slate-700">
          <StateBadge state={document.state} />
          <span>{t(`documents.list.kinds.${document.kind}`)}</span>
          <span>{formatBytes(document.size_bytes, i18n.language)}</span>
          <span>{t(`documents.list.sources.${document.source}`)}</span>
        </p>
        <div className="mt-3">
          <DocumentPrivacy document={document} />
        </div>
        <DeleteButton
          document={document}
          onDeleted={() => {
            void navigate("/");
          }}
        />
        {document.state === "FAILED" && document.error_code && (
          <div className="mt-3 text-sm">
            <p role="alert" className="text-red-800">
              {t(`documents.errors.${document.error_code}`)}
            </p>
            <p className="mt-1 text-slate-600">
              {document.failed_stage &&
                t("documents.failedStage", {
                  stage: t(`documents.stages.${document.failed_stage}`),
                })}{" "}
              {t("documents.retry.attempts", { count: document.attempt })}
            </p>
            <RetryButton document={document} />
          </div>
        )}
        {processing && (
          <p className="mt-3 text-sm text-slate-600">{t("documents.detail.processing")}</p>
        )}
        {document.parent_id && (
          <Link
            to={`/documents/${document.parent_id}`}
            className="mt-3 inline-block text-sm text-blue-900 underline"
          >
            {t("documents.detail.openEmail")}
          </Link>
        )}
        {document.kind === "eml" && !processing && document.state !== "FAILED" && (
          <div className="mt-4">
            <h2 className="mb-2 text-base font-semibold text-slate-900">
              {t("documents.attachments.title")}
            </h2>
            <EmailAttachments documentId={document.id} />
          </div>
        )}
      </Card>
      {(EDITABLE_STATES.has(document.state) ||
        document.state === "AI_PROCESSING" ||
        document.revision > 0) && (
        <Card aria-labelledby="metadata-title">
          <h2 id="metadata-title" className="mb-3 text-lg font-semibold text-slate-900">
            {t("metadata.heading")}
          </h2>
          <div className="space-y-4">
            <AutomationLog document={document} />
            <MetadataEditor document={document} />
          </div>
        </Card>
      )}
      {document.purged ? (
        <Card>
          <p role="status" className="text-sm text-slate-700">
            {t("documents.detail.purged")}
          </p>
        </Card>
      ) : (
        <div className="grid gap-6 lg:grid-cols-2">
          <Card>
            <h2 className="mb-3 text-lg font-semibold text-slate-900">
              {t("documents.detail.preview")}
            </h2>
            {previewable ? (
              <PdfPreview documentId={document.id} />
            ) : (
              <p className="text-sm text-slate-600">{t("documents.detail.noPreview")}</p>
            )}
          </Card>
          <Card>
            <h2 className="mb-3 text-lg font-semibold text-slate-900">
              {t("documents.detail.text")}
            </h2>
            <OcrPanel document={document} />
            <DocumentTexts documentId={document.id} ready={!processing} />
          </Card>
        </div>
      )}
    </div>
  );
}

function DocumentTexts({ documentId, ready }: { documentId: string; ready: boolean }) {
  const { t } = useTranslation();
  const texts = useQuery({
    queryKey: ["documents", documentId, "texts", ready],
    enabled: ready,
    queryFn: async () => {
      const { data, response } = await api.GET("/api/v1/documents/{document_id}/texts", {
        params: { path: { document_id: documentId } },
      });
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
  if (!ready) return <p className="text-sm text-slate-600">{t("documents.detail.processing")}</p>;
  if (texts.isPending) return <p className="text-sm text-slate-600">{t("status.loading")}</p>;
  if (texts.isError) {
    return (
      <p role="alert" className="text-sm text-red-800">
        {t("documents.detail.textError")}
      </p>
    );
  }
  if (texts.data.length === 0) {
    return <p className="text-sm text-slate-600">{t("documents.detail.noText")}</p>;
  }
  return (
    <div className="max-h-[80vh] space-y-4 overflow-auto">
      {texts.data.map((page) => (
        <section key={page.page} aria-label={t("documents.detail.page", { number: page.page })}>
          <h3 className="text-sm font-medium text-slate-700">
            {t("documents.detail.page", { number: page.page })}
            {page.source === "ocr" && (
              <span className="ml-2 rounded bg-blue-100 px-1.5 py-0.5 text-xs text-blue-900">
                {t("documents.detail.ocr")}
              </span>
            )}
            {page.source === "ocr_model" && (
              <span className="ml-2 rounded bg-violet-100 px-1.5 py-0.5 text-xs text-violet-900">
                {t("documents.detail.ocrModel")}
              </span>
            )}
          </h3>
          <pre className="mt-1 font-sans text-sm whitespace-pre-wrap text-slate-900">
            {page.text}
          </pre>
        </section>
      ))}
    </div>
  );
}
