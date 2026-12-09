import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import {
  automationsQueryKey,
  changeAutomation,
  createAutomation,
  deleteAutomation,
  orderAutomations,
  testAutomations,
  useAutomations,
  type Automation,
  type AutomationBody,
  type AutomationTest,
} from "@/api/automations";
import { usePaperless } from "@/api/paperless";
import { useApiKeys, useCurrentUser, useDocuments } from "@/api/queries";
import { useAIModels, useOcrModels } from "@/api/revisions";
import { AutomationEditor } from "@/components/AutomationEditor";
import { SELECT_CLASS } from "@/components/MetadataEditor";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";

type Problem = { code: string; problems: string[] } | null;

/** The user's automation rules in their order (0.7.0, ADR-0019). */
export function AutomationsTab() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const rules = useAutomations();
  const user = useCurrentUser().data;
  const [creating, setCreating] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem>(null);
  const list = rules.data ?? [];

  async function refresh() {
    await queryClient.invalidateQueries({ queryKey: automationsQueryKey });
  }

  async function onCreate(body: AutomationBody) {
    setBusy(true);
    setProblem(null);
    const result = await createAutomation(body);
    setBusy(false);
    if (result.kind === "error") {
      setProblem({ code: result.code, problems: result.problems });
      return;
    }
    setCreating(false);
    await refresh();
  }

  async function move(index: number, delta: number) {
    const ids = list.map((rule) => rule.id);
    const [moved] = ids.splice(index, 1);
    if (moved === undefined) return;
    ids.splice(index + delta, 0, moved);
    setBusy(true);
    if (!(await orderAutomations(ids))) setProblem({ code: "error", problems: [] });
    setBusy(false);
    await refresh();
  }

  return (
    <div className="space-y-4">
      <p className="text-sm text-slate-700">{t("automations.intro")}</p>
      {user && !user.automation_allowed && (
        <p className="rounded-md bg-amber-50 p-3 text-sm text-amber-950">
          {t("automations.notAllowed")}
        </p>
      )}
      {rules.isError && (
        <p role="alert" className="text-sm text-red-800">
          {t("rules.loadError")}
        </p>
      )}
      {rules.data && list.length === 0 && !creating && (
        <p className="text-sm text-slate-700">{t("automations.empty")}</p>
      )}
      <ol className="space-y-3">
        {list.map((rule, index) => (
          <AutomationCard
            key={rule.id}
            rule={rule}
            first={index === 0}
            last={index === list.length - 1}
            busy={busy}
            onMove={(delta) => void move(index, delta)}
            onChanged={refresh}
          />
        ))}
      </ol>
      {creating ? (
        <div className="rounded-md border border-slate-200 p-3">
          <AutomationEditor
            busy={busy}
            problems={problem?.problems}
            onSubmit={(body) => void onCreate(body)}
            onCancel={() => {
              setCreating(false);
              setProblem(null);
            }}
          />
          {problem && <ProblemText problem={problem} />}
        </div>
      ) : (
        <Button
          type="button"
          onClick={() => {
            setCreating(true);
          }}
        >
          {t("automations.new")}
        </Button>
      )}
      <DryRun />
    </div>
  );
}

function ProblemText({ problem }: { problem: NonNullable<Problem> }) {
  const { t } = useTranslation();
  return (
    <p role="alert" className="mt-2 text-sm text-red-800">
      {t(`automations.errors.${problem.code}`, { defaultValue: t("rules.errors.error") })}
      {problem.code === "not_allowed" &&
        ` ${problem.problems.map((p) => t(`automations.sensitive.${p}`, { defaultValue: p })).join(", ")}`}
    </p>
  );
}

