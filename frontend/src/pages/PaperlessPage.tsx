import { useQueryClient } from "@tanstack/react-query";
import { useState, type SyntheticEvent } from "react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";

import type { AdminInstanceInfo, ConnectionInfo, UserInstanceInfo } from "@/api/client";
import {
  adminInstancesQueryKey,
  checkConnection,
  createInstance,
  deleteConnection,
  deleteInstance,
  isConnectionError,
  paperlessQueryKey,
  refreshMetadata,
  saveConnection,
  updateInstance,
  useAdminInstances,
  usePaperless,
  type ConnectionResult,
  type InstanceResult,
} from "@/api/paperless";
import { useCurrentUser } from "@/api/queries";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/** Paperless-ngx tokens have 40 characters; longer input is refused visibly, never cut (0.8.0). */
const MAX_TOKEN_LENGTH = 256;

type Message = { tone: "ok" | "error"; text: string } | null;

/** Translated text for an error code from the backend; unknown codes get a generic text. */
function errorText(t: TFunction, code: string): string {
  return isConnectionError(code) ? t(`paperless.errors.${code}`) : t("paperless.errors.unknown");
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

export function PaperlessPage() {
  const { t } = useTranslation();
  const { data: user } = useCurrentUser();
  const overview = usePaperless();
  const isAdmin = user?.role === "admin";

  return (
    <div className="space-y-6">
      <Card>
        <CardTitle>{t("paperless.title")}</CardTitle>
        <p className="mt-2 text-sm text-slate-700">{t("paperless.intro")}</p>
        {overview.isPending && <p className="mt-4 text-sm text-slate-600">{t("status.loading")}</p>}
        {overview.isError && (
          <p role="alert" className="mt-4 text-sm text-red-800">
            {t("paperless.loadError")}
          </p>
        )}
        {overview.data && !overview.data.encryption_available && (
          <p role="alert" className="mt-4 rounded-md bg-amber-50 p-3 text-sm text-amber-900">
            {t("paperless.noEncryption")}
          </p>
        )}
        {overview.data?.instances.length === 0 && (
          <p className="mt-4 text-sm text-slate-600">
            {t(isAdmin ? "paperless.emptyAdmin" : "paperless.empty")}
          </p>
        )}
      </Card>
      {overview.data?.instances.map((instance) => (
        <InstanceConnection
          key={instance.id}
          instance={instance}
          canSave={overview.data.encryption_available}
        />
      ))}
    </div>
  );
}

function ConnectionStatus({ connection }: { connection: ConnectionInfo | null }) {
  const { t, i18n } = useTranslation();
  if (!connection) {
    return <p className="text-sm text-slate-700">{t("paperless.status.none")}</p>;
  }
  const checked = connection.checked_at
    ? new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium", timeStyle: "short" }).format(
        new Date(connection.checked_at),
      )
    : null;
  return (
    <div className="space-y-1 text-sm">
      {connection.last_error ? (
        <p className="text-red-800">
          {t("paperless.status.failed", {
            reason: errorText(t, connection.last_error),
          })}
        </p>
      ) : connection.checked_at ? (
        <p className="text-green-800">
          {connection.paperless_username
            ? t("paperless.status.connected", {
                username: connection.paperless_username,
                version: connection.paperless_version ?? "?",
              })
            : t("paperless.status.connectedNoName", {
                version: connection.paperless_version ?? "?",
              })}
        </p>
      ) : (
        <p className="text-slate-700">{t("paperless.status.unchecked")}</p>
      )}
      {checked && <p className="text-slate-600">{t("paperless.status.checkedAt", { checked })}</p>}
    </div>
  );
}

