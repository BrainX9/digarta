import { zodResolver } from "@hookform/resolvers/zod";
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { useTranslation } from "react-i18next";
import { Navigate, useLocation, useNavigate } from "react-router";
import { z } from "zod";

import { login, meQueryKey, useCurrentUser, type LoginResult } from "@/api/queries";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const schema = z.object({
  username: z.string().trim().min(1, "login.usernameRequired").max(64),
  password: z.string().min(1, "login.passwordRequired").max(1024),
});
type LoginForm = z.infer<typeof schema>;
type Failure = Exclude<LoginResult, { kind: "ok" }>;

/** Only same-app paths are accepted as redirect target (no open redirect). */
function safeTarget(from: unknown): string {
  return typeof from === "string" && from.startsWith("/") && !from.startsWith("//") ? from : "/";
}

/** Plain HTTP on another host: secure session cookies are not stored, so sign-in cannot stick. */
export function insecureOrigin(
  { protocol, hostname }: Pick<Location, "protocol" | "hostname"> = window.location,
): boolean {
  return protocol === "http:" && !["localhost", "127.0.0.1", "[::1]"].includes(hostname);
}

export function LoginPage() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  const { data: user } = useCurrentUser();
  const [failure, setFailure] = useState<Failure | null>(null);
  const {
    register,
    handleSubmit,
    formState: { errors, isSubmitting },
  } = useForm<LoginForm>({ resolver: zodResolver(schema) });

  const target = safeTarget((location.state as { from?: unknown } | null)?.from);
  if (user) return <Navigate to={target} replace />;

  async function onSubmit(values: LoginForm) {
    setFailure(null);
    const result = await login(values.username, values.password);
    if (result.kind === "ok") {
      queryClient.setQueryData(meQueryKey, result.user);
      await navigate(target, { replace: true });
    } else {
      setFailure(result);
    }
  }

  function failureMessage(value: Failure): string {
    switch (value.kind) {
      case "invalid":
        return t("login.invalid");
      case "throttled":
        return t("login.throttled", {
          count: Math.max(1, Math.ceil(value.retryAfterSeconds / 60)),
        });
      case "error":
        return t("login.error");
    }
  }

  const usernameError = errors.username?.message;
  const passwordError = errors.password?.message;

  return (
    <Card className="mx-auto max-w-sm">
      <CardTitle>{t("login.title")}</CardTitle>
      <p className="mt-1 text-sm text-slate-600">{t("app.tagline")}</p>
      {insecureOrigin() && (
        <p role="alert" className="mt-4 rounded-md bg-amber-50 p-3 text-sm text-amber-900">
          {t("login.httpsRequired")}
        </p>
      )}
      <form
        className="mt-6 space-y-4"
        noValidate
        onSubmit={(event) => void handleSubmit(onSubmit)(event)}
      >
        <div className="space-y-2">
          <Label htmlFor="username">{t("login.username")}</Label>
          <Input
            id="username"
            autoComplete="username"
            aria-invalid={usernameError ? true : undefined}
            aria-describedby={usernameError ? "username-error" : undefined}
            {...register("username")}
          />
          {usernameError && (
            <p id="username-error" className="text-sm text-red-700">
              {t(usernameError as "login.usernameRequired")}
            </p>
          )}
        </div>
        <div className="space-y-2">
          <Label htmlFor="password">{t("login.password")}</Label>
          <Input
            id="password"
            type="password"
            autoComplete="current-password"
            aria-invalid={passwordError ? true : undefined}
            aria-describedby={passwordError ? "password-error" : undefined}
            {...register("password")}
          />
          {passwordError && (
            <p id="password-error" className="text-sm text-red-700">
              {t(passwordError as "login.passwordRequired")}
            </p>
          )}
        </div>
        {failure && (
          <p role="alert" className="rounded-md bg-red-50 p-3 text-sm text-red-800">
            {failureMessage(failure)}
          </p>
        )}
        <Button type="submit" className="w-full" disabled={isSubmitting}>
          {isSubmitting ? t("login.submitting") : t("login.submit")}
        </Button>
      </form>
    </Card>
  );
}
