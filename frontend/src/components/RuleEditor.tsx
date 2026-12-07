import type { TFunction } from "i18next";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import type { PaperlessMetadataView } from "@/api/client";
import { usePaperlessMetadata } from "@/api/revisions";
import {
  CONDITION_KINDS,
  CONSEQUENCE_KINDS,
  type Condition,
  type ConditionKind,
  type Consequence,
  type ConsequenceKind,
} from "@/api/rules";
import { CustomFieldInput, SELECT_CLASS, TagPicker } from "@/components/MetadataEditor";
import { PrivacyBadge, type PrivacyClass } from "@/components/Privacy";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

type Named = { id: number; name: string };

const LEVEL = { 1: "privacy.level.1", 2: "privacy.level.2", 3: "privacy.level.3" } as const;

function nameOf(list: Named[] | undefined, id: number): string {
  return list?.find((item) => item.id === id)?.name ?? `#${String(id)}`;
}

export function conditionText(t: TFunction, c: Condition, data: PaperlessMetadataView | undefined) {
  switch (c.kind) {
    case "correspondent":
      return t("rules.condition.text.correspondent", { name: nameOf(data?.correspondents, c.id) });
    case "document_type":
      return t("rules.condition.text.document_type", { name: nameOf(data?.document_types, c.id) });
    case "title_contains":
      return t("rules.condition.text.title_contains", { text: c.text });
    case "text_contains":
      return t("rules.condition.text.text_contains", { text: c.text });
    case "sender":
      return t("rules.condition.text.sender", { text: c.value });
  }
}

export function consequenceText(
  t: TFunction,
  c: Consequence,
  data: PaperlessMetadataView | undefined,
) {
  switch (c.kind) {
    case "set_correspondent":
      return t("rules.consequence.text.set_correspondent", {
        name: nameOf(data?.correspondents, c.id),
      });
    case "set_document_type":
      return t("rules.consequence.text.set_document_type", {
        name: nameOf(data?.document_types, c.id),
      });
    case "add_tags":
      return t("rules.consequence.text.add_tags", {
        names: c.ids.map((id) => nameOf(data?.tags, id)).join(", "),
      });
    case "set_custom_field": {
      const field = data?.custom_fields.find((f) => f.id === c.field);
      const option = field?.select_options.find((o) => o.id === c.value)?.label;
      const value =
        option ??
        (typeof c.value === "boolean"
          ? t(c.value ? "metadata.yes" : "metadata.no")
          : String(c.value));
      return t("rules.consequence.text.set_custom_field", {
        name: field?.name ?? `#${String(c.field)}`,
        value,
      });
    }
    case "set_task":
      return t(c.value ? "rules.consequence.text.task_on" : "rules.consequence.text.task_off");
  }
}

/** "If … then …" in words, with names from the user's Paperless-ngx metadata. */
export function RuleText({
  instanceId,
  conditions,
  consequences,
}: {
  instanceId: string;
  conditions: Condition[];
  consequences: Consequence[];
}) {
  const { t } = useTranslation();
  const data = usePaperlessMetadata(instanceId).data;
  return (
    <div className="text-sm text-slate-900">
      <p>
        <span className="font-medium">{t("rules.if")}</span>{" "}
        {conditions.map((c) => conditionText(t, c, data)).join(t("rules.and"))}
      </p>
      <p>
        <span className="font-medium">{t("rules.then")}</span>{" "}
        {consequences.map((c) => consequenceText(t, c, data)).join("; ")}
      </p>
    </div>
  );
}

/** The plain words of a rule, for searching. */
export function ruleWords(
  t: TFunction,
  data: PaperlessMetadataView | undefined,
  conditions: Condition[],
  consequences: Consequence[],
): string {
  return [
    ...conditions.map((c) => conditionText(t, c, data)),
    ...consequences.map((c) => consequenceText(t, c, data)),
  ].join(" ");
}

function newCondition(kind: ConditionKind): Condition {
  switch (kind) {
    case "correspondent":
    case "document_type":
      return { kind, id: 0 };
    case "title_contains":
    case "text_contains":
      return { kind, text: "" };
    case "sender":
      return { kind, value: "" };
  }
}

export function newConsequence(kind: ConsequenceKind): Consequence {
  switch (kind) {
    case "set_correspondent":
    case "set_document_type":
      return { kind, id: 0 };
    case "add_tags":
      return { kind, ids: [] };
    case "set_custom_field":
      return { kind, field: 0, value: null };
    case "set_task":
      return { kind, value: true };
  }
}

function conditionDone(c: Condition): boolean {
  if (c.kind === "correspondent" || c.kind === "document_type") return c.id > 0;
  if (c.kind === "sender") return c.value.trim().length >= 4;
  return c.text.trim().length >= 2;
}

export function consequenceDone(c: Consequence): boolean {
  if (c.kind === "set_correspondent" || c.kind === "set_document_type") return c.id > 0;
  if (c.kind === "add_tags") return c.ids.length > 0;
  if (c.kind === "set_custom_field") return c.field > 0 && c.value !== null && c.value !== "";
  return true;
}

