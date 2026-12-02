import type { RouteObject } from "react-router";

import { AppLayout } from "@/components/AppLayout";
import { RequireAuth } from "@/components/RequireAuth";
import { ApiKeysPage } from "@/pages/ApiKeysPage";
import { HomePage } from "@/pages/HomePage";
import { LoginPage } from "@/pages/LoginPage";

export const routes: RouteObject[] = [
  {
    element: <AppLayout />,
    children: [
      { path: "/login", element: <LoginPage /> },
      {
        path: "/",
        element: (
          <RequireAuth>
            <HomePage />
          </RequireAuth>
        ),
      },
      {
        path: "/api-keys",
        element: (
          <RequireAuth>
            <ApiKeysPage />
          </RequireAuth>
        ),
      },
      { path: "*", element: <RequireAuth>{null}</RequireAuth> },
    ],
  },
];
