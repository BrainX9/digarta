import { useTranslation } from "react-i18next";

import { useTaskHistory, type TaskEvent } from "@/api/tasks";
import { Card } from "@/components/ui/card";

const FIXED_FIELDS = {
  title: "metadata.title",
  created: "metadata.created",
  archive_serial_number: "metadata.asn",
  correspondent: "metadata.correspondent",
  document_type: "metadata.documentType",
  tags: "metadata.tagsLabel",
} as const;

/** The history of one task (0.7.0, ADR-0021): what happened, when, where and by whom.
 * Field names only; values and notes are never part of the history. */
export function TaskHistory({
  instanceId,
  paperlessId,
  fieldName,
}: {
  instanceId: string;
  paperlessId: number;
  fieldName: (id: number) => string | undefined;
}) {
  const { t, i18n } = useTranslation();
  const history = useTaskHistory(instanceId, String(paperlessId));
  const when = new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium", timeStyle: "short" });
  const format = (value: string) => when.format(new Date(value));

  function label(name: string): string {
    if (name in FIXED_FIELDS) return t(FIXED_FIELDS[name as keyof typeof FIXED_FIELDS]);
    const id = Number(name.replace("custom_fields.", ""));
    return (Number.isInteger(id) ? fieldName(id) : undefined) ?? t("metadata.unknownField");
  }

  function line(event: TaskEvent) {
    const parts = [t(`taskHistory.origin.${event.origin as "digarta"}`)];
    if (event.by_me) parts.push(t("taskHistory.byMe"));
    if (event.fields.length > 0)
      parts.push(t("taskHistory.fields", { fields: event.fields.map(label).join(", ") }));
    return parts.join(" · ");
  }

  const data = history.data;
  return (
    <Card>
      <h2 className="text-lg font-semibold text-slate-900">{t("taskHistory.title")}</h2>
      {history.isError && (
        <p role="alert" className="mt-3 text-sm text-red-800">
          {t("taskHistory.loadError")}
        </p>
      )}
      {data && (
        <>
          {data.status !== null && (
            <p className="mt-2 text-sm text-slate-700">
              {data.status === "done" && data.done_at
                ? t("taskHistory.doneAt", { date: format(data.done_at) })
                : data.flagged_at
                  ? t("taskHistory.flaggedAt", { date: format(data.flagged_at) })
                  : t("taskHistory.flaggedUnknown")}
            </p>
          )}
          {data.events.length === 0 ? (
            <p className="mt-3 text-sm text-slate-700">{t("taskHistory.empty")}</p>
          ) : (
            <ol className="mt-3 space-y-2 text-sm">
              {data.events.map((event, index) => (
                <li
                  key={`${event.created_at}-${String(index)}`}
                  className="border-l-2 border-slate-200 pl-3"
                >
                  <span className="font-medium text-slate-900">
                    {t(`taskHistory.event.${event.event as "done"}`)}
                  </span>{" "}
                  <time className="text-slate-600" dateTime={event.created_at}>
                    {format(event.created_at)}
                  </time>
                  <span className="block text-slate-700">{line(event)}</span>
                  {event.outcome === "failure" && (
                    <span className="block font-medium text-red-800">
                      {t("taskHistory.failed", { code: event.error_code ?? "error" })}
                    </span>
                  )}
                </li>
              ))}
            </ol>
          )}
        </>
      )}
    </Card>
  );
}
