import { useEffect, useState } from "react";
import { ArrowLeft, Check, Download, Loader2, X } from "lucide-react";

import { clipStreamUrl, saveClipToUserLocation } from "../../lib/api";
import type { Clip } from "../../types";

interface ClipPreviewModalProps {
  clip: Clip | null;
  onClose: () => void;
}

export default function ClipPreviewModal({ clip, onClose }: ClipPreviewModalProps) {
  const [videoUrl, setVideoUrl] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);

  const saveVideo = async () => {
    if (!clip || saving) return;
    setSaving(true);
    setError("");
    setSavedNotice(false);
    try {
      const outcome = await saveClipToUserLocation(clip);
      if (outcome.saved) {
        setSavedNotice(true);
        window.setTimeout(() => setSavedNotice(false), 2000);
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not save this short.");
    } finally {
      setSaving(false);
    }
  };

  useEffect(() => {
    if (!clip) return;
    let cancelled = false;
    setVideoUrl("");
    setError("");
    void clipStreamUrl(clip.id)
      .then((url) => {
        if (!cancelled) setVideoUrl(url);
      })
      .catch((reason) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : "Could not open this short.");
      });
    return () => {
      cancelled = true;
    };
  }, [clip]);

  useEffect(() => {
    if (!clip) return;
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [clip, onClose]);

  if (!clip) return null;

  return (
    <div
      className="absolute inset-0 z-[60] flex flex-col bg-ink-950/95"
      role="dialog"
      aria-modal="true"
      aria-label={`Preview ${clip.title}`}
      onClick={onClose}
    >
      <header
        className="flex h-14 shrink-0 items-center justify-between border-b border-ink-700 bg-ink-900 px-4"
        onClick={(event) => event.stopPropagation()}
      >
        <button className="btn-secondary !py-1.5" onClick={onClose} autoFocus>
          <ArrowLeft className="h-4 w-4" /> Back to clips
        </button>
        <p className="mx-4 truncate text-sm font-medium text-zinc-200" title={clip.title}>
          {clip.title}
        </p>
        <div className="flex items-center gap-2">
          <button
            className="btn-secondary !py-1.5"
            onClick={() => void saveVideo()}
            disabled={saving || !clip.video_path}
            title="Save short to any location"
          >
            {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : savedNotice ? <Check className="h-4 w-4 text-emerald-400" /> : <Download className="h-4 w-4" />}
            {saving ? "Saving…" : savedNotice ? "Saved" : "Save As"}
          </button>
          <button className="btn-secondary !py-1.5" onClick={onClose} aria-label="Exit video player">
            Exit player <X className="h-4 w-4" />
          </button>
        </div>
      </header>

      <div className="flex min-h-0 flex-1 items-center justify-center p-5" onClick={onClose}>
        <div
          className="grid h-full max-h-[calc(100vh-6rem)] w-full max-w-6xl grid-cols-[minmax(0,1fr)_18rem] gap-4"
          onClick={(event) => event.stopPropagation()}
        >
          <div className="flex min-h-0 items-center justify-center">
            {error ? (
              <div className="rounded-xl border border-red-500/30 bg-red-500/10 p-5 text-sm text-red-300">
                {error}
              </div>
            ) : videoUrl ? (
              <video
                className="h-full max-w-full rounded-xl bg-black shadow-panel"
                src={videoUrl}
                controls
                controlsList="nofullscreen"
                disablePictureInPicture
                autoPlay
                playsInline
                preload="metadata"
              />
            ) : (
              <div className="flex items-center gap-2 text-sm text-zinc-400">
                <Loader2 className="h-5 w-5 animate-spin text-bolt" /> Opening short…
              </div>
            )}
          </div>

          <aside className="panel flex min-h-0 flex-col gap-4 overflow-y-auto p-4">
            <div>
              <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-zinc-600">Hook score</p>
              <p className="mt-1 text-2xl font-semibold text-emerald-300">{clip.hook_score}</p>
            </div>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-zinc-600">Rationale</p>
                <span className="rounded-full border border-emerald-500/25 bg-emerald-500/10 px-2 py-1 text-[9px] font-medium text-emerald-300">
                  {clip.detection_provider || "Provider not recorded"}
                </span>
              </div>
              <p className="mt-2 text-xs leading-relaxed text-zinc-400">
                {clip.rationale || "No rationale was recorded for this short."}
              </p>
            </div>
          </aside>
        </div>
      </div>
    </div>
  );
}
