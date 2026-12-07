import { useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { NavLink, Outlet, useNavigate } from "react-router";

import { logout } from "@/api/queries";
import { meQueryKey, useCurrentUser } from "@/api/queries";
import { Footer } from "@/components/Footer";
import { LanguageSwitcher } from "@/components/LanguageSwitcher";
import { Button } from "@/components/ui/button";

function navLinkClass({ isActive }: { isActive: boolean }): string {
  return isActive
    ? "font-medium text-blue-900 underline underline-offset-4"
    : "text-slate-700 hover:text-blue-900";
}

export function AppLayout() {
  const { t } = useTranslation();
  const { data: user } = useCurrentUser();
  const queryClient = useQueryClient();
  const navigate = useNavigate();

  async function handleLogout() {
    await logout();
    queryClient.setQueryData(meQueryKey, null);
    await navigate("/login", { replace: true });
  }

  return (
    <div className="flex min-h-screen flex-col bg-slate-50">
      <header className="border-b border-slate-200 bg-white px-6 py-3">
        <div className="mx-auto flex max-w-5xl items-center justify-between gap-4">
          <div className="flex items-center gap-6">
            <span className="text-lg font-semibold text-blue-900">{t("app.name")}</span>
            {user && (
              <nav aria-label={t("nav.main")} className="flex gap-4 text-sm">
                <NavLink to="/" end className={navLinkClass}>
                  {t("nav.documents")}
                </NavLink>
                <NavLink to="/tasks" className={navLinkClass}>
                  {t("nav.tasks")}
                </NavLink>
                <NavLink to="/invoices" className={navLinkClass}>
                  {t("nav.invoices")}
                </NavLink>
                <NavLink to="/rules" className={navLinkClass}>
                  {t("nav.rules")}
                </NavLink>
                <NavLink to="/paperless" className={navLinkClass}>
                  {t("nav.paperless")}
                </NavLink>
                {user.role === "admin" && (
                  <NavLink to="/admin" className={navLinkClass}>
                    {t("nav.admin")}
                  </NavLink>
                )}
                <NavLink to="/api-keys" className={navLinkClass}>
                  {t("nav.apiKeys")}
                </NavLink>
              </nav>
            )}
          </div>
          <div className="flex items-center gap-4">
            <LanguageSwitcher />
            {user && (
              <Button variant="outline" size="sm" onClick={() => void handleLogout()}>
                {t("nav.logout")}
              </Button>
            )}
          </div>
        </div>
      </header>
      <main className="mx-auto w-full max-w-5xl flex-1 px-6 py-10">
        <Outlet />
      </main>
      <Footer />
    </div>
  );
}