function AutomationCard({
  rule,
  first,
  last,
  busy,
  onMove,
  onChanged,
}: {
  rule: Automation;
  first: boolean;
  last: boolean;
  busy: boolean;
  onMove: (delta: number) => void;
  onChanged: () => Promise<void>;
}) {
  const { t, i18n } = useTranslation();
  const [editing, setEditing] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [working, setWorking] = useState(false);
  const [problem, setProblem] = useState<Problem>(null);
  const date = new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium", timeStyle: "short" });

  async function change(body: Parameters<typeof changeAutomation>[1]) {
    setWorking(true);
    setProblem(null);
    const result = await changeAutomation(rule.id, body);
    setWorking(false);
    if (result.kind === "error") {
      setProblem({ code: result.code, problems: result.problems });
      return false;
    }
    await onChanged();
    return true;
  }

  async function onDelete() {
    setWorking(true);
    const ok = await deleteAutomation(rule.id);
    setWorking(false);
    if (!ok) setProblem({ code: "error", problems: [] });
    await onChanged();
  }

  const disabled = busy || working;
  return (
    <li className="rounded-md border border-slate-200 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-semibold text-slate-900">
          {rule.position}. {rule.name}
        </span>
        <span
          className={`rounded border px-1.5 py-0.5 text-xs font-medium ${
            !rule.valid
              ? "border-red-700 bg-red-50 text-red-900"
              : rule.enabled
                ? "border-green-700 bg-green-50 text-green-900"
                : "border-slate-400 bg-slate-50 text-slate-800"
          }`}
        >
          {t(
            !rule.valid
              ? "automations.invalid"
              : rule.enabled
                ? "rules.status.active"
                : "rules.status.inactive",
          )}
        </span>
        {rule.last_run_at && (
          <span className="text-xs text-slate-600">
            {t("automations.lastRun", { date: date.format(new Date(rule.last_run_at)) })}
          </span>
        )}
      </div>
      {editing ? (
        <div className="mt-3">
          <AutomationEditor
            initial={rule}
            busy={disabled}
            problems={problem?.problems}
            onSubmit={(body) =>
              void change({ version: rule.version, ...body }).then((ok) => {
                if (ok) setEditing(false);
              })
            }
            onCancel={() => {
              setEditing(false);
              setProblem(null);
            }}
          />
        </div>
      ) : (
        <>
          <AutomationText rule={rule} />
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={disabled || first}
              aria-label={t("automations.up", { name: rule.name })}
              onClick={() => {
                onMove(-1);
              }}
            >
              ↑
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={disabled || last}
              aria-label={t("automations.down", { name: rule.name })}
              onClick={() => {
                onMove(1);
              }}
            >
              ↓
            </Button>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={disabled}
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
              disabled={disabled}
              onClick={() => void change({ version: rule.version, enabled: !rule.enabled })}
            >
              {t(rule.enabled ? "rules.disable" : "rules.enable")}
            </Button>
            {confirmDelete ? (
              <span
                role="alertdialog"
                aria-label={t("automations.confirmDelete")}
                className="flex items-center gap-2 text-sm"
              >
                {t("automations.confirmDelete")}
                <Button type="button" size="sm" disabled={disabled} onClick={() => void onDelete()}>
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
                disabled={disabled}
                onClick={() => {
                  setConfirmDelete(true);
                }}
              >
                {t("rules.delete")}
              </Button>
            )}
          </div>
        </>
      )}
      {problem && <ProblemText problem={problem} />}
    </li>
  );
}

/** An automation in words: conditions, then the actions. */
function AutomationText({ rule }: { rule: Automation }) {
  const { t } = useTranslation();
  const keys = useApiKeys().data ?? [];
  const instances = usePaperless().data?.instances ?? [];
  const models = useAIModels().data ?? [];
  const ocrModels = useOcrModels().data ?? [];
  const when = rule.conditions
    .map((c) => {
      switch (c.kind) {
        case "source":
          return t("automations.text.source", { value: t(`automations.source.${c.value}`) });
        case "api_key":
          return t("automations.text.api_key", {
            name: keys.find((k) => k.id === c.id)?.name ?? t("automations.unknownKey"),
          });
        case "file_kind":
          return t("automations.text.file_kind", {
            value: c.value === "pdf" ? "PDF" : t("automations.fileKind.eml"),
          });
        case "sender":
          return t("rules.condition.text.sender", { text: c.value });
        case "missing_text":
          return t("automations.text.missing_text");
        default:
          return t(`rules.condition.text.${c.kind}`, { text: c.text });
      }
    })
    .join(t("rules.and"));
  const a = rule.actions;
  const then: string[] = [];
  if (a) {
    if (a.privacy_class != null) then.push(t("automations.text.class", { value: a.privacy_class }));
    if (a.instance_id) {
      then.push(
        t("automations.text.instance", {
          name: instances.find((i) => i.id === a.instance_id)?.name ?? a.instance_id,
        }),
      );
    }
    if (a.consequences.length > 0)
      then.push(t("automations.text.metadata", { count: a.consequences.length }));
    if (a.ocr) {
      then.push(
        t("automations.text.ocr", {
          name: ocrModels.find((m) => m.id === a.ocr?.model_id)?.display_name ?? "?",
        }),
      );
    }
    if (a.suggest.mode === "rules") then.push(t("automations.text.rules"));
    if (a.suggest.mode === "ai") {
      then.push(
        t("automations.text.ai", {
          name: models.find((m) => m.id === a.suggest.model_id)?.display_name ?? "?",
        }),
      );
    }
    if (a.auto_approve.enabled) then.push(t("automations.text.approve"));
    if (a.auto_export) then.push(t("automations.text.export"));
  }
  return (
    <div className="mt-2 text-sm text-slate-900">
      <p>
        <span className="font-medium">{t("rules.if")}</span> {when}
      </p>
      <p>
        <span className="font-medium">{t("rules.then")}</span> {then.join("; ")}
      </p>
    </div>
  );
}

