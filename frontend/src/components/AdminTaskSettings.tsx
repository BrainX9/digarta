import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import {
  saveTaskPreview,
  taskSettingsQueryKey,
  useTaskSettings,
  type TaskPreview,
} from "@/api/tasks";
import { Card } from "@/components/ui/card";

const OPTIONS: readonly TaskPreview[] = ["thumbnail", "link"];

/** How the task detail view shows the document (0.6.5, ADR-0017); for all users. */
export function AdminTaskSettings() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const settings = useTaskSettings();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  async function choose(preview: TaskPreview) {
    setBusy(true);
    setMessage(null);
    const saved = await saveTaskPreview(preview);
    setBusy(false);
    setMessage(
      saved
        ? { ok: true, text: t("tasks.settings.saved") }
        : { ok: false, text: t("tasks.settings.error") },
    );
    await queryClient.invalidateQueries({ queryKey: taskSettingsQueryKey });
  }

  return (
    <Card aria-labelledby="admin-tasks">
      <h2 id="admin-tasks" className="text-lg font-semibold text-slate-900">
        {t("tasks.settings.title")}
      </h2>
      <p className="mt-2 text-sm text-slate-700">{t("tasks.settings.intro")}</p>
      {settings.isError && (
        <p role="alert" className="mt-3 text-sm text-red-800">
          {t("tasks.settings.loadError")}
        </p>
      )}
      {settings.data && (
        <fieldset className="mt-3 space-y-2" disabled={busy}>
          <legend className="text-sm font-medium text-slate-900">
            {t("tasks.settings.preview")}
          </legend>
          {OPTIONS.map((option) => (
            <label key={option} className="flex items-start gap-2 text-sm text-slate-900">
              <input
                type="radio"
                name="task-preview"
                className="mt-0.5 h-4 w-4"
                checked={settings.data.preview === option}
                onChange={() => void choose(option)}
              />
              {t(`tasks.settings.${option}`)}
            </label>
          ))}
        </fieldset>
      )}
      {message && (
        <p
          role={message.ok ? "status" : "alert"}
          className={`mt-3 text-sm ${message.ok ? "text-green-800" : "text-red-800"}`}
        >
          {message.text}
        </p>
      )}
    </Card>
  );
}
