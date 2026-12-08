import { useQueryClient } from "@tanstack/react-query";
import type { TFunction } from "i18next";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useBlocker, useLocation, useParams } from "react-router";

import { invoicesQueryKey, localToday } from "@/api/invoices";
import { usePaperlessMetadata } from "@/api/revisions";
import {
  saveTask,
  taskQueryKey,
  tasksQueryKey,
  thumbnailUrl,
  useTask,
  type SaveTaskResult,
  type TaskDetail,
} from "@/api/tasks";
import {
  CustomFields,
  SelectField,
  TagPicker,
  TextField,
  errorText,
} from "@/components/MetadataEditor";
import { TaskHistory } from "@/components/TaskHistory";
import { TaskNotes } from "@/components/TaskNotes";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

interface Draft {
  title: string;
  created: string;
  correspondent: string;
  documentType: string;
  tags: number[];
  asn: string;
  custom: { field: number; value: unknown }[];
}

type Notice = { kind: "ok" | "error"; text: string; reload?: boolean } | null;

function draftOf(task: TaskDetail): Draft {
  return {
    title: task.title,
    created: task.created ?? "",
    correspondent: task.correspondent ? String(task.correspondent) : "",
    documentType: task.document_type ? String(task.document_type) : "",
    tags: task.tags,
    asn: task.archive_serial_number == null ? "" : String(task.archive_serial_number),
    custom: task.custom_fields.map((f) => ({ field: f.field, value: f.value })),
  };
}

/** Where "back to the list" goes: the list with the filters it was left with. */
function listPath(state: unknown): string {
  const search = (state as { search?: unknown } | null)?.search;
  return typeof search === "string" && search.startsWith("?") ? `/tasks${search}` : "/tasks";
}

function failure(t: TFunction, result: Exclude<SaveTaskResult, { kind: "ok" }>): Notice {
  if (result.kind === "invalid") {
    return { kind: "error", text: t("tasks.detail.errors.invalid_metadata") };
  }
  return {
    kind: "error",
    text: t(`tasks.detail.errors.${result.code}`, {
      defaultValue: t("tasks.detail.errors.error"),
    }),
    reload: result.code === "conflict",
  };
}

/** One task: edit its metadata, set "due on", mark it done or reopen it (0.6.5, ADR-0017). */
export function TaskDetailPage() {
  const { instanceId = "", paperlessId = "" } = useParams();
  const { t } = useTranslation();
  const location = useLocation();
  const task = useTask(instanceId, paperlessId);
  const queryClient = useQueryClient();
  // Kept here: a save remounts the form, and its confirmation must survive that.
  const [notice, setNotice] = useState<Notice>(null);
  // Also here: a note being written survives saving the form.
  const [noteDraft, setNoteDraft] = useState("");
  const back = listPath(location.state);

  if (task.isPending) return <p className="text-sm text-slate-600">{t("status.loading")}</p>;
  const data = task.data;
  if (!data || "error" in data) {
    const code = data && "error" in data ? data.error : "error";
    return (
      <Card>
        <p role="alert" className="text-sm text-red-800">
          {t(`tasks.detail.errors.${code}`, { defaultValue: t("tasks.detail.errors.error") })}
        </p>
        <Link to={back} className="mt-3 inline-block text-sm text-blue-900 underline">
          {t("tasks.detail.back")}
        </Link>
      </Card>
    );
  }
  return (
    <TaskForm
      key={data.modified}
      task={data}
      back={back}
      notice={notice}
      onNotice={setNotice}
      noteDraft={noteDraft}
      onNoteDraft={setNoteDraft}
      onSaved={(saved) => {
        queryClient.setQueryData(taskQueryKey(instanceId, paperlessId), saved);
        // The lists show the new values; the detail itself is already up to date.
        void queryClient.invalidateQueries({
          queryKey: tasksQueryKey,
          predicate: (query) => query.queryKey[1] !== "detail",
        });
        void queryClient.invalidateQueries({ queryKey: invoicesQueryKey });
      }}
      onReload={() => {
        setNotice(null);
        void queryClient.invalidateQueries({ queryKey: taskQueryKey(instanceId, paperlessId) });
      }}
    />
  );
}

