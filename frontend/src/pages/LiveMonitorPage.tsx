import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { motion } from "framer-motion";
import {
  Activity,
  Download,
  ExternalLink,
  FileText,
  Pause,
  Pencil,
  Play,
  Plus,
  Radar,
  RefreshCw,
  Timer,
  Trash2,
} from "lucide-react";
import { useConfirm } from "@/components/ConfirmDialog";
import { GlassCard } from "@/components/GlassCard";
import { Modal } from "@/components/Modal";
import { PermissionGate } from "@/components/PermissionGate";
import { LiveStatusBadge, ProbeHealthBadge, StatusBadge } from "@/components/StatusBadge";
import { useToast } from "@/components/Toast";
import { TruncatedText } from "@/components/TruncatedText";
import { api, unwrapList } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { elapsedSecondsSince, formatDateTime, formatDuration } from "@/lib/format";
import { PERMS } from "@/lib/permissions";
import {
  buildRoomProbePayload,
  getLiveLogSourceLabel,
  getRoomProbeLabel,
  getRoomProbeMode,
  LIVE_PROBE_MODE_OPTIONS,
  type BrandTreeItem,
  type DspAuthorizedTalent,
  type FeishuGroup,
  type LiveMonitorSettings,
  type LiveNotifyEvents,
  type LiveProbeMode,
  type LiveRoom,
  type LiveRoomBatchImportDspResponse,
  type LiveRoomCheckAllResponse,
  type LiveStatusLog,
} from "@/types/api";

const gridVariants = {
  hidden: { opacity: 0 },
  visible: {
    opacity: 1,
    transition: { staggerChildren: 0.05 },
  },
};

const cardVariants = {
  hidden: { opacity: 0, y: 18, scale: 0.98 },
  visible: {
    opacity: 1,
    y: 0,
    scale: 1,
    transition: { duration: 0.32, ease: [0.2, 0.8, 0.2, 1] as const },
  },
};

function AnchorAvatar({
  src,
  name,
  isLive = false,
  sizeClass = "w-11 h-11 rounded-xl text-base",
}: {
  src?: string | null;
  name: string;
  isLive?: boolean;
  sizeClass?: string;
}) {
  const [imgFailed, setImgFailed] = useState(false);

  useEffect(() => {
    setImgFailed(false);
  }, [src]);

  const showImg = Boolean(src && src.trim() && !imgFailed);

  return (
    <div className="relative shrink-0">
      {showImg ? (
        <img
          src={src as string}
          alt={name}
          onError={() => setImgFailed(true)}
          className={`${sizeClass} object-cover border ${
            isLive
              ? "border-emerald-400/60"
              : "border-[var(--border-subtle)] bg-[var(--surface)]"
          }`}
        />
      ) : (
        <div
          className={`${sizeClass} flex items-center justify-center font-bold border ${
            isLive
              ? "badge-emerald"
              : "bg-[var(--surface)] border-[var(--border-subtle)] text-[var(--text-main)]"
          }`}
        >
          {name?.slice(0, 1) || "播"}
        </div>
      )}
      {isLive && (
        <span
          className="live-pulse-ring absolute -top-1 -right-1 w-3 h-3 rounded-full bg-emerald-500 shadow-[0_0_10px_#10b981]"
          aria-hidden="true"
        />
      )}
    </div>
  );
}

function isNumericLiveUrl(url?: string | null): boolean {
  return /\/u\/\d+\/?$/i.test((url || "").trim());
}

function getSafeLiveJumpUrl(room: LiveRoom): string {
  if (isNumericLiveUrl(room.live_url)) {
    const kw = (room.anchor_name || room.user_id || room.input_raw || "").trim();
    return `https://live.kuaishou.com/search/?keyword=${encodeURIComponent(kw)}`;
  }
  return room.live_url;
}

function getNotifyEventsLabel(notifyEvents?: LiveNotifyEvents | string | null): string {
  if (notifyEvents === "live_start") return "仅开播";
  if (notifyEvents === "live_end") return "仅下播";
  return "开播+下播";
}

function getLogEventLabel(eventType: string): string {
  switch (eventType) {
    case "live_start":
      return "开播";
    case "live_end":
      return "下播";
    case "check_error":
      return "探测异常";
    case "recovered":
      return "探测恢复";
    case "auth_paused":
      return "授权过期暂停";
    case "auth_resumed":
      return "授权恢复监控";
    default:
      return eventType;
  }
}

function getLogStatusLabel(status: string): string {
  switch (status) {
    case "live":
      return "直播中";
    case "offline":
      return "未开播";
    case "unknown":
      return "状态未知";
    default:
      return status;
  }
}

