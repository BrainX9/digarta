import { zodResolver } from "@hookform/resolvers/zod";
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { useTranslation } from "react-i18next";
import { z } from "zod";

import type { ApiKeyInfo, CreatedApiKey } from "@/api/client";
import {
  apiKeysQueryKey,
  createApiKey,
  revokeApiKey,
  useApiKeys,
  type ExpiryDays,
} from "@/api/queries";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const EXPIRY_OPTIONS = ["30", "90", "365", "never"] as const;
type ExpiryOption = (typeof EXPIRY_OPTIONS)[number];

const schema = z.object({
  name: z
    .string()
    .trim()
    .min(1, "apiKeys.nameRequired")
    .max(64, "apiKeys.nameTooLong")
    // eslint-disable-next-line no-control-regex -- control characters are exactly what is rejected
    .regex(/^[^\u0000-\u001f\u007f]*$/, "apiKeys.nameInvalid"),
  expiry: z.enum(EXPIRY_OPTIONS),
  allowDelete: z.boolean(),
});
type CreateForm = z.infer<typeof schema>;

function toDays(option: ExpiryOption): ExpiryDays {
  return option === "never" ? null : (Number(option) as 30 | 90 | 365);
}

export function ApiKeysPage() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const keys = useApiKeys();
  const [created, setCreated] = useState<CreatedApiKey | null>(null);
  const [createError, setCreateError] = useState<"limit" | "error" | null>(null);
  const {
    register,
    handleSubmit,
    reset,
    formState: { errors, isSubmitting },
  } = useForm<CreateForm>({
    resolver: zodResolver(schema),
    defaultValues: { name: "", expiry: "365", allowDelete: false },
  });

  async function onSubmit(values: CreateForm) {
    setCreateError(null);
    const result = await createApiKey(values.name, toDays(values.expiry), values.allowDelete);
    if (result.kind === "ok") {
      setCreated(result.key);
      reset();
      await queryClient.invalidateQueries({ queryKey: apiKeysQueryKey });
    } else {
      setCreateError(result.kind);
    }
  }

  const nameError = errors.name?.message;

  return (
    <div className="space-y-6">
      <Card>
        <CardTitle>{t("apiKeys.title")}</CardTitle>
        <p className="mt-2 text-sm text-slate-700">{t("apiKeys.intro")}</p>
        <form
          className="mt-6 grid gap-4 sm:grid-cols-[1fr_12rem_auto] sm:items-end"
          noValidate
          onSubmit={(event) => void handleSubmit(onSubmit)(event)}
        >
          <div className="space-y-2">
            <Label htmlFor="key-name">{t("apiKeys.name")}</Label>
            <Input
              id="key-name"
              placeholder={t("apiKeys.namePlaceholder")}
              maxLength={64}
              aria-invalid={nameError ? true : undefined}
              aria-describedby={nameError ? "key-name-error" : undefined}
              {...register("name")}
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="key-expiry">{t("apiKeys.expiry")}</Label>
            <select
              id="key-expiry"
              className="flex h-10 w-full rounded-md border border-slate-300 bg-white px-3 text-sm text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700"
              {...register("expiry")}
            >
              {EXPIRY_OPTIONS.map((option) => (
                <option key={option} value={option}>
                  {t(`apiKeys.expiryOptions.${option}`)}
                </option>
              ))}
            </select>
          </div>
          <Button type="submit" disabled={isSubmitting}>
            {t("apiKeys.create")}
          </Button>
          <label className="flex items-center gap-2 text-sm text-slate-800 sm:col-span-3">
            <input type="checkbox" {...register("allowDelete")} />
            {t("apiKeys.allowDelete")}
          </label>
          {nameError && (
            <p id="key-name-error" className="text-sm text-red-700 sm:col-span-3">
              {t(nameError as "apiKeys.nameRequired")}
            </p>
          )}
        </form>
        {createError && (
          <p role="alert" className="mt-4 rounded-md bg-red-50 p-3 text-sm text-red-800">
            {t(createError === "limit" ? "apiKeys.limit" : "apiKeys.createError")}
          </p>
        )}
      </Card>

      {created && (
        <NewKeyNotice
          created={created}
          onDone={() => {
            setCreated(null);
          }}
        />
      )}

      <Card>
        <h2 className="text-lg font-semibold text-slate-900">{t("apiKeys.listTitle")}</h2>
        {keys.isPending && <p className="mt-4 text-sm text-slate-600">{t("status.loading")}</p>}
        {keys.isError && (
          <p role="alert" className="mt-4 text-sm text-red-800">
            {t("apiKeys.loadError")}
          </p>
        )}
        {keys.data?.length === 0 && (
          <p className="mt-4 text-sm text-slate-600">{t("apiKeys.empty")}</p>
        )}
        {keys.data && keys.data.length > 0 && <KeyTable keys={keys.data} />}
      </Card>
    </div>
  );
}

