import { useEffect, useState } from "react";
import { Loader2, X } from "lucide-react";

import { projectsApi } from "../../lib/api";
import { useAppStore } from "../../stores/useAppStore";
import {
  DEFAULT_CAPTION_CONFIG,
  DEFAULT_CROP_CONFIG,
  type CaptionConfig,
  type Clip,
  type CropConfig,
  type CropMode,
  type WordTimestamp,
} from "../../types";
import { DemoStudioPanel } from "./DemoStudioPanel";

interface ClipStudioModalProps {
  clip: Clip | null;
  onClose: () => void;
}

const MODE_CHOICES: Array<{ id: CropMode; label: string }> = [
  { id: "auto", label: "Auto Face Track" },
  { id: "center", label: "Center Focus (No Facecam)" },
  { id: "gaming_top_facecam", label: "Top Facecam + 16:9 Gameplay" },
  { id: "gaming_bottom_facecam", label: "Bottom Facecam + 16:9 Gameplay" },
];

export default function ClipStudioModal({ clip, onClose }: ClipStudioModalProps) {
  const watchJob = useAppStore((state) => state.watchJob);

  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [source, setSource] = useState<{ type: "file" | "url"; value: string } | null>(null);
  const [startSeconds, setStartSeconds] = useState(5);
  const [cropConfig, setCropConfig] = useState<CropConfig>(DEFAULT_CROP_CONFIG);
  const [captionConfig, setCaptionConfig] = useState<CaptionConfig>(DEFAULT_CAPTION_CONFIG);
  const [words, setWords] = useState<WordTimestamp[]>([]);

  useEffect(() => {
    if (!clip) return;
    let cancelled = false;
    setLoading(true);
    setError("");
    void projectsApi
      .clipCaptions(clip.id)
      .then((res) => {
        if (cancelled) return;
        setSource({ type: res.source_type, value: res.source_value });
        setStartSeconds(Math.max(0.5, res.start_time + 1.5));
        const fallbackMode: CropMode =
          res.layout_type === "center"
            ? "center"
            : res.layout_type === "gaming_split"
              ? "gaming_top_facecam"
              : "auto";
        setCropConfig(res.crop_config ?? { ...DEFAULT_CROP_CONFIG, mode: fallbackMode });
        setCaptionConfig(res.caption_config ?? DEFAULT_CAPTION_CONFIG);
        setWords(res.words ?? []);
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Could not load clip settings.");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [clip?.id]);

  if (!clip) return null;

  const handleModeSwitch = (mode: CropMode) => {
    setCropConfig((prev) => ({
      ...prev,
      mode,
      facecam_position: mode === "gaming_bottom_facecam" ? "bottom" : "top",
    }));
    if (mode.startsWith("gaming_") && captionConfig.position_preset === "lower_third" && captionConfig.y_pct === null) {
      setCaptionConfig((prev) => ({ ...prev, position_preset: "seam", y_pct: cropConfig.split_ratio }));
    }
  };

  const handleApplyAndRerender = async () => {
    setSaving(true);
    setError("");
    try {
      const { job_id: jobId } = await projectsApi.rerender(clip.id, {
        crop_config: cropConfig,
        caption_config: captionConfig,
        custom_words: words,
        subtitle_style: captionConfig.position_preset,
        subtitle_font: captionConfig.font,
      });
      watchJob(jobId, "render", clip.project_id);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start re-render.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
      onClick={onClose}
    >
      <div
        className="flex max-h-[92vh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl border border-ink-700 bg-ink-900 shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-ink-800 px-4 py-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-semibold uppercase tracking-wider text-zinc-400">
              Framing Mode:
            </span>
            {MODE_CHOICES.map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => handleModeSwitch(opt.id)}
                className={`rounded-lg border px-2.5 py-1 text-xs transition ${
                  cropConfig.mode === opt.id
                    ? "border-emerald-500 bg-emerald-950/50 text-emerald-300"
                    : "border-ink-700 bg-ink-850 text-zinc-400 hover:text-zinc-200"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1.5 text-zinc-400 hover:bg-ink-800 hover:text-zinc-100"
            aria-label="Close clip studio"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto p-4">
          {error && (
            <p className="mb-3 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-300">
              {error}
            </p>
          )}
          {loading ? (
            <div className="flex h-64 items-center justify-center gap-2 text-sm text-zinc-400">
              <Loader2 className="h-5 w-5 animate-spin text-emerald-400" />
              Loading clip framing &amp; subtitles...
            </div>
          ) : (
            <DemoStudioPanel
              cropConfig={cropConfig}
              captionConfig={captionConfig}
              outputFormat={clip.output_format || "9:16"}
              source={source}
              onChangeCrop={setCropConfig}
              onChangeCaption={setCaptionConfig}
              clipTitle={clip.title}
              initialAtSeconds={startSeconds}
              words={words}
              onChangeWords={setWords}
              saving={saving}
              onApplyClipEdit={() => void handleApplyAndRerender()}
            />
          )}
        </div>
      </div>
    </div>
  );
}