function TaskForm({
  task,
  back,
  notice,
  onNotice,
  noteDraft,
  onNoteDraft,
  onSaved,
  onReload,
}: {
  task: TaskDetail;
  back: string;
  notice: Notice;
  onNotice: (notice: Notice) => void;
  noteDraft: string;
  onNoteDraft: (draft: string) => void;
  onSaved: (task: TaskDetail) => void;
  onReload: () => void;
}) {
  const { t, i18n } = useTranslation();
  const initial = useMemo(() => draftOf(task), [task]);
  const [draft, setDraft] = useState<Draft>(initial);
  const [errors, setErrors] = useState<{ field: string; code: string }[]>([]);
  const [busy, setBusy] = useState(false);
  const metadata = usePaperlessMetadata(task.instance_id);
  const dirty = JSON.stringify(draft) !== JSON.stringify(initial);
  const unsaved = dirty || noteDraft.trim() !== "";
  const blocker = useBlocker(({ currentLocation, nextLocation }) => {
    return unsaved && !busy && currentLocation.pathname !== nextLocation.pathname;
  });

  useEffect(() => {
    if (!unsaved) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => {
      window.removeEventListener("beforeunload", warn);
    };
  }, [unsaved]);

  const data = metadata.data;
  const dueVisible =
    task.due_field != null && (data?.custom_fields.some((f) => f.id === task.due_field) ?? false);
  const dueValue = draft.custom.find((v) => v.field === task.due_field)?.value;
  const due = typeof dueValue === "string" ? dueValue : "";
  const today = localToday();
  const dateFormat = new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium" });
  const added = task.added ? dateFormat.format(new Date(task.added)) : null;

  function update(changes: Partial<Draft>) {
    setDraft({ ...draft, ...changes });
    onNotice(null);
  }

  function setDue(value: string) {
    const field = task.due_field;
    if (field == null) return;
    const next = value || null;
    update({
      custom: draft.custom.some((v) => v.field === field)
        ? draft.custom.map((v) => (v.field === field ? { ...v, value: next } : v))
        : [...draft.custom, { field, value: next }],
    });
  }

  function fieldError(field: string): string | undefined {
    const error = errors.find(
      (e) =>
        e.field === field || e.field.startsWith(`${field}[`) || e.field.startsWith(`${field}.`),
    );
    return error ? errorText(t, error.code) : undefined;
  }

  async function save(taskValue: boolean | null) {
    setBusy(true);
    onNotice(null);
    const result = await saveTask(task.instance_id, task.paperless_id, {
      modified: task.modified,
      title: draft.title.trim(),
      created: draft.created || null,
      correspondent: draft.correspondent ? Number(draft.correspondent) : null,
      document_type: draft.documentType ? Number(draft.documentType) : null,
      tags: draft.tags,
      archive_serial_number: draft.asn.trim() === "" ? null : Number(draft.asn),
      custom_fields: draft.custom.map((v) => ({ field: v.field, value: v.value as never })),
      task: taskValue,
    });
    setBusy(false);
    setErrors(result.kind === "invalid" ? result.errors : []);
    if (result.kind !== "ok") {
      onNotice(failure(t, result));
      return;
    }
    const text =
      taskValue === false
        ? t("tasks.detail.doneSaved")
        : taskValue === true
          ? t("tasks.detail.reopened")
          : result.changed === 0
            ? t("tasks.detail.unchanged")
            : t("tasks.detail.saved");
    onNotice({ kind: "ok", text });
    onSaved(result.task);
  }

  const hidden = [task.task_field, task.due_field].filter((f): f is number => f != null);
  const dueState = !due ? null : due < today ? "overdue" : due === today ? "today" : "upcoming";

  return (
    <div className="space-y-4">
      <Link to={back} className="text-sm text-blue-900 underline">
        {t("tasks.detail.back")}
      </Link>
      <Card>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 space-y-1">
            <h1 className="text-xl font-semibold break-words text-slate-900">{task.title}</h1>
            <p className="text-sm text-slate-600">
              {t("tasks.detail.meta", { instance: task.instance_name, id: task.paperless_id })}
              {added && ` · ${t("tasks.detail.added", { date: added })}`}
            </p>
            <div className="flex flex-wrap gap-2 pt-1">
              {task.task_field != null && (
                <span
                  className={`rounded border px-1.5 py-0.5 text-xs font-medium ${
                    task.is_open
                      ? "border-blue-700 bg-blue-50 text-blue-900"
                      : "border-green-700 bg-green-50 text-green-900"
                  }`}
                >
                  {t(task.is_open ? "tasks.detail.open" : "tasks.detail.done")}
                </span>
              )}
              {task.is_invoice && (
                <span className="rounded border border-amber-600 bg-amber-50 px-1.5 py-0.5 text-xs font-medium text-amber-950">
                  {t("tasks.detail.invoice")}
                </span>
              )}
              {dueState === "overdue" && (
                <span className="text-xs font-medium text-red-800">
                  ⚠ {t("invoices.due.overdue")}
                </span>
              )}
              {dueState === "today" && (
                <span className="text-xs font-medium text-amber-900">
                  ● {t("invoices.due.today")}
                </span>
              )}
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {task.task_field != null && task.is_open && (
              <Button
                type="button"
                disabled={busy || !draft.title.trim()}
                onClick={() => void save(false)}
              >
                {busy ? t("tasks.saving") : t("tasks.done")}
              </Button>
            )}
            {task.task_field != null && !task.is_open && (
              <Button
                type="button"
                variant="outline"
                disabled={busy || !draft.title.trim()}
                onClick={() => void save(true)}
              >
                {t("tasks.detail.reopen")}
              </Button>
            )}
            <a
              className="inline-flex h-9 items-center rounded-md border border-slate-300 px-3 text-sm text-slate-900"
              href={task.paperless_url}
              target="_blank"
              rel="noreferrer noopener"
            >
              {t("tasks.detail.openInPaperless")}
              <span aria-hidden="true">&nbsp;↗</span>
            </a>
          </div>
        </div>
        {task.task_field == null && (
          <p className="mt-3 text-sm text-slate-700">{t("tasks.detail.noTaskField")}</p>
        )}
        {task.task_field != null && task.is_open && dirty && (
          <p className="mt-2 text-xs text-slate-600">{t("tasks.detail.doneSavesForm")}</p>
        )}
        <div className="mt-4 max-w-xs space-y-1">
          {dueVisible && (
            <>
              <Label htmlFor="task-due">{t("tasks.detail.due")}</Label>
              <Input
                id="task-due"
                type="date"
                value={due}
                aria-describedby={task.is_invoice ? "task-due-hint" : undefined}
                onChange={(event) => {
                  setDue(event.target.value);
                }}
              />
              {task.is_invoice && (
                <p id="task-due-hint" className="text-xs text-slate-600">
                  {t("tasks.detail.dueIsInvoiceDue")}
                </p>
              )}
            </>
          )}
          {task.due_field == null && (
            <p className="text-xs text-slate-600">{t("tasks.detail.noDueField")}</p>
          )}
        </div>
        {notice && (
          <div
            role={notice.kind === "ok" ? "status" : "alert"}
            className={`mt-4 rounded-md p-3 text-sm ${
              notice.kind === "ok" ? "bg-green-50 text-green-900" : "bg-red-50 text-red-800"
            }`}
          >
            {notice.text}
            {notice.reload && (
              <Button type="button" size="sm" variant="outline" className="ml-3" onClick={onReload}>
                {t("tasks.detail.reload")}
              </Button>
            )}
          </div>
        )}
        {blocker.state === "blocked" && (
          <div role="alert" className="mt-4 rounded-md bg-amber-50 p-3 text-sm text-amber-950">
            <p>{t("tasks.detail.unsaved")}</p>
            <div className="mt-2 flex flex-wrap gap-2">
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => {
                  blocker.reset();
                }}
              >
                {t("tasks.detail.stay")}
              </Button>
              <Button
                type="button"
                size="sm"
                onClick={() => {
                  blocker.proceed();
                }}
              >
                {t("tasks.detail.leave")}
              </Button>
            </div>
          </div>
        )}
      </Card>

      <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <Card>
          <h2 className="text-lg font-semibold text-slate-900">{t("tasks.detail.metadata")}</h2>
          {metadata.isPending && (
            <p className="mt-3 text-sm text-slate-600">{t("status.loading")}</p>
          )}
          {metadata.isError && (
            <p role="alert" className="mt-3 text-sm text-red-800">
              {t("metadata.loadError")}
            </p>
          )}
          {data && (
            <form
              className="mt-3 space-y-4"
              noValidate
              onSubmit={(event) => {
                event.preventDefault();
                void save(null);
              }}
            >
              <TextField
                id="task-title"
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
                  id="task-created"
                  label={t("metadata.created")}
                  type="date"
                  value={draft.created}
                  error={fieldError("created")}
                  onChange={(created) => {
                    update({ created });
                  }}
                />
                <TextField
                  id="task-asn"
                  label={t("metadata.asn")}
                  inputMode="numeric"
                  value={draft.asn}
                  error={fieldError("archive_serial_number")}
                  onChange={(asn) => {
                    update({ asn: asn.replace(/\D/g, "") });
                  }}
                />
                <SelectField
                  id="task-correspondent"
                  label={t("metadata.correspondent")}
                  value={draft.correspondent}
                  options={data.correspondents}
                  error={fieldError("correspondent")}
                  onChange={(correspondent) => {
                    update({ correspondent });
                  }}
                />
                <SelectField
                  id="task-type"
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
                hidden={hidden}
                locked={task.locked_fields}
                values={draft.custom}
                errorFor={(index) => fieldError(`custom_fields[${String(index)}]`)}
                onChange={(custom) => {
                  update({ custom });
                }}
              />
              {task.locked_fields.length > 0 && (
                <p className="text-xs text-slate-600">{t("tasks.detail.lockedFields")}</p>
              )}
              <div className="flex flex-wrap gap-2">
                <Button type="submit" disabled={busy || !dirty || !draft.title.trim()}>
                  {busy ? t("tasks.saving") : t("invoices.edit.save")}
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  disabled={busy || !dirty}
                  onClick={() => {
                    setDraft(initial);
                    setErrors([]);
                    onNotice(null);
                  }}
                >
                  {t("invoices.edit.cancel")}
                </Button>
              </div>
            </form>
          )}
        </Card>
        <Card>
          <h2 className="text-lg font-semibold text-slate-900">{t("tasks.detail.preview")}</h2>
          {task.preview === "thumbnail" ? (
            <Thumbnail task={task} />
          ) : (
            <p className="mt-3 text-sm text-slate-700">{t("tasks.detail.previewLink")}</p>
          )}
        </Card>
      </div>
      <TaskNotes
        instanceId={task.instance_id}
        paperlessId={task.paperless_id}
        draft={noteDraft}
        onDraft={onNoteDraft}
      />
      <TaskHistory
        instanceId={task.instance_id}
        paperlessId={task.paperless_id}
        fieldName={(id) => data?.custom_fields.find((f) => f.id === id)?.name}
      />
    </div>
  );
}

function Thumbnail({ task }: { task: TaskDetail }) {
  const { t } = useTranslation();
  const [failed, setFailed] = useState(false);
  if (failed) {
    return <p className="mt-3 text-sm text-slate-700">{t("tasks.detail.previewFailed")}</p>;
  }
  return (
    <a href={task.paperless_url} target="_blank" rel="noreferrer noopener" className="mt-3 block">
      <img
        src={thumbnailUrl(task.instance_id, task.paperless_id)}
        alt={t("tasks.detail.thumbnailAlt", { title: task.title })}
        className="max-h-96 w-full rounded border border-slate-200 object-contain"
        loading="lazy"
        onError={() => {
          setFailed(true);
        }}
      />
    </a>
  );
}
