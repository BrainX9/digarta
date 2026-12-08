import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type DragEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { documentsQueryKey, useInstanceMeta } from "@/api/queries";
import { uploadFile, type UploadResult } from "@/api/upload";
import { Button } from "@/components/ui/button";
import { formatBytes } from "@/lib/format";
import { cn } from "@/lib/utils";

type Failure = Exclude<UploadResult, { kind: "ok" }> | { kind: "empty" };

interface QueueItem {
  id: number;
  file: File;
  status: "waiting" | "uploading" | "done" | "failed";
  progress: number;
  failure?: Failure | undefined;
  /** The file was already uploaded: the existing document (0.8.0). */
  duplicateOf?: string | undefined;
}

const ACCEPT = ".pdf,.eml,application/pdf,message/rfc822";
// Failures that the same file can overcome by trying again later.
const RETRYABLE: ReadonlySet<Failure["kind"]> = new Set([
  "malformed",
  "throttled",
  "storageFull",
  "error",
]);

export function UploadDropzone() {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const maxBytes = useInstanceMeta().data?.upload_max_bytes;
  const [items, setItems] = useState<QueueItem[]>([]);
  const [dragging, setDragging] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const busy = useRef(false);
  const pending = useRef<{ id: number; file: File }[]>([]);
  const nextId = useRef(1);

  function update(id: number, change: Partial<QueueItem>) {
    setItems((current) => current.map((item) => (item.id === id ? { ...item, ...change } : item)));
  }

  // One upload at a time, in the order the files were added.
  async function pump() {
    if (busy.current) return;
    busy.current = true;
    try {
      for (let job = pending.current.shift(); job; job = pending.current.shift()) {
        const { id, file } = job;
        update(id, { status: "uploading", progress: 0 });
        const result = await uploadFile(file, (progress) => {
          update(id, { progress });
        });
        if (result.kind === "ok") {
          update(id, {
            status: "done",
            progress: 1,
            duplicateOf: result.document.duplicate ? result.document.id : undefined,
          });
        } else {
          update(id, { status: "failed", failure: result });
        }
        if (result.kind === "ok") {
          await queryClient.invalidateQueries({ queryKey: documentsQueryKey });
        }
      }
    } finally {
      busy.current = false;
    }
  }

  function enqueue(item: QueueItem) {
    pending.current.push({ id: item.id, file: item.file });
    void pump();
  }

  function addFiles(files: Iterable<File>) {
    const added = Array.from(files, (file): QueueItem => {
      const id = nextId.current++;
      if (file.size === 0)
        return { id, file, status: "failed", progress: 0, failure: { kind: "empty" } };
      if (maxBytes !== undefined && file.size > maxBytes) {
        return { id, file, status: "failed", progress: 0, failure: { kind: "tooLarge" } };
      }
      return { id, file, status: "waiting", progress: 0 };
    });
    setItems((current) => [...current, ...added]);
    added.filter((item) => item.status === "waiting").forEach(enqueue);
  }

  function onDrop(event: DragEvent<HTMLElement>) {
    event.preventDefault();
    setDragging(false);
    addFiles(event.dataTransfer.files);
  }

  function failureText(failure: Failure): string {
    const size = maxBytes === undefined ? "" : formatBytes(maxBytes, i18n.language);
    switch (failure.kind) {
      case "throttled":
        return t("documents.upload.errors.throttled", {
          count: Math.max(1, Math.ceil(failure.retryAfterSeconds / 60)),
        });
      case "tooLarge":
        return t("documents.upload.errors.tooLarge", { size });
      default:
        return t(`documents.upload.errors.${failure.kind}`);
    }
  }

  function statusText(item: QueueItem): string {
    switch (item.status) {
      case "waiting":
        return t("documents.upload.waiting");
      case "uploading":
        return t("documents.upload.uploading", { percent: Math.round(item.progress * 100) });
      case "done":
        return item.duplicateOf ? t("documents.upload.duplicate") : t("documents.upload.done");
      case "failed":
        return item.failure ? failureText(item.failure) : t("documents.upload.errors.error");
    }
  }

  return (
    <div>
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- dropping is a
          pointer-only shortcut; the "choose files" button below is the keyboard-accessible path */}
      <section
        aria-label={t("documents.upload.title")}
        data-testid="dropzone"
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => {
          setDragging(false);
        }}
        onDrop={onDrop}
        className={cn(
          "flex flex-col items-center gap-3 rounded-lg border-2 border-dashed px-6 py-8 text-center",
          dragging ? "border-blue-700 bg-blue-50" : "border-slate-300 bg-slate-50",
        )}
      >
        <p className="text-sm text-slate-700">
          {dragging
            ? t("documents.upload.dropActive")
            : t("documents.upload.hint", {
                size: maxBytes === undefined ? "…" : formatBytes(maxBytes, i18n.language),
              })}
        </p>
        <Button type="button" onClick={() => input.current?.click()}>
          {t("documents.upload.choose")}
        </Button>
        <input
          ref={input}
          type="file"
          multiple
          accept={ACCEPT}
          aria-label={t("documents.upload.inputLabel")}
          className="sr-only"
          tabIndex={-1}
          onChange={(event) => {
            if (event.target.files) addFiles(event.target.files);
            event.target.value = ""; // allow choosing the same file again
          }}
        />
      </section>

      {items.length > 0 && (
        <ul aria-label={t("documents.upload.queueLabel")} className="mt-4 space-y-2">
          {items.map((item) => (
            <li
              key={item.id}
              className="flex flex-wrap items-center gap-3 rounded-md border border-slate-200 px-3 py-2 text-sm"
            >
              <span className="min-w-0 flex-1 truncate font-medium text-slate-900">
                {item.file.name}
              </span>
              {item.status === "uploading" && (
                <progress
                  className="h-2 w-32"
                  max={1}
                  value={item.progress}
                  aria-label={item.file.name}
                />
              )}
              <span
                role={item.status === "failed" ? "alert" : "status"}
                className={item.status === "failed" ? "text-red-800" : "text-slate-700"}
              >
                {statusText(item)}
              </span>
              {item.duplicateOf && (
                <Link className="text-blue-900 underline" to={`/documents/${item.duplicateOf}`}>
                  {t("documents.upload.openExisting")}
                </Link>
              )}
              {item.status === "failed" && item.failure && RETRYABLE.has(item.failure.kind) && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    update(item.id, { status: "waiting", progress: 0, failure: undefined });
                    enqueue(item);
                  }}
                >
                  {t("documents.upload.retry")}
                </Button>
              )}
              {(item.status === "failed" || item.status === "done") && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setItems((current) => current.filter((other) => other.id !== item.id));
                  }}
                >
                  {t("documents.upload.dismiss")}
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      {items.some((item) => item.status === "done") && (
        <Button
          size="sm"
          variant="ghost"
          className="mt-2"
          onClick={() => {
            setItems((current) => current.filter((item) => item.status !== "done"));
          }}
        >
          {t("documents.upload.clearFinished")}
        </Button>
      )}
    </div>
  );
}
