import { useTranslation } from "react-i18next";

import { useCurrentUser } from "@/api/queries";
import { DocumentTable } from "@/components/DocumentTable";
import { UploadDropzone } from "@/components/UploadDropzone";
import { Card, CardTitle } from "@/components/ui/card";

export function DocumentsPage() {
  const { t } = useTranslation();
  const { data: user } = useCurrentUser();
  if (!user) return null;
  return (
    <div className="space-y-6">
      <Card>
        <CardTitle>{t("documents.title")}</CardTitle>
        <p className="mt-1 text-sm text-slate-600">
          {t("documents.signedInAs", { name: user.display_name || user.username })}
        </p>
        <h2 className="mt-6 mb-3 text-lg font-semibold text-slate-900">
          {t("documents.upload.title")}
        </h2>
        <UploadDropzone />
      </Card>
      <Card>
        <h2 className="text-lg font-semibold text-slate-900">{t("documents.list.title")}</h2>
        <DocumentTable />
      </Card>
    </div>
  );
}
