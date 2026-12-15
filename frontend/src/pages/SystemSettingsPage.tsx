import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  Edit3,
  Globe,
  KeyRound,
  Plus,
  Power,
  QrCode,
  RefreshCw,
  Save,
  Search,
  Settings,
  Sliders,
  Trash2,
  Upload,
  Users,
  Wrench,
} from "lucide-react";
import { useConfirm } from "@/components/ConfirmDialog";
import { CreatorAccountsPanel } from "@/components/CreatorAccountsPanel";
import { GlassCard } from "@/components/GlassCard";
import { Modal } from "@/components/Modal";
import { PasswordInput } from "@/components/PasswordInput";
import { PermissionGate } from "@/components/PermissionGate";
import { StatusBadge } from "@/components/StatusBadge";
import { useToast } from "@/components/Toast";
import { TruncatedText } from "@/components/TruncatedText";
import { api, unwrapList } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import {
  BUILTIN_PACKAGING_KINDS,
  formatBalance,
  formatDateTime,
  getPackagingKindLabel,
} from "@/lib/format";
import { PERMS } from "@/lib/permissions";
import type {
  BrandItem,
  CredentialPoolItem,
  CredentialPoolListResponse,
  CredentialStatusItem,
  FeishuGroup,
  FieldMappingRule,
  KuaishouOAuthAccountItem,
  ClashProxyGroupItem,
  ClashProxyNodeItem,
  LiveMonitorWindowConfig,
  SandbaseAgencyImportResult,
  SandbaseClashNodesResult,
  SandbaseClashSelectNodeResult,
  SandbaseLocalProxyDetectResult,
  SandbaseNetworkConfig,
  SandbaseNetworkTestResult,
  SystemConfigItem,
  WebQrSessionStatus,
  YunyekaAccountInfo,
  YunyekaGoodsItem,
  YunyekaGoodsMapping,
} from "@/types/api";

function poolStatusBadge(status: string, isActive: boolean) {
  if (!isActive || status === "disabled") {
    return <StatusBadge variant="slate">已停用</StatusBadge>;
  }
  if (status === "exhausted") {
    return <StatusBadge variant="amber">额度/余额不足</StatusBadge>;
  }
  if (status === "error") {
    return <StatusBadge variant="crimson">异常/失效</StatusBadge>;
  }
  return <StatusBadge variant="emerald">可用</StatusBadge>;
}

function oauthStatusBadge(status: string) {
  if (status === "valid") return <StatusBadge variant="emerald">授权有效</StatusBadge>;
  if (status === "expiring") return <StatusBadge variant="amber">即将过期</StatusBadge>;
  if (status === "expired") return <StatusBadge variant="crimson">已过期需重授</StatusBadge>;
  return <StatusBadge variant="crimson">异常</StatusBadge>;
}

