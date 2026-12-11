import type {
  CaptionConfig,
  Clip,
  CropConfig,
  EngineSettings,
  JobEvent,
  LicenseState,
  Project,
  OutputFormat,
  PublishHistoryItem,
  PublishResult,
  UgcScript,
  WordTimestamp,
} from "../types";

/**
 * Backend access layer. The engine runs on 127.0.0.1 with a port assigned by
 * the Rust supervisor (base 18080); the port is resolved through the Tauri
 * command `get_backend_connection` and cached. Plain browser development uses
 * the same-origin Vite proxy so API, events and media work over the local network.
 */

interface BackendConnection { port: number; token: string; ready: boolean; error: string }
let connection: BackendConnection | null = null;

export function clearBackendCache(): void {
  connection = null;
}

async function getBackendConnection(): Promise<BackendConnection> {
  if (connection) return connection;
  const { invoke, isTauri } = await import("@tauri-apps/api/core");
  if (!isTauri()) {
    if (!import.meta.env.DEV) throw new Error("Open ElectroShorts through the desktop application.");
    return { port: 18080, token: "", ready: true, error: "" };
  }
  const current = await invoke<BackendConnection>("get_backend_connection");
  if (!current.ready || current.port < 1 || !current.token) {
    throw new Error(current.error || "The local engine is starting.");
  }
  connection = current;
  return current;
}

export async function getBackendPort(): Promise<number> {
  return (await getBackendConnection()).port;
}

export async function getBackendBase(): Promise<string> {
  if (import.meta.env.DEV && typeof window !== "undefined") {
    const { isTauri } = await import("@tauri-apps/api/core");
    if (!isTauri()) return window.location.origin;
  }
  const port = await getBackendPort();
  return `http://127.0.0.1:${port}`;
}

export class ApiError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const base = await getBackendBase();
  const current = await getBackendConnection();
  const headers = new Headers(init?.headers);
  if (current.token) headers.set("X-Electro-Token", current.token);
  let response: Response;
  try {
    response = await fetch(`${base}${path}`, { ...init, headers, signal: init?.signal ?? AbortSignal.timeout(30_000) });
  } catch (error) {
    throw new ApiError(0, "ENGINE_UNREACHABLE", "ElectroShorts engine is not reachable. Is the app still starting up?");
  }
  if (!response.ok) {
    if (response.status === 401) clearBackendCache();
    let code = "HTTP_ERROR";
    let message = `Request failed (HTTP ${response.status}).`;
    try {
      const payload = await response.json();
      const detail = payload?.detail;
      if (typeof detail === "string") {
        message = detail;
      } else if (detail && typeof detail === "object") {
        code = detail.error ?? code;
        message = detail.message ?? message;
      }
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(response.status, code, message);
  }
  return (await response.json()) as T;
}

function jsonInit(method: string, body: unknown): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

// ---------------------------------------------------------------------------
// Health
// ---------------------------------------------------------------------------

export interface HealthInfo {
  status: string;
  version: string;
  ffmpeg: boolean;
  face_tracking: {
    available: boolean;
    provider: string;
    version: string;
    error: string;
  };
  license: LicenseState;
  settings: EngineSettings;
}

export const healthApi = {
  check: () => request<HealthInfo>("/api/health"),
};

// ---------------------------------------------------------------------------
// Licensing
// ---------------------------------------------------------------------------

export const licenseApi = {
  status: () => request<LicenseState>("/api/license/status"),
  activate: (licenseKey: string) =>
    request<LicenseState>("/api/license/activate", jsonInit("POST", { license_key: licenseKey })),
  revalidate: () => request<LicenseState>("/api/license/revalidate", jsonInit("POST", {})),
  deactivate: () => request<LicenseState>("/api/license/deactivate", jsonInit("POST", {})),
};

// ---------------------------------------------------------------------------
// Projects (local video-to-shorts pipeline)
// ---------------------------------------------------------------------------

export interface CreateProjectPayload {
  source_type: "file" | "url";
  source_value: string;
  title?: string;
  subtitle_style?: string;
  subtitle_font?: string;
  hw_encoder?: string;
  processing_mode?: "offline" | "fast_cloud";
  priority_clip_count?: number;
  output_format: OutputFormat;
  crop_config?: CropConfig;
  caption_config?: CaptionConfig;
}

export interface SourcePreviewResponse {
  image_data_url: string;
  width: number;
  height: number;
  duration: number;
}

export interface ClipCaptionsResponse {
  clip_id: string;
  source_type: "file" | "url";
  source_value: string;
  start_time: number;
  end_time: number;
  output_format: OutputFormat;
  layout_type: Clip["layout_type"];
  words: WordTimestamp[];
  crop_config: CropConfig | null;
  caption_config: CaptionConfig | null;
}

