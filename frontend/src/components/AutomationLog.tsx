import { useTranslation } from "react-i18next";

import { useAutomationRun } from "@/api/automations";
import type { DocumentInfo } from "@/api/client";

const STEPS = ["intake", "plan", "ocr", "suggest", "approve", "export"] as const;

/** What the owner's automation did with this document (0.7.0, ADR-0019); only steps,
 * statuses and reasons, never content. Nothing is shown without an automation. */
export function AutomationLog({ document }: { document: DocumentInfo }) {
  const { t, i18n } = useTranslation();
  const run = useAutomationRun(document.id, document.state).data;
  if (!run) return null;
  const time = new Intl.DateTimeFormat(i18n.language, { timeStyle: "short", dateStyle: "short" });
  return (
    <section
      aria-labelledby="automation-log"
      className="rounded-md border border-slate-200 bg-slate-50 p-3 text-sm"
    >
      <h3 id="automation-log" className="font-medium text-slate-900">
        {t("automationLog.title")}{" "}
        <span className="font-normal text-slate-700">
          · {t(`automationLog.status.${run.status}`, { defaultValue: run.status })}
        </span>
      </h3>
      <ol className="mt-2 space-y-1">
        {run.steps.map((entry, index) => {
          const name = String(entry.step);
          const status = String(entry.status);
          const reason = typeof entry.reason === "string" ? entry.reason : null;
          const at = typeof entry.at === "string" ? time.format(new Date(entry.at)) : "";
          return (
            <li key={`${name}-${String(index)}`} className="flex flex-wrap gap-x-2">
              <span className="text-slate-600">{at}</span>
              <span>
                {(STEPS as readonly string[]).includes(name)
                  ? t(`automationLog.step.${name as (typeof STEPS)[number]}`)
                  : name}
                : {t(`automationLog.result.${status}`, { defaultValue: status })}
              </span>
              {reason && (
                <span className="text-amber-900">
                  ({t(`automationLog.reason.${reason}`, { defaultValue: reason })})
                </span>
              )}
              {typeof entry.privacy_class === "number" && name !== "plan" && (
                <span>{t("automationLog.class", { value: entry.privacy_class })}</span>
              )}
            </li>
          );
        })}
      </ol>
    </section>
  );
}
