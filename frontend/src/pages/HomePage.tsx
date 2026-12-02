import { useTranslation } from "react-i18next";

import { useCurrentUser } from "@/api/queries";
import { Card, CardTitle } from "@/components/ui/card";

export function HomePage() {
  const { t } = useTranslation();
  const { data: user } = useCurrentUser();
  if (!user) return null;
  return (
    <Card>
      <CardTitle>{t("home.title")}</CardTitle>
      <p className="mt-4 text-slate-800">{t("home.signedInAs", { name: user.display_name })}</p>
      <p className="mt-1 text-sm text-slate-600">
        {t("home.role", { role: t(`home.roles.${user.role}`) })}
      </p>
      <p className="mt-6 text-sm text-slate-600">{t("home.nextSteps")}</p>
    </Card>
  );
}
