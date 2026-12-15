export type TourPlacement = "bottom" | "top" | "left" | "right" | "center";

export interface TourStep {
  id: string;
  title: string;
  description: string;
  selector?: string;
  placement?: TourPlacement;
  badge?: string;
}

export type PageTourKey =
  | "dashboard"
  | "live"
  | "feishu"
  | "materials"
  | "comments"
  | "visibility"
  | "admin_brands"
  | "admin_users"
  | "admin_audit"
  | "admin_settings";

export interface PageTourConfig {
  key: PageTourKey;
  pageTitle: string;
  steps: TourStep[];
}

const STORAGE_PREFIX = "hongmai_onboarding_seen_v1:";

export function resolveTourKey(pathname: string): PageTourKey | null {
  if (pathname === "/") return "dashboard";
  if (pathname.startsWith("/live")) return "live";
  if (pathname.startsWith("/feishu")) return "feishu";
  if (pathname.startsWith("/materials")) return "materials";
  if (pathname.startsWith("/comments")) return "comments";
  if (pathname.startsWith("/visibility")) return "visibility";
  if (pathname.startsWith("/admin/brands")) return "admin_brands";
  if (pathname.startsWith("/admin/users")) return "admin_users";
  if (pathname.startsWith("/admin/audit")) return "admin_audit";
  if (pathname.startsWith("/admin/settings")) return "admin_settings";
  return null;
}

export function getSeenPageTours(userId: number | string): Record<string, boolean> {
  try {
    const raw = localStorage.getItem(`${STORAGE_PREFIX}${userId}`);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? (parsed as Record<string, boolean>) : {};
  } catch {
    return {};
  }
}

export function hasSeenPageTour(userId: number | string, pageKey: PageTourKey): boolean {
  return Boolean(getSeenPageTours(userId)[pageKey]);
}

export function markPageTourSeen(userId: number | string, pageKey: PageTourKey): void {
  try {
    const current = getSeenPageTours(userId);
    current[pageKey] = true;
    localStorage.setItem(`${STORAGE_PREFIX}${userId}`, JSON.stringify(current));
  } catch {
    // ignore storage errors
  }
}

