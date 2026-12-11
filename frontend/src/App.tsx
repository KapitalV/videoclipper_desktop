import { useEffect, useMemo, useRef, useState } from "react";
import { listen } from "@tauri-apps/api/event";
import { useVirtualizer } from "@tanstack/react-virtual";
import { CheckCircle2, Plus, X } from "lucide-react";

import TitleBar from "./components/layout/TitleBar";
import UpdateNotice from "./components/layout/UpdateNotice";
import Sidebar from "./components/layout/Sidebar";
import LicenseGate from "./components/licensing/LicenseGate";
import VideoPicker from "./components/clipper/VideoPicker";
import LiveAnalysis from "./components/clipper/LiveAnalysis";
import ClipCard from "./components/clipper/ClipCard";
import ClipPreviewModal from "./components/clipper/ClipPreviewModal";
import ClipStudioModal from "./components/clipper/ClipStudioModal";
import { DemoStudioPanel } from "./components/clipper/DemoStudioPanel";
import VoiceDubbingPanel from "./components/dubbing/VoiceDubbingPanel";
import CloudPublisher from "./components/gallery/CloudPublisher";
import HistoryView from "./components/history/HistoryView";
import SettingsModal from "./components/settings/SettingsModal";

import { useAppStore } from "./stores/useAppStore";
import { useLicenseStore } from "./stores/useLicenseStore";
import { healthApi, clearBackendCache } from "./lib/api";
import type { Clip, ViewId } from "./types";

const VIEW_TITLES: Record<ViewId, string> = {
  clipper: "Local Video → Shorts Engine",
  studio: "UGC Studio · Coming Soon",
  dubbing: "ElevenLabs Dubbing Engine",
  gallery: "Public SEO Gallery Publisher",
  history: "Shorts History",
};

// ---------------------------------------------------------------------------
// Virtualized clip grid (TanStack Virtual keeps long batches smooth)
// ---------------------------------------------------------------------------

const ESTIMATED_ROW_HEIGHT = 600;