export const sourceApi = {
  previewFrame: (payload: { source_type: "file" | "url"; source_value: string; at_seconds?: number }) =>
    request<SourcePreviewResponse>("/api/source/preview-frame", jsonInit("POST", payload)),
  detectFacecam: (imageDataUrl: string) =>
    request<{ facecam: CropConfig["facecam"] | null }>(
      "/api/source/detect-facecam",
      jsonInit("POST", { image_data_url: imageDataUrl }),
    ),
};

export const projectsApi = {
  create: (payload: CreateProjectPayload) =>
    request<{ project_id: string; job_id: string }>("/api/projects", jsonInit("POST", payload)),
  list: () => request<Project[]>("/api/projects"),
  get: (projectId: string) =>
    request<Project & { clips: Clip[]; transcript?: { words: unknown[]; segments: unknown[] } | null }>(
      `/api/projects/${projectId}`,
    ),
  remove: (projectId: string) => request<{ deleted: string }>(`/api/projects/${projectId}`, { method: "DELETE" }),
  rerender: (
    clipId: string,
    options: {
      layout_type?: string;
      subtitle_style?: string;
      subtitle_font?: string;
      hw_encoder?: string;
      crop_config?: CropConfig;
      caption_config?: CaptionConfig;
      custom_words?: WordTimestamp[];
    },
  ) => request<{ job_id: string; clip_id: string }>(`/api/clips/${clipId}/rerender`, jsonInit("POST", options)),
  clipCaptions: (clipId: string) => request<ClipCaptionsResponse>(`/api/clips/${clipId}/captions`),
  saveClip: (clipId: string, destination: string) =>
    request<{ saved_path: string; filename: string }>(`/api/clips/${clipId}/save`, jsonInit("POST", { destination })),
  refreshSeo: (clipId: string) =>
    request<Clip>(`/api/clips/${clipId}/seo`, jsonInit("POST", {})),
};

// ---------------------------------------------------------------------------
// UGC avatar studio
// ---------------------------------------------------------------------------

export const ugcApi = {
  script: (payload: { product_url: string; product_brief: string; tone: string; audience: string }) =>
    request<{ script: UgcScript }>("/api/ugc/script", jsonInit("POST", payload)),
  avatar: (payload: { script: UgcScript; avatar: Record<string, unknown>; lipsync_provider: string }) =>
    request<{ job_id: string }>("/api/ugc/avatar", jsonInit("POST", payload)),
};

// ---------------------------------------------------------------------------
// Dubbing
// ---------------------------------------------------------------------------

export const dubbingApi = {
  start: (payload: {
    source_type: "clip" | "file";
    clip_id?: string;
    file_path?: string;
    target_language: string;
    voice_id?: string;
    ducking: boolean;
    ducking_db: number;
  }) => request<{ job_id: string }>("/api/dubbing", jsonInit("POST", payload)),
};

// ---------------------------------------------------------------------------
// Publishing
// ---------------------------------------------------------------------------

export const publishApi = {
  publish: (payload: { clip_id: string; title: string; description: string }) =>
    request<PublishResult>("/api/publish", jsonInit("POST", payload)),
  history: () => request<PublishHistoryItem[]>("/api/publish"),
  html: (publishId: string) => request<{ id: string; html: string }>(`/api/publish/${publishId}/html`),
};

// ---------------------------------------------------------------------------
// Settings
// ---------------------------------------------------------------------------

export const settingsApi = {
  get: () => request<EngineSettings>("/api/settings"),
  update: (values: Record<string, string>) =>
    request<EngineSettings>("/api/settings", jsonInit("POST", { values })),
};

// ---------------------------------------------------------------------------
// SSE job subscription
// ---------------------------------------------------------------------------

