import { useCallback, useEffect, useState } from "react";
import { Clock3, ExternalLink, Film, FolderOpen, Loader2, Monitor, RefreshCw, Timer, Video } from "lucide-react";

import { projectsApi } from "../../lib/api";
import type { Clip, Project } from "../../types";
import { useAppStore } from "../../stores/useAppStore";

function durationLabel(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "Not recorded";
  const seconds = Math.round(value);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const remainder = seconds % 60;
  return hours > 0
    ? `${hours}h ${String(minutes).padStart(2, "0")}m ${String(remainder).padStart(2, "0")}s`
    : `${minutes}m ${String(remainder).padStart(2, "0")}s`;
}

function createdLabel(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function statusClasses(status: string): string {
  if (status === "ready") return "border-emerald-500/25 bg-emerald-500/10 text-emerald-300";
  if (status === "error") return "border-red-500/25 bg-red-500/10 text-red-300";
  return "border-amber-500/25 bg-amber-500/10 text-amber-300";
}

export default function HistoryView({ onOpenClip }: { onOpenClip: (clip: Clip) => void }) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [openingId, setOpeningId] = useState("");
  const setCurrentProject = useAppStore((state) => state.setCurrentProject);
  const setCurrentSource = useAppStore((state) => state.setCurrentSource);
  const setCurrentOutputFormat = useAppStore((state) => state.setCurrentOutputFormat);
  const setClips = useAppStore((state) => state.setClips);
  const setView = useAppStore((state) => state.setView);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      setProjects(await projectsApi.list());
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load project history.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const openProject = useCallback(async (project: Project, playFirst = false) => {
    setOpeningId(project.id);
    setError("");
    try {
      const detail = await projectsApi.get(project.id);
      const clips = detail.clips ?? [];
      if (playFirst) {
        const ready = clips.find((clip) => clip.status === "ready");
        if (ready) onOpenClip(ready);
        else setError("This project does not have a completed clip to play yet.");
        return;
      }
      setCurrentProject(project.id);
      setCurrentSource({ type: project.source_type, value: project.source_value });
      setCurrentOutputFormat(project.output_format || "9:16");
      setClips(clips);
      setView("clipper");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not open this project.");
    } finally {
      setOpeningId("");
    }
  }, [onOpenClip, setClips, setCurrentOutputFormat, setCurrentProject, setCurrentSource, setView]);

  return (
    <div className="h-full overflow-y-auto bg-[#070b0a] p-5 sm:p-7">
      <div className="mx-auto max-w-6xl">
        <div className="mb-5 flex items-center justify-between gap-4">
          <div>
            <h2 className="text-lg font-semibold text-zinc-100">Shorts history</h2>
            <p className="mt-1 text-sm text-zinc-500">Conversion time, source duration, formats, and completed outputs.</p>
          </div>
          <button className="history-refresh-button" onClick={() => void load()} disabled={loading}>
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} /> Refresh
          </button>
        </div>

        {error && <p className="mb-4 rounded-lg border border-red-500/25 bg-red-500/10 px-4 py-3 text-sm text-red-300">{error}</p>}

        {loading && projects.length === 0 ? (
          <div className="flex h-64 items-center justify-center gap-2 text-sm text-zinc-500">
            <Loader2 className="h-4 w-4 animate-spin text-emerald-400" /> Loading history...
          </div>
        ) : projects.length === 0 ? (
          <div className="flex h-64 flex-col items-center justify-center rounded-2xl border border-dashed border-zinc-800 bg-[#090e0c] text-center">
            <Film className="mb-3 h-10 w-10 text-zinc-700" />
            <p className="text-sm font-medium text-zinc-300">No shorts history yet</p>
            <p className="mt-1 text-xs text-zinc-600">Completed and active Clipper projects will appear here.</p>
          </div>
        ) : (
          <div className="space-y-3">
            {projects.map((project) => {
              const speed = project.duration > 0 && project.processing_seconds > 0
                ? project.duration / project.processing_seconds
                : 0;
              const busy = openingId === project.id;
              return (
                <article key={project.id} className="history-card">
                  <div className="flex min-w-0 flex-1 items-start gap-4">
                    <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl border border-emerald-900/60 bg-emerald-950/30 text-emerald-400">
                      <Video className="h-5 w-5" />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="max-w-xl truncate text-sm font-semibold text-zinc-100" title={project.title}>{project.title}</h3>
                        <span className={`rounded-full border px-2 py-0.5 font-mono text-[9px] uppercase tracking-wider ${statusClasses(project.status)}`}>
                          {project.status === "partial" ? "Partially completed" : project.status}
                        </span>
                      </div>
                      <p className="mt-1 truncate font-mono text-[10px] text-zinc-600" title={project.source_value}>
                        {project.source_type === "url" ? project.source_value : project.source_value.split(/[\\/]/).pop()}
                      </p>
                      <div className="mt-3 grid grid-cols-2 gap-x-5 gap-y-2 text-xs sm:grid-cols-5">
                        <span className="history-stat"><Clock3 /> Source <strong>{durationLabel(project.duration)}</strong></span>
                        <span className="history-stat"><Timer /> Converted <strong>{durationLabel(project.processing_seconds)}</strong></span>
                        <span className="history-stat"><Monitor /> Format <strong>{project.output_format || "9:16"}</strong></span>
                        <span className="history-stat"><Film /> Clips <strong>{project.ready_clips ?? 0}/{project.total_clips ?? 0}</strong></span>
                        <span className="history-stat"><RefreshCw /> Speed <strong>{speed > 0 ? `${speed.toFixed(1)}× realtime` : "Not recorded"}</strong></span>
                      </div>
                      {(project.failed_clips ?? 0) > 0 && (
                        <p className="mt-2 text-xs text-amber-300">{project.failed_clips} failed clip{project.failed_clips === 1 ? "" : "s"}. Open the project for details.</p>
                      )}
                      <p className="mt-3 text-[10px] text-zinc-600">Created {createdLabel(project.created_at)}</p>
                    </div>
                  </div>
                  <div className="flex shrink-0 gap-2">
                    <button className="history-action-button" onClick={() => void openProject(project)} disabled={busy}>
                      <FolderOpen className="h-4 w-4" /> Open
                    </button>
                    <button
                      className="history-action-button history-action-primary"
                      onClick={() => void openProject(project, true)}
                      disabled={busy || (project.ready_clips ?? 0) === 0}
                    >
                      {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <ExternalLink className="h-4 w-4" />} Play
                    </button>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
