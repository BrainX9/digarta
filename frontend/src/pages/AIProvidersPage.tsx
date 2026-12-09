import { useQueryClient } from "@tanstack/react-query";
import { useState, type SyntheticEvent } from "react";
import { useTranslation } from "react-i18next";

import {
  addModel,
  aiProvidersQueryKey,
  createProvider,
  deleteModel,
  deleteProvider,
  discoverModels,
  setDefaultDocumentClass,
  setExternalEnabled,
  testOcrModel,
  updateModel,
  type OcrTestResult,
  updateProvider,
  useAIProviders,
  useAISettings,
  aiSettingsQueryKey,
  type AIResult,
  type ProviderKind,
} from "@/api/ai";
import type { DiscoveredModelInfo, ModelInfo, ProviderInfo } from "@/api/client";
import { useCurrentUser } from "@/api/queries";
import { PrivacyBadge } from "@/components/Privacy";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/** 0.8.0: provider tokens can be long (e.g. about 800 characters). Fields never cut pasted
 * keys (no ``maxLength``); a key above this limit is refused with a message instead. */
export const MAX_API_KEY_LENGTH = 4096;

function tooLong(key: string): boolean {
  return key.trim().length > MAX_API_KEY_LENGTH;
}

const SELECT_CLASS =
  "flex h-10 w-full rounded-md border border-slate-300 bg-white px-3 text-sm text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700";

type Message = { tone: "ok" | "error"; text: string } | null;

function useErrorText() {
  const { t } = useTranslation();
  return (code: string) => t(`ai.errors.${code}`, { defaultValue: t("ai.errors.error") });
}

function MessageLine({ message }: { message: Message }) {
  if (!message) return null;
  return (
    <p
      role={message.tone === "error" ? "alert" : "status"}
      className={
        message.tone === "error"
          ? "mt-3 rounded-md bg-red-50 p-3 text-sm text-red-800"
          : "mt-3 text-sm text-green-800"
      }
    >
      {message.text}
    </p>
  );
}

/** Admin page: AI providers, their API keys and models (ADR-0008, #31). */
export function AIProvidersPage() {
  const { t } = useTranslation();
  const { data: user } = useCurrentUser();
  const providers = useAIProviders();

  if (user?.role !== "admin") {
    return (
      <Card>
        <CardTitle>{t("ai.title")}</CardTitle>
        <p className="mt-2 text-sm text-slate-700">{t("ai.adminOnly")}</p>
      </Card>
    );
  }
  return (
    <div className="space-y-6">
      <Card>
        <CardTitle>{t("ai.title")}</CardTitle>
        <p className="mt-2 text-sm text-slate-700">{t("ai.intro")}</p>
        {providers.isPending && (
          <p className="mt-4 text-sm text-slate-600">{t("status.loading")}</p>
        )}
        {providers.isError && (
          <p role="alert" className="mt-4 text-sm text-red-800">
            {t("ai.loadError")}
          </p>
        )}
        {providers.data?.length === 0 && (
          <p className="mt-4 text-sm text-slate-600">{t("ai.empty")}</p>
        )}
      </Card>
      <KillSwitch />
      <DefaultClass />
      {providers.data?.map((provider) => (
        <ProviderCard key={provider.id} provider={provider} />
      ))}
      <NewProvider />
    </div>
  );
}

/** Privacy class of new uploads (0.5.0); existing documents keep theirs. */
function DefaultClass() {
  const { t } = useTranslation();
  const errorText = useErrorText();
  const queryClient = useQueryClient();
  const settings = useAISettings();
  const [message, setMessage] = useState<Message>(null);
  if (!settings.data) return null;

  async function change(value: 1 | 2 | 3) {
    const result = await setDefaultDocumentClass(value);
    setMessage(
      result.kind === "ok"
        ? { tone: "ok", text: t("ai.defaultClass.saved") }
        : { tone: "error", text: errorText(result.code) },
    );
    await queryClient.invalidateQueries({ queryKey: aiSettingsQueryKey });
  }

  return (
    <Card aria-labelledby="default-class">
      <h2 id="default-class" className="text-lg font-semibold text-slate-900">
        {t("ai.defaultClass.title")}
      </h2>
      <p className="mt-2 text-sm text-slate-800">{t("ai.defaultClass.intro")}</p>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Label htmlFor="default-class-select">{t("ai.defaultClass.label")}</Label>
        <select
          id="default-class-select"
          className="h-9 rounded-md border border-slate-300 bg-white px-2 text-sm text-slate-900"
          value={settings.data.default_document_class}
          onChange={(event) => void change(Number(event.target.value) as 1 | 2 | 3)}
        >
          {([1, 2, 3] as const).map((value) => (
            <option key={value} value={value}>
              {t("ai.privacy.option", { value })}
            </option>
          ))}
        </select>
        <PrivacyBadge value={settings.data.default_document_class} />
      </div>
      <MessageLine message={message} />
    </Card>
  );
}

