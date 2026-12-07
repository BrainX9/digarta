import { useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { useTranslation } from "react-i18next";

import type { FieldErrorInfo } from "@/api/client";
import { createCorrespondent, usePaperlessMetadata } from "@/api/revisions";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";

/** A correspondent the AI proposed by name (0.6.0, ADR-0016). Nothing exists in
 * Paperless-ngx until the user clicks "create and apply"; similar existing ones come first. */
export function NewCorrespondent({
  documentId,
  baseRevision,
  instanceId,
  instanceName,
  proposal,
  onApplied,
}: {
  documentId: string;
  baseRevision: number;
  instanceId: string;
  instanceName: string | undefined;
  proposal: FieldErrorInfo;
  onApplied?: (revision: number) => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const id = useId();
  const metadata = usePaperlessMetadata(instanceId);
  const [name, setName] = useState(proposal.name ?? "");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [dismissed, setDismissed] = useState(false);
  if (dismissed) return null;

  const candidates = (proposal.candidates ?? [])
    .map((cid) => metadata.data?.correspondents.find((c) => c.id === cid))
    .filter((c): c is { id: number; name: string } => c !== undefined);

  async function apply(value: string) {
    setBusy(true);
    setMessage(null);
    const result = await createCorrespondent(documentId, baseRevision, value.trim());
    setBusy(false);
    if (result.kind === "ok") {
      setMessage({
        ok: true,
        text: t(result.created ? "correspondent.created" : "correspondent.used", {
          name: result.name,
        }),
      });
      await queryClient.invalidateQueries({ queryKey: ["paperless", "metadata", instanceId] });
      await queryClient.invalidateQueries({ queryKey: ["documents"] });
      onApplied?.(result.revision);
    } else {
      setMessage({
        ok: false,
        text: t(`correspondent.errors.${result.code}`, {
          name: value.trim(),
          defaultValue: t("correspondent.errors.error"),
        }),
      });
      if (result.code === "created_not_applied") {
        await queryClient.invalidateQueries({ queryKey: ["paperless", "metadata", instanceId] });
      }
    }
  }

  return (
    <section
      aria-labelledby={`${id}-title`}
      className="mt-2 space-y-2 rounded-md border border-violet-300 bg-white p-3 text-sm text-slate-900"
    >
      <p id={`${id}-title`} className="font-medium">
        {t("correspondent.title")}
      </p>
      <p className="text-slate-700">
        {t("correspondent.explain", { instance: instanceName ?? "Paperless-ngx" })}
      </p>
      {candidates.length > 0 && (
        <div className="space-y-1">
          <p>{t("correspondent.similar")}</p>
          <div className="flex flex-wrap gap-2">
            {candidates.map((c) => (
              <Button
                key={c.id}
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => void apply(c.name)}
              >
                {t("correspondent.useExisting", { name: c.name })}
              </Button>
            ))}
          </div>
        </div>
      )}
      <div className="space-y-1">
        <Label htmlFor={`${id}-name`}>{t("correspondent.name")}</Label>
        <input
          id={`${id}-name`}
          className="flex h-9 w-full rounded-md border border-slate-300 bg-white px-2 text-sm"
          value={name}
          maxLength={128}
          onChange={(event) => {
            setName(event.target.value);
          }}
        />
      </div>
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          size="sm"
          disabled={busy || !name.trim()}
          onClick={() => void apply(name)}
        >
          {busy ? t("correspondent.working") : t("correspondent.create")}
        </Button>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          disabled={busy}
          onClick={() => {
            setDismissed(true);
          }}
        >
          {t("correspondent.reject")}
        </Button>
      </div>
      <p className="text-xs text-slate-600">{t("correspondent.exportHint")}</p>
      {message && (
        <p
          role={message.ok ? "status" : "alert"}
          className={message.ok ? "text-green-800" : "text-red-800"}
        >
          {message.text}
        </p>
      )}
    </section>
  );
}
