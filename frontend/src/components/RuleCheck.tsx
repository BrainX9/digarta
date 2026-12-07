import { useState } from "react";
import { useTranslation } from "react-i18next";

import { usePaperlessMetadata } from "@/api/revisions";
import { testRules, type RuleTest } from "@/api/rules";
import { Button } from "@/components/ui/button";

/** "Check rules": which learned rules would apply to this document and what they would set.
 * Nothing is changed and nothing leaves DIGARTA (0.7.0, ADR-0018). */
export function RuleCheck({ documentId, instanceId }: { documentId: string; instanceId: string }) {
  const { t } = useTranslation();
  const [result, setResult] = useState<RuleTest | { error: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const data = usePaperlessMetadata(instanceId).data;
  const name = (list: { id: number; name: string }[] | undefined, id: unknown) =>
    list?.find((item) => item.id === id)?.name ?? `#${String(id)}`;

  async function onCheck() {
    setBusy(true);
    setResult(await testRules(documentId, instanceId));
    setBusy(false);
  }

  return (
    <div className="space-y-2">
      <Button
        type="button"
        variant="ghost"
        size="sm"
        disabled={busy || !instanceId}
        onClick={() => void onCheck()}
      >
        {t("rules.check.button")}
      </Button>
      {result && "error" in result && (
        <p role="alert" className="text-sm text-red-800">
          {t(`rules.errors.${result.error}`, { defaultValue: t("rules.errors.error") })}
        </p>
      )}
      {result && !("error" in result) && (
        <div role="status" className="rounded-md bg-slate-50 p-2 text-sm text-slate-900">
          <p>{t("rules.check.matched", { count: result.matched.length })}</p>
          <ul className="list-disc pl-5">
            {"correspondent" in result.values && (
              <li>
                {t("metadata.correspondent")}:{" "}
                {name(data?.correspondents, result.values.correspondent)}
              </li>
            )}
            {"document_type" in result.values && (
              <li>
                {t("metadata.documentType")}:{" "}
                {name(data?.document_types, result.values.document_type)}
              </li>
            )}
            {result.tags.length > 0 && (
              <li>
                {t("metadata.tagsLabel")}:{" "}
                {result.tags.map((id) => name(data?.tags, id)).join(", ")}
              </li>
            )}
            {Object.keys(result.conflicts).map((field) => (
              <li key={field} className="text-amber-900">
                {t("rules.check.conflict", { field })}
              </li>
            ))}
          </ul>
          {Object.keys(result.stale).length > 0 && (
            <p className="text-amber-900">
              {t("rules.check.stale", { count: Object.keys(result.stale).length })}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
