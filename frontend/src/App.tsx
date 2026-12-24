import React from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { ConfirmProvider } from "@/components/ConfirmDialog";
import { ClipUploadQueue } from "@/components/ClipUploadQueue";
import { Layout } from "@/components/Layout";
import { RequirePermission } from "@/components/PermissionGate";
import { ToastProvider } from "@/components/Toast";
import { AuthProvider, useAuth } from "@/lib/auth";
import { PERMS, SYSTEM_ANY_READ_PERMS } from "@/lib/permissions";
import { ThemeProvider } from "@/lib/theme";
import { AdminUsersRolesPage } from "@/pages/AdminUsersRolesPage";
import { AuditLogsPage } from "@/pages/AuditLogsPage";
import { BrandsSpuPage } from "@/pages/BrandsSpuPage";
import { CommentLibraryPage } from "@/pages/CommentLibraryPage";
import { ClipSourcesPage } from "@/pages/ClipSourcesPage";
import { ClipLibraryPage } from "@/pages/ClipLibraryPage";
import { ClipRemixPage } from "@/pages/ClipRemixPage";
import { ClipOutputsPage } from "@/pages/ClipOutputsPage";
import { PrecheckPage } from "@/pages/PrecheckPage";
import { ClipReviewPage } from "@/pages/ClipReviewPage";
import { CreatorVisibilityPage } from "@/pages/CreatorVisibilityPage";
import { DashboardPage } from "@/pages/DashboardPage";
import { FeishuGroupsPage } from "@/pages/FeishuGroupsPage";
import { LiveMonitorPage } from "@/pages/LiveMonitorPage";
import { LoginPage } from "@/pages/LoginPage";
import { MaterialsLedgerPage } from "@/pages/MaterialsLedgerPage";
import { SystemSettingsPage } from "@/pages/SystemSettingsPage";

function RequireAuth({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth();
  const location = useLocation();
  if (loading) {
    return (
      <div className="min-h-screen bg-[var(--bg-primary)] flex items-center justify-center text-sm text-[var(--text-muted)]">
        正在加载红脉工坊...
      </div>
    );
  }
  if (!user) {
    const destination = location.pathname === "/clip-lab/precheck" ? location.pathname + location.search : location.pathname;
    return <Navigate to="/login" replace state={{ clipLab: destination }} />;
  }
  return <>{children}</>;
}

function ClipReviewRoute() {
  const { can } = useAuth();
  return can(PERMS.CLIP_LAB_IMPORT) || can(PERMS.CLIP_LAB_ANNOTATE)
    ? <ClipReviewPage /> : <Navigate to="/clip-lab/library" replace />;
}

export function App() {
  return (
    <ThemeProvider>
      <ToastProvider>
        <ConfirmProvider>
          <AuthProvider>
          <BrowserRouter>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route
                path="/"
                element={
                  <RequireAuth>
                    <ClipUploadQueue><Layout /></ClipUploadQueue>
                  </RequireAuth>
                }
              >
                <Route index element={<DashboardPage />} />
                <Route path="clip-lab/precheck" element={
                  <RequirePermission perm={PERMS.CLIP_LAB_READ}><PrecheckPage /></RequirePermission>
                } />
                <Route path="clip-lab" element={<Navigate to="/clip-lab/sources" replace />} />
                <Route path="clip-lab/sources" element={
                  <RequirePermission perm={PERMS.CLIP_LAB_READ}><ClipSourcesPage /></RequirePermission>
                } />
                <Route path="clip-lab/library" element={
                  <RequirePermission perm={PERMS.CLIP_LAB_READ}><ClipLibraryPage /></RequirePermission>
                } />
                <Route path="clip-lab/review/:sourceId" element={
                  <RequirePermission perm={PERMS.CLIP_LAB_READ}><ClipReviewRoute /></RequirePermission>
                } />
                <Route path="clip-lab/outputs" element={
                  <RequirePermission perm={PERMS.CLIP_LAB_READ}><ClipOutputsPage /></RequirePermission>
                } />
                <Route path="clip-lab/remix/:sourceId/:jobId?" element={
                  <RequirePermission perm={PERMS.CLIP_LAB_READ}><ClipRemixPage /></RequirePermission>
                } />
                <Route
                  path="live"
                  element={
                    <RequirePermission perm={PERMS.LIVE_READ}>
                      <LiveMonitorPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="feishu"
                  element={
                    <RequirePermission perm={PERMS.FEISHU_READ}>
                      <FeishuGroupsPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="materials"
                  element={
                    <RequirePermission
                      perm={[PERMS.MATERIAL_READ, PERMS.ORDER_READ, PERMS.AUTOMATION_READ]}
                    >
                      <MaterialsLedgerPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="comments"
                  element={
                    <RequirePermission perm={PERMS.COMMENT_READ}>
                      <CommentLibraryPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="visibility"
                  element={
                    <RequirePermission perm={PERMS.VISIBILITY_READ}>
                      <CreatorVisibilityPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="admin/brands"
                  element={
                    <RequirePermission perm={PERMS.BRAND_READ}>
                      <BrandsSpuPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="admin/users"
                  element={
                    <RequirePermission perm={PERMS.RBAC_READ}>
                      <AdminUsersRolesPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="admin/audit"
                  element={
                    <RequirePermission perm={PERMS.AUDIT_READ}>
                      <AuditLogsPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="admin/settings"
                  element={
                    <RequirePermission perm={SYSTEM_ANY_READ_PERMS}>
                      <SystemSettingsPage />
                    </RequirePermission>
                  }
                />
                <Route path="*" element={<Navigate to="/" replace />} />
              </Route>
            </Routes>
          </BrowserRouter>
        </AuthProvider>
        </ConfirmProvider>
      </ToastProvider>
    </ThemeProvider>
  );
}

export default App;
