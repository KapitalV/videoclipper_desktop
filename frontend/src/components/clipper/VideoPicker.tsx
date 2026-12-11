import { useCallback, useEffect, useRef, useState } from "react";
import { Check, FileVideo, Link2, Loader2, Monitor, SlidersHorizontal, Smartphone, Square, Upload } from "lucide-react";
import { getCurrentWebview } from "@tauri-apps/api/webview";
import { open } from "@tauri-apps/plugin-dialog";

import { ApiError, projectsApi } from "../../lib/api";
import type { CropMode, OutputFormat } from "../../types";
import { useAppStore } from "../../stores/useAppStore";

const VIDEO_EXTENSIONS = ["mp4", "mov", "mkv", "webm", "avi", "m4v"];

type SourceTab = "file" | "url";

const FORMAT_OPTIONS: Array<{
  id: OutputFormat;
  label: string;
  detail: string;
  resolution: string;
  icon: typeof Smartphone;
}> = [
  { id: "9:16", label: "Shorts · Reels · TikTok", detail: "Vertical", resolution: "1080 × 1920", icon: Smartphone },
  { id: "1:1", label: "Feed posts", detail: "Square", resolution: "1080 × 1080", icon: Square },
  { id: "16:9", label: "YouTube · Landscape", detail: "Wide", resolution: "1920 × 1080", icon: Monitor },
];

const FRAMING_MODES: Array<{ id: CropMode; label: string; desc: string }> = [
  { id: "auto", label: "Auto Face Track", desc: "AI follows speaking faces" },
  { id: "center", label: "Center Alignment (No Facecam)", desc: "Focus strictly center, ignores corner cams" },
  { id: "gaming_top_facecam", label: "Top Facecam + Gameplay", desc: "Webcam top half + zoomed-out 16:9 gameplay" },
  { id: "gaming_bottom_facecam", label: "Bottom Facecam + Gameplay", desc: "Zoomed-out 16:9 gameplay + webcam bottom" },
];

