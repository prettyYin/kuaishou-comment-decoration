import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import { api, getStoredToken, setStoredToken } from "@/lib/api";
import { hasPermission, type PermCode } from "@/lib/permissions";
import type { LoginResponse, UserProfile } from "@/types/api";

interface AuthContextValue {
  user: UserProfile | null;
  loading: boolean;
  isPureViewer: boolean;
  login: (username: string, password: string) => Promise<UserProfile>;
  logout: () => void;
  refreshMe: () => Promise<void>;
  refreshUser: () => Promise<void>;
  changePassword: (newPassword: string, oldPassword?: string) => Promise<UserProfile>;
  updateProfile: (displayName: string) => Promise<UserProfile>;
  uploadAvatar: (file: File) => Promise<UserProfile>;
  deleteAvatar: () => Promise<UserProfile>;
  dismissPasswordReset: () => Promise<UserProfile>;
  can: (perm?: PermCode | PermCode[]) => boolean;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<UserProfile | null>(null);
  const [loading, setLoading] = useState<boolean>(true);

  const refreshMe = useCallback(async () => {
    const token = getStoredToken();
    if (!token) {
      setUser(null);
      setLoading(false);
      return;
    }
    try {
      const me = await api.get<UserProfile>("/api/v1/auth/me");
      setUser(me);
    } catch {
      setStoredToken(null);
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshMe();
  }, [refreshMe]);

  useEffect(() => {
    const handler = () => {
      setUser(null);
      setLoading(false);
    };
    window.addEventListener("auth:unauthorized", handler);
    return () => window.removeEventListener("auth:unauthorized", handler);
  }, []);

  const login = useCallback(async (username: string, password: string) => {
    const res = await api.post<LoginResponse>("/api/v1/auth/login", { username, password });
    setStoredToken(res.access_token);
    if (res.user) {
      setUser(res.user);
      return res.user;
    }
    const me = await api.get<UserProfile>("/api/v1/auth/me");
    setUser(me);
    return me;
  }, []);

  const logout = useCallback(() => {
    setStoredToken(null);
    setUser(null);
  }, []);

  const changePassword = useCallback(async (newPassword: string, oldPassword?: string) => {
    const payload: { new_password: string; old_password?: string } = {
      new_password: newPassword,
    };
    if (oldPassword !== undefined && oldPassword !== "") {
      payload.old_password = oldPassword;
    }
    const updated = await api.post<UserProfile>("/api/v1/auth/change-password", payload);
    setUser(updated);
    return updated;
  }, []);

  const updateProfile = useCallback(async (displayName: string) => {
    const updated = await api.patch<UserProfile>("/api/v1/auth/me", {
      display_name: displayName,
    });
    setUser(updated);
    return updated;
  }, []);

  const uploadAvatar = useCallback(async (file: File) => {
    const formData = new FormData();
    formData.append("file", file);
    const updated = await api.upload<UserProfile>("/api/v1/auth/me/avatar", formData);
    setUser(updated);
    return updated;
  }, []);

  const deleteAvatar = useCallback(async () => {
    const updated = await api.delete<UserProfile>("/api/v1/auth/me/avatar");
    setUser(updated);
    return updated;
  }, []);

  const dismissPasswordReset = useCallback(async () => {
    const updated = await api.post<UserProfile>("/api/v1/auth/dismiss-password-reset", {});
    setUser(updated);
    return updated;
  }, []);

  const isPureViewer = Boolean(
    user && user.roles && user.roles.length > 0 && user.roles.every((r) => r === "viewer")
  );

  const can = useCallback(
    (perm?: PermCode | PermCode[]) => {
      if (!user) return false;
      if (user.roles?.includes("super_admin")) return true;
      return hasPermission(user.permissions, perm);
    },
    [user]
  );

  return (
    <AuthContext.Provider
      value={{
        user,
        loading,
        isPureViewer,
        login,
        logout,
        refreshMe,
        refreshUser: refreshMe,
        changePassword,
        updateProfile,
        uploadAvatar,
        deleteAvatar,
        dismissPasswordReset,
        can,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return ctx;
}
