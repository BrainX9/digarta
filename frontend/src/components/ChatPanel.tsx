import { useQueryClient } from "@tanstack/react-query";
import type { TFunction } from "i18next";
import { useEffect, useRef, useState, type SyntheticEvent } from "react";
import { useTranslation } from "react-i18next";

import {
  applyChatProposal,
  chatQueryKey,
  rejectChatProposal,
  sendChatMessage,
  useChat,
  type ChatMessageInfo,
} from "@/api/chat";
import type { DocumentInfo, PaperlessMetadataView, RevisionContent } from "@/api/client";
import { useAIModels, usePaperlessMetadata, useRevisions } from "@/api/revisions";
import { ModelPicker, preselect, rememberModel } from "@/components/Privacy";
import { NewCorrespondent } from "@/components/NewCorrespondent";
import { TaskReason } from "@/components/TaskReason";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";

const SELECT_CLASS =
  "flex h-10 w-full rounded-md border border-slate-300 bg-white px-3 text-sm text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700";
const MAX_LENGTH = 2000;
const CHATTABLE: ReadonlySet<DocumentInfo["state"]> = new Set([
  "READY_FOR_ANALYSIS",
  "REVIEW_REQUIRED",
]);

/** Refine the metadata in a chat (FR-35, #35). Changes come as a proposal; "apply" makes a
 * revision. The chat never approves or exports. */
