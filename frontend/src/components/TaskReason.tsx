import { useTranslation } from "react-i18next";

/** Why the AI marked the document as a task (0.6.0); the user still checks it before export. */
export function TaskReason({ reason }: { reason: string | null | undefined }) {
  const { t } = useTranslation();
  return (
    <p>
      <span className="font-medium">{t("metadata.suggest.task")}</span>
      {reason && <span>. {t("metadata.suggest.taskReason", { reason })}</span>}
    </p>
  );
}
