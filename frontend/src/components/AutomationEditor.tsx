import { useState } from "react";
import { useTranslation } from "react-i18next";

import type {
  Automation,
  AutomationActions,
  AutomationBody,
  AutomationCondition,
} from "@/api/automations";
import { AUTOMATION_CONDITION_KINDS } from "@/api/automations";
import { usePaperless } from "@/api/paperless";
import { useApiKeys, useCurrentUser } from "@/api/queries";
import { useAIModels, useOcrModels, usePaperlessMetadata } from "@/api/revisions";
import { CONSEQUENCE_KINDS, type ConsequenceKind } from "@/api/rules";
import { SELECT_CLASS } from "@/components/MetadataEditor";
import {
  AddSelect,
  ConsequenceInput,
  consequenceDone,
  newConsequence,
  problemText,
} from "@/components/RuleEditor";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

type Condition = AutomationCondition;
const CONTENT_KINDS = new Set(["title_contains", "text_contains", "sender", "missing_text"]);

function newCondition(kind: Condition["kind"]): Condition {
  switch (kind) {
    case "source":
      return { kind, value: "api" };
    case "api_key":
      return { kind, id: "" };
    case "file_kind":
      return { kind, value: "pdf" };
    case "sender":
      return { kind, value: "" };
    case "missing_text":
      return { kind };
    default:
      return { kind, text: "" };
  }
}

function conditionDone(c: Condition): boolean {
  if (c.kind === "api_key") return c.id !== "";
  if (c.kind === "sender") return c.value.trim().length >= 4;
  if (c.kind === "title_contains" || c.kind === "text_contains") return c.text.trim().length >= 2;
  return true;
}

const EMPTY_ACTIONS: AutomationActions = {
  privacy_class: null,
  instance_id: null,
  consequences: [],
  ocr: null,
  suggest: { mode: "none", model_id: null },
  auto_approve: { enabled: false, document_types: [] },
  auto_export: false,
};

