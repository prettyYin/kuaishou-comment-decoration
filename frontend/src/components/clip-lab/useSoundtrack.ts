import { useEffect, useState } from "react";
import { clipApi, type AudioTrack } from "@/lib/clipLab";
import type { Preview } from "./usePreview";

// The original video remains the single playback clock, including frame seeks.
export function useSoundtrack({ video }: Preview, sourceId: number, enabled: boolean) {
  const [selected, select] = useState<AudioTrack>("original");
  const [audio, setAudio] = useState<HTMLAudioElement>();
  const [error, setError] = useState("");
  const track = enabled ? selected : "original";

  useEffect(() => {
    if (!enabled) select("original");
    setError("");
    const player = video.current;
    if (track === "original" || !player) return;
    const controller = new AbortController();
    const sound = new Audio();
    let url = "";
    function failed() {
      if (controller.signal.aborted) return;
      sound.pause();
      setAudio(undefined);
      setError("分轨加载失败，当前播放原声");
    }
    function sync() {
      if (!player || player.paused || player.seeking || player.ended) return sound.pause();
      if (sound.paused || Math.abs(sound.currentTime - player.currentTime) > .09) {
        sound.currentTime = player.currentTime;
      }
      if (sound.paused) void sound.play().catch((e: Error) => {
        if (e.name !== "AbortError") failed();
      });
    }
    const stop = () => sound.pause();
    const startEvents = ["playing", "seeked", "timeupdate"];
    const stopEvents = ["seeking", "pause", "ended", "waiting"];
    sound.addEventListener("error", failed);
    sound.addEventListener("canplay", () => {
      if (controller.signal.aborted) return;
      setAudio(sound);
      startEvents.forEach((event) => player.addEventListener(event, sync));
      stopEvents.forEach((event) => player.addEventListener(event, stop));
      sync();
    }, { once: true });
    void clipApi.scriptTrack(sourceId, track, controller.signal).then((blob) => {
      if (!controller.signal.aborted) {
        url = URL.createObjectURL(blob);
        sound.src = url;
      }
    }).catch(failed);
    return () => {
      controller.abort();
      startEvents.forEach((event) => player.removeEventListener(event, sync));
      stopEvents.forEach((event) => player.removeEventListener(event, stop));
      sound.pause();
      sound.removeAttribute("src");
      if (url) URL.revokeObjectURL(url);
      setAudio(undefined);
    };
  }, [enabled, sourceId, track, video]);
  return { track, select, audio, error, loading: track !== "original" && !audio && !error };
}

export type Soundtrack = ReturnType<typeof useSoundtrack>;
