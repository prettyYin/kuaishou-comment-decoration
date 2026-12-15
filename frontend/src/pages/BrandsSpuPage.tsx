import React, { useCallback, useEffect, useState } from "react";
import {
  Check,
  Edit3,
  GripVertical,
  Layers,
  Package,
  Plus,
  Power,
  RefreshCw,
  Tags,
  Trash2,
  Upload,
} from "lucide-react";
import { useConfirm } from "@/components/ConfirmDialog";
import { GlassCard } from "@/components/GlassCard";
import { Modal } from "@/components/Modal";
import { PermissionGate } from "@/components/PermissionGate";
import { StatusBadge } from "@/components/StatusBadge";
import { useToast } from "@/components/Toast";
import { TruncatedText } from "@/components/TruncatedText";
import { ApiError, api, unwrapList } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import type {
  BrandItem,
  BrandSpuBatchImportResponse,
  BrandSpuItem,
} from "@/types/api";

const ACCENT_SWATCHES = [
  "#f43f5e",
  "#0ea5e9",
  "#10b981",
  "#f59e0b",
  "#8b5cf6",
  "#ec4899",
  "#06b6d4",
  "#4f46e5",
];

export function BrandsSpuPage() {
  const { showToast } = useToast();
  const confirm = useConfirm();
  const { can } = useAuth();
  const canUpdateBrand = can(PERMS.BRAND_UPDATE);

  // Brands state
  const [brands, setBrands] = useState<BrandItem[]>([]);
  const [loadingBrands, setLoadingBrands] = useState(true);
  const [selectedBrandId, setSelectedBrandId] = useState<number | null>(null);

  // Brand modal
  const [brandModalOpen, setBrandModalOpen] = useState(false);
  const [editingBrand, setEditingBrand] = useState<BrandItem | null>(null);
  const [brandCode, setBrandCode] = useState("");
  const [brandName, setBrandName] = useState("");
  const [brandLogoText, setBrandLogoText] = useState("");
  const [brandColor, setBrandColor] = useState(ACCENT_SWATCHES[0]);
  const [brandActive, setBrandActive] = useState(true);
  const [savingBrand, setSavingBrand] = useState(false);

  // Drag-and-drop state
  const [draggedBrandId, setDraggedBrandId] = useState<number | null>(null);
  const [dragOverBrandId, setDragOverBrandId] = useState<number | null>(null);
  const [draggedSpuId, setDraggedSpuId] = useState<number | null>(null);
  const [dragOverSpuId, setDragOverSpuId] = useState<number | null>(null);

  // Products state
  const [spus, setSpus] = useState<BrandSpuItem[]>([]);
  const [loadingSpus, setLoadingSpus] = useState(false);

  // Single Product modal
  const [spuModalOpen, setSpuModalOpen] = useState(false);
  const [editingSpu, setEditingSpu] = useState<BrandSpuItem | null>(null);
  const [spuName, setSpuName] = useState("");
  const [spuCode, setSpuCode] = useState("");
  const [spuDesc, setSpuDesc] = useState("");
  const [spuActive, setSpuActive] = useState(true);
  const [savingSpu, setSavingSpu] = useState(false);

  // Batch SPU import modal
  const [batchModalOpen, setBatchModalOpen] = useState(false);
  const [batchText, setBatchText] = useState("");
  const [importingBatch, setImportingBatch] = useState(false);

  const loadBrands = useCallback(async () => {
    setLoadingBrands(true);
    try {
      const res = await api.get<BrandItem[] | { items: BrandItem[]; total: number }>(
        "/api/v1/brands"
      );
      const list = unwrapList(res).items;
      setBrands(list);
      setSelectedBrandId((prev) => {
        if (list.length === 0) return null;
        if (prev !== null && list.some((b) => b.id === prev)) return prev;
        return list[0].id;
      });
    } catch (err) {
      showToast(err instanceof Error ? err.message : "加载品牌列表失败", "error");
    } finally {
      setLoadingBrands(false);
    }
  }, [showToast]);

  const loadSpus = useCallback(
    async (brandId: number) => {
      setLoadingSpus(true);
      try {
        const res = await api.get<BrandSpuItem[] | { items: BrandSpuItem[]; total: number }>(
          `/api/v1/brands/${brandId}/spus`,
          { include_inactive: true }
        );
        setSpus(unwrapList(res).items);
      } catch (err) {
        showToast(err instanceof Error ? err.message : "加载商品列表失败", "error");
        setSpus([]);
      } finally {
        setLoadingSpus(false);
      }
    },
    [showToast]
  );

  useEffect(() => {
    void loadBrands();
  }, [loadBrands]);

  useEffect(() => {
    if (selectedBrandId !== null) {
      void loadSpus(selectedBrandId);
    } else {
      setSpus([]);
    }
  }, [selectedBrandId, loadSpus]);

  const selectedBrand = brands.find((b) => b.id === selectedBrandId) || null;

  // Brand CRUD handlers
  const openCreateBrand = () => {
    setEditingBrand(null);
    setBrandCode("");
    setBrandName("");
    setBrandLogoText("");
    setBrandColor(ACCENT_SWATCHES[brands.length % ACCENT_SWATCHES.length]);
    setBrandActive(true);
    setBrandModalOpen(true);
  };

  const openEditBrand = (b: BrandItem) => {
    setEditingBrand(b);
    setBrandCode(b.code);
    setBrandName(b.name);
    setBrandLogoText(b.logo_text || "");
    setBrandColor(b.accent_color || ACCENT_SWATCHES[0]);
    setBrandActive(b.is_active);
    setBrandModalOpen(true);
  };

  const handleSaveBrand = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!brandName.trim()) {
      showToast("请输入品牌名称", "warning");
      return;
    }

    setSavingBrand(true);
    try {
      if (editingBrand) {
        await api.patch<BrandItem>(`/api/v1/brands/${editingBrand.id}`, {
          name: brandName.trim(),
          code: brandCode.trim(),
          logo_text: brandLogoText.trim() || null,
          accent_color: brandColor.trim() || null,
          is_active: brandActive,
        });
        showToast("品牌信息已更新", "success");
      } else {
        const created = await api.post<BrandItem>("/api/v1/brands", {
          name: brandName.trim(),
          ...(brandCode.trim() ? { code: brandCode.trim() } : {}),
          logo_text: brandLogoText.trim() || brandName.trim().slice(0, 1),
          accent_color: brandColor.trim() || ACCENT_SWATCHES[0],
          is_active: brandActive,
        });
        showToast("品牌已创建", "success");
        if (created?.id) {
          setSelectedBrandId(created.id);
        }
      }
      setBrandModalOpen(false);
      await loadBrands();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存品牌失败", "error");
    } finally {
      setSavingBrand(false);
    }
  };

  const handleToggleBrandActive = async (e: React.MouseEvent, b: BrandItem) => {
    e.stopPropagation();
    try {
      await api.patch(`/api/v1/brands/${b.id}`, { is_active: !b.is_active });
      showToast(`已${b.is_active ? "停用" : "启用"}品牌「${b.name}」`, "success");
      await loadBrands();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "切换状态失败", "error");
    }
  };

  const handleDeleteBrand = async (e: React.MouseEvent, b: BrandItem) => {
    e.stopPropagation();
    const ok = await confirm({
      title: "删除品牌确认",
      message: `确定删除品牌「${b.name}」吗？若该品牌下已有业务数据将无法直接删除。`,
      confirmText: "确认删除",
      tone: "danger",
    });
    if (!ok) {
      return;
    }
    try {
      await api.delete(`/api/v1/brands/${b.id}`);
      showToast("品牌已删除", "success");
      if (selectedBrandId === b.id) {
        setSelectedBrandId(null);
      }
      await loadBrands();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        showToast(
          err.message || "该品牌已关联素材、评论或直播间数据，无法删除，请改为停用",
          "warning"
        );
      } else {
        showToast(err instanceof Error ? err.message : "删除品牌失败", "error");
      }
    }
  };

  const handleBrandDrop = async (e: React.DragEvent, targetId: number) => {
    e.preventDefault();
    const raw = e.dataTransfer.getData("text/plain");
    const sourceId = draggedBrandId ?? (raw ? Number(raw) : null);
    setDraggedBrandId(null);
    setDragOverBrandId(null);
    if (!sourceId || Number.isNaN(sourceId) || sourceId === targetId) return;

    const sourceIndex = brands.findIndex((b) => b.id === sourceId);
    const targetIndex = brands.findIndex((b) => b.id === targetId);
    if (sourceIndex === -1 || targetIndex === -1) return;

    const previous = brands;
    const next = [...brands];
    const [moved] = next.splice(sourceIndex, 1);
    next.splice(targetIndex, 0, moved);
    setBrands(next);

    try {
      const updated = await api.put<BrandItem[]>("/api/v1/brands/reorder", {
        brand_ids: next.map((b) => b.id),
      });
      if (Array.isArray(updated)) {
        setBrands(updated);
      }
    } catch (err) {
      setBrands(previous);
      showToast(err instanceof Error ? err.message : "品牌排序保存失败", "error");
    }
  };

  // Product CRUD handlers
  const openCreateSpu = () => {
    setEditingSpu(null);
    setSpuName("");
    setSpuCode("");
    setSpuDesc("");
    setSpuActive(true);
    setSpuModalOpen(true);
  };

  const openEditSpu = (s: BrandSpuItem) => {
    setEditingSpu(s);
    setSpuName(s.name);
    setSpuCode(s.code || "");
    setSpuDesc(s.description || "");
    setSpuActive(s.is_active);
    setSpuModalOpen(true);
  };

  const handleSaveSpu = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedBrand) return;
    if (!spuName.trim()) {
      showToast("请输入商品名称", "warning");
      return;
    }

    setSavingSpu(true);
    try {
      if (editingSpu) {
        await api.patch<BrandSpuItem>(`/api/v1/brands/spus/${editingSpu.id}`, {
          name: spuName.trim(),
          code: spuCode.trim() || null,
          description: spuDesc.trim() || null,
          is_active: spuActive,
        });
        showToast("商品已更新", "success");
      } else {
        await api.post<BrandSpuItem>(`/api/v1/brands/${selectedBrand.id}/spus`, {
          name: spuName.trim(),
          code: spuCode.trim() || null,
          description: spuDesc.trim() || null,
          is_active: spuActive,
        });
        showToast("商品已添加", "success");
      }
      setSpuModalOpen(false);
      await loadSpus(selectedBrand.id);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存商品失败", "error");
    } finally {
      setSavingSpu(false);
    }
  };

  const handleSpuDrop = async (e: React.DragEvent, targetId: number) => {
    e.preventDefault();
    if (!selectedBrand) return;
    const raw = e.dataTransfer.getData("text/plain");
    const sourceId = draggedSpuId ?? (raw ? Number(raw) : null);
    setDraggedSpuId(null);
    setDragOverSpuId(null);
    if (!sourceId || Number.isNaN(sourceId) || sourceId === targetId) return;

    const sourceIndex = spus.findIndex((s) => s.id === sourceId);
    const targetIndex = spus.findIndex((s) => s.id === targetId);
    if (sourceIndex === -1 || targetIndex === -1) return;

    const previous = spus;
    const next = [...spus];
    const [moved] = next.splice(sourceIndex, 1);
    next.splice(targetIndex, 0, moved);
    setSpus(next);

    try {
      const updated = await api.put<BrandSpuItem[]>(
        `/api/v1/brands/${selectedBrand.id}/spus/reorder`,
        {
          spu_ids: next.map((s) => s.id),
        }
      );
      if (Array.isArray(updated)) {
        setSpus(updated);
      }
    } catch (err) {
      setSpus(previous);
      showToast(err instanceof Error ? err.message : "商品排序保存失败", "error");
    }
  };

  const handleToggleSpuActive = async (s: BrandSpuItem) => {
    if (!selectedBrand) return;
    try {
      await api.patch(`/api/v1/brands/spus/${s.id}`, { is_active: !s.is_active });
      showToast(`已${s.is_active ? "停用" : "启用"}「${s.name}」`, "success");
      await loadSpus(selectedBrand.id);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "切换商品状态失败", "error");
    }
  };

  const handleDeleteSpu = async (s: BrandSpuItem) => {
    if (!selectedBrand) return;
    const ok = await confirm({
      title: "删除商品确认",
      message: `确定删除商品「${s.name}」吗？关联的素材与评论分组将自动解除该商品分类（设为品牌通用）。`,
      confirmText: "确认删除",
      tone: "danger",
    });
    if (!ok) {
      return;
    }
    try {
      await api.delete(`/api/v1/brands/spus/${s.id}`);
      showToast("商品已删除", "success");
      await loadSpus(selectedBrand.id);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "删除商品失败", "error");
    }
  };

  const handleBatchImportSpu = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedBrand) return;
    const raw = batchText.trim();
    if (!raw) {
      showToast("请至少输入一行商品信息", "warning");
      return;
    }
    setImportingBatch(true);
    try {
      const res = await api.post<BrandSpuBatchImportResponse>(
        `/api/v1/brands/${selectedBrand.id}/spus/batch`,
        { text: raw }
      );
      const createdCount = res.created?.length || 0;
      const skippedCount = res.skipped?.length || 0;
      if (skippedCount > 0) {
        showToast(
          `成功导入 ${createdCount} 个商品，跳过重复/空行 ${skippedCount} 条`,
          createdCount > 0 ? "success" : "warning"
        );
      } else {
        showToast(`成功批量导入 ${createdCount} 个商品`, "success");
      }
      setBatchModalOpen(false);
      setBatchText("");
      await loadSpus(selectedBrand.id);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "批量导入失败", "error");
    } finally {
      setImportingBatch(false);
    }
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div
        data-tour="brands-header"
        className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4"
      >
        <div>
          <h1 className="text-2xl font-extrabold text-[var(--text-main)]">
            品牌与商品管理
          </h1>
        </div>
        <div className="flex items-center gap-2.5">
          <button
            type="button"
            onClick={() => void loadBrands()}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
          >
            <RefreshCw className={`w-4 h-4 ${loadingBrands ? "animate-spin" : ""}`} />
            刷新
          </button>
          <PermissionGate perm={PERMS.BRAND_CREATE}>
            <button
              type="button"
              onClick={openCreateBrand}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-sm font-semibold cursor-pointer"
            >
              <Plus className="w-4 h-4" />
              新增品牌
            </button>
          </PermissionGate>
        </div>
      </div>

      {/* Main Split Layout */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        {/* Left Panel: Brands */}
        <div data-tour="brands-left" className="lg:col-span-4 space-y-3">
          <GlassCard className="p-4 space-y-3">
            <div className="flex items-center justify-between">
              <div className="text-xs font-semibold text-[var(--text-muted)] uppercase tracking-wider flex items-center gap-1.5">
                <Tags className="w-3.5 h-3.5 text-[var(--accent-1)]" />
                品牌列表 ({brands.length})
              </div>
            </div>

            {loadingBrands && brands.length === 0 ? (
              <div className="text-xs text-[var(--text-muted)] py-8 text-center">
                加载品牌中...
              </div>
            ) : brands.length === 0 ? (
              <div className="text-xs text-[var(--text-muted)] py-8 text-center border border-dashed border-[var(--border-subtle)] rounded-xl">
                暂无品牌，请点击右上角「新增品牌」
              </div>
            ) : (
              <div className="space-y-2">
                {brands.map((b) => {
                  const active = b.id === selectedBrandId;
                  const isDragOver = dragOverBrandId === b.id;
                  const isDragging = draggedBrandId === b.id;
                  const monogram = (b.logo_text || b.name.slice(0, 1) || "品").slice(0, 2);
                  const badgeColor = b.accent_color || "var(--accent-1)";
                  return (
                    <div
                      key={b.id}
                      draggable={canUpdateBrand}
                      onDragStart={(e) => {
                        setDraggedBrandId(b.id);
                        e.dataTransfer.setData("text/plain", String(b.id));
                        e.dataTransfer.effectAllowed = "move";
                      }}
                      onDragEnter={(e) => {
                        e.preventDefault();
                        if (draggedBrandId !== b.id) setDragOverBrandId(b.id);
                      }}
                      onDragOver={(e) => {
                        e.preventDefault();
                        e.dataTransfer.dropEffect = "move";
                      }}
                      onDragLeave={() => {
                        setDragOverBrandId((prev) => (prev === b.id ? null : prev));
                      }}
                      onDrop={(e) => void handleBrandDrop(e, b.id)}
                      onDragEnd={() => {
                        setDraggedBrandId(null);
                        setDragOverBrandId(null);
                      }}
                      onClick={() => setSelectedBrandId(b.id)}
                      className={`flex items-center justify-between gap-2 px-3.5 py-3 rounded-xl border cursor-pointer transition-all ${
                        isDragging ? "opacity-50" : ""
                      } ${
                        isDragOver
                          ? "border-[var(--accent-3)] ring-2 ring-[var(--accent-3)]/40"
                          : active
                          ? "bg-[var(--surface-hover)] border-[var(--accent-1)] shadow-[0_0_16px_var(--glow-1)]"
                          : "bg-[var(--surface)] border-[var(--border-subtle)] hover:bg-[var(--surface-hover)]"
                      }`}
                    >
                      <div className="flex items-center gap-2.5 min-w-0">
                        <GripVertical
                          className="w-4 h-4 text-[var(--text-muted)] shrink-0 cursor-grab active:cursor-grabbing"
                          aria-label="拖拽排序"
                        />
                        <span
                          className="w-8 h-8 rounded-full flex items-center justify-center text-xs font-bold text-white shrink-0 shadow-sm"
                          style={{ backgroundColor: badgeColor }}
                        >
                          {monogram}
                        </span>
                        <div className="min-w-0">
                          <div className="flex items-center gap-1.5 flex-wrap">
                            <span className="text-sm font-semibold text-[var(--text-main)] truncate">
                              {b.name}
                            </span>
                            {!b.is_active && (
                              <StatusBadge variant="slate">已停用</StatusBadge>
                            )}
                          </div>
                          <div className="text-[11px] text-[var(--text-muted)] font-mono truncate">
                            {b.code}
                          </div>
                        </div>
                      </div>

                      <div className="flex items-center gap-1 shrink-0">
                        <PermissionGate perm={PERMS.BRAND_UPDATE}>
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              openEditBrand(b);
                            }}
                            className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-main)] hover:bg-[var(--surface-hover)] cursor-pointer"
                            title="编辑品牌"
                          >
                            <Edit3 className="w-3.5 h-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={(e) => void handleToggleBrandActive(e, b)}
                            className={`p-1.5 rounded-lg cursor-pointer ${
                              b.is_active
                                ? "text-[var(--tone-emerald-text)] hover:bg-[var(--badge-emerald-bg)]"
                                : "text-[var(--text-muted)] hover:bg-[var(--surface-hover)]"
                            }`}
                            title={b.is_active ? "停用品牌" : "启用品牌"}
                          >
                            <Power className="w-3.5 h-3.5" />
                          </button>
                        </PermissionGate>
                        <PermissionGate perm={PERMS.BRAND_DELETE}>
                          <button
                            type="button"
                            onClick={(e) => void handleDeleteBrand(e, b)}
                            className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--tone-rose-text)] hover:bg-[var(--badge-rose-bg)] cursor-pointer"
                            title="删除品牌"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </PermissionGate>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </GlassCard>
        </div>

        {/* Right Panel: Products for selected brand */}
        <div data-tour="brands-right" className="lg:col-span-8 space-y-4">
          {!selectedBrand ? (
            <GlassCard className="p-12 text-center text-sm text-[var(--text-muted)]">
              请在左侧选择一个品牌以维护其商品列表
            </GlassCard>
          ) : (
            <GlassCard className="overflow-hidden">
              <div className="px-5 py-4 border-b border-[var(--border-subtle)] flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
                <div className="flex items-center gap-3">
                  <span
                    className="w-9 h-9 rounded-full flex items-center justify-center text-sm font-bold text-white shrink-0"
                    style={{
                      backgroundColor: selectedBrand.accent_color || "var(--accent-1)",
                    }}
                  >
                    {(selectedBrand.logo_text || selectedBrand.name.slice(0, 1)).slice(0, 2)}
                  </span>
                  <div>
                    <div className="flex items-center gap-2">
                      <h2 className="text-base font-bold text-[var(--text-main)]">
                        {selectedBrand.name} · 商品目录
                      </h2>
                      <StatusBadge variant={selectedBrand.is_active ? "emerald" : "slate"}>
                        {selectedBrand.is_active ? "启用中" : "已停用"}
                      </StatusBadge>
                    </div>
                    <p className="text-xs text-[var(--text-muted)] mt-0.5">
                      共 {spus.length} 个商品
                    </p>
                  </div>
                </div>

                <div className="flex items-center gap-2 flex-wrap">
                  <PermissionGate perm={PERMS.BRAND_CREATE}>
                    <button
                      type="button"
                      onClick={() => setBatchModalOpen(true)}
                      className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-secondary text-xs font-semibold cursor-pointer"
                    >
                      <Upload className="w-3.5 h-3.5" />
                      批量导入商品
                    </button>
                    <button
                      type="button"
                      onClick={openCreateSpu}
                      className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-primary text-xs font-semibold cursor-pointer"
                    >
                      <Plus className="w-3.5 h-3.5" />
                      新增商品
                    </button>
                  </PermissionGate>
                </div>
              </div>

              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse">
                  <thead>
                    <tr className="theme-table-head text-xs">
                      <th className="py-3 px-4 font-semibold">商品名称</th>
                      <th className="py-3 px-4 font-semibold">商品编码</th>
                      <th className="py-3 px-4 font-semibold">备注说明</th>
                      <th className="py-3 px-4 font-semibold">状态</th>
                      <th className="py-3 px-4 font-semibold text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--border-subtle)] text-sm">
                    {loadingSpus ? (
                      <tr>
                        <td
                          colSpan={5}
                          className="py-10 text-center text-xs text-[var(--text-muted)]"
                        >
                          加载商品列表中...
                        </td>
                      </tr>
                    ) : spus.length === 0 ? (
                      <tr>
                        <td
                          colSpan={5}
                          className="py-12 text-center text-xs text-[var(--text-muted)]"
                        >
                          <div className="flex flex-col items-center gap-2">
                            <Package className="w-7 h-7 text-[var(--text-muted)] opacity-60" />
                            <span>
                              当前品牌暂未录入商品，可点击右上角「新增商品」或「批量导入商品」
                            </span>
                          </div>
                        </td>
                      </tr>
                    ) : (
                      spus.map((s) => {
                        const isDragOver = dragOverSpuId === s.id;
                        const isDragging = draggedSpuId === s.id;
                        return (
                          <tr
                            key={s.id}
                            draggable={canUpdateBrand}
                            onDragStart={(e) => {
                              setDraggedSpuId(s.id);
                              e.dataTransfer.setData("text/plain", String(s.id));
                              e.dataTransfer.effectAllowed = "move";
                            }}
                            onDragEnter={(e) => {
                              e.preventDefault();
                              if (draggedSpuId !== s.id) setDragOverSpuId(s.id);
                            }}
                            onDragOver={(e) => {
                              e.preventDefault();
                              e.dataTransfer.dropEffect = "move";
                            }}
                            onDragLeave={() => {
                              setDragOverSpuId((prev) => (prev === s.id ? null : prev));
                            }}
                            onDrop={(e) => void handleSpuDrop(e, s.id)}
                            onDragEnd={() => {
                              setDraggedSpuId(null);
                              setDragOverSpuId(null);
                            }}
                            className={`hover:bg-[var(--surface-hover)] transition-colors ${
                              isDragging ? "opacity-50" : ""
                            } ${isDragOver ? "bg-[var(--surface-hover)] ring-1 ring-[var(--accent-3)]" : ""}`}
                          >
                            <td className="py-3 px-4 font-semibold text-[var(--text-main)]">
                              <div className="flex items-center gap-2">
                                <GripVertical
                                  className="w-4 h-4 text-[var(--text-muted)] shrink-0 cursor-grab active:cursor-grabbing"
                                  aria-label="拖拽排序"
                                />
                                <span>{s.name}</span>
                              </div>
                            </td>
                            <td className="py-3 px-4 font-mono text-xs text-[var(--text-muted)]">
                              {s.code || "—"}
                            </td>
                            <td className="py-3 px-4 text-xs text-[var(--text-secondary)] max-w-[220px]">
                              <TruncatedText text={s.description} className="block" />
                            </td>
                            <td className="py-3 px-4 whitespace-nowrap">
                              <StatusBadge variant={s.is_active ? "emerald" : "slate"}>
                                {s.is_active ? "启用" : "停用"}
                              </StatusBadge>
                            </td>
                            <td className="py-3 px-4 text-right whitespace-nowrap">
                              <div className="inline-flex items-center gap-1">
                                <PermissionGate perm={PERMS.BRAND_UPDATE}>
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      openEditSpu(s);
                                    }}
                                    className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-main)] hover:bg-[var(--surface-hover)] cursor-pointer"
                                    title="编辑商品"
                                  >
                                    <Edit3 className="w-3.5 h-3.5" />
                                  </button>
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      void handleToggleSpuActive(s);
                                    }}
                                    className={`p-1.5 rounded-lg cursor-pointer ${
                                      s.is_active
                                        ? "text-[var(--tone-emerald-text)] hover:bg-[var(--badge-emerald-bg)]"
                                        : "text-[var(--text-muted)] hover:bg-[var(--surface-hover)]"
                                    }`}
                                    title={s.is_active ? "停用" : "启用"}
                                  >
                                    <Power className="w-3.5 h-3.5" />
                                  </button>
                                </PermissionGate>
                                <PermissionGate perm={PERMS.BRAND_DELETE}>
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      void handleDeleteSpu(s);
                                    }}
                                    className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--tone-rose-text)] hover:bg-[var(--badge-rose-bg)] cursor-pointer"
                                    title="删除商品"
                                  >
                                    <Trash2 className="w-3.5 h-3.5" />
                                  </button>
                                </PermissionGate>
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
          )}
        </div>
      </div>

      {/* Create / Edit Brand Modal */}
      <Modal
        open={brandModalOpen}
        onClose={() => setBrandModalOpen(false)}
        title={editingBrand ? `编辑品牌 · ${editingBrand.name}` : "新增品牌"}
      >
        <form onSubmit={handleSaveBrand} className="space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                品牌名称 *
              </label>
              <input
                type="text"
                value={brandName}
                onChange={(e) => setBrandName(e.target.value)}
                placeholder="输入品牌展示名称"
                className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
              />
            </div>
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                品牌英文名
              </label>
              <input
                type="text"
                value={brandCode}
                onChange={(e) => setBrandCode(e.target.value)}
                placeholder="留空默认取品牌名称大写拼音"
                className="w-full px-3.5 py-2 rounded-xl theme-input text-sm font-mono"
              />
            </div>
          </div>

          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              圆形徽标文字 (1~2字)
            </label>
            <input
              type="text"
              maxLength={16}
              value={brandLogoText}
              onChange={(e) => setBrandLogoText(e.target.value)}
              placeholder="留空默认取品牌首字"
              className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
            />
          </div>

          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1.5">
              品牌徽标色
            </label>
            <div className="flex items-center gap-2 flex-wrap">
              {ACCENT_SWATCHES.map((color) => {
                const selected = brandColor.toLowerCase() === color.toLowerCase();
                return (
                  <button
                    key={color}
                    type="button"
                    onClick={() => setBrandColor(color)}
                    className={`w-7 h-7 rounded-full flex items-center justify-center border-2 transition-transform cursor-pointer ${
                      selected
                        ? "border-[var(--text-main)] scale-110"
                        : "border-transparent opacity-80 hover:opacity-100"
                    }`}
                    style={{ backgroundColor: color }}
                    title={color}
                  >
                    {selected && <Check className="w-3.5 h-3.5 text-white" />}
                  </button>
                );
              })}
              <input
                type="text"
                value={brandColor}
                onChange={(e) => setBrandColor(e.target.value)}
                placeholder="#f43f5e"
                className="w-24 px-2.5 py-1 rounded-lg theme-input text-xs font-mono"
              />
            </div>
          </div>

          <label className="flex items-center gap-2 text-sm text-[var(--text-main)] cursor-pointer">
            <input
              type="checkbox"
              checked={brandActive}
              onChange={(e) => setBrandActive(e.target.checked)}
              className="accent-[var(--accent-1)]"
            />
            启用该品牌（停用后不再展示于级联筛选栏）
          </label>

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={() => setBrandModalOpen(false)}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={savingBrand}
              className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-60 cursor-pointer"
            >
              {savingBrand ? "保存中..." : "保存品牌"}
            </button>
          </div>
        </form>
      </Modal>

      {/* Single Product Create / Edit Modal */}
      <Modal
        open={spuModalOpen}
        onClose={() => setSpuModalOpen(false)}
        title={
          editingSpu
            ? `编辑商品 · ${editingSpu.name}`
            : `新增商品 · ${selectedBrand?.name || ""}`
        }
      >
        <form onSubmit={handleSaveSpu} className="space-y-4">
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              商品名称 *
            </label>
            <input
              type="text"
              value={spuName}
              onChange={(e) => setSpuName(e.target.value)}
              placeholder="输入商品或产品线名称"
              className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
            />
          </div>
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              商品编码（可选）
            </label>
            <input
              type="text"
              value={spuCode}
              onChange={(e) => setSpuCode(e.target.value)}
              placeholder="如 PROD-001"
              className="w-full px-3.5 py-2 rounded-xl theme-input text-sm font-mono"
            />
          </div>
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              商品说明（可选，悬浮于筛选胶囊提示）
            </label>
            <input
              type="text"
              value={spuDesc}
              onChange={(e) => setSpuDesc(e.target.value)}
              placeholder="简要备注卖点或规格"
              className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
            />
          </div>
          <label className="flex items-center gap-2 text-sm text-[var(--text-main)] cursor-pointer">
            <input
              type="checkbox"
              checked={spuActive}
              onChange={(e) => setSpuActive(e.target.checked)}
              className="accent-[var(--accent-1)]"
            />
            启用该商品
          </label>
          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={() => setSpuModalOpen(false)}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={savingSpu}
              className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-60 cursor-pointer"
            >
              {savingSpu ? "保存中..." : "保存商品"}
            </button>
          </div>
        </form>
      </Modal>

      {/* Batch Import Products Modal */}
      <Modal
        open={batchModalOpen}
        onClose={() => setBatchModalOpen(false)}
        title={`批量导入商品 · ${selectedBrand?.name || ""}`}
        subtitle="每行一条，支持「商品名称」或「商品名称|商品编码|商品说明」格式，重名条目将自动幂等跳过"
      >
        <form onSubmit={handleBatchImportSpu} className="space-y-4">
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1.5 flex items-center gap-1.5">
              <Layers className="w-3.5 h-3.5 text-[var(--accent-1)]" />
              多行商品列表
            </label>
            <textarea
              rows={7}
              value={batchText}
              onChange={(e) => setBatchText(e.target.value)}
              placeholder={
                "经典款主力品\n升级款|PROD-002|适合视频种草与强转化\n礼盒装|PROD-003|节日大促组合装"
              }
              className="w-full px-3.5 py-2.5 rounded-xl theme-input text-sm font-mono"
            />
          </div>
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setBatchModalOpen(false)}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={importingBatch}
              className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-60 cursor-pointer"
            >
              {importingBatch ? "导入中..." : "确认批量导入"}
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
