import React from "react";
import { Navigate } from "react-router-dom";
import { useAuth } from "@/lib/auth";
import type { PermCode } from "@/lib/permissions";

interface PermissionGateProps {
  perm?: PermCode | PermCode[];
  fallback?: React.ReactNode;
  children: React.ReactNode;
}

export function PermissionGate({ perm, fallback = null, children }: PermissionGateProps) {
  const { can } = useAuth();
  if (!can(perm)) {
    return <>{fallback}</>;
  }
  return <>{children}</>;
}

export function RequirePermission({
  perm,
  children,
}: {
  perm?: PermCode | PermCode[];
  children: React.ReactNode;
}) {
  const { user, loading, can } = useAuth();
  if (loading) {
    return (
      <div className="min-h-[40vh] flex items-center justify-center text-[var(--text-muted)] text-sm">
        正在校验权限...
      </div>
    );
  }
  if (!user) {
    return <Navigate to="/login" replace />;
  }
  if (!can(perm)) {
    return <Navigate to="/" replace />;
  }
  return <>{children}</>;
}
