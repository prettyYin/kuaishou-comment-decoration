import type { PaginatedResponse } from "@/types/api";

const TOKEN_KEY = "ks_ops_token";

export const API_BASE = (import.meta.env.VITE_API_BASE || "").replace(/\/$/, "");

export function getStoredToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setStoredToken(token: string | null): void {
  try {
    if (token) {
      localStorage.setItem(TOKEN_KEY, token);
    } else {
      localStorage.removeItem(TOKEN_KEY);
    }
  } catch {
    // ignore storage errors
  }
}

export class ApiError extends Error {
  status: number;
  detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

function buildUrl(path: string, params?: Record<string, string | number | boolean | undefined | null>): string {
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  const baseUrl = `${API_BASE}${normalizedPath}`;
  if (!params) return baseUrl;

  const search = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") {
      search.set(k, String(v));
    }
  }
  const qs = search.toString();
  return qs ? `${baseUrl}?${qs}` : baseUrl;
}

export async function apiRequest<T>(
  path: string,
  options: {
    method?: string;
    body?: unknown;
    params?: Record<string, string | number | boolean | undefined | null>;
    headers?: Record<string, string>;
    isFormData?: boolean;
    signal?: AbortSignal;
    binary?: boolean;
    onHeaders?: (headers: Headers) => void;
  } = {}
): Promise<T> {
  const token = getStoredToken();
  const headers: Record<string, string> = {
    ...(options.headers || {}),
  };

  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }

  let body: BodyInit | undefined;
  if (options.body !== undefined) {
    if (options.isFormData && options.body instanceof FormData) {
      body = options.body;
    } else {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(options.body);
    }
  }

  const res = await fetch(buildUrl(path, options.params), {
    method: options.method || "GET",
    headers,
    body,
    signal: options.signal,
  });

  const refreshedToken = res.headers.get("X-Refreshed-Token");
  if (refreshedToken) {
    setStoredToken(refreshedToken);
  }

  if (res.status === 401) {
    setStoredToken(null);
    window.dispatchEvent(new CustomEvent("auth:unauthorized"));
  }

  if (res.ok && options.binary) {
    options.onHeaders?.(res.headers);
    return (await res.blob()) as T;
  }
  const contentType = res.headers.get("content-type") || "";
  let data: unknown = null;
  if (contentType.includes("application/json")) {
    data = await res.json().catch(() => null);
  } else {
    const text = await res.text().catch(() => "");
    data = text ? { detail: text } : null;
  }

  if (!res.ok) {
    const errObj = data as { detail?: unknown; message?: string } | null;
    let msg = `请求失败 (${res.status})`;
    if (errObj) {
      if (typeof errObj.detail === "string") {
        msg = errObj.detail;
      } else if (Array.isArray(errObj.detail)) {
        msg = errObj.detail
          .map((d: unknown) =>
            typeof d === "object" && d && "msg" in d ? String((d as { msg: string }).msg) : JSON.stringify(d)
          )
          .join("; ");
      } else if (typeof errObj.message === "string") {
        msg = errObj.message;
      }
    }
    throw new ApiError(res.status, msg, data);
  }

  return data as T;
}

export const api = {
  get: <T>(path: string, params?: Record<string, string | number | boolean | undefined | null>) =>
    apiRequest<T>(path, { method: "GET", params }),
  post: <T>(path: string, body?: unknown, params?: Record<string, string | number | boolean | undefined | null>) =>
    apiRequest<T>(path, { method: "POST", body, params }),
  put: <T>(path: string, body?: unknown) => apiRequest<T>(path, { method: "PUT", body }),
  patch: <T>(path: string, body?: unknown) => apiRequest<T>(path, { method: "PATCH", body }),
  delete: <T>(path: string, params?: Record<string, string | number | boolean | undefined | null>) =>
    apiRequest<T>(path, { method: "DELETE", params }),
  upload: <T>(path: string, formData: FormData) =>
    apiRequest<T>(path, { method: "POST", body: formData, isFormData: true }),
  uploadPatch: <T>(path: string, formData: FormData) =>
    apiRequest<T>(path, { method: "PATCH", body: formData, isFormData: true }),
};

export function unwrapList<T>(
  res: PaginatedResponse<T> | { items: T[]; total?: number } | T[] | null | undefined
): { items: T[]; total: number } {
  if (!res) return { items: [], total: 0 };
  if (Array.isArray(res)) {
    return { items: res, total: res.length };
  }
  const items = Array.isArray(res.items) ? res.items : [];
  const total = typeof res.total === "number" ? res.total : items.length;
  return { items, total };
}

export async function fetchAuthenticatedImageUrl(filenameOrPath: string): Promise<string> {
  const cleanName = filenameOrPath.split("/").pop()?.split("\\").pop() || filenameOrPath;
  const token = getStoredToken();
  const res = await fetch(`${API_BASE}/api/v1/comments/images/${encodeURIComponent(cleanName)}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!res.ok) {
    throw new Error(`Image load failed (${res.status})`);
  }
  const blob = await res.blob();
  return URL.createObjectURL(blob);
}
