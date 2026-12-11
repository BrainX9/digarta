import { useQueryClient } from "@tanstack/react-query";
import type { TFunction } from "i18next";
import { useMemo, useState, type ReactNode, type SyntheticEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import type {
  DocumentInfo,
  FieldErrorInfo,
  PaperlessMetadataView,
  RevisionContent,
  RevisionInfo,
} from "@/api/client";
import { usePaperless } from "@/api/paperless";
import {
  approveRevision,
  revokeApproval,
  startExport,
  saveRevision,
  startSuggestion,
  useAIModels,
  usePaperlessMetadata,
  useRevisions,
  type ChangeResult,
} from "@/api/revisions";
import { ChatPanel } from "@/components/ChatPanel";
import { RuleCandidatePrompt } from "@/components/RuleCandidate";
import { RuleCheck } from "@/components/RuleCheck";
import { suggestFromRules } from "@/api/rules";
import { NewCorrespondent } from "@/components/NewCorrespondent";
import { TaskReason } from "@/components/TaskReason";
import { ModelPicker, preselect, rememberModel } from "@/components/Privacy";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export const EDITABLE_STATES: ReadonlySet<DocumentInfo["state"]> = new Set([
  "READY_FOR_ANALYSIS",
  "REVIEW_REQUIRED",
  "APPROVED",
]);

type CustomField = PaperlessMetadataView["custom_fields"][number];

interface Draft {
  title: string;
  created: string;
  correspondent: string;
  documentType: string;
  tags: number[];
  asn: string;
  custom: { field: number; value: unknown }[];
}

export const SELECT_CLASS =
  "flex h-10 w-full rounded-md border border-slate-300 bg-white px-3 text-sm text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700";

function titleFrom(filename: string | null | undefined): string {
  return (filename ?? "").replace(/\.[A-Za-z0-9]{1,5}$/, "").slice(0, 128);
}

function draftOf(content: RevisionContent | undefined, filename: string | null | undefined): Draft {
  return {
    title: content?.title ?? titleFrom(filename),
    created: content?.created ?? "",
    correspondent: content?.correspondent ? String(content.correspondent) : "",
    documentType: content?.document_type ? String(content.document_type) : "",
    tags: content?.tags ?? [],
    asn:
      content?.archive_serial_number === null || content?.archive_serial_number === undefined
        ? ""
        : String(content.archive_serial_number),
    custom: (content?.custom_fields ?? []).map((item) => ({
      field: item.field,
      value: item.value,
    })),
  };
}

function contentOf(draft: Draft, instanceId: string): RevisionContent {
  return {
    instance_id: instanceId,
    title: draft.title.trim(),
    created: draft.created || null,
    correspondent: draft.correspondent ? Number(draft.correspondent) : null,
    document_type: draft.documentType ? Number(draft.documentType) : null,
    tags: draft.tags,
    archive_serial_number: draft.asn.trim() === "" ? null : Number(draft.asn),
    custom_fields: draft.custom.map((item) => ({ field: item.field, value: item.value })),
  };
}

export function errorText(t: TFunction, code: string): string {
  return t(`metadata.fieldErrors.${code}`, { defaultValue: t("metadata.fieldErrors.invalid") });
}

/** Metadata form, revision history and approval of one document (FR-42, FR-43, #28). */
export function MetadataEditor({ document }: { document: DocumentInfo }) {
  const { t } = useTranslation();
  const overview = usePaperless();
  const revisions = useRevisions(document.id, document.revision);
  const current = revisions.data?.[0];
  const connected = (overview.data?.instances ?? []).filter((i) => i.connection);
  // Kept here: a saved revision remounts the form, and the confirmation must survive that.
  const [savedRevision, setSavedRevision] = useState<number | null>(null);

  if (overview.isPending || (document.revision > 0 && revisions.isPending)) {
    return <p className="text-sm text-slate-600">{t("status.loading")}</p>;
  }
  if (overview.isError || revisions.isError) {
    return (
      <p role="alert" className="text-sm text-red-800">
        {t("metadata.loadError")}
      </p>
    );
  }
  const editable = EDITABLE_STATES.has(document.state);
  return (
    <div className="space-y-4">
      {document.approved_revision && document.approved_at && (
        <ApprovalBanner
          document={document}
          instanceId={current?.instance_id}
          instanceUrl={overview.data.instances.find((i) => i.id === current?.instance_id)?.base_url}
        />
      )}
      {editable && connected.length === 0 && (
        <p role="alert" className="rounded-md bg-amber-50 p-3 text-sm text-amber-900">
          {t("metadata.notConnected")}
        </p>
      )}
      {connected.length > 0 && SUGGESTABLE.has(document.state) && (
        <SuggestionPanel
          document={document}
          instances={connected.map((i) => ({ id: i.id, name: i.name }))}
          currentInstance={current?.instance_id}
        />
      )}
      {connected.length > 0 && (
        <ChatPanel
          document={document}
          instances={connected.map((i) => ({ id: i.id, name: i.name }))}
          currentInstance={current?.instance_id}
        />
      )}
      {(current?.source === "ai" || current?.source === "rules") && editable && (
        <SuggestionNotice
          revision={current}
          documentId={document.id}
          instanceName={connected.find((i) => i.id === current.instance_id)?.name}
          onApplied={setSavedRevision}
        />
      )}
      {current && editable && (
        <RuleCandidatePrompt key={current.number} document={document} revision={current} />
      )}
      {editable && connected.length > 0 && (
        <MetadataForm
          // A new revision (from here or elsewhere) resets the form to it.
          key={String(document.revision)}
          document={document}
          current={current}
          suggestion={revisions.data?.find((r) => r.source !== "manual")}
          instances={connected.map((i) => ({ id: i.id, name: i.name }))}
          saved={savedRevision === document.revision}
          onSaved={setSavedRevision}
        />
      )}
      {revisions.data && revisions.data.length > 0 && <RevisionList revisions={revisions.data} />}
    </div>
  );
}

const SUGGESTABLE: ReadonlySet<DocumentInfo["state"]> = new Set([
  "READY_FOR_ANALYSIS",
  "REVIEW_REQUIRED",
  "AI_PROCESSING",
]);

/** Starts an AI suggestion (#32); the result arrives as a new revision. */
function SuggestionPanel({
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
  const [modelId, setModelId] = useState("");
  const [instanceId, setInstanceId] = useState(
    currentInstance ?? (instances.length === 1 ? (instances[0]?.id ?? "") : ""),
  );
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  if (document.state === "AI_PROCESSING") {
    return (
      <p role="status" className="rounded-md bg-blue-50 p-3 text-sm text-blue-900">
        {t("metadata.suggest.running")}
      </p>
    );
  }
  const available = models.data ?? [];
  const chosen = preselect(available, modelId);

  async function onStart() {
    setBusy(true);
    rememberModel(chosen);
    const result = await startSuggestion(document.id, chosen, instanceId || undefined);
    setBusy(false);
    setMessage(conflictMessage(t, result));
    await queryClient.invalidateQueries({ queryKey: ["documents"] });
  }

  async function onRules() {
    setBusy(true);
    const result = await suggestFromRules(document.id, instanceId || undefined);
    setBusy(false);
    setMessage(
      result.kind === "ok"
        ? null
        : t(`rules.errors.${result.code}`, {
            defaultValue: conflictMessage(t, { kind: "error" }) ?? "",
          }),
    );
    await queryClient.invalidateQueries({ queryKey: ["documents"] });
  }

  return (
    <div className="rounded-md border border-slate-200 p-3">
      <p className="text-sm font-medium text-slate-900">{t("metadata.suggest.title")}</p>
      {available.length > 0 && (
        <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:items-end">
          <ModelPicker
            id="suggest-model"
            label={t("metadata.suggest.model")}
            document={document}
            value={chosen}
            onChange={setModelId}
          />
          {instances.length > 1 && !currentInstance && (
            <div className="flex-1 space-y-1">
              <Label htmlFor="suggest-instance">{t("metadata.instance")}</Label>
              <select
                id="suggest-instance"
                className={SELECT_CLASS}
                value={instanceId}
                onChange={(event) => {
                  setInstanceId(event.target.value);
                }}
              >
                <option value="">{t("metadata.choose")}</option>
                {instances.map((instance) => (
                  <option key={instance.id} value={instance.id}>
                    {instance.name}
                  </option>
                ))}
              </select>
            </div>
          )}
          <Button type="button" disabled={busy || !chosen} onClick={() => void onStart()}>
            {t("metadata.suggest.start")}
          </Button>
        </div>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={busy || (!instanceId && instances.length > 1)}
          onClick={() => void onRules()}
        >
          {t("metadata.suggest.fromRules")}
        </Button>
        <RuleCheck documentId={document.id} instanceId={instanceId} />
      </div>
      {message && (
        <p role="alert" className="mt-2 rounded-md bg-red-50 p-3 text-sm text-red-800">
          {message}
        </p>
      )}
    </div>
  );
}

/** What an AI suggestion left out, so the user checks those fields by hand. */
function SuggestionNotice({
  revision,
  documentId,
  instanceName,
  onApplied,
}: {
  revision: RevisionInfo;
  documentId: string;
  instanceName: string | undefined;
  onApplied: (revision: number) => void;
}) {
  const { t } = useTranslation();
  const dropped = revision.report.filter(
    (item) =>
      item.field !== "text" &&
      item.field !== "task" &&
      item.code !== "new_correspondent" &&
      item.code !== "rule_conflict" &&
      item.code !== "alternative",
  );
  const conflicts = revision.report.filter((item) => item.code === "rule_conflict");
  const newCorrespondent = revision.report.find((item) => item.code === "new_correspondent");
  const truncated = revision.report.some((item) => item.field === "text");
  const task = revision.report.find((item) => item.field === "task");
  return (
    <div className="rounded-md bg-violet-50 p-3 text-sm text-violet-900">
      <p className="font-medium">{t("metadata.suggest.notice", { number: revision.number })}</p>
      <p>
        {revision.source === "rules"
          ? t("metadata.suggest.madeByRules")
          : t(
              revision.ai_external ? "metadata.suggest.madeExternal" : "metadata.suggest.madeLocal",
            )}
      </p>
      {truncated && <p>{t("metadata.suggest.truncated")}</p>}
      {task && <TaskReason reason={task.reason} />}
      {dropped.length > 0 && (
        <>
          <p>{t("metadata.suggest.dropped")}</p>
          <ul className="list-disc pl-5">
            {dropped.map((item) => (
              <li key={`${item.field}-${item.code}`}>
                <span className="font-mono">{item.field}</span>: {errorText(t, item.code)}
              </li>
            ))}
          </ul>
        </>
      )}
      {conflicts.length > 0 && (
        <div>
          <p>{t("metadata.suggest.ruleConflicts")}</p>
          <ul className="list-disc pl-5">
            {conflicts.map((item) => (
              <li key={item.field}>
                {fieldLabel(t, item.field)}:{" "}
                {t("metadata.suggest.ruleConflictCount", { count: item.rules?.length ?? 0 })}
              </li>
            ))}
          </ul>
        </div>
      )}
      {newCorrespondent && (
        <NewCorrespondent
          documentId={documentId}
          baseRevision={revision.number}
          instanceId={revision.instance_id}
          instanceName={instanceName}
          proposal={newCorrespondent}
          onApplied={onApplied}
        />
      )}
    </div>
  );
}

const TRANSFERRING: ReadonlySet<DocumentInfo["state"]> = new Set([
  "EXPORTING",
  "EXPORT_VERIFYING",
  "RECONCILING",
]);

function ApprovalBanner({
  document,
  instanceId,
  instanceUrl,
}: {
  document: DocumentInfo;
  instanceId: string | undefined;
  instanceUrl: string | undefined;
}) {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const when = new Intl.DateTimeFormat(i18n.language, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(document.approved_at ?? ""));

  async function act(action: () => Promise<ChangeResult>) {
    setBusy(true);
    const result = await action();
    setBusy(false);
    setMessage(conflictMessage(t, result));
    await queryClient.invalidateQueries({ queryKey: ["documents"] });
  }

  const paperlessId = document.paperless_document_id;
  return (
    <div className="rounded-md border border-green-200 bg-green-50 p-3 text-sm">
      <p className="font-medium text-green-900">
        {t("metadata.approvedBanner", { revision: document.approved_revision, when })}
      </p>
      {document.state === "APPROVED" && (
        <div className="mt-2 flex flex-wrap gap-2">
          <Button
            size="sm"
            disabled={busy}
            onClick={() => void act(() => startExport(document.id))}
          >
            {t("metadata.export.start")}
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() => void act(() => revokeApproval(document.id))}
          >
            {t("metadata.revoke")}
          </Button>
        </div>
      )}
      {TRANSFERRING.has(document.state) && (
        <p role="status" className="mt-2 text-slate-700">
          {t(
            document.state === "RECONCILING"
              ? "metadata.export.reconciling"
              : "metadata.export.running",
          )}
        </p>
      )}
      {document.state === "COMPLETED" && paperlessId && (
        <p className="mt-2 text-green-900">
          {instanceUrl ? (
            <a
              className="underline"
              href={`${instanceUrl}/documents/${String(paperlessId)}/details`}
              target="_blank"
              rel="noreferrer noopener"
            >
              {t("metadata.export.done", { id: paperlessId })}
            </a>
          ) : (
            t("metadata.export.done", { id: paperlessId })
          )}
          {document.export_result === "already_present" && (
            <span className="block text-slate-700">{t("metadata.export.alreadyPresent")}</span>
          )}
          {document.export_result === "found_by_checksum" && (
            <span className="block text-slate-700">{t("metadata.export.foundByChecksum")}</span>
          )}
        </p>
      )}
      {document.state === "COMPLETED" && paperlessId && instanceId && (
        // 0.6.5: the one place to change a transferred document (task flag, due date, metadata).
        <Link
          className="mt-2 inline-flex h-8 items-center rounded-md border border-slate-300 bg-white px-3 text-sm text-slate-900"
          to={`/tasks/${instanceId}/${String(paperlessId)}`}
        >
          {t("metadata.export.edit")}
        </Link>
      )}
      {message && (
        <p role="alert" className="mt-2 text-red-800">
          {message}
        </p>
      )}
    </div>
  );
}

function conflictMessage(t: TFunction, result: ChangeResult): string | null {
  if (result.kind === "conflict") return t(`metadata.conflicts.${result.reason}`);
  if (result.kind === "invalid") return t("metadata.conflicts.invalid");
  if (result.kind === "error") return t("metadata.conflicts.error");
  return null;
}

function MetadataForm({
  document,
  current,
  suggestion,
  instances,
  saved,
  onSaved,
}: {
  document: DocumentInfo;
  current: RevisionInfo | undefined;
  suggestion: RevisionInfo | undefined;
  instances: { id: string; name: string }[];
  saved: boolean;
  onSaved: (revision: number | null) => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const initial = useMemo(
    () => draftOf(current?.content, document.filename),
    [current, document.filename],
  );
  // A saved instance that is no longer available is never replaced silently (0.5.0).
  const savedMissing =
    current?.instance_id !== undefined && !instances.some((i) => i.id === current.instance_id);
  const [instanceId, setInstanceId] = useState(
    savedMissing
      ? ""
      : (current?.instance_id ?? (instances.length === 1 ? (instances[0]?.id ?? "") : "")),
  );
  const [draft, setDraft] = useState<Draft>(initial);
  // 0.8.0: the AI's title when the current one was kept (meaningful file name or own title).
  const titleAlternative = current?.report.find(
    (item) => item.field === "title" && item.code === "alternative",
  )?.name;
  const [errors, setErrors] = useState<FieldErrorInfo[]>([]);
  const [message, setMessage] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const metadata = usePaperlessMetadata(instanceId);
  const dirty =
    JSON.stringify(draft) !== JSON.stringify(initial) ||
    instanceId !== (current?.instance_id ?? instanceId);

  function update(changes: Partial<Draft>) {
    setDraft({ ...draft, ...changes });
    onSaved(null);
  }

  function fieldError(field: string): string | undefined {
    const error = errors.find(
      (e) =>
        e.field === field || e.field.startsWith(`${field}[`) || e.field.startsWith(`${field}.`),
    );
    return error ? errorText(t, error.code) : undefined;
  }

  async function refreshDocument() {
    await queryClient.invalidateQueries({ queryKey: ["documents"] });
  }

  async function onSave(event: SyntheticEvent) {
    event.preventDefault();
    setBusy(true);
    const result = await saveRevision(document.id, document.revision, contentOf(draft, instanceId));
    setBusy(false);
    setErrors(result.kind === "invalid" || result.kind === "conflict" ? result.errors : []);
    setMessage(conflictMessage(t, result));
    if (result.kind === "ok") {
      onSaved(result.document.revision);
      await refreshDocument();
    }
  }

  async function onApprove() {
    if (!current) return;
    setBusy(true);
    const result = await approveRevision(document.id, current.number);
    setBusy(false);
    setConfirming(false);
    setErrors(result.kind === "conflict" ? result.errors : []);
    setMessage(conflictMessage(t, result));
    await refreshDocument();
  }

  const data = metadata.data;
  const canApprove = document.state === "REVIEW_REQUIRED" && current !== undefined && !dirty;

  return (
    <form className="space-y-4" noValidate onSubmit={(e) => void onSave(e)}>
      {savedMissing && (
        <p role="alert" className="rounded-md bg-amber-50 p-3 text-sm text-amber-900">
          {t("metadata.instanceGone")}
        </p>
      )}
      {(instances.length > 1 || savedMissing) && (
        <div className="space-y-2">
          <Label htmlFor="meta-instance">{t("metadata.instance")}</Label>
          <select
            id="meta-instance"
            className={SELECT_CLASS}
            value={instanceId}
            onChange={(event) => {
              setInstanceId(event.target.value);
              onSaved(null);
            }}
          >
            <option value="">{t("metadata.choose")}</option>
            {instances.map((instance) => (
              <option key={instance.id} value={instance.id}>
                {instance.name}
              </option>
            ))}
          </select>
        </div>
      )}
      {instanceId && metadata.isPending && (
        <p className="text-sm text-slate-600">{t("status.loading")}</p>
      )}
      {instanceId && metadata.isError && (
        <p role="alert" className="text-sm text-red-800">
          {t("metadata.loadError")}
        </p>
      )}
      {data && !data.status.refreshed_at && (
        <p role="alert" className="rounded-md bg-amber-50 p-3 text-sm text-amber-900">
          {t("metadata.conflicts.metadata_unavailable")}
        </p>
      )}
      {data && (
        <>
          <TextField
            id="meta-title"
            label={t("metadata.title")}
            badge={<OriginBadge info={current?.provenance.title} />}
            value={draft.title}
            maxLength={128}
            error={fieldError("title")}
            onChange={(title) => {
              update({ title });
            }}
          />
          {titleAlternative && titleAlternative !== draft.title && (
            <p className="-mt-2 flex flex-wrap items-center gap-2 text-sm text-violet-900">
              {t("metadata.titleAlternative", { title: titleAlternative })}
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => {
                  update({ title: titleAlternative });
                }}
              >
                {t("metadata.useTitle")}
              </Button>
            </p>
          )}
          <div className="grid gap-4 sm:grid-cols-2">
            <TextField
              id="meta-created"
              label={t("metadata.created")}
              badge={<OriginBadge info={current?.provenance.created} />}
              type="date"
              value={draft.created}
              error={fieldError("created")}
              onChange={(created) => {
                update({ created });
              }}
            />
            <TextField
              id="meta-asn"
              label={t("metadata.asn")}
              inputMode="numeric"
              value={draft.asn}
              error={fieldError("archive_serial_number")}
              onChange={(asn) => {
                update({ asn: asn.replace(/\D/g, "") });
              }}
            />
            <SelectField
              id="meta-correspondent"
              label={t("metadata.correspondent")}
              badge={<OriginBadge info={current?.provenance.correspondent} />}
              value={draft.correspondent}
              options={data.correspondents}
              error={fieldError("correspondent")}
              onChange={(correspondent) => {
                update({ correspondent });
              }}
            />
            <SelectField
              id="meta-type"
              label={t("metadata.documentType")}
              badge={<OriginBadge info={current?.provenance.document_type} />}
              value={draft.documentType}
              options={data.document_types}
              error={fieldError("document_type")}
              onChange={(documentType) => {
                update({ documentType });
              }}
            />
          </div>
          <TagPicker
            tags={data.tags}
            selected={draft.tags}
            error={fieldError("tags")}
            onChange={(tags) => {
              update({ tags });
            }}
          />
          <RuleTags provenance={current?.provenance} tags={data.tags} />
          {data.task_field == null && (
            <p className="text-xs text-slate-600">{t("metadata.taskFieldMissing")}</p>
          )}
          {data.task_field != null && (
            <TaskCheckbox
              fieldId={data.task_field}
              values={draft.custom}
              error={fieldError(
                `custom_fields[${String(draft.custom.findIndex((v) => v.field === data.task_field))}]`,
              )}
              onChange={(custom) => {
                update({ custom });
              }}
            />
          )}
          <CustomFields
            fields={data.custom_fields}
            hidden={data.task_field == null ? [] : [data.task_field]}
            provenance={current?.provenance}
            values={draft.custom}
            errorFor={(index) => fieldError(`custom_fields[${String(index)}]`)}
            onChange={(custom) => {
              update({ custom });
            }}
          />
        </>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" disabled={busy || !data || !instanceId || !draft.title.trim()}>
          {t("metadata.save")}
        </Button>
        {canApprove && !confirming && (
          <Button
            type="button"
            variant="outline"
            disabled={busy}
            onClick={() => {
              setConfirming(true);
            }}
          >
            {t("metadata.approve")}
          </Button>
        )}
        {dirty && document.state === "APPROVED" && (
          <span className="text-sm text-amber-900">{t("metadata.changeVoidsApproval")}</span>
        )}
      </div>
      {saved && (
        <p role="status" className="text-sm text-green-800">
          {t("metadata.saved", { revision: document.revision })}
        </p>
      )}
      {message && (
        <p role="alert" className="rounded-md bg-red-50 p-3 text-sm text-red-800">
          {message}
        </p>
      )}
      {confirming && current && data && (
        <ApprovalDialog
          revision={current}
          suggestion={suggestion}
          metadata={data}
          busy={busy}
          onConfirm={() => void onApprove()}
          onCancel={() => {
            setConfirming(false);
          }}
        />
      )}
    </form>
  );
}

export function TextField({
  id,
  label,
  value,
  error,
  onChange,
  type = "text",
  maxLength,
  inputMode,
  badge,
}: {
  id: string;
  label: string;
  value: string;
  error: string | undefined;
  onChange: (value: string) => void;
  type?: string;
  maxLength?: number;
  inputMode?: "numeric" | "decimal";
  badge?: ReactNode;
}) {
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <Label htmlFor={id}>{label}</Label>
        {badge}
      </div>
      <Input
        id={id}
        type={type}
        value={value}
        maxLength={maxLength}
        inputMode={inputMode}
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? `${id}-error` : undefined}
        onChange={(event) => {
          onChange(event.target.value);
        }}
      />
      {error && (
        <p id={`${id}-error`} className="text-sm text-red-700">
          {error}
        </p>
      )}
    </div>
  );
}

export function SelectField({
  id,
  label,
  value,
  options,
  error,
  onChange,
  badge,
}: {
  id: string;
  label: string;
  value: string;
  options: { id: number; name: string }[];
  error: string | undefined;
  onChange: (value: string) => void;
  badge?: ReactNode;
}) {
  const { t } = useTranslation();
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <Label htmlFor={id}>{label}</Label>
        {badge}
      </div>
      <select
        id={id}
        className={SELECT_CLASS}
        value={value}
        aria-invalid={error ? true : undefined}
        onChange={(event) => {
          onChange(event.target.value);
        }}
      >
        <option value="">{t("metadata.none")}</option>
        {options.map((option) => (
          <option key={option.id} value={String(option.id)}>
            {option.name}
          </option>
        ))}
      </select>
      {error && <p className="text-sm text-red-700">{error}</p>}
    </div>
  );
}

export function TagPicker({
  tags,
  selected,
  error,
  onChange,
}: {
  tags: PaperlessMetadataView["tags"];
  selected: number[];
  error: string | undefined;
  onChange: (tags: number[]) => void;
}) {
  const { t } = useTranslation();
  const [filter, setFilter] = useState("");
  const visible = tags.filter((tag) => tag.name.toLowerCase().includes(filter.toLowerCase()));
  return (
    <fieldset className="space-y-2">
      <legend className="text-sm font-medium text-slate-900">
        {t("metadata.tags", { count: selected.length })}
      </legend>
      {tags.length > 8 && (
        <Input
          aria-label={t("metadata.filterTags")}
          placeholder={t("metadata.filterTags")}
          value={filter}
          onChange={(event) => {
            setFilter(event.target.value);
          }}
        />
      )}
      <div className="flex max-h-48 flex-wrap gap-2 overflow-auto">
        {visible.map((tag) => (
          <label
            key={tag.id}
            className="flex items-center gap-1.5 rounded border border-slate-200 px-2 py-1 text-sm"
          >
            <input
              type="checkbox"
              checked={selected.includes(tag.id)}
              onChange={(event) => {
                onChange(
                  event.target.checked
                    ? [...selected, tag.id]
                    : selected.filter((id) => id !== tag.id),
                );
              }}
            />
            {tag.name}
          </label>
        ))}
        {tags.length === 0 && <p className="text-sm text-slate-600">{t("metadata.noTags")}</p>}
      </div>
      {error && <p className="text-sm text-red-700">{error}</p>}
    </fieldset>
  );
}

/** The task field as one checkbox (0.6.0, ADR-0015); unticking sets it to false. */
function TaskCheckbox({
  fieldId,
  values,
  error,
  onChange,
}: {
  fieldId: number;
  values: { field: number; value: unknown }[];
  error: string | undefined;
  onChange: (values: { field: number; value: unknown }[]) => void;
}) {
  const { t } = useTranslation();
  const checked = values.some((v) => v.field === fieldId && v.value === true);
  return (
    <div>
      <label className="flex items-center gap-2 text-sm font-medium text-slate-900">
        <input
          type="checkbox"
          className="h-4 w-4"
          checked={checked}
          aria-invalid={error ? true : undefined}
          onChange={(event) => {
            const value = event.target.checked;
            onChange(
              values.some((v) => v.field === fieldId)
                ? values.map((v) => (v.field === fieldId ? { ...v, value } : v))
                : [...values, { field: fieldId, value }],
            );
          }}
        />
        {t("metadata.taskField")}
      </label>
      {error && <p className="mt-1 text-sm text-red-800">{error}</p>}
    </div>
  );
}

export function CustomFields({
  fields,
  hidden,
  locked = [],
  values,
  errorFor,
  onChange,
  provenance,
}: {
  fields: CustomField[];
  hidden: readonly number[]; // shown elsewhere (task checkbox, due date)
  locked?: readonly number[]; // set in Paperless-ngx but not shown: never offered to add
  values: { field: number; value: unknown }[];
  errorFor: (index: number) => string | undefined;
  onChange: (values: { field: number; value: unknown }[]) => void;
  provenance?: RevisionInfo["provenance"] | undefined;
}) {
  const { t } = useTranslation();
  const [adding, setAdding] = useState("");
  const unused = fields.filter(
    (f) =>
      !hidden.includes(f.id) && !locked.includes(f.id) && !values.some((v) => v.field === f.id),
  );
  if (fields.every((f) => hidden.includes(f.id))) return null;
  return (
    <fieldset className="space-y-3">
      <legend className="text-sm font-medium text-slate-900">{t("metadata.customFields")}</legend>
      {values.map((item, index) => {
        if (hidden.includes(item.field)) return null;
        const definition = fields.find((f) => f.id === item.field);
        return (
          <div key={item.field} className="flex items-end gap-2">
            <div className="flex-1">
              <CustomFieldInput
                field={definition}
                fieldId={item.field}
                value={item.value}
                badge={<OriginBadge info={provenance?.[`custom_fields.${String(item.field)}`]} />}
                error={errorFor(index)}
                onChange={(value) => {
                  onChange(values.map((v, i) => (i === index ? { ...v, value } : v)));
                }}
              />
            </div>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              aria-label={t("metadata.removeField", { name: definition?.name ?? item.field })}
              onClick={() => {
                onChange(values.filter((_, i) => i !== index));
              }}
            >
              ×
            </Button>
          </div>
        );
      })}
      {unused.length > 0 && (
        <div className="flex gap-2">
          <select
            aria-label={t("metadata.addField")}
            className={SELECT_CLASS}
            value={adding}
            onChange={(event) => {
              setAdding(event.target.value);
            }}
          >
            <option value="">{t("metadata.addField")}</option>
            {unused.map((f) => (
              <option key={f.id} value={String(f.id)}>
                {f.name}
              </option>
            ))}
          </select>
          <Button
            type="button"
            variant="outline"
            disabled={!adding}
            onClick={() => {
              onChange([...values, { field: Number(adding), value: null }]);
              setAdding("");
            }}
          >
            {t("metadata.add")}
          </Button>
        </div>
      )}
    </fieldset>
  );
}

export function CustomFieldInput({
  field,
  fieldId,
  value,
  error,
  onChange,
  badge,
}: {
  field: CustomField | undefined;
  fieldId: number;
  value: unknown;
  error: string | undefined;
  onChange: (value: unknown) => void;
  badge?: ReactNode;
}) {
  const { t } = useTranslation();
  const id = `custom-${String(fieldId)}`;
  const label = field?.name ?? t("metadata.unknownField", { id: fieldId });
  const text = typeof value === "string" ? value : "";
  const common = {
    id,
    "aria-invalid": error ? true : undefined,
    "aria-describedby": error ? `${id}-error` : undefined,
  };
  let input;
  switch (field?.data_type) {
    case "boolean":
      input = (
        <input
          {...common}
          type="checkbox"
          checked={value === true}
          onChange={(event) => {
            onChange(event.target.checked);
          }}
        />
      );
      break;
    case "longtext":
      input = (
        <textarea
          {...common}
          className="w-full rounded-md border border-slate-300 p-2 text-sm"
          rows={3}
          maxLength={10000}
          value={text}
          onChange={(event) => {
            onChange(event.target.value || null);
          }}
        />
      );
      break;
    case "select":
      input = (
        <select
          {...common}
          className={SELECT_CLASS}
          value={text}
          onChange={(event) => {
            onChange(event.target.value || null);
          }}
        >
          <option value="">{t("metadata.none")}</option>
          {field.select_options.map((option) => (
            <option key={option.id} value={option.id}>
              {option.label}
            </option>
          ))}
        </select>
      );
      break;
    case "integer":
    case "float":
      input = (
        <Input
          {...common}
          type="number"
          step={field.data_type === "integer" ? 1 : "any"}
          value={typeof value === "number" ? String(value) : ""}
          onChange={(event) => {
            const raw = event.target.value;
            onChange(raw === "" ? null : Number(raw));
          }}
        />
      );
      break;
    case "documentlink":
      input = <DocumentLinkInput common={common} value={value} onChange={onChange} />;
      break;
    default:
      input = (
        <Input
          {...common}
          type={field?.data_type === "date" ? "date" : field?.data_type === "url" ? "url" : "text"}
          placeholder={field?.data_type === "monetary" ? "EUR12.50" : undefined}
          maxLength={field?.data_type === "url" ? 200 : 128}
          value={text}
          onChange={(event) => {
            onChange(event.target.value || null);
          }}
        />
      );
  }
  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-center gap-2">
        <Label htmlFor={id}>{label}</Label>
        {badge}
      </div>
      {input}
      {error && (
        <p id={`${id}-error`} className="text-sm text-red-700">
          {error}
        </p>
      )}
    </div>
  );
}

/** Labelled, readable values of a revision's content, in form order. */
function contentRows(
  t: TFunction,
  content: RevisionInfo["content"],
  metadata: PaperlessMetadataView | undefined,
): [string, string][] {
  const name = (list: { id: number; name: string }[] | undefined, id: number | null | undefined) =>
    id ? (list?.find((item) => item.id === id)?.name ?? `#${String(id)}`) : "–";
  return [
    [t("metadata.title"), content.title],
    [t("metadata.created"), content.created ?? "–"],
    [t("metadata.correspondent"), name(metadata?.correspondents, content.correspondent)],
    [t("metadata.documentType"), name(metadata?.document_types, content.document_type)],
    [t("metadata.tagsLabel"), content.tags.map((id) => name(metadata?.tags, id)).join(", ") || "–"],
    [t("metadata.asn"), content.archive_serial_number?.toString() ?? "–"],
    ...content.custom_fields.map((item): [string, string] => [
      name(metadata?.custom_fields, item.field),
      readable(
        t,
        metadata?.custom_fields.find((f) => f.id === item.field),
        item.value,
      ),
    ]),
  ];
}

/** The fields that differ between two contents: [label, before, after] (FR-43, #36). */
function diffRows(
  t: TFunction,
  before: RevisionInfo["content"] | undefined,
  after: RevisionInfo["content"],
  metadata: PaperlessMetadataView | undefined,
): [string, string, string][] {
  const old = new Map(before ? contentRows(t, before, metadata) : []);
  const now = new Map(contentRows(t, after, metadata));
  const labels = [...now.keys(), ...[...old.keys()].filter((label) => !now.has(label))];
  return labels
    .map((label): [string, string, string] => [label, old.get(label) ?? "–", now.get(label) ?? "–"])
    .filter(([, was, is]) => was !== is);
}

function DiffList({ rows }: { rows: [string, string, string][] }) {
  return (
    <ul className="space-y-0.5">
      {rows.map(([label, was, is]) => (
        <li key={label} className="break-words">
          <span className="text-slate-600">{label}:</span> <del className="text-red-800">{was}</del>{" "}
          → <ins className="text-green-800 no-underline">{is}</ins>
        </li>
      ))}
    </ul>
  );
}

function ApprovalDialog({
  revision,
  suggestion,
  metadata,
  busy,
  onConfirm,
  onCancel,
}: {
  revision: RevisionInfo;
  suggestion: RevisionInfo | undefined;
  metadata: PaperlessMetadataView;
  busy: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const rows = contentRows(t, revision.content, metadata);
  const changed =
    suggestion && suggestion.number !== revision.number
      ? diffRows(t, suggestion.content, revision.content, metadata)
      : [];
  return (
    <Card role="dialog" aria-labelledby="approve-title" className="border-blue-300 bg-blue-50">
      <h3 id="approve-title" className="font-semibold text-slate-900">
        {t("metadata.approveTitle", { revision: revision.number })}
      </h3>
      <p className="mt-1 text-sm text-slate-700">{t("metadata.approveHint")}</p>
      <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
        {rows.map(([label, value]) => (
          <div key={label} className="contents">
            <dt className="text-slate-600">{label}</dt>
            <dd className="break-words text-slate-900">{value}</dd>
          </div>
        ))}
      </dl>
      {suggestion && (
        <section
          aria-labelledby="approve-diff"
          className="mt-3 rounded-md border border-violet-200 bg-white p-2 text-sm"
        >
          <h4 id="approve-diff" className="font-medium text-violet-900">
            {t("metadata.diff.sinceSuggestion", { revision: suggestion.number })}
          </h4>
          {changed.length > 0 ? (
            <DiffList rows={changed} />
          ) : (
            <p className="text-violet-900">{t("metadata.diff.unchangedSuggestion")}</p>
          )}
        </section>
      )}
      <div className="mt-4 flex gap-2">
        <Button type="button" disabled={busy} onClick={onConfirm}>
          {t("metadata.approveConfirm", { revision: revision.number })}
        </Button>
        <Button type="button" variant="ghost" onClick={onCancel}>
          {t("metadata.cancel")}
        </Button>
      </div>
    </Card>
  );
}

/** A custom field value as the user entered it (option label, yes/no, plain text). */
function readable(t: TFunction, field: CustomField | undefined, value: unknown): string {
  if (value === null || value === undefined) return "–";
  if (field?.data_type === "select") {
    const label = field.select_options.find((o) => o.id === value)?.label;
    if (label) return label;
  }
  if (typeof value === "boolean") return t(value ? "metadata.yes" : "metadata.no");
  if (Array.isArray(value)) return value.join(", ");
  return typeof value === "string" || typeof value === "number"
    ? String(value)
    : JSON.stringify(value);
}

function RevisionList({ revisions }: { revisions: RevisionInfo[] }) {
  const { t, i18n } = useTranslation();
  const metadata = usePaperlessMetadata(revisions[0]?.instance_id ?? "");
  const format = new Intl.DateTimeFormat(i18n.language, {
    dateStyle: "medium",
    timeStyle: "short",
  });
  return (
    <details className="text-sm">
      <summary className="cursor-pointer text-slate-700">
        {t("metadata.history", { count: revisions.length })}
      </summary>
      <ol className="mt-2 space-y-1">
        {revisions.map((revision, index) => {
          const previous = revisions[index + 1];
          const rows = diffRows(t, previous?.content, revision.content, metadata.data);
          return (
            <li key={revision.number} className="text-slate-700">
              <details>
                <summary className="cursor-pointer">
                  {t("metadata.historyEntry", {
                    number: revision.number,
                    when: format.format(new Date(revision.created_at)),
                    source:
                      t(`metadata.sources.${revision.source}`) +
                      (revision.ai_external ? ` (${t("metadata.suggest.external")})` : ""),
                    title: revision.content.title,
                  })}
                </summary>
                <div className="mt-1 ml-4 rounded-md bg-slate-50 p-2">
                  <p className="text-xs text-slate-600">
                    {previous
                      ? t("metadata.diff.since", { revision: previous.number })
                      : t("metadata.diff.first")}
                  </p>
                  {rows.length > 0 ? <DiffList rows={rows} /> : <p>{t("metadata.diff.none")}</p>}
                </div>
              </details>
            </li>
          );
        })}
      </ol>
    </details>
  );
}

/** Paperless-ngx document numbers, typed freely ("12, 34") and parsed on every change. */
function DocumentLinkInput({
  common,
  value,
  onChange,
}: {
  common: {
    id: string;
    "aria-invalid": boolean | undefined;
    "aria-describedby": string | undefined;
  };
  value: unknown;
  onChange: (value: unknown) => void;
}) {
  const [text, setText] = useState(Array.isArray(value) ? value.join(", ") : "");
  return (
    <Input
      {...common}
      placeholder="12, 34"
      value={text}
      onChange={(event) => {
        setText(event.target.value);
        const ids = event.target.value
          .split(/[\s,]+/)
          .filter(Boolean)
          .map(Number)
          .filter((n) => Number.isInteger(n) && n > 0);
        onChange(ids.length > 0 ? ids : null);
      }}
    />
  );
}

/** Where a value came from (0.7.0, ADR-0018); nothing is shown for values typed by hand. */
function OriginBadge({ info }: { info: RevisionInfo["provenance"][string] | undefined }) {
  const { t } = useTranslation();
  if (!info || info.source === "manual") return null;
  const label = t(`metadata.origin.${info.source}`, { defaultValue: info.source });
  return (
    <span
      className="rounded border border-slate-300 bg-slate-50 px-1.5 py-0.5 text-xs text-slate-700"
      title={
        info.rules.length
          ? t("metadata.origin.rulesTitle", { count: info.rules.length })
          : undefined
      }
    >
      {label}
    </span>
  );
}

/** Tags a rule added, listed under the tag picker. */
function RuleTags({
  provenance,
  tags,
}: {
  provenance: RevisionInfo["provenance"] | undefined;
  tags: PaperlessMetadataView["tags"];
}) {
  const { t } = useTranslation();
  const added = Object.entries(provenance ?? {})
    .filter(([key, info]) => key.startsWith("tags.") && info.source === "rule")
    .map(([key]) => Number(key.slice(5)));
  if (added.length === 0) return null;
  const names = added.map((id) => tags.find((tag) => tag.id === id)?.name ?? `#${String(id)}`);
  return (
    <p className="text-xs text-slate-600">
      {t("metadata.origin.tagsByRule", { names: names.join(", ") })}
    </p>
  );
}

function fieldLabel(t: TFunction, field: string): string {
  if (field === "correspondent") return t("metadata.correspondent");
  if (field === "document_type") return t("metadata.documentType");
  return field;
}