export function ChatPanel({
  document,
  instances,
  currentInstance,
}: {
  document: DocumentInfo;
  instances: { id: string; name: string }[];
  currentInstance: string | undefined;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const models = useAIModels(document.id);
  const history = useChat(document.id);
  const [modelId, setModelId] = useState("");
  const [instanceId, setInstanceId] = useState(
    currentInstance ?? (instances.length === 1 ? (instances[0]?.id ?? "") : ""),
  );
  const [text, setText] = useState("");
  const [pending, setPending] = useState<string | null>(null);
  const [streamed, setStreamed] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const instance = currentInstance ?? instanceId;
  const metadata = usePaperlessMetadata(instance);
  const revisions = useRevisions(document.id, document.revision);
  const currentContent = revisions.data?.[0]?.content;
  const scroller = useRef<HTMLOListElement>(null);

  const messages = history.data ?? [];
  const canChat = CHATTABLE.has(document.state) && (models.data?.length ?? 0) > 0;

  // Keep the newest message in view (0.8.0).
  useEffect(() => {
    const element = scroller.current;
    if (element) element.scrollTop = element.scrollHeight;
  }, [messages.length, pending, streamed]);
  if (!canChat && messages.length === 0) return null;
  const chosen = preselect(models.data ?? [], modelId);

  async function onSend(event: SyntheticEvent) {
    event.preventDefault();
    const content = text.trim();
    if (!content) return;
    setBusy(true);
    rememberModel(chosen);
    setMessage(null);
    setPending(content);
    setStreamed("");
    const result = await sendChatMessage(
      document.id,
      { model_id: chosen, message: content, ...(instance ? { instance_id: instance } : {}) },
      (chatEvent) => {
        if (chatEvent.kind === "delta") setStreamed((previous) => previous + chatEvent.text);
        if (chatEvent.kind === "error")
          setMessage(t(`documents.errors.${chatEvent.code}`, { defaultValue: t("chat.failed") }));
      },
    );
    if (result.kind === "ok") setText("");
    if (result.kind === "conflict")
      setMessage(t(`metadata.conflicts.${result.reason}`, { defaultValue: t("chat.failed") }));
    if (result.kind === "throttled") setMessage(t("chat.throttled"));
    if (result.kind === "error") setMessage(t("metadata.conflicts.error"));
    await queryClient.invalidateQueries({ queryKey: chatQueryKey(document.id) });
    setPending(null);
    setStreamed("");
    setBusy(false);
  }

  return (
    <section
      aria-labelledby="chat-heading"
      className="space-y-3 rounded-md border border-slate-200 p-3"
    >
      <h3 id="chat-heading" className="text-sm font-medium text-slate-900">
        {t("chat.title")}
      </h3>
      <p className="text-xs text-slate-600">{t("chat.intro")}</p>
      {(messages.length > 0 || pending) && (
        <ol
          ref={scroller}
          className="flex max-h-[60vh] flex-col gap-3 overflow-y-auto rounded-md bg-slate-50 p-3"
          aria-label={t("chat.history")}
        >
          {messages.map((entry) => (
            <ChatEntry
              key={entry.id}
              entry={entry}
              document={document}
              metadata={metadata.data}
              current={currentContent}
              canApply={CHATTABLE.has(document.state) || document.state === "APPROVED"}
              instanceName={instances.find((i) => i.id === entry.instance_id)?.name}
              onError={setMessage}
            />
          ))}
          {pending && (
            <>
              <li className={USER_BUBBLE}>{pending}</li>
              <li className={ASSISTANT_BUBBLE} aria-live="polite" aria-busy={busy}>
                {streamed || t("chat.thinking")}
              </li>
            </>
          )}
        </ol>
      )}
      {canChat && (
        <form className="space-y-2" onSubmit={(event) => void onSend(event)}>
          <div className="flex flex-col gap-2 sm:flex-row">
            <ModelPicker
              id="chat-model"
              label={t("chat.model")}
              document={document}
              value={chosen}
              onChange={setModelId}
            />
            {instances.length > 1 && !currentInstance && (
              <div className="flex-1 space-y-1">
                <Label htmlFor="chat-instance">{t("metadata.instance")}</Label>
                <select
                  id="chat-instance"
                  className={SELECT_CLASS}
                  value={instanceId}
                  onChange={(event) => {
                    setInstanceId(event.target.value);
                  }}
                >
                  <option value="">{t("metadata.choose")}</option>
                  {instances.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>
          <Label htmlFor="chat-message">{t("chat.message")}</Label>
          <textarea
            id="chat-message"
            className="min-h-20 w-full rounded-md border border-slate-300 p-2 text-sm text-slate-900"
            maxLength={MAX_LENGTH}
            value={text}
            placeholder={t("chat.placeholder")}
            onChange={(event) => {
              setText(event.target.value);
            }}
          />
          <Button type="submit" disabled={busy || !chosen || !text.trim()}>
            {busy ? t("chat.sending") : t("chat.send")}
          </Button>
        </form>
      )}
      {message && (
        <p role="alert" className="rounded-md bg-red-50 p-3 text-sm text-red-800">
          {message}
        </p>
      )}
    </section>
  );
}

const USER_BUBBLE =
  "max-w-[85%] self-end rounded-2xl rounded-br-sm bg-blue-800 px-3 py-2 text-sm whitespace-pre-wrap text-white";
const ASSISTANT_BUBBLE =
  "max-w-[85%] self-start rounded-2xl rounded-bl-sm border border-slate-200 bg-white px-3 py-2 text-sm whitespace-pre-wrap text-slate-900";

function ChatEntry({
  entry,
  document,
  metadata,
  current,
  canApply,
  instanceName,
  onError,
}: {
  entry: ChatMessageInfo;
  document: DocumentInfo;
  metadata: PaperlessMetadataView | undefined;
  current: RevisionContent | undefined;
  canApply: boolean;
  instanceName: string | undefined;
  onError: (message: string | null) => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);

  if (entry.role === "user") {
    return (
      <li className={USER_BUBBLE}>
        <span className="sr-only">{t("chat.you")}: </span>
        {entry.content}
      </li>
    );
  }
  const changes = entry.proposal ? describe(t, entry.proposal, metadata, current) : [];
  const dropped = (entry.report ?? []).filter(
    (item) => item.field !== "text" && item.field !== "task" && item.code !== "new_correspondent",
  );
  const newCorrespondent = (entry.report ?? []).find((item) => item.code === "new_correspondent");
  const task = (entry.report ?? []).find((item) => item.field === "task");
  const status = entry.applied_revision ? "applied" : entry.rejected_at ? "rejected" : "open";

  async function onApply() {
    setBusy(true);
    onError(null);
    const result = await applyChatProposal(document.id, entry.id);
    setBusy(false);
    if (result.kind === "conflict")
      onError(t(`chat.conflicts.${result.reason}`, { defaultValue: t("chat.failed") }));
    if (result.kind === "error") onError(t("metadata.conflicts.error"));
    await queryClient.invalidateQueries({ queryKey: ["documents"] });
  }

  async function onReject() {
    setBusy(true);
    onError(null);
    const ok = await rejectChatProposal(document.id, entry.id);
    setBusy(false);
    if (!ok) onError(t("metadata.conflicts.error"));
    await queryClient.invalidateQueries({ queryKey: chatQueryKey(document.id) });
  }

  return (
    <li className="flex flex-col gap-2 self-start sm:max-w-[85%]">
      <div className={`${ASSISTANT_BUBBLE} max-w-full`}>
        <span className="sr-only">{t("chat.assistant")}: </span>
        {entry.error_code ? (
          <p className="text-red-800">
            {t(`documents.errors.${entry.error_code}`, { defaultValue: t("chat.failed") })}
          </p>
        ) : (
          <p>{entry.content}</p>
        )}
        {entry.ai_external && <p className="mt-1 text-xs text-amber-900">{t("chat.external")}</p>}
      </div>
      {changes.length > 0 && (
        <section
          aria-label={t("chat.proposal")}
          className={`rounded-lg border bg-white p-3 text-sm text-slate-900 ${CARD_BORDER[status]}`}
        >
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <h4 className="font-medium">{t("chat.proposal")}</h4>
            <span className={`rounded px-1.5 py-0.5 text-xs font-medium ${BADGE[status]}`}>
              {status === "applied"
                ? t("chat.status.applied", { revision: entry.applied_revision })
                : t(`chat.status.${status}`)}
            </span>
          </div>
          <table className="w-full text-left text-sm">
            <thead className="text-xs text-slate-600">
              <tr>
                <th scope="col" className="pr-3 pb-1 font-normal">
                  {t("chat.columns.field")}
                </th>
                <th scope="col" className="pr-3 pb-1 font-normal">
                  {t("chat.columns.before")}
                </th>
                <th scope="col" className="pb-1 font-normal">
                  {t("chat.columns.after")}
                </th>
              </tr>
            </thead>
            <tbody>
              {changes.map(([label, before, after]) => (
                <tr key={label} className="border-t border-slate-100 align-top">
                  <th scope="row" className="py-1 pr-3 font-normal text-slate-600">
                    {label}
                  </th>
                  <td className="py-1 pr-3 break-words text-slate-600">{before}</td>
                  <td
                    className={`py-1 break-words ${before === after ? "" : "font-medium text-violet-900"}`}
                  >
                    {after}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {task && (
            <div className="mt-1 text-xs text-violet-900">
              <TaskReason reason={task.reason} />
            </div>
          )}
          {dropped.length > 0 && (
            <p className="mt-1 text-xs text-slate-600">
              {t("chat.dropped", { fields: dropped.map((item) => item.field).join(", ") })}
            </p>
          )}
          {status === "open" && canApply && (
            <div className="mt-2 flex gap-2">
              <Button type="button" size="sm" disabled={busy} onClick={() => void onApply()}>
                {t("chat.apply")}
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => void onReject()}
              >
                {t("chat.reject")}
              </Button>
            </div>
          )}
        </section>
      )}
      {newCorrespondent && canApply && document.revision > 0 && entry.instance_id && (
        <NewCorrespondent
          documentId={document.id}
          baseRevision={document.revision}
          instanceId={entry.instance_id}
          instanceName={instanceName}
          proposal={newCorrespondent}
        />
      )}
    </li>
  );
}

const BADGE = {
  open: "bg-blue-100 text-blue-900",
  applied: "bg-green-100 text-green-900",
  rejected: "bg-slate-200 text-slate-700",
} as const;
const CARD_BORDER = {
  open: "border-blue-300",
  applied: "border-green-300",
  rejected: "border-slate-300",
} as const;

function asText(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

/** Rows "field | before | after" of a proposal, with names from Paperless-ngx (0.8.0). */
function describe(
  t: TFunction,
  proposal: Record<string, unknown>,
  metadata: PaperlessMetadataView | undefined,
  current: RevisionContent | undefined,
): [string, string, string][] {
  const name = (items: { id: number; name: string }[] | undefined, id: unknown) =>
    id === null || id === undefined
      ? t("metadata.none")
      : (items?.find((item) => item.id === id)?.name ?? `#${asText(id)}`);
  const text = (value: unknown) =>
    value === null || value === undefined || value === "" ? "–" : asText(value);
  const tags = (ids: unknown) =>
    Array.isArray(ids) && ids.length > 0
      ? ids.map((id) => name(metadata?.tags, id)).join(", ")
      : t("metadata.none");
  const rows: [string, string, string][] = [];
  if ("title" in proposal)
    rows.push([t("metadata.title"), text(current?.title), text(proposal.title)]);
  if ("created" in proposal)
    rows.push([t("metadata.created"), text(current?.created), text(proposal.created)]);
  if ("correspondent" in proposal)
    rows.push([
      t("metadata.correspondent"),
      name(metadata?.correspondents, current?.correspondent),
      name(metadata?.correspondents, proposal.correspondent),
    ]);
  if ("document_type" in proposal)
    rows.push([
      t("metadata.documentType"),
      name(metadata?.document_types, current?.document_type),
      name(metadata?.document_types, proposal.document_type),
    ]);
  if (Array.isArray(proposal.tags))
    rows.push([t("chat.tags"), tags(current?.tags), tags(proposal.tags)]);
  const fields = proposal.custom_fields;
  if (fields && typeof fields === "object") {
    for (const [id, value] of Object.entries(fields as Record<string, unknown>)) {
      const field = metadata?.custom_fields.find((f) => String(f.id) === id);
      const show = (raw: unknown) => {
        const option = field?.select_options.find((o) => o.id === raw);
        return option ? option.label : text(raw);
      };
      const before = current?.custom_fields.find((f) => String(f.field) === id)?.value;
      rows.push([field?.name ?? `#${id}`, show(before), show(value)]);
    }
  }
  return rows;
}
