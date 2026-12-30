import type { RouteObject } from "react-router";

import { AppLayout, type RouteHandle } from "@/components/AppLayout";
import { RequireAuth } from "@/components/RequireAuth";
import { Navigate } from "react-router";

import { AdminPage } from "@/pages/AdminPage";
import { ApiKeysPage } from "@/pages/ApiKeysPage";
import { DocumentPage } from "@/pages/DocumentPage";
import { DocumentsPage } from "@/pages/DocumentsPage";
import { InvoiceEditPage } from "@/pages/InvoiceEditPage";
import { InvoicesPage } from "@/pages/InvoicesPage";
import { LoginPage } from "@/pages/LoginPage";
import { PaperlessPage } from "@/pages/PaperlessPage";
import { RulesPage } from "@/pages/RulesPage";
import { TaskDetailPage } from "@/pages/TaskDetailPage";
import { TasksPage } from "@/pages/TasksPage";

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
        path: "/tasks",
        handle: { wide: true } satisfies RouteHandle,
        element: (
          <RequireAuth>
            <TasksPage />
          </RequireAuth>
        ),
      },
      {
        path: "/tasks/:instanceId/:paperlessId",
        element: (
          <RequireAuth>
            <TaskDetailPage />
          </RequireAuth>
        ),
      },
      {
        path: "/rules/:tab?",
        element: (
          <RequireAuth>
            <RulesPage />
          </RequireAuth>
        ),
      },
      {
        path: "/invoices",
        handle: { wide: true } satisfies RouteHandle,
        element: (
          <RequireAuth>
            <InvoicesPage />
          </RequireAuth>
        ),
      },
      {
        path: "/invoices/:instanceId/:paperlessId",
        handle: { wide: true } satisfies RouteHandle,
        element: (
          <RequireAuth>
            <InvoiceEditPage />
          </RequireAuth>
        ),
      },
      {
        path: "/paperless",
        element: (
          <RequireAuth>
            <PaperlessPage />
          </RequireAuth>
        ),
      },
      {
        path: "/ai-providers",
        element: <Navigate to="/admin/ai-providers" replace />,
      },
      {
        path: "/admin/:section?",
        element: (
          <RequireAuth>
            <AdminPage />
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