export interface RuleDraft {
  conditions: Condition[];
  consequences: Consequence[];
  privacyClass: PrivacyClass;
}

/** Edits the conditions, consequences and privacy class of a rule; nothing is stored here. */
export function RuleEditor({
  instanceId,
  initial,
  sourceClass,
  busy,
  submitLabel,
  problems,
  onSubmit,
  onCancel,
}: {
  instanceId: string;
  initial: RuleDraft;
  sourceClass?: PrivacyClass | undefined;
  busy: boolean;
  submitLabel: string;
  problems?: string[] | undefined;
  onSubmit: (draft: RuleDraft) => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const metadata = usePaperlessMetadata(instanceId);
  const [draft, setDraft] = useState<RuleDraft>(initial);
  const data = metadata.data;
  const usedConditions = new Set(draft.conditions.map((c) => c.kind));
  const usedTargets = new Set(
    draft.consequences.map((c) => (c.kind === "set_custom_field" ? "" : c.kind)),
  );
  const ready =
    draft.conditions.length > 0 &&
    draft.consequences.length > 0 &&
    draft.conditions.every(conditionDone) &&
    draft.consequences.every(consequenceDone);

  function setCondition(index: number, value: Condition | null) {
    const next = [...draft.conditions];
    if (value === null) next.splice(index, 1);
    else next[index] = value;
    setDraft({ ...draft, conditions: next });
  }

  function setConsequence(index: number, value: Consequence | null) {
    const next = [...draft.consequences];
    if (value === null) next.splice(index, 1);
    else next[index] = value;
    setDraft({ ...draft, consequences: next });
  }

  if (metadata.isPending) return <p className="text-sm text-slate-600">{t("status.loading")}</p>;
  if (!data) {
    return (
      <p role="alert" className="text-sm text-red-800">
        {t("metadata.loadError")}
      </p>
    );
  }

  return (
    <form
      className="space-y-4"
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (ready) onSubmit(draft);
      }}
    >
      <fieldset className="space-y-2">
        <legend className="text-sm font-medium text-slate-900">{t("rules.conditions")}</legend>
        <p className="text-xs text-slate-600">{t("rules.conditionsHint")}</p>
        {draft.conditions.map((condition, index) => (
          <div key={`${condition.kind}-${String(index)}`} className="flex items-end gap-2">
            <div className="flex-1 space-y-1">
              <Label htmlFor={`cond-${String(index)}`}>
                {t(`rules.condition.kind.${condition.kind}`)}
              </Label>
              <ConditionInput
                id={`cond-${String(index)}`}
                condition={condition}
                data={data}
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
          options={CONDITION_KINDS.filter(
            (kind) =>
              !usedConditions.has(kind) || kind === "text_contains" || kind === "title_contains",
          ).map((kind) => ({ value: kind, label: t(`rules.condition.kind.${kind}`) }))}
          onAdd={(kind) => {
            setDraft({
              ...draft,
              conditions: [...draft.conditions, newCondition(kind as ConditionKind)],
            });
          }}
        />
      </fieldset>

      <fieldset className="space-y-2">
        <legend className="text-sm font-medium text-slate-900">{t("rules.consequences")}</legend>
        {draft.consequences.map((consequence, index) => (
          <div key={`${consequence.kind}-${String(index)}`} className="flex items-end gap-2">
            <div className="flex-1 space-y-1">
              <ConsequenceInput
                id={`cons-${String(index)}`}
                consequence={consequence}
                data={data}
                onChange={(value) => {
                  setConsequence(index, value);
                }}
              />
            </div>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              aria-label={t("rules.remove")}
              onClick={() => {
                setConsequence(index, null);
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
              (kind !== "set_task" || data.task_field != null) &&
              (kind === "set_custom_field" || !usedTargets.has(kind)),
          ).map((kind) => ({ value: kind, label: t(`rules.consequence.kind.${kind}`) }))}
          onAdd={(kind) => {
            setDraft({
              ...draft,
              consequences: [...draft.consequences, newConsequence(kind as ConsequenceKind)],
            });
          }}
        />
      </fieldset>

      <div className="space-y-1">
        <Label htmlFor="rule-class">{t("rules.privacyClass")}</Label>
        <select
          id="rule-class"
          className={SELECT_CLASS}
          value={draft.privacyClass}
          onChange={(event) => {
            setDraft({ ...draft, privacyClass: Number(event.target.value) as PrivacyClass });
          }}
        >
          {([1, 2, 3] as const).map((value) => (
            <option key={value} value={value}>
              {t("privacy.badge", { value, level: t(LEVEL[value]) })}
            </option>
          ))}
        </select>
        <p className="text-xs text-slate-600">{t("rules.privacyHint")}</p>
        {sourceClass && draft.privacyClass > sourceClass && (
          <p className="text-xs text-amber-900">
            {t("rules.lowerWarning")} <PrivacyBadge value={sourceClass} />
          </p>
        )}
      </div>

      {problems && problems.length > 0 && (
        <ul role="alert" className="list-disc rounded-md bg-red-50 p-3 pl-6 text-sm text-red-800">
          {problems.map((problem) => (
            <li key={problem}>{problemText(t, problem)}</li>
          ))}
        </ul>
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={busy || !ready}>
          {submitLabel}
        </Button>
        <Button type="button" variant="outline" disabled={busy} onClick={onCancel}>
          {t("rules.cancel")}
        </Button>
      </div>
    </form>
  );
}

/** A stale-reference reason such as "unknown_tag:7" in words. */
export function problemText(t: TFunction, problem: string): string {
  const [code = "", id = ""] = problem.split(":");
  return t(`rules.problem.${code}`, { id, defaultValue: t("rules.problem.other", { code }) });
}

export function AddSelect({
  label,
  options,
  onAdd,
}: {
  label: string;
  options: { value: string; label: string }[];
  onAdd: (value: string) => void;
}) {
  if (options.length === 0) return null;
  return (
    <select
      aria-label={label}
      className={`${SELECT_CLASS} max-w-xs`}
      value=""
      onChange={(event) => {
        if (event.target.value) onAdd(event.target.value);
      }}
    >
      <option value="">{label}</option>
      {options.map((option) => (
        <option key={option.value} value={option.value}>
          {option.label}
        </option>
      ))}
    </select>
  );
}

export function IdSelect({
  id,
  value,
  options,
  onChange,
}: {
  id: string;
  value: number;
  options: Named[];
  onChange: (value: number) => void;
}) {
  const { t } = useTranslation();
  return (
    <select
      id={id}
      className={SELECT_CLASS}
      value={value || ""}
      onChange={(event) => {
        onChange(Number(event.target.value) || 0);
      }}
    >
      <option value="">{t("metadata.choose")}</option>
      {options.map((option) => (
        <option key={option.id} value={option.id}>
          {option.name}
        </option>
      ))}
    </select>
  );
}

function ConditionInput({
  id,
  condition,
  data,
  onChange,
}: {
  id: string;
  condition: Condition;
  data: PaperlessMetadataView;
  onChange: (value: Condition) => void;
}) {
  const { t } = useTranslation();
  switch (condition.kind) {
    case "correspondent":
      return (
        <IdSelect
          id={id}
          value={condition.id}
          options={data.correspondents}
          onChange={(value) => {
            onChange({ kind: "correspondent", id: value });
          }}
        />
      );
    case "document_type":
      return (
        <IdSelect
          id={id}
          value={condition.id}
          options={data.document_types}
          onChange={(value) => {
            onChange({ kind: "document_type", id: value });
          }}
        />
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

export function ConsequenceInput({
  id,
  consequence,
  data,
  onChange,
}: {
  id: string;
  consequence: Consequence;
  data: PaperlessMetadataView;
  onChange: (value: Consequence) => void;
}) {
  const { t } = useTranslation();
  const label = <Label htmlFor={id}>{t(`rules.consequence.kind.${consequence.kind}`)}</Label>;
  switch (consequence.kind) {
    case "set_correspondent":
    case "set_document_type": {
      const kind = consequence.kind;
      return (
        <>
          {label}
          <IdSelect
            id={id}
            value={consequence.id}
            options={kind === "set_correspondent" ? data.correspondents : data.document_types}
            onChange={(value) => {
              onChange({ kind, id: value });
            }}
          />
        </>
      );
    }
    case "add_tags":
      return (
        <TagPicker
          tags={data.tags}
          selected={consequence.ids}
          error={undefined}
          onChange={(ids) => {
            onChange({ kind: "add_tags", ids });
          }}
        />
      );
    case "set_task":
      return (
        <label className="flex items-center gap-2 text-sm text-slate-900">
          <input
            id={id}
            type="checkbox"
            className="h-4 w-4"
            checked={consequence.value}
            onChange={(event) => {
              onChange({ kind: "set_task", value: event.target.checked });
            }}
          />
          {t("rules.consequence.kind.set_task")}
        </label>
      );
    case "set_custom_field": {
      const fields = data.custom_fields.filter((f) => f.id !== data.task_field);
      const definition = fields.find((f) => f.id === consequence.field);
      return (
        <div className="space-y-2">
          {label}
          <IdSelect
            id={id}
            value={consequence.field}
            options={fields}
            onChange={(field) => {
              onChange({ kind: "set_custom_field", field, value: null });
            }}
          />
          {definition && (
            <CustomFieldInput
              field={definition}
              fieldId={definition.id}
              value={consequence.value}
              error={undefined}
              onChange={(value) => {
                onChange({
                  kind: "set_custom_field",
                  field: definition.id,
                  value: value as Consequence extends { value: infer V } ? V : never,
                });
              }}
            />
          )}
        </div>
      );
    }
  }
}