function NewKeyNotice({ created, onDone }: { created: CreatedApiKey; onDone: () => void }) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState<boolean | null>(null);

  async function copy() {
    try {
      await navigator.clipboard.writeText(created.key);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  return (
    <Card className="border-amber-300 bg-amber-50" aria-labelledby="new-key-title">
      <h2 id="new-key-title" className="text-lg font-semibold text-slate-900">
        {t("apiKeys.createdTitle", { name: created.name })}
      </h2>
      <p className="mt-2 text-sm text-slate-800">{t("apiKeys.createdHint")}</p>
      <div className="mt-4 flex flex-col gap-2 sm:flex-row">
        <Input
          readOnly
          value={created.key}
          aria-label={t("apiKeys.keyLabel")}
          className="font-mono"
          onFocus={(event) => {
            event.currentTarget.select();
          }}
        />
        <Button variant="outline" onClick={() => void copy()}>
          {t("apiKeys.copy")}
        </Button>
        <Button onClick={onDone}>{t("apiKeys.done")}</Button>
      </div>
      {copied !== null && (
        <p role="status" className="mt-2 text-sm text-slate-700">
          {t(copied ? "apiKeys.copied" : "apiKeys.copyFailed")}
        </p>
      )}
    </Card>
  );
}

function KeyTable({ keys }: { keys: ApiKeyInfo[] }) {
  const { t, i18n } = useTranslation();
  const date = new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium" });
  const dateTime = new Intl.DateTimeFormat(i18n.language, {
    dateStyle: "medium",
    timeStyle: "short",
  });
  const format = (value: string | null, formatter: Intl.DateTimeFormat, fallback: string) =>
    value ? formatter.format(new Date(value)) : fallback;

  return (
    <div className="mt-4 overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead className="border-b border-slate-200 text-slate-600">
          <tr>
            <th scope="col" className="py-2 pr-4 font-medium">
              {t("apiKeys.columns.name")}
            </th>
            <th scope="col" className="py-2 pr-4 font-medium">
              {t("apiKeys.columns.key")}
            </th>
            <th scope="col" className="py-2 pr-4 font-medium">
              {t("apiKeys.columns.created")}
            </th>
            <th scope="col" className="py-2 pr-4 font-medium">
              {t("apiKeys.columns.expires")}
            </th>
            <th scope="col" className="py-2 pr-4 font-medium">
              {t("apiKeys.columns.lastUsed")}
            </th>
            <th scope="col" className="py-2 pr-4 font-medium">
              {t("apiKeys.columns.status")}
            </th>
            <th scope="col" className="py-2 font-medium">
              <span className="sr-only">{t("apiKeys.columns.actions")}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {keys.map((key) => (
            <tr key={key.id} className="border-b border-slate-100 align-top">
              <td className="py-3 pr-4 text-slate-900">{key.name}</td>
              <td className="py-3 pr-4 font-mono text-slate-700">{`dgk_${key.prefix}_…`}</td>
              <td className="py-3 pr-4">{date.format(new Date(key.created_at))}</td>
              <td className="py-3 pr-4">{format(key.expires_at, date, t("apiKeys.never"))}</td>
              <td className="py-3 pr-4">
                {format(key.last_used_at, dateTime, t("apiKeys.neverUsed"))}
              </td>
              <td className="py-3 pr-4">{t(`apiKeys.status.${key.status}`)}</td>
              <td className="py-3">{key.status === "active" && <RevokeButton apiKey={key} />}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function RevokeButton({ apiKey }: { apiKey: ApiKeyInfo }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);

  async function revoke() {
    setBusy(true);
    const ok = await revokeApiKey(apiKey.id);
    setBusy(false);
    setFailed(!ok);
    if (ok) {
      setConfirming(false);
      await queryClient.invalidateQueries({ queryKey: apiKeysQueryKey });
    }
  }

  if (!confirming) {
    return (
      <Button
        variant="outline"
        size="sm"
        onClick={() => {
          setConfirming(true);
        }}
      >
        {t("apiKeys.revoke")}
      </Button>
    );
  }
  return (
    <div className="space-y-2">
      <p className="text-sm text-slate-800">{t("apiKeys.revokeConfirm", { name: apiKey.name })}</p>
      <div className="flex gap-2">
        <Button size="sm" disabled={busy} onClick={() => void revoke()}>
          {t("apiKeys.revokeYes")}
        </Button>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => {
            setConfirming(false);
            setFailed(false);
          }}
        >
          {t("apiKeys.cancel")}
        </Button>
      </div>
      {failed && (
        <p role="alert" className="text-sm text-red-800">
          {t("apiKeys.revokeError")}
        </p>
      )}
    </div>
  );
}
