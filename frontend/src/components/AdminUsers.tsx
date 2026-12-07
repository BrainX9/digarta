import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { adminUsersQueryKey, setAutomationAllowed, useAdminUsers } from "@/api/automations";
import { Card } from "@/components/ui/card";

/** Accounts and the "automation allowed" switch (0.7.0, ADR-0019). Accounts themselves are
 * created on the command line; admins never see other users' rules or documents here. */
export function AdminUsers() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const users = useAdminUsers();
  const [busy, setBusy] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  async function toggle(userId: string, allowed: boolean) {
    setBusy(userId);
    setFailed(!(await setAutomationAllowed(userId, allowed)));
    setBusy(null);
    await queryClient.invalidateQueries({ queryKey: adminUsersQueryKey });
  }

  return (
    <Card aria-labelledby="admin-users">
      <h2 id="admin-users" className="text-lg font-semibold text-slate-900">
        {t("adminUsers.title")}
      </h2>
      <p className="mt-2 text-sm text-slate-700">{t("adminUsers.intro")}</p>
      {users.isError && (
        <p role="alert" className="mt-3 text-sm text-red-800">
          {t("adminUsers.loadError")}
        </p>
      )}
      {failed && (
        <p role="alert" className="mt-3 text-sm text-red-800">
          {t("adminUsers.error")}
        </p>
      )}
      {users.data && (
        <div className="mt-3 overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-200 text-slate-600">
              <tr>
                <th scope="col" className="py-2 pr-4 font-medium">
                  {t("adminUsers.user")}
                </th>
                <th scope="col" className="py-2 pr-4 font-medium">
                  {t("adminUsers.role")}
                </th>
                <th scope="col" className="py-2 font-medium">
                  {t("adminUsers.automation")}
                </th>
              </tr>
            </thead>
            <tbody>
              {users.data.map((user) => (
                <tr key={user.id} className="border-b border-slate-100">
                  <td className="py-2 pr-4">
                    {user.display_name || user.username}
                    {!user.is_active && (
                      <span className="ml-2 text-xs text-slate-600">
                        {t("adminUsers.inactive")}
                      </span>
                    )}
                  </td>
                  <td className="py-2 pr-4">{t(`adminUsers.roles.${user.role}`)}</td>
                  <td className="py-2">
                    <label className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        className="h-4 w-4"
                        checked={user.automation_allowed}
                        disabled={busy !== null}
                        onChange={(event) => void toggle(user.id, event.target.checked)}
                      />
                      <span className="sr-only">
                        {t("adminUsers.automationFor", {
                          name: user.display_name || user.username,
                        })}
                      </span>
                    </label>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
