export const PERMS = {
  // 直播间监控
  LIVE_READ: "live:read",
  LIVE_CREATE: "live:create",
  LIVE_UPDATE: "live:update",
  LIVE_DELETE: "live:delete",
  LIVE_PROBE: "live:probe",

  // 飞书通知组
  FEISHU_READ: "feishu:read",
  FEISHU_CREATE: "feishu:create",
  FEISHU_UPDATE: "feishu:update",
  FEISHU_DELETE: "feishu:delete",
  FEISHU_TEST: "feishu:test",

  // 素材台账
  MATERIAL_READ: "material:read",
  MATERIAL_READ_ALL: "material:read_all",
  MATERIAL_CREATE: "material:create",
  MATERIAL_UPDATE: "material:update",
  MATERIAL_DELETE: "material:delete",
  RENAME_EXECUTE: "rename:execute",
  MATERIAL_RECOVER_TAG: "material:recover_tag",
  CLIP_LAB_READ: "clip_lab:read",
  CLIP_LAB_IMPORT: "clip_lab:import",
  CLIP_LAB_ANNOTATE: "clip_lab:annotate",
  CLIP_LAB_EXPORT: "clip_lab:export",

  // 包装订单
  ORDER_READ: "order:read",
  ORDER_CREATE: "order:create",
  ORDER_REPLY: "order:reply",

  // 自动化规则
  AUTOMATION_READ: "automation:read",
  AUTOMATION_CREATE: "automation:create",
  AUTOMATION_UPDATE: "automation:update",
  AUTOMATION_DELETE: "automation:delete",
  AUTOMATION_RUN: "automation:run",

  // 包装内容库
  COMMENT_READ: "comment:read",
  COMMENT_READ_ALL: "comment:read_all",
  COMMENT_CREATE: "comment:create",
  COMMENT_UPDATE: "comment:update",
  COMMENT_DELETE: "comment:delete",

  // 视频可见性管理
  VISIBILITY_READ: "visibility:read",
  VISIBILITY_READ_ALL: "visibility:read_all",
  VISIBILITY_DELETE: "visibility:delete",
  VISIBILITY_RECOVER_DELETE: "visibility:recover_delete",

  // 品牌与商品
  BRAND_READ: "brand:read",
  BRAND_CREATE: "brand:create",
  BRAND_UPDATE: "brand:update",
  BRAND_DELETE: "brand:delete",

  // 用户与角色
  RBAC_READ: "rbac:read",
  RBAC_CREATE: "rbac:create",
  RBAC_UPDATE: "rbac:update",
  RBAC_DELETE: "rbac:delete",

  // 系统与配置（7个细分模块）
  SYS_OAUTH_READ: "sys_oauth:read",
  SYS_OAUTH_CREATE: "sys_oauth:create",
  SYS_OAUTH_UPDATE: "sys_oauth:update",
  SYS_OAUTH_DELETE: "sys_oauth:delete",

  SYS_SANDBASE_READ: "sys_sandbase:read",
  SYS_SANDBASE_CREATE: "sys_sandbase:create",
  SYS_SANDBASE_UPDATE: "sys_sandbase:update",
  SYS_SANDBASE_DELETE: "sys_sandbase:delete",

  SYS_HAICHUANG_READ: "sys_haichuang:read",
  SYS_HAICHUANG_CREATE: "sys_haichuang:create",
  SYS_HAICHUANG_UPDATE: "sys_haichuang:update",
  SYS_HAICHUANG_DELETE: "sys_haichuang:delete",

  SYS_GOODS_READ: "sys_goods:read",
  SYS_GOODS_CREATE: "sys_goods:create",
  SYS_GOODS_UPDATE: "sys_goods:update",
  SYS_GOODS_DELETE: "sys_goods:delete",

  SYS_DSP_WEB_READ: "sys_dsp_web:read",
  SYS_DSP_WEB_CREATE: "sys_dsp_web:create",
  SYS_DSP_WEB_UPDATE: "sys_dsp_web:update",
  SYS_DSP_WEB_RELOGIN: "sys_dsp_web:relogin",
  SYS_DSP_WEB_DELETE: "sys_dsp_web:delete",

  SYS_CREATOR_READ: "sys_creator:read",
  SYS_CREATOR_CREATE: "sys_creator:create",
  SYS_CREATOR_UPDATE: "sys_creator:update",
  SYS_CREATOR_RELOGIN: "sys_creator:relogin",
  SYS_CREATOR_DELETE: "sys_creator:delete",

  SYS_PARAMS_READ: "sys_params:read",
  SYS_PARAMS_UPDATE: "sys_params:update",

  SYS_SESSION_ALERT_READ: "sys_session_alert:read",
  SYS_SESSION_ALERT_UPDATE: "sys_session_alert:update",

  // 站内公告与更新日志
  ANNOUNCEMENT_READ: "announcement:read",
  ANNOUNCEMENT_CREATE: "announcement:create",
  ANNOUNCEMENT_UPDATE: "announcement:update",
  ANNOUNCEMENT_DELETE: "announcement:delete",

  // 审计日志
  AUDIT_READ: "audit:read",
} as const;

export type PermCode = (typeof PERMS)[keyof typeof PERMS] | string;

export const SYSTEM_ANY_READ_PERMS: PermCode[] = [
  PERMS.SYS_OAUTH_READ,
  PERMS.SYS_SANDBASE_READ,
  PERMS.SYS_HAICHUANG_READ,
  PERMS.SYS_GOODS_READ,
  PERMS.SYS_DSP_WEB_READ,
  PERMS.SYS_CREATOR_READ,
  PERMS.SYS_PARAMS_READ,
  PERMS.SYS_SESSION_ALERT_READ,
];

export const PERMISSION_MODULE_LABELS: Record<string, string> = {
  live: "直播间监控",
  feishu: "飞书通知组",
  material: "素材台账",
  clip_lab: "剪辑工作台",
  order: "包装订单",
  automation: "自动化规则",
  comment: "包装内容库",
  visibility: "视频可见性管理",
  brand: "品牌与商品",
  rbac: "用户与角色",
  sys_oauth: "系统配置 · 磁力引擎开放平台",
  sys_sandbase: "系统配置 · SandBase 短链池",
  sys_haichuang: "系统配置 · 嗨创凭据池",
  sys_goods: "系统配置 · 嗨创商品配置",
  sys_dsp_web: "系统配置 · 金牛网页后台账号",
  sys_creator: "系统配置 · 快手创作者账号",
  sys_params: "系统配置 · 全局系统参数",
  sys_session_alert: "系统配置 · 账号失效告警",
  announcement: "站内公告与更新日志",
  audit: "操作审计日志",
};

export function hasPermission(userPerms: string[] | undefined, required?: PermCode | PermCode[]): boolean {
  if (!required) return true;
  if (!userPerms || userPerms.length === 0) return false;
  if (Array.isArray(required)) {
    return required.some((p) => userPerms.includes(p));
  }
  return userPerms.includes(required);
}