export function SystemSettingsPage() {
  const { showToast } = useToast();
  const confirm = useConfirm();
  const { can } = useAuth();
  const canOAuthRead = can(PERMS.SYS_OAUTH_READ);
  const canSandbaseRead = can(PERMS.SYS_SANDBASE_READ);
  const canHaichuangRead = can(PERMS.SYS_HAICHUANG_READ);
  const canGoodsRead = can(PERMS.SYS_GOODS_READ);
  const canDspWebRead = can(PERMS.SYS_DSP_WEB_READ);
  const canCreatorRead = can(PERMS.SYS_CREATOR_READ);
  const canParamsRead = can(PERMS.SYS_PARAMS_READ);
  const canSessionAlertRead = can(PERMS.SYS_SESSION_ALERT_READ);
  const canAnyCredRead = canOAuthRead || canSandbaseRead || canHaichuangRead || canDspWebRead;
  const [loading, setLoading] = useState(true);
  const [checkingYunyeka, setCheckingYunyeka] = useState(false);
  const [testingPoolId, setTestingPoolId] = useState<number | null>(null);
  const mountedRef = useRef(true);
  const loadSeqRef = useRef(0);
  const yunyekaProbeSeqRef = useRef(0);
  const [credStatus, setCredStatus] = useState<Record<string, CredentialStatusItem>>({});
  const [brands, setBrands] = useState<BrandItem[]>([]);

  // 1. Kuaishou Marketing Platform Global Website App
  const [ksAppId, setKsAppId] = useState("");
  const [ksSecret, setKsSecret] = useState("");
  const [savingApp, setSavingApp] = useState(false);
  const [unlockedCredInputs, setUnlockedCredInputs] = useState<Record<string, boolean>>({});

  // Kuaishou Multi-Account OAuth (Linked to Brand)
  const [oauthAccounts, setOauthAccounts] = useState<KuaishouOAuthAccountItem[]>([]);
  const [expandedAdvAccountId, setExpandedAdvAccountId] = useState<number | null>(null);
  const [bindAccountName, setBindAccountName] = useState("");
  const [bindBrandId, setBindBrandId] = useState<string>("");
  const [bindAuthCode, setBindAuthCode] = useState("");
  const [bindingAccount, setBindingAccount] = useState(false);

  // 2. Credential Pools (SandBase / 嗨创 / Web Sessions)
  const [sandbasePool, setSandbasePool] = useState<CredentialPoolItem[]>([]);
  const [newSbLabel, setNewSbLabel] = useState("");
  const [newSbKey, setNewSbKey] = useState("");
  const [addingSb, setAddingSb] = useState(false);

  // SandBase Overseas Relay / Proxy Config
  const [sbNetworkOpen, setSbNetworkOpen] = useState(false);
  const [sbNetwork, setSbNetwork] = useState<SandbaseNetworkConfig | null>(null);
  const [sbMode, setSbMode] = useState<"direct" | "proxy" | "relay">("direct");
  const [sbBaseUrlInput, setSbBaseUrlInput] = useState("");
  const [sbProxyUrlInput, setSbProxyUrlInput] = useState("");
  const [sbClearProxy, setSbClearProxy] = useState(false);
  const [savingSbNetwork, setSavingSbNetwork] = useState(false);
  const [testingSbNetwork, setTestingSbNetwork] = useState(false);
  const [detectingSbProxy, setDetectingSbProxy] = useState(false);
  const [importingAgency, setImportingAgency] = useState(false);
  const [refreshingNodes, setRefreshingNodes] = useState(false);
  const [switchingNode, setSwitchingNode] = useState(false);
  const [sbTestResult, setSbTestResult] = useState<SandbaseNetworkTestResult | null>(null);
  const [clashGroups, setClashGroups] = useState<ClashProxyGroupItem[]>([]);
  const [clashNodes, setClashNodes] = useState<ClashProxyNodeItem[]>([]);
  const [clashControllerReachable, setClashControllerReachable] = useState<boolean | null>(null);
  const [selectedClashGroup, setSelectedClashGroup] = useState("");
  const [selectedClashNode, setSelectedClashNode] = useState("");
  const agencyFileInputRef = useRef<HTMLInputElement | null>(null);

  const [haichuangPool, setHaichuangPool] = useState<CredentialPoolItem[]>([]);
  const [haichuangTotalBalance, setHaichuangTotalBalance] = useState<string | null>(null);
  const [yunyekaInfo, setYunyekaInfo] = useState<YunyekaAccountInfo | null>(null);
  const [newHcLabel, setNewHcLabel] = useState("");
  const [newHcTokenId, setNewHcTokenId] = useState("");
  const [newHcTokenKey, setNewHcTokenKey] = useState("");
  const [addingHc, setAddingHc] = useState(false);

  const [dspWebPool, setDspWebPool] = useState<CredentialPoolItem[]>([]);
  const [dspAdvOpen, setDspAdvOpen] = useState(false);
  const [newDspLabel, setNewDspLabel] = useState("");
  const [newDspCookie, setNewDspCookie] = useState("");

  // QR Login Modal
  const [qrModalOpen, setQrModalOpen] = useState(false);
  const [qrSession, setQrSession] = useState<WebQrSessionStatus | null>(null);
  const [qrLabelInput, setQrLabelInput] = useState("");
  const [qrTargetItem, setQrTargetItem] = useState<CredentialPoolItem | null>(null);
  const qrTimerRef = useRef<number | null>(null);

  // 3. Global Monitor & Polling Configs
  const [windowEnabled, setWindowEnabled] = useState(true);
  const [windowStart, setWindowStart] = useState("09:00");
  const [windowEnd, setWindowEnd] = useState("23:00");
  const [debounceCount, setDebounceCount] = useState(2);
  const [debounceRecheckSec, setDebounceRecheckSec] = useState(30);
  const [liveIntervalSec, setLiveIntervalSec] = useState(120);
  const [dashboardRefreshSec, setDashboardRefreshSec] = useState(30);
  const [webCookieEnabled, setWebCookieEnabled] = useState(true);
  const [defaultPickCount, setDefaultPickCount] = useState(10);
  const [yunyekaPollSec, setYunyekaPollSec] = useState(30);
  const [balanceAlertEnabled, setBalanceAlertEnabled] = useState(true);
  const [balanceAlertThreshold, setBalanceAlertThreshold] = useState(50);
  const [balanceAlertFeishuGroupId, setBalanceAlertFeishuGroupId] = useState("");
  const [balanceAlertFeishuGroupIds, setBalanceAlertFeishuGroupIds] = useState<number[]>([]);
  const [sessionAlertEnabled, setSessionAlertEnabled] = useState(true);
  const [sessionAlertFeishuGroupIds, setSessionAlertFeishuGroupIds] = useState<number[]>([]);
  const [feishuGroups, setFeishuGroups] = useState<FeishuGroup[]>([]);
  const [savingConfigs, setSavingConfigs] = useState(false);
  const [savingSessionAlert, setSavingSessionAlert] = useState(false);

  // 4. 嗨创商品配置
  const [goodsSearchKeyword, setGoodsSearchKeyword] = useState("");
  const [goodsSearchId, setGoodsSearchId] = useState("");
  const [goodsList, setGoodsList] = useState<YunyekaGoodsItem[]>([]);
  const [mappings, setMappings] = useState<YunyekaGoodsMapping[]>([]);
  const [loadingGoods, setLoadingGoods] = useState(false);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [selectedGood, setSelectedGood] = useState<YunyekaGoodsItem | null>(null);
  const [draftMapping, setDraftMapping] = useState<Record<string, FieldMappingRule>>({});
  const [displayName, setDisplayName] = useState("");
  const [packagingKindSelect, setPackagingKindSelect] = useState("text_comment");
  const [customPackagingKind, setCustomPackagingKind] = useState("");
  const [customRequiresOverride, setCustomRequiresOverride] = useState<boolean | null>(null);
  const [savingMapping, setSavingMapping] = useState(false);
  const [deletingMappingId, setDeletingMappingId] = useState<number | null>(null);
  const selectGoodSeqRef = useRef(0);

  // Unified Edit Modal State
  type EditTarget =
    | { kind: "global_app"; appId: string }
    | { kind: "oauth_account"; item: KuaishouOAuthAccountItem }
    | { kind: "pool_item"; item: CredentialPoolItem };
  const [editTarget, setEditTarget] = useState<EditTarget | null>(null);
  const [editLabel, setEditLabel] = useState("");
  const [editSecret1, setEditSecret1] = useState("");
  const [editPublicId, setEditPublicId] = useState("");
  const [editBrandId, setEditBrandId] = useState("");
  const [editDspOAuthId, setEditDspOAuthId] = useState("");
  const [savingEdit, setSavingEdit] = useState(false);

  const stopQrPolling = useCallback(() => {
    if (qrTimerRef.current !== null) {
      window.clearInterval(qrTimerRef.current);
      qrTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      stopQrPolling();
    };
  }, [stopQrPolling]);

  const refreshYunyekaLiveInfo = useCallback(async () => {
    if (!canHaichuangRead) return;
    const reqId = ++yunyekaProbeSeqRef.current;
    if (mountedRef.current) {
      setCheckingYunyeka(true);
    }
    try {
      const infoRes = await api
        .get<YunyekaAccountInfo>("/api/v1/packaging/yunyeka/info")
        .catch(() => null);
      if (!mountedRef.current || reqId !== yunyekaProbeSeqRef.current) return;
      setYunyekaInfo(infoRes);

      const hcRes = await api
        .get<CredentialPoolListResponse>("/api/v1/system/credential-pool/yunyeka")
        .catch(() => null);
      if (!mountedRef.current || reqId !== yunyekaProbeSeqRef.current) return;
      if (hcRes) {
        setHaichuangPool(hcRes.items || []);
        setHaichuangTotalBalance(hcRes.total_balance ?? null);
      }
    } finally {
      if (mountedRef.current && reqId === yunyekaProbeSeqRef.current) {
        setCheckingYunyeka(false);
      }
    }
  }, [canHaichuangRead]);

  const loadSavedConfig = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    setLoading(true);
    try {
      const [
        cRes,
        cfgRes,
        mapRes,
        brandRes,
        oauthRes,
        sbRes,
        hcRes,
        dspRes,
        fgRes,
        sbNetRes,
        sessionAlertRes,
      ] = await Promise.allSettled([
        canAnyCredRead
          ? api.get<CredentialStatusItem[] | { items: CredentialStatusItem[] }>(
              "/api/v1/system/credentials"
            )
          : Promise.resolve(null),
        canParamsRead
          ? api.get<SystemConfigItem[] | Record<string, unknown>>("/api/v1/system/configs")
          : Promise.resolve(null),
        canGoodsRead
          ? api.get<YunyekaGoodsMapping[] | { items: YunyekaGoodsMapping[] }>(
              "/api/v1/packaging/yunyeka/mappings"
            )
          : Promise.resolve(null),
        canOAuthRead || canCreatorRead || canDspWebRead
          ? api.get<BrandItem[] | { items: BrandItem[] }>("/api/v1/brands")
          : Promise.resolve(null),
        canOAuthRead || canCreatorRead || canDspWebRead
          ? api.get<KuaishouOAuthAccountItem[]>("/api/v1/system/kuaishou-accounts")
          : Promise.resolve(null),
        canSandbaseRead
          ? api.get<CredentialPoolListResponse>("/api/v1/system/credential-pool/sandbase")
          : Promise.resolve(null),
        canHaichuangRead
          ? api.get<CredentialPoolListResponse>("/api/v1/system/credential-pool/yunyeka")
          : Promise.resolve(null),
        canDspWebRead
          ? api.get<CredentialPoolListResponse>("/api/v1/system/credential-pool/kuaishou_dsp_web")
          : Promise.resolve(null),
        canParamsRead || canSessionAlertRead
          ? api.get<FeishuGroup[] | { items: FeishuGroup[] }>("/api/v1/feishu/groups")
          : Promise.resolve(null),
        canSandbaseRead
          ? api.get<SandbaseNetworkConfig>("/api/v1/system/sandbase/network")
          : Promise.resolve(null),
        canSessionAlertRead
          ? api.get<{ enabled: boolean; feishu_group_ids: number[] }>(
              "/api/v1/system/session-alert-config"
            )
          : Promise.resolve(null),
      ]);

      if (!mountedRef.current || seq !== loadSeqRef.current) return;

      if (cRes.status === "fulfilled" && cRes.value) {
        const creds = Array.isArray(cRes.value) ? cRes.value : cRes.value.items || [];
        const mapCreds: Record<string, CredentialStatusItem> = {};
        for (const c of creds) {
          mapCreds[c.provider] = c;
        }
        setCredStatus(mapCreds);
      }

      if (brandRes.status === "fulfilled" && brandRes.value) {
        const brandList = unwrapList(brandRes.value).items;
        setBrands(brandList);
        setBindBrandId((prev) => prev || (brandList[0] ? String(brandList[0].id) : ""));
      }

      if (oauthRes.status === "fulfilled" && oauthRes.value) {
        setOauthAccounts(Array.isArray(oauthRes.value) ? oauthRes.value : []);
      }
      if (sbRes.status === "fulfilled" && sbRes.value) {
        setSandbasePool(sbRes.value.items || []);
      }
      if (hcRes.status === "fulfilled" && hcRes.value) {
        setHaichuangPool(hcRes.value.items || []);
        setHaichuangTotalBalance(hcRes.value.total_balance ?? null);
      }
      if (dspRes.status === "fulfilled" && dspRes.value) {
        setDspWebPool(dspRes.value.items || []);
      }
      if (fgRes.status === "fulfilled" && fgRes.value) {
        setFeishuGroups(unwrapList(fgRes.value).items);
      }
      if (sbNetRes.status === "fulfilled" && sbNetRes.value) {
        const net = sbNetRes.value;
        setSbNetwork(net);
        setSbBaseUrlInput(net.custom_base_url || "");
        setSbProxyUrlInput("");
        setSbClearProxy(false);
        if (net.effective_mode === "relay") {
          setSbMode("relay");
        } else if (net.effective_mode === "proxy" || net.effective_mode === "relay_and_proxy" || net.agency_yaml_exists) {
          setSbMode("proxy");
        } else {
          setSbMode("direct");
        }
        const groups = net.clash_groups || [];
        const nodes = net.clash_nodes || [];
        setClashGroups(groups);
        setClashNodes(nodes);
        const initGroup = net.selected_group || groups[0]?.name || "";
        setSelectedClashGroup(initGroup);
        const grpObj = groups.find((g) => g.name === initGroup);
        setSelectedClashNode(net.selected_node || grpObj?.now || grpObj?.proxies[0] || nodes[0]?.name || "");
      }

      if (cfgRes.status === "fulfilled" && cfgRes.value) {
        const cfgDict: Record<string, unknown> = {};
        const cfgVal = cfgRes.value;
        if (Array.isArray(cfgVal)) {
          for (const item of cfgVal) cfgDict[item.key] = item.value;
        } else if (cfgVal && typeof cfgVal === "object") {
          Object.assign(cfgDict, cfgVal);
        }

        const win = cfgDict["live_monitor_window"] as LiveMonitorWindowConfig | undefined;
        if (win) {
          setWindowEnabled(Boolean(win.enabled));
          if (win.start) setWindowStart(win.start);
          if (win.end) setWindowEnd(win.end);
        }
        if (typeof cfgDict["live_monitor_debounce_count"] === "number") {
          setDebounceCount(cfgDict["live_monitor_debounce_count"] as number);
        }
        if (typeof cfgDict["live_monitor_debounce_recheck_sec"] === "number") {
          setDebounceRecheckSec(cfgDict["live_monitor_debounce_recheck_sec"] as number);
        }
        if (typeof cfgDict["live_monitor_default_interval_sec"] === "number") {
          setLiveIntervalSec(cfgDict["live_monitor_default_interval_sec"] as number);
        }
        if (typeof cfgDict["live_monitor_dashboard_refresh_sec"] === "number") {
          setDashboardRefreshSec(cfgDict["live_monitor_dashboard_refresh_sec"] as number);
        }
        if (typeof cfgDict["live_monitor_web_cookie_enabled"] === "boolean") {
          setWebCookieEnabled(cfgDict["live_monitor_web_cookie_enabled"] as boolean);
        }
        if (typeof cfgDict["default_comment_pick_count"] === "number") {
          setDefaultPickCount(cfgDict["default_comment_pick_count"] as number);
        }
        if (typeof cfgDict["yunyeka_poll_interval_sec"] === "number") {
          setYunyekaPollSec(cfgDict["yunyeka_poll_interval_sec"] as number);
        }
        if (typeof cfgDict["yunyeka_balance_alert_enabled"] === "boolean") {
          setBalanceAlertEnabled(cfgDict["yunyeka_balance_alert_enabled"] as boolean);
        }
        if (cfgDict["yunyeka_balance_alert_threshold"] !== undefined && cfgDict["yunyeka_balance_alert_threshold"] !== null) {
          const parsed = Number(cfgDict["yunyeka_balance_alert_threshold"]);
          if (!Number.isNaN(parsed)) setBalanceAlertThreshold(parsed);
        }
        if (cfgDict["yunyeka_balance_alert_feishu_group_id"] !== undefined && cfgDict["yunyeka_balance_alert_feishu_group_id"] !== null) {
          setBalanceAlertFeishuGroupId(String(cfgDict["yunyeka_balance_alert_feishu_group_id"]));
        } else {
          setBalanceAlertFeishuGroupId("");
        }
        if (Array.isArray(cfgDict["yunyeka_balance_alert_feishu_group_ids"])) {
          setBalanceAlertFeishuGroupIds(
            (cfgDict["yunyeka_balance_alert_feishu_group_ids"] as unknown[])
              .map((x) => Number(x))
              .filter((n) => Number.isFinite(n) && n > 0)
          );
        } else if (cfgDict["yunyeka_balance_alert_feishu_group_id"]) {
          const gid = Number(cfgDict["yunyeka_balance_alert_feishu_group_id"]);
          setBalanceAlertFeishuGroupIds(Number.isFinite(gid) && gid > 0 ? [gid] : []);
        } else {
          setBalanceAlertFeishuGroupIds([]);
        }
        if (sessionAlertRes.status === "fulfilled" && sessionAlertRes.value) {
          setSessionAlertEnabled(Boolean(sessionAlertRes.value.enabled));
          setSessionAlertFeishuGroupIds(
            (sessionAlertRes.value.feishu_group_ids || []).filter((n) => Number.isFinite(n) && n > 0)
          );
        }
      }

      if (mapRes.status === "fulfilled" && mapRes.value) {
        setMappings(unwrapList(mapRes.value).items);
      }

      const coreFailure =
        cRes.status === "rejected"
          ? cRes.reason
          : cfgRes.status === "rejected"
            ? cfgRes.reason
            : null;
      if (coreFailure) {
        showToast(
          coreFailure instanceof Error ? coreFailure.message : "加载系统配置失败",
          "error"
        );
      }
    } catch (err) {
      if (mountedRef.current && seq === loadSeqRef.current) {
        showToast(err instanceof Error ? err.message : "加载系统配置失败", "error");
      }
    } finally {
      if (mountedRef.current && seq === loadSeqRef.current) {
        setLoading(false);
      }
    }
  }, [
    canAnyCredRead,
    canCreatorRead,
    canDspWebRead,
    canGoodsRead,
    canHaichuangRead,
    canOAuthRead,
    canParamsRead,
    canSandbaseRead,
    showToast,
  ]);

  const loadAll = useCallback(
    async (options?: { probeYunyeka?: boolean }) => {
      const shouldProbe = options?.probeYunyeka ?? true;
      if (shouldProbe) {
        void refreshYunyekaLiveInfo();
      }
      await loadSavedConfig();
    },
    [loadSavedConfig, refreshYunyekaLiveInfo]
  );

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  // Global Marketing Platform App Save / Clear
  const handleSaveGlobalApp = async () => {
    if (!ksAppId.trim()) {
      showToast("请填写磁力引擎网站应用的 APP ID", "warning");
      return;
    }
    setSavingApp(true);
    try {
      await api.put("/api/v1/system/credentials", {
        provider: "kuaishou_open",
        payload: {
          app_id: Number(ksAppId.trim()),
          ...(ksSecret.trim() ? { secret: ksSecret.trim() } : {}),
        },
        meta: { app_id: Number(ksAppId.trim()) },
      });
      setKsAppId("");
      setKsSecret("");
      showToast("磁力引擎开放平台应用配置已加密保存", "success");
      await loadSavedConfig();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存应用配置失败", "error");
    } finally {
      setSavingApp(false);
    }
  };

  const handleClearGlobalApp = async () => {
    const ok = await confirm({
      title: "清除配置确认",
      message: "确认清除磁力引擎开放平台应用配置？",
      confirmText: "确认清除",
      tone: "danger",
    });
    if (!ok) return;
    try {
      await api.delete("/api/v1/system/credentials/kuaishou_open");
      setKsAppId("");
      setKsSecret("");
      showToast("已清除磁力引擎开放平台应用配置", "success");
      await loadSavedConfig();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "清除失败", "error");
    }
  };

  // Multi-account Kuaishou OAuth
  const handleBindOAuthAccount = async () => {
    if (!bindAccountName.trim() || !bindAuthCode.trim()) {
      showToast("请填写账户备注名称与一次性授权码 (auth_code)", "warning");
      return;
    }
    setBindingAccount(true);
    try {
      const created = await api.post<KuaishouOAuthAccountItem>(
        "/api/v1/system/kuaishou-accounts/bind",
        {
          account_name: bindAccountName.trim(),
          brand_id: bindBrandId ? Number(bindBrandId) : null,
          auth_code: bindAuthCode.trim(),
        }
      );
      setBindAccountName("");
      setBindAuthCode("");
      showToast(
        `授权成功，已自动同步 ${created.advertiser_count} 个广告主 ID`,
        "success"
      );
      await loadSavedConfig();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "授权绑定失败", "error");
    } finally {
      setBindingAccount(false);
    }
  };

  const handleSyncAdvertisers = async (accountId: number) => {
    try {
      const res = await api.post<KuaishouOAuthAccountItem>(
        `/api/v1/system/kuaishou-accounts/${accountId}/sync-advertisers`,
        {}
      );
      showToast(`已同步 ${res.advertiser_count} 个广告主 ID`, "success");
      await loadSavedConfig();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "同步广告主失败", "error");
    }
  };

  const handleRefreshOAuthAccount = async (accountId: number) => {
    try {
      await api.post(`/api/v1/system/kuaishou-accounts/${accountId}/refresh`, {});
      showToast("授权令牌已立即刷新", "success");
      await loadSavedConfig();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "刷新授权失败", "error");
    }
  };

  const handleDeleteOAuthAccount = async (accountId: number) => {
    const ok = await confirm({
      title: "解除授权确认",
      message: "确认解除该快手账户授权？",
      confirmText: "确认解除",
      tone: "danger",
    });
    if (!ok) return;
    try {
      await api.delete(`/api/v1/system/kuaishou-accounts/${accountId}`);
      showToast("已解除授权", "success");
      await loadSavedConfig();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "解除授权失败", "error");
    }
  };

  // Credential Pool CRUD
  const handleAddSandbase = async () => {
    if (!newSbKey.trim()) {
      showToast("请输入 SandBase API Key", "warning");
      return;
    }
    setAddingSb(true);
    try {
      await api.post("/api/v1/system/credential-pool/sandbase", {
        label: newSbLabel.trim() || `SandBase Key #${sandbasePool.length + 1}`,
        payload: { api_key: newSbKey.trim() },
      });
      setNewSbLabel("");
      setNewSbKey("");
      showToast("SandBase Key 已加密加入凭据池", "success");
      await loadSavedConfig();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "添加失败", "error");
    } finally {
      setAddingSb(false);
    }
  };

  const handleSaveSandbaseNetwork = async () => {
    setSavingSbNetwork(true);
    try {
      const payload =
        sbMode === "direct"
          ? { base_url: "", clear_proxy: true }
          : sbMode === "relay"
            ? { base_url: sbBaseUrlInput.trim(), clear_proxy: true }
            : {
                base_url: "",
                proxy_url: sbClearProxy ? undefined : sbProxyUrlInput.trim() || undefined,
                clear_proxy: sbClearProxy,
              };
      const updated = await api.put<SandbaseNetworkConfig>("/api/v1/system/sandbase/network", payload);
      setSbNetwork(updated);
      setSbBaseUrlInput(updated.custom_base_url || "");
      setSbProxyUrlInput("");
      setSbClearProxy(false);
      setSbTestResult(null);
      showToast("SandBase 海外出口配置已保存", "success");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存出口配置失败", "error");
    } finally {
      setSavingSbNetwork(false);
    }
  };

  const handleTestSandbaseNetwork = async () => {
    setTestingSbNetwork(true);
    setSbTestResult(null);
    try {
      const payload =
        sbMode === "direct"
          ? { base_url: "", clear_proxy: true }
          : sbMode === "relay"
            ? { base_url: sbBaseUrlInput.trim(), clear_proxy: true }
            : {
                base_url: "",
                proxy_url: sbClearProxy ? undefined : sbProxyUrlInput.trim() || undefined,
                clear_proxy: sbClearProxy,
              };
      const res = await api.post<SandbaseNetworkTestResult>(
        "/api/v1/system/sandbase/network/test",
        payload
      );
      setSbTestResult(res);
      showToast(res.message, res.ok && !res.is_mainland_cn ? "success" : "warning");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "连通性测试失败", "error");
    } finally {
      setTestingSbNetwork(false);
    }
  };

  const handleDetectLocalProxy = async () => {
    setDetectingSbProxy(true);
    try {
      const res = await api.get<SandbaseLocalProxyDetectResult>(
        "/api/v1/system/sandbase/network/detect-local"
      );
      if (res.found && res.proxy_url) {
        setSbMode("proxy");
        setSbProxyUrlInput(res.proxy_url);
        setSbClearProxy(false);
        showToast(res.message, "success");
      } else {
        showToast(res.message, "warning");
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : "检测本机代理失败", "error");
    } finally {
      setDetectingSbProxy(false);
    }
  };

  const handleImportAgencyYaml = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setImportingAgency(true);
    try {
      const formData = new FormData();
      formData.append("file", file);
      const res = await api.upload<SandbaseAgencyImportResult>(
        "/api/v1/system/sandbase/network/import-agency",
        formData
      );
      setSbMode("proxy");
      setClashGroups(res.groups || []);
      setClashNodes(res.nodes || []);
      setClashControllerReachable(res.controller_reachable);
      setSelectedClashGroup(res.selected_group || res.groups?.[0]?.name || "");
      setSelectedClashNode(res.selected_node || "");
      setSbProxyUrlInput("");
      setSbClearProxy(false);
      setSbTestResult(null);
      const net = await api.get<SandbaseNetworkConfig>("/api/v1/system/sandbase/network");
      setSbNetwork(net);
      showToast(res.message, "success");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "导入 agency.yaml 失败", "error");
    } finally {
      setImportingAgency(false);
    }
  };

  const handleRefreshClashNodes = async () => {
    setRefreshingNodes(true);
    try {
      const res = await api.get<SandbaseClashNodesResult>(
        "/api/v1/system/sandbase/network/nodes"
      );
      setClashGroups(res.groups || []);
      setClashNodes(res.nodes || []);
      setClashControllerReachable(res.controller_reachable);
      if (res.selected_group) setSelectedClashGroup(res.selected_group);
      if (res.selected_node) setSelectedClashNode(res.selected_node);
      showToast(res.message, res.controller_reachable ? "success" : "info");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "刷新节点失败", "error");
    } finally {
      setRefreshingNodes(false);
    }
  };

  const handleSelectClashNode = async () => {
    if (!selectedClashGroup || !selectedClashNode) {
      showToast("请先选择策略组和出口节点", "warning");
      return;
    }
    setSwitchingNode(true);
    try {
      const res = await api.put<SandbaseClashSelectNodeResult>(
        "/api/v1/system/sandbase/network/select-node",
        { group_name: selectedClashGroup, node_name: selectedClashNode }
      );
      showToast(res.message, res.switched_live ? "success" : "warning");
      setSbTestResult(null);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "切换节点失败", "error");
    } finally {
      setSwitchingNode(false);
    }
  };

  const handleAddHaichuang = async () => {
    if (!newHcTokenId.trim() || !newHcTokenKey.trim()) {
      showToast("请填写嗨创 TokenID 与 TokenKey", "warning");
      return;
    }
    setAddingHc(true);
    try {
      const created = await api.post<CredentialPoolItem>(
        "/api/v1/system/credential-pool/yunyeka",
        {
          label: newHcLabel.trim() || `嗨创账号 ${newHcTokenId.trim()}`,
          public_identifier: newHcTokenId.trim(),
          payload: { tokenId: newHcTokenId.trim(), tokenKey: newHcTokenKey.trim() },
        }
      );
      await api.post(`/api/v1/system/credential-pool/${created.id}/test`, {}).catch(() => null);
      setNewHcLabel("");
      setNewHcTokenId("");
      setNewHcTokenKey("");
      showToast("嗨创账号已加密加入凭据池", "success");
      await loadAll();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "添加失败", "error");
    } finally {
      setAddingHc(false);
    }
  };

  const handleAddWebCookieManual = async (
    provider: "kuaishou_dsp_web",
    label: string,
    cookie: string
  ) => {
    if (!cookie.trim()) {
      showToast("请粘贴 Cookie 内容", "warning");
      return;
    }
    try {
      await api.post(`/api/v1/system/credential-pool/${provider}`, {
        ...(label.trim() ? { label: label.trim() } : {}),
        payload: { cookie: cookie.trim() },
      });
      setNewDspLabel("");
      setNewDspCookie("");
      showToast("网页登录态已加密保存", "success");
      await loadSavedConfig();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存失败", "error");
    }
  };

  const handleTogglePoolActive = async (item: CredentialPoolItem) => {
    try {
      await api.put(`/api/v1/system/credential-pool/${item.id}`, {
        is_active: !item.is_active,
      });
      await loadSavedConfig();
      if (item.provider === "yunyeka") {
        void refreshYunyekaLiveInfo();
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : "切换状态失败", "error");
    }
  };

  const handleTestPoolItem = async (item: CredentialPoolItem) => {
    setTestingPoolId(item.id);
    try {
      const tested = await api.post<CredentialPoolItem>(
        `/api/v1/system/credential-pool/${item.id}/test`,
        {}
      );
      if (tested.status === "error" || tested.status === "exhausted" || tested.last_error) {
        showToast(
          tested.last_error ||
            (tested.status === "exhausted" ? "额度已耗尽" : "检测失败"),
          "warning"
        );
      } else {
        showToast("检测通过，状态已更新", "success");
      }
      await loadSavedConfig();
      if (item.provider === "yunyeka") {
        void refreshYunyekaLiveInfo();
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : "检测失败", "error");
    } finally {
      setTestingPoolId((prev) => (prev === item.id ? null : prev));
    }
  };

  const handleDeletePoolItem = async (item: CredentialPoolItem) => {
    const ok = await confirm({
      title: "清除凭据确认",
      message: `确认清除「${item.label}」？`,
      confirmText: "确认清除",
      tone: "danger",
    });
    if (!ok) return;
    try {
      await api.delete(`/api/v1/system/credential-pool/${item.id}`);
      showToast("已清除该条配置", "success");
      await loadSavedConfig();
      if (item.provider === "yunyeka") {
        void refreshYunyekaLiveInfo();
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : "清除失败", "error");
    }
  };

  // Web QR Login
  const handleOpenQrModal = async (
    provider: "kuaishou_dsp_web",
    targetItem: CredentialPoolItem | null = null
  ) => {
    stopQrPolling();
    setQrSession(null);
    setQrTargetItem(targetItem);
    setQrModalOpen(true);
    try {
      const started = await api.post<WebQrSessionStatus>(
        `/api/v1/system/web-login/${provider}/qr/start`,
        {
          label: targetItem ? targetItem.label : qrLabelInput.trim() || undefined,
          ...(targetItem ? { target_item_id: targetItem.id } : {}),
        }
      );
      setQrSession(started);
      qrTimerRef.current = window.setInterval(async () => {
        try {
          const poll = await api.get<WebQrSessionStatus>(
            `/api/v1/system/web-login/qr/${started.session_id}/status`
          );
          setQrSession(poll);
          if (poll.status === "confirmed") {
            stopQrPolling();
            showToast(
              targetItem
                ? `重新扫码续登成功：${targetItem.label}`
                : `扫码登录成功，已绑定账号：${poll.label}`,
              "success"
            );
            setQrModalOpen(false);
            setQrTargetItem(null);
            setQrLabelInput("");
            await loadSavedConfig();
          } else if (poll.status === "expired" || poll.status === "error") {
            stopQrPolling();
          }
        } catch {
          stopQrPolling();
        }
      }, 2000);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "启动扫码登录失败", "error");
      setQrModalOpen(false);
    }
  };

  const openEditGlobalApp = () => {
    const appId =
      credStatus["kuaishou_open"]?.meta?.app_id ||
      credStatus["kuaishou_open"]?.masked_summary?.app_id ||
      "";
    setEditTarget({ kind: "global_app", appId: String(appId) });
    setEditPublicId(String(appId));
    setEditSecret1("");
  };

  const openEditOAuthAccount = (acc: KuaishouOAuthAccountItem) => {
    setEditTarget({ kind: "oauth_account", item: acc });
    setEditLabel(acc.account_name);
    setEditBrandId(acc.brand_id ? String(acc.brand_id) : "");
    setEditSecret1("");
  };

  const openEditPoolItem = (item: CredentialPoolItem) => {
    setEditTarget({ kind: "pool_item", item });
    setEditLabel(item.label);
    setEditPublicId(item.public_identifier || item.masked_summary?.tokenId || "");
    const rawBid = (item.meta as Record<string, unknown> | undefined)?.brand_id;
    setEditBrandId(rawBid ? String(rawBid) : "");
    const rawOaid = (item.meta as Record<string, unknown> | undefined)?.oauth_account_id;
    setEditDspOAuthId(rawOaid ? String(rawOaid) : "");
    setEditSecret1("");
  };

  const handleSaveEditModal = async () => {
    if (!editTarget) return;
    setSavingEdit(true);
    try {
      if (editTarget.kind === "global_app") {
        if (!editPublicId.trim()) {
          showToast("APP ID 不能为空", "warning");
          setSavingEdit(false);
          return;
        }
        await api.put("/api/v1/system/credentials", {
          provider: "kuaishou_open",
          payload: {
            app_id: Number(editPublicId.trim()),
            ...(editSecret1.trim() ? { secret: editSecret1.trim() } : {}),
          },
          meta: { app_id: Number(editPublicId.trim()) },
        });
        showToast("全局网站应用配置已更新", "success");
      } else if (editTarget.kind === "oauth_account") {
        if (!editLabel.trim()) {
          showToast("账户备注名称不能为空", "warning");
          setSavingEdit(false);
          return;
        }
        await api.put(`/api/v1/system/kuaishou-accounts/${editTarget.item.id}`, {
          account_name: editLabel.trim(),
          brand_id: editBrandId ? Number(editBrandId) : null,
          ...(editSecret1.trim() ? { auth_code: editSecret1.trim() } : {}),
        });
        showToast("快手授权账户信息已更新", "success");
      } else if (editTarget.kind === "pool_item") {
        if (!editLabel.trim()) {
          showToast("备注名称不能为空", "warning");
          setSavingEdit(false);
          return;
        }
        const p = editTarget.item.provider;
        let payload: Record<string, unknown> | undefined;
        if (p === "sandbase") {
          if (editSecret1.trim()) payload = { api_key: editSecret1.trim() };
        } else if (p === "yunyeka") {
          if (editPublicId.trim() || editSecret1.trim()) {
            payload = {
              ...(editPublicId.trim() ? { tokenId: editPublicId.trim() } : {}),
              ...(editSecret1.trim() ? { tokenKey: editSecret1.trim() } : {}),
            };
          }
        } else {
          if (editSecret1.trim()) payload = { cookie: editSecret1.trim() };
        }
        await api.put(`/api/v1/system/credential-pool/${editTarget.item.id}`, {
          label: editLabel.trim(),
          ...(p === "yunyeka" && editPublicId.trim()
            ? { public_identifier: editPublicId.trim() }
            : {}),
          ...(p === "kuaishou_dsp_web"
            ? {
                meta: {
                  brand_id: editBrandId ? Number(editBrandId) : null,
                  oauth_account_id: editDspOAuthId ? Number(editDspOAuthId) : null,
                },
              }
            : {}),
          ...(payload ? { payload } : {}),
        });
        showToast("配置条目已更新", "success");
      }
      setEditTarget(null);
      await loadSavedConfig();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存修改失败", "error");
    } finally {
      setSavingEdit(false);
    }
  };

  // Global Monitor & Polling
  const handleSaveConfigs = async () => {
    setSavingConfigs(true);
    try {
      await api.put("/api/v1/system/configs", {
        configs: {
          live_monitor_window: {
            enabled: windowEnabled,
            start: windowStart,
            end: windowEnd,
          },
          live_monitor_debounce_count: debounceCount,
          live_monitor_debounce_recheck_sec: debounceRecheckSec,
          live_monitor_default_interval_sec: liveIntervalSec,
          live_monitor_dashboard_refresh_sec: dashboardRefreshSec,
          live_monitor_web_cookie_enabled: webCookieEnabled,
          default_comment_pick_count: defaultPickCount,
          yunyeka_poll_interval_sec: yunyekaPollSec,
          yunyeka_balance_alert_enabled: balanceAlertEnabled,
          yunyeka_balance_alert_threshold: balanceAlertThreshold,
          yunyeka_balance_alert_feishu_group_id: balanceAlertFeishuGroupIds[0] ?? (balanceAlertFeishuGroupId
            ? Number(balanceAlertFeishuGroupId)
            : null),
          yunyeka_balance_alert_feishu_group_ids: balanceAlertFeishuGroupIds,
        },
      });
      showToast("全局运行参数已保存", "success");
      await loadSavedConfig();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存配置失败", "error");
    } finally {
      setSavingConfigs(false);
    }
  };

  const handleSaveSessionAlertConfig = async () => {
    setSavingSessionAlert(true);
    try {
      await api.put("/api/v1/system/session-alert-config", {
        enabled: sessionAlertEnabled,
        feishu_group_ids: sessionAlertFeishuGroupIds,
      });
      showToast("账号失效告警配置已保存", "success");
      await loadSavedConfig();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存告警配置失败", "error");
    } finally {
      setSavingSessionAlert(false);
    }
  };

  // 嗨创商品配置
  const isCustomPackagingKind = packagingKindSelect === "__custom__";
  const resolvedPackagingKind = isCustomPackagingKind
    ? customPackagingKind.trim()
    : packagingKindSelect;
  const builtinKindDef = BUILTIN_PACKAGING_KINDS.find(
    (k) => k.value === packagingKindSelect
  );
  const inferredCustomRequiresComments = Object.values(draftMapping).some(
    (r) => r.source === "comments"
  );
  const effectiveRequiresComments = isCustomPackagingKind
    ? customRequiresOverride ?? inferredCustomRequiresComments
    : (builtinKindDef?.requiresComments ?? true);

  const buildDefaultDraftMapping = (params?: YunyekaGoodsItem["params"]) => {
    const init: Record<string, FieldMappingRule> = {};
    for (const p of params || []) {
      const lower = `${p.name} ${p.model}`.toLowerCase();
      if (lower.includes("链接") || lower.includes("url") || lower.includes("input")) {
        init[p.model] = { source: "short_url" };
      } else if (lower.includes("评") || lower.includes("话术") || lower.includes("textarea")) {
        init[p.model] = {
          source: "comments",
          separator: "#",
        };
      } else {
        init[p.model] = { source: "static_value", value: "" };
      }
    }
    return init;
  };

  const applyExistingMappingMeta = (existing: YunyekaGoodsMapping) => {
    setDisplayName(existing.display_name || "");
    const matchedBuiltin = BUILTIN_PACKAGING_KINDS.find(
      (k) => k.value === existing.packaging_kind
    );
    if (matchedBuiltin) {
      setPackagingKindSelect(matchedBuiltin.value);
      setCustomPackagingKind("");
      setCustomRequiresOverride(null);
    } else {
      setPackagingKindSelect("__custom__");
      setCustomPackagingKind(existing.packaging_kind || "");
      setCustomRequiresOverride(existing.requires_comments);
    }
  };

  const handleLoadHaichuangGoods = async () => {
    setLoadingGoods(true);
    try {
      const res = await api.get<
        YunyekaGoodsItem[] | { items?: YunyekaGoodsItem[]; list?: YunyekaGoodsItem[] }
      >("/api/v1/packaging/yunyeka/goods", {
        goods_name: goodsSearchKeyword.trim() || undefined,
        goods_id: goodsSearchId.trim() ? Number(goodsSearchId.trim()) : undefined,
      });
      const list = Array.isArray(res) ? res : res.items || res.list || [];
      setGoodsList(list);
      showToast(`已拉取 ${list.length} 个嗨创商品`, "success");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "拉取嗨创商品失败", "error");
    } finally {
      setLoadingGoods(false);
    }
  };

  const selectGoodForMapping = async (good: YunyekaGoodsItem) => {
    const seq = ++selectGoodSeqRef.current;
    setSelectedGood(good);
    setLoadingDetail(true);
    let detail: YunyekaGoodsItem = good;
    try {
      const res = await api.get<{
        detail?: YunyekaGoodsItem;
        list?: YunyekaGoodsItem[];
      }>("/api/v1/packaging/yunyeka/goods", { goods_id: good.id });
      if (!mountedRef.current || seq !== selectGoodSeqRef.current) return;
      detail = res.detail || res.list?.[0] || good;
      setSelectedGood(detail);
    } catch (err) {
      if (!mountedRef.current || seq !== selectGoodSeqRef.current) return;
      showToast(err instanceof Error ? err.message : "加载商品下单格子失败", "error");
    } finally {
      if (mountedRef.current && seq === selectGoodSeqRef.current) {
        setLoadingDetail(false);
      }
    }

    const existing = mappings.find((m) => m.goods_id === detail.id);
    if (existing) {
      applyExistingMappingMeta(existing);
      if (existing.field_mapping && Object.keys(existing.field_mapping).length > 0) {
        setDraftMapping(existing.field_mapping);
      } else {
        setDraftMapping(buildDefaultDraftMapping(detail.params));
      }
      return;
    }

    setDisplayName("");
    setPackagingKindSelect("text_comment");
    setCustomPackagingKind("");
    setCustomRequiresOverride(null);
    setDraftMapping(buildDefaultDraftMapping(detail.params));
  };

  const editSavedMapping = async (m: YunyekaGoodsMapping) => {
    const seq = ++selectGoodSeqRef.current;
    const fromList = goodsList.find((g) => g.id === m.goods_id);
    const synthesized: YunyekaGoodsItem = fromList || {
      id: m.goods_id,
      goodsType: m.goods_type,
      goodsStatus: 1,
      goodsName: m.goods_name,
      goodsPrice: m.goods_price,
      goodsMinNum: m.goods_min_num,
      goodsMaxNum: m.goods_max_num,
      goodsRefund: m.goods_refund,
      goodsCfxd: m.goods_cfxd,
      goodsBeiShu: m.goods_beishu,
      params: m.raw_params || [],
    };
    setSelectedGood(synthesized);
    applyExistingMappingMeta(m);
    const hasSavedFields = Boolean(
      m.field_mapping && Object.keys(m.field_mapping).length > 0
    );
    setDraftMapping(
      hasSavedFields
        ? m.field_mapping
        : buildDefaultDraftMapping(synthesized.params)
    );

    if (!fromList) {
      setLoadingDetail(true);
      try {
        const res = await api.get<{
          detail?: YunyekaGoodsItem;
          list?: YunyekaGoodsItem[];
        }>("/api/v1/packaging/yunyeka/goods", { goods_id: m.goods_id });
        if (!mountedRef.current || seq !== selectGoodSeqRef.current) return;
        const detail = res.detail || res.list?.[0];
        if (detail) {
          setSelectedGood(detail);
          if (!hasSavedFields) {
            setDraftMapping(buildDefaultDraftMapping(detail.params));
          }
        }
      } catch {
        // Offline/fallback: synthesized mapping params remain usable
      } finally {
        if (mountedRef.current && seq === selectGoodSeqRef.current) {
          setLoadingDetail(false);
        }
      }
    } else {
      setLoadingDetail(false);
    }
  };

  const handleDeleteMapping = async (m: YunyekaGoodsMapping) => {
    const ok = await confirm({
      title: "删除商品配置确认",
      message: `确认删除嗨创商品配置「${m.display_name || m.goods_name}」(#${m.goods_id})？`,
      confirmText: "确认删除",
      tone: "danger",
    });
    if (!ok) return;
    setDeletingMappingId(m.goods_id);
    try {
      await api.delete(`/api/v1/packaging/yunyeka/mappings/${m.goods_id}`);
      if (selectedGood?.id === m.goods_id) {
        selectGoodSeqRef.current += 1;
        setLoadingDetail(false);
        setSelectedGood(null);
        setDraftMapping({});
        setDisplayName("");
      }
      showToast("已删除嗨创商品配置", "success");
      await loadSavedConfig();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "删除商品配置失败", "error");
    } finally {
      setDeletingMappingId((prev) => (prev === m.goods_id ? null : prev));
    }
  };

  const handleSaveMapping = async () => {
    if (!selectedGood) return;
    if (!displayName.trim()) {
      showToast("请填写商品备注昵称", "warning");
      return;
    }
    if (isCustomPackagingKind && !customPackagingKind.trim()) {
      showToast("请填写自定义包装方式名称", "warning");
      return;
    }
    setSavingMapping(true);
    try {
      await api.put("/api/v1/packaging/yunyeka/mappings", {
        goods_id: selectedGood.id,
        goods_name: selectedGood.goodsName,
        display_name: displayName.trim(),
        packaging_kind: resolvedPackagingKind,
        requires_comments: effectiveRequiresComments,
        goods_type: selectedGood.goodsType,
        goods_price: selectedGood.goodsPrice,
        goods_min_num: selectedGood.goodsMinNum,
        goods_max_num: selectedGood.goodsMaxNum,
        goods_refund: selectedGood.goodsRefund,
        goods_cfxd: selectedGood.goodsCfxd,
        goods_beishu: selectedGood.goodsBeiShu || 1,
        raw_params: selectedGood.params || [],
        field_mapping: draftMapping,
        is_default_crude: false,
      });
      showToast("嗨创商品配置已保存", "success");
      await loadSavedConfig();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存商品配置失败", "error");
    } finally {
      setSavingMapping(false);
    }
  };

  return (
    <div className="space-y-6">
      <div data-tour="settings-header" className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-extrabold text-[var(--text-main)] flex items-center gap-2">
            <Settings className="w-6 h-6 text-[var(--accent-3)]" />
            系统与配置
          </h1>
        </div>
        <button
          type="button"
          onClick={() => void loadAll({ probeYunyeka: true })}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
        >
          <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin" : ""}`} />
          刷新状态
        </button>
      </div>

      {/* Section 1: 磁力引擎开放平台 */}
      {canOAuthRead && (
      <GlassCard data-tour="settings-oauth" className="p-5 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-bold text-[var(--text-main)] flex items-center gap-2">
              <KeyRound className="w-4 h-4 text-[var(--accent-1)]" />
              磁力引擎开放平台
            </h2>
          </div>
          <StatusBadge variant={credStatus["kuaishou_open"]?.configured ? "emerald" : "amber"}>
            {credStatus["kuaishou_open"]?.configured ? "应用已配置" : "应用未配置"}
          </StatusBadge>
        </div>

        {/* Global Website App */}
        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-alt)] p-4 space-y-3">
          <div className="text-xs font-semibold text-[var(--text-main)]">
            第一步：配置全局网站应用凭据
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-12 gap-3 items-end">
            <div className="sm:col-span-4">
              <label className="block text-xs text-[var(--text-muted)] mb-1">APP ID</label>
              <input
                type="text"
                name="ks_open_app_id"
                autoComplete="off"
                readOnly={!unlockedCredInputs.ksAppId}
                onFocus={() => setUnlockedCredInputs((p) => ({ ...p, ksAppId: true }))}
                data-lpignore="true"
                data-1p-ignore="true"
                value={ksAppId}
                onChange={(e) => setKsAppId(e.target.value)}
                placeholder="输入网站应用 APP ID"
                className="w-full px-3 py-2 rounded-xl theme-input text-xs"
              />
            </div>
            <div className="sm:col-span-5">
              <label className="block text-xs text-[var(--text-muted)] mb-1">APP Secret</label>
              <PasswordInput
                name="ks_open_app_secret"
                autoComplete="new-password"
                readOnly={!unlockedCredInputs.ksSecret}
                onFocus={() => setUnlockedCredInputs((p) => ({ ...p, ksSecret: true }))}
                value={ksSecret}
                onChange={(e) => setKsSecret(e.target.value)}
                placeholder="输入 APP Secret"
                className="text-xs"
              />
            </div>
            <div className="sm:col-span-3 flex justify-end">
              <PermissionGate perm={PERMS.SYS_OAUTH_UPDATE}>
                <button
                  type="button"
                  onClick={() => void handleSaveGlobalApp()}
                  disabled={savingApp}
                  className="w-full inline-flex items-center justify-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-xs font-semibold cursor-pointer disabled:opacity-60"
                >
                  <Save className="w-3.5 h-3.5" />
                  {savingApp ? "保存中..." : "保存应用配置"}
                </button>
              </PermissionGate>
            </div>
          </div>

          {credStatus["kuaishou_open"]?.configured && (
            <div className="mt-2 pt-3 border-t border-[var(--border-subtle)] flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex flex-wrap items-center gap-3">
                <StatusBadge variant="emerald">已绑定全局应用</StatusBadge>
                <span className="font-mono text-[var(--text-main)]">
                  APP ID:{" "}
                  {String(
                    credStatus["kuaishou_open"].meta?.app_id ||
                      credStatus["kuaishou_open"].masked_summary?.app_id ||
                      "-"
                  )}
                </span>
                <span className="font-mono text-[var(--accent-3)]">
                  APP Secret: {credStatus["kuaishou_open"].masked_summary?.secret || "****"}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <PermissionGate perm={PERMS.SYS_OAUTH_UPDATE}>
                  <button
                    type="button"
                    onClick={openEditGlobalApp}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer"
                  >
                    <Edit3 className="w-3 h-3" />
                    编辑
                  </button>
                </PermissionGate>
                <PermissionGate perm={PERMS.SYS_OAUTH_DELETE}>
                  <button
                    type="button"
                    onClick={() => void handleClearGlobalApp()}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] text-rose-400 hover:bg-rose-500/10 cursor-pointer"
                  >
                    <Trash2 className="w-3 h-3" />
                    清除
                  </button>
                </PermissionGate>
              </div>
            </div>
          )}
        </div>

        {/* Brand-linked Authorized Accounts */}
        <div className="space-y-3">
          <div className="flex items-center justify-between text-xs">
            <span className="font-semibold text-[var(--text-main)] flex items-center gap-1.5">
              <Users className="w-4 h-4 text-[var(--accent-3)]" />
              第二步：已授权快手账户（共 {oauthAccounts.length} 个 · 后台每 30 分钟巡检，到期前 2 小时自动续期）
            </span>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-12 gap-2.5 p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] items-end">
            <div className="sm:col-span-3">
              <label className="block text-[11px] text-[var(--text-muted)] mb-1">所属品牌</label>
              <select
                value={bindBrandId}
                onChange={(e) => setBindBrandId(e.target.value)}
                className="w-full px-2.5 py-2 rounded-xl theme-select text-xs"
              >
                <option value="">不限/通用</option>
                {brands.map((b) => (
                  <option key={b.id} value={String(b.id)}>
                    {b.name}
                  </option>
                ))}
              </select>
            </div>
            <div className="sm:col-span-3">
              <label className="block text-[11px] text-[var(--text-muted)] mb-1">账户备注名称</label>
              <input
                type="text"
                value={bindAccountName}
                onChange={(e) => setBindAccountName(e.target.value)}
                placeholder="如：三资堂主力户"
                className="w-full px-3 py-2 rounded-xl theme-input text-xs"
              />
            </div>
            <div className="sm:col-span-4">
              <label className="block text-[11px] text-[var(--text-muted)] mb-1">
                一次性授权码 (auth_code)
              </label>
              <input
                type="text"
                value={bindAuthCode}
                onChange={(e) => setBindAuthCode(e.target.value)}
                placeholder="粘贴授权回调得到的 auth_code"
                className="w-full px-3 py-2 rounded-xl theme-input text-xs"
              />
            </div>
            <div className="sm:col-span-2">
              <PermissionGate perm={PERMS.SYS_OAUTH_CREATE}>
                <button
                  type="button"
                  onClick={() => void handleBindOAuthAccount()}
                  disabled={bindingAccount}
                  className="w-full inline-flex items-center justify-center gap-1 px-3 py-2 rounded-xl theme-btn-primary text-xs font-semibold cursor-pointer disabled:opacity-60"
                >
                  <Plus className="w-3.5 h-3.5" />
                  {bindingAccount ? "授权中..." : "授权绑定"}
                </button>
              </PermissionGate>
            </div>
          </div>

          {oauthAccounts.length === 0 ? (
            <div className="text-xs text-[var(--text-muted)] py-3 text-center border border-dashed border-[var(--border-subtle)] rounded-xl">
              暂未绑定快手授权账户，请在上方选择品牌并输入授权码完成绑定
            </div>
          ) : (
            <div className="space-y-2">
              {oauthAccounts.map((acc) => {
                const isExpanded = expandedAdvAccountId === acc.id;
                return (
                  <div
                    key={acc.id}
                    className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] p-3 text-xs space-y-2"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold text-[var(--text-main)]">
                          {acc.account_name}
                        </span>
                        {acc.brand_name && (
                          <StatusBadge variant="violet">{acc.brand_name}</StatusBadge>
                        )}
                        {oauthStatusBadge(acc.status)}
                        <button
                          type="button"
                          onClick={() =>
                            setExpandedAdvAccountId(isExpanded ? null : acc.id)
                          }
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg bg-[var(--surface-alt)] text-[var(--accent-3)] hover:bg-[var(--surface-hover)] cursor-pointer"
                        >
                          {isExpanded ? (
                            <ChevronDown className="w-3 h-3" />
                          ) : (
                            <ChevronRight className="w-3 h-3" />
                          )}
                          名下广告主 {acc.advertiser_count} 个
                        </button>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-[11px] text-[var(--text-muted)]">
                          {acc.next_auto_refresh_at
                            ? `下次自动续期: ${formatDateTime(acc.next_auto_refresh_at)}`
                            : "已启用自动续期"}
                        </span>
                        <PermissionGate perm={PERMS.SYS_OAUTH_UPDATE}>
                          <button
                            type="button"
                            onClick={() => openEditOAuthAccount(acc)}
                            className="px-2.5 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer"
                          >
                            编辑
                          </button>
                          <button
                            type="button"
                            onClick={() => void handleSyncAdvertisers(acc.id)}
                            className="px-2.5 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer"
                          >
                            同步广告主
                          </button>
                          <button
                            type="button"
                            onClick={() => void handleRefreshOAuthAccount(acc.id)}
                            className="px-2.5 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer"
                          >
                            立即续期
                          </button>
                        </PermissionGate>
                        <PermissionGate perm={PERMS.SYS_OAUTH_DELETE}>
                          <button
                            type="button"
                            onClick={() => void handleDeleteOAuthAccount(acc.id)}
                            className="px-2.5 py-1 rounded-lg text-[11px] text-rose-400 hover:bg-rose-500/10 cursor-pointer"
                          >
                            解除授权
                          </button>
                        </PermissionGate>
                      </div>
                    </div>
                    {acc.last_error && (
                      <div className="text-[11px] text-rose-400">{acc.last_error}</div>
                    )}
                    {isExpanded && (
                      <div className="pt-2 border-t border-[var(--border-subtle)] flex flex-wrap gap-2">
                        {(() => {
                          const advItems =
                            acc.advertisers && acc.advertisers.length > 0
                              ? acc.advertisers
                              : acc.advertiser_ids.map((aid) => ({
                                  advertiser_id: aid,
                                  advertiser_name: null,
                                  company_name: null,
                                }));
                          if (advItems.length === 0) {
                            return (
                              <span className="text-[11px] text-[var(--text-muted)]">
                                暂无广告主，请点击「同步广告主」拉取
                              </span>
                            );
                          }
                          return advItems.map((adv) => (
                            <div
                              key={adv.advertiser_id}
                              title={
                                adv.company_name ||
                                (!adv.advertiser_name
                                  ? "该广告主暂未开放资质查询权限或待同步，可点击「同步广告主」重试"
                                  : undefined)
                              }
                              className="px-3 py-2 rounded-lg bg-[var(--surface-inset)] border border-[var(--border-subtle)] flex flex-col justify-center min-w-[140px]"
                            >
                              <span
                                className={
                                  adv.advertiser_name
                                    ? "text-sm font-semibold text-[var(--text-main)] leading-snug"
                                    : "text-sm font-medium text-[var(--text-muted)] leading-snug"
                                }
                              >
                                {adv.advertiser_name || "未获取昵称"}
                              </span>
                              <span className="text-[11px] font-mono text-[var(--text-muted)] mt-0.5">
                                ID: {adv.advertiser_id}
                              </span>
                            </div>
                          ));
                        })()}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </GlassCard>
      )}

      {/* Section 2 & 3: SandBase Pool & 嗨创 Pool */}
      {(canSandbaseRead || canHaichuangRead) && (
      <div data-tour="settings-pools" className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* SandBase Pool */}
        {canSandbaseRead && (
        <GlassCard className="p-5 space-y-4">
          <div className="flex items-center justify-between gap-2">
            <div>
              <h2 className="text-base font-bold text-[var(--text-main)] flex items-center gap-2">
                <Wrench className="w-4 h-4 text-[var(--tone-sky-text)]" />
                SandBase API Key 多轮凭据池
              </h2>
              <p className="text-xs text-[var(--text-muted)] mt-0.5">
                已保存 {sandbasePool.length} 条
              </p>
            </div>
            <StatusBadge variant={sandbasePool.some((i) => i.is_active) ? "emerald" : "slate"}>
              {sandbasePool.length > 0 ? `${sandbasePool.length} 条配置` : "未配置"}
            </StatusBadge>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-12 gap-2 items-end">
            <div className="sm:col-span-4">
              <input
                type="text"
                value={newSbLabel}
                onChange={(e) => setNewSbLabel(e.target.value)}
                placeholder="备注名（可选）"
                className="w-full px-3 py-2 rounded-xl theme-input text-xs"
              />
            </div>
            <div className="sm:col-span-5">
              <PasswordInput
                value={newSbKey}
                onChange={(e) => setNewSbKey(e.target.value)}
                placeholder="输入 SandBase Key (sk-...)"
                className="text-xs"
              />
            </div>
            <div className="sm:col-span-3">
              <PermissionGate perm={PERMS.SYS_SANDBASE_CREATE}>
                <button
                  type="button"
                  onClick={() => void handleAddSandbase()}
                  disabled={addingSb}
                  className="w-full inline-flex items-center justify-center gap-1 px-3 py-2 rounded-xl theme-btn-primary text-xs font-semibold cursor-pointer disabled:opacity-60"
                >
                  <Plus className="w-3.5 h-3.5" />
                  {addingSb ? "添加中..." : "新增 Key"}
                </button>
              </PermissionGate>
            </div>
          </div>

          <div className="space-y-2 max-h-64 overflow-y-auto pr-1">
            {sandbasePool.length === 0 ? (
              <div className="text-xs text-[var(--text-muted)] py-4 text-center border border-dashed border-[var(--border-subtle)] rounded-xl">
                暂未保存 SandBase Key
              </div>
            ) : (
              sandbasePool.map((item, idx) => (
                <div
                  key={item.id}
                  className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] flex flex-wrap items-center justify-between gap-2 text-xs"
                >
                  <div className="space-y-0.5">
                    <div className="flex items-center gap-2">
                      <span className="text-[11px] font-mono text-[var(--text-muted)]">
                        #{idx + 1}
                      </span>
                      <span className="font-semibold text-[var(--text-main)]">{item.label}</span>
                      {poolStatusBadge(item.status, item.is_active)}
                    </div>
                    <div className="font-mono text-[11px] text-[var(--accent-3)]">
                      Key: {item.masked_summary?.api_key || "****"}
                    </div>
                    {item.last_error && (
                      <div className="text-[11px] text-rose-400">{item.last_error}</div>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5">
                    <PermissionGate perm={PERMS.SYS_SANDBASE_UPDATE}>
                      <button
                        type="button"
                        onClick={() => openEditPoolItem(item)}
                        className="px-2 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer"
                      >
                        编辑
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleTestPoolItem(item)}
                        disabled={testingPoolId === item.id}
                        className="px-2 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer disabled:opacity-60"
                      >
                        {testingPoolId === item.id ? "检测中..." : "检测"}
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleTogglePoolActive(item)}
                        className="p-1.5 rounded-lg theme-btn-secondary cursor-pointer"
                        title={item.is_active ? "停用" : "启用"}
                      >
                        <Power className="w-3.5 h-3.5" />
                      </button>
                    </PermissionGate>
                    <PermissionGate perm={PERMS.SYS_SANDBASE_DELETE}>
                      <button
                        type="button"
                        onClick={() => void handleDeletePoolItem(item)}
                        className="px-2 py-1 rounded-lg text-[11px] text-rose-400 hover:bg-rose-500/10 cursor-pointer"
                      >
                        清除
                      </button>
                    </PermissionGate>
                  </div>
                </div>
              ))
            )}
          </div>

          {/* SandBase Overseas Relay / Proxy Sub-panel */}
          <div className="pt-3 border-t border-[var(--border-subtle)] space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <button
                type="button"
                onClick={() => setSbNetworkOpen((prev) => !prev)}
                className="inline-flex items-center gap-1.5 text-xs font-semibold text-[var(--text-main)] hover:text-[var(--accent-3)] cursor-pointer"
              >
                {sbNetworkOpen ? (
                  <ChevronDown className="w-3.5 h-3.5" />
                ) : (
                  <ChevronRight className="w-3.5 h-3.5" />
                )}
                <Globe className="w-3.5 h-3.5 text-[var(--tone-sky-text)]" />
                <span>海外中转 / 代理出口配置</span>
              </button>
              <div className="flex items-center gap-1.5">
                <StatusBadge
                  variant={
                    sbNetwork && sbNetwork.effective_mode !== "direct" ? "emerald" : "slate"
                  }
                >
                  {sbNetwork?.route_label || "默认直连"}
                </StatusBadge>
                {sbNetwork && (
                  <span className="text-[11px] text-[var(--text-muted)]">
                    {sbNetwork.base_url_source === "db" || sbNetwork.proxy_source === "db"
                      ? "页面配置"
                      : sbNetwork.base_url_source === "env" || sbNetwork.proxy_source === "env"
                        ? "环境变量"
                        : "默认"}
                  </span>
                )}
              </div>
            </div>

            {sbNetworkOpen && (
              <div className="p-3.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] space-y-3">
                <p className="text-[11px] text-[var(--text-muted)] leading-relaxed">
                  仅作用于后端请求 SandBase，磁力金牛、创作者平台与嗨创接口仍保持国内直连。
                </p>

                {/* 3-mode selector */}
                <div className="grid grid-cols-3 gap-1.5 p-1 rounded-xl bg-[var(--bg-elevated)] border border-[var(--border-subtle)]">
                  {[
                    { id: "direct" as const, label: "默认直连", hint: "海外服务器" },
                    { id: "proxy" as const, label: "代理模式（Clash）", hint: "本机/同机推荐" },
                    { id: "relay" as const, label: "海外中转域名", hint: "反代/Worker" },
                  ].map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      onClick={() => {
                        setSbMode(opt.id);
                        setSbTestResult(null);
                      }}
                      className={`px-2 py-1.5 rounded-lg text-center transition cursor-pointer ${
                        sbMode === opt.id
                          ? "bg-[var(--accent-1)] text-white shadow-sm"
                          : "text-[var(--text-secondary)] hover:text-[var(--text-main)]"
                      }`}
                    >
                      <div className="text-[11px] font-semibold leading-tight">{opt.label}</div>
                      <div className="text-[10px] opacity-75">{opt.hint}</div>
                    </button>
                  ))}
                </div>

                {sbMode === "direct" && (
                  <div className="p-2.5 rounded-xl border border-[var(--border-subtle)] text-[11px] text-[var(--text-muted)]">
                    直接访问官方地址 <span className="font-mono">https://api.sandbase.ai</span>。若后端部署在中国大陆，请切换到「代理模式（Clash）」或「海外中转域名」。
                  </div>
                )}

                {sbMode === "proxy" && (
                  <div className="space-y-3">
                    <PermissionGate perm={PERMS.SYS_SANDBASE_UPDATE}>
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          onClick={() => void handleDetectLocalProxy()}
                          disabled={detectingSbProxy}
                          className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-xl theme-btn-secondary text-[11px] font-semibold cursor-pointer disabled:opacity-60"
                        >
                          <Search className="w-3.5 h-3.5" />
                          {detectingSbProxy ? "检测中..." : "一键检测本机代理"}
                        </button>
                        <input
                          ref={agencyFileInputRef}
                          type="file"
                          accept=".yaml,.yml"
                          onChange={(e) => void handleImportAgencyYaml(e)}
                          className="hidden"
                        />
                        <button
                          type="button"
                          onClick={() => agencyFileInputRef.current?.click()}
                          disabled={importingAgency}
                          className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-xl theme-btn-secondary text-[11px] font-semibold cursor-pointer disabled:opacity-60"
                        >
                          <Upload className="w-3.5 h-3.5" />
                          {importingAgency ? "导入中..." : "导入 agency.yaml"}
                        </button>
                        {sbNetwork?.agency_yaml_exists && (
                          <StatusBadge variant="emerald">已保存 agency.yaml</StatusBadge>
                        )}
                      </div>
                    </PermissionGate>

                    <div className="space-y-1">
                      <div className="flex items-center justify-between gap-2">
                        <label className="block text-[11px] font-medium text-[var(--text-secondary)]">
                          本机或服务器代理地址（填端口号即可，如 127.0.0.1:7890）
                        </label>
                        {sbNetwork?.has_proxy && !sbClearProxy && (
                          <PermissionGate perm={PERMS.SYS_SANDBASE_UPDATE}>
                            <button
                              type="button"
                              onClick={() => {
                                setSbClearProxy(true);
                                setSbProxyUrlInput("");
                              }}
                              className="text-[11px] text-rose-400 hover:underline cursor-pointer"
                            >
                              清空代理
                            </button>
                          </PermissionGate>
                        )}
                      </div>
                      <PasswordInput
                        value={sbProxyUrlInput}
                        onChange={(e) => {
                          setSbProxyUrlInput(e.target.value);
                          if (e.target.value.trim()) setSbClearProxy(false);
                        }}
                        placeholder={
                          sbClearProxy
                            ? "已标记清空代理（点击保存生效）"
                            : sbNetwork?.has_proxy
                              ? `已配置: ${sbNetwork.proxy_url_masked || "****"}（留空保持不变）`
                              : "如 127.0.0.1:7890 或 http://127.0.0.1:7897"
                        }
                        className="text-xs font-mono"
                      />
                    </div>

                    {(clashGroups.length > 0 || sbNetwork?.agency_yaml_exists) && (
                      <div className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] space-y-2.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-[11px] font-semibold text-[var(--text-main)]">
                            选择代理出口节点
                          </span>
                          <div className="flex items-center gap-1.5">
                            {clashControllerReachable !== null && (
                              <StatusBadge variant={clashControllerReachable ? "emerald" : "amber"}>
                                {clashControllerReachable ? "Clash 控制端口已连接" : "离线配置缓存"}
                              </StatusBadge>
                            )}
                            <button
                              type="button"
                              onClick={() => void handleRefreshClashNodes()}
                              disabled={refreshingNodes}
                              className="inline-flex items-center gap-1 px-2 py-1 rounded-lg theme-btn-secondary text-[10px] cursor-pointer disabled:opacity-60"
                            >
                              <RefreshCw
                                className={`w-3 h-3 ${refreshingNodes ? "animate-spin" : ""}`}
                              />
                              刷新节点
                            </button>
                          </div>
                        </div>

                        {clashGroups.length > 0 ? (
                          <div className="grid grid-cols-1 sm:grid-cols-12 gap-2 items-end">
                            <div className="sm:col-span-4 space-y-1">
                              <label className="block text-[10px] text-[var(--text-muted)]">
                                策略组
                              </label>
                              <select
                                value={selectedClashGroup}
                                onChange={(e) => {
                                  const nextGrp = e.target.value;
                                  setSelectedClashGroup(nextGrp);
                                  const grp = clashGroups.find((g) => g.name === nextGrp);
                                  if (grp) {
                                    setSelectedClashNode(grp.now || grp.proxies[0] || "");
                                  }
                                }}
                                className="w-full px-2.5 py-1.5 rounded-xl theme-input text-xs"
                              >
                                {clashGroups.map((g) => (
                                  <option key={g.name} value={g.name}>
                                    {g.name}
                                  </option>
                                ))}
                              </select>
                            </div>
                            <div className="sm:col-span-5 space-y-1">
                              <label className="block text-[10px] text-[var(--text-muted)]">
                                出口节点
                              </label>
                              <select
                                value={selectedClashNode}
                                onChange={(e) => setSelectedClashNode(e.target.value)}
                                className="w-full px-2.5 py-1.5 rounded-xl theme-input text-xs"
                              >
                                {(
                                  clashGroups.find((g) => g.name === selectedClashGroup)?.proxies ||
                                  clashNodes.map((n) => n.name)
                                ).map((nodeName) => (
                                  <option key={nodeName} value={nodeName}>
                                    {nodeName}
                                  </option>
                                ))}
                              </select>
                            </div>
                            <div className="sm:col-span-3">
                              <PermissionGate perm={PERMS.SYS_SANDBASE_UPDATE}>
                                <button
                                  type="button"
                                  onClick={() => void handleSelectClashNode()}
                                  disabled={switchingNode}
                                  className="w-full px-2.5 py-1.5 rounded-xl theme-btn-secondary text-xs font-semibold cursor-pointer disabled:opacity-60"
                                >
                                  {switchingNode ? "切换中..." : "切换节点"}
                                </button>
                              </PermissionGate>
                            </div>
                          </div>
                        ) : (
                          <div className="text-[11px] text-[var(--text-muted)]">
                            当前配置文件未包含策略组，请点击「刷新节点」或直接在 Clash 客户端切换海外节点。
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}

                {sbMode === "relay" && (
                  <div className="space-y-1">
                    <label className="block text-[11px] font-medium text-[var(--text-secondary)]">
                      海外中转域名（Cloudflare Worker 或香港/新加坡 Nginx 反代地址）
                    </label>
                    <input
                      type="text"
                      value={sbBaseUrlInput}
                      onChange={(e) => setSbBaseUrlInput(e.target.value)}
                      placeholder="https://sb-relay.your-domain.com"
                      className="w-full px-3 py-2 rounded-xl theme-input text-xs font-mono"
                    />
                    {sbNetwork?.base_url_source === "env" && !sbBaseUrlInput && (
                      <div className="text-[11px] text-[var(--text-muted)] font-mono">
                        当前环境变量生效: {sbNetwork.base_url}
                      </div>
                    )}
                  </div>
                )}

                <PermissionGate perm={PERMS.SYS_SANDBASE_UPDATE}>
                  <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
                    <button
                      type="button"
                      onClick={() => void handleTestSandbaseNetwork()}
                      disabled={testingSbNetwork || savingSbNetwork}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl theme-btn-secondary text-xs font-semibold cursor-pointer disabled:opacity-60"
                    >
                      <RefreshCw
                        className={`w-3.5 h-3.5 ${testingSbNetwork ? "animate-spin" : ""}`}
                      />
                      {testingSbNetwork ? "测试中..." : "测试连通性"}
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleSaveSandbaseNetwork()}
                      disabled={savingSbNetwork || testingSbNetwork}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl theme-btn-primary text-xs font-semibold cursor-pointer disabled:opacity-60"
                    >
                      <Save className="w-3.5 h-3.5" />
                      {savingSbNetwork ? "保存中..." : "保存出口配置"}
                    </button>
                  </div>
                </PermissionGate>

                {sbTestResult && (
                  <div
                    className={`p-3 rounded-xl border text-[11px] space-y-1.5 ${
                      sbTestResult.ok && !sbTestResult.is_mainland_cn
                        ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                        : "border-rose-500/30 bg-rose-500/10 text-rose-300"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2 font-semibold">
                      <span>
                        {sbTestResult.ok && !sbTestResult.is_mainland_cn
                          ? `代理配置成功：${sbTestResult.message}`
                          : sbTestResult.message}
                      </span>
                      <span className="font-mono">
                        {sbTestResult.latency_ms} ms
                        {sbTestResult.status_code ? ` · HTTP ${sbTestResult.status_code}` : ""}
                      </span>
                    </div>
                    {sbTestResult.exit_location && (
                      <div className="flex flex-wrap items-center gap-2 text-[11px]">
                        <span>
                          当前出口地区：
                          <strong className="font-semibold">
                            {sbTestResult.exit_location}
                          </strong>
                          {sbTestResult.exit_ip ? ` (${sbTestResult.exit_ip})` : ""}
                        </span>
                        {sbTestResult.is_mainland_cn && (
                          <StatusBadge variant="crimson">仍是大陆 IP，请切换海外节点</StatusBadge>
                        )}
                      </div>
                    )}
                    <div className="text-[10px] opacity-85 font-mono break-all">
                      出口路径: {sbTestResult.route_label} → {sbTestResult.effective_base_url}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        </GlassCard>
        )}

        {/* 嗨创 Pool */}
        {canHaichuangRead && (
        <GlassCard className="p-5 space-y-4">
          <div className="flex items-center justify-between gap-2">
            <div>
              <h2 className="text-base font-bold text-[var(--text-main)] flex items-center gap-2">
                <Wrench className="w-4 h-4 text-[var(--accent-3)]" />
                嗨创账号多轮凭据池
              </h2>
              <p className="text-xs text-[var(--text-muted)] mt-0.5 flex flex-wrap items-center gap-1.5">
                <span>
                  已保存 {haichuangPool.length} 条 · 总余额{" "}
                  <span className="font-semibold text-[var(--accent-3)]">
                    {formatBalance(haichuangTotalBalance ?? yunyekaInfo?.userBalance)}
                  </span>
                </span>
                {checkingYunyeka && (
                  <span className="inline-flex items-center gap-1 text-[11px] text-[var(--accent-3)]">
                    <RefreshCw className="w-3 h-3 animate-spin" />
                    实时余额同步中...
                  </span>
                )}
              </p>
            </div>
            <StatusBadge variant={haichuangPool.some((i) => i.is_active) ? "emerald" : "slate"}>
              {haichuangPool.length > 0 ? `${haichuangPool.length} 个账号` : "未配置"}
            </StatusBadge>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-12 gap-2 items-end">
            <div className="sm:col-span-3">
              <input
                type="text"
                value={newHcLabel}
                onChange={(e) => setNewHcLabel(e.target.value)}
                placeholder="备注名（可选）"
                className="w-full px-3 py-2 rounded-xl theme-input text-xs"
              />
            </div>
            <div className="sm:col-span-3">
              <input
                type="text"
                value={newHcTokenId}
                onChange={(e) => setNewHcTokenId(e.target.value)}
                placeholder="TokenID"
                className="w-full px-3 py-2 rounded-xl theme-input text-xs"
              />
            </div>
            <div className="sm:col-span-4">
              <PasswordInput
                value={newHcTokenKey}
                onChange={(e) => setNewHcTokenKey(e.target.value)}
                placeholder="TokenKey"
                className="text-xs"
              />
            </div>
            <div className="sm:col-span-2">
              <PermissionGate perm={PERMS.SYS_HAICHUANG_CREATE}>
                <button
                  type="button"
                  onClick={() => void handleAddHaichuang()}
                  disabled={addingHc}
                  className="w-full inline-flex items-center justify-center gap-1 px-2.5 py-2 rounded-xl theme-btn-primary text-xs font-semibold cursor-pointer disabled:opacity-60"
                >
                  <Plus className="w-3.5 h-3.5" />
                  添加
                </button>
              </PermissionGate>
            </div>
          </div>

          <div className="space-y-2 max-h-64 overflow-y-auto pr-1">
            {haichuangPool.length === 0 ? (
              <div className="text-xs text-[var(--text-muted)] py-4 text-center border border-dashed border-[var(--border-subtle)] rounded-xl">
                暂未保存嗨创账号
              </div>
            ) : (
              haichuangPool.map((item, idx) => {
                const bal = item.meta?.balance as string | number | undefined;
                return (
                  <div
                    key={item.id}
                    className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] flex flex-wrap items-center justify-between gap-2 text-xs"
                  >
                    <div className="space-y-0.5">
                      <div className="flex items-center gap-2">
                        <span className="text-[11px] font-mono text-[var(--text-muted)]">
                          #{idx + 1}
                        </span>
                        <span className="font-semibold text-[var(--text-main)]">{item.label}</span>
                        {poolStatusBadge(item.status, item.is_active)}
                        {bal !== undefined && (
                          <span className="text-[11px] font-semibold text-emerald-400">
                            余额 {formatBalance(bal)}
                          </span>
                        )}
                      </div>
                      <div className="font-mono text-[11px] text-[var(--text-muted)] flex flex-wrap gap-3">
                        <span className="text-[var(--text-main)]">
                          TokenID: {item.public_identifier || item.masked_summary?.tokenId || "-"}
                        </span>
                        <span className="text-[var(--accent-3)]">
                          TokenKey: {item.masked_summary?.tokenKey || "****"}
                        </span>
                      </div>
                      {item.last_error && (
                        <div className="text-[11px] text-rose-400">{item.last_error}</div>
                      )}
                    </div>
                    <div className="flex items-center gap-1.5">
                      <PermissionGate perm={PERMS.SYS_HAICHUANG_UPDATE}>
                        <button
                          type="button"
                          onClick={() => openEditPoolItem(item)}
                          className="px-2 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer"
                        >
                          编辑
                        </button>
                        <button
                          type="button"
                          onClick={() => void handleTestPoolItem(item)}
                          disabled={testingPoolId === item.id}
                          className="px-2 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer disabled:opacity-60"
                        >
                          {testingPoolId === item.id ? "刷余额中..." : "刷余额"}
                        </button>
                        <button
                          type="button"
                          onClick={() => void handleTogglePoolActive(item)}
                          className="p-1.5 rounded-lg theme-btn-secondary cursor-pointer"
                          title={item.is_active ? "停用" : "启用"}
                        >
                          <Power className="w-3.5 h-3.5" />
                        </button>
                      </PermissionGate>
                      <PermissionGate perm={PERMS.SYS_HAICHUANG_DELETE}>
                        <button
                          type="button"
                          onClick={() => void handleDeletePoolItem(item)}
                          className="px-2 py-1 rounded-lg text-[11px] text-rose-400 hover:bg-rose-500/10 cursor-pointer"
                        >
                          清除
                        </button>
                      </PermissionGate>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </GlassCard>
        )}
      </div>
      )}

      {/* Section 4: 嗨创商品配置 */}
      {canGoodsRead && (
      <GlassCard data-tour="settings-goods" className="p-5 space-y-4">
        <div className="flex flex-col gap-3">
          <div>
            <h2 className="text-base font-bold text-[var(--text-main)]">嗨创商品配置</h2>
          </div>

          <div className="flex flex-wrap gap-2 items-center">
            <div className="relative flex-1 min-w-[200px] max-w-xs">
              <Search className="w-3.5 h-3.5 text-[var(--text-muted)] absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={goodsSearchKeyword}
                onChange={(e) => setGoodsSearchKeyword(e.target.value)}
                placeholder="按商品名称搜索（如：快手评论、点赞）"
                className="w-full pl-8 pr-3 py-2 rounded-xl theme-input text-xs"
              />
            </div>
            <input
              type="text"
              value={goodsSearchId}
              onChange={(e) => setGoodsSearchId(e.target.value)}
              placeholder="按商品编号搜索"
              className="w-36 px-3 py-2 rounded-xl theme-input text-xs"
            />
            <button
              type="button"
              onClick={() => void handleLoadHaichuangGoods()}
              disabled={loadingGoods}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl theme-btn-secondary text-xs font-semibold cursor-pointer disabled:opacity-60"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loadingGoods ? "animate-spin" : ""}`} />
              {loadingGoods ? "搜索拉取中..." : "搜索 / 拉取商品"}
            </button>
          </div>
        </div>

        {mappings.length > 0 && (
          <div className="space-y-2">
            <div className="text-xs font-semibold text-[var(--text-muted)]">
              已保存的商品配置 ({mappings.length})：
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
              {mappings.map((m) => (
                <div
                  key={m.goods_id}
                  className={`p-3 rounded-xl border text-xs flex flex-wrap items-start justify-between gap-2 transition-colors ${
                    selectedGood?.id === m.goods_id
                      ? "bg-[var(--surface-hover)] border-[var(--accent-1)]"
                      : "bg-[var(--surface)] border-[var(--border-subtle)]"
                  }`}
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <TruncatedText
                        text={m.display_name || m.goods_name}
                        className="text-sm font-bold text-[var(--text-main)]"
                      />
                      <StatusBadge variant={m.packaging_kind === "image_comment" ? "amber" : "sky"}>
                        {getPackagingKindLabel(m.packaging_kind)}
                      </StatusBadge>
                      <StatusBadge variant={m.requires_comments ? "emerald" : "slate"}>
                        {m.requires_comments ? "需要评论" : "仅需数量"}
                      </StatusBadge>
                    </div>
                    <div className="text-[11px] text-[var(--text-muted)] truncate">
                      <span className="font-mono text-[var(--accent-3)]">[#{m.goods_id}]</span>{" "}
                      {m.goods_name}
                    </div>
                    <div className="text-[11px] text-[var(--text-muted)]">
                      单价 ¥{m.goods_price} · 数量 {m.goods_min_num}~{m.goods_max_num}
                      {m.goods_beishu && m.goods_beishu > 1 ? ` · 倍数 ${m.goods_beishu}` : ""}
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    <PermissionGate perm={PERMS.SYS_GOODS_UPDATE}>
                      <button
                        type="button"
                        onClick={() => void editSavedMapping(m)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer"
                      >
                        <Edit3 className="w-3 h-3" />
                        编辑
                      </button>
                    </PermissionGate>
                    <PermissionGate perm={PERMS.SYS_GOODS_DELETE}>
                      <button
                        type="button"
                        onClick={() => void handleDeleteMapping(m)}
                        disabled={deletingMappingId === m.goods_id}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] text-rose-400 hover:bg-rose-500/10 cursor-pointer disabled:opacity-60"
                      >
                        <Trash2 className="w-3 h-3" />
                        {deletingMappingId === m.goods_id ? "删除中..." : "删除"}
                      </button>
                    </PermissionGate>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {(goodsList.length > 0 || selectedGood !== null) && (
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 pt-2 border-t border-[var(--border-subtle)]">
            {goodsList.length > 0 && (
              <div className="lg:col-span-5 max-h-96 overflow-y-auto space-y-1.5 pr-1">
                {goodsList.map((g) => (
                  <div
                    key={g.id}
                    onClick={() => void selectGoodForMapping(g)}
                    className={`p-3 rounded-xl border text-xs cursor-pointer transition-colors ${
                      selectedGood?.id === g.id
                        ? "bg-[var(--surface-hover)] border-[var(--accent-1)] text-[var(--text-main)] shadow-[0_0_14px_var(--glow-1)]"
                        : "bg-[var(--surface)] border-[var(--border-subtle)] text-[var(--text-main)] hover:bg-[var(--surface-hover)]"
                    }`}
                  >
                    <div className="font-semibold">
                      [{g.id}] {g.goodsName}
                    </div>
                    <div className="text-[11px] text-[var(--text-muted)] mt-0.5">
                      单价 ¥{g.goodsPrice} · 下单数量范围 {g.goodsMinNum}~{g.goodsMaxNum}
                      {g.goodsBeiShu && g.goodsBeiShu > 1 ? ` · 倍数 ${g.goodsBeiShu}` : ""}
                    </div>
                  </div>
                ))}
              </div>
            )}

            <div className={goodsList.length > 0 ? "lg:col-span-7" : "lg:col-span-12"}>
              {!selectedGood ? (
                <div className="h-full flex items-center justify-center text-xs text-[var(--text-muted)] border border-dashed border-[var(--border-subtle)] rounded-xl p-6">
                  请在左侧选择一个嗨创商品以配置备注昵称、包装方式及下单填写规则
                </div>
              ) : (
                <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <div className="text-sm font-bold text-[var(--text-main)]">
                        配置商品 #{selectedGood.id} · {selectedGood.goodsName}
                      </div>
                      <div className="text-[11px] text-[var(--text-muted)] mt-0.5">
                        单价 ¥{selectedGood.goodsPrice} · 数量范围 {selectedGood.goodsMinNum}~
                        {selectedGood.goodsMaxNum}
                        {selectedGood.goodsBeiShu && selectedGood.goodsBeiShu > 1
                          ? ` · 倍数 ${selectedGood.goodsBeiShu}`
                          : ""}
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => {
                        selectGoodSeqRef.current += 1;
                        setLoadingDetail(false);
                        setSelectedGood(null);
                      }}
                      className="px-2 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer"
                    >
                      收起
                    </button>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 p-3 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-xs">
                    <div>
                      <label className="block font-semibold text-[var(--text-main)] mb-1">
                        备注昵称 *
                      </label>
                      <input
                        type="text"
                        maxLength={200}
                        value={displayName}
                        onChange={(e) => setDisplayName(e.target.value)}
                        placeholder={`如：快手主力文评（原名：${selectedGood.goodsName}）`}
                        className="w-full px-3 py-1.5 rounded-lg theme-input text-xs"
                      />
                    </div>
                    <div>
                      <label className="block font-semibold text-[var(--text-main)] mb-1">
                        包装方式 *
                      </label>
                      <select
                        value={packagingKindSelect}
                        onChange={(e) => {
                          const next = e.target.value;
                          setPackagingKindSelect(next);
                          if (next !== "__custom__") {
                            setCustomRequiresOverride(null);
                          }
                        }}
                        className="w-full px-3 py-1.5 rounded-lg theme-select text-xs"
                      >
                        {BUILTIN_PACKAGING_KINDS.map((k) => (
                          <option key={k.value} value={k.value}>
                            {k.label}（{k.requiresComments ? "需要评论" : "仅需数量"}）
                          </option>
                        ))}
                        <option value="__custom__">自定义包装方式</option>
                      </select>
                    </div>

                    {isCustomPackagingKind && (
                      <div className="sm:col-span-2 grid grid-cols-1 sm:grid-cols-2 gap-3 items-center pt-1">
                        <div>
                          <label className="block text-[11px] text-[var(--text-muted)] mb-1">
                            自定义包装方式名称 *
                          </label>
                          <input
                            type="text"
                            maxLength={32}
                            value={customPackagingKind}
                            onChange={(e) => setCustomPackagingKind(e.target.value)}
                            placeholder="例如：置顶好评、涨粉等（最多32字）"
                            className="w-full px-3 py-1.5 rounded-lg theme-input text-xs"
                          />
                        </div>
                        <label className="inline-flex items-center gap-2 text-xs text-[var(--text-main)] cursor-pointer pt-4 sm:pt-5">
                          <input
                            type="checkbox"
                            checked={effectiveRequiresComments}
                            onChange={(e) => setCustomRequiresOverride(e.target.checked)}
                            className="accent-[var(--accent-1)]"
                          />
                          该自定义方式需要从评论库抽评
                        </label>
                      </div>
                    )}

                    <div className="sm:col-span-2 flex flex-wrap items-center gap-2 text-[11px] text-[var(--text-muted)]">
                      <span>下单模式识别：</span>
                      <StatusBadge variant={effectiveRequiresComments ? "emerald" : "slate"}>
                        {effectiveRequiresComments
                          ? "需要从评论库抽评"
                          : "仅需数量（仅提交快手短链 + 下单数量）"}
                      </StatusBadge>
                      {resolvedPackagingKind === "image_comment" && (
                        <StatusBadge variant="amber">图评渠道当前为预留状态</StatusBadge>
                      )}
                    </div>
                  </div>

                  {loadingDetail ? (
                    <div className="text-xs text-[var(--text-muted)] py-4">
                      正在读取商品下单表单项...
                    </div>
                  ) : (selectedGood.params || []).length === 0 ? (
                    <div className="text-xs text-[var(--text-muted)]">该商品无需额外表单字段</div>
                  ) : (
                    (selectedGood.params || []).map((p) => {
                      const rule = draftMapping[p.model] || { source: "static_value", value: "" };
                      return (
                        <div
                          key={p.model}
                          className="p-3 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)] space-y-2 text-xs"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-semibold text-[var(--text-main)]">
                              下单格子：{p.name}
                            </span>
                          </div>
                          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                            <select
                              value={rule.source}
                              onChange={(e) =>
                                setDraftMapping((prev) => ({
                                  ...prev,
                                  [p.model]: {
                                    ...rule,
                                    source: e.target.value as FieldMappingRule["source"],
                                  },
                                }))
                              }
                              className="px-2.5 py-1.5 rounded-lg theme-select"
                            >
                              <option value="short_url">自动填入：快手短链</option>
                              <option value="comments">自动填入：随机抽取的评论内容</option>
                              <option value="static_value">固定填写内容</option>
                            </select>

                            {rule.source === "comments" && (
                              <select
                                value={rule.separator || "#"}
                                onChange={(e) =>
                                  setDraftMapping((prev) => ({
                                    ...prev,
                                    [p.model]: { ...rule, separator: e.target.value },
                                  }))
                                }
                                className="px-2.5 py-1.5 rounded-lg theme-select"
                              >
                                <option value="#">多条评论按 # 号分隔（嗨创快手评论标准格式）</option>
                                <option value={"\n"}>多条评论按换行分隔</option>
                              </select>
                            )}

                            {rule.source === "static_value" && (
                              <input
                                type="text"
                                value={rule.value || ""}
                                onChange={(e) =>
                                  setDraftMapping((prev) => ({
                                    ...prev,
                                    [p.model]: { ...rule, value: e.target.value },
                                  }))
                                }
                                placeholder="输入固定填写内容"
                                className="px-2.5 py-1.5 rounded-lg theme-input"
                              />
                            )}
                          </div>
                        </div>
                      );
                    })
                  )}

                  <div className="flex items-center justify-end pt-2">
                    <PermissionGate perm={[PERMS.SYS_GOODS_CREATE, PERMS.SYS_GOODS_UPDATE]}>
                      <button
                        type="button"
                        onClick={() => void handleSaveMapping()}
                        disabled={savingMapping}
                        className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-xs font-semibold cursor-pointer disabled:opacity-60"
                      >
                        <Save className="w-3.5 h-3.5" />
                        {savingMapping ? "保存中..." : "保存商品配置"}
                      </button>
                    </PermissionGate>
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </GlassCard>
      )}

      {/* Section 5: 网页登录态（扫码绑定，支持多账号） */}
      {(canDspWebRead || canCreatorRead) && (
      <div data-tour="settings-web-accounts" className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {canDspWebRead &&
        (
          [
            {
              provider: "kuaishou_dsp_web" as const,
              title: "磁力金牛网页后台账号",
              desc: "当官方接口不支持时，用于自动给素材打「已包装」标签（支持扫码绑定多个账号）",
              pool: dspWebPool,
              advOpen: dspAdvOpen,
              setAdvOpen: setDspAdvOpen,
              labelVal: newDspLabel,
              setLabelVal: setNewDspLabel,
              cookieVal: newDspCookie,
              setCookieVal: setNewDspCookie,
            },
          ] as const
        ).map((sec) => (
          <GlassCard key={sec.provider} className="p-5 space-y-4">
            <div className="flex items-start justify-between gap-2">
              <div>
                <h2 className="text-base font-bold text-[var(--text-main)]">{sec.title}</h2>
              </div>
              <PermissionGate perm={PERMS.SYS_DSP_WEB_CREATE}>
                <button
                  type="button"
                  onClick={() => void handleOpenQrModal(sec.provider)}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-primary text-xs font-semibold shrink-0 cursor-pointer"
                >
                  <QrCode className="w-3.5 h-3.5" />
                  扫码登录绑定
                </button>
              </PermissionGate>
            </div>

            <div className="space-y-2 max-h-52 overflow-y-auto pr-1">
              {sec.pool.length === 0 ? (
                <div className="text-xs text-[var(--text-muted)] py-4 text-center border border-dashed border-[var(--border-subtle)] rounded-xl">
                  暂无绑定账号，点击右上角「扫码登录绑定」即可手机扫码接入
                </div>
              ) : (
                sec.pool.map((item) => {
                  const itemMeta = item.meta as Record<string, unknown> | undefined;
                  const brandName = itemMeta?.brand_name;
                  const oauthAccountName = itemMeta?.oauth_account_name;
                  return (
                    <div
                      key={item.id}
                      className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] space-y-2 text-xs"
                    >
                      {/* Row 1: Account Name + Brand/OAuth Badges + Status */}
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <span
                            className="text-sm font-semibold text-[var(--text-main)] truncate"
                            title={item.label}
                          >
                            {item.label}
                          </span>
                          {Boolean(brandName) && (
                            <span className="text-[10px] px-1.5 py-0.5 rounded-full border badge-violet font-medium shrink-0">
                              {String(brandName)}
                            </span>
                          )}
                          {Boolean(oauthAccountName) && (
                            <span className="text-[10px] px-1.5 py-0.5 rounded-full border badge-sky font-medium shrink-0">
                              {String(oauthAccountName)}
                            </span>
                          )}
                        </div>
                        <div className="shrink-0">{poolStatusBadge(item.status, item.is_active)}</div>
                      </div>

                      {/* Row 2: Identifier / Error on left, Action buttons on right */}
                      <div className="flex items-center justify-between gap-2 pt-2 border-t border-[var(--border-subtle)]/60">
                        <div className="min-w-0 flex-1">
                          <div
                            className="text-[11px] font-mono text-[var(--text-muted)] truncate"
                            title={item.public_identifier || "—"}
                          >
                            ID: {item.public_identifier || "—"}
                          </div>
                          {item.last_error && (
                            <div
                              className="text-[11px] text-rose-400 truncate mt-0.5"
                              title={item.last_error}
                            >
                              {item.last_error}
                            </div>
                          )}
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0">
                          <PermissionGate perm={PERMS.SYS_DSP_WEB_RELOGIN}>
                            <button
                              type="button"
                              onClick={() => void handleOpenQrModal(sec.provider, item)}
                              className="inline-flex items-center gap-1 px-2 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer"
                            >
                              <QrCode className="w-3 h-3 text-[var(--accent-1)]" />
                              重新扫码
                            </button>
                          </PermissionGate>
                          <PermissionGate perm={PERMS.SYS_DSP_WEB_UPDATE}>
                            <button
                              type="button"
                              onClick={() => openEditPoolItem(item)}
                              className="px-2 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer"
                            >
                              编辑
                            </button>
                            <button
                              type="button"
                              onClick={() => void handleTestPoolItem(item)}
                              disabled={testingPoolId === item.id}
                              className="px-2 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer disabled:opacity-60"
                            >
                              {testingPoolId === item.id ? "测活中..." : "测活"}
                            </button>
                            <button
                              type="button"
                              onClick={() => void handleTogglePoolActive(item)}
                              className="p-1.5 rounded-lg theme-btn-secondary cursor-pointer"
                              title={item.is_active ? "停用" : "启用"}
                            >
                              <Power className="w-3.5 h-3.5" />
                            </button>
                          </PermissionGate>
                          <PermissionGate perm={PERMS.SYS_DSP_WEB_DELETE}>
                            <button
                              type="button"
                              onClick={() => void handleDeletePoolItem(item)}
                              className="px-2 py-1 rounded-lg text-[11px] text-rose-400 hover:bg-rose-500/10 cursor-pointer"
                            >
                              清除
                            </button>
                          </PermissionGate>
                        </div>
                      </div>
                    </div>
                  );
                })
              )}
            </div>

            <div className="pt-1 border-t border-[var(--border-subtle)]">
              <button
                type="button"
                onClick={() => sec.setAdvOpen(!sec.advOpen)}
                className="inline-flex items-center gap-1 text-[11px] text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer"
              >
                {sec.advOpen ? (
                  <ChevronDown className="w-3.5 h-3.5" />
                ) : (
                  <ChevronRight className="w-3.5 h-3.5" />
                )}
                高级选项：手动粘贴 Cookie
              </button>
              {sec.advOpen && (
                <div className="mt-2 grid grid-cols-1 sm:grid-cols-12 gap-2">
                  <input
                    type="text"
                    value={sec.labelVal}
                    onChange={(e) => sec.setLabelVal(e.target.value)}
                    placeholder="备注名（留空自动识别）"
                    className="sm:col-span-3 px-2.5 py-1.5 rounded-lg theme-input text-xs"
                  />
                  <div className="sm:col-span-7">
                    <PasswordInput
                      value={sec.cookieVal}
                      onChange={(e) => sec.setCookieVal(e.target.value)}
                      placeholder="粘贴网页 Cookie 字符串"
                      className="text-xs"
                    />
                  </div>
                  <PermissionGate perm={PERMS.SYS_DSP_WEB_CREATE}>
                    <button
                      type="button"
                      onClick={() =>
                        void handleAddWebCookieManual(sec.provider, sec.labelVal, sec.cookieVal)
                      }
                      className="sm:col-span-2 px-2.5 py-1.5 rounded-lg theme-btn-secondary text-xs cursor-pointer"
                    >
                      保存
                    </button>
                  </PermissionGate>
                </div>
              )}
            </div>
          </GlassCard>
        ))}

        {canCreatorRead && <CreatorAccountsPanel oauthAccounts={oauthAccounts} />}
      </div>
      )}

      {/* Section 6: Global Monitor & Polling Settings */}
      {canParamsRead && (
      <GlassCard data-tour="settings-params" className="p-5 space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-bold text-[var(--text-main)] flex items-center gap-2">
            <Sliders className="w-4 h-4 text-[var(--tone-emerald-text)]" />
            监控时段、防抖与轮询参数
          </h2>
          <PermissionGate perm={PERMS.SYS_PARAMS_UPDATE}>
            <button
              type="button"
              onClick={() => void handleSaveConfigs()}
              disabled={savingConfigs}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-xs font-semibold cursor-pointer disabled:opacity-60"
            >
              <Save className="w-3.5 h-3.5" />
              {savingConfigs ? "保存中..." : "保存全局参数"}
            </button>
          </PermissionGate>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4 text-xs">
          <div className="p-3.5 rounded-xl bg-[var(--surface-alt)] border border-[var(--border-subtle)] space-y-2">
            <label className="flex items-center gap-2 text-[var(--text-main)] font-semibold cursor-pointer">
              <input
                type="checkbox"
                checked={windowEnabled}
                onChange={(e) => setWindowEnabled(e.target.checked)}
                className="accent-[var(--accent-1)]"
              />
              启用直播监控时段窗口 (UTC+8)
            </label>
            <div className="flex items-center gap-2">
              <input
                type="time"
                value={windowStart}
                onChange={(e) => setWindowStart(e.target.value)}
                className="px-2.5 py-1.5 rounded-lg theme-input"
              />
              <span className="text-[var(--text-muted)]">至</span>
              <input
                type="time"
                value={windowEnd}
                onChange={(e) => setWindowEnd(e.target.value)}
                className="px-2.5 py-1.5 rounded-lg theme-input"
              />
            </div>
          </div>

          <div className="p-3.5 rounded-xl bg-[var(--surface-alt)] border border-[var(--border-subtle)] space-y-2">
            <div className="text-[var(--text-muted)]">全局防抖次数、快速复核与轮询参数</div>
            <div className="grid grid-cols-2 gap-2">
              <div>
                <span className="text-[11px] text-[var(--text-muted)]">防抖次数</span>
                <input
                  type="number"
                  min={1}
                  max={10}
                  value={debounceCount}
                  onChange={(e) => setDebounceCount(Number(e.target.value) || 2)}
                  className="w-full mt-1 px-2.5 py-1.5 rounded-lg theme-input"
                />
              </div>
              <div>
                <span className="text-[11px] text-[var(--text-muted)]">快速复核(秒)</span>
                <input
                  type="number"
                  min={5}
                  max={300}
                  value={debounceRecheckSec}
                  onChange={(e) => setDebounceRecheckSec(Number(e.target.value) || 30)}
                  title="首次检测到疑似开播/下播后，等待多少秒自动单独复核一次"
                  className="w-full mt-1 px-2.5 py-1.5 rounded-lg theme-input"
                />
              </div>
              <div>
                <span className="text-[11px] text-[var(--text-muted)]">后台轮询(秒)</span>
                <input
                  type="number"
                  min={30}
                  value={liveIntervalSec}
                  onChange={(e) => setLiveIntervalSec(Number(e.target.value) || 120)}
                  className="w-full mt-1 px-2.5 py-1.5 rounded-lg theme-input"
                />
              </div>
              <div>
                <span className="text-[11px] text-[var(--text-muted)]">看板刷新(秒)</span>
                <input
                  type="number"
                  min={5}
                  max={3600}
                  value={dashboardRefreshSec}
                  onChange={(e) => setDashboardRefreshSec(Number(e.target.value) || 30)}
                  className="w-full mt-1 px-2.5 py-1.5 rounded-lg theme-input"
                />
              </div>
            </div>
          </div>

          <div className="p-3.5 rounded-xl bg-[var(--surface-alt)] border border-[var(--border-subtle)] space-y-2">
            <div className="text-[var(--text-muted)]">包装抽评默认值</div>
            <div>
              <span className="text-[11px] text-[var(--text-muted)]">默认抽评条数</span>
              <input
                type="number"
                min={1}
                value={defaultPickCount}
                onChange={(e) => setDefaultPickCount(Number(e.target.value) || 10)}
                className="w-full mt-1 px-2.5 py-1.5 rounded-lg theme-input"
              />
            </div>
          </div>

          <div className="md:col-span-2 p-3.5 rounded-xl bg-[var(--surface-alt)] border border-[var(--border-subtle)] space-y-2.5">
            <div className="flex items-center justify-between gap-2 flex-wrap">
              <div className="text-[var(--text-main)] font-semibold">
                嗨创余额不足飞书提醒（管理员配置）
              </div>
              <label className="flex items-center gap-2 text-[var(--text-main)] cursor-pointer">
                <input
                  type="checkbox"
                  checked={balanceAlertEnabled}
                  onChange={(e) => setBalanceAlertEnabled(e.target.checked)}
                  className="accent-[var(--accent-1)]"
                />
                余额不足时发送飞书群提醒
              </label>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <span className="text-[11px] text-[var(--text-muted)]">最低余额提醒阈值 (¥)</span>
                <input
                  type="number"
                  min={0}
                  step="1"
                  value={balanceAlertThreshold}
                  onChange={(e) => setBalanceAlertThreshold(Math.max(0, Number(e.target.value) || 0))}
                  className="w-full mt-1 px-2.5 py-1.5 rounded-lg theme-input"
                />
              </div>
              <div>
                <span className="text-[11px] text-[var(--text-muted)]">接收提醒的飞书群（可多选）</span>
                <div className="flex flex-wrap gap-1.5 mt-1">
                  {feishuGroups.length === 0 ? (
                    <span className="text-xs text-[var(--text-muted)]">暂无飞书通知组</span>
                  ) : (
                    feishuGroups.map((fg) => {
                      const checked = balanceAlertFeishuGroupIds.includes(fg.id);
                      return (
                        <label
                          key={fg.id}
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
                              setBalanceAlertFeishuGroupIds((prev) =>
                                prev.includes(fg.id)
                                  ? prev.filter((id) => id !== fg.id)
                                  : [...prev, fg.id]
                              )
                            }
                            className="accent-[var(--accent-1)]"
                          />
                          <span>{fg.name}</span>
                        </label>
                      );
                    })
                  )}
                </div>
              </div>
            </div>
            <p className="text-[11px] text-[var(--text-muted)]">
              仅在嗨创余额低于阈值并自动暂停规则时发飞书群提醒；自动化执行成功条数与异常报告会推送至右上角「通知」。
            </p>
          </div>
        </div>
      </GlassCard>
      )}

      {/* Section 7: Session Expiry Feishu Alert Config (Independent RBAC) */}
      {canSessionAlertRead && (
      <GlassCard className="p-5 space-y-4">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <h2 className="text-base font-bold text-[var(--text-main)] flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 text-[var(--tone-amber-text)]" />
            账号登录失效飞书告警
          </h2>
          <PermissionGate perm={PERMS.SYS_SESSION_ALERT_UPDATE}>
            <button
              type="button"
              onClick={() => void handleSaveSessionAlertConfig()}
              disabled={savingSessionAlert}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-xs font-semibold cursor-pointer disabled:opacity-60"
            >
              <Save className="w-3.5 h-3.5" />
              {savingSessionAlert ? "保存中..." : "保存告警配置"}
            </button>
          </PermissionGate>
        </div>
        <div className="p-3.5 rounded-xl bg-[var(--surface-alt)] border border-[var(--border-subtle)] space-y-2.5 text-xs">
          <label className="flex items-center gap-2 text-[var(--text-main)] cursor-pointer">
            <input
              type="checkbox"
              checked={sessionAlertEnabled}
              onChange={(e) => setSessionAlertEnabled(e.target.checked)}
              className="accent-[var(--accent-1)]"
            />
            创作者 / 金牛网页 / 开放平台账号失效时推送飞书告警
          </label>
          <div>
            <span className="text-[11px] text-[var(--text-muted)]">接收告警的飞书群（可多选）</span>
            <div className="flex flex-wrap gap-1.5 mt-1">
              {feishuGroups.length === 0 ? (
                <span className="text-xs text-[var(--text-muted)]">暂无飞书通知组</span>
              ) : (
                feishuGroups.map((fg) => {
                  const checked = sessionAlertFeishuGroupIds.includes(fg.id);
                  return (
                    <label
                      key={fg.id}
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
                          setSessionAlertFeishuGroupIds((prev) =>
                            prev.includes(fg.id)
                              ? prev.filter((id) => id !== fg.id)
                              : [...prev, fg.id]
                          )
                        }
                        className="accent-[var(--accent-1)]"
                      />
                      <span>{fg.name}</span>
                    </label>
                  );
                })
              )}
            </div>
          </div>
        </div>
      </GlassCard>
      )}

      {/* QR Login Modal */}
      <Modal
        open={qrModalOpen}
        onClose={() => {
          stopQrPolling();
          setQrTargetItem(null);
          setQrModalOpen(false);
        }}
        title={qrTargetItem ? `重新扫码续登：${qrTargetItem.label}` : "扫描二维码登录"}
      >
        <div className="space-y-4 text-xs text-center">
          <p className="text-[var(--text-muted)]">
            请使用快手 App 扫描下方二维码并确认登录
          </p>
          {qrSession?.qr_image_base64 ? (
            <div className="inline-flex items-center justify-center rounded-2xl border border-[var(--border-subtle)] bg-white p-4 shadow-lg">
              <img
                src={qrSession.qr_image_base64}
                alt="快手登录二维码"
                style={{ imageRendering: "pixelated" }}
                className="w-64 h-64 object-contain"
              />
            </div>
          ) : (
            <div className="py-16 text-[var(--text-muted)]">正在获取登录二维码，请稍候...</div>
          )}
          <div className="flex items-center justify-center gap-3">
            <span className="text-[var(--accent-3)] font-semibold">
              {qrSession?.status === "pending" && "等待手机扫码确认..."}
              {qrSession?.status === "initializing" && "正在获取登录二维码..."}
              {qrSession?.status === "expired" && "二维码已过期"}
              {qrSession?.status === "error" && (qrSession.error || "获取二维码失败")}
            </span>
            <button
              type="button"
              onClick={() => void handleOpenQrModal("kuaishou_dsp_web", qrTargetItem)}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer"
            >
              <RefreshCw className="w-3 h-3" />
              刷新二维码
            </button>
          </div>
        </div>
      </Modal>

      {/* Unified Edit Modal */}
      <Modal
        open={editTarget !== null}
        onClose={() => setEditTarget(null)}
        title={
          editTarget?.kind === "global_app"
            ? "编辑全局网站应用凭据"
            : editTarget?.kind === "oauth_account"
              ? "编辑快手授权账户"
              : "编辑凭据配置"
        }
      >
        {editTarget && (
          <div className="space-y-4 text-xs">
            {editTarget.kind === "global_app" && (
              <>
                <div>
                  <label className="block text-[var(--text-muted)] mb-1">APP ID</label>
                  <input
                    type="text"
                    value={editPublicId}
                    onChange={(e) => setEditPublicId(e.target.value)}
                    className="w-full px-3 py-2 rounded-xl theme-input"
                  />
                </div>
                <div>
                  <label className="block text-[var(--text-muted)] mb-1">
                    新 APP Secret（留空则保留原密钥）
                  </label>
                  <PasswordInput
                    value={editSecret1}
                    onChange={(e) => setEditSecret1(e.target.value)}
                    placeholder="留空不修改"
                  />
                </div>
              </>
            )}

            {editTarget.kind === "oauth_account" && (
              <>
                <div>
                  <label className="block text-[var(--text-muted)] mb-1">账户备注名称</label>
                  <input
                    type="text"
                    value={editLabel}
                    onChange={(e) => setEditLabel(e.target.value)}
                    className="w-full px-3 py-2 rounded-xl theme-input"
                  />
                </div>
                <div>
                  <label className="block text-[var(--text-muted)] mb-1">所属品牌</label>
                  <select
                    value={editBrandId}
                    onChange={(e) => setEditBrandId(e.target.value)}
                    className="w-full px-3 py-2 rounded-xl theme-select"
                  >
                    <option value="">不限/通用</option>
                    {brands.map((b) => (
                      <option key={b.id} value={String(b.id)}>
                        {b.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block text-[var(--text-muted)] mb-1">
                    重新绑定一次性授权码 auth_code（可选，留空保持当前授权）
                  </label>
                  <input
                    type="text"
                    value={editSecret1}
                    onChange={(e) => setEditSecret1(e.target.value)}
                    placeholder="如需重新授权请粘贴新 auth_code"
                    className="w-full px-3 py-2 rounded-xl theme-input"
                  />
                </div>
              </>
            )}

            {editTarget.kind === "pool_item" && (
              <>
                <div>
                  <label className="block text-[var(--text-muted)] mb-1">备注名称</label>
                  <input
                    type="text"
                    value={editLabel}
                    onChange={(e) => setEditLabel(e.target.value)}
                    className="w-full px-3 py-2 rounded-xl theme-input"
                  />
                </div>
                {editTarget.item.provider === "kuaishou_dsp_web" && (
                  <>
                    <div>
                      <label className="block text-[var(--text-muted)] mb-1">所属品牌（可选）</label>
                      <select
                        value={editBrandId}
                        onChange={(e) => setEditBrandId(e.target.value)}
                        className="w-full px-3 py-2 rounded-xl theme-select"
                      >
                        <option value="">不限/通用默认</option>
                        {brands.map((b) => (
                          <option key={b.id} value={String(b.id)}>
                            {b.name}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className="block text-[var(--text-muted)] mb-1">
                        关联磁力金牛账户（可选，用于优先匹配查短链时的关联账户）
                      </label>
                      <select
                        value={editDspOAuthId}
                        onChange={(e) => setEditDspOAuthId(e.target.value)}
                        className="w-full px-3 py-2 rounded-xl theme-select"
                      >
                        <option value="">自动匹配（按名称/广告主/跨号兜底）</option>
                        {oauthAccounts
                          .filter(
                            (o) =>
                              !editBrandId ||
                              o.brand_id === null ||
                              o.brand_id === undefined ||
                              String(o.brand_id) === editBrandId
                          )
                          .map((o) => (
                            <option key={o.id} value={String(o.id)}>
                              {o.account_name}
                              {o.brand_name ? ` (${o.brand_name})` : ""}
                            </option>
                          ))}
                      </select>
                    </div>
                  </>
                )}
                {editTarget.item.provider === "yunyeka" && (
                  <div>
                    <label className="block text-[var(--text-muted)] mb-1">TokenID</label>
                    <input
                      type="text"
                      value={editPublicId}
                      onChange={(e) => setEditPublicId(e.target.value)}
                      className="w-full px-3 py-2 rounded-xl theme-input"
                    />
                  </div>
                )}
                <div>
                  <label className="block text-[var(--text-muted)] mb-1">
                    {editTarget.item.provider === "sandbase"
                      ? "新 API Key（留空保留原密钥）"
                      : editTarget.item.provider === "yunyeka"
                        ? "新 TokenKey（留空保留原密钥）"
                        : "新 Cookie（留空保留原登录态）"}
                  </label>
                  <PasswordInput
                    value={editSecret1}
                    onChange={(e) => setEditSecret1(e.target.value)}
                    placeholder="留空不修改"
                  />
                </div>
              </>
            )}

            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setEditTarget(null)}
                className="px-4 py-2 rounded-xl theme-btn-secondary cursor-pointer"
              >
                取消
              </button>
              <button
                type="button"
                onClick={() => void handleSaveEditModal()}
                disabled={savingEdit}
                className="px-4 py-2 rounded-xl theme-btn-primary font-semibold cursor-pointer disabled:opacity-60"
              >
                {savingEdit ? "保存中..." : "保存修改"}
              </button>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}
