import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import {
  createInvoiceField,
  CREATABLE_ROLES,
  FIELD_ROLES,
  FIELD_TYPES,
  invoiceSettingsQueryKey,
  saveInvoiceSettings,
  useInvoiceSettings,
  type FieldRole,
  type InvoiceFields,
  type InvoiceSettingsInfo,
  type SettingsResult,
} from "@/api/invoices";
import { useAdminInstances } from "@/api/paperless";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Label } from "@/components/ui/label";

const SELECT_CLASS =
  "flex h-9 w-full rounded-md border border-slate-300 bg-white px-2 text-sm text-slate-900";

/** Admins choose the invoice document types and fields per instance (FR-57, ADR-0013). */
export function AdminInvoices() {
  const { t } = useTranslation();
  const instances = useAdminInstances(true);
  const [chosen, setChosen] = useState("");
  const list = instances.data ?? [];
  const instanceId = chosen || list[0]?.id || "";
  const settings = useInvoiceSettings(instanceId, instanceId !== "");
  return (
    <Card aria-labelledby="admin-invoices">
      <h2 id="admin-invoices" className="text-lg font-semibold text-slate-900">
        {t("invoices.settings.title")}
      </h2>
      <p className="mt-2 text-sm text-slate-700">{t("invoices.settings.intro")}</p>
      {instances.data && list.length === 0 && (
        <p className="mt-3 text-sm text-slate-700">{t("invoices.settings.noInstances")}</p>
      )}
      {list.length > 1 && (
        <div className="mt-3 max-w-sm space-y-1">
          <Label htmlFor="invoice-instance">{t("invoices.filter.instance")}</Label>
          <select
            id="invoice-instance"
            className={SELECT_CLASS}
            value={instanceId}
            onChange={(event) => {
              setChosen(event.target.value);
            }}
          >
            {list.map((instance) => (
              <option key={instance.id} value={instance.id}>
                {instance.name}
              </option>
            ))}
          </select>
        </div>
      )}
      {settings.isError && (
        <p role="alert" className="mt-3 text-sm text-red-800">
          {t("invoices.settings.loadError")}
        </p>
      )}
      {settings.data && (
        // Keyed by instance only: a save updates the form itself, so its message stays visible.
        <SettingsForm key={instanceId} data={settings.data} />
      )}
    </Card>
  );
}

function SettingsForm({ data }: { data: InvoiceSettingsInfo }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [types, setTypes] = useState<number[]>(data.document_type_ids);
  const [onlyOpen, setOnlyOpen] = useState(data.only_open);
  const [fields, setFields] = useState<InvoiceFields>(data.fields);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  if (!data.connected) {
    return <p className="mt-2 text-amber-900">{t("invoices.settings.notConnected")}</p>;
  }

  function done(result: SettingsResult, okText: string) {
    setBusy(false);
    if (result.kind === "ok") {
      setMessage({ ok: true, text: okText });
      queryClient.setQueryData(invoiceSettingsQueryKey(data.instance_id), result.settings);
      setFields(result.settings.fields);
    } else {
      setMessage({
        ok: false,
        text: t(`invoices.settings.errors.${result.code}`, {
          defaultValue: t("invoices.settings.errors.error"),
        }),
      });
    }
  }

  async function onSave() {
    setBusy(true);
    setMessage(null);
    done(
      await saveInvoiceSettings(data.instance_id, {
        document_type_ids: types,
        only_open: onlyOpen,
        fields,
      }),
      t("invoices.settings.saved"),
    );
  }

  async function onCreate(role: FieldRole) {
    setBusy(true);
    setMessage(null);
    done(await createInvoiceField(data.instance_id, role), t("invoices.settings.created"));
  }

  return (
    <div className="mt-3 space-y-3 rounded-md border border-slate-200 p-3">
      <fieldset>
        <legend className="font-medium text-slate-900">{t("invoices.settings.types")}</legend>
        {data.document_types.length === 0 && (
          <p className="text-slate-600">{t("invoices.settings.noTypes")}</p>
        )}
        <div className="mt-1 flex flex-wrap gap-2">
          {data.document_types.map((type) => (
            <label key={type.id} className="flex items-center gap-1 rounded border px-2 py-1">
              <input
                type="checkbox"
                checked={types.includes(type.id)}
                onChange={(event) => {
                  setTypes(
                    event.target.checked
                      ? [...types, type.id]
                      : types.filter((id) => id !== type.id),
                  );
                }}
              />
              {type.name}
            </label>
          ))}
        </div>
      </fieldset>
      <label className="flex items-center gap-2">
        <input
          type="checkbox"
          checked={onlyOpen}
          onChange={(event) => {
            setOnlyOpen(event.target.checked);
          }}
        />
        {t("invoices.settings.onlyOpen")}
      </label>
      <div className="grid gap-2 sm:grid-cols-2">
        {FIELD_ROLES.map((role) => {
          const id = `invoice-${data.instance_id}-${role}`;
          const options = data.custom_fields.filter((f) => f.data_type === FIELD_TYPES[role]);
          const problem = data.field_problems?.[role];
          return (
            <div key={role} className={`space-y-1 ${role === "invoice" ? "sm:col-span-2" : ""}`}>
              <Label htmlFor={id}>{t(`invoices.fields.${role}`)}</Label>
              {role === "invoice" && (
                <p id={`${id}-hint`} className="text-xs text-slate-600">
                  {t("invoices.settings.invoiceFieldHint")}
                </p>
              )}
              <div className="flex gap-2">
                <select
                  id={id}
                  aria-describedby={role === "invoice" ? `${id}-hint` : undefined}
                  className={SELECT_CLASS}
                  value={fields[role] ?? ""}
                  onChange={(event) => {
                    setFields({
                      ...fields,
                      [role]: event.target.value ? Number(event.target.value) : null,
                    });
                  }}
                >
                  <option value="">{t("invoices.settings.none")}</option>
                  {options.map((option) => (
                    <option key={option.id} value={option.id}>
                      {option.name} (#{option.id})
                    </option>
                  ))}
                </select>
                {CREATABLE_ROLES.includes(role) && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onClick={() => void onCreate(role)}
                  >
                    {t("invoices.settings.create")}
                  </Button>
                )}
              </div>
              {problem && (
                <p role="alert" className="text-xs text-amber-900">
                  {t(`invoices.settings.problems.${problem}`, { id: fields[role] })}
                </p>
              )}
            </div>
          );
        })}
      </div>
      <Button type="button" size="sm" disabled={busy} onClick={() => void onSave()}>
        {t("invoices.settings.save")}
      </Button>
      {message && (
        <p
          role={message.ok ? "status" : "alert"}
          className={message.ok ? "text-green-800" : "text-red-800"}
        >
          {message.text}
        </p>
      )}
    </div>
  );
}
