import type { RouteObject } from "react-router";

import { AppLayout } from "@/components/AppLayout";
import { RequireAuth } from "@/components/RequireAuth";
import { ApiKeysPage } from "@/pages/ApiKeysPage";
import { DocumentPage } from "@/pages/DocumentPage";
import { DocumentsPage } from "@/pages/DocumentsPage";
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
            <DocumentsPage />
          </RequireAuth>
        ),
      },
      {
        path: "/documents/:id",
        element: (
          <RequireAuth>
            <DocumentPage />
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
