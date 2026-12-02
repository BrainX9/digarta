import { useTranslation } from "react-i18next";

import type { DocumentState } from "@/api/client";
import { cn } from "@/lib/utils";

function tone(state: DocumentState): string {
  switch (state) {
    case "FAILED":
      return "bg-red-100 text-red-900";
    case "COMPLETED":
      return "bg-green-100 text-green-900";
    case "REVIEW_REQUIRED":
    case "APPROVED":
      return "bg-amber-100 text-amber-900";
    case "DISCARDED":
      return "bg-slate-200 text-slate-700";
    default:
      return "bg-blue-100 text-blue-900";
  }
}

export function StateBadge({ state }: { state: DocumentState }) {
  const { t } = useTranslation();
  return (
    <span
      className={cn("inline-block rounded-full px-2.5 py-0.5 text-xs font-medium", tone(state))}
    >
      {t(`documents.states.${state}`)}
    </span>
  );
}
