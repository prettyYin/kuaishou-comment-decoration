import { useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { api, unwrapList } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type { BrandTreeItem } from "@/types/api";

interface BrandSpuFilterBarProps {
  brandId: number | null;
  spuId: number | null;
  onChange: (brandId: number | null, spuId: number | null) => void;
  onTreeLoaded?: (tree: BrandTreeItem[]) => void;
  className?: string;
}

export function BrandSpuFilterBar({
  brandId,
  spuId,
  onChange,
  onTreeLoaded,
  className = "",
}: BrandSpuFilterBarProps) {
  const { user } = useAuth();
  const [tree, setTree] = useState<BrandTreeItem[]>([]);
  const [loading, setLoading] = useState(true);
  const onTreeLoadedRef = useRef(onTreeLoaded);
  onTreeLoadedRef.current = onTreeLoaded;

  const isSuperAdmin = Boolean(user?.roles?.includes("super_admin"));

  useEffect(() => {
    let active = true;
    setLoading(true);
    api
      .get<BrandTreeItem[] | { items: BrandTreeItem[]; total?: number }>("/api/v1/brands/tree")
      .then((res) => {
        if (!active) return;
        const list = Array.isArray(res) ? res : unwrapList(res).items;
        setTree(list);
        onTreeLoadedRef.current?.(list);
      })
      .catch(() => {
        if (!active) return;
        setTree([]);
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!loading && !isSuperAdmin && tree.length === 1 && brandId === null) {
      onChange(tree[0].id, null);
    }
  }, [loading, isSuperAdmin, tree, brandId, onChange]);

  const showAllBrandsPill = isSuperAdmin || tree.length > 1;
  const selectedBrand = brandId !== null ? tree.find((b) => b.id === brandId) ?? null : null;

  if (!loading && tree.length === 0) {
    return null;
  }

  return (
    <div
      className={`glass-panel rounded-2xl px-4 py-3 space-y-2.5 border border-[var(--border-subtle)] ${className}`}
    >
      {/* Row 1: Brands */}
      <div className="flex items-center gap-2 flex-wrap">
        <span className="text-xs font-semibold text-[var(--text-muted)] shrink-0 mr-1">
          品牌：
        </span>

        {loading ? (
          <div className="flex items-center gap-2">
            <span className="h-7 w-14 rounded-full bg-[var(--surface-hover)] animate-pulse" />
            <span className="h-7 w-20 rounded-full bg-[var(--surface-hover)] animate-pulse" />
          </div>
        ) : (
          <>
            {showAllBrandsPill && (
              <button
                type="button"
                onClick={() => onChange(null, null)}
                className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-medium border transition-all cursor-pointer ${
                  brandId === null
                    ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] border-transparent shadow-sm"
                    : "bg-[var(--surface)] text-[var(--text-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)]"
                }`}
              >
                全部
              </button>
            )}

            {tree.map((brand) => {
              const active = brandId === brand.id;
              const monogram = (brand.logo_text || brand.name.slice(0, 1) || "品").slice(0, 2);
              const badgeColor = brand.accent_color || "var(--accent-1)";
              return (
                <button
                  key={brand.id}
                  type="button"
                  onClick={() => onChange(brand.id, null)}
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
          </>
        )}
      </div>

      {/* Row 2: SPUs under selected brand */}
      <AnimatePresence initial={false}>
        {selectedBrand && (
          <motion.div
            key={`spu-row-${selectedBrand.id}`}
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: "auto" }}
            exit={{ opacity: 0, height: 0 }}
            transition={{ duration: 0.18, ease: "easeOut" }}
            className="overflow-hidden"
          >
            <div className="pt-2 border-t border-[var(--border-subtle)] flex items-center gap-2 flex-wrap">
              <span className="text-xs font-semibold text-[var(--text-muted)] shrink-0 mr-1">
                商品：
              </span>

              <button
                type="button"
                onClick={() => onChange(selectedBrand.id, null)}
                className={`inline-flex items-center px-3 py-1 rounded-full text-xs font-medium border transition-all cursor-pointer ${
                  spuId === null
                    ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] border-transparent shadow-sm"
                    : "bg-[var(--surface)] text-[var(--text-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)]"
                }`}
              >
                全部
              </button>

              {selectedBrand.spus.length === 0 ? (
                <span className="text-xs text-[var(--text-muted)] px-1">
                  暂无商品
                </span>
              ) : (
                selectedBrand.spus.map((spu) => {
                  const active = spuId === spu.id;
                  return (
                    <button
                      key={spu.id}
                      type="button"
                      title={spu.description || spu.name}
                      onClick={() => onChange(selectedBrand.id, spu.id)}
                      className={`inline-flex items-center px-3 py-1 rounded-full text-xs font-medium border transition-all cursor-pointer ${
                        active
                          ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] border-transparent shadow-sm"
                          : "bg-[var(--surface)] text-[var(--text-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)]"
                      }`}
                    >
                      {spu.name}
                    </button>
                  );
                })
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
