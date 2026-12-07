import { useTranslation } from "react-i18next";
import { NavLink, Navigate, useParams } from "react-router";

import { useCurrentUser } from "@/api/queries";
import { AdminDefaultTag } from "@/components/AdminDefaultTag";
import { AdminInvoices } from "@/components/AdminInvoices";
import { AdminTaskSettings } from "@/components/AdminTaskSettings";
import { AdminUsers } from "@/components/AdminUsers";
import { AIProvidersPage } from "@/pages/AIProvidersPage";
import { AdminInstances } from "@/pages/PaperlessPage";

const SECTIONS = ["paperless", "invoices", "ai-providers", "users"] as const;
type Section = (typeof SECTIONS)[number];

function tabClass({ isActive }: { isActive: boolean }) {
  return `rounded-md px-3 py-1.5 text-sm ${
    isActive ? "bg-blue-900 text-white" : "text-slate-700 hover:bg-slate-100"
  }`;
}

/** Administration (0.2.1): Paperless-ngx instances, invoice settings and AI providers. */
export function AdminPage() {
  const { t } = useTranslation();
  const { section = "" } = useParams();
  const { data: user } = useCurrentUser();
  if (!SECTIONS.includes(section as Section)) return <Navigate to="/admin/paperless" replace />;
  if (user?.role !== "admin") {
    return <p className="text-sm text-slate-700">{t("admin.onlyAdmins")}</p>;
  }
  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold text-slate-900">{t("admin.title")}</h1>
      <nav aria-label={t("admin.sections")} className="flex flex-wrap gap-2">
        {SECTIONS.map((name) => (
          <NavLink key={name} to={`/admin/${name}`} className={tabClass}>
            {t(`admin.tabs.${name}`)}
          </NavLink>
        ))}
      </nav>
      {section === "paperless" && (
        <>
          <AdminInstances />
          <AdminDefaultTag />
        </>
      )}
      {section === "invoices" && (
        <>
          <AdminInvoices />
          <AdminTaskSettings />
        </>
      )}
      {section === "ai-providers" && <AIProvidersPage />}
      {section === "users" && <AdminUsers />}
    </div>
  );
}
