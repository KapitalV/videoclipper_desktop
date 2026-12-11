import { useEffect, useState } from "react";
import { Check, CloudUpload, Download, Loader2, Maximize2, RotateCcw, SlidersHorizontal, Sparkles } from "lucide-react";
import type { Clip } from "../../types";
import { clipStreamUrl, clipThumbUrl, projectsApi, saveClipToUserLocation } from "../../lib/api";
import { useAppStore } from "../../stores/useAppStore";

function scoreColor(score: number): string {
  if (score >= 85) return "bg-emerald-500/15 text-emerald-300 ring-emerald-500/30";
  if (score >= 70) return "bg-bolt/15 text-bolt ring-bolt/30";
  if (score >= 50) return "bg-amber-500/15 text-amber-300 ring-amber-500/30";
  return "bg-zinc-500/15 text-zinc-400 ring-zinc-500/30";
}

interface ClipCardProps {
  clip: Clip;
  onOpen: (clip: Clip) => void;
  onPublish: (clip: Clip) => void;
  compact?: boolean;
}

export default function ClipCard({ clip, onOpen, onPublish, compact = false }: ClipCardProps) {
  const [videoUrl, setVideoUrl] = useState("");
  const [posterUrl, setPosterUrl] = useState("");
  const [rerendering, setRerendering] = useState(false);
  const [saving, setSaving] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);
  const [saveError, setSaveError] = useState("");
  const watchJob = useAppStore((state) => state.watchJob);
  const setEditingClipId = useAppStore((state) => state.setEditingClipId);
  const isReady = clip.status === "ready" && Boolean(clip.video_path);
  // Once a playable URL has resolved, keep the media mounted even if a stale
  // replayed event arrives. This also preserves playback position and controls.
  const mediaReady = isReady || Boolean(videoUrl);
  const failed = clip.status === "error" && !videoUrl;
  const aspectClass = clip.output_format === "16:9"
    ? "aspect-video"
    : clip.output_format === "1:1"
      ? "aspect-square"
      : "aspect-[9/16]";

  useEffect(() => {
    let cancelled = false;
    if (isReady) {
      void clipStreamUrl(clip.id).then((url) => !cancelled && setVideoUrl(url));
      void clipThumbUrl(clip.id)
        .then((url) => !cancelled && setPosterUrl(url))
        .catch(() => undefined);
    }
    return () => {
      cancelled = true;
    };
  }, [clip.id, isReady]);

  const rerender = async (layout: "solo" | "split") => {
    setRerendering(true);
    setSaveError("");
    try {
      const { job_id: jobId } = await projectsApi.rerender(clip.id, { layout_type: layout });
      watchJob(jobId, "render", clip.project_id);
    } catch (reason) {
      setSaveError(reason instanceof Error ? reason.message : "Could not start re-rendering.");
    } finally {
      setRerendering(false);
    }
  };

  const saveVideo = async () => {
    if (!mediaReady || saving) return;
    setSaving(true);
    setSaveError("");
    setSavedNotice(false);
    try {
      const outcome = await saveClipToUserLocation(clip);
      if (outcome.saved) {
        setSavedNotice(true);
        window.setTimeout(() => setSavedNotice(false), 2000);
      }
    } catch (reason) {
      setSaveError(reason instanceof Error ? reason.message : "Could not save this short.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className={`panel group flex min-h-0 flex-col overflow-hidden ${compact ? "h-full" : ""}`}>
      <div className={`relative w-full shrink-0 bg-ink-850 ${compact ? "h-32" : aspectClass}`}>
        {mediaReady ? (
          <video
            className={`h-full w-full ${compact ? "object-contain" : "object-cover"}`}
            src={videoUrl}
            poster={posterUrl || undefined}
            controls
            controlsList="nofullscreen"
            disablePictureInPicture
            playsInline
            preload="metadata"
          />
        ) : failed ? (
          <div className="flex h-full flex-col items-center justify-center gap-2 p-4 text-center">
            <Sparkles className="h-8 w-8 text-red-400/60" />
            <p className="text-xs text-red-300" title={clip.error}>
              {clip.error || "Render failed"}
            </p>
          </div>
        ) : (
          <div className={`flex h-full flex-col items-center justify-center ${compact ? "gap-1.5" : "gap-3"}`}>
            <Loader2 className={`${compact ? "h-5 w-5" : "h-8 w-8"} animate-spin text-bolt`} />
            <p className={`${compact ? "text-[9px]" : "text-xs"} uppercase tracking-widest text-zinc-500`}>{clip.status}</p>
          </div>
        )}

        <div className="pointer-events-none absolute left-2 top-2 flex items-center gap-1.5">
          <span
            className={`rounded-md px-2 py-1 text-[11px] font-bold ring-1 ${scoreColor(clip.hook_score)}`}
            title="AI hook score"
          >
            {clip.hook_score}
          </span>
          {clip.layout_type === "split" && (
            <span className="rounded-md bg-ink-800/90 px-2 py-1 text-[10px] font-semibold text-zinc-300 ring-1 ring-ink-600">
              SPLIT
            </span>
          )}
          {clip.layout_type === "gaming_split" && (
            <span className="rounded-md bg-emerald-950/90 px-2 py-1 text-[10px] font-semibold text-emerald-300 ring-1 ring-emerald-700/70">
              GAMING
            </span>
          )}
          {clip.layout_type === "center" && (
            <span className="rounded-md bg-sky-950/90 px-2 py-1 text-[10px] font-semibold text-sky-300 ring-1 ring-sky-700/70">
              CENTER
            </span>
          )}
          <span className="rounded-md bg-black/75 px-2 py-1 font-mono text-[10px] text-emerald-300 ring-1 ring-emerald-900/70">
            {clip.output_format || "9:16"}
          </span>
        </div>
      </div>

      <div className={`flex min-h-0 flex-1 flex-col ${compact ? "gap-1 p-2" : "gap-2 p-3"}`}>
        <h4 className={`${compact ? "line-clamp-1 text-xs" : "line-clamp-2 text-sm"} font-medium leading-snug text-zinc-200`} title={clip.title}>
          {clip.title}
        </h4>
        <p className={`font-mono ${compact ? "text-[9px]" : "text-[11px]"} text-zinc-500`}>
          {formatTime(clip.start_time)} → {formatTime(clip.end_time)} ·{" "}
          {Math.round(clip.end_time - clip.start_time)}s
        </p>
        {!compact && clip.rationale && (
          <p className="line-clamp-2 text-[11px] leading-relaxed text-zinc-500" title={clip.rationale}>
            {clip.rationale}
          </p>
        )}
        {saveError && <p className="text-[11px] text-red-300">{saveError}</p>}
        {mediaReady && clip.status === "error" && (
          <p className="line-clamp-2 text-[11px] text-red-300" title={clip.error}>{clip.error || "Re-render failed"}</p>
        )}

        <div className={`mt-auto flex items-center ${compact ? "gap-1 pt-1" : "gap-1.5 pt-2"}`}>
          <button
            className={`btn-secondary flex-1 ${compact ? "!px-1 !py-1" : "!px-2 !py-1.5 !text-xs"}`}
            title="Open short"
            onClick={() => onOpen(clip)}
            disabled={!mediaReady}
          >
            <Maximize2 className="h-3.5 w-3.5" /> {!compact && "Open"}
          </button>
          <button
            className={`btn-secondary flex-1 ${compact ? "!px-1 !py-1" : "!px-2 !py-1.5 !text-xs"}`}
            title="Save short to any location"
            onClick={() => void saveVideo()}
            disabled={!mediaReady || saving}
          >
            {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : savedNotice ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Download className="h-3.5 w-3.5" />}
            {!compact && (saving ? "Saving" : savedNotice ? "Saved" : "Save")}
          </button>
          <button
            className={`btn-secondary flex-1 ${compact ? "!px-1 !py-1" : "!px-2 !py-1.5 !text-xs"}`}
            title="Publish short"
            onClick={() => onPublish(clip)}
            disabled={!mediaReady}
          >
            <CloudUpload className="h-3.5 w-3.5" /> {!compact && "Publish"}
          </button>
          <button
            className={`btn-secondary ${compact ? "!px-1 !py-1" : "!px-2 !py-1.5"}`}
            title="Edit crop & captions in Studio"
            onClick={() => setEditingClipId(clip.id)}
          >
            <SlidersHorizontal className="h-3.5 w-3.5" />
          </button>
          <button
            className={`btn-secondary ${compact ? "!px-1 !py-1" : "!px-2 !py-1.5"}`}
            title="Re-render as split layout"
            onClick={() => void rerender("split")}
            disabled={rerendering}
          >
            {rerendering ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RotateCcw className="h-3.5 w-3.5" />}
          </button>
        </div>
      </div>
    </div>
  );
}

function formatTime(seconds: number): string {
  const mins = Math.floor(seconds / 60);
  const secs = Math.floor(seconds % 60);
  return `${mins}:${secs.toString().padStart(2, "0")}`;
}
