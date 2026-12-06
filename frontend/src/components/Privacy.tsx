import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import type { AvailableModel, DocumentInfo } from "@/api/client";
import { setDocumentPrivacyClass, useAIModels } from "@/api/revisions";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";

export type PrivacyClass = 1 | 2 | 3;

const STYLE: Record<PrivacyClass, string> = {
  1: "border-green-700 bg-green-50 text-green-900",
  2: "border-amber-600 bg-amber-50 text-amber-950",
  3: "border-red-700 bg-red-50 text-red-900",
};
// A shape per class, so the class never depends on colour alone.
const SYMBOL: Record<PrivacyClass, string> = { 1: "●", 2: "▲", 3: "■" };
const LEVEL = {
  1: "privacy.level.1",
  2: "privacy.level.2",
  3: "privacy.level.3",
} as const;

/** "● Class 1 · high protection" in green, orange or red (0.5.0, ADR-0014). */
export function PrivacyBadge({ value }: { value: PrivacyClass | null | undefined }) {
  const { t } = useTranslation();
  if (!value) {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-slate-400 bg-slate-50 px-1.5 py-0.5 text-xs font-medium text-slate-800">
        ○ {t("privacy.unclassified")}
      </span>
    );
  }
  return (
    <span
      className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-xs font-medium ${STYLE[value]}`}
    >
      <span aria-hidden="true">{SYMBOL[value]}</span>
      {t("privacy.badge", { value, level: t(LEVEL[value]) })}
    </span>
  );
}

/** Shows the document's class and lets the owner change it (lowering needs a confirmation). */
export function DocumentPrivacy({ document }: { document: DocumentInfo }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const current = document.privacy_class;
  const [choice, setChoice] = useState<PrivacyClass | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function save(value: PrivacyClass, confirm: boolean) {
    setBusy(true);
    const result = await setDocumentPrivacyClass(document.id, value, confirm);
    setBusy(false);
    if (result === "ok") {
      setChoice(null);
      setMessage(null);
      await queryClient.invalidateQueries({ queryKey: ["documents"] });
      await queryClient.invalidateQueries({ queryKey: ["ai", "models"] });
    } else {
      setMessage(t(`privacy.errors.${result}`, { defaultValue: t("privacy.errors.error") }));
    }
  }

  return (
    <div className="rounded-md border border-slate-200 p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium text-slate-900">{t("privacy.document")}</span>
        <PrivacyBadge value={current} />
        <Label htmlFor="privacy-class" className="sr-only">
          {t("privacy.change")}
        </Label>
        <select
          id="privacy-class"
          className="h-8 rounded-md border border-slate-300 bg-white px-2 text-sm text-slate-900"
          value={choice ?? current}
          disabled={busy}
          onChange={(event) => {
            const value = Number(event.target.value) as PrivacyClass;
            setMessage(null);
            if (value === current) setChoice(null);
            else if (value < current) void save(value, false);
            else setChoice(value); // lowering: confirm first
          }}
        >
          {([1, 2, 3] as const).map((value) => (
            <option key={value} value={value}>
              {t("privacy.badge", { value, level: t(LEVEL[value]) })}
            </option>
          ))}
        </select>
      </div>
      <p className="mt-1 text-xs text-slate-600">{t("privacy.explain")}</p>
      {choice !== null && choice > current && (
        <div
          role="alertdialog"
          aria-labelledby="privacy-lower"
          className="mt-2 rounded-md bg-amber-50 p-2"
        >
          <p id="privacy-lower" className="text-amber-950">
            {t("privacy.lowerConfirm", { from: current, to: choice })}
          </p>
          <div className="mt-2 flex gap-2">
            <Button type="button" size="sm" disabled={busy} onClick={() => void save(choice, true)}>
              {t("privacy.lower")}
            </Button>
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => {
                setChoice(null);
              }}
            >
              {t("privacy.cancel")}
            </Button>
          </div>
        </div>
      )}
      {message && (
        <p role="alert" className="mt-2 text-red-800">
          {message}
        </p>
      )}
    </div>
  );
}

const LAST_MODEL_KEY = "digarta.ai.lastModel";

export function rememberModel(id: string) {
  window.localStorage.setItem(LAST_MODEL_KEY, id);
}

function allowed(model: AvailableModel) {
  return !model.blocked_reason;
}

/** The model to start with: the last used one if this document allows it, else the first
 * allowed one. Only a convenience: the server checks every transfer. */
export function preselect(models: AvailableModel[], chosen: string): string {
  const pick = models.find((m) => m.id === chosen && allowed(m));
  if (pick) return pick.id;
  const last = window.localStorage.getItem(LAST_MODEL_KEY);
  return (models.find((m) => m.id === last && allowed(m)) ?? models.find(allowed))?.id ?? "";
}

/** One model picker for suggestions and chat: grouped by class, blocked models greyed out
 * with the reason (0.5.0). */
export function ModelPicker({
  id,
  label,
  document,
  value,
  onChange,
}: {
  id: string;
  label: string;
  document: DocumentInfo;
  value: string;
  onChange: (id: string) => void;
}) {
  const { t } = useTranslation();
  const models = useAIModels(document.id);
  const list = models.data ?? [];
  const chosen = list.find((m) => m.id === value);
  const blocked = list.filter((m) => !allowed(m));
  const groups = ([1, 2, 3, null] as const)
    .map((value) => ({ value, items: list.filter((m) => (m.privacy_class ?? null) === value) }))
    .filter((group) => group.items.length > 0);

  if (list.length === 0) return null;
  return (
    <div className="flex-1 space-y-1">
      <Label htmlFor={id}>{label}</Label>
      {list.some(allowed) ? (
        <select
          id={id}
          className="flex h-10 w-full rounded-md border border-slate-300 bg-white px-3 text-sm text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700"
          value={value}
          onChange={(event) => {
            onChange(event.target.value);
          }}
        >
          {groups.map((group) => (
            <optgroup
              key={String(group.value)}
              label={
                group.value
                  ? t("privacy.badge", {
                      value: group.value,
                      level: t(LEVEL[group.value]),
                    })
                  : t("privacy.unclassified")
              }
            >
              {group.items.map((model) => (
                <option key={model.id} value={model.id} disabled={!allowed(model)}>
                  {model.display_name} – {model.provider_name}
                  {model.external ? ` (${t("metadata.suggest.external")})` : ""}
                  {allowed(model) ? "" : ` – ${t("privacy.blocked")}`}
                </option>
              ))}
            </optgroup>
          ))}
        </select>
      ) : (
        <p role="status" className="rounded-md bg-amber-50 p-2 text-sm text-amber-950">
          {t("privacy.noModel", { value: document.privacy_class })}
        </p>
      )}
      {chosen && (
        <p className="flex flex-wrap items-center gap-2 text-xs text-slate-600">
          <PrivacyBadge value={chosen.privacy_class ?? null} />
          {chosen.external && (
            <span className="text-amber-900">{t("metadata.suggest.externalHint")}</span>
          )}
        </p>
      )}
      {blocked.length > 0 && (
        <details className="text-xs text-slate-600">
          <summary className="cursor-pointer">
            {t("privacy.blockedCount", { count: blocked.length })}
          </summary>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {blocked.map((model) => (
              <li key={model.id}>
                {model.display_name}:{" "}
                {model.blocked_reason === "model_unclassified"
                  ? t("privacy.reason.model_unclassified")
                  : t("privacy.reason.privacy_class", {
                      model: model.privacy_class,
                      document: document.privacy_class,
                    })}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
