import { useEffect, useMemo, useRef, useState, type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent } from "react";
import {
  Captions,
  Check,
  Crop,
  Crosshair,
  Loader2,
  MoveVertical,
  RefreshCw,
  RotateCcw,
  Sparkles,
  Type,
  Wand2,
  X,
} from "lucide-react";
import { sourceApi } from "../../lib/api";
import {
  CAPTION_FONT_OPTIONS,
  CAPTION_PRESETS,
  type CaptionConfig,
  type CaptionPositionPreset,
  type CropConfig,
  type NormalizedRegion,
  type OutputFormat,
  type RegionFit,
  type WordTimestamp,
} from "../../types";

type ResizeHandle = "move" | "nw" | "n" | "ne" | "e" | "se" | "s" | "sw" | "w";

export interface DemoStudioPanelProps {
  cropConfig: CropConfig;
  captionConfig: CaptionConfig;
  outputFormat: OutputFormat;
  source?: { type: "file" | "url"; value: string } | null;
  onChangeCrop: (next: CropConfig) => void;
  onChangeCaption: (next: CaptionConfig) => void;
  /** Clip-edit mode props */
  clipTitle?: string;
  initialAtSeconds?: number;
  words?: WordTimestamp[];
  onChangeWords?: (next: WordTimestamp[]) => void;
  saving?: boolean;
  onApplyClipEdit?: () => void;
  onClose?: () => void;
}

const FORMAT_ASPECT: Record<OutputFormat, number> = {
  "9:16": 9 / 16,
  "1:1": 1,
  "16:9": 16 / 9,
};

const BASE_SWATCHES = ["#FFFFFF", "#F4F4F5", "#FFE600", "#00E5FF"];
const HIGHLIGHT_SWATCHES = ["#FFD700", "#39FF14", "#00E5FF", "#FF2E54", "#FF6BFF"];
const OUTLINE_SWATCHES = ["#000000", "#111114", "#1E293B", "#FFFFFF"];

const FIT_OPTIONS: Array<{ value: RegionFit; label: string }> = [
  { value: "contain_blur", label: "Zoom 16:9 (Blur BG)" },
  { value: "contain_black", label: "Zoom 16:9 (Black BG)" },
  { value: "cover", label: "Fill Crop" },
  { value: "stretch", label: "Stretch Fit" },
];

function clampRegion(r: NormalizedRegion): NormalizedRegion {
  const w = Math.max(0.08, Math.min(1, Number.isFinite(r.w) ? r.w : 0.5));
  const h = Math.max(0.08, Math.min(1, Number.isFinite(r.h) ? r.h : 0.5));
  const x = Math.max(0, Math.min(1 - w, Number.isFinite(r.x) ? r.x : 0));
  const y = Math.max(0, Math.min(1 - h, Number.isFinite(r.y) ? r.y : 0));
  return { ...r, x: round4(x), y: round4(y), w: round4(w), h: round4(h) };
}

function round4(n: number): number {
  return Math.round(n * 10000) / 10000;
}

export function groupWordsIntoLines(words: WordTimestamp[], maxWords = 4): WordTimestamp[][] {
  const limit = Math.max(1, Math.min(6, maxWords || 4));
  const lines: WordTimestamp[][] = [];
  let current: WordTimestamp[] = [];
  for (const w of words) {
    if (!w.word.trim()) continue;
    current.push(w);
    const endsPunct = /[.,!?;:]$/.test(w.word.trim());
    if (current.length >= limit || (endsPunct && current.length >= Math.min(2, limit))) {
      lines.push(current);
      current = [];
    }
  }
  if (current.length) lines.push(current);
  return lines;
}

/** Redistribute [lineStart, lineEnd] timings across edited tokens so karaoke pop stays synced. */
export function reconcileEditedLineWords(
  originalLine: WordTimestamp[],
  editedText: string,
): WordTimestamp[] {
  const tokens = editedText
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  if (!originalLine.length) return [];
  const start = originalLine[0].start;
  const end = Math.max(start + 0.08, originalLine[originalLine.length - 1].end);
  if (!tokens.length) return [];
  if (tokens.length === originalLine.length) {
    return originalLine.map((w, idx) => ({ ...w, word: tokens[idx] }));
  }
  const step = (end - start) / tokens.length;
  return tokens.map((token, idx) => ({
    word: token,
    start: Math.round((start + idx * step) * 1000) / 1000,
    end: Math.round((start + (idx + 1) * step) * 1000) / 1000,
    probability: 1,
  }));
}

function resolveDefaultYPct(cfg: CaptionConfig): number {
  if (cfg.y_pct !== null && cfg.y_pct !== undefined) return cfg.y_pct;
  switch (cfg.position_preset) {
    case "top":
      return 0.14;
    case "center":
      return 0.5;
    case "seam":
      return 0.5;
    default:
      return 0.84;
  }
}

interface DraggableBoxProps {
  region: NormalizedRegion;
  label: string;
  accentClass: string;
  badgeBgClass: string;
  containerRef: React.RefObject<HTMLDivElement | null>;
  onChange: (next: NormalizedRegion) => void;
}

const HANDLES: Array<Exclude<ResizeHandle, "move">> = ["nw", "n", "ne", "e", "se", "s", "sw", "w"];

const HANDLE_STYLE: Record<Exclude<ResizeHandle, "move">, string> = {
  nw: "-left-1.5 -top-1.5 cursor-nwse-resize",
  n: "left-1/2 -top-1.5 -translate-x-1/2 cursor-ns-resize",
  ne: "-right-1.5 -top-1.5 cursor-nesw-resize",
  e: "-right-1.5 top-1/2 -translate-y-1/2 cursor-ew-resize",
  se: "-right-1.5 -bottom-1.5 cursor-nwse-resize",
  s: "left-1/2 -bottom-1.5 -translate-x-1/2 cursor-ns-resize",
  sw: "-left-1.5 -bottom-1.5 cursor-nesw-resize",
  w: "-left-1.5 top-1/2 -translate-y-1/2 cursor-ew-resize",
};

