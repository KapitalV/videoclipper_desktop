import { useCallback, useEffect, useRef, useState } from "react";
import { Check, FileVideo, Link2, Loader2, Monitor, Smartphone, Square, Upload } from "lucide-react";
import { getCurrentWebview } from "@tauri-apps/api/webview";
import { open } from "@tauri-apps/plugin-dialog";

import { ApiError, projectsApi } from "../../lib/api";
import type { OutputFormat } from "../../types";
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
