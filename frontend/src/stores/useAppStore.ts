import { create } from "zustand";
import {
  DEFAULT_CAPTION_CONFIG,
  DEFAULT_CROP_CONFIG,
  type CaptionConfig,
  type Clip,
  type CropConfig,
  type JobEvent,
  type OutputFormat,
  type StageName,
  type StageStatus,
  type ViewId,
} from "../types";
import { subscribeJob } from "../lib/api";

export interface JobProgress {
  jobId: string;
  kind: "pipeline" | "ugc" | "dubbing" | "render";
  projectId?: string;
  stages: Partial<Record<StageName, { status: StageStatus; progress: number; message: string }>>;
  overall: number;
  readyClips: number;
  failedClips: number;
  totalClips: number;
  priorityComplete: boolean;
  stageTimings: Record<string, number>;
  detectionProvider: string;
  transcriptionProvider: string;
  error?: string;
  done: boolean;
}

export interface ResultVideo {
  jobId: string;
  url: string;
  kind: "ugc" | "dubbing";
}

interface AppState {
  activeView: ViewId;
  settingsOpen: boolean;
  engineOnline: boolean;
  engineError: string;
  currentProjectId: string | null;
  currentSource: { type: "file" | "url"; value: string } | null;
  currentOutputFormat: OutputFormat;
  clips: Clip[];
  activeJobs: Record<string, JobProgress>;
  resultVideos: ResultVideo[];
  publishClipId: string | null;
  advancedFramingEnabled: boolean;
  draftSource: { type: "file" | "url"; value: string } | null;
  draftCropConfig: CropConfig;
  draftCaptionConfig: CaptionConfig;
  editingClipId: string | null;

  setView: (view: ViewId) => void;
  setSettingsOpen: (open: boolean) => void;
  setEngineOnline: (online: boolean) => void;
  setEngineError: (error: string) => void;
  setCurrentProject: (projectId: string | null) => void;
  setCurrentSource: (source: { type: "file" | "url"; value: string } | null) => void;
  setCurrentOutputFormat: (format: OutputFormat) => void;
  setClips: (clips: Clip[]) => void;
  upsertClip: (clip: Clip) => void;
  setPublishClipId: (clipId: string | null) => void;
  setAdvancedFramingEnabled: (enabled: boolean) => void;
  setDraftSource: (source: { type: "file" | "url"; value: string } | null) => void;
  setDraftCropConfig: (updater: CropConfig | ((prev: CropConfig) => CropConfig)) => void;
  setDraftCaptionConfig: (updater: CaptionConfig | ((prev: CaptionConfig) => CaptionConfig)) => void;
  setEditingClipId: (clipId: string | null) => void;

  watchJob: (jobId: string, kind: "pipeline" | "ugc" | "dubbing" | "render", projectId?: string) => void;
  dismissJob: (jobId: string) => void;
  resetJobs: () => void;
}

const clipStatusRank: Record<Clip["status"], number> = {
  queued: 0,
  tracking: 1,
  rendering: 2,
  error: 3,
  ready: 4,
};

function mergeClip(clips: Clip[], incoming: Clip, newRender = false): Clip[] {
  const index = clips.findIndex((existing) => existing.id === incoming.id);
  if (index === -1) return [...clips, incoming];

  const existing = clips[index];
  // SSE reconnects can replay the job from its first event. Never let an older
  // queued/tracking/rendering frame roll a completed card back into a spinner.
  if (!newRender && clipStatusRank[incoming.status] < clipStatusRank[existing.status]) return clips;

  const next = [...clips];
  next[index] = incoming;
  return next;
}

const jobSubscriptions = new Map<string, { close: () => void }>();

function applyEvent(progress: JobProgress, event: JobEvent): JobProgress {
  const next: JobProgress = { ...progress, stages: { ...progress.stages } };
  if (typeof event.ready_clips === "number") next.readyClips = event.ready_clips;
  if (typeof event.failed_clips === "number") next.failedClips = event.failed_clips;
  if (typeof event.total_clips === "number") next.totalClips = event.total_clips;
  if (typeof event.priority_complete === "boolean") next.priorityComplete = event.priority_complete;
  if (event.stage_timings) next.stageTimings = { ...event.stage_timings };
  if (event.detection_provider) next.detectionProvider = event.detection_provider;
  if (event.transcription_provider) next.transcriptionProvider = event.transcription_provider;
  if (event.type === "stage" && event.stage) {
    next.stages[event.stage] = {
      status: event.status ?? "running",
      progress: event.progress ?? 0,
      message: event.message ?? "",
    };
    // The engine emits fractions of the entire job, not per-stage fractions.
    next.overall = Math.max(next.overall, Math.min(1, event.progress ?? 0));
  } else if (event.type === "error") {
    next.error = event.message ?? "Unknown engine error";
    next.done = true;
  } else if (event.type === "done") {
    next.done = true;
    next.overall = 1;
  }
  if (next.done) {
    for (const [key, stage] of Object.entries(next.stages)) {
      if (stage?.status === "running") {
        next.stages[key as StageName] = { ...stage, status: next.error ? "error" : "done" };
      }
    }
  }
  return next;
}

