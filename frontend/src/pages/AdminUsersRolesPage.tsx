import React, { useCallback, useEffect, useState } from "react";
import { KeyRound, Plus, Power, ShieldCheck, Trash2, UserPlus, Users } from "lucide-react";
import { useConfirm } from "@/components/ConfirmDialog";
import { GlassCard } from "@/components/GlassCard";
import { Modal } from "@/components/Modal";
import { PasswordInput } from "@/components/PasswordInput";
import { PermissionGate } from "@/components/PermissionGate";
import { StatusBadge } from "@/components/StatusBadge";
import { UserAvatar } from "@/components/UserAvatar";
import { useToast } from "@/components/Toast";
import { api, unwrapList } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatDateTime } from "@/lib/format";
import { PERMISSION_MODULE_LABELS, PERMS } from "@/lib/permissions";
import type { BrandItem, PermissionDef, RoleRecord, UserRecord } from "@/types/api";

export function AdminUsersRolesPage() {
  const { showToast } = useToast();
  const confirm = useConfirm();
  const { user: currentUser } = useAuth();
  const [tab, setTab] = useState<"users" | "roles">("users");

  const [users, setUsers] = useState<UserRecord[]>([]);
  const [roles, setRoles] = useState<RoleRecord[]>([]);
  const [permissions, setPermissions] = useState<PermissionDef[]>([]);
  const [brands, setBrands] = useState<BrandItem[]>([]);
  const [loading, setLoading] = useState(true);

  // Create / Edit user modal
  const [userModalOpen, setUserModalOpen] = useState(false);
  const [editingUser, setEditingUser] = useState<UserRecord | null>(null);
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [userActive, setUserActive] = useState(true);
  const [selectedRoleCodes, setSelectedRoleCodes] = useState<string[]>(["operation_specialist"]);
  const [selectedBrandIds, setSelectedBrandIds] = useState<number[]>([]);
  const [savingUser, setSavingUser] = useState(false);
  const [rowBusyId, setRowBusyId] = useState<number | null>(null);

  // Role modal
  const [roleModalOpen, setRoleModalOpen] = useState(false);
  const [editingRole, setEditingRole] = useState<RoleRecord | null>(null);
  const [roleCode, setRoleCode] = useState("");
  const [roleName, setRoleName] = useState("");
  const [roleDesc, setRoleDesc] = useState("");
  const [selectedPerms, setSelectedPerms] = useState<string[]>([]);
  const [savingRole, setSavingRole] = useState(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [uRes, rRes, pRes, bRes] = await Promise.all([
        api.get<UserRecord[] | { items: UserRecord[]; total: number }>("/api/v1/rbac/users"),
        api.get<RoleRecord[] | { items: RoleRecord[]; total: number }>("/api/v1/rbac/roles"),
        api.get<PermissionDef[] | { items: PermissionDef[]; total: number }>(
          "/api/v1/rbac/permissions"
        ),
        api
          .get<BrandItem[] | { items: BrandItem[]; total: number }>("/api/v1/brands")
          .catch(() => [] as BrandItem[]),
      ]);
      setUsers(unwrapList(uRes).items);
      setRoles(unwrapList(rRes).items);
      setPermissions(unwrapList(pRes).items);
      setBrands(unwrapList(bRes).items);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "加载用户与角色失败", "error");
    } finally {
      setLoading(false);
    }
  }, [showToast]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const openCreateUser = () => {
    setEditingUser(null);
    setUsername("");
    setDisplayName("");
    setPassword("");
    setUserActive(true);
    setSelectedRoleCodes(["operation_specialist"]);
    setSelectedBrandIds(brands.length === 1 ? [brands[0].id] : []);
    setUserModalOpen(true);
  };

  const openEditUser = (u: UserRecord) => {
    setEditingUser(u);
    setUsername(u.username);
    setDisplayName(u.display_name);
    setPassword("");
    setUserActive(u.is_active);
    setSelectedRoleCodes(u.roles || []);
    setSelectedBrandIds(
      u.brand_ids && u.brand_ids.length > 0
        ? u.brand_ids
        : (u.brands || []).map((b) => b.id)
    );
    setUserModalOpen(true);
  };

  const toggleRoleCode = (code: string) => {
    setSelectedRoleCodes((prev) =>
      prev.includes(code) ? prev.filter((c) => c !== code) : [...prev, code]
    );
  };

  const toggleBrandId = (brandId: number) => {
    setSelectedBrandIds((prev) =>
      prev.includes(brandId) ? prev.filter((id) => id !== brandId) : [...prev, brandId]
    );
  };

  const handleSaveUser = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingUser(true);
    try {
      const roleIds = roles
        .filter((r) => selectedRoleCodes.includes(r.code))
        .map((r) => r.id);

      if (editingUser) {
        const patchPayload: Record<string, unknown> = {
          display_name: displayName.trim() || undefined,
          role_codes: selectedRoleCodes,
          role_ids: roleIds,
          brand_ids: selectedBrandIds,
        };
        if (userActive !== editingUser.is_active) {
          patchPayload.is_active = userActive;
        }
        if (password.trim()) {
          patchPayload.password = password.trim();
        }
        await api.patch(`/api/v1/rbac/users/${editingUser.id}`, patchPayload);
        showToast("用户信息已更新", "success");
      } else {
        if (!username.trim()) {
          showToast("请填写登录用户名", "warning");
          setSavingUser(false);
          return;
        }
        const createPayload: Record<string, unknown> = {
          username: username.trim(),
          display_name: displayName.trim() || username.trim(),
          is_active: userActive,
          role_codes: selectedRoleCodes,
          role_ids: roleIds,
          brand_ids: selectedBrandIds,
        };
        if (password.trim()) {
          createPayload.password = password.trim();
        }
        await api.post("/api/v1/rbac/users", createPayload);
        showToast("已创建运营账号", "success");
      }
      setUserModalOpen(false);
      await loadAll();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存用户失败", "error");
    } finally {
      setSavingUser(false);
    }
  };

  const handleToggleUserActive = async (u: UserRecord) => {
    if (u.id === currentUser?.id && u.is_active) {
      showToast("不能停用当前登录账号", "warning");
      return;
    }
    setRowBusyId(u.id);
    try {
      await api.patch(`/api/v1/rbac/users/${u.id}`, { is_active: !u.is_active });
      showToast(`已${u.is_active ? "停用" : "启用"}用户「${u.display_name || u.username}」`, "success");
      await loadAll();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "切换用户状态失败", "error");
    } finally {
      setRowBusyId(null);
    }
  };

  const handleDeleteUser = async (u: UserRecord) => {
    if (u.id === currentUser?.id) {
      showToast("不能删除当前登录账号", "warning");
      return;
    }
    const ok = await confirm({
      title: "删除用户确认",
      message: `确定要删除用户「${u.display_name || u.username}」(${u.username}) 吗？删除后该账号将禁止登录并从用户列表中移除。`,
      confirmText: "确认删除",
      tone: "danger",
    });
    if (!ok) {
      return;
    }
    setRowBusyId(u.id);
    try {
      await api.delete(`/api/v1/rbac/users/${u.id}`);
      showToast("用户已删除", "success");
      await loadAll();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "删除用户失败", "error");
    } finally {
      setRowBusyId(null);
    }
  };

  const openCreateRole = () => {
    setEditingRole(null);
    setRoleCode("");
    setRoleName("");
    setRoleDesc("");
    setSelectedPerms([PERMS.LIVE_READ, PERMS.MATERIAL_READ, PERMS.ORDER_READ]);
    setRoleModalOpen(true);
  };

  const openEditRole = (r: RoleRecord) => {
    setEditingRole(r);
    setRoleCode(r.code);
    setRoleName(r.name);
    setRoleDesc(r.description || "");
    setSelectedPerms(r.permissions || []);
    setRoleModalOpen(true);
  };

  const togglePermCode = (code: string) => {
    setSelectedPerms((prev) =>
      prev.includes(code) ? prev.filter((c) => c !== code) : [...prev, code]
    );
  };

  const handleSaveRole = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingRole(true);
    try {
      if (editingRole) {
        await api.patch(`/api/v1/rbac/roles/${editingRole.id}`, {
          name: roleName.trim() || undefined,
          description: roleDesc.trim() || null,
          permission_codes: selectedPerms,
        });
        showToast("角色权限已更新", "success");
      } else {
        if (!roleCode.trim() || !roleName.trim()) {
          showToast("请填写角色编码与名称", "warning");
          setSavingRole(false);
          return;
        }
        await api.post("/api/v1/rbac/roles", {
          code: roleCode.trim(),
          name: roleName.trim(),
          description: roleDesc.trim() || null,
          permission_codes: selectedPerms,
        });
        showToast("已创建新角色", "success");
      }
      setRoleModalOpen(false);
      await loadAll();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存角色失败", "error");
    } finally {
      setSavingRole(false);
    }
  };

  const permsByModule = permissions.reduce<Record<string, PermissionDef[]>>((acc, p) => {
    const mod = p.module || "other";
    if (!acc[mod]) acc[mod] = [];
    acc[mod].push(p);
    return acc;
  }, {});

  const resolveUserBrands = (u: UserRecord) => {
    if (u.brands && u.brands.length > 0) return u.brands;
    if (u.brand_ids && u.brand_ids.length > 0) {
      return brands.filter((b) => u.brand_ids?.includes(b.id));
    }
    return [];
  };

  const resolveRoleName = (code: string) => {
    return roles.find((r) => r.code === code)?.name || code;
  };

  return (
    <div className="space-y-6">
      <div
        data-tour="users-header"
        className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4"
      >
        <div>
          <h1 className="text-2xl font-extrabold text-[var(--text-main)]">
            用户与权限管理
          </h1>
        </div>

        <div data-tour="users-tabs" className="flex items-center gap-2">
          <div className="flex p-1 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)]">
            <button
              type="button"
              onClick={() => setTab("users")}
              className={`px-3.5 py-1.5 rounded-lg text-xs font-semibold flex items-center gap-1.5 transition-colors cursor-pointer ${
                tab === "users"
                  ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] shadow-sm"
                  : "text-[var(--text-muted)] hover:text-[var(--text-main)]"
              }`}
            >
              <Users className="w-3.5 h-3.5" />
              用户列表
            </button>
            <button
              type="button"
              onClick={() => setTab("roles")}
              className={`px-3.5 py-1.5 rounded-lg text-xs font-semibold flex items-center gap-1.5 transition-colors cursor-pointer ${
                tab === "roles"
                  ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] shadow-sm"
                  : "text-[var(--text-muted)] hover:text-[var(--text-main)]"
              }`}
            >
              <ShieldCheck className="w-3.5 h-3.5" />
              角色权限矩阵
            </button>
          </div>
          {tab === "users" ? (
            <PermissionGate perm={PERMS.RBAC_CREATE}>
              <button
                type="button"
                onClick={openCreateUser}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-xs font-semibold cursor-pointer"
              >
                <UserPlus className="w-4 h-4" />
                新增用户
              </button>
            </PermissionGate>
          ) : (
            <PermissionGate perm={PERMS.RBAC_CREATE}>
              <button
                type="button"
                onClick={openCreateRole}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-xs font-semibold cursor-pointer"
              >
                <Plus className="w-4 h-4" />
                新建角色
              </button>
            </PermissionGate>
          )}
        </div>
      </div>

      <div data-tour="users-content">
      {tab === "users" ? (
        <GlassCard className="overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="theme-table-head text-xs">
                  <th className="py-3.5 px-4 font-semibold">用户名</th>
                  <th className="py-3.5 px-4 font-semibold">用户昵称</th>
                  <th className="py-3.5 px-4 font-semibold">分配角色</th>
                  <th className="py-3.5 px-4 font-semibold">所属品牌</th>
                  <th className="py-3.5 px-4 font-semibold">状态</th>
                  <th className="py-3.5 px-4 font-semibold">最近登录</th>
                  <th className="py-3.5 px-4 font-semibold text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)] text-sm">
                {loading && users.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="py-10 text-center text-[var(--text-muted)]">
                      加载中...
                    </td>
                  </tr>
                ) : (
                  users.map((u) => {
                    const userBrands = resolveUserBrands(u);
                    const isUserSuper = u.roles?.includes("super_admin");
                    return (
                      <tr key={u.id} className="hover:bg-[var(--surface-hover)] transition-colors">
                        <td className="py-3.5 px-4 font-mono text-[var(--text-main)]">
                          {u.username}
                        </td>
                        <td className="py-3.5 px-4 text-[var(--text-secondary)]">
                          <div data-tour="users-tabs" className="flex items-center gap-2">
                            <UserAvatar
                              avatarUrl={u.avatar_url}
                              name={u.display_name || u.username}
                              size="xs"
                            />
                            <span>{u.display_name}</span>
                          </div>
                        </td>
                        <td className="py-3.5 px-4">
                          <div className="flex flex-wrap gap-1.5">
                            {u.roles.map((r) => (
                              <StatusBadge key={r} variant="amber">
                                {resolveRoleName(r)}
                              </StatusBadge>
                            ))}
                          </div>
                        </td>
                        <td className="py-3.5 px-4">
                          <div className="flex flex-wrap gap-1.5">
                            {userBrands.length > 0 ? (
                              userBrands.map((b) => (
                                <span
                                  key={b.id}
                                  className="inline-flex items-center gap-1.5 text-xs px-2 py-0.5 rounded-full border border-[var(--border-subtle)] bg-[var(--surface)] text-[var(--text-main)]"
                                >
                                  <span
                                    className="w-2 h-2 rounded-full shrink-0"
                                    style={{
                                      backgroundColor: b.accent_color || "var(--accent-1)",
                                    }}
                                  />
                                  {b.name}
                                </span>
                              ))
                            ) : isUserSuper ? (
                              <StatusBadge variant="sky">全部品牌(超管)</StatusBadge>
                            ) : (
                              <span className="text-xs text-[var(--text-muted)]">未分配</span>
                            )}
                          </div>
                        </td>
                        <td className="py-3.5 px-4">
                          <StatusBadge variant={u.is_active ? "emerald" : "rose"}>
                            {u.is_active ? "正常" : "已停用"}
                          </StatusBadge>
                        </td>
                        <td className="py-3.5 px-4 text-xs text-[var(--text-muted)]">
                          {formatDateTime(u.last_login_at)}
                        </td>
                        <td className="py-3.5 px-4 text-right whitespace-nowrap">
                          <div className="inline-flex items-center gap-1.5">
                            <PermissionGate perm={PERMS.RBAC_UPDATE}>
                              <button
                                type="button"
                                onClick={() => openEditUser(u)}
                                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs theme-btn-secondary cursor-pointer"
                              >
                                <KeyRound className="w-3.5 h-3.5" />
                                编辑
                              </button>
                            </PermissionGate>
                            {!isUserSuper &&
                              (u.is_active ? (
                                <PermissionGate perm={PERMS.RBAC_UPDATE}>
                                  <button
                                    type="button"
                                    disabled={rowBusyId === u.id || u.id === currentUser?.id}
                                    onClick={() => void handleToggleUserActive(u)}
                                    title={
                                      u.id === currentUser?.id ? "不能停用当前登录账号" : "停用该用户"
                                    }
                                    className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs border border-[var(--badge-amber-border)] bg-[var(--badge-amber-bg)] text-[var(--tone-amber-text)] hover:brightness-105 disabled:opacity-45 cursor-pointer"
                                  >
                                    <Power className="w-3.5 h-3.5" />
                                    停用
                                  </button>
                                </PermissionGate>
                              ) : (
                                <>
                                  <PermissionGate perm={PERMS.RBAC_UPDATE}>
                                    <button
                                      type="button"
                                      disabled={rowBusyId === u.id}
                                      onClick={() => void handleToggleUserActive(u)}
                                      className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs border border-[var(--badge-emerald-border)] bg-[var(--badge-emerald-bg)] text-[var(--tone-emerald-text)] hover:brightness-105 disabled:opacity-45 cursor-pointer"
                                    >
                                      <Power className="w-3.5 h-3.5" />
                                      启用
                                    </button>
                                  </PermissionGate>
                                  <PermissionGate perm={PERMS.RBAC_DELETE}>
                                    <button
                                      type="button"
                                      disabled={rowBusyId === u.id || u.id === currentUser?.id}
                                      onClick={() => void handleDeleteUser(u)}
                                      className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs border border-[var(--badge-rose-border)] bg-[var(--badge-rose-bg)] text-[var(--tone-rose-text)] hover:brightness-105 disabled:opacity-45 cursor-pointer"
                                    >
                                      <Trash2 className="w-3.5 h-3.5" />
                                      删除
                                    </button>
                                  </PermissionGate>
                                </>
                              ))}
                          </div>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </GlassCard>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
          {roles.map((r) => (
            <GlassCard key={r.id} className="p-5 flex flex-col justify-between gap-4">
              <div>
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <h3 className="text-base font-bold text-[var(--text-main)]">{r.name}</h3>
                    <div className="text-xs font-mono text-[var(--accent-1)]">{r.code}</div>
                  </div>
                  {r.is_system && <StatusBadge variant="sky">系统内置</StatusBadge>}
                </div>
                {r.description && (
                  <p className="text-xs text-[var(--text-muted)] mt-2">{r.description}</p>
                )}
                <div className="flex flex-wrap gap-1.5 mt-4">
                  {r.permissions.map((p) => {
                    const permObj = permissions.find((item) => item.code === p);
                    return (
                      <span
                        key={p}
                        title={p}
                        className="text-[11px] px-2 py-0.5 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-[var(--text-secondary)]"
                      >
                        {permObj?.name || p}
                      </span>
                    );
                  })}
                </div>
              </div>
              <PermissionGate perm={PERMS.RBAC_UPDATE}>
                <button
                  type="button"
                  onClick={() => openEditRole(r)}
                  className="w-full py-2 rounded-xl theme-btn-secondary text-xs font-semibold cursor-pointer"
                >
                  配置角色权限 ({r.permissions.length})
                </button>
              </PermissionGate>
            </GlassCard>
          ))}
        </div>
      )}
      </div>

      {/* User Modal */}
      <Modal
        open={userModalOpen}
        onClose={() => setUserModalOpen(false)}
        title={editingUser ? `编辑用户 · ${editingUser.username}` : "创建运营用户"}
      >
        <form onSubmit={handleSaveUser} className="space-y-4">
          {!editingUser && (
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                登录用户名 *
              </label>
              <input
                type="text"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
              />
            </div>
          )}
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">用户昵称</label>
            <input
              type="text"
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
            />
          </div>
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              {editingUser ? "重置密码（留空不修改）" : "初始密码（非必填）"}
            </label>
            <PasswordInput
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="new-password"
              placeholder={undefined}
            />
          </div>
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1.5">
              分配角色（超级管理员仅限唯一账号，不可分配给其他用户）
            </label>
            <div className="flex flex-wrap gap-2">
              {roles
                .filter((r) => {
                  const editingIsSuper = Boolean(editingUser?.roles?.includes("super_admin"));
                  return editingIsSuper ? true : r.code !== "super_admin";
                })
                .map((r) => {
                  const checked = selectedRoleCodes.includes(r.code);
                  const lockedSuper =
                    Boolean(editingUser?.roles?.includes("super_admin")) &&
                    r.code === "super_admin";
                  return (
                    <label
                      key={r.id}
                      className={`flex items-center gap-1.5 px-3 py-1.5 rounded-xl border text-xs transition-colors ${
                        lockedSuper ? "opacity-75 cursor-not-allowed" : "cursor-pointer"
                      } ${
                        checked
                          ? "badge-crimson"
                          : "bg-[var(--surface)] border-[var(--border-subtle)] text-[var(--text-muted)] hover:text-[var(--text-main)]"
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={lockedSuper}
                        onChange={() => toggleRoleCode(r.code)}
                        className="accent-[var(--accent-1)]"
                      />
                      {r.name} ({r.code})
                    </label>
                  );
                })}
            </div>
          </div>

          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1.5">
              所属品牌（多品牌数据隔离，super_admin 默认拥有全部品牌权限）
            </label>
            {brands.length === 0 ? (
              <div className="text-xs text-[var(--text-muted)] px-3 py-2 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)]">
                暂无可选品牌，请先在「品牌与商品」中添加品牌
              </div>
            ) : (
              <div className="flex flex-wrap gap-2">
                {brands.map((b) => {
                  const checked = selectedBrandIds.includes(b.id);
                  return (
                    <label
                      key={b.id}
                      className={`flex items-center gap-1.5 px-3 py-1.5 rounded-xl border text-xs cursor-pointer transition-colors ${
                        checked
                          ? "badge-sky"
                          : "bg-[var(--surface)] border-[var(--border-subtle)] text-[var(--text-muted)] hover:text-[var(--text-main)]"
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleBrandId(b.id)}
                        className="accent-[var(--accent-1)]"
                      />
                      <span
                        className="w-2.5 h-2.5 rounded-full shrink-0"
                        style={{ backgroundColor: b.accent_color || "var(--accent-1)" }}
                      />
                      <span>{b.name}</span>
                      {!b.is_active && (
                        <span className="text-[10px] opacity-70">(停用)</span>
                      )}
                    </label>
                  );
                })}
              </div>
            )}
          </div>

          <label
            className={`flex items-center gap-2 text-sm text-[var(--text-main)] ${
              editingUser?.roles?.includes("super_admin")
                ? "opacity-75 cursor-not-allowed"
                : "cursor-pointer"
            }`}
          >
            <input
              type="checkbox"
              checked={userActive}
              disabled={Boolean(editingUser?.roles?.includes("super_admin"))}
              onChange={(e) => setUserActive(e.target.checked)}
              className="accent-[var(--accent-1)]"
            />
            允许该账号登录系统
          </label>
          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={() => setUserModalOpen(false)}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={savingUser}
              className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-60 cursor-pointer"
            >
              {savingUser ? "保存中..." : "保存用户"}
            </button>
          </div>
        </form>
      </Modal>

      {/* Role Modal */}
      <Modal
        open={roleModalOpen}
        onClose={() => setRoleModalOpen(false)}
        title={editingRole ? `配置角色权限 · ${editingRole.name}` : "新建系统角色"}
        maxWidthClass="max-w-2xl"
      >
        <form onSubmit={handleSaveRole} className="space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            {!editingRole && (
              <div>
                <label className="block text-xs text-[var(--text-muted)] mb-1">
                  角色编码 *
                </label>
                <input
                  type="text"
                  value={roleCode}
                  onChange={(e) => setRoleCode(e.target.value)}
                  placeholder="如 ops_lead"
                  className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
                />
              </div>
            )}
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                角色名称 *
              </label>
              <input
                type="text"
                value={roleName}
                onChange={(e) => setRoleName(e.target.value)}
                className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
              />
            </div>
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">描述</label>
              <input
                type="text"
                value={roleDesc}
                onChange={(e) => setRoleDesc(e.target.value)}
                className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
              />
            </div>
          </div>

          <div className="space-y-3 max-h-80 overflow-y-auto pr-1">
            {Object.entries(permsByModule).map(([mod, list]) => {
              const modCodes = list.map((p) => p.code);
              const allChecked = modCodes.every((c) => selectedPerms.includes(c));
              return (
                <div
                  key={mod}
                  className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-3 space-y-2"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="text-xs font-bold text-[var(--accent-1)]">
                      {PERMISSION_MODULE_LABELS[mod] || mod}
                    </div>
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedPerms((prev) =>
                          allChecked
                            ? prev.filter((c) => !modCodes.includes(c))
                            : Array.from(new Set([...prev, ...modCodes]))
                        );
                      }}
                      className="text-[11px] px-2 py-0.5 rounded border border-[var(--border-subtle)] bg-[var(--surface)] text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer"
                    >
                      {allChecked ? "清空本模块" : "全选本模块"}
                    </button>
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    {list.map((p) => (
                      <label
                        key={p.code}
                        className="flex items-center gap-2 text-xs text-[var(--text-main)] cursor-pointer"
                      >
                        <input
                          type="checkbox"
                          checked={selectedPerms.includes(p.code)}
                          onChange={() => togglePermCode(p.code)}
                          className="accent-[var(--accent-1)]"
                        />
                        <span>{p.name}</span>
                        <span className="text-[10px] font-mono text-[var(--text-muted)]">
                          ({p.code})
                        </span>
                      </label>
                    ))}
                  </div>
                </div>
              );
            })}
          </div>

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={() => setRoleModalOpen(false)}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={savingRole}
              className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-60 cursor-pointer"
            >
              {savingRole ? "保存中..." : "保存权限"}
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
