import { useQueryClient } from "@tanstack/react-query";
import type { TFunction } from "i18next";
import { useMemo, useState, type SyntheticEvent } from "react";
import { useTranslation } from "react-i18next";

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

const SELECT_CLASS =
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

function errorText(t: TFunction, code: string): string {
  return t(`metadata.fieldErrors.${code}`, { defaultValue: t("metadata.fieldErrors.invalid") });
}

/** Metadata form, revision history and approval of one document (FR-42, FR-43, #28). */
export function MetadataEditor({ document }: { document: DocumentInfo }) {
  const { t } = useTranslation();
  const overview = usePaperless();
  const revisions = useRevisions(document.id, document.revision);
  const current = revisions.data?.[0];
  const connected = (overview.data?.instances ?? []).filter((i) => i.connection);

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
      {current?.source === "ai" && editable && <SuggestionNotice revision={current} />}
      {editable && connected.length > 0 && (
        <MetadataForm
          // A new revision (from here or elsewhere) resets the form to it.
          key={String(document.revision)}
          document={document}
          current={current}
          instances={connected.map((i) => ({ id: i.id, name: i.name }))}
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
  const models = useAIModels();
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
  if (!models.data || models.data.length === 0) return null;
  const chosen = modelId || models.data[0]?.id || "";

  async function onStart() {
    setBusy(true);
    const result = await startSuggestion(document.id, chosen, instanceId || undefined);
    setBusy(false);
    setMessage(conflictMessage(t, result));
    await queryClient.invalidateQueries({ queryKey: ["documents"] });
  }

  return (
    <div className="rounded-md border border-slate-200 p-3">
      <p className="text-sm font-medium text-slate-900">{t("metadata.suggest.title")}</p>
      <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:items-end">
        <div className="flex-1 space-y-1">
          <Label htmlFor="suggest-model">{t("metadata.suggest.model")}</Label>
          <select
            id="suggest-model"
            className={SELECT_CLASS}
            value={chosen}
            onChange={(event) => {
              setModelId(event.target.value);
            }}
          >
            {models.data.map((model) => (
              <option key={model.id} value={model.id}>
                {model.display_name} – {model.provider_name}
                {model.external ? ` (${t("metadata.suggest.external")})` : ""}
              </option>
            ))}
          </select>
        </div>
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
      {models.data.find((m) => m.id === chosen)?.external && (
        <p className="mt-2 text-xs text-amber-900">{t("metadata.suggest.externalHint")}</p>
      )}
      {message && (
        <p role="alert" className="mt-2 rounded-md bg-red-50 p-3 text-sm text-red-800">
          {message}
        </p>
      )}
    </div>
  );
}

/** What an AI suggestion left out, so the user checks those fields by hand. */
function SuggestionNotice({ revision }: { revision: RevisionInfo }) {
  const { t } = useTranslation();
  const dropped = revision.report.filter((item) => item.field !== "text");
  const truncated = revision.report.some((item) => item.field === "text");
  return (
    <div className="rounded-md bg-violet-50 p-3 text-sm text-violet-900">
      <p className="font-medium">{t("metadata.suggest.notice", { number: revision.number })}</p>
      <p>
        {t(revision.ai_external ? "metadata.suggest.madeExternal" : "metadata.suggest.madeLocal")}
      </p>
      {truncated && <p>{t("metadata.suggest.truncated")}</p>}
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
  instanceUrl,
}: {
  document: DocumentInfo;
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
  instances,
}: {
  document: DocumentInfo;
  current: RevisionInfo | undefined;
  instances: { id: string; name: string }[];
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const initial = useMemo(
    () => draftOf(current?.content, document.filename),
    [current, document.filename],
  );
  const [instanceId, setInstanceId] = useState(
    current?.instance_id ?? (instances.length === 1 ? (instances[0]?.id ?? "") : ""),
  );
  const [draft, setDraft] = useState<Draft>(initial);
  const [errors, setErrors] = useState<FieldErrorInfo[]>([]);
  const [message, setMessage] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const metadata = usePaperlessMetadata(instanceId);
  const dirty =
    JSON.stringify(draft) !== JSON.stringify(initial) ||
    instanceId !== (current?.instance_id ?? instanceId);

  function update(changes: Partial<Draft>) {
    setDraft({ ...draft, ...changes });
    setSaved(false);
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
      setSaved(true);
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
      <div className="space-y-2">
        <Label htmlFor="meta-instance">{t("metadata.instance")}</Label>
        <select
          id="meta-instance"
          className={SELECT_CLASS}
          value={instanceId}
          onChange={(event) => {
            setInstanceId(event.target.value);
            setSaved(false);
          }}
        >
          {instances.length > 1 && <option value="">{t("metadata.choose")}</option>}
          {instances.map((instance) => (
            <option key={instance.id} value={instance.id}>
              {instance.name}
            </option>
          ))}
        </select>
      </div>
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
            value={draft.title}
            maxLength={128}
            error={fieldError("title")}
            onChange={(title) => {
              update({ title });
            }}
          />
          <div className="grid gap-4 sm:grid-cols-2">
            <TextField
              id="meta-created"
              label={t("metadata.created")}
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
          <CustomFields
            fields={data.custom_fields}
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

function TextField({
  id,
  label,
  value,
  error,
  onChange,
  type = "text",
  maxLength,
  inputMode,
}: {
  id: string;
  label: string;
  value: string;
  error: string | undefined;
  onChange: (value: string) => void;
  type?: string;
  maxLength?: number;
  inputMode?: "numeric" | "decimal";
}) {
  return (
    <div className="space-y-2">
      <Label htmlFor={id}>{label}</Label>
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

function SelectField({
  id,
  label,
  value,
  options,
  error,
  onChange,
}: {
  id: string;
  label: string;
  value: string;
  options: { id: number; name: string }[];
  error: string | undefined;
  onChange: (value: string) => void;
}) {
  const { t } = useTranslation();
  return (
    <div className="space-y-2">
      <Label htmlFor={id}>{label}</Label>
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

function TagPicker({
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

function CustomFields({
  fields,
  values,
  errorFor,
  onChange,
}: {
  fields: CustomField[];
  values: { field: number; value: unknown }[];
  errorFor: (index: number) => string | undefined;
  onChange: (values: { field: number; value: unknown }[]) => void;
}) {
  const { t } = useTranslation();
  const [adding, setAdding] = useState("");
  const unused = fields.filter((f) => !values.some((v) => v.field === f.id));
  if (fields.length === 0) return null;
  return (
    <fieldset className="space-y-3">
      <legend className="text-sm font-medium text-slate-900">{t("metadata.customFields")}</legend>
      {values.map((item, index) => {
        const definition = fields.find((f) => f.id === item.field);
        return (
          <div key={item.field} className="flex items-end gap-2">
            <div className="flex-1">
              <CustomFieldInput
                field={definition}
                fieldId={item.field}
                value={item.value}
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

function CustomFieldInput({
  field,
  fieldId,
  value,
  error,
  onChange,
}: {
  field: CustomField | undefined;
  fieldId: number;
  value: unknown;
  error: string | undefined;
  onChange: (value: unknown) => void;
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
      <Label htmlFor={id}>{label}</Label>
      {input}
      {error && (
        <p id={`${id}-error`} className="text-sm text-red-700">
          {error}
        </p>
      )}
    </div>
  );
}

function ApprovalDialog({
  revision,
  metadata,
  busy,
  onConfirm,
  onCancel,
}: {
  revision: RevisionInfo;
  metadata: PaperlessMetadataView;
  busy: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const content = revision.content;
  const name = (list: { id: number; name: string }[], id: number | null | undefined) =>
    id ? (list.find((item) => item.id === id)?.name ?? `#${String(id)}`) : "–";
  const rows: [string, string][] = [
    [t("metadata.title"), content.title],
    [t("metadata.created"), content.created ?? "–"],
    [t("metadata.correspondent"), name(metadata.correspondents, content.correspondent)],
    [t("metadata.documentType"), name(metadata.document_types, content.document_type)],
    [
      t("metadata.tags", { count: content.tags.length }),
      content.tags.map((id) => name(metadata.tags, id)).join(", ") || "–",
    ],
    [t("metadata.asn"), content.archive_serial_number?.toString() ?? "–"],
    ...content.custom_fields.map((item): [string, string] => [
      name(metadata.custom_fields, item.field),
      readable(
        t,
        metadata.custom_fields.find((f) => f.id === item.field),
        item.value,
      ),
    ]),
  ];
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
        {revisions.map((revision) => (
          <li key={revision.number} className="text-slate-700">
            {t("metadata.historyEntry", {
              number: revision.number,
              when: format.format(new Date(revision.created_at)),
              source:
                t(`metadata.sources.${revision.source}`) +
                (revision.ai_external ? ` (${t("metadata.suggest.external")})` : ""),
              title: revision.content.title,
            })}
          </li>
        ))}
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