/** Creates or edits an automation rule (0.7.0, ADR-0019); nothing is stored here. */
export function AutomationEditor({
  initial,
  busy,
  problems,
  onSubmit,
  onCancel,
}: {
  initial?: Automation | undefined;
  busy: boolean;
  problems?: string[] | undefined;
  onSubmit: (body: AutomationBody) => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const user = useCurrentUser().data;
  const keys = (useApiKeys().data ?? []).filter((k) => k.status === "active");
  const instances = (usePaperless().data?.instances ?? []).filter((i) => i.connection);
  const models = useAIModels().data ?? [];
  const ocrModels = useOcrModels().data ?? [];
  const [name, setName] = useState(initial?.name ?? "");
  const [conditions, setConditions] = useState<Condition[]>(initial?.conditions ?? []);
  const [actions, setActions] = useState<AutomationActions>(initial?.actions ?? EMPTY_ACTIONS);
  const instanceId = actions.instance_id ?? "";
  const metadata = usePaperlessMetadata(instanceId).data;
  const allowed = user?.automation_allowed ?? false;
  const usedKinds = new Set(conditions.map((c) => c.kind));
  const usedTargets = new Set(
    actions.consequences.map((c) => (c.kind === "set_custom_field" ? "" : c.kind)),
  );
  const content = conditions.some((c) => CONTENT_KINDS.has(c.kind));
  const ready =
    name.trim() !== "" &&
    conditions.length > 0 &&
    conditions.every(conditionDone) &&
    actions.consequences.every(consequenceDone) &&
    (actions.suggest.mode !== "ai" || actions.suggest.model_id != null) &&
    (actions.ocr == null || actions.ocr.model_id !== "") &&
    (actions.consequences.length === 0 || instanceId !== "");

  function update(changes: Partial<AutomationActions>) {
    setActions({ ...actions, ...changes });
  }

  function setCondition(index: number, value: Condition | null) {
    const next = [...conditions];
    if (value === null) next.splice(index, 1);
    else next[index] = value;
    setConditions(next);
  }

  return (
    <form
      className="space-y-4"
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (ready) onSubmit({ name: name.trim(), conditions, actions });
      }}
    >
      <div className="space-y-1">
        <Label htmlFor="automation-name">{t("automations.name")}</Label>
        <Input
          id="automation-name"
          maxLength={100}
          value={name}
          onChange={(event) => {
            setName(event.target.value);
          }}
        />
      </div>

      <fieldset className="space-y-2">
        <legend className="text-sm font-medium text-slate-900">{t("rules.conditions")}</legend>
        <p className="text-xs text-slate-600">{t("automations.conditionsHint")}</p>
        {conditions.map((condition, index) => (
          <div key={`${condition.kind}-${String(index)}`} className="flex items-end gap-2">
            <div className="flex-1 space-y-1">
              <Label htmlFor={`acond-${String(index)}`}>
                {t(`automations.condition.${condition.kind}`)}
              </Label>
              <ConditionInput
                id={`acond-${String(index)}`}
                condition={condition}
                keys={keys}
                onChange={(value) => {
                  setCondition(index, value);
                }}
              />
            </div>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              aria-label={t("rules.remove")}
              onClick={() => {
                setCondition(index, null);
              }}
            >
              ×
            </Button>
          </div>
        ))}
        <AddSelect
          label={t("rules.addCondition")}
          options={AUTOMATION_CONDITION_KINDS.filter(
            (kind) => !usedKinds.has(kind) || kind === "title_contains" || kind === "text_contains",
          ).map((kind) => ({ value: kind, label: t(`automations.condition.${kind}`) }))}
          onAdd={(kind) => {
            setConditions([...conditions, newCondition(kind as Condition["kind"])]);
          }}
        />
      </fieldset>

      <fieldset className="space-y-3">
        <legend className="text-sm font-medium text-slate-900">{t("automations.actions")}</legend>
        {!allowed && (
          <p className="rounded-md bg-amber-50 p-2 text-xs text-amber-950">
            {t("automations.notAllowed")}
          </p>
        )}
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1">
            <Label htmlFor="automation-class">{t("automations.privacyClass")}</Label>
            <select
              id="automation-class"
              className={SELECT_CLASS}
              value={actions.privacy_class ?? ""}
              onChange={(event) => {
                update({
                  privacy_class: event.target.value ? Number(event.target.value) : null,
                });
              }}
            >
              <option value="">{t("automations.unchanged")}</option>
              {[1, 2, 3].map((value) => (
                <option key={value} value={value}>
                  {t("automations.classOption", { value })}
                </option>
              ))}
            </select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="automation-instance">{t("metadata.instance")}</Label>
            <select
              id="automation-instance"
              className={SELECT_CLASS}
              value={instanceId}
              onChange={(event) => {
                update({
                  instance_id: event.target.value || null,
                  consequences: [],
                  auto_approve: { ...actions.auto_approve, document_types: [] },
                });
              }}
            >
              <option value="">{t("automations.noInstance")}</option>
              {instances.map((instance) => (
                <option key={instance.id} value={instance.id}>
                  {instance.name}
                </option>
              ))}
            </select>
          </div>
        </div>
        {content && actions.privacy_class != null && (
          <p role="note" className="rounded-md bg-amber-50 p-2 text-xs text-amber-950">
            {t("automations.contentClassWarning")}
          </p>
        )}

        {instanceId && metadata && (
          <div className="space-y-2">
            <p className="text-sm font-medium text-slate-900">{t("automations.metadata")}</p>
            {actions.consequences.map((consequence, index) => (
              <div key={`${consequence.kind}-${String(index)}`} className="flex items-end gap-2">
                <div className="flex-1 space-y-1">
                  <ConsequenceInput
                    id={`acons-${String(index)}`}
                    consequence={consequence}
                    data={metadata}
                    onChange={(value) => {
                      const next = [...actions.consequences];
                      next[index] = value;
                      update({ consequences: next });
                    }}
                  />
                </div>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-label={t("rules.remove")}
                  onClick={() => {
                    update({ consequences: actions.consequences.filter((_, i) => i !== index) });
                  }}
                >
                  ×
                </Button>
              </div>
            ))}
            <AddSelect
              label={t("rules.addConsequence")}
              options={CONSEQUENCE_KINDS.filter(
                (kind) =>
                  (kind !== "set_task" || metadata.task_field != null) &&
                  (kind === "set_custom_field" || !usedTargets.has(kind)),
              ).map((kind) => ({ value: kind, label: t(`rules.consequence.kind.${kind}`) }))}
              onAdd={(kind) => {
                update({
                  consequences: [...actions.consequences, newConsequence(kind as ConsequenceKind)],
                });
              }}
            />
          </div>
        )}

        <fieldset className="space-y-1">
          <legend className="text-sm font-medium text-slate-900">
            {t("automations.ocr.label")}
          </legend>
          <label className="flex items-center gap-2 text-sm text-slate-900">
            <input
              type="checkbox"
              className="h-4 w-4"
              checked={actions.ocr != null}
              disabled={!allowed || ocrModels.length === 0}
              onChange={(event) => {
                update({
                  ocr: event.target.checked
                    ? { model_id: ocrModels[0]?.id ?? "", scope: "missing" }
                    : null,
                });
              }}
            />
            {t("automations.ocr.enable")}
          </label>
          {actions.ocr != null && (
            <div className="flex flex-col gap-2 sm:flex-row">
              <select
                aria-label={t("automations.ocr.model")}
                className={`${SELECT_CLASS} max-w-sm`}
                value={actions.ocr.model_id}
                onChange={(event) => {
                  if (actions.ocr)
                    update({ ocr: { ...actions.ocr, model_id: event.target.value } });
                }}
              >
                <option value="">{t("metadata.choose")}</option>
                {ocrModels.map((model) => (
                  <option key={model.id} value={model.id}>
                    {model.display_name}
                  </option>
                ))}
              </select>
              <select
                aria-label={t("automations.ocr.scope")}
                className={`${SELECT_CLASS} max-w-sm`}
                value={actions.ocr.scope}
                onChange={(event) => {
                  if (actions.ocr)
                    update({
                      ocr: { ...actions.ocr, scope: event.target.value as "missing" | "all" },
                    });
                }}
              >
                <option value="missing">{t("ocr.scope.missing")}</option>
                <option value="all">{t("ocr.scope.all")}</option>
              </select>
            </div>
          )}
          <p className="text-xs text-slate-600">
            {t(ocrModels.length === 0 ? "automations.ocr.none" : "automations.ocr.hint")}
          </p>
        </fieldset>

        <fieldset className="space-y-1">
          <legend className="text-sm font-medium text-slate-900">
            {t("automations.suggest.label")}
          </legend>
          {(["none", "rules", "ai"] as const).map((mode) => (
            <label key={mode} className="flex items-center gap-2 text-sm text-slate-900">
              <input
                type="radio"
                name="automation-suggest"
                checked={actions.suggest.mode === mode}
                disabled={mode === "ai" && !allowed}
                onChange={() => {
                  update({
                    suggest: { mode, model_id: mode === "ai" ? (models[0]?.id ?? null) : null },
                    auto_approve:
                      mode === "none"
                        ? { ...actions.auto_approve, enabled: false }
                        : actions.auto_approve,
                  });
                }}
              />
              {t(`automations.suggest.${mode}`)}
            </label>
          ))}
          {actions.suggest.mode === "ai" && (
            <select
              aria-label={t("automations.suggest.model")}
              className={`${SELECT_CLASS} max-w-sm`}
              value={actions.suggest.model_id ?? ""}
              onChange={(event) => {
                update({ suggest: { mode: "ai", model_id: event.target.value || null } });
              }}
            >
              <option value="">{t("metadata.choose")}</option>
              {models.map((model) => (
                <option key={model.id} value={model.id}>
                  {model.display_name}
                </option>
              ))}
            </select>
          )}
        </fieldset>

        <label className="flex items-center gap-2 text-sm text-slate-900">
          <input
            type="checkbox"
            className="h-4 w-4"
            checked={actions.auto_approve.enabled}
            disabled={!allowed || actions.suggest.mode === "none"}
            onChange={(event) => {
              update({ auto_approve: { ...actions.auto_approve, enabled: event.target.checked } });
            }}
          />
          {t("automations.autoApprove")}
        </label>
        {actions.auto_approve.enabled && (
          <div className="ml-6 space-y-1">
            <p className="text-xs text-slate-600">{t("automations.autoApproveHint")}</p>
            {metadata && (
              <div className="flex flex-wrap gap-2">
                {metadata.document_types.map((type) => (
                  <label key={type.id} className="flex items-center gap-1 text-sm">
                    <input
                      type="checkbox"
                      checked={actions.auto_approve.document_types.includes(type.id)}
                      onChange={(event) => {
                        const ids = actions.auto_approve.document_types;
                        update({
                          auto_approve: {
                            enabled: true,
                            document_types: event.target.checked
                              ? [...ids, type.id]
                              : ids.filter((id) => id !== type.id),
                          },
                        });
                      }}
                    />
                    {type.name}
                  </label>
                ))}
              </div>
            )}
          </div>
        )}
        <label className="flex items-center gap-2 text-sm text-slate-900">
          <input
            type="checkbox"
            className="h-4 w-4"
            checked={actions.auto_export}
            disabled={!allowed}
            onChange={(event) => {
              update({ auto_export: event.target.checked });
            }}
          />
          {t("automations.autoExport")}
        </label>
        <p className="text-xs text-slate-600">{t("automations.separateHint")}</p>
      </fieldset>

      {problems && problems.length > 0 && (
        <ul role="alert" className="list-disc rounded-md bg-red-50 p-3 pl-6 text-sm text-red-800">
          {problems.map((problem) => (
            <li key={problem}>
              {t(`automations.problem.${problem.split(":")[0] ?? ""}`, {
                defaultValue: problemText(t, problem),
              })}
            </li>
          ))}
        </ul>
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={busy || !ready}>
          {t("rules.save")}
        </Button>
        <Button type="button" variant="outline" disabled={busy} onClick={onCancel}>
          {t("rules.cancel")}
        </Button>
      </div>
    </form>
  );
}

function ConditionInput({
  id,
  condition,
  keys,
  onChange,
}: {
  id: string;
  condition: Condition;
  keys: { id: string; name: string; prefix: string }[];
  onChange: (value: Condition) => void;
}) {
  const { t } = useTranslation();
  switch (condition.kind) {
    case "source":
      return (
        <select
          id={id}
          className={SELECT_CLASS}
          value={condition.value}
          onChange={(event) => {
            onChange({ kind: "source", value: event.target.value as "web" | "api" });
          }}
        >
          <option value="api">{t("automations.source.api")}</option>
          <option value="web">{t("automations.source.web")}</option>
        </select>
      );
    case "file_kind":
      return (
        <select
          id={id}
          className={SELECT_CLASS}
          value={condition.value}
          onChange={(event) => {
            onChange({ kind: "file_kind", value: event.target.value as "pdf" | "eml" });
          }}
        >
          <option value="pdf">PDF</option>
          <option value="eml">{t("automations.fileKind.eml")}</option>
        </select>
      );
    case "api_key":
      return (
        <select
          id={id}
          className={SELECT_CLASS}
          value={condition.id}
          onChange={(event) => {
            onChange({ kind: "api_key", id: event.target.value });
          }}
        >
          <option value="">{t("metadata.choose")}</option>
          {keys.map((key) => (
            <option key={key.id} value={key.id}>
              {key.name} ({key.prefix}…)
            </option>
          ))}
        </select>
      );
    case "missing_text":
      return (
        <p id={id} className="py-2 text-sm text-slate-700">
          {t("automations.missingTextHint")}
        </p>
      );
    case "sender":
      return (
        <Input
          id={id}
          maxLength={254}
          placeholder={t("rules.senderPlaceholder")}
          value={condition.value}
          onChange={(event) => {
            onChange({ kind: "sender", value: event.target.value });
          }}
        />
      );
    default:
      return (
        <Input
          id={id}
          maxLength={100}
          placeholder={t("rules.keywordPlaceholder")}
          value={condition.text}
          onChange={(event) => {
            onChange({ kind: condition.kind, text: event.target.value });
          }}
        />
      );
  }
}
