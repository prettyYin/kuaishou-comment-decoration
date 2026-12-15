import React, { createContext, useCallback, useContext, useEffect, useState } from "react";

export type ThemeId =
  | "crimson-aurora"
  | "obsidian-gold"
  | "cyber-neon"
  | "emerald-abyss"
  | "porcelain-light"
  | "warm-paper";

export interface ThemeDefinition {
  id: ThemeId;
  name: string;
  englishName: string;
  description: string;
  isLight: boolean;
  swatches: [string, string, string];
}

export const THEME_STORAGE_KEY = "ks_ops_theme";
export const DEFAULT_THEME: ThemeId = "crimson-aurora";

export const THEMES: ThemeDefinition[] = [
  {
    id: "crimson-aurora",
    name: "炽红极光",
    englishName: "Crimson Aurora",
    description: "深曜石夜幕搭配柔绯红与暖琥珀，默认护眼旗舰风格",
    isLight: false,
    swatches: ["#08080e", "#f43f5e", "#fbbf24"],
  },
  {
    id: "obsidian-gold",
    name: "流金暗夜",
    englishName: "Obsidian Gold",
    description: "暖黑炭底搭配香槟流金与暖铜，沉稳典雅低眩光",
    isLight: false,
    swatches: ["#0b0a08", "#dfb25d", "#b47b2c"],
  },
  {
    id: "cyber-neon",
    name: "霓虹赛博",
    englishName: "Cyber Neon",
    description: "深邃蓝夜搭配柔电光青与星云紫，清透科技感",
    isLight: false,
    swatches: ["#060a14", "#22d3ee", "#a855f7"],
  },
  {
    id: "emerald-abyss",
    name: "翡翠深林",
    englishName: "Emerald Abyss",
    description: "深墨松底搭配翡翠绿与薄荷青，长时间盯屏不累眼",
    isLight: false,
    swatches: ["#050e0c", "#10b981", "#34d399"],
  },
  {
    id: "porcelain-light",
    name: "素雅晨光",
    englishName: "Porcelain Light",
    description: "温润瓷白底搭配纯白柔影卡片与靛蓝主色，明亮高对比",
    isLight: true,
    swatches: ["#f4f6fb", "#4f46e5", "#0284c7"],
  },
  {
    id: "warm-paper",
    name: "暖纸护眼",
    englishName: "Warm Paper",
    description: "米白暖纸底搭配暖棕墨字与陶红琥珀，白天办公低眩光",
    isLight: true,
    swatches: ["#f5f0e6", "#c25e2e", "#b47823"],
  },
];

const VALID_THEME_IDS = new Set<string>(THEMES.map((t) => t.id));

export function isValidThemeId(val: unknown): val is ThemeId {
  return typeof val === "string" && VALID_THEME_IDS.has(val);
}

export function getInitialTheme(): ThemeId {
  try {
    const attr = document.documentElement.getAttribute("data-theme");
    if (isValidThemeId(attr)) return attr;
    const saved = localStorage.getItem(THEME_STORAGE_KEY);
    if (isValidThemeId(saved)) return saved;
  } catch {
    // ignore storage/DOM access errors
  }
  return DEFAULT_THEME;
}

interface ThemeContextValue {
  theme: ThemeId;
  setTheme: (next: ThemeId) => void;
  currentTheme: ThemeDefinition;
  themes: ThemeDefinition[];
}

const ThemeContext = createContext<ThemeContextValue | null>(null);

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const [theme, setThemeState] = useState<ThemeId>(() => getInitialTheme());

  const applyTheme = useCallback((next: ThemeId) => {
    document.documentElement.setAttribute("data-theme", next);
    try {
      localStorage.setItem(THEME_STORAGE_KEY, next);
    } catch {
      // ignore storage errors
    }
  }, []);

  useEffect(() => {
    applyTheme(theme);
  }, [theme, applyTheme]);

  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === THEME_STORAGE_KEY && isValidThemeId(e.newValue)) {
        setThemeState(e.newValue);
      }
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const setTheme = useCallback(
    (next: ThemeId) => {
      setThemeState(next);
      applyTheme(next);
    },
    [applyTheme]
  );

  const currentTheme = THEMES.find((t) => t.id === theme) ?? THEMES[0];

  return (
    <ThemeContext.Provider value={{ theme, setTheme, currentTheme, themes: THEMES }}>
      {children}
    </ThemeContext.Provider>
  );
}

export function useTheme(): ThemeContextValue {
  const ctx = useContext(ThemeContext);
  if (!ctx) {
    throw new Error("useTheme must be used inside ThemeProvider");
  }
  return ctx;
}
