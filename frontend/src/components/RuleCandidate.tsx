import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import type { DocumentInfo, RevisionInfo } from "@/api/client";
import { createRule, learnedRulesQueryKey, ruleCandidate } from "@/api/rules";
import type { PrivacyClass } from "@/components/Privacy";
import { RuleEditor, RuleText, type RuleDraft } from "@/components/RuleEditor";
import { Button } from "@/components/ui/button";

/** "Remember as rule?" after the user's own correction (0.7.0, ADR-0018). The proposal comes
 * from the server; it is stored only if the user reviews and confirms it. */
export function RuleCandidatePrompt({
  document,
  revision,
}: {
  document: DocumentInfo;
  revision: RevisionInfo;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [state, setState] = useState<"ask" | "edit" | "dismissed" | "saved">("ask");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<{ code: string; problems: string[] } | null>(null);
  const correction = revision.source === "manual" || revision.source === "chat";
  const candidate = useQuery({
    queryKey: ["documents", document.id, "rule-candidate", revision.number],
    enabled: correction,
    queryFn: () => ruleCandidate(document.id),
    staleTime: Infinity,
  });
  const data = candidate.data;
  if (!correction || !data || state === "dismissed") return null;

  if (state === "saved") {
    return (
      <p role="status" className="rounded-md bg-green-50 p-3 text-sm text-green-900">
        {t("rules.candidate.saved")}{" "}
        <Link to="/rules" className="underline">
          {t("rules.candidate.open")}
        </Link>
      </p>
    );
  }

  async function onSave(draft: RuleDraft) {
    if (!data) return;
    setBusy(true);
    setProblem(null);
    const result = await createRule({
      instance_id: data.instance_id,
      document_id: data.document_id,
      privacy_class: draft.privacyClass,
      conditions: draft.conditions,
      consequences: draft.consequences,
    });
    setBusy(false);
    if (result.kind === "ok") {
      setState("saved");
      await queryClient.invalidateQueries({ queryKey: learnedRulesQueryKey });
      return;
    }
    setProblem({ code: result.code, problems: result.problems });
  }

  return (
    <div className="rounded-md border border-blue-200 bg-blue-50 p-3 text-sm text-blue-950">
      <p className="font-medium">{t("rules.candidate.title")}</p>
      {state === "ask" ? (
        <>
          <p className="mt-1">{t("rules.candidate.intro")}</p>
          <div className="mt-2 rounded border border-blue-100 bg-white p-2">
            {data.conditions.length > 0 ? (
              <RuleText
                instanceId={data.instance_id}
                conditions={data.conditions}
                consequences={data.consequences}
              />
            ) : (
              <p>{t("rules.candidate.noCondition")}</p>
            )}
          </div>
          <div className="mt-2 flex flex-wrap gap-2">
            <Button
              type="button"
              size="sm"
              onClick={() => {
                setState("edit");
              }}
            >
              {t("rules.candidate.review")}
            </Button>
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => {
                setState("dismissed");
              }}
            >
              {t("rules.candidate.dismiss")}
            </Button>
          </div>
        </>
      ) : (
        <div className="mt-2 rounded border border-blue-100 bg-white p-3">
          <RuleEditor
            instanceId={data.instance_id}
            initial={{
              conditions: data.conditions,
              consequences: data.consequences,
              privacyClass: data.privacy_class as PrivacyClass,
            }}
            sourceClass={data.privacy_class as PrivacyClass}
            busy={busy}
            submitLabel={t("rules.candidate.save")}
            problems={problem?.problems}
            onSubmit={(draft) => void onSave(draft)}
            onCancel={() => {
              setState("ask");
            }}
          />
          {problem && (
            <p role="alert" className="mt-2 text-sm text-red-800">
              {t(`rules.errors.${problem.code}`, { defaultValue: t("rules.errors.error") })}
              {problem.code === "rule_exists" && (
                <>
                  {" "}
                  <Link to="/rules" className="underline">
                    {t("rules.candidate.open")}
                  </Link>
                </>
              )}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