export default function VideoPicker() {
  const [tab, setTab] = useState<SourceTab>("file");
  const [urlValue, setUrlValue] = useState("");
  const [filePath, setFilePath] = useState("");
  const [outputFormat, setOutputFormat] = useState<OutputFormat>("9:16");
  const [rightsConfirmed, setRightsConfirmed] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [dragging, setDragging] = useState(false);
  const dragDepth = useRef(0);

  const watchJob = useAppStore((state) => state.watchJob);
  const setCurrentProject = useAppStore((state) => state.setCurrentProject);
  const setCurrentSource = useAppStore((state) => state.setCurrentSource);
  const setCurrentOutputFormat = useAppStore((state) => state.setCurrentOutputFormat);
  const setClips = useAppStore((state) => state.setClips);
  const setView = useAppStore((state) => state.setView);
  const advancedFramingEnabled = useAppStore((state) => state.advancedFramingEnabled);
  const setAdvancedFramingEnabled = useAppStore((state) => state.setAdvancedFramingEnabled);
  const setDraftSource = useAppStore((state) => state.setDraftSource);
  const draftCropConfig = useAppStore((state) => state.draftCropConfig);
  const setDraftCropConfig = useAppStore((state) => state.setDraftCropConfig);
  const draftCaptionConfig = useAppStore((state) => state.draftCaptionConfig);
  const setDraftCaptionConfig = useAppStore((state) => state.setDraftCaptionConfig);

  useEffect(() => {
    const val = tab === "url" ? urlValue.trim() : filePath;
    setDraftSource(val ? { type: tab, value: val } : null);
  }, [tab, urlValue, filePath, setDraftSource]);

  useEffect(() => {
    setCurrentOutputFormat(outputFormat);
  }, [outputFormat, setCurrentOutputFormat]);

  useEffect(() => {
    let disposed = false;
    let unlisten: (() => void) | null = null;

    try {
      const webview = getCurrentWebview();
      void webview
        ?.onDragDropEvent((event) => {
          if (disposed) return;
          if (event.payload.type === "enter" || event.payload.type === "over") {
            dragDepth.current = 1;
            setDragging(true);
          } else if (event.payload.type === "drop") {
            setDragging(false);
            const paths = (event.payload.paths ?? [])
              .filter((path) => VIDEO_EXTENSIONS.includes(path.split(".").pop()?.toLowerCase() ?? ""))
              .filter((path) => !path.startsWith("http"));
            if (paths.length > 0) {
              setTab("file");
              setFilePath(paths[0]);
              setError("");
            }
          } else {
            setDragging(false);
          }
        })
        ?.then((dispose) => {
          if (disposed) dispose();
          else unlisten = dispose;
        })
        ?.catch(() => undefined);
    } catch {
      // Plain-browser development does not expose Tauri drag/drop events.
    }

    return () => {
      disposed = true;
      unlisten?.();
    };
  }, []);

  const pickFile = useCallback(async () => {
    try {
      const selected = await open({
        multiple: false,
        title: "Choose a video",
        filters: [{ name: "Video", extensions: VIDEO_EXTENSIONS }],
      });
      if (typeof selected === "string") {
        setFilePath(selected);
        setError("");
      }
    } catch {
      const input = document.createElement("input");
      input.type = "file";
      input.accept = "video/*";
      input.onchange = () => {
        const selected = input.files?.[0];
        const browserPath = selected && "path" in selected ? String(selected.path) : "";
        if (browserPath) {
          setFilePath(browserPath);
          setError("");
        } else if (selected) {
          setError("Open the desktop app to process local files. Browser mode cannot access the full file path.");
        }
      };
      input.click();
    }
  }, []);

  const submit = useCallback(async () => {
    setError("");
    const isUrl = tab === "url";
    const value = isUrl ? urlValue.trim() : filePath;
    if (!value) {
      setError(isUrl ? "Paste a YouTube or Twitch URL." : "Choose a video file first.");
      return;
    }
    if (!rightsConfirmed) {
      setError("Confirm that you have permission to process this content.");
      return;
    }

    setSubmitting(true);
    try {
      const { project_id: projectId, job_id: jobId } = await projectsApi.create({
        source_type: isUrl ? "url" : "file",
        source_value: value,
        output_format: outputFormat,
        ...(advancedFramingEnabled
          ? {
              crop_config: draftCropConfig,
              caption_config: draftCaptionConfig,
              subtitle_font: draftCaptionConfig.font,
              subtitle_style: draftCaptionConfig.position_preset,
            }
          : {}),
      });
      setCurrentProject(projectId);
      setCurrentSource({ type: isUrl ? "url" : "file", value });
      setCurrentOutputFormat(outputFormat);
      setClips([]);
      watchJob(jobId, "pipeline", projectId);
      setView("clipper");
    } catch (err) {
      if (err instanceof ApiError && err.code === "VALID_LICENSE_REQUIRED") {
        setError("A valid license is required to process videos.");
      } else {
        setError(err instanceof Error ? err.message : "Failed to start the pipeline.");
      }
    } finally {
      setSubmitting(false);
    }
  }, [
    tab,
    urlValue,
    filePath,
    outputFormat,
    rightsConfirmed,
    advancedFramingEnabled,
    draftCropConfig,
    draftCaptionConfig,
    watchJob,
    setCurrentProject,
    setCurrentSource,
    setCurrentOutputFormat,
    setClips,
    setView,
  ]);

  const sourceReady = tab === "file" ? Boolean(filePath) : Boolean(urlValue.trim());

  return (
    <section className="clipper-setup mx-auto w-full max-w-5xl rounded-2xl border border-emerald-950 bg-[#090e0c] shadow-2xl shadow-black/30">
      <div className="flex border-b border-zinc-800 px-6">
        <button
          className={`clipper-tab ${tab === "file" ? "clipper-tab-active" : ""}`}
          onClick={() => setTab("file")}
        >
          <Upload className="h-4 w-4" /> Upload file
        </button>
        <button
          className={`clipper-tab ${tab === "url" ? "clipper-tab-active" : ""}`}
          onClick={() => setTab("url")}
        >
          <Link2 className="h-4 w-4" /> Video URL
        </button>
      </div>

      <div className="space-y-7 p-6">
        {tab === "file" ? (
          <div
            role="button"
            tabIndex={0}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") void pickFile();
            }}
            onClick={() => void pickFile()}
            onDragOver={(event) => {
              event.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(event) => {
              event.preventDefault();
              setDragging(false);
              const file = event.dataTransfer.files?.[0];
              if (file && "path" in file && typeof file.path === "string") {
                setFilePath(file.path);
                setError("");
              }
            }}
            className={`clipper-drop-zone ${dragging ? "clipper-drop-zone-active" : ""}`}
          >
            <span className="clipper-upload-icon">
              {filePath ? <Check className="h-7 w-7" /> : <Upload className="h-7 w-7" />}
            </span>
            <div>
              <p className="text-base font-medium text-zinc-100">
                {filePath ? "Video selected" : "Click to upload or drag and drop"}
              </p>
              <p className="mt-2 font-mono text-[11px] uppercase tracking-[0.18em] text-zinc-500">
                MP4, MOV, MKV, WEBM
              </p>
            </div>
            {filePath && (
              <p className="max-w-[90%] truncate rounded-md border border-emerald-900/70 bg-emerald-950/40 px-3 py-1.5 font-mono text-xs text-emerald-300" title={filePath}>
                {filePath.split(/[\\/]/).pop()}
              </p>
            )}
          </div>
        ) : (
          <div className="clipper-url-zone">
            <Link2 className="h-7 w-7 text-emerald-400" />
            <div className="w-full max-w-2xl">
              <label className="mb-2 block font-mono text-[11px] uppercase tracking-[0.16em] text-zinc-500">
                YouTube or Twitch video URL
              </label>
              <input
                className="clipper-url-input"
                placeholder="https://www.youtube.com/watch?v=..."
                value={urlValue}
                onChange={(event) => {
                  setUrlValue(event.target.value);
                  setError("");
                }}
                spellCheck={false}
              />
            </div>
          </div>
        )}

        <div>
          <p className="mb-3 text-center font-mono text-[11px] font-semibold uppercase tracking-[0.18em] text-zinc-500">
            Output format
          </p>
          <div className="grid gap-3 sm:grid-cols-3">
            {FORMAT_OPTIONS.map((option) => {
              const Icon = option.icon;
              const selected = outputFormat === option.id;
              return (
                <button
                  key={option.id}
                  type="button"
                  aria-pressed={selected}
                  className={`format-card ${selected ? "format-card-selected" : ""}`}
                  onClick={() => setOutputFormat(option.id)}
                >
                  <Icon className={`h-8 w-8 ${selected ? "text-emerald-400" : "text-zinc-600"}`} strokeWidth={1.5} />
                  <span className="font-mono text-base text-zinc-100">{option.id}</span>
                  <span className="text-xs text-zinc-400">{option.label}</span>
                  <span className="font-mono text-[10px] uppercase tracking-wider text-zinc-600">
                    {option.detail} · {option.resolution}
                  </span>
                </button>
              );
            })}
          </div>
        </div>

        {/* Advanced Framing & Trending Caption Studio */}
        <div className="rounded-xl border border-zinc-800 bg-black/25 p-3">
          <label className="flex cursor-pointer items-center justify-between gap-2 text-xs font-medium text-zinc-200">
            <span className="inline-flex items-center gap-2">
              <SlidersHorizontal className="h-4 w-4 text-emerald-400" />
              Enable Advanced Option (Framing &amp; Caption Studio)
            </span>
            <input
              type="checkbox"
              checked={advancedFramingEnabled}
              onChange={(event) => {
                const enabled = event.target.checked;
                setAdvancedFramingEnabled(enabled);
                if (enabled && draftCropConfig.mode === "auto") {
                  setDraftCropConfig((prev) => ({
                    ...prev,
                    mode: "gaming_top_facecam",
                    facecam_position: "top",
                  }));
                  setDraftCaptionConfig((prev) =>
                    prev.position_preset === "lower_third" && prev.y_pct === null
                      ? { ...prev, position_preset: "seam", y_pct: draftCropConfig.split_ratio }
                      : prev,
                  );
                }
              }}
              className="h-4 w-4 cursor-pointer accent-emerald-500"
            />
          </label>

          {advancedFramingEnabled && (
            <div className="mt-3 grid gap-1.5 sm:grid-cols-2" role="radiogroup" aria-label="Framing mode">
              {FRAMING_MODES.map((mode) => {
                const selected = draftCropConfig.mode === mode.id;
                return (
                  <label
                    key={mode.id}
                    className={`flex cursor-pointer items-start gap-2 rounded-lg border px-2.5 py-2 text-left transition ${
                      selected
                        ? "border-emerald-500 bg-emerald-950/35 text-zinc-100"
                        : "border-zinc-800 bg-black/30 text-zinc-400 hover:border-zinc-700"
                    }`}
                  >
                    <input
                      type="radio"
                      name="framing-mode"
                      value={mode.id}
                      checked={selected}
                      onChange={() => {
                        setDraftCropConfig((prev) => ({
                          ...prev,
                          mode: mode.id,
                          facecam_position: mode.id === "gaming_bottom_facecam" ? "bottom" : "top",
                        }));
                        if (mode.id.startsWith("gaming_")) {
                          setDraftCaptionConfig((prev) =>
                            prev.position_preset === "lower_third" && prev.y_pct === null
                              ? { ...prev, position_preset: "seam", y_pct: draftCropConfig.split_ratio }
                              : prev,
                          );
                        } else if (draftCaptionConfig.position_preset === "seam") {
                          setDraftCaptionConfig((prev) => ({
                            ...prev,
                            position_preset: "lower_third",
                            y_pct: null,
                          }));
                        }
                      }}
                      className="mt-0.5 h-3.5 w-3.5 shrink-0 accent-emerald-500"
                    />
                    <span className="min-w-0">
                      <span className="block text-xs font-medium leading-tight">{mode.label}</span>
                      <span className="mt-0.5 block text-[10px] leading-tight text-zinc-500">{mode.desc}</span>
                    </span>
                  </label>
                );
              })}
            </div>
          )}
        </div>

        <label className="rights-confirmation">
          <input
            type="checkbox"
            checked={rightsConfirmed}
            onChange={(event) => setRightsConfirmed(event.target.checked)}
          />
          <span>
            I confirm I own this content or have permission to process it. I accept responsibility for submitted media.
          </span>
        </label>

        {error && <p className="rounded-lg border border-red-500/25 bg-red-500/10 px-3 py-2 text-sm text-red-300">{error}</p>}

        <button
          className="generate-clips-button"
          onClick={() => void submit()}
          disabled={submitting || !sourceReady || !rightsConfirmed}
        >
          {submitting ? <Loader2 className="h-4 w-4 animate-spin" /> : <FileVideo className="h-4 w-4" />}
          {submitting ? "Starting analysis..." : "Generate clips"}
        </button>
      </div>
    </section>
  );
}