function MetadataSummary({
  instanceId,
  connection,
  canRefresh,
}: {
  instanceId: string;
  connection: ConnectionInfo;
  canRefresh: boolean;
}) {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<Message>(null);
  const { metadata } = connection;
  const refreshed = metadata.refreshed_at
    ? new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium", timeStyle: "short" }).format(
        new Date(metadata.refreshed_at),
      )
    : null;

  async function onRefresh() {
    setBusy(true);
    const result = await refreshMetadata(instanceId);
    setBusy(false);
    if (result.kind === "ok") {
      setMessage(null);
    } else if (result.kind === "throttled") {
      setMessage({
        tone: "error",
        text: t("paperless.throttled", {
          minutes: Math.max(1, Math.ceil(result.retryAfterSeconds / 60)),
        }),
      });
    } else {
      setMessage({
        tone: "error",
        text: result.kind === "failed" ? errorText(t, result.code) : t("paperless.errors.unknown"),
      });
    }
    await queryClient.invalidateQueries({ queryKey: paperlessQueryKey });
  }

  return (
    <div className="mt-4 rounded-md bg-slate-50 p-3 text-sm">
      <p className="font-medium text-slate-900">{t("paperless.metadata.title")}</p>
      {refreshed ? (
        <p className="text-slate-700">
          {t("paperless.metadata.counts", {
            correspondents: metadata.counts.correspondents,
            documentTypes: metadata.counts.document_types,
            tags: metadata.counts.tags,
            customFields: metadata.counts.custom_fields,
          })}{" "}
          {t("paperless.metadata.asOf", { refreshed })}
        </p>
      ) : (
        !metadata.refreshing && <p className="text-slate-700">{t("paperless.metadata.none")}</p>
      )}
      {metadata.refreshing && (
        <p role="status" className="text-slate-700">
          {t("paperless.metadata.refreshing")}
        </p>
      )}
      {metadata.error && !metadata.refreshing && (
        <p className="text-red-800">
          {t("paperless.metadata.failed", { reason: errorText(t, metadata.error) })}
        </p>
      )}
      <Button
        variant="outline"
        size="sm"
        className="mt-2"
        disabled={busy || metadata.refreshing || !canRefresh}
        onClick={() => void onRefresh()}
      >
        {t("paperless.metadata.refresh")}
      </Button>
      <MessageLine message={message} />
    </div>
  );
}

function resultMessage(result: ConnectionResult, t: TFunction): Message {
  switch (result.kind) {
    case "ok":
      return result.connection.last_error
        ? {
            tone: "error",
            text: errorText(t, result.connection.last_error),
          }
        : { tone: "ok", text: t("paperless.saved") };
    case "failed":
      return { tone: "error", text: t(`paperless.errors.${result.code}`) };
    case "throttled":
      return {
        tone: "error",
        text: t("paperless.throttled", {
          minutes: Math.max(1, Math.ceil(result.retryAfterSeconds / 60)),
        }),
      };
    default:
      return { tone: "error", text: t("paperless.errors.unknown") };
  }
}

