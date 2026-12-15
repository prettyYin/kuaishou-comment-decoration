import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  CheckSquare,
  Edit3,
  ImagePlus,
  MessageSquareText,
  Plus,
  Search,
  Trash2,
  Upload,
  X,
  XCircle,
} from "lucide-react";
import { AuthImage } from "@/components/AuthImage";
import { BrandSpuFilterBar } from "@/components/BrandSpuFilterBar";
import { useConfirm } from "@/components/ConfirmDialog";
import { GlassCard } from "@/components/GlassCard";
import { Modal } from "@/components/Modal";
import { PermissionGate } from "@/components/PermissionGate";
import { StatusBadge } from "@/components/StatusBadge";
import { useToast } from "@/components/Toast";
import { TruncatedText } from "@/components/TruncatedText";
import { api, unwrapList } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import type {
  BrandTreeItem,
  CommentGroup,
  CommentItem,
  CommentItemBatchImportResponse,
  PackageType,
} from "@/types/api";

export function CommentLibraryPage() {
  const { showToast } = useToast();
  const confirm = useConfirm();
  const { user } = useAuth();
  const isSuperAdmin = Boolean(user?.roles?.includes("super_admin"));

  const [brandTree, setBrandTree] = useState<BrandTreeItem[]>([]);
  const [filterBrandId, setFilterBrandId] = useState<number | null>(null);
  const [filterSpuId, setFilterSpuId] = useState<number | null>(null);

  const [groups, setGroups] = useState<CommentGroup[]>([]);
  const [filterPackageType, setFilterPackageType] = useState<"" | PackageType>("");
  const [selectedGroupId, setSelectedGroupId] = useState<number | null>(null);
  const [items, setItems] = useState<CommentItem[]>([]);
  const [itemsTotal, setItemsTotal] = useState(0);
  const [itemPage, setItemPage] = useState(1);
  const itemPageSize = 20;
  const [itemSearch, setItemSearch] = useState("");
  const [debouncedItemSearch, setDebouncedItemSearch] = useState("");
  const [itemStatusFilter, setItemStatusFilter] = useState<"" | "true" | "false">("");
  const [selectedItemIds, setSelectedItemIds] = useState<Set<number>>(new Set());
  const [loadingGroups, setLoadingGroups] = useState(true);
  const [loadingItems, setLoadingItems] = useState(false);

  // Create / Edit group modal
  const [groupModalOpen, setGroupModalOpen] = useState(false);
  const [editingGroup, setEditingGroup] = useState<CommentGroup | null>(null);
  const [groupName, setGroupName] = useState("");
  const [groupType, setGroupType] = useState<PackageType>("crude");
  const [groupDesc, setGroupDesc] = useState("");
  const [groupBrandId, setGroupBrandId] = useState<string>("");
  const [groupSpuId, setGroupSpuId] = useState<string>("");
  const [savingGroup, setSavingGroup] = useState(false);

  // Crude batch import
  const [batchText, setBatchText] = useState("");
  const [importing, setImporting] = useState(false);

  // Refined upload
  const [refinedText, setRefinedText] = useState("");
  const [refinedReplyContent, setRefinedReplyContent] = useState("");
  const [refinedFile, setRefinedFile] = useState<File | null>(null);
  const [refinedPreviewUrl, setRefinedPreviewUrl] = useState<string | null>(null);
  const refinedFileInputRef = useRef<HTMLInputElement | null>(null);
  const [uploadingRefined, setUploadingRefined] = useState(false);

  // Edit single comment item modal
  const [editingItem, setEditingItem] = useState<CommentItem | null>(null);
  const [editItemText, setEditItemText] = useState("");
  const [editItemReplyContent, setEditItemReplyContent] = useState("");
  const [editItemActive, setEditItemActive] = useState(true);
  const [editItemFile, setEditItemFile] = useState<File | null>(null);
  const [editItemPreviewUrl, setEditItemPreviewUrl] = useState<string | null>(null);
  const [editItemRemoveImage, setEditItemRemoveImage] = useState(false);
  const editFileInputRef = useRef<HTMLInputElement | null>(null);
  const [savingItem, setSavingItem] = useState(false);

  // Lightbox image preview
  const [lightboxFilename, setLightboxFilename] = useState<string | null>(null);

  const handleBrandSpuChange = useCallback((bId: number | null, sId: number | null) => {
    setFilterBrandId(bId);
    setFilterSpuId(sId);
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedItemSearch(itemSearch.trim());
      setItemPage(1);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [itemSearch]);

  useEffect(() => {
    if (!refinedFile) {
      setRefinedPreviewUrl(null);
      return;
    }
    const url = URL.createObjectURL(refinedFile);
    setRefinedPreviewUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [refinedFile]);

  useEffect(() => {
    if (!editItemFile) {
      setEditItemPreviewUrl(null);
      return;
    }
    const url = URL.createObjectURL(editItemFile);
    setEditItemPreviewUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [editItemFile]);

  const loadGroups = useCallback(async () => {
    setLoadingGroups(true);
    try {
      const res = await api.get<CommentGroup[] | { items: CommentGroup[]; total: number }>(
        "/api/v1/comments/groups",
        {
          brand_id: filterBrandId ?? undefined,
          spu_id: filterSpuId ?? undefined,
          package_type: filterPackageType || undefined,
        }
      );
      const list = unwrapList(res).items;
      setGroups(list);
      setSelectedGroupId((prev) => {
        if (list.length === 0) return null;
        if (prev !== null && list.some((g) => g.id === prev)) return prev;
        return list[0].id;
      });
    } catch (err) {
      showToast(err instanceof Error ? err.message : "加载分组失败", "error");
    } finally {
      setLoadingGroups(false);
    }
  }, [filterBrandId, filterSpuId, filterPackageType, showToast]);

  const loadItems = useCallback(
    async (groupId: number) => {
      setLoadingItems(true);
      try {
        const res = await api.get<CommentItem[] | { items: CommentItem[]; total: number }>(
          "/api/v1/comments/items",
          {
            group_id: groupId,
            search: debouncedItemSearch || undefined,
            is_active: itemStatusFilter === "" ? undefined : itemStatusFilter === "true",
            page: itemPage,
            page_size: itemPageSize,
          }
        );
        const { items: list, total } = unwrapList(res);
        setItems(list);
        setItemsTotal(total);
        setSelectedItemIds(new Set());
      } catch (err) {
        showToast(err instanceof Error ? err.message : "加载评论失败", "error");
      } finally {
        setLoadingItems(false);
      }
    },
    [debouncedItemSearch, itemStatusFilter, itemPage, showToast]
  );

  useEffect(() => {
    void loadGroups();
  }, [loadGroups]);

  useEffect(() => {
    setItemPage(1);
    setSelectedItemIds(new Set());
  }, [selectedGroupId]);

  useEffect(() => {
    if (selectedGroupId) {
      void loadItems(selectedGroupId);
    } else {
      setItems([]);
      setItemsTotal(0);
    }
  }, [selectedGroupId, loadItems]);

  const selectedGroup = groups.find((g) => g.id === selectedGroupId) || null;

  const modalBrandObj = useMemo(
    () => brandTree.find((b) => String(b.id) === groupBrandId) || null,
    [brandTree, groupBrandId]
  );

  const openCreateGroupModal = () => {
    setEditingGroup(null);
    setGroupName("");
    setGroupType("crude");
    setGroupDesc("");
    const defaultBrand =
      !isSuperAdmin && brandTree.length === 1
        ? String(brandTree[0].id)
        : filterBrandId !== null
        ? String(filterBrandId)
        : brandTree.length === 1
        ? String(brandTree[0].id)
        : brandTree[0]
        ? String(brandTree[0].id)
        : "";
    const defaultSpu =
      defaultBrand && filterBrandId !== null && String(filterBrandId) === defaultBrand && filterSpuId !== null
        ? String(filterSpuId)
        : "";
    setGroupBrandId(defaultBrand);
    setGroupSpuId(defaultSpu);
    setGroupModalOpen(true);
  };

  const openEditGroupModal = (e: React.MouseEvent, g: CommentGroup) => {
    e.stopPropagation();
    setEditingGroup(g);
    setGroupName(g.name);
    setGroupType(g.package_type);
    setGroupDesc(g.description || "");
    setGroupBrandId(
      g.brand_id != null
        ? String(g.brand_id)
        : brandTree.length === 1
        ? String(brandTree[0].id)
        : ""
    );
    setGroupSpuId(g.spu_id != null ? String(g.spu_id) : "");
    setGroupModalOpen(true);
  };

  const handleSaveGroup = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!groupName.trim()) {
      showToast("请输入分组名称", "warning");
      return;
    }
    if (!groupBrandId && brandTree.length > 1) {
      showToast("请选择所属品牌", "warning");
      return;
    }
    setSavingGroup(true);
    try {
      if (editingGroup) {
        const updated = await api.patch<CommentGroup>(
          `/api/v1/comments/groups/${editingGroup.id}`,
          {
            name: groupName.trim(),
            description: groupDesc.trim() || null,
            brand_id: groupBrandId ? Number(groupBrandId) : undefined,
            spu_id: groupSpuId ? Number(groupSpuId) : null,
          }
        );
        showToast("分组已更新", "success");
        setGroupModalOpen(false);
        await loadGroups();
        if (updated?.id) setSelectedGroupId(updated.id);
      } else {
        const created = await api.post<CommentGroup>("/api/v1/comments/groups", {
          name: groupName.trim(),
          package_type: groupType,
          description: groupDesc.trim() || undefined,
          brand_id: groupBrandId ? Number(groupBrandId) : undefined,
          spu_id: groupSpuId ? Number(groupSpuId) : undefined,
        });
        showToast("分组已创建", "success");
        setGroupModalOpen(false);
        setGroupName("");
        setGroupDesc("");
        await loadGroups();
        if (created?.id) setSelectedGroupId(created.id);
      }
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : editingGroup ? "更新分组失败" : "创建分组失败",
        "error"
      );
    } finally {
      setSavingGroup(false);
    }
  };

  const handleDeleteGroup = async (g: CommentGroup) => {
    const ok = await confirm({
      title: "删除评论分组确认",
      message: `确定删除分组「${g.name}」及其全部评论吗？`,
      confirmText: "确认删除",
      tone: "danger",
    });
    if (!ok) return;
    try {
      await api.delete(`/api/v1/comments/groups/${g.id}`);
      showToast("已删除分组", "success");
      setSelectedGroupId(null);
      await loadGroups();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "删除失败", "error");
    }
  };

  const crudeLineCount = useMemo(
    () =>
      batchText
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean).length,
    [batchText]
  );

  const handleBatchImportCrude = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedGroup) return;
    const lines = batchText
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (lines.length === 0) {
      showToast("请输入至少一条评论", "warning");
      return;
    }
    setImporting(true);
    try {
      const res = await api.post<CommentItemBatchImportResponse>(
        "/api/v1/comments/items/batch-import",
        {
          group_id: selectedGroup.id,
          package_type: "crude",
          contents: lines,
        }
      );
      const dupText =
        res.skipped_duplicate_count > 0
          ? `，已跳过重复 ${res.skipped_duplicate_count} 条`
          : "";
      showToast(`成功导入 ${res.imported_count} 条文评评论${dupText}`, "success");
      setBatchText("");
      await Promise.all([loadItems(selectedGroup.id), loadGroups()]);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "导入失败", "error");
    } finally {
      setImporting(false);
    }
  };

  const handleUploadRefined = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedGroup) return;
    if (!refinedText.trim() && !refinedFile) {
      showToast("请填写评论文案或上传配图", "warning");
      return;
    }
    setUploadingRefined(true);
    try {
      const fd = new FormData();
      fd.append("group_id", String(selectedGroup.id));
      fd.append("package_type", "refined");
      fd.append("content", refinedText.trim());
      if (refinedReplyContent.trim()) {
        fd.append("reply_content", refinedReplyContent.trim());
      }
      if (refinedFile) {
        fd.append("image", refinedFile);
      }
      await api.upload("/api/v1/comments/items", fd);
      showToast("图评已添加", "success");
      setRefinedText("");
      setRefinedReplyContent("");
      setRefinedFile(null);
      if (refinedFileInputRef.current) {
        refinedFileInputRef.current.value = "";
      }
      await Promise.all([loadItems(selectedGroup.id), loadGroups()]);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "上传失败", "error");
    } finally {
      setUploadingRefined(false);
    }
  };

  const handleDeleteItem = async (id: number) => {
    try {
      await api.delete(`/api/v1/comments/items/${id}`);
      showToast("已删除评论", "success");
      if (selectedGroupId) {
        await Promise.all([loadItems(selectedGroupId), loadGroups()]);
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : "删除失败", "error");
    }
  };

  const handleToggleItemStatus = async (item: CommentItem) => {
    try {
      await api.patch(`/api/v1/comments/items/${item.id}`, {
        is_active: !item.is_active,
      });
      showToast(item.is_active ? "已停用该评论" : "已启用该评论", "success");
      if (selectedGroupId) await loadItems(selectedGroupId);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "切换状态失败", "error");
    }
  };

  const openEditItemModal = (item: CommentItem) => {
    setEditingItem(item);
    setEditItemText(item.content);
    setEditItemReplyContent(item.reply_content || "");
    setEditItemActive(item.is_active);
    setEditItemFile(null);
    setEditItemRemoveImage(false);
    if (editFileInputRef.current) {
      editFileInputRef.current.value = "";
    }
  };

  const handleSaveEditItem = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editingItem) return;
    if (!editItemText.trim() && !editItemFile && (editItemRemoveImage || !editingItem.image_path)) {
      showToast("请填写评论内容或保留配图", "warning");
      return;
    }
    setSavingItem(true);
    try {
      if (editingItem.package_type === "refined" && (editItemFile || editItemRemoveImage)) {
        const fd = new FormData();
        fd.append("content", editItemText.trim());
        fd.append("reply_content", editItemReplyContent.trim());
        fd.append("is_active", editItemActive ? "true" : "false");
        if (editItemRemoveImage) {
          fd.append("remove_image", "true");
        }
        if (editItemFile) {
          fd.append("image", editItemFile);
        }
        await api.uploadPatch(`/api/v1/comments/items/${editingItem.id}`, fd);
      } else {
        await api.patch(`/api/v1/comments/items/${editingItem.id}`, {
          content: editItemText.trim(),
          reply_content: editItemReplyContent.trim() || null,
          is_active: editItemActive,
        });
      }
      showToast("评论已更新", "success");
      setEditingItem(null);
      if (selectedGroupId) await Promise.all([loadItems(selectedGroupId), loadGroups()]);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "更新失败", "error");
    } finally {
      setSavingItem(false);
    }
  };

  const toggleSelectItem = (id: number) => {
    setSelectedItemIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const allItemsSelected =
    items.length > 0 && items.every((it) => selectedItemIds.has(it.id));

  const toggleSelectAllItems = () => {
    setSelectedItemIds((prev) => {
      const next = new Set(prev);
      if (allItemsSelected) {
        items.forEach((it) => next.delete(it.id));
      } else {
        items.forEach((it) => next.add(it.id));
      }
      return next;
    });
  };

  const handleBatchItemStatus = async (isActive: boolean) => {
    const ids = Array.from(selectedItemIds);
    if (ids.length === 0) return;
    try {
      await api.post("/api/v1/comments/items/batch-status", {
        item_ids: ids,
        is_active: isActive,
      });
      showToast(`已批量${isActive ? "启用" : "停用"} ${ids.length} 条评论`, "success");
      setSelectedItemIds(new Set());
      if (selectedGroupId) await loadItems(selectedGroupId);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "批量更新状态失败", "error");
    }
  };

  const handleBatchDeleteItems = async () => {
    const ids = Array.from(selectedItemIds);
    if (ids.length === 0) return;
    const ok = await confirm({
      title: "批量删除评论确认",
      message: `确定批量删除选中的 ${ids.length} 条评论吗？`,
      confirmText: "确认删除",
      tone: "danger",
    });
    if (!ok) return;
    try {
      await api.post("/api/v1/comments/items/batch-delete", { item_ids: ids });
      showToast(`已批量删除 ${ids.length} 条评论`, "success");
      setSelectedItemIds(new Set());
      if (selectedGroupId) {
        await Promise.all([loadItems(selectedGroupId), loadGroups()]);
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : "批量删除失败", "error");
    }
  };

  const totalItemPages = Math.max(1, Math.ceil(itemsTotal / itemPageSize));

  return (
    <div className="space-y-5">
      <div
        data-tour="comments-header"
        className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4"
      >
        <div>
          <h1 className="text-2xl font-extrabold text-[var(--text-main)]">
            包装内容管理库
          </h1>
        </div>
        <PermissionGate perm={PERMS.COMMENT_CREATE}>
          <button
            type="button"
            onClick={openCreateGroupModal}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-sm font-semibold cursor-pointer self-start sm:self-auto"
          >
            <Plus className="w-4 h-4" />
            新建内容分组
          </button>
        </PermissionGate>
      </div>

      {/* Brand & SPU Cascade Filter Bar */}
      <div data-tour="comments-brand-filter">
        <BrandSpuFilterBar
          brandId={filterBrandId}
          spuId={filterSpuId}
          onChange={handleBrandSpuChange}
          onTreeLoaded={setBrandTree}
        />
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        {/* Group List */}
        <div data-tour="comments-groups" className="lg:col-span-4 space-y-3">
          <GlassCard className="p-4 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="text-xs font-semibold text-[var(--text-muted)] uppercase tracking-wider">
                评论分组 ({groups.length})
              </div>
              <div className="inline-flex items-center gap-1 p-0.5 rounded-lg bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-[11px]">
                {(
                  [
                    { key: "", label: "全部" },
                    { key: "crude", label: "文评" },
                    { key: "refined", label: "图评" },
                  ] as const
                ).map((tab) => (
                  <button
                    key={tab.key || "all"}
                    type="button"
                    onClick={() => setFilterPackageType(tab.key)}
                    className={`px-2 py-0.5 rounded-md font-medium transition-colors cursor-pointer ${
                      filterPackageType === tab.key
                        ? "bg-[var(--accent-1)] text-[var(--text-on-accent)]"
                        : "text-[var(--text-muted)] hover:text-[var(--text-main)]"
                    }`}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>
            </div>
            {loadingGroups ? (
              <div className="text-xs text-[var(--text-muted)] py-6 text-center">
                加载分组中...
              </div>
            ) : groups.length === 0 ? (
              <div className="text-xs text-[var(--text-muted)] py-6 text-center border border-dashed border-[var(--border-subtle)] rounded-xl">
                当前筛选下暂无分组
              </div>
            ) : (
              groups.map((g) => {
                const active = g.id === selectedGroupId;
                return (
                  <div
                    key={g.id}
                    onClick={() => setSelectedGroupId(g.id)}
                    className={`flex items-start justify-between gap-2 px-3.5 py-3 rounded-xl border cursor-pointer transition-all ${
                      active
                        ? "bg-[var(--surface-hover)] border-[var(--accent-1)] shadow-[0_0_16px_var(--glow-1)]"
                        : "bg-[var(--surface)] border-[var(--border-subtle)] hover:bg-[var(--surface-hover)]"
                    }`}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5 flex-wrap">
                        <TruncatedText
                          text={g.name}
                          className="text-sm font-semibold text-[var(--text-main)]"
                        />
                        <StatusBadge
                          variant={g.package_type === "crude" ? "sky" : "crimson"}
                        >
                          {g.package_type === "crude" ? "文评" : "图评"}
                        </StatusBadge>
                        <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-[var(--text-muted)]">
                          {g.item_count ?? 0} 条
                        </span>
                      </div>
                      <div className="flex items-center gap-1.5 flex-wrap mt-1.5">
                        {g.brand_name && (
                          <span className="text-[10px] px-2 py-0.5 rounded-full border badge-violet font-medium">
                            {g.brand_name}
                          </span>
                        )}
                        <span
                          className={`text-[10px] px-2 py-0.5 rounded-full border ${
                            g.spu_name ? "badge-sky" : "badge-slate"
                          }`}
                        >
                          {g.spu_name || "品牌通用"}
                        </span>
                      </div>
                      {g.description && (
                        <TruncatedText
                          as="div"
                          text={g.description}
                          className="text-[11px] text-[var(--text-muted)] mt-1"
                        />
                      )}
                    </div>
                    <div className="flex items-center gap-0.5 shrink-0">
                      <PermissionGate perm={PERMS.COMMENT_UPDATE}>
                        <button
                          type="button"
                          onClick={(e) => openEditGroupModal(e, g)}
                          className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-main)] hover:bg-[var(--surface-hover)] cursor-pointer"
                          title="编辑分组"
                        >
                          <Edit3 className="w-3.5 h-3.5" />
                        </button>
                      </PermissionGate>
                      <PermissionGate perm={PERMS.COMMENT_DELETE}>
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            void handleDeleteGroup(g);
                          }}
                          className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--tone-rose-text)] hover:bg-[var(--badge-rose-bg)] cursor-pointer"
                          title="删除分组"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </PermissionGate>
                    </div>
                  </div>
                );
              })
            )}
          </GlassCard>
        </div>

        {/* Selected Group Editor & Items */}
        <div data-tour="comments-editor" className="lg:col-span-8 space-y-5">
          {!selectedGroup ? (
            <GlassCard className="p-12 text-center text-sm text-[var(--text-muted)]">
              {groups.length === 0
                ? "当前筛选条件暂无匹配分组，请调整上方品牌/商品筛选或新建内容分组"
                : "请在左侧选择或新建一个评论分组"}
            </GlassCard>
          ) : (
            <>
              <PermissionGate perm={PERMS.COMMENT_CREATE}>
                <GlassCard className="p-5">
                  {selectedGroup.package_type === "crude" ? (
                    <form onSubmit={handleBatchImportCrude} className="space-y-3">
                      <div className="flex items-center justify-between gap-2 flex-wrap">
                        <div className="flex items-center gap-2 text-sm font-bold text-[var(--text-main)]">
                          <MessageSquareText className="w-4 h-4 text-[var(--tone-sky-text)]" />
                          批量导入文评评论（每行一条，自动去序号与分组内去重）
                        </div>
                        <div className="flex items-center gap-2">
                          <span className="text-xs text-[var(--text-muted)]">
                            当前共 {crudeLineCount} 行
                          </span>
                        </div>
                      </div>
                      <textarea
                        rows={4}
                        value={batchText}
                        onChange={(e) => setBatchText(e.target.value)}
                        placeholder="多条评论换行输入"
                        className="w-full px-3.5 py-2.5 rounded-xl theme-input text-sm"
                      />
                      <div className="flex justify-end">
                        <button
                          type="submit"
                          disabled={importing}
                          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-xs font-semibold disabled:opacity-50 cursor-pointer"
                        >
                          <Upload className="w-3.5 h-3.5" />
                          {importing ? "导入中..." : "批量导入当前分组"}
                        </button>
                      </div>
                    </form>
                  ) : (
                    <form onSubmit={handleUploadRefined} className="space-y-3">
                      <div className="flex items-center justify-between gap-2 flex-wrap">
                        <div className="flex items-center gap-2 text-sm font-bold text-[var(--text-main)]">
                          <ImagePlus className="w-4 h-4 text-[var(--tone-amber-text)]" />
                          新增图评（支持上传配图，最大 5MB）
                        </div>
                      </div>
                      <textarea
                        rows={2}
                        value={refinedText}
                        onChange={(e) => setRefinedText(e.target.value)}
                        placeholder="输入图评评论话术..."
                        className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
                      />
                      <div>
                        <label className="block text-xs text-[var(--text-muted)] mb-1">
                          预设回复文案（可选，用于后续自动回复预留）
                        </label>
                        <textarea
                          rows={2}
                          value={refinedReplyContent}
                          onChange={(e) => setRefinedReplyContent(e.target.value)}
                          placeholder="输入预设回复文案（可选）..."
                          className="w-full px-3.5 py-2 rounded-xl theme-input text-xs"
                        />
                      </div>
                      {refinedPreviewUrl && (
                        <div className="relative inline-block">
                          <img
                            src={refinedPreviewUrl}
                            alt="配图预览"
                            className="w-20 h-20 rounded-xl object-cover border border-[var(--border-subtle)]"
                          />
                          <button
                            type="button"
                            onClick={() => {
                              setRefinedFile(null);
                              if (refinedFileInputRef.current) {
                                refinedFileInputRef.current.value = "";
                              }
                            }}
                            className="absolute -top-2 -right-2 w-5 h-5 rounded-full bg-rose-500 text-white flex items-center justify-center shadow cursor-pointer"
                            title="移除已选图片"
                          >
                            <X className="w-3 h-3" />
                          </button>
                        </div>
                      )}
                      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                        <input
                          ref={refinedFileInputRef}
                          type="file"
                          accept=".png,.jpg,.jpeg,.webp"
                          onChange={(e) => setRefinedFile(e.target.files?.[0] || null)}
                          className="text-xs text-[var(--text-muted)] file:mr-3 file:py-1.5 file:px-3 file:rounded-lg file:border file:border-[var(--border-subtle)] file:bg-[var(--surface)] file:text-[var(--text-main)] file:text-xs hover:file:bg-[var(--surface-hover)] file:cursor-pointer"
                        />
                        <button
                          type="submit"
                          disabled={uploadingRefined}
                          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl theme-btn-primary text-xs font-semibold disabled:opacity-50 cursor-pointer"
                        >
                          <Upload className="w-3.5 h-3.5" />
                          {uploadingRefined ? "上传中..." : "添加图评"}
                        </button>
                      </div>
                    </form>
                  )}
                </GlassCard>
              </PermissionGate>

              <GlassCard className="p-5 space-y-4">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <div className="flex items-center gap-2 flex-wrap">
                    <h3 className="text-base font-bold text-[var(--text-main)]">
                      {selectedGroup.name} · 评论列表 ({itemsTotal})
                    </h3>
                    {selectedGroup.brand_name && (
                      <span className="text-[11px] px-2 py-0.5 rounded-full border badge-violet font-medium">
                        {selectedGroup.brand_name}
                      </span>
                    )}
                    <span
                      className={`text-[11px] px-2 py-0.5 rounded-full border ${
                        selectedGroup.spu_name ? "badge-sky" : "badge-slate"
                      }`}
                    >
                      {selectedGroup.spu_name || "品牌通用"}
                    </span>
                  </div>
                </div>

                {/* Search & Status Toolbar */}
                <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2.5">
                  <div className="relative flex-1">
                    <Search className="w-4 h-4 text-[var(--text-muted)] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
                    <input
                      type="text"
                      value={itemSearch}
                      onChange={(e) => setItemSearch(e.target.value)}
                      placeholder="搜索评论内容关键词..."
                      className="w-full pl-9 pr-3 py-1.5 rounded-xl theme-input text-xs"
                    />
                  </div>
                  <select
                    value={itemStatusFilter}
                    onChange={(e) => {
                      setItemStatusFilter(e.target.value as "" | "true" | "false");
                      setItemPage(1);
                    }}
                    className="px-3 py-1.5 rounded-xl theme-select text-xs cursor-pointer"
                  >
                    <option value="">全部状态</option>
                    <option value="true">启用中</option>
                    <option value="false">已停用</option>
                  </select>
                  <PermissionGate perm={[PERMS.COMMENT_UPDATE, PERMS.COMMENT_DELETE]}>
                    <label className="inline-flex items-center gap-1.5 text-xs text-[var(--text-muted)] cursor-pointer select-none px-2">
                      <input
                        type="checkbox"
                        checked={allItemsSelected}
                        onChange={toggleSelectAllItems}
                        className="w-4 h-4 rounded accent-[var(--accent-1)] cursor-pointer"
                      />
                      全选本页
                    </label>
                  </PermissionGate>
                </div>

                {/* Batch Action Bar */}
                <PermissionGate perm={[PERMS.COMMENT_UPDATE, PERMS.COMMENT_DELETE]}>
                  {selectedItemIds.size > 0 && (
                    <div className="flex items-center justify-between gap-2 flex-wrap px-3 py-2 rounded-xl bg-[var(--surface-inset)] border border-[var(--accent-1)]/40 text-xs">
                      <span className="inline-flex items-center gap-1.5 font-semibold text-[var(--text-main)]">
                        <CheckSquare className="w-3.5 h-3.5 text-[var(--accent-1)]" />
                        已选 {selectedItemIds.size} 条
                      </span>
                      <div className="flex items-center gap-2 flex-wrap">
                        <PermissionGate perm={PERMS.COMMENT_UPDATE}>
                          <button
                            type="button"
                            onClick={() => void handleBatchItemStatus(true)}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border badge-emerald cursor-pointer"
                          >
                            <CheckCircle2 className="w-3 h-3" />
                            批量启用
                          </button>
                          <button
                            type="button"
                            onClick={() => void handleBatchItemStatus(false)}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border badge-amber cursor-pointer"
                          >
                            <XCircle className="w-3 h-3" />
                            批量停用
                          </button>
                        </PermissionGate>
                        <PermissionGate perm={PERMS.COMMENT_DELETE}>
                          <button
                            type="button"
                            onClick={() => void handleBatchDeleteItems()}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border badge-rose cursor-pointer"
                          >
                            <Trash2 className="w-3 h-3" />
                            批量删除
                          </button>
                        </PermissionGate>
                        <button
                          type="button"
                          onClick={() => setSelectedItemIds(new Set())}
                          className="px-2 py-1 text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer"
                        >
                          取消选择
                        </button>
                      </div>
                    </div>
                  )}
                </PermissionGate>

                {loadingItems ? (
                  <div className="text-center py-8 text-xs text-[var(--text-muted)]">
                    加载中...
                  </div>
                ) : items.length === 0 ? (
                  <div className="text-center py-8 text-xs text-[var(--text-muted)] border border-dashed border-[var(--border-subtle)] rounded-xl">
                    当前筛选条件下暂无评论条目
                  </div>
                ) : (
                  <div className="space-y-2.5 max-h-[540px] overflow-y-auto pr-1">
                    {items.map((item) => {
                      const checked = selectedItemIds.has(item.id);
                      return (
                        <div
                          key={item.id}
                          className={`flex items-start justify-between gap-3 p-3 rounded-xl bg-[var(--surface-inset)] border transition-colors ${
                            checked
                              ? "border-[var(--accent-1)]/60 bg-[var(--accent-1)]/5"
                              : "border-[var(--border-subtle)]"
                          }`}
                        >
                          <div className="flex items-start gap-3 min-w-0 flex-1">
                            <PermissionGate perm={[PERMS.COMMENT_UPDATE, PERMS.COMMENT_DELETE]}>
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={() => toggleSelectItem(item.id)}
                                className="w-4 h-4 mt-1 rounded accent-[var(--accent-1)] shrink-0 cursor-pointer"
                              />
                            </PermissionGate>
                            {item.image_path && (
                              <button
                                type="button"
                                onClick={() => setLightboxFilename(item.image_path || null)}
                                className="shrink-0 cursor-zoom-in rounded-lg overflow-hidden border border-[var(--border-subtle)] hover:opacity-90 transition-opacity"
                                title="点击查看大图"
                              >
                                <AuthImage
                                  filename={item.image_path}
                                  className="w-14 h-14 object-cover"
                                />
                              </button>
                            )}
                            <div className="min-w-0 flex-1">
                              <p
                                className={`text-sm break-words ${
                                  item.is_active
                                    ? "text-[var(--text-main)]"
                                    : "text-[var(--text-muted)] line-through"
                                }`}
                              >
                                {item.content}
                              </p>
                              {item.reply_content && (
                                <div className="mt-1 inline-flex items-center px-2 py-0.5 rounded-md bg-[var(--surface)] border border-[var(--border-subtle)] text-[11px] text-[var(--text-muted)] break-all">
                                  预设回复：{item.reply_content}
                                </div>
                              )}
                              <div className="flex items-center gap-3 mt-1.5 text-[11px] text-[var(--text-muted)] flex-wrap">
                                <span>累计使用 {item.use_count} 次</span>
                                <PermissionGate
                                  perm={PERMS.COMMENT_UPDATE}
                                  fallback={
                                    <span>{item.is_active ? "启用中" : "已停用"}</span>
                                  }
                                >
                                  <button
                                    type="button"
                                    onClick={() => void handleToggleItemStatus(item)}
                                    className={`px-1.5 py-0.5 rounded border text-[10px] font-medium cursor-pointer ${
                                      item.is_active ? "badge-emerald" : "badge-slate"
                                    }`}
                                    title="点击切换启用/停用状态"
                                  >
                                    {item.is_active ? "启用中" : "已停用"}
                                  </button>
                                </PermissionGate>
                              </div>
                            </div>
                          </div>

                          <div className="flex items-center gap-1 shrink-0">
                            <PermissionGate perm={PERMS.COMMENT_UPDATE}>
                              <button
                                type="button"
                                onClick={() => openEditItemModal(item)}
                                className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-main)] hover:bg-[var(--surface-hover)] cursor-pointer"
                                title="编辑评论"
                              >
                                <Edit3 className="w-4 h-4" />
                              </button>
                            </PermissionGate>
                            <PermissionGate perm={PERMS.COMMENT_DELETE}>
                              <button
                                type="button"
                                onClick={() => void handleDeleteItem(item.id)}
                                className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--tone-rose-text)] hover:bg-[var(--badge-rose-bg)] cursor-pointer"
                                title="删除"
                              >
                                <Trash2 className="w-4 h-4" />
                              </button>
                            </PermissionGate>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}

                {itemsTotal > itemPageSize && (
                  <div className="pt-3 border-t border-[var(--border-subtle)] flex items-center justify-between text-xs text-[var(--text-muted)]">
                    <span>
                      共 {itemsTotal} 条 · 第 {itemPage} / {totalItemPages} 页
                    </span>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        disabled={itemPage <= 1}
                        onClick={() => setItemPage((p) => Math.max(1, p - 1))}
                        className="px-3 py-1 rounded-lg theme-btn-secondary disabled:opacity-40 cursor-pointer"
                      >
                        上一页
                      </button>
                      <button
                        type="button"
                        disabled={itemPage >= totalItemPages}
                        onClick={() => setItemPage((p) => Math.min(totalItemPages, p + 1))}
                        className="px-3 py-1 rounded-lg theme-btn-secondary disabled:opacity-40 cursor-pointer"
                      >
                        下一页
                      </button>
                    </div>
                  </div>
                )}
              </GlassCard>
            </>
          )}
        </div>
      </div>

      {/* Edit Comment Item Modal */}
      <Modal
        open={Boolean(editingItem)}
        onClose={() => setEditingItem(null)}
        title="编辑评论条目"
      >
        <form onSubmit={handleSaveEditItem} className="space-y-4">
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              评论内容 *
            </label>
            <textarea
              rows={3}
              value={editItemText}
              onChange={(e) => setEditItemText(e.target.value)}
              className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
            />
          </div>
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              预设回复文案（可选）
            </label>
            <textarea
              rows={2}
              value={editItemReplyContent}
              onChange={(e) => setEditItemReplyContent(e.target.value)}
              placeholder="留空则不设置预设回复"
              className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
            />
          </div>
          <label className="inline-flex items-center gap-2 text-sm text-[var(--text-main)] cursor-pointer select-none">
            <input
              type="checkbox"
              checked={editItemActive}
              onChange={(e) => setEditItemActive(e.target.checked)}
              className="w-4 h-4 rounded accent-[var(--accent-1)] cursor-pointer"
            />
            启用该评论（关闭后抽评将自动跳过）
          </label>
          {editingItem?.package_type === "refined" && (
            <div className="space-y-2 pt-2 border-t border-[var(--border-subtle)]">
              <div className="text-xs text-[var(--text-muted)]">图评配图</div>
              {editItemPreviewUrl ? (
                <img
                  src={editItemPreviewUrl}
                  alt="新配图预览"
                  className="w-20 h-20 rounded-xl object-cover border border-[var(--border-subtle)]"
                />
              ) : !editItemRemoveImage && editingItem.image_path ? (
                <div className="flex items-center gap-3">
                  <AuthImage
                    filename={editingItem.image_path}
                    className="w-20 h-20 rounded-xl object-cover border border-[var(--border-subtle)]"
                  />
                  <button
                    type="button"
                    onClick={() => setEditItemRemoveImage(true)}
                    className="px-2.5 py-1 rounded-lg border badge-rose text-xs cursor-pointer"
                  >
                    移除配图
                  </button>
                </div>
              ) : (
                <div className="text-xs text-[var(--text-muted)]">暂无配图</div>
              )}
              <input
                ref={editFileInputRef}
                type="file"
                accept=".png,.jpg,.jpeg,.webp"
                onChange={(e) => {
                  const f = e.target.files?.[0] || null;
                  setEditItemFile(f);
                  if (f) setEditItemRemoveImage(false);
                }}
                className="block text-xs text-[var(--text-muted)] file:mr-3 file:py-1.5 file:px-3 file:rounded-lg file:border file:border-[var(--border-subtle)] file:bg-[var(--surface)] file:text-[var(--text-main)] file:text-xs cursor-pointer"
              />
            </div>
          )}
          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={() => setEditingItem(null)}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={savingItem}
              className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-60 cursor-pointer"
            >
              {savingItem ? "保存中..." : "确认保存"}
            </button>
          </div>
        </form>
      </Modal>

      {/* Lightbox Image Preview Modal */}
      <Modal
        open={Boolean(lightboxFilename)}
        onClose={() => setLightboxFilename(null)}
        title="配图大图预览"
        maxWidthClass="max-w-2xl"
      >
        {lightboxFilename && (
          <div className="flex justify-center">
            <AuthImage
              filename={lightboxFilename}
              className="max-h-[70vh] w-auto rounded-xl object-contain border border-[var(--border-subtle)]"
            />
          </div>
        )}
      </Modal>

      {/* Create / Edit Group Modal */}
      <Modal
        open={groupModalOpen}
        onClose={() => setGroupModalOpen(false)}
        title={editingGroup ? `编辑评论内容分组 · ${editingGroup.name}` : "新建评论内容分组"}
      >
        <form onSubmit={handleSaveGroup} className="space-y-4">
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              分组名称 *
            </label>
            <input
              type="text"
              value={groupName}
              onChange={(e) => setGroupName(e.target.value)}
              placeholder="如：主力爆款文评话术库"
              className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
            />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                所属品牌{!isSuperAdmin && brandTree.length === 1 ? "（已自动绑定）" : " *"}
              </label>
              <select
                value={groupBrandId}
                onChange={(e) => {
                  setGroupBrandId(e.target.value);
                  setGroupSpuId("");
                }}
                disabled={!isSuperAdmin && brandTree.length === 1}
                className="w-full px-3.5 py-2 rounded-xl theme-select text-sm disabled:opacity-75"
              >
                {brandTree.length > 1 && <option value="">请选择所属品牌</option>}
                {brandTree.length === 0 && <option value="">暂无可用品牌</option>}
                {brandTree.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.name}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                适用商品
              </label>
              <select
                value={groupSpuId}
                onChange={(e) => setGroupSpuId(e.target.value)}
                disabled={!modalBrandObj}
                className="w-full px-3.5 py-2 rounded-xl theme-select text-sm disabled:opacity-60"
              >
                <option value="">品牌通用（不限商品）</option>
                {(modalBrandObj?.spus || []).map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              包装类型
            </label>
            <select
              value={groupType}
              onChange={(e) => setGroupType(e.target.value as PackageType)}
              disabled={Boolean(editingGroup)}
              className="w-full px-3.5 py-2 rounded-xl theme-select text-sm disabled:opacity-60"
            >
              <option value="crude">文评（纯文本）</option>
              <option value="refined">图评（图文评论）</option>
            </select>
          </div>
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              备注说明
            </label>
            <input
              type="text"
              value={groupDesc}
              onChange={(e) => setGroupDesc(e.target.value)}
              placeholder="可选"
              className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
            />
          </div>
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setGroupModalOpen(false)}
              className="px-4 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={savingGroup}
              className="px-5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-60 cursor-pointer"
            >
              {savingGroup ? "保存中..." : editingGroup ? "保存修改" : "确认创建"}
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