export function LiveMonitorPage() {
  const { showToast } = useToast();
  const confirm = useConfirm();
  const { user } = useAuth();
  const isSuperAdmin = Boolean(user?.roles?.includes("super_admin"));

  const [brands, setBrands] = useState<BrandTreeItem[]>([]);
  const [brandFilterId, setBrandFilterId] = useState<number | null>(null);
  const [rooms, setRooms] = useState<LiveRoom[]>([]);
  const [groups, setGroups] = useState<FeishuGroup[]>([]);
  const [loading, setLoading] = useState(true);
  const [manualRefreshing, setManualRefreshing] = useState(false);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [dashboardRefreshSec, setDashboardRefreshSec] = useState(30);
  const [savingRefreshSec, setSavingRefreshSec] = useState(false);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [checkingAll, setCheckingAll] = useState(false);
  const [checkingId, setCheckingId] = useState<number | null>(null);
  const [selectedRoomIds, setSelectedRoomIds] = useState<Set<number>>(new Set());
  const [batchUpdating, setBatchUpdating] = useState(false);

  // Add / Edit modal
  const [modalOpen, setModalOpen] = useState(false);
  const [editingRoom, setEditingRoom] = useState<LiveRoom | null>(null);
  const [modalBrandId, setModalBrandId] = useState<string>("");
  const [inputRaw, setInputRaw] = useState("");
  const [anchorName, setAnchorName] = useState("");
  const [liveUrlInput, setLiveUrlInput] = useState("");
  const [probeMode, setProbeMode] = useState<LiveProbeMode>("public_auto");
  const [notifyEvents, setNotifyEvents] = useState<LiveNotifyEvents>("both");
  const [feishuGroupId, setFeishuGroupId] = useState<string>("");
  const [feishuGroupIds, setFeishuGroupIds] = useState<number[]>([]);
  const [debounceThreshold, setDebounceThreshold] = useState<string>("");
  const [isMonitoring, setIsMonitoring] = useState(true);
  const [saving, setSaving] = useState(false);

  // DSP Import modal
  const [importModalOpen, setImportModalOpen] = useState(false);
  const [importBrandId, setImportBrandId] = useState<string>("");
  const [importTalents, setImportTalents] = useState<DspAuthorizedTalent[]>([]);
  const [importLoading, setImportLoading] = useState(false);
  const [importError, setImportError] = useState<string | null>(null);
  const [selectedTalentIds, setSelectedTalentIds] = useState<Set<string>>(new Set());
  const [importFeishuGroupId, setImportFeishuGroupId] = useState<string>("");
  const [importFeishuGroupIds, setImportFeishuGroupIds] = useState<number[]>([]);
  const [importNotifyEvents, setImportNotifyEvents] = useState<LiveNotifyEvents>("both");
  const [importing, setImporting] = useState(false);

  // Logs modal
  const [logsRoom, setLogsRoom] = useState<LiveRoom | null>(null);
  const [logs, setLogs] = useState<LiveStatusLog[]>([]);
  const [logsLoading, setLogsLoading] = useState(false);

  const brandMap = useMemo(() => new Map(brands.map((b) => [b.id, b])), [brands]);
  const initializedSingleBrandRef = useRef(false);

  useEffect(() => {
    let active = true;
    api
      .get<BrandTreeItem[] | { items: BrandTreeItem[]; total?: number }>("/api/v1/brands/tree")
      .then((res) => {
        if (!active) return;
        const list = Array.isArray(res) ? res : unwrapList(res).items;
        setBrands(list);
        if (!initializedSingleBrandRef.current && !isSuperAdmin && list.length === 1) {
          initializedSingleBrandRef.current = true;
          setBrandFilterId(list[0].id);
        }
      })
      .catch(() => {
        if (active) setBrands([]);
      });
    return () => {
      active = false;
    };
  }, [isSuperAdmin]);

  const loadGroups = useCallback(async () => {
    try {
      const groupRes = await api.get<FeishuGroup[] | { items: FeishuGroup[]; total: number }>(
        "/api/v1/feishu/groups"
      );
      setGroups(unwrapList(groupRes).items);
    } catch {
      // silent
    }
  }, []);

  useEffect(() => {
    void loadGroups();
  }, [loadGroups]);

  const loadAll = useCallback(
    async (silent = false) => {
      if (!silent) {
        setLoading(true);
      }
      try {
        const roomRes = await api.get<LiveRoom[] | { items: LiveRoom[]; total: number }>(
          "/api/v1/live/rooms",
          brandFilterId !== null ? { brand_id: brandFilterId } : undefined
        );
        setRooms(unwrapList(roomRes).items);
      } catch (err) {
        if (!silent) {
          showToast(err instanceof Error ? err.message : "加载直播间列表失败", "error");
        }
      } finally {
        if (!silent) {
          setLoading(false);
        }
      }
    },
    [brandFilterId, showToast]
  );

  useEffect(() => {
    void loadAll(false);
  }, [loadAll]);

  // Load configurable dashboard refresh interval & live web cookie status
  useEffect(() => {
    let active = true;
    api
      .get<LiveMonitorSettings>("/api/v1/live/settings")
      .then((res) => {
        if (!active) return;
        if (typeof res.dashboard_refresh_sec === "number" && res.dashboard_refresh_sec >= 5) {
          setDashboardRefreshSec(res.dashboard_refresh_sec);
        }
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  // 1-second live duration ticker when any room is live
  const hasLiveRoom = useMemo(
    () => rooms.some((r) => r.current_status === "live"),
    [rooms]
  );
  useEffect(() => {
    setSelectedRoomIds((prev) => {
      if (prev.size === 0) return prev;
      const validIds = new Set(rooms.map((r) => r.id));
      const next = new Set(Array.from(prev).filter((id) => validIds.has(id)));
      return next.size === prev.size ? prev : next;
    });
  }, [rooms]);
  useEffect(() => {
    if (!hasLiveRoom) return;
    setNowMs(Date.now());
    const timer = window.setInterval(() => {
      setNowMs(Date.now());
    }, 1000);
    return () => window.clearInterval(timer);
  }, [hasLiveRoom]);

  // Configurable silent auto refresh when page is visible and no modal is open
  useEffect(() => {
    if (!autoRefresh) return;
    const intervalMs = Math.max(5, dashboardRefreshSec) * 1000;
    const timer = window.setInterval(() => {
      if (document.hidden || modalOpen || Boolean(logsRoom) || importModalOpen) {
        return;
      }
      void loadAll(true);
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [autoRefresh, dashboardRefreshSec, modalOpen, logsRoom, importModalOpen, loadAll]);

  const handleChangeDashboardRefreshSec = async (nextSec: number) => {
    setDashboardRefreshSec(nextSec);
    setSavingRefreshSec(true);
    try {
      const updated = await api.put<LiveMonitorSettings>("/api/v1/live/settings", {
        dashboard_refresh_sec: nextSec,
      });
      setDashboardRefreshSec(updated.dashboard_refresh_sec);
      showToast(`看板自动刷新频率已保存为每 ${updated.dashboard_refresh_sec} 秒`, "success");
    } catch {
      // Viewers without live:write still get local interval update
    } finally {
      setSavingRefreshSec(false);
    }
  };

  const availableModalGroups = useMemo(() => {
    if (!modalBrandId) return groups;
    const bid = Number(modalBrandId);
    return groups.filter((g) => g.brand_id === bid || g.brand_id == null);
  }, [groups, modalBrandId]);

  const availableImportGroups = useMemo(() => {
    if (!importBrandId) return groups;
    const bid = Number(importBrandId);
    return groups.filter((g) => g.brand_id === bid || g.brand_id == null);
  }, [groups, importBrandId]);

  const handleModalBrandChange = (nextBrandId: string) => {
    setModalBrandId(nextBrandId);
    if (!nextBrandId) return;
    const bid = Number(nextBrandId);
    const matching = groups.filter((g) => g.brand_id === bid || g.brand_id == null);
    if (feishuGroupId && !matching.some((g) => String(g.id) === feishuGroupId)) {
      setFeishuGroupId(matching[0] ? String(matching[0].id) : "");
    } else if (!feishuGroupId && matching.length > 0) {
      setFeishuGroupId(String(matching[0].id));
    }
    setFeishuGroupIds((prev) => {
      const validSet = new Set(matching.map((g) => g.id));
      const kept = prev.filter((id) => validSet.has(id));
      if (kept.length > 0) return kept;
      return matching[0] ? [matching[0].id] : [];
    });
  };

  const handleImportBrandChange = (nextBrandId: string) => {
    setImportBrandId(nextBrandId);
    setSelectedTalentIds(new Set());
    if (!nextBrandId) return;
    const bid = Number(nextBrandId);
    const matching = groups.filter((g) => g.brand_id === bid || g.brand_id == null);
    if (importFeishuGroupId && !matching.some((g) => String(g.id) === importFeishuGroupId)) {
      setImportFeishuGroupId(matching[0] ? String(matching[0].id) : "");
    } else if (!importFeishuGroupId && matching.length > 0) {
      setImportFeishuGroupId(String(matching[0].id));
    }
    setImportFeishuGroupIds((prev) => {
      const validSet = new Set(matching.map((g) => g.id));
      const kept = prev.filter((id) => validSet.has(id));
      if (kept.length > 0) return kept;
      return matching[0] ? [matching[0].id] : [];
    });
  };

  const loadDspTalents = useCallback(async (targetBrandId: string, forceRefresh = false) => {
    setImportLoading(true);
    setImportError(null);
    try {
      const params: Record<string, string | number | boolean> = {};
      if (targetBrandId) params.brand_id = Number(targetBrandId);
      if (forceRefresh) params.refresh = true;
      const res = await api.get<DspAuthorizedTalent[] | { items: DspAuthorizedTalent[]; total: number }>(
        "/api/v1/live/dsp-talents",
        Object.keys(params).length > 0 ? params : undefined
      );
      const list = unwrapList(res).items;
      setImportTalents(list);
      setSelectedTalentIds(new Set());
    } catch (err) {
      setImportTalents([]);
      setImportError(err instanceof Error ? err.message : "加载金牛授权达人列表失败");
    } finally {
      setImportLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!importModalOpen) return;
    void loadDspTalents(importBrandId);
  }, [importModalOpen, importBrandId, loadDspTalents]);

  const openImportModal = () => {
    const initialBrandId =
      brandFilterId !== null
        ? String(brandFilterId)
        : brands.length === 1
        ? String(brands[0].id)
        : !isSuperAdmin && brands.length > 0
        ? String(brands[0].id)
        : "";
    setImportBrandId(initialBrandId);
    const matchingGroups = initialBrandId
      ? groups.filter((g) => g.brand_id === Number(initialBrandId) || g.brand_id == null)
      : groups;
    setImportFeishuGroupId(matchingGroups[0] ? String(matchingGroups[0].id) : "");
    setImportFeishuGroupIds(matchingGroups[0] ? [matchingGroups[0].id] : []);
    setImportNotifyEvents("both");
    setSelectedTalentIds(new Set());
    setImportError(null);
    setImportModalOpen(true);
  };

  const openCreateModal = () => {
    setEditingRoom(null);
    const initialBrandId =
      brandFilterId !== null
        ? String(brandFilterId)
        : brands.length === 1
        ? String(brands[0].id)
        : "";
    setModalBrandId(initialBrandId);
    setInputRaw("");
    setAnchorName("");
    setLiveUrlInput("");
    setProbeMode("public_auto");
    setNotifyEvents("both");
    const matchingGroups = initialBrandId
      ? groups.filter((g) => g.brand_id === Number(initialBrandId) || g.brand_id == null)
      : groups;
    setFeishuGroupId(matchingGroups[0] ? String(matchingGroups[0].id) : "");
    setFeishuGroupIds(matchingGroups[0] ? [matchingGroups[0].id] : []);
    setDebounceThreshold("");
    setIsMonitoring(true);
    setModalOpen(true);
  };

  const openEditModal = (e: React.MouseEvent, room: LiveRoom) => {
    e.stopPropagation();
    setEditingRoom(room);
    setModalBrandId(room.brand_id ? String(room.brand_id) : "");
    setInputRaw(room.input_raw);
    setAnchorName(room.anchor_name);
    setLiveUrlInput(room.live_url || "");
    setProbeMode(getRoomProbeMode(room));
    setNotifyEvents(room.notify_events || "both");
    setFeishuGroupId(room.feishu_group_id ? String(room.feishu_group_id) : "");
    setFeishuGroupIds(
      room.feishu_group_ids && room.feishu_group_ids.length > 0
        ? room.feishu_group_ids
        : room.feishu_group_id
          ? [room.feishu_group_id]
          : []
    );
    setDebounceThreshold(room.debounce_threshold ? String(room.debounce_threshold) : "");
    setIsMonitoring(room.is_monitoring);
    setModalOpen(true);
  };

  const handleSubmitRoom = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editingRoom && !isSuperAdmin && brands.length > 1 && !modalBrandId) {
      showToast("请选择所属品牌", "warning");
      return;
    }
    setSaving(true);
    try {
      const debounceVal = debounceThreshold.trim() ? Number(debounceThreshold.trim()) : null;
      const groupVal = feishuGroupIds[0] ?? (feishuGroupId ? Number(feishuGroupId) : null);
      const probePayload = buildRoomProbePayload(probeMode);

      if (editingRoom) {
        await api.patch(`/api/v1/live/rooms/${editingRoom.id}`, {
          brand_id: modalBrandId ? Number(modalBrandId) : undefined,
          anchor_name: anchorName.trim() || undefined,
          live_url: liveUrlInput.trim() || undefined,
          ...probePayload,
          notify_events: notifyEvents,
          feishu_group_id: groupVal,
          feishu_group_ids: feishuGroupIds,
          debounce_threshold: debounceVal,
          is_monitoring: isMonitoring,
        });
        showToast("直播间配置已更新", "success");
      } else {
        if (!inputRaw.trim()) {
          showToast("请输入快手号、主页链接或直播间链接", "warning");
          setSaving(false);
          return;
        }
        await api.post("/api/v1/live/rooms", {
          brand_id: modalBrandId ? Number(modalBrandId) : undefined,
          input_raw: inputRaw.trim(),
          anchor_name: anchorName.trim() || undefined,
          ...probePayload,
          notify_events: notifyEvents,
          feishu_group_id: groupVal,
          feishu_group_ids: feishuGroupIds,
          debounce_threshold: debounceVal,
          is_monitoring: isMonitoring,
        });
        showToast("已添加监控直播间", "success");
      }
      setModalOpen(false);
      await loadAll(false);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存失败", "error");
    } finally {
      setSaving(false);
    }
  };

  const handleManualRefresh = async () => {
    setManualRefreshing(true);
    const startedAt = Date.now();
    try {
      const roomRes = await api.get<LiveRoom[] | { items: LiveRoom[]; total: number }>(
        "/api/v1/live/rooms",
        brandFilterId !== null ? { brand_id: brandFilterId } : undefined
      );
      const elapsed = Date.now() - startedAt;
      if (elapsed < 250) {
        await new Promise((resolve) => window.setTimeout(resolve, 250 - elapsed));
      }
      const list = unwrapList(roomRes).items;
      setRooms(list);
      const liveCnt = list.filter((r) => r.current_status === "live").length;
      const unknownCnt = list.filter(
        (r) => r.current_status !== "live" && r.current_status !== "offline"
      ).length;
      showToast(
        `已刷新看板：共 ${list.length} 间，直播中 ${liveCnt} 间${
          unknownCnt > 0 ? `，状态未知 ${unknownCnt} 间` : ""
        }`,
        "success"
      );
    } catch (err) {
      showToast(err instanceof Error ? err.message : "刷新看板失败", "error");
    } finally {
      setManualRefreshing(false);
    }
  };

  const handleCheckAll = async () => {
    setCheckingAll(true);
    try {
      const res = await api.post<LiveRoomCheckAllResponse>(
        "/api/v1/live/rooms/check-all",
        undefined,
        brandFilterId !== null ? { brand_id: brandFilterId } : undefined
      );
      showToast(
        `已完成全部探测：共 ${res.checked} 间，直播中 ${res.live_count}，未开播 ${res.offline_count}${
          res.error_count > 0 ? `，异常 ${res.error_count}` : ""
        }`,
        res.error_count > 0 ? "warning" : "success"
      );
      await loadAll(false);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "一键全部探测失败", "error");
    } finally {
      setCheckingAll(false);
    }
  };

  const handleToggleTalentSelection = (userId: string) => {
    setSelectedTalentIds((prev) => {
      const next = new Set(prev);
      if (next.has(userId)) {
        next.delete(userId);
      } else {
        next.add(userId);
      }
      return next;
    });
  };

  const handleSelectAllTalents = () => {
    const selectable = importTalents.filter((t) => !t.already_monitored).map((t) => t.user_id);
    setSelectedTalentIds(new Set(selectable));
  };

  const handleInvertTalents = () => {
    const next = new Set<string>();
    for (const t of importTalents) {
      if (!t.already_monitored && !selectedTalentIds.has(t.user_id)) {
        next.add(t.user_id);
      }
    }
    setSelectedTalentIds(next);
  };

  const handleSubmitImport = async () => {
    const chosen = importTalents.filter(
      (t) => !t.already_monitored && selectedTalentIds.has(t.user_id)
    );
    if (chosen.length === 0) {
      showToast("请先勾选需要导入的达人", "warning");
      return;
    }
    setImporting(true);
    try {
      const res = await api.post<LiveRoomBatchImportDspResponse>(
        "/api/v1/live/rooms/batch-import-dsp",
        {
          brand_id: importBrandId ? Number(importBrandId) : undefined,
          feishu_group_id: importFeishuGroupIds[0] ?? (importFeishuGroupId ? Number(importFeishuGroupId) : null),
        feishu_group_ids: importFeishuGroupIds,
          notify_events: importNotifyEvents,
          is_monitoring: true,
          talents: chosen.map((t) => ({
            user_id: t.user_id,
            user_name: t.user_name,
            avatar_url: t.avatar_url || null,
            brand_id: t.brand_id ?? null,
            oauth_account_id: t.oauth_account_id ?? null,
            advertiser_id: t.advertiser_id ?? null,
            living: t.living,
            living_status: t.living_status ?? null,
          })),
        }
      );
      showToast(
        `已成功导入 ${res.created.length} 个直播间${
          res.skipped_user_ids.length > 0 ? `（跳过 ${res.skipped_user_ids.length} 个已存在）` : ""
        }`,
        "success"
      );
      setImportModalOpen(false);
      await loadAll(false);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "批量导入失败", "error");
    } finally {
      setImporting(false);
    }
  };

  const handleCheckNow = async (e: React.MouseEvent, room: LiveRoom) => {
    e.stopPropagation();
    setCheckingId(room.id);
    try {
      await api.post(`/api/v1/live/rooms/${room.id}/check-now`);
      showToast(`已完成「${room.anchor_name}」即时探测`, "success");
      await loadAll(false);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "探测失败", "error");
    } finally {
      setCheckingId(null);
    }
  };

  const handleToggleMonitor = async (e: React.MouseEvent, room: LiveRoom) => {
    e.stopPropagation();
    try {
      await api.patch(`/api/v1/live/rooms/${room.id}`, {
        is_monitoring: !room.is_monitoring,
      });
      showToast(
        !room.is_monitoring ? `已开启「${room.anchor_name}」监控` : `已暂停「${room.anchor_name}」监控`,
        "info"
      );
      await loadAll(false);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "状态切换失败", "error");
    }
  };

  const toggleRoomSelection = (roomId: number) => {
    setSelectedRoomIds((prev) => {
      const next = new Set(prev);
      if (next.has(roomId)) {
        next.delete(roomId);
      } else {
        next.add(roomId);
      }
      return next;
    });
  };

  const handleSelectAllRooms = () => {
    if (rooms.length === 0) return;
    if (selectedRoomIds.size === rooms.length) {
      setSelectedRoomIds(new Set());
    } else {
      setSelectedRoomIds(new Set(rooms.map((r) => r.id)));
    }
  };

  const handleBatchMonitoring = async (enable: boolean) => {
    if (selectedRoomIds.size === 0) {
      showToast("请先勾选需要操作的直播间", "warning");
      return;
    }
    setBatchUpdating(true);
    try {
      const res = await api.patch<{ updated_count: number; is_monitoring: boolean }>(
        "/api/v1/live/rooms/batch-monitoring",
        {
          room_ids: Array.from(selectedRoomIds),
          is_monitoring: enable,
        }
      );
      showToast(
        enable
          ? `已批量开启 ${res.updated_count} 间直播间监控`
          : `已批量暂停 ${res.updated_count} 间直播间监控`,
        "success"
      );
      setSelectedRoomIds(new Set());
      await loadAll(false);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "批量操作失败", "error");
    } finally {
      setBatchUpdating(false);
    }
  };

  const handleDelete = async (e: React.MouseEvent, room: LiveRoom) => {
    e.stopPropagation();
    const ok = await confirm({
      title: "删除直播间确认",
      message: `确定删除直播间「${room.anchor_name}」的监控吗？`,
      confirmText: "确认删除",
      tone: "danger",
    });
    if (!ok) return;
    try {
      await api.delete(`/api/v1/live/rooms/${room.id}`);
      showToast("已删除直播间", "success");
      await loadAll(false);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "删除失败", "error");
    }
  };

  const openLogs = async (e: React.MouseEvent, room: LiveRoom) => {
    e.stopPropagation();
    setLogsRoom(room);
    setLogsLoading(true);
    try {
      const res = await api.get<LiveStatusLog[] | { items: LiveStatusLog[]; total: number }>(
        `/api/v1/live/rooms/${room.id}/logs`
      );
      setLogs(unwrapList(res).items);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "获取日志失败", "error");
    } finally {
      setLogsLoading(false);
    }
  };

  const groupNameMap = new Map(groups.map((g) => [g.id, g.name]));
  const showAllBrandsPill = isSuperAdmin || brands.length > 1;
  const selectableImportCount = importTalents.filter((t) => !t.already_monitored).length;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div
        data-tour="live-header"
        className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4"
      >
        <div>
          <h1 className="text-2xl font-extrabold text-[var(--text-main)]">快手直播间监控看板</h1>
        </div>
        <div className="flex items-center gap-2.5 flex-wrap">
          <div className="inline-flex items-center rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] overflow-hidden">
            <button
              type="button"
              onClick={() => setAutoRefresh((v) => !v)}
              aria-pressed={autoRefresh}
              className={`inline-flex items-center gap-1.5 px-3 py-2 text-sm transition-colors cursor-pointer ${
                autoRefresh
                  ? "text-[var(--text-main)]"
                  : "text-[var(--text-muted)] opacity-70"
              }`}
              title={
                autoRefresh
                  ? `点击关闭自动刷新（当前每 ${dashboardRefreshSec} 秒刷新一次看板）`
                  : "点击开启看板自动刷新"
              }
            >
              <Timer className={`w-4 h-4 ${autoRefresh ? "text-[var(--accent-1)]" : ""}`} />
              自动刷新
            </button>
            <select
              value={dashboardRefreshSec}
              onChange={(e) => void handleChangeDashboardRefreshSec(Number(e.target.value))}
              disabled={savingRefreshSec}
              aria-label="自动刷新间隔"
              title="配置看板自动刷新频率（秒）"
              className="px-2 py-2 text-xs bg-[var(--surface-alt)] border-l border-[var(--border-subtle)] text-[var(--text-main)] outline-none cursor-pointer"
            >
              {![10, 30, 60, 120, 300].includes(dashboardRefreshSec) && (
                <option value={dashboardRefreshSec}>{dashboardRefreshSec}s</option>
              )}
              <option value={10}>10s</option>
              <option value={30}>30s</option>
              <option value={60}>60s</option>
              <option value={120}>120s</option>
              <option value={300}>300s</option>
            </select>
          </div>
          <button
            type="button"
            onClick={() => void handleManualRefresh()}
            disabled={manualRefreshing || loading}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-secondary text-sm font-medium disabled:opacity-60 cursor-pointer"
          >
            <RefreshCw className={`w-4 h-4 ${manualRefreshing ? "animate-spin" : ""}`} />
            {manualRefreshing ? "刷新中..." : "刷新"}
          </button>
          <PermissionGate perm={PERMS.LIVE_PROBE}>
            <button
              type="button"
              onClick={() => void handleCheckAll()}
              disabled={checkingAll}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-secondary text-sm font-medium disabled:opacity-60 cursor-pointer"
            >
              <Radar className={`w-4 h-4 ${checkingAll ? "animate-spin" : ""}`} />
              {checkingAll ? "探测中..." : "一键全部探测"}
            </button>
          </PermissionGate>
          <PermissionGate perm={PERMS.LIVE_CREATE}>
            <button
              type="button"
              onClick={openImportModal}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-secondary text-sm font-medium cursor-pointer"
            >
              <Download className="w-4 h-4" />
              从金牛账户导入
            </button>
            <button
              type="button"
              onClick={openCreateModal}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-sm font-semibold cursor-pointer"
            >
              <Plus className="w-4 h-4" />
              新增直播间
            </button>
          </PermissionGate>
        </div>
      </div>

      {/* Brand Filter Bar */}
      {brands.length > 0 && (
        <div
          data-tour="live-brand-filter"
          className="glass-panel rounded-2xl px-4 py-3 border border-[var(--border-subtle)] flex items-center gap-2 flex-wrap"
        >
          <span className="text-xs font-semibold text-[var(--text-muted)] shrink-0 mr-1">
            品牌：
          </span>
          {showAllBrandsPill && (
            <button
              type="button"
              onClick={() => setBrandFilterId(null)}
              className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-medium border transition-all cursor-pointer ${
                brandFilterId === null
                  ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] border-transparent shadow-sm"
                  : "bg-[var(--surface)] text-[var(--text-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)]"
              }`}
            >
              全部
            </button>
          )}
          {brands.map((brand) => {
            const active = brandFilterId === brand.id;
            const monogram = (brand.logo_text || brand.name.slice(0, 1) || "品").slice(0, 2);
            const badgeColor = brand.accent_color || "var(--accent-1)";
            return (
              <button
                key={brand.id}
                type="button"
                onClick={() => setBrandFilterId(brand.id)}
                className={`inline-flex items-center gap-1.5 pl-1.5 pr-3 py-1 rounded-full text-xs font-medium border transition-all cursor-pointer ${
                  active
                    ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] border-transparent shadow-sm"
                    : "bg-[var(--surface)] text-[var(--text-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)]"
                }`}
              >
                <span
                  className="w-4 h-4 rounded-full flex items-center justify-center text-[10px] font-bold text-white shrink-0"
                  style={{ backgroundColor: badgeColor }}
                >
                  {monogram}
                </span>
                <span>{brand.name}</span>
              </button>
            );
          })}
        </div>
      )}

      {/* Batch Monitoring Toolbar */}
      {rooms.length > 0 && (
        <PermissionGate perm={PERMS.LIVE_UPDATE}>
          <div
            data-tour="live-batch-toolbar"
            className="glass-panel rounded-2xl px-4 py-2.5 border border-[var(--border-subtle)] flex items-center justify-between gap-3 flex-wrap text-xs"
          >
            <div className="flex items-center gap-3">
              <label className="inline-flex items-center gap-2 cursor-pointer select-none font-medium text-[var(--text-main)]">
                <input
                  type="checkbox"
                  checked={rooms.length > 0 && selectedRoomIds.size === rooms.length}
                  onChange={handleSelectAllRooms}
                  className="accent-[var(--accent-1)] w-4 h-4 cursor-pointer"
                />
                <span>全选当前列表</span>
              </label>
              <span className="text-[var(--text-muted)]">
                已选 <span className="font-semibold text-[var(--text-main)]">{selectedRoomIds.size}</span> / {rooms.length} 间
              </span>
            </div>
            <div className="flex items-center gap-2 flex-wrap">
              <button
                type="button"
                onClick={() => void handleBatchMonitoring(true)}
                disabled={batchUpdating || selectedRoomIds.size === 0}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl theme-btn-secondary font-medium disabled:opacity-50 cursor-pointer"
              >
                <Play className="w-3.5 h-3.5 text-[var(--tone-emerald-text)]" />
                批量开启监控
              </button>
              <button
                type="button"
                onClick={() => void handleBatchMonitoring(false)}
                disabled={batchUpdating || selectedRoomIds.size === 0}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl theme-btn-secondary font-medium disabled:opacity-50 cursor-pointer"
              >
                <Pause className="w-3.5 h-3.5 text-[var(--tone-amber-text)]" />
                批量暂停监控
              </button>
              {selectedRoomIds.size > 0 && (
                <button
                  type="button"
                  onClick={() => setSelectedRoomIds(new Set())}
                  className="px-2.5 py-1.5 rounded-xl text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer"
                >
                  取消选择
                </button>
              )}
            </div>
          </div>
        </PermissionGate>
      )}

      {/* Room Grid */}
      {loading && rooms.length === 0 ? (
        <div className="text-center py-16 text-sm text-[var(--text-muted)]">正在加载直播间列表...</div>
      ) : rooms.length === 0 ? (
        <GlassCard className="p-12 text-center">
          <p className="text-sm text-[var(--text-muted)]">
            暂无监控中的直播间，点击右上角「新增直播间」或「从金牛账户导入」开始监控
          </p>
        </GlassCard>
      ) : (
        <motion.div
          data-tour="live-room-grid"
          variants={gridVariants}
          initial="hidden"
          animate="visible"
          className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-5"
        >
          {rooms.map((room) => {
            const isPausedAuth = room.probe_health === "paused_auth";
            const isLive = !isPausedAuth && room.current_status === "live";
            const liveDuration = isLive ? elapsedSecondsSince(room.live_started_at, nowMs) : null;
            const feishuName =
              room.feishu_group_name ||
              (room.feishu_group_id ? groupNameMap.get(room.feishu_group_id) : null) ||
              "未绑定通知组";
            const brandInfo = room.brand_id ? brandMap.get(room.brand_id) : undefined;
            const brandLabel = room.brand_name || brandInfo?.name;

            return (
              <motion.div key={room.id} variants={cardVariants}>
                <div
                  role="button"
                  tabIndex={0}
                  onClick={() => {
                    if (selectedRoomIds.size > 0) {
                      toggleRoomSelection(room.id);
                    } else {
                      window.open(getSafeLiveJumpUrl(room), "_blank", "noopener,noreferrer");
                    }
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      if (selectedRoomIds.size > 0) {
                        toggleRoomSelection(room.id);
                      } else {
                        window.open(getSafeLiveJumpUrl(room), "_blank", "noopener,noreferrer");
                      }
                    }
                  }}
                  style={
                    isLive
                      ? {
                          background: "var(--live-card-bg)",
                          borderColor: "var(--live-card-border)",
                        }
                      : undefined
                  }
                  className={`group relative rounded-2xl p-5 backdrop-blur-xl border transition-all duration-300 cursor-pointer flex flex-col justify-between gap-4 ${
                    isLive
                      ? "shadow-[0_0_24px_rgba(16,185,129,0.16)]"
                      : "glass-panel glass-panel-hover"
                  } ${selectedRoomIds.has(room.id) ? "ring-2 ring-[var(--accent-1)]" : ""}`}
                >
                  {/* Top Row */}
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex items-center gap-3 min-w-0">
                      <PermissionGate perm={PERMS.LIVE_UPDATE}>
                        <div
                          onClick={(e) => e.stopPropagation()}
                          className="shrink-0 flex items-center"
                        >
                          <input
                            type="checkbox"
                            checked={selectedRoomIds.has(room.id)}
                            onChange={() => toggleRoomSelection(room.id)}
                            aria-label={`选择直播间 ${room.anchor_name}`}
                            className="accent-[var(--accent-1)] w-4 h-4 cursor-pointer"
                          />
                        </div>
                      </PermissionGate>
                      <AnchorAvatar src={room.avatar_url} name={room.anchor_name} isLive={isLive} />
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5">
                          <TruncatedText
                            as="h3"
                            text={room.anchor_name}
                            className="text-base font-bold text-[var(--text-main)]"
                          />
                          {selectedRoomIds.size === 0 && (
                            <span
                              title={
                                isNumericLiveUrl(room.live_url)
                                  ? "暂未解析到 3x 直链，点击将打开快手直播搜索页（可在「编辑配置」填入直链）"
                                  : "点击打开快手直播间"
                              }
                            >
                              <ExternalLink className="w-3.5 h-3.5 text-[var(--text-muted)] opacity-0 group-hover:opacity-100 transition-opacity shrink-0" />
                            </span>
                          )}
                        </div>
                        <div className="flex items-center gap-1.5 mt-0.5 flex-wrap">
                          <span className="text-xs text-[var(--text-muted)] font-mono truncate">
                            ID: {room.kuaishou_id || room.user_id || room.input_raw}
                          </span>
                          {brandLabel && (
                            <span className="inline-flex items-center gap-1 text-[10px] px-1.5 py-0.5 rounded-full border badge-violet font-medium">
                              <span
                                className="w-1.5 h-1.5 rounded-full shrink-0"
                                style={{
                                  backgroundColor: brandInfo?.accent_color || "var(--accent-1)",
                                }}
                              />
                              {brandLabel}
                            </span>
                          )}
                        </div>
                      </div>
                    </div>
                    <div className="flex flex-col items-end gap-1.5 shrink-0">
                      <LiveStatusBadge status={room.current_status} pausedAuth={isPausedAuth} />
                      <ProbeHealthBadge health={room.probe_health} />
                    </div>
                  </div>

                  {/* Metadata Grid */}
                  <div className="grid grid-cols-2 gap-2 text-xs bg-[var(--surface-inset)] rounded-xl p-3 border border-[var(--border-subtle)]">
                    <div className="truncate">
                      <span className="text-[var(--text-muted)]">探测方式：</span>
                      <span className="text-[var(--text-main)]">{getRoomProbeLabel(room)}</span>
                    </div>
                    <div className="truncate">
                      <span className="text-[var(--text-muted)]">通知组：</span>
                      <span className="text-[var(--accent-3)] font-medium">{feishuName}</span>
                    </div>
                    <div>
                      <span className="text-[var(--text-muted)]">通知时机：</span>
                      <span className="inline-flex items-center px-1.5 py-0.5 rounded border border-[var(--border-subtle)] bg-[var(--surface)] text-[11px] text-[var(--text-secondary)]">
                        {getNotifyEventsLabel(room.notify_events)}
                      </span>
                    </div>
                    <div>
                      <span className="text-[var(--text-muted)]">防抖：</span>
                      <span className="text-[var(--text-main)]">
                        {room.pending_count}/{room.debounce_threshold || "默认(2)"}
                      </span>
                    </div>
                    <div className="col-span-2">
                      <span className="text-[var(--text-muted)]">
                        {isLive ? "已播：" : "状态："}
                      </span>
                      <span
                        className={
                          isLive
                            ? "text-[var(--tone-emerald-text)] font-medium"
                            : isPausedAuth
                            ? "text-[var(--tone-rose-text)] font-medium"
                            : "text-[var(--text-main)]"
                        }
                      >
                        {isLive
                          ? formatDuration(liveDuration)
                          : isPausedAuth
                          ? room.oauth_account_name
                            ? `授权过期（${room.oauth_account_name}）`
                            : "授权过期"
                          : room.is_monitoring
                          ? "监控中"
                          : "已暂停"}
                      </span>
                    </div>
                  </div>

                  {(isPausedAuth || (room.last_error && room.probe_health === "error")) && (
                    <TruncatedText
                      as="div"
                      text={
                        isPausedAuth
                          ? `授权提示：${
                              room.last_error ||
                              (room.oauth_account_name
                                ? `所属授权账号「${room.oauth_account_name}」令牌已过期，请重新授权`
                                : "所属授权账号令牌已过期，请重新授权")
                            }`
                          : `最近探测异常：${room.last_error}`
                      }
                      className={`text-[11px] border rounded-lg px-2.5 py-1.5 ${
                        isPausedAuth ? "badge-rose" : "badge-amber"
                      }`}
                    />
                  )}

                  {/* Footer & Action Buttons (ALL MUST call e.stopPropagation()) */}
                  <div className="flex items-center justify-between gap-2 pt-1 border-t border-[var(--border-subtle)]">
                    <span className="text-[11px] text-[var(--text-muted)] truncate">
                      检测: {formatDateTime(room.last_checked_at)}
                    </span>
                    <div
                      className="flex items-center gap-1"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <PermissionGate perm={PERMS.LIVE_PROBE}>
                        <button
                          type="button"
                          onClick={(e) => void handleCheckNow(e, room)}
                          disabled={checkingId === room.id}
                          title="立即探测"
                          className="p-1.5 rounded-lg bg-[var(--surface)] hover:bg-[var(--surface-hover)] border border-[var(--border-subtle)] text-[var(--text-muted)] hover:text-[var(--text-main)] transition-colors cursor-pointer"
                        >
                          <Activity
                            className={`w-3.5 h-3.5 ${
                              checkingId === room.id
                                ? "animate-spin text-[var(--tone-emerald-text)]"
                                : ""
                            }`}
                          />
                        </button>
                      </PermissionGate>
                      <button
                        type="button"
                        onClick={(e) => void openLogs(e, room)}
                        title="状态与异常日志"
                        className="p-1.5 rounded-lg bg-[var(--surface)] hover:bg-[var(--surface-hover)] border border-[var(--border-subtle)] text-[var(--text-muted)] hover:text-[var(--text-main)] transition-colors cursor-pointer"
                      >
                        <FileText className="w-3.5 h-3.5" />
                      </button>
                      <PermissionGate perm={PERMS.LIVE_UPDATE}>
                        <button
                          type="button"
                          onClick={(e) => void handleToggleMonitor(e, room)}
                          title={room.is_monitoring ? "暂停监控" : "恢复监控"}
                          className="p-1.5 rounded-lg bg-[var(--surface)] hover:bg-[var(--surface-hover)] border border-[var(--border-subtle)] text-[var(--text-muted)] hover:text-[var(--text-main)] transition-colors cursor-pointer"
                        >
                          {room.is_monitoring ? (
                            <Pause className="w-3.5 h-3.5" />
                          ) : (
                            <Play className="w-3.5 h-3.5 text-[var(--tone-emerald-text)]" />
                          )}
                        </button>
                        <button
                          type="button"
                          onClick={(e) => openEditModal(e, room)}
                          title="编辑配置"
                          className="p-1.5 rounded-lg bg-[var(--surface)] hover:bg-[var(--surface-hover)] border border-[var(--border-subtle)] text-[var(--text-muted)] hover:text-[var(--text-main)] transition-colors cursor-pointer"
                        >
                          <Pencil className="w-3.5 h-3.5" />
                        </button>
                      </PermissionGate>
                      <PermissionGate perm={PERMS.LIVE_DELETE}>
                        <button
                          type="button"
                          onClick={(e) => void handleDelete(e, room)}
                          title="删除"
                          className="p-1.5 rounded-lg bg-[var(--surface)] hover:bg-[var(--badge-rose-bg)] border border-[var(--border-subtle)] text-[var(--text-muted)] hover:text-[var(--tone-rose-text)] transition-colors cursor-pointer"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </PermissionGate>
                    </div>
                  </div>
                </div>
              </motion.div>
            );
          })}
        </motion.div>
      )}

      {/* Add / Edit Modal */}
      <Modal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        title={editingRoom ? `编辑直播间 · ${editingRoom.anchor_name}` : "新增监控直播间"}
      >
        <form onSubmit={handleSubmitRoom} className="space-y-4">
          {brands.length > 0 && (
            <div>
              <label className="block text-xs font-medium text-[var(--text-muted)] mb-1.5">
                所属品牌 {!editingRoom && !isSuperAdmin && brands.length > 1 ? "*" : ""}
              </label>
              {editingRoom && !(isSuperAdmin || brands.length > 1) ? (
                <div className="px-3.5 py-2.5 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-sm text-[var(--text-secondary)]">
                  {editingRoom.brand_name ||
                    (editingRoom.brand_id ? brandMap.get(editingRoom.brand_id)?.name : null) ||
                    "未绑定品牌"}
                </div>
              ) : (
                <select
                  value={modalBrandId}
                  onChange={(e) => handleModalBrandChange(e.target.value)}
                  disabled={!isSuperAdmin && brands.length === 1}
                  className="w-full px-3.5 py-2.5 rounded-xl theme-select text-sm disabled:opacity-75"
                >
                  {!editingRoom && (isSuperAdmin || brands.length > 1) && (
                    <option value="">
                      {isSuperAdmin ? "默认首个启用品牌（或选择品牌）" : "请选择所属品牌"}
                    </option>
                  )}
                  {brands.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name}
                    </option>
                  ))}
                </select>
              )}
            </div>
          )}

          {!editingRoom && (
            <div>
              <label className="block text-xs font-medium text-[var(--text-muted)] mb-1.5">
                快手号 / 主页链接 / 直播间链接 *
              </label>
              <input
                type="text"
                value={inputRaw}
                onChange={(e) => setInputRaw(e.target.value)}
                placeholder="如 123456789 或 https://live.kuaishou.com/u/xxx"
                className="w-full px-3.5 py-2.5 rounded-xl theme-input text-sm"
              />
            </div>
          )}

          <div>
            <label className="block text-xs font-medium text-[var(--text-muted)] mb-1.5">
              主播备注名称（留空则自动解析）
            </label>
            <input
              type="text"
              value={anchorName}
              onChange={(e) => setAnchorName(e.target.value)}
              placeholder="如：红脉官方旗舰号"
              className="w-full px-3.5 py-2.5 rounded-xl theme-input text-sm"
            />
          </div>

          {editingRoom && (
            <div>
              <label className="block text-xs font-medium text-[var(--text-muted)] mb-1.5">
                直播间跳转链接
              </label>
              <input
                type="text"
                value={liveUrlInput}
                onChange={(e) => setLiveUrlInput(e.target.value)}
                placeholder="https://live.kuaishou.com/u/3x..."
                className="w-full px-3.5 py-2.5 rounded-xl theme-input text-sm"
              />
              <p className="mt-1 text-[11px] text-[var(--text-muted)]">
                若快手网页直链提示“错误代码22”，可粘贴含 3x 标识的快手直播间链接（如 https://live.kuaishou.com/u/3x...）；未填入时点击卡片将自动打开快手直播搜索页。
              </p>
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="block text-xs font-medium text-[var(--text-muted)] mb-1.5">
                探测方式
              </label>
              <select
                value={probeMode}
                onChange={(e) => setProbeMode(e.target.value as LiveProbeMode)}
                className="w-full px-3.5 py-2.5 rounded-xl theme-select text-sm"
              >
                {LIVE_PROBE_MODE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="block text-xs font-medium text-[var(--text-muted)] mb-1.5">
                飞书通知时机
              </label>
              <select
                value={notifyEvents}
                onChange={(e) => setNotifyEvents(e.target.value as LiveNotifyEvents)}
                className="w-full px-3.5 py-2.5 rounded-xl theme-select text-sm"
              >
                <option value="both">开播与下播均通知</option>
                <option value="live_start">仅开播时通知</option>
                <option value="live_end">仅下播时通知</option>
              </select>
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="block text-xs font-medium text-[var(--text-muted)] mb-1.5">
                飞书通知组（可多选）
              </label>
              <div className="flex flex-wrap gap-1.5">
                {availableModalGroups.length === 0 ? (
                  <span className="text-xs text-[var(--text-muted)]">暂无可选飞书通知组</span>
                ) : (
                  availableModalGroups.map((g) => {
                    const checked = feishuGroupIds.includes(g.id);
                    return (
                      <label
                        key={g.id}
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-xs cursor-pointer transition ${
                          checked
                            ? "border-[var(--accent-1)] bg-[var(--accent-1)]/15 text-[var(--text-main)]"
                            : "border-[var(--border-subtle)] bg-[var(--surface)] text-[var(--text-secondary)]"
                        }`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() =>
                            setFeishuGroupIds((prev) =>
                              prev.includes(g.id)
                                ? prev.filter((id) => id !== g.id)
                                : [...prev, g.id]
                            )
                          }
                          className="accent-[var(--accent-1)]"
                        />
                        <span>
                          {g.name}
                          {g.brand_name ? ` (${g.brand_name})` : ""}
                        </span>
                      </label>
                    );
                  })
                )}
              </div>
            </div>

            <div>
              <label className="block text-xs font-medium text-[var(--text-muted)] mb-1.5">
                单间防抖阈值（连续几次变更触发，留空走全局）
              </label>
              <input
                type="number"
                min={1}
                max={20}
                value={debounceThreshold}
                onChange={(e) => setDebounceThreshold(e.target.value)}
                placeholder="默认 2"
                className="w-full px-3.5 py-2.5 rounded-xl theme-input text-sm"
              />
            </div>
          </div>

          <div>
            <label className="flex items-center gap-2 text-sm text-[var(--text-main)] cursor-pointer">
              <input
                type="checkbox"
                checked={isMonitoring}
                onChange={(e) => setIsMonitoring(e.target.checked)}
                className="accent-[var(--accent-1)]"
              />
              启用监控轮询
            </label>
          </div>

          <div className="flex justify-end gap-2.5 pt-2">
            <button
              type="button"
              onClick={() => setModalOpen(false)}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={saving}
              className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-60 cursor-pointer"
            >
              {saving ? "保存中..." : "确认保存"}
            </button>
          </div>
        </form>
      </Modal>

      {/* DSP Import Modal */}
      <Modal
        open={importModalOpen}
        onClose={() => setImportModalOpen(false)}
        title="从金牛账户导入授权达人"
        maxWidthClass="max-w-2xl"
      >
        <div className="space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            {brands.length > 0 && (
              <div>
                <label className="block text-xs font-medium text-[var(--text-muted)] mb-1">
                  所属品牌
                </label>
                <select
                  value={importBrandId}
                  onChange={(e) => handleImportBrandChange(e.target.value)}
                  disabled={!isSuperAdmin && brands.length === 1}
                  className="w-full px-3 py-2 rounded-xl theme-select text-sm disabled:opacity-75"
                >
                  {isSuperAdmin && <option value="">全部品牌（按达人所属品牌自动归属）</option>}
                  {brands.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name}
                    </option>
                  ))}
                </select>
              </div>
            )}
            <div className="flex items-end">
              <button
                type="button"
                onClick={() => void loadDspTalents(importBrandId, true)}
                disabled={importLoading}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl theme-btn-secondary text-xs font-medium disabled:opacity-60 cursor-pointer"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${importLoading ? "animate-spin" : ""}`} />
                重新拉取达人列表
              </button>
            </div>
          </div>

          <div className="flex items-center justify-between gap-2 text-xs">
            <span className="text-[var(--text-muted)]">
              共 {importTalents.length} 位达人（可导入 {selectableImportCount} 位，已选{" "}
              {selectedTalentIds.size} 位）
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={handleSelectAllTalents}
                disabled={selectableImportCount === 0}
                className="px-2.5 py-1 rounded-lg theme-btn-secondary text-xs disabled:opacity-50 cursor-pointer"
              >
                全选
              </button>
              <button
                type="button"
                onClick={handleInvertTalents}
                disabled={selectableImportCount === 0}
                className="px-2.5 py-1 rounded-lg theme-btn-secondary text-xs disabled:opacity-50 cursor-pointer"
              >
                反选
              </button>
            </div>
          </div>

          {importLoading ? (
            <div className="text-center py-10 text-sm text-[var(--text-muted)]">
              正在拉取磁力金牛授权达人...
            </div>
          ) : importError ? (
            <div className="rounded-xl border badge-rose p-4 text-xs">{importError}</div>
          ) : importTalents.length === 0 ? (
            <div className="text-center py-10 text-sm text-[var(--text-muted)] rounded-xl border border-dashed border-[var(--border-subtle)]">
              未查询到可用的金牛授权达人
            </div>
          ) : (
            <div className="space-y-2 max-h-64 overflow-y-auto pr-1">
              {importTalents.map((t) => {
                const checked = selectedTalentIds.has(t.user_id);
                return (
                  <label
                    key={t.user_id}
                    className={`flex items-center justify-between gap-3 p-3 rounded-xl border transition-colors ${
                      t.already_monitored
                        ? "border-[var(--border-subtle)] bg-[var(--surface-inset)] opacity-75 cursor-not-allowed"
                        : checked
                        ? "border-[var(--accent-1)] bg-[var(--surface-hover)] cursor-pointer"
                        : "border-[var(--border-subtle)] bg-[var(--surface)] hover:bg-[var(--surface-hover)] cursor-pointer"
                    }`}
                  >
                    <div className="flex items-center gap-3 min-w-0">
                      <input
                        type="checkbox"
                        checked={t.already_monitored ? false : checked}
                        disabled={t.already_monitored}
                        onChange={() => handleToggleTalentSelection(t.user_id)}
                        className="accent-[var(--accent-1)] shrink-0"
                      />
                      <AnchorAvatar
                        src={t.avatar_url}
                        name={t.user_name}
                        isLive={t.living}
                        sizeClass="w-9 h-9 rounded-lg text-xs"
                      />
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <span className="text-sm font-semibold text-[var(--text-main)] truncate">
                            {t.user_name}
                          </span>
                          {t.brand_name && (
                            <span className="text-[10px] px-1.5 py-0.5 rounded-full border badge-violet font-medium shrink-0">
                              {t.brand_name}
                            </span>
                          )}
                        </div>
                        <div className="text-[11px] text-[var(--text-muted)] font-mono truncate">
                          ID: {t.user_id}
                          {t.fans_count !== null && t.fans_count !== undefined
                            ? ` · 粉丝 ${t.fans_count}`
                            : ""}
                        </div>
                      </div>
                    </div>

                    <div className="flex items-center gap-1.5 shrink-0">
                      <StatusBadge variant={t.living ? "emerald" : "slate"}>
                        {t.living ? "直播中" : "未开播"}
                      </StatusBadge>
                      {t.already_monitored && <StatusBadge variant="sky">已监控</StatusBadge>}
                    </div>
                  </label>
                );
              })}
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-2 border-t border-[var(--border-subtle)]">
            <div>
              <label className="block text-xs font-medium text-[var(--text-muted)] mb-1">
                绑定飞书通知组（可多选）
              </label>
              <div className="flex flex-wrap gap-1.5">
                {availableImportGroups.length === 0 ? (
                  <span className="text-xs text-[var(--text-muted)]">暂无可选飞书通知组</span>
                ) : (
                  availableImportGroups.map((g) => {
                    const checked = importFeishuGroupIds.includes(g.id);
                    return (
                      <label
                        key={g.id}
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-xs cursor-pointer transition ${
                          checked
                            ? "border-[var(--accent-1)] bg-[var(--accent-1)]/15 text-[var(--text-main)]"
                            : "border-[var(--border-subtle)] bg-[var(--surface)] text-[var(--text-secondary)]"
                        }`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() =>
                            setImportFeishuGroupIds((prev) =>
                              prev.includes(g.id)
                                ? prev.filter((id) => id !== g.id)
                                : [...prev, g.id]
                            )
                          }
                          className="accent-[var(--accent-1)]"
                        />
                        <span>
                          {g.name}
                          {g.brand_name ? ` (${g.brand_name})` : ""}
                        </span>
                      </label>
                    );
                  })
                )}
              </div>
            </div>
            <div>
              <label className="block text-xs font-medium text-[var(--text-muted)] mb-1">
                飞书通知时机
              </label>
              <select
                value={importNotifyEvents}
                onChange={(e) => setImportNotifyEvents(e.target.value as LiveNotifyEvents)}
                className="w-full px-3 py-2 rounded-xl theme-select text-sm"
              >
                <option value="both">开播与下播均通知</option>
                <option value="live_start">仅开播时通知</option>
                <option value="live_end">仅下播时通知</option>
              </select>
            </div>
          </div>

          <div className="flex justify-end gap-2.5 pt-2">
            <button
              type="button"
              onClick={() => setImportModalOpen(false)}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
            >
              取消
            </button>
            <button
              type="button"
              onClick={() => void handleSubmitImport()}
              disabled={importing || selectedTalentIds.size === 0}
              className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-60 cursor-pointer"
            >
              {importing ? "导入中..." : "一键导入所选达人"}
            </button>
          </div>
        </div>
      </Modal>

      {/* Logs Modal */}
      <Modal
        open={Boolean(logsRoom)}
        onClose={() => setLogsRoom(null)}
        title={`状态与异常日志 · ${logsRoom?.anchor_name || ""}`}
        maxWidthClass="max-w-2xl"
      >
        {logsLoading ? (
          <div className="text-center py-10 text-sm text-[var(--text-muted)]">加载日志中...</div>
        ) : logs.length === 0 ? (
          <div className="text-center py-10 text-sm text-[var(--text-muted)]">暂无状态变更或异常日志</div>
        ) : (
          <div className="space-y-2.5 max-h-[60vh] overflow-y-auto pr-1">
            {logs.map((log) => {
              const errorSummary =
                typeof log.detail?.error === "string"
                  ? log.detail.error
                  : typeof log.detail?.web_error === "string"
                  ? log.detail.web_error
                  : null;

              return (
                <div
                  key={log.id}
                  className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] p-3 text-xs space-y-1.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span
                      className={`font-semibold ${
                        log.event_type === "live_start"
                          ? "text-[var(--tone-emerald-text)]"
                          : log.event_type === "live_end"
                          ? "text-[var(--tone-amber-text)]"
                          : log.event_type === "check_error" || log.event_type === "auth_paused"
                          ? "text-[var(--tone-rose-text)]"
                          : log.event_type === "auth_resumed"
                          ? "text-[var(--tone-emerald-text)]"
                          : "text-[var(--tone-sky-text)]"
                      }`}
                    >
                      {getLogEventLabel(log.event_type)}（{getLogStatusLabel(log.status)}）
                    </span>
                    <span className="text-[var(--text-muted)]">{formatDateTime(log.created_at)}</span>
                  </div>
                  <div className="text-[var(--text-muted)] flex items-center gap-3 flex-wrap">
                    <span>数据源: {getLiveLogSourceLabel(log.source_used)}</span>
                    {log.duration_seconds !== null && log.duration_seconds !== undefined && (
                      <span>本场时长: {formatDuration(log.duration_seconds)}</span>
                    )}
                  </div>
                  {errorSummary && (
                    <div className="rounded-lg border badge-amber px-2.5 py-1.5 text-[11px] font-medium">
                      异常原因：{errorSummary}
                    </div>
                  )}
                  {log.detail && (
                    <details className="mt-1">
                      <summary className="text-[11px] text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer select-none">
                        查看原始详情
                      </summary>
                      <pre className="mt-1.5 p-2 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-[11px] text-[var(--text-secondary)] overflow-x-auto">
                        {JSON.stringify(log.detail, null, 2)}
                      </pre>
                    </details>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </Modal>
    </div>
  );
}