function ClipGrid({
  clips,
  onOpen,
  onPublish,
  columns = 3,
  compact = false,
}: {
  clips: Clip[];
  onOpen: (clip: Clip) => void;
  onPublish: (clip: Clip) => void;
  columns?: number;
  compact?: boolean;
}) {
  const parentRef = useRef<HTMLDivElement>(null);
  const rowCount = Math.ceil(clips.length / columns);
  const virtualizer = useVirtualizer({
    count: rowCount,
    getScrollElement: () => parentRef.current,
    estimateSize: () => columns === 2 ? 690 : ESTIMATED_ROW_HEIGHT,
    overscan: 2,
  });

  if (compact) {
    const visibleClips = clips.slice(0, 8);
    return (
      <div className="h-full overflow-hidden p-3">
        <div className="grid h-full grid-cols-3 grid-rows-3 gap-3">
          {visibleClips.map((clip) => (
            <ClipCard key={clip.id} clip={clip} onOpen={onOpen} onPublish={onPublish} compact />
          ))}
          {Array.from({ length: Math.max(0, 8 - visibleClips.length) }, (_, index) => (
            <div
              key={`waiting-${index}`}
              className="flex min-h-0 items-center justify-center rounded-xl border border-dashed border-zinc-800 bg-black/15"
            >
              <span className="font-mono text-[9px] uppercase tracking-[0.14em] text-zinc-700">
                {clips.length === 0 && index === 0 ? "Analyzing source" : "Waiting for short"}
              </span>
            </div>
          ))}
        </div>
      </div>
    );
  }

  if (clips.length === 0) {
    return (
      <div className="flex h-full items-center justify-center">
        <p className="text-sm text-zinc-600">Rendered clips will appear here.</p>
      </div>
    );
  }

  return (
    <div ref={parentRef} className="h-full overflow-y-auto p-4">
      <div style={{ height: virtualizer.getTotalSize(), position: "relative", width: "100%" }}>
        {virtualizer.getVirtualItems().map((virtualRow) => {
          const start = virtualRow.index * columns;
          const rowClips = clips.slice(start, start + columns);
          return (
            <div
              key={virtualRow.key}
              ref={virtualizer.measureElement}
              data-index={virtualRow.index}
              className="grid gap-4 pb-4"
              style={{
                position: "absolute",
                top: 0,
                left: 0,
                width: "100%",
                gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
                transform: `translateY(${virtualRow.start}px)`,
              }}
            >
              {rowClips.map((clip) => (
                <ClipCard key={clip.id} clip={clip} onOpen={onOpen} onPublish={onPublish} />
              ))}
            </div>
          );
        })}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Clipper view
// ---------------------------------------------------------------------------

function ClipperView({ onOpen, onPublish }: { onOpen: (clip: Clip) => void; onPublish: (clip: Clip) => void }) {
  const clips = useAppStore((state) => state.clips);
  const activeJobs = useAppStore((state) => state.activeJobs);
  const setClips = useAppStore((state) => state.setClips);
  const setCurrentProject = useAppStore((state) => state.setCurrentProject);
  const setCurrentSource = useAppStore((state) => state.setCurrentSource);
  const dismissJob = useAppStore((state) => state.dismissJob);
  const currentProjectId = useAppStore((state) => state.currentProjectId);
  const advancedFramingEnabled = useAppStore((state) => state.advancedFramingEnabled);
  const draftSource = useAppStore((state) => state.draftSource);
  const draftCropConfig = useAppStore((state) => state.draftCropConfig);
  const setDraftCropConfig = useAppStore((state) => state.setDraftCropConfig);
  const draftCaptionConfig = useAppStore((state) => state.draftCaptionConfig);
  const setDraftCaptionConfig = useAppStore((state) => state.setDraftCaptionConfig);
  const currentOutputFormat = useAppStore((state) => state.currentOutputFormat);

  const pipelineJob = useMemo(() => {
    const pipelineJobs = Object.values(activeJobs).filter((job) => job.kind === "pipeline");
    const exact = [...pipelineJobs].reverse().find((job) => job.projectId === currentProjectId);
    if (exact) return exact;
    // Jobs created before this frontend update do not carry projectId in memory.
    return [...pipelineJobs].reverse().find((job) => !job.projectId) ?? null;
  }, [activeJobs, currentProjectId]);

  const readyCount = clips.filter((clip) => clip.status === "ready").length;
  const resetWorkspace = () => {
    if (pipelineJob) dismissJob(pipelineJob.jobId);
    setClips([]);
    setCurrentProject(null);
    setCurrentSource(null);
  };

  if (!pipelineJob && clips.length === 0) {
    return (
      <div className="grid h-full min-h-0 grid-cols-1 overflow-hidden bg-[#070b0a] lg:grid-cols-[minmax(390px,0.88fr)_minmax(520px,1.35fr)]">
        <div className="min-h-0 overflow-y-auto border-b border-zinc-800 p-4 lg:border-b-0 lg:border-r">
          <VideoPicker />
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto bg-[#080c0b]">
          {advancedFramingEnabled ? (
            <div className="p-4">
              <DemoStudioPanel
                cropConfig={draftCropConfig}
                captionConfig={draftCaptionConfig}
                outputFormat={currentOutputFormat}
                source={draftSource}
                onChangeCrop={setDraftCropConfig}
                onChangeCaption={setDraftCaptionConfig}
              />
            </div>
          ) : (
            <div className="flex h-full min-h-0 flex-col overflow-hidden">
              <div className="shrink-0 border-b border-zinc-800 px-4 py-3">
                <p className="text-xs font-medium text-zinc-300">Output shorts</p>
                <p className="mt-0.5 text-[10px] text-zinc-600">Generated clips will fill these slots automatically.</p>
              </div>
              <div className="min-h-0 flex-1">
                <ClipGrid clips={[]} onOpen={onOpen} onPublish={onPublish} columns={3} compact />
              </div>
            </div>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col overflow-hidden bg-[#070b0a]">
      <div className="flex shrink-0 items-center justify-between border-b border-zinc-800 px-5 py-3">
        <div>
          <div className="flex items-center gap-2 text-xs text-emerald-300">
            <CheckCircle2 className="h-4 w-4" /> {readyCount} clip{readyCount === 1 ? "" : "s"} ready
          </div>
          {pipelineJob && !pipelineJob.done && (
            <p className="mt-1 text-[11px] text-zinc-500">Finished shorts appear immediately while the remaining clips continue rendering.</p>
          )}
        </div>
        <button
          className="history-action-button history-action-primary"
          onClick={resetWorkspace}
        >
          <Plus className="h-4 w-4" /> New video
        </button>
      </div>
      {pipelineJob ? (
        <div className="grid min-h-0 flex-1 grid-cols-1 lg:grid-cols-[minmax(390px,0.88fr)_minmax(520px,1.35fr)]">
          <div className="min-h-0 overflow-hidden border-b border-zinc-800 lg:border-b-0 lg:border-r">
            <LiveAnalysis jobId={pipelineJob.jobId} compact />
          </div>
          <div className="min-h-0 overflow-hidden bg-[#080c0b]">
            <ClipGrid clips={clips} onOpen={onOpen} onPublish={onPublish} columns={3} compact />
          </div>
        </div>
      ) : (
        <div className="min-h-0 flex-1">
          <ClipGrid clips={clips} onOpen={onOpen} onPublish={onPublish} />
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// App shell
// ---------------------------------------------------------------------------

export default function App() {
  const activeView = useAppStore((state) => state.activeView);
  const setEngineOnline = useAppStore((state) => state.setEngineOnline);
  const setEngineError = useAppStore((state) => state.setEngineError);
  const settingsOpen = useAppStore((state) => state.settingsOpen);
  const setSettingsOpen = useAppStore((state) => state.setSettingsOpen);
  const publishClipId = useAppStore((state) => state.publishClipId);
  const setPublishClipId = useAppStore((state) => state.setPublishClipId);
  const editingClipId = useAppStore((state) => state.editingClipId);
  const setEditingClipId = useAppStore((state) => state.setEditingClipId);
  const clips = useAppStore((state) => state.clips);
  const refreshLicense = useLicenseStore((state) => state.refresh);

  const [publishClip, setPublishClip] = useState<Clip | null>(null);
  const [previewClip, setPreviewClip] = useState<Clip | null>(null);

  // Engine lifecycle events from the Rust supervisor.
  useEffect(() => {
    let disposed = false;
    const unlisteners: Array<() => void> = [];

    try {
      void listen<number>("engine://ready", () => {
        if (disposed) return;
        clearBackendCache();
        setEngineOnline(true);
        setEngineError("");
        void refreshLicense();
      })
        .then((unlisten) => {
          if (disposed) unlisten();
          else unlisteners.push(unlisten);
        })
        .catch(() => {});

      void listen<string>("engine://error", (event) => {
        if (disposed) return;
        clearBackendCache();
        setEngineOnline(false);
        setEngineError(String(event.payload));
      })
        .then((unlisten) => {
          if (disposed) unlisten();
          else unlisteners.push(unlisten);
        })
        .catch(() => {});

      void listen("engine://exited", () => {
        if (disposed) return;
        clearBackendCache();
        setEngineOnline(false);
        setEngineError("The local engine stopped. Restart it to continue.");
      })
        .then((unlisten) => {
          if (disposed) unlisten();
          else unlisteners.push(unlisten);
        })
        .catch(() => {});

      void listen("engine://stopped", () => {
        if (disposed) return;
        clearBackendCache();
        setEngineOnline(false);
      }).then((unlisten) => {
        if (disposed) unlisten();
        else unlisteners.push(unlisten);
      }).catch(() => {});
    } catch {
      /* Running outside Tauri (browser dev) */
    }

    return () => {
      disposed = true;
      unlisteners.forEach((unlisten) => unlisten());
    };
  }, [setEngineOnline, setEngineError, refreshLicense]);

  // Health polling covers the very first seconds before engine://ready fires.
  useEffect(() => {
    let cancelled = false;
    const poll = async () => {
      while (!cancelled) {
        try {
          await healthApi.check();
          if (!cancelled) {
            setEngineOnline(true);
            setEngineError("");
            void refreshLicense();
            return;
          }
        } catch (failure) {
          // The native snapshot retains errors even when the event arrived
          // before the webview subscribed. Do not hide a terminal failure.
          const message = failure instanceof Error ? failure.message : String(failure);
          if (!cancelled && message !== "The local engine is starting.") setEngineError(message);
        }
        await new Promise((resolve) => setTimeout(resolve, 1500));
      }
    };
    void poll();
    return () => {
      cancelled = true;
    };
  }, [setEngineOnline, setEngineError, refreshLicense]);

  const handlePublish = (clip: Clip) => {
    setPublishClip(clip);
    setPublishClipId(clip.id);
  };

  const closePublish = () => {
    setPublishClip(null);
    setPublishClipId(null);
  };

  return (
    <LicenseGate>
      <div className="flex h-full flex-col">
        <TitleBar />
        <UpdateNotice />
        <div className="flex min-h-0 flex-1">
          <Sidebar />
          <main className="flex min-w-0 flex-1 flex-col overflow-hidden">
            <div className="flex shrink-0 items-center justify-between border-b border-ink-700 px-5 py-3">
              <h1 className="text-sm font-semibold text-zinc-300">{VIEW_TITLES[activeView]}</h1>
            </div>
            <div className="min-h-0 flex-1 overflow-hidden">
              {activeView === "clipper" && <ClipperView onOpen={setPreviewClip} onPublish={handlePublish} />}
              {activeView === "dubbing" && <VoiceDubbingPanel />}
              {activeView === "gallery" && <CloudPublisher clip={publishClip} />}
              {activeView === "history" && <HistoryView onOpenClip={setPreviewClip} onPublishClip={handlePublish} />}
            </div>
          </main>
        </div>

        <SettingsModal open={settingsOpen} onClose={() => setSettingsOpen(false)} />
        <ClipPreviewModal clip={previewClip} onClose={() => setPreviewClip(null)} />
        <ClipStudioModal
          clip={clips.find((clip) => clip.id === editingClipId) ?? null}
          onClose={() => setEditingClipId(null)}
        />

        {publishClipId && (
          <div className="absolute inset-0 z-40 flex items-center justify-center bg-black/60 p-6" onClick={closePublish}>
            <div className="relative max-h-[90vh] w-full max-w-2xl overflow-hidden rounded-xl border border-ink-700 bg-ink-900 shadow-panel" onClick={(event) => event.stopPropagation()}>
              <button
                className="absolute right-3 top-3 z-10 rounded-lg p-1.5 text-zinc-500 hover:bg-ink-800 hover:text-zinc-200"
                onClick={closePublish}
              >
                <X className="h-4 w-4" />
              </button>
              <CloudPublisher clip={clips.find((clip) => clip.id === publishClipId) ?? publishClip} />
            </div>
          </div>
        )}
      </div>
    </LicenseGate>
  );
}
