import { useEffect, useMemo, useRef, useState } from "react";
import { Activity, ArrowLeft, Radio, ScanLine, Video } from "lucide-react";

import { projectSourceStreamUrl } from "../../lib/api";
import { STAGE_LABELS, type StageName } from "../../types";
import { useAppStore } from "../../stores/useAppStore";
import ProcessingTimeline from "./ProcessingTimeline";

const STAGE_ORDER: StageName[] = ["ingest", "transcribe", "highlights", "download", "tracking", "render"];

function youtubeId(value: string): string | null {
  try {
    const url = new URL(value);
    if (url.hostname === "youtu.be") return url.pathname.split("/").filter(Boolean)[0] ?? null;
    if (url.hostname.includes("youtube.com")) {
      if (url.pathname.startsWith("/shorts/")) return url.pathname.split("/")[2] ?? null;
      return url.searchParams.get("v");
    }
  } catch {
    return null;
  }
  return null;
}

function elapsedLabel(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  const remainder = seconds % 60;
  return `${String(minutes).padStart(2, "0")}:${String(remainder).padStart(2, "0")}`;
}

export default function LiveAnalysis({ jobId, compact = false }: { jobId: string; compact?: boolean }) {
  const job = useAppStore((state) => state.activeJobs[jobId]);
  const projectId = useAppStore((state) => state.currentProjectId);
  const source = useAppStore((state) => state.currentSource);
  const outputFormat = useAppStore((state) => state.currentOutputFormat);
  const dismissJob = useAppStore((state) => state.dismissJob);
  const [localPreview, setLocalPreview] = useState("");
  const [elapsed, setElapsed] = useState(0);
  const videoRef = useRef<HTMLVideoElement>(null);

  useEffect(() => {
    if (job?.done) return;
    const timer = window.setInterval(() => setElapsed((value) => value + 1), 1000);
    return () => window.clearInterval(timer);
  }, [job?.done]);

  useEffect(() => {
    if (job?.done) videoRef.current?.pause();
  }, [job?.done]);

  useEffect(() => {
    let cancelled = false;
    if (source?.type !== "file" || !projectId) {
      setLocalPreview("");
      return;
    }
    void projectSourceStreamUrl(projectId).then((url) => {
      if (!cancelled) setLocalPreview(url);
    });
    return () => {
      cancelled = true;
    };
  }, [projectId, source]);

  const currentStage = useMemo(() => {
    const running = [...STAGE_ORDER].reverse().find((stage) => job?.stages[stage]?.status === "running");
    if (running) return running;
    return [...STAGE_ORDER].reverse().find((stage) => job?.stages[stage]?.status === "done") ?? "ingest";
  }, [job]);
  const stageState = job?.stages[currentStage];
  const currentStageLabel = currentStage === "highlights" && job?.detectionProvider
    ? `Hook Detection: ${job.detectionProvider}`
    : currentStage === "transcribe" && job?.transcriptionProvider
      ? `Transcription through ${job.transcriptionProvider}`
      : STAGE_LABELS[currentStage];
  const id = source?.type === "url" ? youtubeId(source.value) : null;
  const embedUrl = id
    ? `https://www.youtube-nocookie.com/embed/${id}?autoplay=${job?.done ? 0 : 1}&mute=1&controls=0&loop=${job?.done ? 0 : 1}&playlist=${id}&playsinline=1&rel=0`
    : "";

  if (!job) return null;

  return (
    <div className={`h-full overflow-y-auto bg-[#070b0a] ${compact ? "p-4" : "p-5 sm:p-7"}`}>
      <section className={`mx-auto space-y-4 ${compact ? "max-w-3xl" : "max-w-6xl"}`}>
        <header className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <p className="flex items-center gap-2 text-sm font-semibold text-zinc-100">
              <Activity className="h-5 w-5 text-emerald-400" /> Live analysis
            </p>
            <p className="mt-1 text-xs text-zinc-500">
              {job.error ? "Processing stopped. See the error below; completed clips remain available." : job.done && job.failedClips > 0 ? "Processing finished with some failed clips. See each failed clip for details." : job.done ? "Analysis finished. Your completed shorts are ready on the right." : "The preview loops while the real processing pipeline runs."}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <span className="rounded-full border border-emerald-500/25 bg-emerald-500/10 px-3 py-1 font-mono text-[10px] uppercase tracking-[0.16em] text-emerald-300">
              {job.error ? "Attention" : job.done && job.failedClips > 0 ? "Partial completion" : job.done ? "Complete" : "Processing"}
            </span>
            <button className="analysis-back-button" onClick={() => dismissJob(jobId)}>
              <ArrowLeft className="h-4 w-4" /> Back to setup
            </button>
          </div>
        </header>

        <div className={`analysis-monitor ${compact ? "analysis-monitor-compact" : ""}`}>
          <div className="analysis-grid" />
          <div className="analysis-media">
            {localPreview ? (
              <video
                ref={videoRef}
                src={localPreview}
                autoPlay={!job.done}
                muted
                loop={!job.done}
                playsInline
                preload="auto"
                onCanPlay={() => {
                  if (!job.done) void videoRef.current?.play().catch(() => undefined);
                }}
                onEnded={() => {
                  if (!videoRef.current || job.done) return;
                  videoRef.current.currentTime = 0;
                  void videoRef.current.play().catch(() => undefined);
                }}
              />
            ) : embedUrl ? (
              <iframe
                src={embedUrl}
                title="Source video analysis preview"
                allow="autoplay; encrypted-media"
                referrerPolicy="strict-origin-when-cross-origin"
              />
            ) : (
              <div className="flex h-full flex-col items-center justify-center gap-3 text-zinc-600">
                <Video className="h-14 w-14" />
                <p className="text-xs">Source preview unavailable; analysis continues normally.</p>
              </div>
            )}
          </div>
          <div className="analysis-vignette" />
          {!job.done && !job.error && <div className="analysis-scan-line" />}

          <div className="absolute left-4 top-4 z-20 flex items-center gap-2 rounded border border-emerald-500/20 bg-black/75 px-3 py-2 font-mono text-[10px] uppercase tracking-[0.18em] text-emerald-300">
            <ScanLine className="h-3.5 w-3.5" /> {job.error ? "Processing stopped" : job.done ? "Scan complete" : "Scanning content..."}
          </div>
          <div className="absolute right-4 top-4 z-20 rounded-full border border-zinc-700 bg-black/75 px-3 py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-zinc-400">
            Viral detection: {job.error ? "stopped" : job.done ? "complete" : "active"}
          </div>

          <div className="absolute inset-x-0 bottom-0 z-20 flex flex-wrap items-end justify-between gap-3 border-t border-emerald-500/15 bg-black/80 px-5 py-4 backdrop-blur-sm">
            <div className="min-w-0 font-mono text-[11px] uppercase tracking-[0.12em]">
              <p className="flex items-center gap-2 text-emerald-300">
                <Radio className="h-3.5 w-3.5" /> {currentStageLabel}: {job.error ? "stopped" : job.done && job.failedClips > 0 ? "finished with failures" : job.done ? "complete" : "active"}
              </p>
              <p className="mt-1 max-w-3xl truncate text-zinc-500">{stageState?.message || "Preparing analysis thread"}</p>
            </div>
            <div className="flex gap-4 font-mono text-[10px] uppercase tracking-wider text-zinc-500">
              <span>Target {outputFormat}</span>
              <span>{elapsedLabel(elapsed)}</span>
              {job.totalClips > 0 && <span>{job.readyClips}/{job.totalClips} ready</span>}
            </div>
          </div>
        </div>

        <ProcessingTimeline jobId={jobId} />
        {!compact && (
          <p className="text-center text-[11px] text-zinc-600">
            Returning to setup does not stop the active conversion. Completed clips will remain available in History.
          </p>
        )}
      </section>
    </div>
  );
}