export function subscribeJob(jobId: string, onEvent: (event: JobEvent) => void): { close: () => void } {
  let source: EventSource | null = null;
  let closed = false;
  let terminalReceived = false;
  let retryTimer: ReturnType<typeof setTimeout> | null = null;
  let retryDelay = 1500;
  let lastEventId = 0;

  const scheduleReconnect = () => {
    if (closed || terminalReceived || retryTimer) return;
    retryTimer = setTimeout(() => {
      retryTimer = null;
      connect();
    }, retryDelay);
    retryDelay = Math.min(retryDelay * 2, 12_000);
  };

  const connect = () => {
    if (closed || terminalReceived) return;
    getBackendBase()
      .then((base) => {
        if (closed || terminalReceived) return;
        const current = connection;
        source = new EventSource(`${base}/api/jobs/${jobId}/events?after_event_id=${lastEventId}&session=${encodeURIComponent(current?.token ?? "")}`);
        source.onopen = () => {
          retryDelay = 1500;
        };
        source.onmessage = (message) => {
          try {
            const event = JSON.parse(message.data) as JobEvent;
            const eventId = Number(message.lastEventId || event.event_id || 0);
            if (eventId > 0 && eventId <= lastEventId) return;
            onEvent(event);
            if (Number.isSafeInteger(eventId) && eventId > 0) lastEventId = eventId;
            if (event.type === "done" || event.type === "error") {
              terminalReceived = true;
              closed = true;
              if (retryTimer) clearTimeout(retryTimer);
              retryTimer = null;
              source?.close();
              source = null;
            }
          } catch {
            /* ignore malformed frames */
          }
        };
        source.onerror = () => {
          source?.close();
          source = null;
          scheduleReconnect();
        };
      })
      .catch(() => {
        scheduleReconnect();
      });
  };

  connect();
  return {
    close: () => {
      closed = true;
      if (retryTimer) clearTimeout(retryTimer);
      retryTimer = null;
      source?.close();
      source = null;
    },
  };
}

// ---------------------------------------------------------------------------
// Media URLs (clip streaming + thumbnails)
// ---------------------------------------------------------------------------

export async function clipStreamUrl(clipId: string): Promise<string> {
  return mediaUrl(`/api/clips/${encodeURIComponent(clipId)}/stream`);
}

export async function projectSourceStreamUrl(projectId: string): Promise<string> {
  return mediaUrl(`/api/projects/${encodeURIComponent(projectId)}/source/stream`);
}

export async function clipThumbUrl(clipId: string): Promise<string> {
  return mediaUrl(`/api/clips/${encodeURIComponent(clipId)}/thumb`);
}

export async function clipDownloadUrl(clipId: string): Promise<string> {
  return mediaUrl(`/api/clips/${encodeURIComponent(clipId)}/download`);
}

const WINDOWS_RESERVED_NAMES = new Set([
  "CON", "PRN", "AUX", "NUL",
  ...Array.from({ length: 9 }, (_, i) => `COM${i + 1}`),
  ...Array.from({ length: 9 }, (_, i) => `LPT${i + 1}`),
]);

export function sanitizeClipFilename(title: string, fallbackId = "clip"): string {
  const withoutInvalid = String(title || "")
    .replace(/[<>:"/\\|?*\u0000-\u001f]+/g, " ")
    .replace(/\s+/g, " ")
    .replace(/^[. ]+|[. ]+$/g, "");
  const cleanFallback =
    String(fallbackId || "clip")
      .replace(/[<>:"/\\|?*\u0000-\u001f]+/g, "_")
      .trim() || "clip";
  let stem = withoutInvalid || cleanFallback;
  if (stem.length > 120) stem = stem.slice(0, 120).replace(/[. ]+$/g, "") || "clip";
  if (WINDOWS_RESERVED_NAMES.has(stem.toUpperCase())) stem = `${stem}_clip`;
  return `${stem}.mp4`;
}

export async function saveClipToUserLocation(
  clip: Pick<Clip, "id" | "title" | "video_path">,
): Promise<{ saved: boolean; path?: string; filename: string }> {
  const filename = sanitizeClipFilename(clip.title, `clip_${clip.id.slice(0, 8)}`);
  const { isTauri } = await import("@tauri-apps/api/core");
  if (isTauri()) {
    const { save } = await import("@tauri-apps/plugin-dialog");
    const lastSep = Math.max(clip.video_path.lastIndexOf("\\"), clip.video_path.lastIndexOf("/"));
    const folder = lastSep > 0 ? clip.video_path.slice(0, lastSep) : "";
    const defaultPath = folder
      ? `${folder}${folder.includes("\\") ? "\\" : "/"}${filename}`
      : filename;
    const destination = await save({
      title: "Save short as",
      defaultPath,
      filters: [{ name: "MP4 Video", extensions: ["mp4"] }],
    });
    if (!destination) return { saved: false, filename };
    const result = await projectsApi.saveClip(clip.id, destination);
    return { saved: true, path: result.saved_path, filename: result.filename };
  }

  const downloadUrl = await clipDownloadUrl(clip.id);
  const link = document.createElement("a");
  link.href = downloadUrl;
  link.download = filename;
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  link.remove();
  return { saved: true, filename };
}

export async function jobResultUrl(jobId: string): Promise<string> {
  return mediaUrl(`/api/jobs/${encodeURIComponent(jobId)}/result/stream`);
}

async function mediaUrl(path: string): Promise<string> {
  const base = await getBackendBase();
  const current = await getBackendConnection();
  return `${base}${path}?session=${encodeURIComponent(current.token)}`;
}