/** "Test": what the automations would do for one of the user's documents; nothing happens. */
function DryRun() {
  const { t } = useTranslation();
  const documents = useDocuments();
  const rules = useAutomations().data ?? [];
  const [documentId, setDocumentId] = useState("");
  const [result, setResult] = useState<AutomationTest | { error: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const items = documents.data?.pages.flatMap((page) => page.items) ?? [];
  const nameOf = (id: string) => rules.find((r) => r.id === id)?.name ?? id;

  async function onTest() {
    setBusy(true);
    setResult(await testAutomations(documentId));
    setBusy(false);
  }

  return (
    <section aria-labelledby="automation-test" className="rounded-md border border-slate-200 p-3">
      <h3 id="automation-test" className="text-sm font-semibold text-slate-900">
        {t("automations.test.title")}
      </h3>
      <p className="mt-1 text-xs text-slate-600">{t("automations.test.intro")}</p>
      <div className="mt-2 flex flex-wrap items-end gap-2">
        <div className="space-y-1">
          <Label htmlFor="automation-test-document">{t("automations.test.document")}</Label>
          <select
            id="automation-test-document"
            className={`${SELECT_CLASS} max-w-sm`}
            value={documentId}
            onChange={(event) => {
              setDocumentId(event.target.value);
              setResult(null);
            }}
          >
            <option value="">{t("metadata.choose")}</option>
            {items.map((item) => (
              <option key={item.id} value={item.id}>
                {item.filename ?? item.id}
              </option>
            ))}
          </select>
        </div>
        <Button
          type="button"
          variant="outline"
          disabled={busy || !documentId}
          onClick={() => void onTest()}
        >
          {t("automations.test.run")}
        </Button>
      </div>
      {result && "error" in result && (
        <p role="alert" className="mt-2 text-sm text-red-800">
          {t("rules.errors.error")}
        </p>
      )}
      {result && !("error" in result) && (
        <ul role="status" className="mt-2 list-disc space-y-1 pl-5 text-sm text-slate-900">
          <li>
            {result.matched.length > 0
              ? t("automations.test.matched", { names: result.matched.map(nameOf).join(", ") })
              : t("automations.test.none")}
          </li>
          {result.pending.length > 0 && (
            <li>
              {t("automations.test.pending", { names: result.pending.map(nameOf).join(", ") })}
            </li>
          )}
          <li>
            {t("automations.test.class", { value: result.privacy_class, base: result.base_class })}
          </li>
          <li>
            {t(`automations.test.suggest.${result.suggest as "none" | "rules" | "ai"}`, {
              model: result.model ?? "?",
            })}
            {result.model_problem && (
              <span className="text-amber-900">
                {" "}
                {t("automations.test.modelBlocked", {
                  reason: t(`automations.test.reason.${result.model_problem}`, {
                    defaultValue: result.model_problem,
                  }),
                })}
              </span>
            )}
          </li>
          <li>
            {t(result.auto_approve ? "automations.test.approveYes" : "automations.test.approveNo")}
          </li>
          <li>
            {t(result.auto_export ? "automations.test.exportYes" : "automations.test.exportNo")}
          </li>
          {result.blocked.map((item) => (
            <li key={`${item.rule ?? ""}-${item.action ?? ""}`} className="text-amber-900">
              {t("automations.test.blocked", {
                name: nameOf(item.rule ?? ""),
                action: t(`automations.sensitive.${item.action ?? ""}`, {
                  defaultValue: item.action ?? "",
                }),
              })}
            </li>
          ))}
          {Object.entries(result.problems).map(([rule, problems]) => (
            <li key={rule} className="text-red-800">
              {t("automations.test.problems", {
                name: nameOf(rule),
                problems: problems.join(", "),
              })}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