function InstanceConnection({
  instance,
  canSave,
}: {
  instance: UserInstanceInfo;
  canSave: boolean;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [token, setToken] = useState("");
  const tokenTooLong = token.trim().length > MAX_TOKEN_LENGTH;
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<Message>(null);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const tokenId = `token-${instance.id}`;

  async function refresh() {
    await queryClient.invalidateQueries({ queryKey: paperlessQueryKey });
  }

  async function onSave(event: SyntheticEvent) {
    event.preventDefault();
    if (!token.trim() || tokenTooLong) return;
    setBusy(true);
    const result = await saveConnection(instance.id, token.trim());
    setBusy(false);
    setMessage(resultMessage(result, t));
    if (result.kind === "ok") {
      setToken("");
      await refresh();
    }
  }

  async function onCheck() {
    setBusy(true);
    const result = await checkConnection(instance.id);
    setBusy(false);
    setMessage(resultMessage(result, t));
    await refresh();
  }

  async function onRemove() {
    setBusy(true);
    const ok = await deleteConnection(instance.id);
    setBusy(false);
    setConfirmRemove(false);
    setMessage(
      ok
        ? { tone: "ok", text: t("paperless.removed") }
        : { tone: "error", text: t("paperless.errors.unknown") },
    );
    await refresh();
  }

  return (
    <Card aria-labelledby={`instance-${instance.id}`}>
      <h2 id={`instance-${instance.id}`} className="text-lg font-semibold text-slate-900">
        {instance.name}
      </h2>
      <p className="mt-1 font-mono text-sm break-all text-slate-600">{instance.base_url}</p>
      <div className="mt-4">
        <ConnectionStatus connection={instance.connection} />
      </div>
      {instance.connection && (
        <MetadataSummary
          instanceId={instance.id}
          connection={instance.connection}
          canRefresh={canSave}
        />
      )}
      <form
        className="mt-4 flex flex-col gap-2 sm:flex-row sm:items-end"
        onSubmit={(e) => void onSave(e)}
      >
        <div className="flex-1 space-y-2">
          <Label htmlFor={tokenId}>
            {t(instance.connection ? "paperless.replaceToken" : "paperless.token")}
          </Label>
          <Input
            id={tokenId}
            type="password"
            autoComplete="off"
            spellCheck={false}
            aria-invalid={tokenTooLong}
            value={token}
            disabled={!canSave}
            onChange={(event) => {
              setToken(event.target.value);
            }}
          />
          {tokenTooLong && (
            <p role="alert" className="text-xs text-red-800">
              {t("paperless.tokenTooLong", { max: MAX_TOKEN_LENGTH })}
            </p>
          )}
        </div>
        <Button type="submit" disabled={busy || !canSave || !token.trim() || tokenTooLong}>
          {t("paperless.save")}
        </Button>
      </form>
      <p className="mt-2 text-xs text-slate-600">{t("paperless.tokenHint")}</p>
      {instance.connection && (
        <div className="mt-4 flex flex-wrap gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={busy || !canSave}
            onClick={() => void onCheck()}
          >
            {t("paperless.check")}
          </Button>
          {confirmRemove ? (
            <>
              <span className="self-center text-sm text-slate-800">
                {t("paperless.removeConfirm", { name: instance.name })}
              </span>
              <Button size="sm" disabled={busy} onClick={() => void onRemove()}>
                {t("paperless.removeYes")}
              </Button>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  setConfirmRemove(false);
                }}
              >
                {t("paperless.cancel")}
              </Button>
            </>
          ) : (
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                setConfirmRemove(true);
              }}
            >
              {t("paperless.remove")}
            </Button>
          )}
        </div>
      )}
      <MessageLine message={message} />
    </Card>
  );
}

function instanceMessage(result: InstanceResult, t: TFunction): Message {
  if (result.kind !== "ok")
    return { tone: "error", text: t(`paperless.admin.errors.${result.kind}`) };
  const status = result.instance.target_status;
  if (status && status !== "ok") {
    return {
      tone: "error",
      text: t("paperless.admin.savedWithHint", {
        reason: errorText(t, status),
      }),
    };
  }
  return { tone: "ok", text: t("paperless.admin.saved") };
}

/** Admin: manage Paperless-ngx instances (shown under Administration). */
export function AdminInstances() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const instances = useAdminInstances(true);
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<Message>(null);

  async function refresh() {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: adminInstancesQueryKey }),
      queryClient.invalidateQueries({ queryKey: paperlessQueryKey }),
    ]);
  }

  async function onCreate(event: SyntheticEvent) {
    event.preventDefault();
    if (!name.trim() || !url.trim()) return;
    setBusy(true);
    const result = await createInstance(name.trim(), url.trim());
    setBusy(false);
    setMessage(instanceMessage(result, t));
    if (result.kind === "ok") {
      setName("");
      setUrl("");
      await refresh();
    }
  }

  return (
    <Card aria-labelledby="admin-instances">
      <h2 id="admin-instances" className="text-lg font-semibold text-slate-900">
        {t("paperless.admin.title")}
      </h2>
      <p className="mt-2 text-sm text-slate-700">{t("paperless.admin.intro")}</p>
      {instances.isError && (
        <p role="alert" className="mt-4 text-sm text-red-800">
          {t("paperless.loadError")}
        </p>
      )}
      {instances.data && instances.data.length > 0 && (
        <ul className="mt-4 divide-y divide-slate-100">
          {instances.data.map((instance) => (
            <AdminInstanceRow key={instance.id} instance={instance} onChanged={refresh} />
          ))}
        </ul>
      )}
      <form
        className="mt-6 grid gap-4 sm:grid-cols-[12rem_1fr_auto] sm:items-end"
        onSubmit={(e) => void onCreate(e)}
      >
        <div className="space-y-2">
          <Label htmlFor="instance-name">{t("paperless.admin.name")}</Label>
          <Input
            id="instance-name"
            maxLength={64}
            value={name}
            onChange={(event) => {
              setName(event.target.value);
            }}
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor="instance-url">{t("paperless.admin.url")}</Label>
          <Input
            id="instance-url"
            type="url"
            maxLength={512}
            placeholder="https://paperless.example.org"
            value={url}
            onChange={(event) => {
              setUrl(event.target.value);
            }}
          />
        </div>
        <Button type="submit" disabled={busy || !name.trim() || !url.trim()}>
          {t("paperless.admin.add")}
        </Button>
      </form>
      <p className="mt-2 text-xs text-slate-600">{t("paperless.admin.allowlistHint")}</p>
      <MessageLine message={message} />
    </Card>
  );
}

