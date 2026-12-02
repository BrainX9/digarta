import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Navigate, useLocation } from "react-router";

import { useCurrentUser } from "@/api/queries";

/** Renders the children for signed-in users, otherwise redirects to the login page. */
export function RequireAuth({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const { data: user, isPending } = useCurrentUser();
  const location = useLocation();
  if (isPending) return <p role="status">{t("status.loading")}</p>;
  if (!user) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  return children;
}
