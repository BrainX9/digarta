import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { saveDefaultTag, useDefaultTag, type DefaultTag } from "@/api/automations";
import { useAdminInstances } from "@/api/paperless";
import { SELECT_CLASS } from "@/components/MetadataEditor";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/** Default tag per Paperless-ngx instance (0.7.0, ADR-0020). */
export function AdminDefaultTag() {
  const { t } = useTranslation();
  const instances = useAdminInstances(true).data ?? [];
  const [chosen, setChosen] = useState("");
  const instanceId = chosen || instances[0]?.id || "";
  const current = useDefaultTag(instanceId);
  if (instances.length === 0) return null;
  return (
    <Card aria-labelledby="admin-default-tag">
      <h2 id="admin-default-tag" className="text-lg font-semibold text-slate-900">
        {t("defaultTag.title")}
      </h2>
      <p className="mt-2 text-sm text-slate-700">{t("defaultTag.intro")}</p>
      {instances.length > 1 && (
        <div className="mt-3 max-w-sm space-y-1">
          <Label htmlFor="default-tag-instance">{t("metadata.instance")}</Label>
          <select
            id="default-tag-instance"
            className={SELECT_CLASS}
            value={instanceId}
            onChange={(event) => {
              setChosen(event.target.value);
            }}
          >
            {instances.map((instance) => (
              <option key={instance.id} value={instance.id}>
                {instance.name}
              </option>
            ))}
          </select>
        </div>
      )}
      {current.data && (
        <DefaultTagForm key={instanceId} instanceId={instanceId} initial={current.data} />
      )}
    </Card>
  );
}

function DefaultTagForm({ instanceId, initial }: { instanceId: string; initial: DefaultTag }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [enabled, setEnabled] = useState(initial.enabled);
  const [name, setName] = useState(initial.name);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  async function onSave() {
    setBusy(true);
    const result = await saveDefaultTag(instanceId, { enabled, name });
    setBusy(false);
    if ("error" in result) {
      setMessage({
        ok: false,
        text: t(`defaultTag.errors.${result.error}`, {
          defaultValue: t("defaultTag.errors.error"),
        }),
      });
      return;
    }
    setMessage({ ok: true, text: t("defaultTag.saved") });
    await queryClient.invalidateQueries({ queryKey: ["admin", "default-tag", instanceId] });
  }

  return (
    <form
      className="mt-3 space-y-3"
      onSubmit={(event) => {
        event.preventDefault();
        void onSave();
      }}
    >
      <label className="flex items-center gap-2 text-sm text-slate-900">
        <input
          type="checkbox"
          className="h-4 w-4"
          checked={enabled}
          onChange={(event) => {
            setEnabled(event.target.checked);
          }}
        />
        {t("defaultTag.enabled")}
      </label>
      <div className="max-w-sm space-y-1">
        <Label htmlFor="default-tag-name">{t("defaultTag.name")}</Label>
        <Input
          id="default-tag-name"
          maxLength={128}
          value={name}
          onChange={(event) => {
            setName(event.target.value);
          }}
        />
        <p className="text-xs text-slate-600">{t("defaultTag.hint")}</p>
      </div>
      <Button type="submit" size="sm" disabled={busy || (enabled && !name.trim())}>
        {t("defaultTag.save")}
      </Button>
      {message && (
        <p
          role={message.ok ? "status" : "alert"}
          className={`text-sm ${message.ok ? "text-green-800" : "text-red-800"}`}
        >
          {message.text}
        </p>
      )}
    </form>
  );
}
