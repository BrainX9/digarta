import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Navigate, NavLink, useParams } from "react-router";

import { usePaperless } from "@/api/paperless";
import { usePaperlessMetadata } from "@/api/revisions";
import {
  changeRule,
  deleteRule,
  learnedRulesQueryKey,
  useLearnedRules,
  type LearnedRule,
} from "@/api/rules";
import { SELECT_CLASS } from "@/components/MetadataEditor";
import { PrivacyBadge, type PrivacyClass } from "@/components/Privacy";
import {
  RuleEditor,
  RuleText,
  problemText,
  ruleWords,
  type RuleDraft,
} from "@/components/RuleEditor";
import { Button } from "@/components/ui/button";
import { AutomationsTab } from "@/pages/AutomationsTab";
import { Card, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

type StatusFilter = "all" | "active" | "inactive" | "stale";

function tabClass({ isActive }: { isActive: boolean }) {
  return `rounded-md px-3 py-1.5 text-sm ${
    isActive ? "bg-blue-900 text-white" : "text-slate-700 hover:bg-slate-100"
  }`;
}

/** "Rules": learned rules (ADR-0018) and automation rules (ADR-0019) of the signed-in user. */
export function RulesPage() {
  const { t } = useTranslation();
  const { tab = "" } = useParams();
  if (tab && tab !== "automations") return <Navigate to="/rules" replace />;
  return (
    <Card>
      <CardTitle>{t("rules.pageTitle")}</CardTitle>
      <nav aria-label={t("rules.tabs.label")} className="mt-3 flex flex-wrap gap-2">
        <NavLink to="/rules" end className={tabClass}>
          {t("rules.tabs.learned")}
        </NavLink>
        <NavLink to="/rules/automations" className={tabClass}>
          {t("rules.tabs.automations")}
        </NavLink>
      </nav>
      <div className="mt-4">{tab === "automations" ? <AutomationsTab /> : <LearnedRules />}</div>
    </Card>
  );
}

function LearnedRules() {
  const { t } = useTranslation();
  const rules = useLearnedRules();
  const overview = usePaperless();
  const [instance, setInstance] = useState("");
  const [status, setStatus] = useState<StatusFilter>("all");
  const [search, setSearch] = useState("");
  const instances = (overview.data?.instances ?? []).filter((i) => i.connection);
  const instanceName = (id: string) => instances.find((i) => i.id === id)?.name ?? id;
  const list = (rules.data ?? []).filter(
    (rule) =>
      (!instance || rule.instance_id === instance) &&
      (status === "all" ||
        (status === "stale" && rule.problems.length > 0) ||
        (status === "active" && rule.enabled && rule.problems.length === 0) ||
        (status === "inactive" && !rule.enabled)),
  );

  return (
    <div>
      <p className="text-sm text-slate-700">{t("rules.intro")}</p>
      {rules.isError && (
        <p role="alert" className="mt-3 text-sm text-red-800">
          {t("rules.loadError")}
        </p>
      )}
      <div className="mt-4 grid gap-3 sm:grid-cols-3">
        <div className="space-y-1">
          <Label htmlFor="rule-search">{t("rules.search")}</Label>
          <Input
            id="rule-search"
            value={search}
            onChange={(event) => {
              setSearch(event.target.value);
            }}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="rule-status">{t("rules.status.label")}</Label>
          <select
            id="rule-status"
            className={SELECT_CLASS}
            value={status}
            onChange={(event) => {
              setStatus(event.target.value as StatusFilter);
            }}
          >
            {(["all", "active", "inactive", "stale"] as const).map((value) => (
              <option key={value} value={value}>
                {t(`rules.status.${value}`)}
              </option>
            ))}
          </select>
        </div>
        {instances.length > 1 && (
          <div className="space-y-1">
            <Label htmlFor="rule-instance">{t("metadata.instance")}</Label>
            <select
              id="rule-instance"
              className={SELECT_CLASS}
              value={instance}
              onChange={(event) => {
                setInstance(event.target.value);
              }}
            >
              <option value="">{t("invoices.filter.all")}</option>
              {instances.map((i) => (
                <option key={i.id} value={i.id}>
                  {i.name}
                </option>
              ))}
            </select>
          </div>
        )}
      </div>
      {rules.data && rules.data.length === 0 && (
        <p className="mt-4 text-sm text-slate-700">{t("rules.empty")}</p>
      )}
      <ul className="mt-4 space-y-3">
        {list.map((rule) => (
          <RuleCard
            key={rule.id}
            rule={rule}
            search={search}
            instanceName={instances.length > 1 ? instanceName(rule.instance_id) : undefined}
          />
        ))}
      </ul>
    </div>
  );
}

function RuleCard({
  rule,
  search,
  instanceName,
}: {
  rule: LearnedRule;
  search: string;
  instanceName: string | undefined;
}) {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const metadata = usePaperlessMetadata(rule.instance_id);
  const [editing, setEditing] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [lowerTo, setLowerTo] = useState<PrivacyClass | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ code: string; problems: string[] } | null>(null);
  const words = ruleWords(t, metadata.data, rule.conditions, rule.consequences).toLowerCase();
  if (search.trim() && !words.includes(search.trim().toLowerCase())) return null;
  const date = new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium" });
  const stale = rule.problems.length > 0;

  async function refresh() {
    await queryClient.invalidateQueries({ queryKey: learnedRulesQueryKey });
  }

  async function change(body: Parameters<typeof changeRule>[1]) {
    setBusy(true);
    setMessage(null);
    const result = await changeRule(rule.id, body);
    setBusy(false);
    if (result.kind === "error") {
      setMessage({ code: result.code, problems: result.problems });
      return false;
    }
    await refresh();
    return true;
  }

  async function onSave(draft: RuleDraft) {
    const ok = await change({
      version: rule.version,
      conditions: draft.conditions,
      consequences: draft.consequences,
      privacy_class: draft.privacyClass,
      confirm_lower: draft.privacyClass > rule.privacy_class,
    });
    if (ok) setEditing(false);
  }

  async function onDelete() {
    setBusy(true);
    const ok = await deleteRule(rule.id);
    setBusy(false);
    if (!ok) setMessage({ code: "error", problems: [] });
    await refresh();
  }

  return (
    <li className="rounded-md border border-slate-200 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <PrivacyBadge value={rule.privacy_class as PrivacyClass} />
        <span
          className={`rounded border px-1.5 py-0.5 text-xs font-medium ${
            stale
              ? "border-red-700 bg-red-50 text-red-900"
              : rule.enabled
                ? "border-green-700 bg-green-50 text-green-900"
                : "border-slate-400 bg-slate-50 text-slate-800"
          }`}
        >
          {t(
            stale
              ? "rules.status.stale"
              : rule.enabled
                ? "rules.status.active"
                : "rules.status.inactive",
          )}
        </span>
        {instanceName && <span className="text-xs text-slate-600">{instanceName}</span>}
        <span className="text-xs text-slate-600">
          {t("rules.applied", { count: rule.applied_count })}
          {rule.last_applied_at &&
            ` · ${t("rules.lastApplied", { date: date.format(new Date(rule.last_applied_at)) })}`}
        </span>
      </div>
      {!editing && (
        <div className="mt-2">
          <RuleText
            instanceId={rule.instance_id}
            conditions={rule.conditions}
            consequences={rule.consequences}
          />
        </div>
      )}
      {stale && (
        <ul className="mt-2 list-disc pl-5 text-sm text-red-800">
          {rule.problems.map((problem) => (
            <li key={problem}>{problemText(t, problem)}</li>
          ))}
        </ul>
      )}
      {editing ? (
        <div className="mt-3">
          <RuleEditor
            instanceId={rule.instance_id}
            initial={{
              conditions: rule.conditions,
              consequences: rule.consequences,
              privacyClass: rule.privacy_class as PrivacyClass,
            }}
            sourceClass={rule.privacy_class as PrivacyClass}
            busy={busy}
            submitLabel={t("rules.save")}
            problems={message?.problems}
            onSubmit={(draft) => void onSave(draft)}
            onCancel={() => {
              setEditing(false);
              setMessage(null);
            }}
          />
        </div>
      ) : (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() => {
              setEditing(true);
            }}
          >
            {t("rules.edit")}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() =>
              void change({ version: rule.version, enabled: !rule.enabled, confirm_lower: false })
            }
          >
            {t(rule.enabled ? "rules.disable" : "rules.enable")}
          </Button>
          <label className="flex items-center gap-1 text-sm text-slate-700">
            <span>{t("rules.privacyClass")}</span>
            <select
              aria-label={t("rules.privacyClass")}
              className={`${SELECT_CLASS} h-8 w-auto`}
              value={rule.privacy_class}
              disabled={busy}
              onChange={(event) => {
                const value = Number(event.target.value) as PrivacyClass;
                if (value > rule.privacy_class) setLowerTo(value);
                else
                  void change({
                    version: rule.version,
                    privacy_class: value,
                    confirm_lower: false,
                  });
              }}
            >
              {([1, 2, 3] as const).map((value) => (
                <option key={value} value={value}>
                  {value}
                </option>
              ))}
            </select>
          </label>
          {confirmDelete ? (
            <span
              role="alertdialog"
              aria-label={t("rules.confirmDelete")}
              className="flex items-center gap-2 text-sm"
            >
              {t("rules.confirmDelete")}
              <Button type="button" size="sm" disabled={busy} onClick={() => void onDelete()}>
                {t("rules.delete")}
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => {
                  setConfirmDelete(false);
                }}
              >
                {t("rules.cancel")}
              </Button>
            </span>
          ) : (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={busy}
              onClick={() => {
                setConfirmDelete(true);
              }}
            >
              {t("rules.delete")}
            </Button>
          )}
        </div>
      )}
      {lowerTo && (
        <div
          role="alertdialog"
          aria-label={t("rules.lowerTitle")}
          className="mt-2 rounded-md bg-amber-50 p-2 text-sm text-amber-950"
        >
          <p>{t("rules.lowerConfirm", { value: lowerTo })}</p>
          <div className="mt-2 flex gap-2">
            <Button
              type="button"
              size="sm"
              disabled={busy}
              onClick={() => {
                const value = lowerTo;
                setLowerTo(null);
                void change({ version: rule.version, privacy_class: value, confirm_lower: true });
              }}
            >
              {t("rules.lowerYes")}
            </Button>
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => {
                setLowerTo(null);
              }}
            >
              {t("rules.cancel")}
            </Button>
          </div>
        </div>
      )}
      {message && (
        <p role="alert" className="mt-2 text-sm text-red-800">
          {t(`rules.errors.${message.code}`, { defaultValue: t("rules.errors.error") })}
        </p>
      )}
    </li>
  );
}