function DraggableCropBox({
  region,
  label,
  accentClass,
  badgeBgClass,
  containerRef,
  onChange,
}: DraggableBoxProps) {
  const startDrag = (handle: ResizeHandle) => (event: ReactPointerEvent | ReactMouseEvent) => {
    event.preventDefault();
    event.stopPropagation();
    const host = containerRef.current;
    if (!host) return;
    const rect = host.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;

    const originX = event.clientX;
    const originY = event.clientY;
    const initial = { ...region };

    const onMove = (moveEvt: PointerEvent) => {
      const dx = (moveEvt.clientX - originX) / rect.width;
      const dy = (moveEvt.clientY - originY) / rect.height;
      let { x, y, w, h } = initial;

      if (handle === "move") {
        x = Math.max(0, Math.min(1 - w, x + dx));
        y = Math.max(0, Math.min(1 - h, y + dy));
      } else {
        if (handle.includes("e")) {
          w = Math.max(0.08, Math.min(1 - x, w + dx));
        }
        if (handle.includes("s")) {
          h = Math.max(0.08, Math.min(1 - y, h + dy));
        }
        if (handle.includes("w")) {
          const right = x + w;
          const nextX = Math.max(0, Math.min(right - 0.08, x + dx));
          x = nextX;
          w = right - nextX;
        }
        if (handle.includes("n")) {
          const bottom = y + h;
          const nextY = Math.max(0, Math.min(bottom - 0.08, y + dy));
          y = nextY;
          h = bottom - nextY;
        }
      }
      onChange(clampRegion({ ...initial, x, y, w, h }));
    };

    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  };

  return (
    <div
      role="region"
      aria-label={label}
      onPointerDown={startDrag("move")}
      style={{
        left: `${region.x * 100}%`,
        top: `${region.y * 100}%`,
        width: `${region.w * 100}%`,
        height: `${region.h * 100}%`,
      }}
      className={`absolute cursor-move select-none border-2 ${accentClass} transition-none`}
    >
      <span
        className={`pointer-events-none absolute left-1 top-1 rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-black shadow ${badgeBgClass}`}
      >
        {label}
      </span>
      {HANDLES.map((handle) => (
        <div
          key={handle}
          onPointerDown={startDrag(handle)}
          className={`absolute h-3 w-3 rounded-sm border border-black bg-white shadow ${HANDLE_STYLE[handle]}`}
        />
      ))}
    </div>
  );
}

interface ZonePreviewProps {
  region: NormalizedRegion;
  sourceAspect: number;
  zoneAspect: number;
  imageDataUrl: string | null;
  demoVariant: "facecam" | "gameplay" | "center";
}

function MockSourceArt({ variant }: { variant: "scene" | "facecam" | "gameplay" }) {
  return (
    <div className="relative h-full w-full overflow-hidden bg-gradient-to-br from-slate-900 via-zinc-900 to-emerald-950/70">
      <div
        className="absolute inset-0 opacity-30"
        style={{
          backgroundImage:
            "linear-gradient(to right, rgba(34,197,94,0.25) 1px, transparent 1px), linear-gradient(to bottom, rgba(34,197,94,0.25) 1px, transparent 1px)",
          backgroundSize: "10% 17.77%",
        }}
      />
      {(variant === "scene" || variant === "gameplay") && (
        <div className="absolute inset-0 flex items-center justify-center">
          <div className="flex flex-col items-center gap-1 rounded-xl border border-cyan-500/30 bg-black/45 px-4 py-2 text-center backdrop-blur-sm">
            <span className="text-[11px] font-semibold uppercase tracking-widest text-cyan-300">
              16:9 Gameplay Arena
            </span>
            <span className="text-[10px] text-zinc-400">Drag &amp; stretch boxes on left canvas</span>
          </div>
        </div>
      )}
      {variant === "scene" && (
        <div className="absolute bottom-[5%] left-[3%] flex h-[32%] w-[26%] items-center justify-center rounded-lg border border-emerald-400/60 bg-gradient-to-br from-emerald-900/90 to-zinc-900 shadow-lg">
          <div className="text-center">
            <div className="mx-auto mb-1 h-5 w-5 rounded-full bg-emerald-400/80" />
            <span className="text-[9px] font-bold uppercase tracking-wider text-emerald-200">
              Webcam
            </span>
          </div>
        </div>
      )}
      {variant === "facecam" && (
        <div className="flex h-full w-full items-center justify-center bg-gradient-to-br from-emerald-950 to-zinc-900">
          <div className="text-center">
            <div className="mx-auto mb-1 h-9 w-9 rounded-full border-2 border-emerald-400/70 bg-emerald-500/25" />
            <span className="text-[10px] font-semibold uppercase tracking-wider text-emerald-300">
              Facecam Half
            </span>
          </div>
        </div>
      )}
    </div>
  );
}