/** Admins block every external provider at once (FR-32); takes effect immediately. */
function KillSwitch() {
  const { t, i18n } = useTranslation();
  const errorText = useErrorText();
  const queryClient = useQueryClient();
  const settings = useAISettings();
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<Message>(null);
  if (!settings.data) return null;
  const enabled = settings.data.external_enabled;

  async function toggle(next: boolean) {
    setBusy(true);
    const result = await setExternalEnabled(next);
    setBusy(false);
    setConfirming(false);
    setMessage(result.kind === "ok" ? null : { tone: "error", text: errorText(result.code) });
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: aiSettingsQueryKey }),
      queryClient.invalidateQueries({ queryKey: aiProvidersQueryKey }),
    ]);
  }

  const changed = settings.data.updated_at
    ? new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium", timeStyle: "short" }).format(
        new Date(settings.data.updated_at),
      )
    : null;
  return (
    <Card
      aria-labelledby="kill-switch"
      className={enabled ? undefined : "border-red-300 bg-red-50"}
    >
      <h2 id="kill-switch" className="text-lg font-semibold text-slate-900">
        {t("ai.killSwitch.title")}
      </h2>
      <p className="mt-2 text-sm text-slate-800">
        {t(enabled ? "ai.killSwitch.allowed" : "ai.killSwitch.blocked")}
      </p>
      {changed && (
        <p className="mt-1 text-xs text-slate-600">
          {t("ai.killSwitch.changed", { when: changed })}
        </p>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        {enabled && !confirming && (
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              setConfirming(true);
            }}
          >
            {t("ai.killSwitch.block")}
          </Button>
        )}
        {enabled && confirming && (
          <>
            <span className="self-center text-sm text-slate-800">{t("ai.killSwitch.confirm")}</span>
            <Button size="sm" disabled={busy} onClick={() => void toggle(false)}>
              {t("ai.killSwitch.blockYes")}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setConfirming(false);
              }}
            >
              {t("ai.cancel")}
            </Button>
          </>
        )}
        {!enabled && (
          <Button size="sm" disabled={busy} onClick={() => void toggle(true)}>
            {t("ai.killSwitch.allow")}
          </Button>
        )}
      </div>
      <MessageLine message={message} />
    </Card>
  );
}