function AdminInstanceRow({
  instance,
  onChanged,
}: {
  instance: AdminInstanceInfo;
  onChanged: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const [mode, setMode] = useState<"view" | "edit" | "delete">("view");
  const [name, setName] = useState(instance.name);
  const [url, setUrl] = useState(instance.base_url);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<Message>(null);

  async function onSave(event: SyntheticEvent) {
    event.preventDefault();
    setBusy(true);
    const result = await updateInstance(instance.id, { name: name.trim(), base_url: url.trim() });
    setBusy(false);
    setMessage(instanceMessage(result, t));
    if (result.kind === "ok") {
      setMode("view");
      await onChanged();
    }
  }

  async function onDelete() {
    setBusy(true);
    const ok = await deleteInstance(instance.id);
    setBusy(false);
    if (ok) {
      await onChanged();
    } else {
      setMessage({ tone: "error", text: t("paperless.admin.errors.error") });
    }
  }

  return (
    <li className="py-3">
      {mode === "edit" ? (
        <form
          className="grid gap-2 sm:grid-cols-[12rem_1fr_auto_auto] sm:items-end"
          onSubmit={(e) => void onSave(e)}
        >
          <div className="space-y-1">
            <Label htmlFor={`edit-name-${instance.id}`}>{t("paperless.admin.name")}</Label>
            <Input
              id={`edit-name-${instance.id}`}
              maxLength={64}
              value={name}
              onChange={(event) => {
                setName(event.target.value);
              }}
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor={`edit-url-${instance.id}`}>{t("paperless.admin.url")}</Label>
            <Input
              id={`edit-url-${instance.id}`}
              type="url"
              maxLength={512}
              value={url}
              onChange={(event) => {
                setUrl(event.target.value);
              }}
            />
          </div>
          <Button type="submit" size="sm" disabled={busy || !name.trim() || !url.trim()}>
            {t("paperless.admin.saveChanges")}
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => {
              setMode("view");
              setName(instance.name);
              setUrl(instance.base_url);
            }}
          >
            {t("paperless.cancel")}
          </Button>
        </form>
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <p className="font-medium text-slate-900">{instance.name}</p>
            <p className="font-mono text-sm break-all text-slate-600">{instance.base_url}</p>
            <p className="text-xs text-slate-600">
              {t("paperless.admin.connections", { count: instance.connections })}
            </p>
          </div>
          {mode === "delete" ? (
            <div className="space-y-2">
              <p className="text-sm text-slate-800">
                {t("paperless.admin.deleteConfirm", {
                  name: instance.name,
                  count: instance.connections,
                })}
              </p>
              <div className="flex gap-2">
                <Button size="sm" disabled={busy} onClick={() => void onDelete()}>
                  {t("paperless.admin.deleteYes")}
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    setMode("view");
                  }}
                >
                  {t("paperless.cancel")}
                </Button>
              </div>
            </div>
          ) : (
            <div className="flex gap-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  setMode("edit");
                }}
              >
                {t("paperless.admin.edit")}
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  setMode("delete");
                }}
              >
                {t("paperless.admin.delete")}
              </Button>
            </div>
          )}
        </div>
      )}
      <MessageLine message={message} />
    </li>
  );
}