function OutputZonePreview({
  region,
  sourceAspect,
  zoneAspect,
  imageDataUrl,
  demoVariant,
}: ZonePreviewProps) {
  const cropAspect = Math.max(0.1, (region.w * sourceAspect) / Math.max(0.05, region.h));

  const renderCroppedSurface = (blurredBg = false) => (
    <div
      className={`relative overflow-hidden ${blurredBg ? "blur-md scale-110 opacity-75" : ""}`}
      style={
        blurredBg
          ? cropAspect > zoneAspect
            ? { position: "absolute", left: "50%", top: 0, height: "100%", width: `${(cropAspect / zoneAspect) * 100}%`, transform: "translateX(-50%)" }
            : { position: "absolute", left: 0, top: "50%", width: "100%", height: `${(zoneAspect / cropAspect) * 100}%`, transform: "translateY(-50%)" }
          : region.fit === "stretch"
            ? { width: "100%", height: "100%", position: "relative" }
            : region.fit === "cover"
              ? cropAspect > zoneAspect
                ? { position: "absolute", left: "50%", top: 0, height: "100%", width: `${(cropAspect / zoneAspect) * 100}%`, transform: "translateX(-50%)" }
                : { position: "absolute", left: 0, top: "50%", width: "100%", height: `${(zoneAspect / cropAspect) * 100}%`, transform: "translateY(-50%)" }
              : cropAspect > zoneAspect
                ? { width: "100%", aspectRatio: `${cropAspect}`, position: "relative" }
                : { height: "100%", aspectRatio: `${cropAspect}`, position: "relative" }
      }
    >
      {imageDataUrl ? (
        <img
          src={imageDataUrl}
          alt=""
          draggable={false}
          style={{
            position: "absolute",
            maxWidth: "none",
            maxHeight: "none",
            width: `${100 / Math.max(0.08, region.w)}%`,
            height: `${100 / Math.max(0.08, region.h)}%`,
            left: `${-(region.x / Math.max(0.08, region.w)) * 100}%`,
            top: `${-(region.y / Math.max(0.08, region.h)) * 100}%`,
          }}
        />
      ) : (
        <MockSourceArt variant={demoVariant === "facecam" ? "facecam" : "gameplay"} />
      )}
    </div>
  );

  return (
    <div className="relative flex h-full w-full items-center justify-center overflow-hidden bg-black">
      {region.fit === "contain_blur" && renderCroppedSurface(true)}
      {renderCroppedSurface(false)}
    </div>
  );
}

