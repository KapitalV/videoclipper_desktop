import { AlertCircle, CheckCircle2, Loader2, Radio } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import type { StageName } from "../../types";
import { STAGE_LABELS } from "../../types";
import { useAppStore } from "../../stores/useAppStore";

const STAGE_ORDER: StageName[] = ["ingest", "transcribe", "highlights", "download", "tracking", "render"];

function StageIcon({ status, Icon }: { status?: "running" | "done" | "error"; Icon: LucideIcon }) {
  if (status === "done") return <CheckCircle2 className="h-4 w-4 text-emerald-400" />;
  if (status === "error") return <AlertCircle className="h-4 w-4 text-red-400" />;
  if (status === "running") return <Loader2 className="h-4 w-4 animate-spin text-bolt" />;
  return <Icon className="h-4 w-4 text-zinc-600" />;
}

export default function ProcessingTimeline({ jobId }: { jobId: string }) {
  const job = useAppStore((state) => state.activeJobs[jobId]);

  if (!job) return null;

  const pct = Math.round(job.overall * 100);

  return (
    <div className="panel p-5">
      <div className="mb-4 flex items-center justify-between">
        <h3 className="flex items-center gap-2 text-sm font-semibold text-zinc-200">
          <Radio className="h-4 w-4 text-bolt" />
          {job.error ? "Processing stopped" : job.done && job.failedClips > 0 ? "Completed with failures" : job.done ? "Complete" : "Processing"}
          <span className="rounded bg-ink-800 px-1.5 py-0.5 font-mono text-[10px] text-zinc-500">
            {jobId.slice(0, 8)}
          </span>
        </h3>
        <span className={`text-sm font-mono ${job.done && !job.error ? "text-emerald-400" : "text-bolt"}`}>
          {pct}%
        </span>
      </div>

      <div className="mb-4 h-1.5 overflow-hidden rounded-full bg-ink-800">
        <div
          className={`h-full rounded-full transition-all duration-500 ${
            job.error ? "bg-red-500" : "bg-bolt"
          }`}
          style={{ width: `${job.error ? 100 : pct}%` }}
        />
      </div>

      {job.totalClips > 0 && (
        <div className="mb-4 flex items-center justify-between rounded-lg border border-ink-700 bg-ink-900/60 px-3 py-2 text-xs">
          <span className="text-zinc-400">
            {job.readyClips}/{job.totalClips} clips ready
            {job.failedClips > 0 && <span className="ml-2 text-amber-300">{job.failedClips} failed</span>}
          </span>
          <span className={job.priorityComplete ? "text-emerald-400" : "text-bolt"}>
            {job.priorityComplete ? "Priority clips ready" : job.done ? "Priority target not reached" : "Rendering priority clips"}
          </span>
        </div>
      )}

      {Object.keys(job.stageTimings).length > 0 && (
        <div className="mb-4 flex flex-wrap gap-1.5">
          {Object.entries(job.stageTimings).map(([stage, seconds]) => (
            <span key={stage} className="rounded bg-ink-800 px-2 py-1 font-mono text-[10px] text-zinc-500">
              {stage} {seconds.toFixed(1)}s
            </span>
          ))}
        </div>
      )}

      {job.error && (
        <div className="mb-4 flex items-start gap-2 rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-xs text-red-300">
          <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          {job.error}
        </div>
      )}

      {job.failedClips > 0 && !job.error && (
        <p className="mb-4 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200">
          {job.failedClips} clip{job.failedClips === 1 ? "" : "s"} failed. Check the failed clip cards for details.
          {job.done ? " Completed clips remain available." : " The remaining clips are still processing."}
        </p>
      )}

      <ol className="space-y-2.5">
        {STAGE_ORDER.map((stage) => {
          const stageState = job.stages[stage];
          const stageLabel = stage === "highlights" && job.detectionProvider
            ? `Hook Detection: ${job.detectionProvider}`
            : stage === "transcribe" && job.transcriptionProvider
              ? `Transcription through ${job.transcriptionProvider}`
              : STAGE_LABELS[stage];
          return (
            <li key={stage} className="flex items-center gap-3">
              <StageIcon status={stageState?.status} Icon={Radio} />
              <div className="min-w-0 flex-1">
                <div className="flex items-baseline justify-between gap-3">
                  <span
                    className={`text-sm ${
                      stageState?.status ? "text-zinc-200" : "text-zinc-600"
                    }`}
                  >
                    {stageLabel}
                  </span>
                  {stageState && (
                    <span className="font-mono text-[10px] text-zinc-600">
                      {Math.round((stageState.progress ?? 0) * 100)}%
                    </span>
                  )}
                </div>
                {stageState?.message && (
                  <p className="truncate text-[11px] text-zinc-500" title={stageState.message}>
                    {stageState.message}
                  </p>
                )}
              </div>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
