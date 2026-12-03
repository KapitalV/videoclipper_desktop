import { useCallback, useEffect, useState } from "react";
import { Check, Clock3, CloudUpload, Copy, Download, ExternalLink, FileText, Film, FolderOpen, Loader2, Monitor, RefreshCw, Sparkles, Timer, Video } from "lucide-react";

import { projectsApi, sanitizeClipFilename, saveClipToUserLocation } from "../../lib/api";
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

function clipTimeRange(clip: Clip): string {
  const fmt = (sec: number) => `${Math.floor(sec / 60)}:${Math.floor(sec % 60).toString().padStart(2, "0")}`;
  return `${fmt(clip.start_time)} → ${fmt(clip.end_time)} (${Math.max(1, Math.round(clip.end_time - clip.start_time))}s)`;
}

export default function HistoryView({
  onOpenClip,
  onPublishClip,
  initialProjects = [],
  initialClipsByProject = {},
  initialExpandedProjectId = null,
}: {
  onOpenClip: (clip: Clip) => void;
  onPublishClip?: (clip: Clip) => void;
  initialProjects?: Project[];
  initialClipsByProject?: Record<string, Clip[]>;
  initialExpandedProjectId?: string | null;
}) {
  const [projects, setProjects] = useState<Project[]>(initialProjects);
  const [loading, setLoading] = useState(initialProjects.length === 0);
  const [error, setError] = useState("");
  const [openingId, setOpeningId] = useState("");
  const [expandedProjectId, setExpandedProjectId] = useState<string | null>(initialExpandedProjectId);
  const [contentLoadingId, setContentLoadingId] = useState("");
  const [clipsByProject, setClipsByProject] = useState<Record<string, Clip[]>>(initialClipsByProject);
  const [copiedKey, setCopiedKey] = useState("");
  const [savingClipId, setSavingClipId] = useState("");
  const [savedClipId, setSavedClipId] = useState("");
  const [refreshingSeoId, setRefreshingSeoId] = useState("");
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
      setClipsByProject((prev) => ({ ...prev, [project.id]: clips }));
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

  const toggleContentView = useCallback(async (project: Project) => {
    if (expandedProjectId === project.id) {
      setExpandedProjectId(null);
      return;
    }
    setContentLoadingId(project.id);
    setError("");
    try {
      const detail = await projectsApi.get(project.id);
      setClipsByProject((prev) => ({ ...prev, [project.id]: detail.clips ?? [] }));
      setExpandedProjectId(project.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load clip content for this project.");
    } finally {
      setContentLoadingId("");
    }
  }, [expandedProjectId]);

  const copyText = useCallback(async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      window.setTimeout(() => setCopiedKey((current) => (current === key ? "" : current)), 2000);
    } catch {
      setError("Could not copy text to clipboard.");
    }
  }, []);

  const saveClip = useCallback(async (clip: Clip) => {
    if (savingClipId) return;
    setSavingClipId(clip.id);
    setError("");
    setSavedClipId("");
    try {
      const outcome = await saveClipToUserLocation(clip);
      if (outcome.saved) {
        setSavedClipId(clip.id);
        window.setTimeout(() => setSavedClipId((current) => (current === clip.id ? "" : current)), 2000);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save this short.");
    } finally {
      setSavingClipId("");
    }
  }, [savingClipId]);

  const refreshClipSeo = useCallback(async (projectId: string, clip: Clip) => {
    setRefreshingSeoId(clip.id);
    setError("");
    try {
      const updated = await projectsApi.refreshSeo(clip.id);
      setClipsByProject((prev) => ({
        ...prev,
        [projectId]: (prev[projectId] ?? []).map((item) => (item.id === clip.id ? updated : item)),
      }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not regenerate SEO content.");
    } finally {
      setRefreshingSeoId("");
    }
  }, []);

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
              const contentLoading = contentLoadingId === project.id;
              const isExpanded = expandedProjectId === project.id;
              const projectClips = clipsByProject[project.id] ?? [];
              return (
                <article key={project.id} className="history-card">
                  <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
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
                          <p className="mt-2 text-xs text-amber-300">{project.failed_clips} failed clip{project.failed_clips === 1 ? "" : "s"}. Open the project or Content view for details.</p>
                        )}
                        <p className="mt-3 text-[10px] text-zinc-600">Created {createdLabel(project.created_at)}</p>
                      </div>
                    </div>
                    <div className="flex flex-wrap shrink-0 gap-2">
                      <button
                        className={`history-action-button ${isExpanded ? "border-emerald-600 text-emerald-300" : ""}`}
                        onClick={() => void toggleContentView(project)}
                        disabled={contentLoading}
                        aria-expanded={isExpanded}
                      >
                        {contentLoading ? <Loader2 className="h-4 w-4 animate-spin" /> : <FileText className="h-4 w-4" />} Content view
                      </button>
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
                  </div>

                  {isExpanded && (
                    <div className="border-t border-zinc-800/80 pt-4">
                      <div className="mb-3 flex items-center justify-between">
                        <h4 className="text-xs font-semibold uppercase tracking-wider text-zinc-400">
                          Output clips SEO content ({projectClips.length})
                        </h4>
                        <button
                          type="button"
                          className="text-xs text-zinc-500 hover:text-zinc-200"
                          onClick={() => setExpandedProjectId(null)}
                        >
                          Close
                        </button>
                      </div>
                      {projectClips.length === 0 ? (
                        <p className="rounded-lg border border-dashed border-zinc-800 bg-black/20 px-4 py-4 text-xs text-zinc-500">
                          No output clips were saved for this project.
                        </p>
                      ) : (
                        <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                          {projectClips.map((clip) => {
                            const seoTitle = (clip.seo_title || clip.title || "").trim();
                            const seoDescription = (clip.seo_description || clip.rationale || "").trim();
                            const fileName = clip.video_path
                              ? clip.video_path.split(/[\\/]/).pop() || sanitizeClipFilename(clip.title, clip.id)
                              : sanitizeClipFilename(clip.title, clip.id);
                            const ready = clip.status === "ready" && Boolean(clip.video_path);
                            const titleCopyKey = `${clip.id}:title`;
                            const descCopyKey = `${clip.id}:desc`;
                            return (
                              <div key={clip.id} className="flex flex-col gap-3 rounded-xl border border-zinc-800 bg-[#0b110f] p-3.5">
                                <div className="flex items-start justify-between gap-2">
                                  <div className="min-w-0">
                                    <div className="flex flex-wrap items-center gap-2">
                                      <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[10px] font-bold text-emerald-300">
                                        {clip.hook_score}
                                      </span>
                                      <span className={`rounded-full border px-2 py-0.5 font-mono text-[9px] uppercase ${statusClasses(clip.status)}`}>
                                        {clip.status}
                                      </span>
                                      <span className="font-mono text-[10px] text-zinc-500">{clip.output_format || "9:16"}</span>
                                      <span className="font-mono text-[10px] text-zinc-500">{clipTimeRange(clip)}</span>
                                    </div>
                                    <p className="mt-1.5 truncate text-sm font-medium text-zinc-100" title={clip.title}>
                                      {clip.title}
                                    </p>
                                    <p className="mt-0.5 truncate font-mono text-[10px] text-zinc-500" title={clip.video_path || fileName}>
                                      File: {fileName}
                                    </p>
                                  </div>
                                  <button
                                    type="button"
                                    className="btn-secondary shrink-0 !px-2.5 !py-1 !text-[11px]"
                                    onClick={() => void refreshClipSeo(project.id, clip)}
                                    disabled={refreshingSeoId === clip.id}
                                    title="Regenerate SEO title and description"
                                  >
                                    {refreshingSeoId === clip.id ? <Loader2 className="h-3 w-3 animate-spin" /> : <Sparkles className="h-3 w-3" />}
                                    Refresh SEO
                                  </button>
                                </div>

                                <div className="space-y-2 rounded-lg border border-zinc-800/80 bg-black/25 p-2.5">
                                  <div>
                                    <div className="mb-1 flex items-center justify-between gap-2">
                                      <span className="font-mono text-[10px] uppercase tracking-wider text-zinc-500">SEO Title</span>
                                      <button
                                        type="button"
                                        className="inline-flex items-center gap-1 text-[11px] text-emerald-300 hover:text-emerald-200"
                                        onClick={() => void copyText(titleCopyKey, seoTitle)}
                                      >
                                        {copiedKey === titleCopyKey ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
                                        {copiedKey === titleCopyKey ? "Copied" : "Copy"}
                                      </button>
                                    </div>
                                    <p className="select-text text-xs font-medium text-zinc-200">{seoTitle}</p>
                                  </div>

                                  <div className="border-t border-zinc-800/70 pt-2">
                                    <div className="mb-1 flex items-center justify-between gap-2">
                                      <span className="font-mono text-[10px] uppercase tracking-wider text-zinc-500">SEO Description</span>
                                      <button
                                        type="button"
                                        className="inline-flex items-center gap-1 text-[11px] text-emerald-300 hover:text-emerald-200"
                                        onClick={() => void copyText(descCopyKey, seoDescription)}
                                      >
                                        {copiedKey === descCopyKey ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
                                        {copiedKey === descCopyKey ? "Copied" : "Copy"}
                                      </button>
                                    </div>
                                    <p className="select-text whitespace-pre-line text-xs leading-relaxed text-zinc-400">
                                      {seoDescription}
                                    </p>
                                  </div>
                                </div>

                                {clip.status === "error" && clip.error && (
                                  <p className="text-[11px] text-red-300">{clip.error}</p>
                                )}

                                <div className="mt-auto flex flex-wrap items-center gap-2">
                                  <button
                                    type="button"
                                    className="btn-secondary flex-1 !px-2.5 !py-1.5 !text-xs"
                                    onClick={() => onOpenClip(clip)}
                                    disabled={!ready}
                                  >
                                    <ExternalLink className="h-3.5 w-3.5" /> Play
                                  </button>
                                  <button
                                    type="button"
                                    className="btn-secondary flex-1 !px-2.5 !py-1.5 !text-xs"
                                    onClick={() => void saveClip(clip)}
                                    disabled={!ready || savingClipId === clip.id}
                                  >
                                    {savingClipId === clip.id ? (
                                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                    ) : savedClipId === clip.id ? (
                                      <Check className="h-3.5 w-3.5 text-emerald-400" />
                                    ) : (
                                      <Download className="h-3.5 w-3.5" />
                                    )}
                                    {savingClipId === clip.id ? "Saving…" : savedClipId === clip.id ? "Saved" : "Save As"}
                                  </button>
                                  {onPublishClip && (
                                    <button
                                      type="button"
                                      className="btn-secondary flex-1 !px-2.5 !py-1.5 !text-xs"
                                      onClick={() => onPublishClip(clip)}
                                      disabled={!ready}
                                    >
                                      <CloudUpload className="h-3.5 w-3.5" /> Publish
                                    </button>
                                  )}
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  )}
                </article>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
