import { useTranslation } from "react-i18next";

import { useCurrentUser, useInstanceMeta, useUpdateStatus } from "@/api/queries";
import { containerClass } from "@/lib/layout";

/** Version and link to the source code of this instance (FR-55, AGPL-3.0 §13). */
export function Footer({ wide = false }: { wide?: boolean }) {
  const { t } = useTranslation();
  const { data } = useInstanceMeta();
  const { data: user } = useCurrentUser();
  const { data: update } = useUpdateStatus(user?.role === "admin");
  return (
    <footer className="border-t border-slate-200 px-4 py-4 text-sm text-slate-600 sm:px-6">
      <div
        className={`mx-auto flex ${containerClass(wide)} flex-wrap items-center gap-x-4 gap-y-1`}
      >
        <span>{t("app.name")}</span>
        {data && (
          <>
            <span>{t("footer.version", { version: data.version })}</span>
            <a
              className="text-blue-900 underline hover:text-blue-700"
              href={data.source_url}
              rel="noopener noreferrer"
              target="_blank"
            >
              {t("footer.source")}
            </a>
          </>
        )}
        {update?.update_available && update.release_url && (
          <a
            className="font-medium text-amber-900 underline hover:text-amber-800"
            href={update.release_url}
            rel="noopener noreferrer"
            target="_blank"
          >
            {t("footer.update", { version: update.latest })}
          </a>
        )}
      </div>
    </footer>
  );
}