export const PAGE_TOURS: Record<PageTourKey, PageTourConfig> = {
  dashboard: {
    key: "dashboard",
    pageTitle: "总览看板",
    steps: [
      {
        id: "dash-welcome",
        title: "欢迎来到红脉工坊",
        description:
          "这里是运营中枢总览看板，汇聚直播监控、素材包装、自动化规则与站内消息的实时脉搏。",
        selector: '[data-tour="dashboard-header"]',
        placement: "bottom",
      },
      {
        id: "dash-kpi",
        title: "核心经营 KPI 指标",
        description:
          "一眼掌握当前直播中数量、素材库总量、包装订单与自动回复执行状态，数据随业务实时更新。",
        selector: '[data-tour="dashboard-kpi"]',
        placement: "bottom",
      },
      {
        id: "dash-shortcuts",
        title: "高频业务快捷入口",
        description:
          "点击对应卡片即可直达直播监控、素材包装台账、包装内容库或视频可见性管理等常用工作台。",
        selector: '[data-tour="dashboard-shortcuts"]',
        placement: "top",
      },
      {
        id: "dash-snapshot",
        title: "直播与订单实时快照",
        description:
          "实时展示近期开播动态与最新包装订单进度，方便快速排查异常或跳转查看详情。",
        selector: '[data-tour="dashboard-snapshot"]',
        placement: "top",
      },
      {
        id: "dash-topbar",
        title: "右上角全局工具栏",
        description:
          "随时点击「新手引导」重播当前页说明；铃铛图标接收通知，最右侧头像可编辑昵称、上传头像或修改密码。",
        selector: '[data-tour="topbar-actions"]',
        placement: "bottom",
      },
    ],
  },
  live: {
    key: "live",
    pageTitle: "直播间监控",
    steps: [
      {
        id: "live-head",
        title: "快手直播间监控看板",
        description:
          "支持手动新增、从磁力金牛导入达人直播间，并支持「一键全部探测」与「刷新」实时掌握开播状态。",
        selector: '[data-tour="live-header"]',
        placement: "bottom",
      },
      {
        id: "live-brand",
        title: "按品牌与状态筛选",
        description:
          "可按所属品牌、开播状态或关键词快速定位目标直播间，仅展示您有权限查看的品牌数据。",
        selector: '[data-tour="live-brand-filter"]',
        placement: "bottom",
      },
      {
        id: "live-batch",
        title: "批量巡检与启停工具栏",
        description:
          "勾选多张直播间卡片后，可一键批量开启/暂停自动监控或集中调整巡检参数。",
        selector: '[data-tour="live-batch-toolbar"]',
        placement: "bottom",
      },
      {
        id: "live-grid",
        title: "直播间状态卡片",
        description:
          "每张卡片展示主播昵称、开播状态、关联飞书群与最近探测时间；点击卡片可跳转直播间，也可单独探测或查看日志。",
        selector: '[data-tour="live-room-grid"]',
        placement: "top",
      },
    ],
  },
  feishu: {
    key: "feishu",
    pageTitle: "飞书通知组",
    steps: [
      {
        id: "feishu-head",
        title: "飞书通知组管理",
        description:
          "在这里配置不同品牌/业务的飞书群 Webhook 机器人，用于直播开播提醒与嗨创余额不足熔断告警。",
        selector: '[data-tour="feishu-header"]',
        placement: "bottom",
      },
      {
        id: "feishu-brand",
        title: "按品牌筛选通知组",
        description:
          "快速切换查看各个品牌绑定的飞书群，支持新建、编辑或删除通知组。",
        selector: '[data-tour="feishu-brand-filter"]',
        placement: "bottom",
      },
      {
        id: "feishu-list",
        title: "Webhook 连通测试与发送日志",
        description:
          "每个通知组均可一键发送测试消息验证 Webhook 有效性，并可随时查看历史推送记录。",
        selector: '[data-tour="feishu-groups-list"]',
        placement: "top",
      },
    ],
  },
  materials: {
    key: "materials",
    pageTitle: "素材与包装台账",
    steps: [
      {
        id: "mat-head",
        title: "素材与包装核心工作台",
        description:
          "支持批量查短链入库、从磁力金牛视频库选品同步，以及查看个人创建的素材包装与打标全链路状态。",
        selector: '[data-tour="materials-header"]',
        placement: "bottom",
      },
      {
        id: "mat-tabs",
        title: "三大核心视图切换",
        description:
          "可在「素材台账」「包装订单中心」「自动化规则」之间自由切换，覆盖手动包装、进度追踪与定时全自动包装。",
        selector: '[data-tour="materials-tabs"]',
        placement: "bottom",
      },
      {
        id: "mat-filters",
        title: "多维筛选与自定义列",
        description:
          "支持按品牌/账户、包装状态（未包装/包装中/已包装）、打标状态筛选；右侧图标按钮可自定义表格列显隐与拖拽排序。",
        selector: '[data-tour="materials-filters"]',
        placement: "bottom",
      },
      {
        id: "mat-table",
        title: "素材列表与多模式组合包装",
        description:
          "支持单条或勾选多条素材发起「组合包装」，按评论分组配比独立随机抽评并预览；下单后后台自动异步给金牛素材打标。",
        selector: '[data-tour="materials-table"]',
        placement: "top",
      },
    ],
  },
  comments: {
    key: "comments",
    pageTitle: "包装内容库",
    steps: [
      {
        id: "cmt-head",
        title: "包装评论内容库",
        description:
          "集中维护各品牌/商品的种草文评、下单咨询文案，并支持配置可选「预设回复」用于订单完成后自动回复。",
        selector: '[data-tour="comments-header"]',
        placement: "bottom",
      },
      {
        id: "cmt-brand",
        title: "品牌与商品 SPU 级联筛选",
        description:
          "按品牌与具体商品筛选分组；下单时系统也会优先匹配本品牌本商品及通用分组，避免串品。",
        selector: '[data-tour="comments-brand-filter"]',
        placement: "bottom",
      },
      {
        id: "cmt-groups",
        title: "左侧评论分组管理",
        description:
          "点击左侧分组即可切换编辑其下属文案，支持新建分组、设定分组归属商品以及启用/停用状态。",
        selector: '[data-tour="comments-groups"]',
        placement: "right",
      },
      {
        id: "cmt-editor",
        title: "右侧文案编辑与批量导入",
        description:
          "支持单条新增、批量导入评论与预设回复文案，并可随时切换启用状态或按关键词检索。",
        selector: '[data-tour="comments-editor"]',
        placement: "left",
      },
    ],
  },
  visibility: {
    key: "visibility",
    pageTitle: "视频可见性管理",
    steps: [
      {
        id: "vis-head",
        title: "视频可见性管理",
        description:
          "用于清理投流素材的个人主页曝光：本地上传素材先同步主页再删除，已同步主页素材直接执行删除并同步台账。",
        selector: '[data-tour="visibility-header"]',
        placement: "bottom",
      },
      {
        id: "vis-workbench",
        title: "创作者账号与筛选工作台",
        description:
          "选择品牌与绑定的快手创作者账号，支持按来源、时间范围与素材 ID/名称快速检索金牛视频。",
        selector: '[data-tour="visibility-workbench"]',
        placement: "bottom",
      },
      {
        id: "vis-table",
        title: "批量勾选与预检删除",
        description:
          "勾选目标视频后点击批量删除，系统会先弹出二次预检确认清单，展示逐条执行进度与结果。",
        selector: '[data-tour="visibility-table"]',
        placement: "top",
      },
      {
        id: "vis-logs",
        title: "删除执行审计记录",
        description:
          "下方实时记录每次批量删除的成功/失败条数与明细，方便随时核对回溯。",
        selector: '[data-tour="visibility-logs"]',
        placement: "top",
      },
    ],
  },
  admin_brands: {
    key: "admin_brands",
    pageTitle: "品牌与商品",
    steps: [
      {
        id: "brand-head",
        title: "品牌与商品 SPU 管理",
        description:
          "维护系统内的合作品牌及各品牌旗下的商品 SPU，供内容库分组、自动化规则与账号隔离使用。",
        selector: '[data-tour="brands-header"]',
        placement: "bottom",
      },
      {
        id: "brand-left",
        title: "左侧品牌列表与排序",
        description:
          "可新增/编辑品牌名称、标识色与启停状态，并支持调整品牌展示排序。",
        selector: '[data-tour="brands-left"]',
        placement: "right",
      },
      {
        id: "brand-right",
        title: "右侧商品 SPU 管理",
        description:
          "选中左侧品牌后，可在右侧维护该品牌的商品列表，支持单条新增与批量导入。",
        selector: '[data-tour="brands-right"]',
        placement: "left",
      },
    ],
  },
  admin_users: {
    key: "admin_users",
    pageTitle: "用户与权限",
    steps: [
      {
        id: "user-head",
        title: "用户与 RBAC 权限中心",
        description:
          "管理系统成员账号、角色绑定与品牌数据范围，并支持按功能模块精细化勾选增删改查权限。",
        selector: '[data-tour="users-header"]',
        placement: "bottom",
      },
      {
        id: "user-tabs",
        title: "账号列表与角色权限切换",
        description:
          "在「用户管理」与「角色与权限矩阵」两个视图之间切换，分别维护账号信息与角色权限。",
        selector: '[data-tour="users-tabs"]',
        placement: "bottom",
      },
      {
        id: "user-body",
        title: "精细化权限与唯一超管保护",
        description:
          "系统确保「超级管理员」唯一性，非超管成员严格按所选品牌与「是否可看全部台账」等权限隔离数据。",
        selector: '[data-tour="users-content"]',
        placement: "top",
      },
    ],
  },
  admin_audit: {
    key: "admin_audit",
    pageTitle: "操作审计日志",
    steps: [
      {
        id: "audit-head",
        title: "全链路操作审计日志",
        description:
          "自动记录登录、改密、下单、删除、配置修改等关键后台操作，保障生产操作可追溯。",
        selector: '[data-tour="audit-header"]',
        placement: "bottom",
      },
      {
        id: "audit-filters",
        title: "多维条件检索",
        description:
          "支持按操作人、模块类型、请求状态码与关键字快速定位审计记录。",
        selector: '[data-tour="audit-filters"]',
        placement: "bottom",
      },
      {
        id: "audit-table",
        title: "审计明细与请求摘要",
        description:
          "每条记录均保留脱敏后的请求/响应摘要与客户端 IP，方便安全排查与责任核对。",
        selector: '[data-tour="audit-table"]',
        placement: "top",
      },
    ],
  },
  admin_settings: {
    key: "admin_settings",
    pageTitle: "系统与配置",
    steps: [
      {
        id: "set-head",
        title: "系统与接口配置中心",
        description:
          "页面按您的角色权限自动展示可管理的配置卡片，无权模块将自动隐藏，互不干扰。",
        selector: '[data-tour="settings-header"]',
        placement: "bottom",
      },
      {
        id: "set-oauth",
        title: "磁力引擎开放平台",
        description:
          "配置全局网站应用凭据，并按品牌绑定多个快手 OAuth 授权账户，系统每 30 分钟自动巡检续期。",
        selector: '[data-tour="settings-oauth"]',
        placement: "bottom",
      },
      {
        id: "set-pools",
        title: "SandBase 短链池 & 嗨创凭据池",
        description:
          "支持配置多条凭据实现高可用轮询；额度不足或限流时自动切换下一条，并实时汇总嗨创总余额。",
        selector: '[data-tour="settings-pools"]',
        placement: "top",
      },
      {
        id: "set-goods",
        title: "嗨创商品配置",
        description:
          "从嗨创拉取商品并设定备注昵称、包装类型（文评/点赞等）与下单字段映射，供台账多模式组合下单使用。",
        selector: '[data-tour="settings-goods"]',
        placement: "top",
      },
      {
        id: "set-web",
        title: "金牛网页后台 & 创作者账号",
        description:
          "支持扫码登录或手动粘贴 Cookie 接入金牛网页后台账号（用于打标）和快手创作者账号（用于删除视频）。",
        selector: '[data-tour="settings-web-accounts"]',
        placement: "top",
      },
      {
        id: "set-params",
        title: "全局系统参数与余额告警",
        description:
          "统一调整直播监控时段、防抖次数、轮询频率以及嗨创余额不足飞书告警阈值。",
        selector: '[data-tour="settings-params"]',
        placement: "top",
      },
    ],
  },
};
