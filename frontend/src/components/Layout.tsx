import React, { useCallback, useEffect, useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { AnimatePresence, motion } from "framer-motion";
import {
  Activity,
  Bell,
  Compass,
  EyeOff,
  FileSearch,
  Layers,
  LayoutDashboard,
  Menu,
  MessageSquareText,
  Radio,
  ScanText,
  Scissors,
  Settings,
  ShieldCheck,
  Tags,
  X,
} from "lucide-react";
import { AuroraBackground } from "@/components/AuroraBackground";
import { ForcePasswordResetModal } from "@/components/ForcePasswordResetModal";
import { AnnouncementBell } from "@/components/AnnouncementBell";
import { NotificationBell } from "@/components/NotificationBell";
import { OnboardingTour } from "@/components/OnboardingTour";
import { ThemeSwitcher } from "@/components/ThemeSwitcher";
import { UserProfileMenu } from "@/components/UserProfileMenu";
import { useAuth } from "@/lib/auth";
import {
  hasSeenPageTour,
  markPageTourSeen,
  resolveTourKey,
} from "@/lib/onboardingSteps";
import { PERMS, SYSTEM_ANY_READ_PERMS, type PermCode } from "@/lib/permissions";

interface NavItem {
  to: string;
  label: string;
  icon: React.ReactNode;
  perm?: PermCode | PermCode[];
  section?: "main" | "admin";
}

const NAV_ITEMS: NavItem[] = [
  { to: "/", label: "总览看板", icon: <LayoutDashboard className="w-4 h-4" />, section: "main" },
  {
    to: "/live",
    label: "直播间监控",
    icon: <Radio className="w-4 h-4" />,
    perm: PERMS.LIVE_READ,
    section: "main",
  },
  {
    to: "/feishu",
    label: "飞书通知组",
    icon: <Bell className="w-4 h-4" />,
    perm: PERMS.FEISHU_READ,
    section: "main",
  },
  {
    to: "/materials",
    label: "素材与包装台账",
    icon: <Layers className="w-4 h-4" />,
    perm: [PERMS.MATERIAL_READ, PERMS.ORDER_READ, PERMS.AUTOMATION_READ],
    section: "main",
  },
  {
    to: "/clip-lab/sources",
    label: "剪辑工作台",
    icon: <Scissors className="w-4 h-4" />,
    perm: PERMS.CLIP_LAB_READ,
    section: "main",
  },
  {
    to: "/clip-lab/precheck",
    label: "预审修复",
    icon: <ScanText className="w-4 h-4" />,
    perm: PERMS.CLIP_LAB_READ,
    section: "main",
  },
  {
    to: "/comments",
    label: "包装内容库",
    icon: <MessageSquareText className="w-4 h-4" />,
    perm: PERMS.COMMENT_READ,
    section: "main",
  },
  {
    to: "/visibility",
    label: "视频可见性管理",
    icon: <EyeOff className="w-4 h-4" />,
    perm: PERMS.VISIBILITY_READ,
    section: "main",
  },
  {
    to: "/admin/brands",
    label: "品牌与商品",
    icon: <Tags className="w-4 h-4" />,
    perm: PERMS.BRAND_READ,
    section: "admin",
  },
  {
    to: "/admin/users",
    label: "用户与权限",
    icon: <ShieldCheck className="w-4 h-4" />,
    perm: PERMS.RBAC_READ,
    section: "admin",
  },
  {
    to: "/admin/audit",
    label: "操作审计日志",
    icon: <FileSearch className="w-4 h-4" />,
    perm: PERMS.AUDIT_READ,
    section: "admin",
  },
  {
    to: "/admin/settings",
    label: "系统与配置",
    icon: <Settings className="w-4 h-4" />,
    perm: SYSTEM_ANY_READ_PERMS,
    section: "admin",
  },
];

export function Layout() {
  const { user, isPureViewer, can } = useAuth();
  const location = useLocation();
  const [mobileOpen, setMobileOpen] = useState(false);

  const visibleMain = NAV_ITEMS.filter((n) => n.section === "main" && can(n.perm));
  const visibleAdmin = NAV_ITEMS.filter((n) => n.section === "admin" && can(n.perm));
  const mustResetPassword = Boolean(user?.must_change_password && !isPureViewer);

  const currentTourKey = resolveTourKey(location.pathname);
  const [tourOpen, setTourOpen] = useState(false);
  const [tourRunId, setTourRunId] = useState(0);

  useEffect(() => {
    setTourOpen(false);
    if (!user?.id || !currentTourKey || mustResetPassword) return;
    if (hasSeenPageTour(user.id, currentTourKey)) return;

    const timer = window.setTimeout(() => {
      setTourRunId((n) => n + 1);
      setTourOpen(true);
    }, 380);
    return () => window.clearTimeout(timer);
  }, [user?.id, currentTourKey, mustResetPassword]);

  const handleCloseTour = useCallback(() => {
    if (user?.id && currentTourKey) {
      markPageTourSeen(user.id, currentTourKey);
    }
    setTourOpen(false);
  }, [user?.id, currentTourKey]);

  const handleStartTour = useCallback(() => {
    if (!currentTourKey) return;
    setTourRunId((n) => n + 1);
    setTourOpen(true);
  }, [currentTourKey]);

  const renderNavContent = (onNavigate?: () => void) => (
    <div className="flex flex-col h-full">
      {/* Brand Header */}
      <div className="px-5 py-5 border-b border-[var(--border-subtle)] flex items-center gap-3">
        <div className="w-9 h-9 rounded-xl bg-gradient-to-br from-[var(--accent-1)] to-[var(--accent-3)] flex items-center justify-center shadow-[0_0_20px_var(--glow-1)] shrink-0">
          <Activity className="w-5 h-5 text-[var(--text-on-accent)]" />
        </div>
        <div className="min-w-0">
          <div className="text-sm font-bold tracking-wide text-[var(--text-main)] truncate">
            红脉工坊
          </div>
          <div className="text-[10px] tracking-[1.8px] uppercase text-[var(--text-muted)]">
            HONGMAI STUDIO
          </div>
        </div>
      </div>

      {/* Nav Links */}
      <nav className="flex-1 overflow-y-auto px-3 py-4 space-y-6">
        <div className="space-y-1">
          <div className="px-3 mb-2 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
            业务中枢
          </div>
          {visibleMain.map((item) => {
            const active = item.to === "/" ? location.pathname === "/"
              : item.to === "/clip-lab/sources"
                ? location.pathname.startsWith("/clip-lab/") && !location.pathname.startsWith("/clip-lab/precheck")
                : location.pathname.startsWith(item.to);
            return (
              <NavLink
                key={item.to}
                to={item.to}
                onClick={onNavigate}
                className={`relative flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm font-medium transition-colors ${
                  active
                    ? "text-[var(--text-main)] font-semibold"
                    : "text-[var(--text-muted)] hover:text-[var(--text-main)] hover:bg-[var(--surface-hover)]"
                }`}
              >
                {active && (
                  <motion.span
                    layoutId="sidebar-active"
                    transition={{ type: "spring", stiffness: 360, damping: 32 }}
                    className="absolute inset-0 rounded-xl bg-[var(--surface-hover)] border border-[var(--border-strong)] shadow-[0_0_16px_var(--glow-1)]"
                  />
                )}
                <span className="relative z-10 flex items-center gap-3">
                  <span className={active ? "text-[var(--accent-1)]" : ""}>{item.icon}</span>
                  <span>{item.label}</span>
                </span>
              </NavLink>
            );
          })}
        </div>

        {visibleAdmin.length > 0 && (
          <div className="space-y-1">
            <div className="px-3 mb-2 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
              系统管理
            </div>
            {visibleAdmin.map((item) => {
              const active = location.pathname.startsWith(item.to);
              return (
                <NavLink
                  key={item.to}
                  to={item.to}
                  onClick={onNavigate}
                  className={`relative flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm font-medium transition-colors ${
                    active
                      ? "text-[var(--text-main)] font-semibold"
                      : "text-[var(--text-muted)] hover:text-[var(--text-main)] hover:bg-[var(--surface-hover)]"
                  }`}
                >
                  {active && (
                    <motion.span
                      layoutId="sidebar-active"
                      transition={{ type: "spring", stiffness: 360, damping: 32 }}
                      className="absolute inset-0 rounded-xl bg-[var(--surface-hover)] border border-[var(--border-strong)] shadow-[0_0_16px_var(--glow-1)]"
                    />
                  )}
                  <span className="relative z-10 flex items-center gap-3">
                    <span className={active ? "text-[var(--accent-1)]" : ""}>{item.icon}</span>
                    <span>{item.label}</span>
                  </span>
                </NavLink>
              );
            })}
          </div>
        )}
      </nav>

      {/* Theme Switcher */}
      <div className="p-4 border-t border-[var(--border-subtle)] bg-[var(--surface-alt)]">
        <ThemeSwitcher variant="sidebar" />
      </div>
    </div>
  );

  return (
    <div className="min-h-screen flex text-[var(--text-main)] relative">
      <AuroraBackground />

      {/* Desktop Sidebar */}
      <aside className="hidden lg:flex lg:w-64 lg:flex-col lg:fixed lg:inset-y-0 z-30 border-r border-[var(--border-subtle)] bg-[var(--sidebar-bg)] backdrop-blur-xl">
        {renderNavContent()}
      </aside>

      {/* Mobile Topbar */}
      <div className="lg:hidden fixed top-0 inset-x-0 z-30 h-14 px-4 flex items-center justify-between border-b border-[var(--border-subtle)] bg-[var(--sidebar-bg)] backdrop-blur-xl">
        <div className="flex items-center gap-2.5">
          <div className="w-8 h-8 rounded-lg bg-gradient-to-br from-[var(--accent-1)] to-[var(--accent-3)] flex items-center justify-center">
            <Activity className="w-4 h-4 text-[var(--text-on-accent)]" />
          </div>
          <span className="font-bold text-sm text-[var(--text-main)]">红脉工坊</span>
        </div>
        <div className="flex items-center gap-2">
          {currentTourKey && (
            <button
              type="button"
              onClick={handleStartTour}
              title="新手引导"
              aria-label="新手引导"
              className="p-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] hover:bg-[var(--surface-hover)] text-[var(--text-muted)] hover:text-[var(--text-main)] transition cursor-pointer"
            >
              <Compass className="w-4 h-4 text-[var(--accent-3)]" />
            </button>
          )}
          {!isPureViewer ? (
            <>
              <AnnouncementBell />
              <NotificationBell />
            </>
          ) : (
            <span className="px-2 py-1 rounded-full text-[10px] font-medium border badge-amber">
              演示访客 · 只读
            </span>
          )}
          <UserProfileMenu />
          <ThemeSwitcher variant="compact" />
          <button
            type="button"
            onClick={() => setMobileOpen(true)}
            className="p-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface)] text-[var(--text-main)] cursor-pointer"
            aria-label="打开菜单"
          >
            <Menu className="w-5 h-5" />
          </button>
        </div>
      </div>

      {/* Mobile Drawer */}
      <AnimatePresence>
        {mobileOpen && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            className="lg:hidden fixed inset-0 z-50 bg-[var(--backdrop-bg)] backdrop-blur-sm"
            onClick={() => setMobileOpen(false)}
          >
            <motion.aside
              initial={{ x: -280 }}
              animate={{ x: 0 }}
              exit={{ x: -280 }}
              transition={{ type: "spring", stiffness: 320, damping: 30 }}
              onClick={(e) => e.stopPropagation()}
              className="w-68 h-full bg-[var(--drawer-bg)] border-r border-[var(--border-subtle)] relative"
            >
              <button
                type="button"
                onClick={() => setMobileOpen(false)}
                className="absolute top-4 right-4 p-1.5 rounded-lg bg-[var(--surface)] text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer"
                aria-label="关闭菜单"
              >
                <X className="w-4 h-4" />
              </button>
              {renderNavContent(() => setMobileOpen(false))}
            </motion.aside>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Main Content */}
      <main className="flex-1 lg:pl-64 pt-14 lg:pt-0 relative z-10 min-w-0">
        <div
          data-tour="topbar-actions"
          className="hidden lg:flex max-w-7xl mx-auto px-8 pt-4 -mb-3 justify-end items-center gap-3"
        >
          {currentTourKey && (
            <button
              type="button"
              onClick={handleStartTour}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--surface-inset)] hover:bg-[var(--surface-hover)] text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-main)] transition cursor-pointer"
            >
              <Compass className="w-3.5 h-3.5 text-[var(--accent-3)]" />
              <span>新手引导</span>
            </button>
          )}
          {!isPureViewer ? (
            <>
              <AnnouncementBell />
              <NotificationBell />
            </>
          ) : (
            <span className="inline-flex items-center px-2.5 py-1 rounded-full text-[11px] font-medium border badge-amber">
              演示访客 · 只读
            </span>
          )}
          <UserProfileMenu />
        </div>
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-6 sm:py-8">
          <Outlet />
        </div>
      </main>

      {mustResetPassword && <ForcePasswordResetModal />}
      <OnboardingTour
        open={tourOpen && !mustResetPassword}
        pageKey={currentTourKey}
        runId={tourRunId}
        onClose={handleCloseTour}
      />
    </div>
  );
}
