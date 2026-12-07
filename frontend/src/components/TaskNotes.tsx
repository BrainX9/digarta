import { useQueryClient } from "@tanstack/react-query";
import { useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import {
  addNote,
  deleteNote,
  MAX_NOTE_LENGTH,
  notesQueryKey,
  useNotes,
  type Note,
  type NotesResult,
} from "@/api/tasks";
import { Markdown } from "@/components/Markdown";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";

export const FORMATS = [
  "heading",
  "bold",
  "italic",
  "list",
  "ordered",
  "task",
  "link",
  "quote",
  "code",
] as const;
export type Format = (typeof FORMATS)[number];

const LINE_PREFIX: Partial<Record<Format, string>> = {
  heading: "## ",
  list: "- ",
  ordered: "1. ",
  task: "- [ ] ",
  quote: "> ",
};

const TOOLBAR_LABEL: Record<Format, string> = {
  heading: "H",
  bold: "B",
  italic: "I",
  list: "•",
  ordered: "1.",
  task: "☐",
  link: "🔗",
  quote: "❝",
  code: "</>",
};

export interface Edit {
  text: string;
  start: number;
  end: number;
}

/** Apply a toolbar format to the selection ``start``–``end`` of ``text``. */
export function applyFormat(text: string, start: number, end: number, format: Format): Edit {
  const selected = text.slice(start, end);
  const prefix = LINE_PREFIX[format];
  if (prefix) {
    const lineStart = text.lastIndexOf("\n", start - 1) + 1;
    const block = text.slice(lineStart, end);
    const prefixed = block
      .split("\n")
      .map((line, i) => (format === "ordered" ? `${String(i + 1)}. ${line}` : prefix + line))
      .join("\n");
    return {
      text: text.slice(0, lineStart) + prefixed + text.slice(end),
      start: lineStart,
      end: lineStart + prefixed.length,
    };
  }
  // Without a selection the cursor lands between the markers.
  const [before, after] =
    format === "bold"
      ? ["**", "**"]
      : format === "italic"
        ? ["_", "_"]
        : format === "link"
          ? ["[", "](https://)"]
          : selected.includes("\n")
            ? ["```\n", "\n```"]
            : ["`", "`"];
  const inner = selected;
  return {
    text: text.slice(0, start) + before + inner + after + text.slice(end),
    start: start + before.length,
    end: start + before.length + inner.length,
  };
}

/** Paperless-ngx notes of one document (0.6.5, ADR-0017): all notes, add a Markdown note,
 * delete own notes after a confirmation. Paperless-ngx cannot edit notes. */
export function TaskNotes({
  instanceId,
  paperlessId,
  draft,
  onDraft,
}: {
  instanceId: string;
  paperlessId: number;
  draft: string;
  onDraft: (draft: string) => void;
}) {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const notes = useNotes(instanceId, String(paperlessId));
  const [tab, setTab] = useState<"write" | "preview">("write");
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState<number | null>(null);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const area = useRef<HTMLTextAreaElement>(null);
  // Selection to restore after a toolbar action, once the new text is rendered.
  const selection = useRef<{ start: number; end: number } | null>(null);
  useLayoutEffect(() => {
    const element = area.current;
    if (!selection.current || !element) return;
    element.focus();
    element.setSelectionRange(selection.current.start, selection.current.end);
    selection.current = null;
  }, [draft]);
  const time = new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium", timeStyle: "short" });

  function done(result: NotesResult, success: string): boolean {
    if (result.kind === "ok") {
      queryClient.setQueryData(notesQueryKey(instanceId, String(paperlessId)), result.notes);
      setMessage({ ok: true, text: success });
      return true;
    }
    setMessage({
      ok: false,
      text: t(`tasks.notes.errors.${result.code}`, {
        defaultValue: t("tasks.notes.errors.error"),
      }),
    });
    return false;
  }

  async function onAdd() {
    setBusy(true);
    setMessage(null);
    const result = await addNote(instanceId, paperlessId, draft);
    setBusy(false);
    if (done(result, t("tasks.notes.added"))) {
      onDraft("");
      setTab("write");
    }
  }

  async function onDelete(note: Note) {
    setBusy(true);
    setMessage(null);
    const result = await deleteNote(instanceId, paperlessId, note.id);
    setBusy(false);
    setConfirming(null);
    done(result, t("tasks.notes.deleted"));
  }

  function format(kind: Format) {
    const element = area.current;
    const start = element?.selectionStart ?? draft.length;
    const end = element?.selectionEnd ?? draft.length;
    const edit = applyFormat(draft, start, end, kind);
    selection.current = { start: edit.start, end: edit.end };
    onDraft(edit.text.slice(0, MAX_NOTE_LENGTH));
  }

  const data = notes.data;
  const list = Array.isArray(data) ? data : [];
  const loadError = data !== undefined && !Array.isArray(data);

  return (
    <Card aria-labelledby="task-notes">
      <h2 id="task-notes" className="text-lg font-semibold text-slate-900">
        {t("tasks.notes.title", { count: list.length })}
      </h2>
      <p className="mt-1 text-xs text-slate-600">{t("tasks.notes.intro")}</p>

      <div className="mt-3 rounded-md border border-slate-300">
        <div
          className="flex flex-wrap items-center gap-1 border-b border-slate-200 p-1"
          role="toolbar"
          aria-label={t("tasks.notes.toolbar")}
        >
          <div role="tablist" className="mr-2 flex gap-1">
            {(["write", "preview"] as const).map((name) => (
              <button
                key={name}
                type="button"
                role="tab"
                aria-selected={tab === name}
                className={`rounded px-2 py-1 text-sm ${
                  tab === name ? "bg-slate-200 font-medium" : "text-slate-700 hover:bg-slate-100"
                }`}
                onClick={() => {
                  setTab(name);
                }}
              >
                {t(`tasks.notes.${name}`)}
              </button>
            ))}
          </div>
          {tab === "write" &&
            FORMATS.map((kind) => (
              <button
                key={kind}
                type="button"
                className="h-8 min-w-8 rounded px-1.5 text-sm text-slate-800 hover:bg-slate-100"
                title={t(`tasks.notes.format.${kind}`)}
                aria-label={t(`tasks.notes.format.${kind}`)}
                onClick={() => {
                  format(kind);
                }}
              >
                <span aria-hidden="true">{TOOLBAR_LABEL[kind]}</span>
              </button>
            ))}
        </div>
        {tab === "write" ? (
          <textarea
            ref={area}
            aria-label={t("tasks.notes.new")}
            className="block min-h-28 w-full resize-y rounded-b-md p-2 font-mono text-sm focus-visible:outline-2 focus-visible:outline-blue-700"
            maxLength={MAX_NOTE_LENGTH}
            placeholder={t("tasks.notes.placeholder")}
            value={draft}
            onChange={(event) => {
              onDraft(event.target.value);
              setMessage(null);
            }}
          />
        ) : (
          <div className="min-h-28 p-2" data-testid="note-preview">
            {draft.trim() ? (
              <Markdown text={draft} />
            ) : (
              <p className="text-sm text-slate-600">{t("tasks.notes.nothingToPreview")}</p>
            )}
          </div>
        )}
      </div>
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs text-slate-600">
          {t("tasks.notes.length", { count: draft.length, max: MAX_NOTE_LENGTH })}
        </span>
        <Button type="button" disabled={busy || !draft.trim()} onClick={() => void onAdd()}>
          {t("tasks.notes.add")}
        </Button>
      </div>
      {message && (
        <p
          role={message.ok ? "status" : "alert"}
          className={`mt-2 text-sm ${message.ok ? "text-green-800" : "text-red-800"}`}
        >
          {message.text}
        </p>
      )}

      {notes.isPending && <p className="mt-4 text-sm text-slate-600">{t("status.loading")}</p>}
      {loadError && (
        <p role="alert" className="mt-4 text-sm text-red-800">
          {t(`tasks.notes.errors.${data.error}`, { defaultValue: t("tasks.notes.loadError") })}
        </p>
      )}
      {Array.isArray(data) && list.length === 0 && (
        <p className="mt-4 text-sm text-slate-600">{t("tasks.notes.empty")}</p>
      )}
      {list.length > 0 && (
        <ul className="mt-4 space-y-3">
          {list.map((note) => (
            <li key={note.id} className="rounded-md border border-slate-200 p-3">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <p className="text-xs text-slate-600">
                  {note.author ?? t("tasks.notes.unknownAuthor")}
                  {note.own && ` (${t("tasks.notes.you")})`}
                  {note.created && ` · ${time.format(new Date(note.created))}`}
                </p>
                {note.own && confirming !== note.id && (
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    aria-label={t("tasks.notes.deleteFor", { id: note.id })}
                    onClick={() => {
                      setConfirming(note.id);
                    }}
                  >
                    {t("tasks.notes.delete")}
                  </Button>
                )}
              </div>
              {confirming === note.id && (
                <div
                  role="alertdialog"
                  aria-label={t("tasks.notes.confirmDelete")}
                  className="mt-2 rounded-md bg-amber-50 p-2 text-sm text-amber-950"
                >
                  <p>{t("tasks.notes.confirmDelete")}</p>
                  <div className="mt-2 flex gap-2">
                    <Button
                      type="button"
                      size="sm"
                      disabled={busy}
                      onClick={() => void onDelete(note)}
                    >
                      {t("tasks.notes.confirm")}
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={busy}
                      onClick={() => {
                        setConfirming(null);
                      }}
                    >
                      {t("tasks.notes.cancel")}
                    </Button>
                  </div>
                </div>
              )}
              <div className="mt-2">
                {note.markdown ? (
                  <Markdown text={note.text} />
                ) : (
                  <p className="text-sm break-words whitespace-pre-wrap text-slate-900">
                    {note.text}
                  </p>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