export const useAppStore = create<AppState>((set) => ({
  activeView: "clipper",
  settingsOpen: false,
  engineOnline: false,
  engineError: "",
  currentProjectId: null,
  currentSource: null,
  currentOutputFormat: "9:16",
  clips: [],
  activeJobs: {},
  resultVideos: [],
  publishClipId: null,
  advancedFramingEnabled: false,
  draftSource: null,
  draftCropConfig: DEFAULT_CROP_CONFIG,
  draftCaptionConfig: DEFAULT_CAPTION_CONFIG,
  editingClipId: null,

  setView: (view) => set({ activeView: view }),
  setSettingsOpen: (open) => set({ settingsOpen: open }),
  setEngineOnline: (online) => set({ engineOnline: online }),
  setEngineError: (error) => set({ engineError: error }),
  setCurrentProject: (projectId) => set({ currentProjectId: projectId }),
  setCurrentSource: (source) => set({ currentSource: source }),
  setCurrentOutputFormat: (format) => set({ currentOutputFormat: format }),
  setClips: (clips) => set({ clips }),
  upsertClip: (clip) =>
    set((state) => ({ clips: mergeClip(state.clips, clip) })),
  setPublishClipId: (clipId) => set({ publishClipId: clipId }),
  setAdvancedFramingEnabled: (enabled) => set({ advancedFramingEnabled: enabled }),
  setDraftSource: (source) => set({ draftSource: source }),
  setDraftCropConfig: (updater) =>
    set((state) => ({
      draftCropConfig: typeof updater === "function" ? updater(state.draftCropConfig) : updater,
    })),
  setDraftCaptionConfig: (updater) =>
    set((state) => ({
      draftCaptionConfig: typeof updater === "function" ? updater(state.draftCaptionConfig) : updater,
    })),
  setEditingClipId: (clipId) => set({ editingClipId: clipId }),

  watchJob: (jobId, kind, projectId) => {
    set((state) => ({
      activeJobs: {
        ...state.activeJobs,
        [jobId]: state.activeJobs[jobId] ?? {
            jobId,
            kind,
            projectId,
            stages: {},
            overall: 0,
            readyClips: 0,
            failedClips: 0,
            totalClips: 0,
            priorityComplete: false,
            stageTimings: {},
            detectionProvider: "",
            transcriptionProvider: "",
            done: false,
          },
      },
    }));

    if (jobSubscriptions.has(jobId)) return;

    const unsubscribe = subscribeJob(jobId, (event) => {
      set((state) => {
        const progress = state.activeJobs[jobId];
        if (!progress) return state;
        const updated = applyEvent(progress, event);
        const activeJobs = { ...state.activeJobs, [jobId]: updated };
        const clips = event.type === "clip" && event.clip && event.clip.project_id === state.currentProjectId
          ? mergeClip(state.clips, event.clip, kind === "render")
          : state.clips;
        let resultVideos = state.resultVideos;
        if (event.type === "done" && event.result && (kind === "ugc" || kind === "dubbing")) {
          const videoPath = event.result.video_path;
          if (typeof videoPath === "string") {
            resultVideos = [
              ...state.resultVideos.filter((v) => v.jobId !== jobId),
              { jobId, url: `/api/jobs/${jobId}/result/stream`, kind },
            ];
          }
        }
        return { activeJobs, resultVideos, clips };
      });
      if (event.type === "done" || event.type === "error") {
        jobSubscriptions.delete(jobId);
      }
    });
    jobSubscriptions.set(jobId, unsubscribe);
  },

  dismissJob: (jobId) => {
    jobSubscriptions.get(jobId)?.close();
    jobSubscriptions.delete(jobId);
    set((state) => {
      const activeJobs = { ...state.activeJobs };
      delete activeJobs[jobId];
      return { activeJobs };
    });
  },

  resetJobs: () => {
    jobSubscriptions.forEach((subscription) => subscription.close());
    jobSubscriptions.clear();
    set({ activeJobs: {}, resultVideos: [] });
  },
}));
