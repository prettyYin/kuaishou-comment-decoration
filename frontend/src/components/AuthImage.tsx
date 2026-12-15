import { useEffect, useState } from "react";
import { ImageOff } from "lucide-react";
import { fetchAuthenticatedImageUrl } from "@/lib/api";

export function AuthImage({
  filename,
  alt = "评论配图",
  className = "w-16 h-16 object-cover rounded-lg border border-[var(--border-subtle)]",
}: {
  filename?: string | null;
  alt?: string;
  className?: string;
}) {
  const [src, setSrc] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!filename) {
      setSrc(null);
      return;
    }
    let active = true;
    let objectUrl: string | null = null;
    setFailed(false);

    fetchAuthenticatedImageUrl(filename)
      .then((url) => {
        if (!active) {
          URL.revokeObjectURL(url);
          return;
        }
        objectUrl = url;
        setSrc(url);
      })
      .catch(() => {
        if (active) setFailed(true);
      });

    return () => {
      active = false;
      if (objectUrl) {
        URL.revokeObjectURL(objectUrl);
      }
    };
  }, [filename]);

  if (!filename) return null;

  if (failed) {
    return (
      <div
        className={`flex items-center justify-center bg-[var(--surface)] text-[var(--text-muted)] ${className}`}
        title="图片加载失败"
      >
        <ImageOff className="w-4 h-4" />
      </div>
    );
  }

  if (!src) {
    return <div className={`animate-pulse bg-[var(--surface-hover)] ${className}`} />;
  }

  return <img src={src} alt={alt} className={className} />;
}