function NewProvider() {
  const { t } = useTranslation();
  const errorText = useErrorText();
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [kind, setKind] = useState<ProviderKind>("ollama");
  const [url, setUrl] = useState("");
  const [external, setExternal] = useState(false);
  const [apiKey, setApiKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<Message>(null);

  async function onSubmit(event: SyntheticEvent) {
    event.preventDefault();
    if (tooLong(apiKey)) {
      setMessage({ tone: "error", text: t("ai.keyTooLong", { max: MAX_API_KEY_LENGTH }) });
      return;
    }
    setBusy(true);
    const result = await createProvider({
      name: name.trim(),
      kind,
      base_url: url.trim(),
      external,
      ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
    });
    setBusy(false);
    if (result.kind === "ok") {
      const status = result.value.target_status;
      setMessage(
        status && status !== "ok"
          ? { tone: "error", text: t("ai.savedWithHint", { reason: errorText(status) }) }
          : { tone: "ok", text: t("ai.saved") },
      );
      setName("");
      setUrl("");
      setApiKey("");
      await queryClient.invalidateQueries({ queryKey: aiProvidersQueryKey });
    } else {
      setMessage({ tone: "error", text: errorText(result.code) });
    }
  }

  return (
    <Card aria-labelledby="new-provider">
      <h2 id="new-provider" className="text-lg font-semibold text-slate-900">
        {t("ai.add")}
      </h2>
      <form className="mt-4 grid gap-4 sm:grid-cols-2" onSubmit={(e) => void onSubmit(e)}>
        <div className="space-y-2">
          <Label htmlFor="provider-name">{t("ai.name")}</Label>
          <Input
            id="provider-name"
            maxLength={64}
            value={name}
            onChange={(e) => {
              setName(e.target.value);
            }}
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor="provider-kind">{t("ai.kind")}</Label>
          <select
            id="provider-kind"
            className={SELECT_CLASS}
            value={kind}
            onChange={(e) => {
              setKind(e.target.value as ProviderKind);
            }}
          >
            <option value="ollama">{t("ai.kinds.ollama")}</option>
            <option value="openai_compatible">{t("ai.kinds.openai_compatible")}</option>
          </select>
        </div>
        <div className="space-y-2 sm:col-span-2">
          <Label htmlFor="provider-url">{t("ai.url")}</Label>
          <Input
            id="provider-url"
            type="url"
            maxLength={512}
            placeholder={kind === "ollama" ? "http://ollama:11434" : "https://api.example.org/v1"}
            value={url}
            onChange={(e) => {
              setUrl(e.target.value);
            }}
          />
          <p className="text-xs text-slate-600">{t(`ai.urlHint.${kind}`)}</p>
        </div>
        <div className="space-y-2 sm:col-span-2">
          <Label htmlFor="provider-key">{t("ai.apiKey")}</Label>
          <Input
            id="provider-key"
            type="password"
            autoComplete="off"
            aria-invalid={tooLong(apiKey)}
            aria-describedby="provider-key-hint"
            value={apiKey}
            onChange={(e) => {
              setApiKey(e.target.value);
            }}
          />
          <KeyHint id="provider-key-hint" value={apiKey} />
        </div>
        <label className="flex items-center gap-2 text-sm sm:col-span-2">
          <input
            type="checkbox"
            checked={external}
            onChange={(e) => {
              setExternal(e.target.checked);
            }}
          />
          {t("ai.external")}
        </label>
        <p className="text-xs text-slate-600 sm:col-span-2">{t("ai.externalHint")}</p>
        <div>
          <Button type="submit" disabled={busy || !name.trim() || !url.trim()}>
            {t("ai.create")}
          </Button>
        </div>
      </form>
      <MessageLine message={message} />
    </Card>
  );
}

function ProviderCard({ provider }: { provider: ProviderInfo }) {
  const { t } = useTranslation();
  const settings = useAISettings();
  const externalBlocked = settings.data?.external_enabled === false;
  const errorText = useErrorText();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<Message>(null);
  const [discovered, setDiscovered] = useState<DiscoveredModelInfo[] | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [newKey, setNewKey] = useState("");

  async function run<T>(
    action: () => Promise<AIResult<T>>,
    ok?: (value: T) => void,
  ): Promise<void> {
    setBusy(true);
    const result = await action();
    setBusy(false);
    if (result.kind === "ok") {
      setMessage(null);
      ok?.(result.value);
    } else {
      setMessage({ tone: "error", text: errorText(result.code) });
    }
    await queryClient.invalidateQueries({ queryKey: aiProvidersQueryKey });
  }

  return (
    <Card aria-labelledby={`provider-${provider.id}`}>
      <div className="flex flex-wrap items-center gap-2">
        <h2 id={`provider-${provider.id}`} className="text-lg font-semibold text-slate-900">
          {provider.name}
        </h2>
        <span
          className={
            provider.external
              ? "rounded bg-amber-100 px-2 py-0.5 text-xs text-amber-900"
              : "rounded bg-green-100 px-2 py-0.5 text-xs text-green-900"
          }
        >
          {t(provider.external ? "ai.badges.external" : "ai.badges.local")}
        </span>
        {provider.external && externalBlocked && (
          <span className="rounded bg-red-100 px-2 py-0.5 text-xs text-red-900">
            {t("ai.badges.killSwitch")}
          </span>
        )}
        {!provider.enabled && (
          <span className="rounded bg-slate-200 px-2 py-0.5 text-xs text-slate-800">
            {t("ai.badges.disabled")}
          </span>
        )}
      </div>
      <p className="mt-1 font-mono text-sm break-all text-slate-600">
        {t(`ai.kinds.${provider.kind}`)} · {provider.base_url}
      </p>
      <p className="mt-1 text-sm text-slate-700">
        {t(provider.has_api_key ? "ai.keyStored" : "ai.noKey")}
      </p>

      <div className="mt-4 flex flex-wrap gap-2">
        <Button
          size="sm"
          disabled={busy}
          onClick={() => void run(() => discoverModels(provider.id), setDiscovered)}
        >
          {t("ai.discover")}
        </Button>
        <Button
          variant="outline"
          size="sm"
          disabled={busy}
          onClick={() =>
            void run(() => updateProvider(provider.id, { enabled: !provider.enabled }))
          }
        >
          {t(provider.enabled ? "ai.disable" : "ai.enable")}
        </Button>
        {provider.has_api_key && (
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() => void run(() => updateProvider(provider.id, { clear_api_key: true }))}
          >
            {t("ai.clearKey")}
          </Button>
        )}
        {confirmDelete ? (
          <>
            <span className="self-center text-sm text-slate-800">
              {t("ai.deleteConfirm", { name: provider.name })}
            </span>
            <Button
              size="sm"
              disabled={busy}
              onClick={() => void run(() => deleteProvider(provider.id))}
            >
              {t("ai.deleteYes")}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setConfirmDelete(false);
              }}
            >
              {t("ai.cancel")}
            </Button>
          </>
        ) : (
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              setConfirmDelete(true);
            }}
          >
            {t("ai.delete")}
          </Button>
        )}
      </div>

      <form
        className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-end"
        onSubmit={(event) => {
          event.preventDefault();
          if (tooLong(newKey)) return;
          void run(
            () => updateProvider(provider.id, { api_key: newKey.trim() }),
            () => {
              setNewKey("");
            },
          );
        }}
      >
        <div className="flex-1 space-y-1">
          <Label htmlFor={`key-${provider.id}`}>{t("ai.replaceKey")}</Label>
          <Input
            id={`key-${provider.id}`}
            type="password"
            autoComplete="off"
            aria-invalid={tooLong(newKey)}
            aria-describedby={`key-hint-${provider.id}`}
            value={newKey}
            onChange={(e) => {
              setNewKey(e.target.value);
            }}
          />
          <KeyHint id={`key-hint-${provider.id}`} value={newKey} />
        </div>
        <Button
          type="submit"
          variant="outline"
          size="sm"
          disabled={busy || !newKey.trim() || tooLong(newKey)}
        >
          {t("ai.saveKey")}
        </Button>
      </form>

      <MessageLine message={message} />

      {discovered && (
        <div className="mt-4">
          <h3 className="text-sm font-medium text-slate-900">{t("ai.discovered")}</h3>
          {discovered.length === 0 && (
            <p className="text-sm text-slate-600">{t("ai.noneDiscovered")}</p>
          )}
          <ul className="mt-2 space-y-1">
            {discovered.map((model) => (
              <li key={model.name} className="flex items-center justify-between gap-2 text-sm">
                <span className="font-mono">
                  {model.name}
                  {model.context_tokens !== null &&
                    ` · ${t("ai.contextTokens", { count: model.context_tokens })}`}
                </span>
                {model.added ? (
                  <span className="text-slate-600">{t("ai.added")}</span>
                ) : (
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={busy}
                    onClick={() =>
                      void run(
                        () =>
                          addModel(provider.id, {
                            name: model.name,
                            ...(model.context_tokens !== null
                              ? {
                                  context_tokens: model.context_tokens,
                                  max_output_tokens: Math.min(
                                    2048,
                                    Math.floor(model.context_tokens / 4),
                                  ),
                                }
                              : {}),
                          }),
                        () => {
                          setDiscovered(
                            discovered.map((m) =>
                              m.name === model.name ? { ...m, added: true } : m,
                            ),
                          );
                        },
                      )
                    }
                  >
                    {t("ai.addModel")}
                  </Button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {provider.models.length > 0 && (
        <table className="mt-4 w-full text-left text-sm">
          <thead className="border-b border-slate-200 text-slate-600">
            <tr>
              <th scope="col" className="py-2 pr-4 font-medium">
                {t("ai.columns.model")}
              </th>
              <th scope="col" className="py-2 pr-4 font-medium">
                {t("ai.columns.limits")}
              </th>
              <th scope="col" className="py-2 pr-4 font-medium">
                {t("ai.columns.privacy")}
              </th>
              <th scope="col" className="py-2 pr-4 font-medium">
                {t("ai.columns.usage")}
              </th>
              <th scope="col" className="py-2 font-medium">
                <span className="sr-only">{t("ai.columns.actions")}</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {provider.models.map((model) => (
              <ModelRow
                key={model.id}
                providerId={provider.id}
                model={model}
                run={run}
                busy={busy}
              />
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
}

/** Shows the limits and lets the admin change them, for example more output tokens for a
 * reasoning model whose thinking used up the default limit (0.5.1). */
function ModelLimits({
  providerId,
  model,
  run,
  busy,
}: {
  providerId: string;
  model: ModelInfo;
  run: <T>(action: () => Promise<AIResult<T>>, ok?: (value: T) => void) => Promise<void>;
  busy: boolean;
}) {
  const { t } = useTranslation();
  const [editing, setEditing] = useState(false);
  const [context, setContext] = useState(String(model.context_tokens));
  const [output, setOutput] = useState(String(model.max_output_tokens));
  const [timeout, setTimeoutValue] = useState(String(model.timeout_seconds));

  if (!editing) {
    return (
      <div>
        <span>
          {t("ai.limits", {
            contextSize: model.context_tokens,
            output: model.max_output_tokens,
            timeout: model.timeout_seconds,
          })}
        </span>
        <Button
          variant="ghost"
          size="sm"
          className="ml-1 h-auto px-1 underline"
          disabled={busy}
          aria-label={t("ai.editLimits", { name: model.display_name })}
          onClick={() => {
            setContext(String(model.context_tokens));
            setOutput(String(model.max_output_tokens));
            setTimeoutValue(String(model.timeout_seconds));
            setEditing(true);
          }}
        >
          {t("ai.change")}
        </Button>
      </div>
    );
  }

  const fields = [
    {
      key: "context",
      label: t("ai.limitFields.context"),
      value: context,
      set: setContext,
      min: 512,
    },
    { key: "output", label: t("ai.limitFields.output"), value: output, set: setOutput, min: 16 },
    {
      key: "timeout",
      label: t("ai.limitFields.timeout"),
      value: timeout,
      set: setTimeoutValue,
      min: 5,
    },
  ];
  return (
    <form
      className="space-y-1"
      onSubmit={(event) => {
        event.preventDefault();
        void run(
          () =>
            updateModel(providerId, model.id, {
              context_tokens: Number(context),
              max_output_tokens: Number(output),
              timeout_seconds: Number(timeout),
            }),
          () => {
            setEditing(false);
          },
        );
      }}
    >
      {fields.map((field) => (
        <div key={field.key} className="flex items-center gap-2">
          <Label htmlFor={`limit-${field.key}-${model.id}`} className="w-40 text-xs">
            {field.label}
          </Label>
          <Input
            id={`limit-${field.key}-${model.id}`}
            type="number"
            required
            min={field.min}
            className="h-8 w-28"
            value={field.value}
            onChange={(event) => {
              field.set(event.target.value);
            }}
          />
        </div>
      ))}
      <p className="text-xs text-slate-600">{t("ai.limitsHint")}</p>
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={busy}>
          {t("ai.saveLimits")}
        </Button>
        <Button
          type="button"
          size="sm"
          variant="outline"
          onClick={() => {
            setEditing(false);
          }}
        >
          {t("ai.cancel")}
        </Button>
      </div>
    </form>
  );
}

function ModelRow({
  providerId,
  model,
  run,
  busy,
}: {
  providerId: string;
  model: ModelInfo;
  run: <T>(action: () => Promise<AIResult<T>>, ok?: (value: T) => void) => Promise<void>;
  busy: boolean;
}) {
  const { t } = useTranslation();
  return (
    <tr className="border-b border-slate-100 align-top">
      <td className="py-2 pr-4">
        <span className="block text-slate-900">{model.display_name}</span>
        <span className="block font-mono text-xs text-slate-600">{model.name}</span>
        {!model.enabled && (
          <span className="text-xs text-slate-600">{t("ai.badges.disabled")}</span>
        )}
      </td>
      <td className="py-2 pr-4 text-slate-700">
        <ModelLimits providerId={providerId} model={model} run={run} busy={busy} />
      </td>
      <td className="py-2 pr-4">
        <PrivacyBadge value={model.privacy_class} />
        <Label htmlFor={`model-class-${model.id}`} className="sr-only">
          {t("ai.privacy.label", { name: model.display_name })}
        </Label>
        <select
          id={`model-class-${model.id}`}
          className="mt-1 block h-8 rounded-md border border-slate-300 bg-white px-2 text-sm text-slate-900"
          value={model.privacy_class ?? ""}
          disabled={busy}
          onChange={(event) => {
            const value = event.target.value;
            void run(() =>
              updateModel(
                providerId,
                model.id,
                value ? { privacy_class: Number(value) as 1 | 2 | 3 } : { unclassify: true },
              ),
            );
          }}
        >
          <option value="">{t("privacy.unclassified")}</option>
          {([1, 2, 3] as const).map((value) => (
            <option key={value} value={value}>
              {t("ai.privacy.option", { value })}
            </option>
          ))}
        </select>
      </td>
      <td className="py-2 pr-4">
        <ModelUsage providerId={providerId} model={model} run={run} busy={busy} />
      </td>
      <td className="py-2">
        <div className="flex gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() =>
              void run(() => updateModel(providerId, model.id, { enabled: !model.enabled }))
            }
          >
            {t(model.enabled ? "ai.disable" : "ai.enable")}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            disabled={busy}
            aria-label={t("ai.removeModel", { name: model.display_name })}
            onClick={() => void run(() => deleteModel(providerId, model.id))}
          >
            ×
          </Button>
        </div>
      </td>
    </tr>
  );
}

/** What a model is used for (0.8.0): suggestions and chat, and/or text recognition (OCR) from
 * page images, with a connection test that sends a synthetic image only. */
function ModelUsage({
  providerId,
  model,
  run,
  busy,
}: {
  providerId: string;
  model: ModelInfo;
  run: <T>(action: () => Promise<AIResult<T>>, ok?: (value: T) => void) => Promise<void>;
  busy: boolean;
}) {
  const { t } = useTranslation();
  const [result, setResult] = useState<OcrTestResult | null>(null);
  return (
    <div className="space-y-1">
      {(["text_enabled", "ocr_enabled"] as const).map((key) => (
        <label key={key} className="flex items-center gap-2 text-sm text-slate-900">
          <input
            type="checkbox"
            className="h-4 w-4"
            checked={model[key]}
            disabled={busy}
            onChange={(event) => {
              void run(() => updateModel(providerId, model.id, { [key]: event.target.checked }));
            }}
          />
          {t(`ai.usage.${key}`)}
        </label>
      ))}
      {model.ocr_enabled && (
        <>
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() => {
              setResult(null);
              void run(
                () => testOcrModel(providerId, model.id),
                (value) => {
                  setResult(value);
                },
              );
            }}
          >
            {t("ai.usage.test")}
          </Button>
          {result && (
            <p
              role="status"
              className={`text-xs ${result.ok ? "text-green-800" : "text-amber-900"}`}
            >
              {t(result.ok ? "ai.usage.testOk" : "ai.usage.testMissed", { text: result.text })}
            </p>
          )}
        </>
      )}
    </div>
  );
}

/** Length of a pasted key, and a clear message when it is too long (nothing is cut). */
function KeyHint({ id, value }: { id: string; value: string }) {
  const { t } = useTranslation();
  const length = value.trim().length;
  if (length === 0) return null;
  return tooLong(value) ? (
    <p id={id} role="alert" className="text-xs text-red-800">
      {t("ai.keyTooLong", { max: MAX_API_KEY_LENGTH })}
    </p>
  ) : (
    <p id={id} className="text-xs text-slate-600">
      {t("ai.keyLength", { count: length })}
    </p>
  );
}