export function DemoStudioPanel({
  cropConfig,
  captionConfig,
  outputFormat,
  source,
  onChangeCrop,
  onChangeCaption,
  clipTitle,
  initialAtSeconds = 5,
  words,
  onChangeWords,
  saving = false,
  onApplyClipEdit,
  onClose,
}: DemoStudioPanelProps) {
  const [studioTab, setStudioTab] = useState<"crop" | "captions">(
    cropConfig.mode === "auto" ? "captions" : "crop",
  );
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [sourceDims, setSourceDims] = useState<{ w: number; h: number; duration: number }>({
    w: 1920,
    h: 1080,
    duration: 60,
  });
  const [seekSeconds, setSeekSeconds] = useState<number>(initialAtSeconds);
  const [loadingFrame, setLoadingFrame] = useState(false);
  const [detectingCam, setDetectingCam] = useState(false);
  const [frameError, setFrameError] = useState("");
  const [demoSampleText, setDemoSampleText] = useState("INSANE CLUTCH WIN HERE!");

  const sourceCanvasRef = useRef<HTMLDivElement | null>(null);
  const outputCanvasRef = useRef<HTMLDivElement | null>(null);

  const sourceAspect = sourceDims.w / Math.max(1, sourceDims.h);
  const outAspect = FORMAT_ASPECT[outputFormat];

  const loadPreviewFrame = async (atSec: number) => {
    if (!source?.value?.trim()) {
      setPreviewUrl(null);
      setFrameError("");
      return;
    }
    setLoadingFrame(true);
    setFrameError("");
    try {
      const res = await sourceApi.previewFrame({
        source_type: source.type,
        source_value: source.value,
        at_seconds: atSec,
      });
      setPreviewUrl(res.image_data_url);
      setSourceDims({ w: res.width, h: res.height, duration: res.duration || 60 });
    } catch (err) {
      setFrameError(err instanceof Error ? err.message : "Could not load preview frame.");
    } finally {
      setLoadingFrame(false);
    }
  };

  useEffect(() => {
    setSeekSeconds(initialAtSeconds);
    void loadPreviewFrame(initialAtSeconds);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [source?.type, source?.value, initialAtSeconds]);

  const handleAutoDetectFacecam = async () => {
    if (!previewUrl) return;
    setDetectingCam(true);
    try {
      const { facecam } = await sourceApi.detectFacecam(previewUrl);
      if (facecam) {
        onChangeCrop({ ...cropConfig, facecam: clampRegion(facecam) });
      }
    } finally {
      setDetectingCam(false);
    }
  };

  const applyPreset = (presetId: (typeof CAPTION_PRESETS)[number]["id"]) => {
    const found = CAPTION_PRESETS.find((item) => item.id === presetId);
    if (!found) return;
    onChangeCaption({
      ...captionConfig,
      ...found.config,
      preset: found.id,
      enabled: true,
    });
  };

  const setCaptionField = <K extends keyof CaptionConfig>(key: K, value: CaptionConfig[K]) => {
    onChangeCaption({
      ...captionConfig,
      preset: "custom",
      [key]: value,
    });
  };

  const handlePositionPreset = (preset: Exclude<CaptionPositionPreset, "custom">) => {
    const yMap: Record<Exclude<CaptionPositionPreset, "custom">, number> = {
      top: 0.14,
      center: 0.5,
      seam: cropConfig.mode.startsWith("gaming_") ? cropConfig.split_ratio : 0.5,
      lower_third: 0.84,
    };
    onChangeCaption({
      ...captionConfig,
      position_preset: preset,
      y_pct: yMap[preset],
    });
  };

  const startCaptionDrag = (event: ReactPointerEvent) => {
    event.preventDefault();
    const box = outputCanvasRef.current;
    if (!box) return;
    const rect = box.getBoundingClientRect();
    const updateFromClientY = (clientY: number) => {
      const pct = Math.max(0.08, Math.min(0.92, (clientY - rect.top) / rect.height));
      onChangeCaption({
        ...captionConfig,
        position_preset: "custom",
        y_pct: Math.round(pct * 1000) / 1000,
      });
    };
    updateFromClientY(event.clientY);
    const onMove = (ev: PointerEvent) => updateFromClientY(ev.clientY);
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  };

  const yPct = resolveDefaultYPct(captionConfig);
  const sampleWords = useMemo(() => {
    if (words && words.length > 0) {
      const lines = groupWordsIntoLines(words, captionConfig.words_per_line);
      return (lines[0] || words.slice(0, captionConfig.words_per_line)).map((w) => w.word);
    }
    const tokens = demoSampleText.trim().split(/\s+/).filter(Boolean);
    return (tokens.length ? tokens : ["INSANE", "CLUTCH"]).slice(0, captionConfig.words_per_line);
  }, [words, demoSampleText, captionConfig.words_per_line]);

  const editableLines = useMemo(
    () => (words ? groupWordsIntoLines(words, captionConfig.words_per_line) : []),
    [words, captionConfig.words_per_line],
  );

  const handleLineTextEdit = (lineIndex: number, nextText: string) => {
    if (!words || !onChangeWords) return;
    const currentLines = groupWordsIntoLines(words, captionConfig.words_per_line);
    const targetLine = currentLines[lineIndex];
    if (!targetLine) return;
    const updatedLine = reconcileEditedLineWords(targetLine, nextText);
    const nextAll: WordTimestamp[] = [];
    currentLines.forEach((line, idx) => {
      if (idx === lineIndex) {
        nextAll.push(...updatedLine);
      } else {
        nextAll.push(...line);
      }
    });
    onChangeWords(nextAll);
  };

  const isGamingSplit =
    cropConfig.mode === "gaming_top_facecam" || cropConfig.mode === "gaming_bottom_facecam";
  const isCenterMode = cropConfig.mode === "center";
  const topIsFacecam = cropConfig.mode !== "gaming_bottom_facecam";

  return (
    <section
      aria-label="Demo Studio Panel"
      className="panel flex flex-col gap-4 border-emerald-900/50 bg-ink-900/95 p-4"
    >
      {/* Studio Window Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-ink-800 pb-3">
        <div className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-emerald-500/40 bg-emerald-950/60 text-emerald-400">
            <Sparkles className="h-4 w-4" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-sm font-semibold text-zinc-100">Demo Studio Panel</h2>
              <span className="rounded-full border border-emerald-700/60 bg-emerald-950/70 px-2 py-0.5 text-[10px] font-medium text-emerald-300">
                {previewUrl ? "Live Source" : "Demo Mode"}
              </span>
            </div>
            <p className="text-[11px] text-zinc-400">
              {clipTitle
                ? `Editing: ${clipTitle}`
                : "Drag & stretch crop areas and customize YouTube trending captions live"}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setStudioTab("crop")}
            className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition ${
              studioTab === "crop"
                ? "bg-emerald-500/20 text-emerald-300 ring-1 ring-emerald-500/50"
                : "bg-ink-850 text-zinc-400 hover:text-zinc-200"
            }`}
          >
            <Crop className="h-3.5 w-3.5" />
            Framing &amp; Crop
          </button>
          <button
            type="button"
            onClick={() => setStudioTab("captions")}
            className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition ${
              studioTab === "captions"
                ? "bg-emerald-500/20 text-emerald-300 ring-1 ring-emerald-500/50"
                : "bg-ink-850 text-zinc-400 hover:text-zinc-200"
            }`}
          >
            <Captions className="h-3.5 w-3.5" />
            Captions &amp; Style
          </button>
          {onClose && (
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-ink-700 bg-ink-850 p-1.5 text-zinc-400 hover:text-zinc-100"
              aria-label="Close Demo Studio Panel"
            >
              <X className="h-4 w-4" />
            </button>
          )}
        </div>
      </div>

      {/* Main Workspace: Interactive Canvases + Controls */}
      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_220px]">
        {/* Left: Source Canvas + Active Tab Controls */}
        <div className="flex flex-col gap-3">
          {/* Interactive Source Frame Canvas */}
          <div>
            <div className="mb-1.5 flex items-center justify-between text-xs text-zinc-400">
              <span>
                Source Frame ({sourceDims.w}×{sourceDims.h})
                {loadingFrame ? " · loading frame…" : ""}
              </span>
              {source?.value && (
                <div className="flex items-center gap-2">
                  <input
                    type="range"
                    min={0}
                    max={Math.max(10, Math.floor(sourceDims.duration || 60))}
                    value={seekSeconds}
                    onChange={(e) => setSeekSeconds(Number(e.target.value))}
                    onMouseUp={() => void loadPreviewFrame(seekSeconds)}
                    onTouchEnd={() => void loadPreviewFrame(seekSeconds)}
                    className="h-1 w-24 accent-emerald-500"
                    title={`Preview frame at ${seekSeconds}s`}
                  />
                  <button
                    type="button"
                    onClick={() => void loadPreviewFrame(seekSeconds)}
                    className="inline-flex items-center gap-1 rounded border border-ink-700 bg-ink-850 px-2 py-0.5 text-[11px] text-zinc-300 hover:border-emerald-700"
                  >
                    <RefreshCw className={`h-3 w-3 ${loadingFrame ? "animate-spin" : ""}`} />
                    Grab Frame
                  </button>
                </div>
              )}
            </div>

            {frameError && (
              <p className="mb-1.5 text-[11px] text-amber-400">{frameError} (showing Demo Canvas)</p>
            )}

            <div
              ref={sourceCanvasRef}
              className="relative w-full overflow-hidden rounded-xl border border-ink-700 bg-black select-none"
              style={{ aspectRatio: `${sourceAspect}` }}
            >
              {previewUrl ? (
                <img
                  src={previewUrl}
                  alt="Source preview frame"
                  draggable={false}
                  className="h-full w-full object-contain pointer-events-none"
                />
              ) : (
                <MockSourceArt variant="scene" />
              )}

              {isGamingSplit && (
                <>
                  <DraggableCropBox
                    region={cropConfig.gameplay}
                    label="16:9 Gameplay"
                    accentClass="border-cyan-400 bg-cyan-400/10"
                    badgeBgClass="bg-cyan-400"
                    containerRef={sourceCanvasRef}
                    onChange={(next) => onChangeCrop({ ...cropConfig, gameplay: next })}
                  />
                  <DraggableCropBox
                    region={cropConfig.facecam}
                    label="Facecam"
                    accentClass="border-emerald-400 bg-emerald-400/15"
                    badgeBgClass="bg-emerald-400"
                    containerRef={sourceCanvasRef}
                    onChange={(next) => onChangeCrop({ ...cropConfig, facecam: next })}
                  />
                </>
              )}

              {isCenterMode && (
                <>
                  {/* Center reference guide */}
                  <div className="pointer-events-none absolute inset-y-0 left-1/2 w-px -translate-x-1/2 bg-emerald-400/35" />
                  <DraggableCropBox
                    region={cropConfig.center}
                    label="Center Focus (No Facecam)"
                    accentClass="border-emerald-400 bg-emerald-400/12"
                    badgeBgClass="bg-emerald-400"
                    containerRef={sourceCanvasRef}
                    onChange={(next) => onChangeCrop({ ...cropConfig, center: next })}
                  />
                </>
              )}

              {cropConfig.mode === "auto" && (
                <div className="pointer-events-none absolute inset-0 flex items-end justify-center bg-black/25 p-3">
                  <span className="rounded-lg border border-zinc-700 bg-ink-950/90 px-3 py-1.5 text-xs text-zinc-300">
                    Auto Face Tracking active — choose Center Focus or Top/Bottom Facecam for manual crop handles
                  </span>
                </div>
              )}
            </div>
          </div>

          {/* Active Tab Controls */}
          {studioTab === "crop" ? (
            <div className="rounded-xl border border-ink-800 bg-ink-950/60 p-3 text-xs">
              {isGamingSplit && (
                <div className="flex flex-col gap-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-medium text-zinc-200">Facecam Quick Corners</span>
                    <div className="flex flex-wrap gap-1.5">
                      {[
                        { label: "Top-Left", x: 0.02, y: 0.03 },
                        { label: "Top-Right", x: 0.70, y: 0.03 },
                        { label: "Bottom-Left", x: 0.02, y: 0.62 },
                        { label: "Bottom-Right", x: 0.70, y: 0.62 },
                      ].map((corner) => (
                        <button
                          key={corner.label}
                          type="button"
                          onClick={() =>
                            onChangeCrop({
                              ...cropConfig,
                              facecam: clampRegion({ ...cropConfig.facecam, x: corner.x, y: corner.y, w: 0.28, h: 0.34 }),
                            })
                          }
                          className="rounded border border-ink-700 bg-ink-850 px-2 py-1 text-[11px] text-zinc-300 hover:border-emerald-600"
                        >
                          {corner.label}
                        </button>
                      ))}
                      {previewUrl && (
                        <button
                          type="button"
                          disabled={detectingCam}
                          onClick={() => void handleAutoDetectFacecam()}
                          className="inline-flex items-center gap-1 rounded border border-emerald-700/70 bg-emerald-950/50 px-2 py-1 text-[11px] text-emerald-300 hover:bg-emerald-900/50"
                        >
                          {detectingCam ? <Loader2 className="h-3 w-3 animate-spin" /> : <Wand2 className="h-3 w-3" />}
                          Auto-Detect Cam
                        </button>
                      )}
                    </div>
                  </div>

                  <div className="grid gap-3 sm:grid-cols-2">
                    <div>
                      <div className="mb-1 flex justify-between text-[11px] text-zinc-400">
                        <span>Top Zone Height</span>
                        <span>{Math.round(cropConfig.split_ratio * 100)}%</span>
                      </div>
                      <input
                        type="range"
                        min={30}
                        max={70}
                        value={Math.round(cropConfig.split_ratio * 100)}
                        onChange={(e) =>
                          onChangeCrop({ ...cropConfig, split_ratio: Number(e.target.value) / 100 })
                        }
                        className="w-full accent-emerald-500"
                      />
                    </div>
                    <div>
                      <div className="mb-1 flex items-center justify-between text-[11px] text-zinc-400">
                        <span>16:9 Gameplay Fit</span>
                        <button
                          type="button"
                          onClick={() =>
                            onChangeCrop({
                              ...cropConfig,
                              gameplay: { ...cropConfig.gameplay, x: 0, y: 0, w: 1, h: 1 },
                            })
                          }
                          className="text-emerald-400 hover:underline"
                        >
                          Reset Full 16:9
                        </button>
                      </div>
                      <select
                        className="field py-1.5 text-xs"
                        value={cropConfig.gameplay.fit}
                        onChange={(e) =>
                          onChangeCrop({
                            ...cropConfig,
                            gameplay: { ...cropConfig.gameplay, fit: e.target.value as RegionFit },
                          })
                        }
                      >
                        {FIT_OPTIONS.map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-ink-800 pt-2">
                    <div className="flex items-center gap-2">
                      <span className="text-[11px] text-zinc-400">Facecam Fit:</span>
                      <select
                        className="field w-36 py-1 text-xs"
                        value={cropConfig.facecam.fit}
                        onChange={(e) =>
                          onChangeCrop({
                            ...cropConfig,
                            facecam: { ...cropConfig.facecam, fit: e.target.value as RegionFit },
                          })
                        }
                      >
                        <option value="cover">Fill Crop</option>
                        <option value="stretch">Stretch Fit</option>
                        <option value="contain_blur">Fit (Blur BG)</option>
                      </select>
                    </div>
                    <button
                      type="button"
                      onClick={() => {
                        const nextMode =
                          cropConfig.mode === "gaming_top_facecam"
                            ? "gaming_bottom_facecam"
                            : "gaming_top_facecam";
                        onChangeCrop({
                          ...cropConfig,
                          mode: nextMode,
                          facecam_position: nextMode === "gaming_top_facecam" ? "top" : "bottom",
                        });
                      }}
                      className="inline-flex items-center gap-1 rounded-lg border border-ink-700 bg-ink-850 px-2.5 py-1 text-[11px] text-zinc-200 hover:border-emerald-600"
                    >
                      <MoveVertical className="h-3.5 w-3.5 text-emerald-400" />
                      Swap Top / Bottom
                    </button>
                  </div>
                </div>
              )}

              {isCenterMode && (
                <div className="flex flex-col gap-3">
                  <div className="flex items-center justify-between">
                    <span className="inline-flex items-center gap-1.5 font-medium text-emerald-300">
                      <Crosshair className="h-3.5 w-3.5" />
                      Center Focus Lock (Facecam Tracking Disabled)
                    </span>
                    <button
                      type="button"
                      onClick={() =>
                        onChangeCrop({
                          ...cropConfig,
                          center: { x: 0, y: 0, w: 1, h: 1, fit: "cover" },
                        })
                      }
                      className="inline-flex items-center gap-1 rounded border border-ink-700 bg-ink-850 px-2 py-1 text-[11px] text-zinc-300 hover:border-emerald-600"
                    >
                      <RotateCcw className="h-3 w-3" />
                      Reset Dead Center
                    </button>
                  </div>
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div>
                      <div className="mb-1 flex justify-between text-[11px] text-zinc-400">
                        <span>Center Zoom Scale</span>
                        <span>{Math.round(cropConfig.center.w * 100)}% width</span>
                      </div>
                      <input
                        type="range"
                        min={25}
                        max={100}
                        value={Math.round(cropConfig.center.w * 100)}
                        onChange={(e) => {
                          const scale = Number(e.target.value) / 100;
                          onChangeCrop({
                            ...cropConfig,
                            center: clampRegion({
                              ...cropConfig.center,
                              w: scale,
                              h: scale,
                              x: (1 - scale) / 2,
                              y: (1 - scale) / 2,
                            }),
                          });
                        }}
                        className="w-full accent-emerald-500"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-[11px] text-zinc-400">Output Scaling</label>
                      <select
                        className="field py-1.5 text-xs"
                        value={cropConfig.center.fit}
                        onChange={(e) =>
                          onChangeCrop({
                            ...cropConfig,
                            center: { ...cropConfig.center, fit: e.target.value as RegionFit },
                          })
                        }
                      >
                        {FIT_OPTIONS.map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>
                </div>
              )}

              {cropConfig.mode === "auto" && (
                <div className="flex items-center justify-between text-zinc-400">
                  <span>Using AI MediaPipe face tracking. Switch framing mode above Terms to customize crop boxes.</span>
                  <button
                    type="button"
                    onClick={() => setStudioTab("captions")}
                    className="btn-secondary px-2.5 py-1 text-xs"
                  >
                    Customize Captions
                  </button>
                </div>
              )}
            </div>
          ) : (
            /* Captions & YouTube Trending Styles Studio */
            <div className="flex flex-col gap-3 rounded-xl border border-ink-800 bg-ink-950/60 p-3 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <label className="flex cursor-pointer items-center gap-2 font-medium text-zinc-200">
                  <input
                    type="checkbox"
                    checked={captionConfig.enabled}
                    onChange={(e) => setCaptionField("enabled", e.target.checked)}
                    className="h-4 w-4 accent-emerald-500"
                  />
                  Burn Animated Captions
                </label>
                <div className="flex items-center gap-2">
                  <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-zinc-300">
                    <input
                      type="checkbox"
                      checked={captionConfig.uppercase}
                      onChange={(e) => setCaptionField("uppercase", e.target.checked)}
                      className="h-3.5 w-3.5 accent-emerald-500"
                    />
                    ALL CAPS
                  </label>
                  <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-zinc-300">
                    <input
                      type="checkbox"
                      checked={captionConfig.box_enabled}
                      onChange={(e) => setCaptionField("box_enabled", e.target.checked)}
                      className="h-3.5 w-3.5 accent-emerald-500"
                    />
                    Pill BG
                  </label>
                </div>
              </div>

              {/* YouTube Trending Presets */}
              <div>
                <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-medium text-zinc-400">
                  <Type className="h-3.5 w-3.5 text-emerald-400" />
                  YouTube Trending Style Presets
                </div>
                <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-5">
                  {CAPTION_PRESETS.map((preset) => {
                    const active = captionConfig.preset === preset.id;
                    return (
                      <button
                        key={preset.id}
                        type="button"
                        onClick={() => applyPreset(preset.id)}
                        className={`rounded-lg border px-2 py-1.5 text-left transition ${
                          active
                            ? "border-emerald-500 bg-emerald-950/40 text-zinc-100"
                            : "border-ink-700 bg-ink-900 text-zinc-300 hover:border-ink-600"
                        }`}
                      >
                        <div className="truncate text-[11px] font-semibold">{preset.label}</div>
                        <div
                          className="truncate text-[10px] font-bold"
                          style={{ color: preset.config.highlight_color }}
                        >
                          {preset.badge}
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* Font + Words/Line + Position Presets */}
              <div className="grid gap-2.5 sm:grid-cols-3">
                <div>
                  <label className="mb-1 block text-[11px] text-zinc-400">Font Family</label>
                  <select
                    className="field py-1.5 text-xs"
                    value={captionConfig.font}
                    onChange={(e) => setCaptionField("font", e.target.value)}
                  >
                    {CAPTION_FONT_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-zinc-400">Words Per Line</label>
                  <select
                    className="field py-1.5 text-xs"
                    value={captionConfig.words_per_line}
                    onChange={(e) => setCaptionField("words_per_line", Number(e.target.value))}
                  >
                    <option value={1}>1 Word (Fast Pop)</option>
                    <option value={2}>2 Words (Hormozi)</option>
                    <option value={3}>3 Words (Trending)</option>
                    <option value={4}>4 Words (Standard)</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-zinc-400">Position (or Drag Right)</label>
                  <div className="grid grid-cols-2 gap-1">
                    {(
                      [
                        { id: "lower_third", label: "Lower" },
                        { id: "seam", label: "Split Line" },
                        { id: "center", label: "Center" },
                        { id: "top", label: "Top" },
                      ] as const
                    ).map((pos) => (
                      <button
                        key={pos.id}
                        type="button"
                        onClick={() => handlePositionPreset(pos.id)}
                        className={`rounded border px-1.5 py-1 text-[10px] ${
                          captionConfig.position_preset === pos.id
                            ? "border-emerald-500 bg-emerald-950/40 text-emerald-300"
                            : "border-ink-700 bg-ink-900 text-zinc-400 hover:text-zinc-200"
                        }`}
                      >
                        {pos.label}
                      </button>
                    ))}
                  </div>
                </div>
              </div>

              {/* Color Customizers */}
              <div className="grid gap-2.5 sm:grid-cols-3">
                <div>
                  <span className="mb-1 block text-[11px] text-zinc-400">Base Word Color</span>
                  <div className="flex items-center gap-1.5">
                    <input
                      type="color"
                      value={captionConfig.base_color}
                      onChange={(e) => setCaptionField("base_color", e.target.value.toUpperCase())}
                      className="h-7 w-7 cursor-pointer rounded border border-ink-700 bg-transparent p-0"
                    />
                    {BASE_SWATCHES.map((hex) => (
                      <button
                        key={hex}
                        type="button"
                        onClick={() => setCaptionField("base_color", hex)}
                        style={{ backgroundColor: hex }}
                        className={`h-5 w-5 rounded-full border ${
                          captionConfig.base_color.toUpperCase() === hex
                            ? "border-emerald-400 ring-1 ring-emerald-400"
                            : "border-zinc-700"
                        }`}
                        title={hex}
                      />
                    ))}
                  </div>
                </div>

                <div>
                  <span className="mb-1 block text-[11px] text-zinc-400">Active Highlight Color</span>
                  <div className="flex items-center gap-1.5">
                    <input
                      type="color"
                      value={captionConfig.highlight_color}
                      onChange={(e) => setCaptionField("highlight_color", e.target.value.toUpperCase())}
                      className="h-7 w-7 cursor-pointer rounded border border-ink-700 bg-transparent p-0"
                    />
                    {HIGHLIGHT_SWATCHES.map((hex) => (
                      <button
                        key={hex}
                        type="button"
                        onClick={() => setCaptionField("highlight_color", hex)}
                        style={{ backgroundColor: hex }}
                        className={`h-5 w-5 rounded-full border ${
                          captionConfig.highlight_color.toUpperCase() === hex
                            ? "border-emerald-400 ring-1 ring-emerald-400"
                            : "border-zinc-700"
                        }`}
                        title={hex}
                      />
                    ))}
                  </div>
                </div>

                <div>
                  <span className="mb-1 block text-[11px] text-zinc-400">Outline Color</span>
                  <div className="flex items-center gap-1.5">
                    <input
                      type="color"
                      value={captionConfig.outline_color}
                      onChange={(e) => setCaptionField("outline_color", e.target.value.toUpperCase())}
                      className="h-7 w-7 cursor-pointer rounded border border-ink-700 bg-transparent p-0"
                    />
                    {OUTLINE_SWATCHES.map((hex) => (
                      <button
                        key={hex}
                        type="button"
                        onClick={() => setCaptionField("outline_color", hex)}
                        style={{ backgroundColor: hex }}
                        className={`h-5 w-5 rounded-full border ${
                          captionConfig.outline_color.toUpperCase() === hex
                            ? "border-emerald-400 ring-1 ring-emerald-400"
                            : "border-zinc-700"
                        }`}
                        title={hex}
                      />
                    ))}
                  </div>
                </div>
              </div>

              {/* Size, Stroke, Pop Scale Sliders */}
              <div className="grid gap-3 sm:grid-cols-3">
                <div>
                  <div className="mb-1 flex justify-between text-[11px] text-zinc-400">
                    <span>Size</span>
                    <span>{captionConfig.font_size}px</span>
                  </div>
                  <input
                    type="range"
                    min={44}
                    max={115}
                    value={captionConfig.font_size}
                    onChange={(e) => setCaptionField("font_size", Number(e.target.value))}
                    className="w-full accent-emerald-500"
                  />
                </div>
                <div>
                  <div className="mb-1 flex justify-between text-[11px] text-zinc-400">
                    <span>Outline</span>
                    <span>{captionConfig.outline_width}px</span>
                  </div>
                  <input
                    type="range"
                    min={0}
                    max={6}
                    step={0.5}
                    value={captionConfig.outline_width}
                    onChange={(e) => setCaptionField("outline_width", Number(e.target.value))}
                    className="w-full accent-emerald-500"
                  />
                </div>
                <div>
                  <div className="mb-1 flex justify-between text-[11px] text-zinc-400">
                    <span>Y Position</span>
                    <span>{Math.round(yPct * 100)}%</span>
                  </div>
                  <input
                    type="range"
                    min={8}
                    max={92}
                    value={Math.round(yPct * 100)}
                    onChange={(e) => {
                      const nextPct = Number(e.target.value) / 100;
                      onChangeCaption({ ...captionConfig, position_preset: "custom", y_pct: nextPct });
                    }}
                    className="w-full accent-emerald-500"
                  />
                </div>
              </div>

              {/* Editable Caption Text: Live Clip Words OR Demo Sample Phrase */}
              {words ? (
                <div className="border-t border-ink-800 pt-2">
                  <div className="mb-1.5 flex items-center justify-between">
                    <span className="text-[11px] font-medium text-zinc-300">
                      Edit Clip Subtitles ({editableLines.length} lines)
                    </span>
                    <span className="text-[10px] text-zinc-500">Timings sync automatically per line</span>
                  </div>
                  <div className="max-h-36 space-y-1.5 overflow-y-auto pr-1">
                    {editableLines.map((line, lineIdx) => (
                      <div key={lineIdx} className="flex items-center gap-2">
                        <span className="w-12 shrink-0 font-mono text-[10px] text-zinc-500">
                          {line[0]?.start.toFixed(1)}s
                        </span>
                        <input
                          type="text"
                          className="field py-1 text-xs"
                          value={line.map((w) => w.word).join(" ")}
                          onChange={(e) => handleLineTextEdit(lineIdx, e.target.value)}
                        />
                      </div>
                    ))}
                  </div>
                </div>
              ) : (
                <div className="border-t border-ink-800 pt-2">
                  <label className="mb-1 block text-[11px] text-zinc-400">
                    Demo Preview Caption Text (Editable)
                  </label>
                  <input
                    type="text"
                    className="field py-1.5 text-xs"
                    value={demoSampleText}
                    onChange={(e) => setDemoSampleText(e.target.value)}
                    placeholder="Type any sample phrase to test styling..."
                  />
                </div>
              )}
            </div>
          )}
        </div>

        {/* Right: Live Output Preview (9:16 / 1:1 / 16:9) + Draggable Subtitle */}
        <div className="flex flex-col items-center gap-2">
          <div className="flex w-full items-center justify-between text-[11px] text-zinc-400">
            <span>Output ({outputFormat})</span>
            <span>Drag caption ↕</span>
          </div>

          <div
            ref={outputCanvasRef}
            className="relative w-full max-w-[220px] overflow-hidden rounded-xl border-2 border-ink-700 bg-black shadow-xl"
            style={{ aspectRatio: `${outAspect}` }}
          >
            {isGamingSplit ? (
              <div className="flex h-full w-full flex-col">
                <div
                  className="relative w-full overflow-hidden border-b border-white/10"
                  style={{ height: `${cropConfig.split_ratio * 100}%` }}
                >
                  <OutputZonePreview
                    region={topIsFacecam ? cropConfig.facecam : cropConfig.gameplay}
                    sourceAspect={sourceAspect}
                    zoneAspect={outAspect / cropConfig.split_ratio}
                    imageDataUrl={previewUrl}
                    demoVariant={topIsFacecam ? "facecam" : "gameplay"}
                  />
                </div>
                <div
                  className="relative w-full overflow-hidden"
                  style={{ height: `${(1 - cropConfig.split_ratio) * 100}%` }}
                >
                  <OutputZonePreview
                    region={topIsFacecam ? cropConfig.gameplay : cropConfig.facecam}
                    sourceAspect={sourceAspect}
                    zoneAspect={outAspect / (1 - cropConfig.split_ratio)}
                    imageDataUrl={previewUrl}
                    demoVariant={topIsFacecam ? "gameplay" : "facecam"}
                  />
                </div>
              </div>
            ) : (
              <OutputZonePreview
                region={isCenterMode ? cropConfig.center : { x: 0, y: 0, w: 1, h: 1, fit: "cover" }}
                sourceAspect={sourceAspect}
                zoneAspect={outAspect}
                imageDataUrl={previewUrl}
                demoVariant="center"
              />
            )}

            {/* Draggable Live Karaoke Caption Overlay */}
            {captionConfig.enabled && (
              <div
                role="slider"
                aria-label="Drag caption vertical position"
                aria-valuemin={8}
                aria-valuemax={92}
                aria-valuenow={Math.round(yPct * 100)}
                onPointerDown={startCaptionDrag}
                style={{ top: `${yPct * 100}%` }}
                className="absolute inset-x-2 -translate-y-1/2 cursor-ns-resize select-none text-center"
              >
                <span
                  style={{
                    fontFamily: `"${captionConfig.font}", Impact, sans-serif`,
                    fontSize: `${Math.max(10, Math.round(captionConfig.font_size * 0.2))}px`,
                    lineHeight: 1.15,
                    backgroundColor: captionConfig.box_enabled
                      ? `${captionConfig.box_color}${Math.round(captionConfig.box_opacity * 255)
                          .toString(16)
                          .padStart(2, "0")}`
                      : "transparent",
                    padding: captionConfig.box_enabled ? "3px 7px" : undefined,
                    borderRadius: captionConfig.box_enabled ? "6px" : undefined,
                    textShadow: captionConfig.box_enabled
                      ? "none"
                      : `0 0 ${captionConfig.outline_width}px ${captionConfig.outline_color}, 1px 1px 0 ${captionConfig.outline_color}, -1px -1px 0 ${captionConfig.outline_color}, 1px -1px 0 ${captionConfig.outline_color}, -1px 1px 0 ${captionConfig.outline_color}`,
                  }}
                  className="inline-flex flex-wrap items-center justify-center gap-x-1 font-black tracking-tight"
                >
                  {sampleWords.map((word, idx) => {
                    const text = captionConfig.uppercase ? word.toUpperCase() : word;
                    const isActive = idx === Math.min(1, sampleWords.length - 1);
                    return (
                      <span
                        key={`${word}-${idx}`}
                        style={{
                          color: isActive ? captionConfig.highlight_color : captionConfig.base_color,
                          transform: isActive ? `scale(${captionConfig.active_scale / 100})` : undefined,
                          display: "inline-block",
                        }}
                      >
                        {text}
                      </span>
                    );
                  })}
                </span>
              </div>
            )}
          </div>

          {onApplyClipEdit && (
            <button
              type="button"
              disabled={saving}
              onClick={onApplyClipEdit}
              className="btn-primary mt-1 w-full justify-center py-2 text-xs"
            >
              {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
              {saving ? "Applying & Re-rendering…" : "Apply & Re-render Clip"}
            </button>
          )}
        </div>
      </div>
    </section>
  );
}
