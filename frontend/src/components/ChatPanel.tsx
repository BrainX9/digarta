import { useQueryClient } from "@tanstack/react-query";
import type { TFunction } from "i18next";
import { useState, type SyntheticEvent } from "react";
import { useTranslation } from "react-i18next";

import {
  applyChatProposal,
  chatQueryKey,
  sendChatMessage,
  useChat,
  type ChatMessageInfo,
} from "@/api/chat";
import type { DocumentInfo, PaperlessMetadataView } from "@/api/client";
import { useAIModels, usePaperlessMetadata } from "@/api/revisions";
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

  const messages = history.data ?? [];
  const canChat = CHATTABLE.has(document.state) && (models.data?.length ?? 0) > 0;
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
        <ol className="space-y-2" aria-label={t("chat.history")}>
          {messages.map((entry) => (
            <ChatEntry
              key={entry.id}
              entry={entry}
              document={document}
              metadata={metadata.data}
              canApply={CHATTABLE.has(document.state) || document.state === "APPROVED"}
              instanceName={instances.find((i) => i.id === entry.instance_id)?.name}
              onError={setMessage}
            />
          ))}
          {pending && (
            <>
              <li className="ml-8 rounded-md bg-blue-50 p-2 text-sm whitespace-pre-wrap text-slate-900">
                {pending}
              </li>
              <li
                className="mr-8 rounded-md bg-slate-50 p-2 text-sm whitespace-pre-wrap text-slate-900"
                aria-live="polite"
                aria-busy={busy}
              >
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

function ChatEntry({
  entry,
  document,
  metadata,
  canApply,
  instanceName,
  onError,
}: {
  entry: ChatMessageInfo;
  document: DocumentInfo;
  metadata: PaperlessMetadataView | undefined;
  canApply: boolean;
  instanceName: string | undefined;
  onError: (message: string | null) => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);

  if (entry.role === "user") {
    return (
      <li className="ml-8 rounded-md bg-blue-50 p-2 text-sm whitespace-pre-wrap text-slate-900">
        <span className="sr-only">{t("chat.you")}: </span>
        {entry.content}
      </li>
    );
  }
  const changes = entry.proposal ? describe(t, entry.proposal, metadata) : [];
  const dropped = (entry.report ?? []).filter(
    (item) => item.field !== "text" && item.field !== "task" && item.code !== "new_correspondent",
  );
  const newCorrespondent = (entry.report ?? []).find((item) => item.code === "new_correspondent");
  const task = (entry.report ?? []).find((item) => item.field === "task");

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

  return (
    <li className="mr-8 space-y-1 rounded-md bg-slate-50 p-2 text-sm text-slate-900">
      <span className="sr-only">{t("chat.assistant")}: </span>
      {entry.error_code ? (
        <p className="text-red-800">
          {t(`documents.errors.${entry.error_code}`, { defaultValue: t("chat.failed") })}
        </p>
      ) : (
        <p className="whitespace-pre-wrap">{entry.content}</p>
      )}
      {entry.ai_external && <p className="text-xs text-amber-900">{t("chat.external")}</p>}
      {changes.length > 0 && (
        <div className="rounded border border-violet-200 bg-violet-50 p-2">
          <p className="font-medium text-violet-900">{t("chat.proposal")}</p>
          <ul className="list-disc pl-5 text-violet-900">
            {changes.map(([label, value]) => (
              <li key={label}>
                {label}: {value}
              </li>
            ))}
          </ul>
          {task && (
            <div className="mt-1 text-xs text-violet-900">
              <TaskReason reason={task.reason} />
            </div>
          )}
          {dropped.length > 0 && (
            <p className="mt-1 text-xs text-violet-900">
              {t("chat.dropped", { fields: dropped.map((item) => item.field).join(", ") })}
            </p>
          )}
          {entry.applied_revision ? (
            <p className="mt-1 text-xs text-green-800">
              {t("chat.applied", { revision: entry.applied_revision })}
            </p>
          ) : (
            canApply && (
              <Button
                type="button"
                size="sm"
                className="mt-2"
                disabled={busy}
                onClick={() => void onApply()}
              >
                {t("chat.apply")}
              </Button>
            )
          )}
        </div>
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

function asText(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

/** Readable "field: new value" lines of a proposal, with names from Paperless-ngx. */
function describe(
  t: TFunction,
  proposal: Record<string, unknown>,
  metadata: PaperlessMetadataView | undefined,
): [string, string][] {
  const name = (items: { id: number; name: string }[] | undefined, id: unknown) =>
    id === null || id === undefined
      ? t("metadata.none")
      : (items?.find((item) => item.id === id)?.name ?? `#${asText(id)}`);
  const lines: [string, string][] = [];
  if ("title" in proposal) lines.push([t("metadata.title"), asText(proposal.title)]);
  if ("created" in proposal)
    lines.push([t("metadata.created"), proposal.created ? asText(proposal.created) : "–"]);
  if ("correspondent" in proposal)
    lines.push([
      t("metadata.correspondent"),
      name(metadata?.correspondents, proposal.correspondent),
    ]);
  if ("document_type" in proposal)
    lines.push([
      t("metadata.documentType"),
      name(metadata?.document_types, proposal.document_type),
    ]);
  if (Array.isArray(proposal.tags))
    lines.push([
      t("chat.tags"),
      proposal.tags.map((id) => name(metadata?.tags, id)).join(", ") || t("metadata.none"),
    ]);
  const fields = proposal.custom_fields;
  if (fields && typeof fields === "object") {
    for (const [id, value] of Object.entries(fields as Record<string, unknown>)) {
      const field = metadata?.custom_fields.find((f) => String(f.id) === id);
      const option = field?.select_options.find((o) => o.id === value);
      lines.push([
        field?.name ?? `#${id}`,
        option ? option.label : value === null ? "–" : asText(value),
      ]);
    }
  }
  return lines;
}
