export type ViewId = "clipper" | "studio" | "dubbing" | "gallery" | "history";
export type OutputFormat = "9:16" | "1:1" | "16:9";

export interface WordTimestamp {
  word: string;
  start: number;
  end: number;
  probability?: number;
}

export interface Clip {
  id: string;
  project_id: string;
  title: string;
  start_time: number;
  end_time: number;
  hook_score: number;
  rationale: string;
  detection_provider: string;
  layout_type: "solo" | "split";
  output_format: OutputFormat;
  status: "queued" | "tracking" | "rendering" | "ready" | "error";
  video_path: string;
  thumb_path: string;
  subtitle_path: string;
  seo_title?: string;
  seo_description?: string;
  error: string;
  created_at: string;
}

export interface Project {
  id: string;
  title: string;
  source_type: "file" | "url";
  source_value: string;
  status: string;
  duration: number;
  output_format: OutputFormat;
  output_width: number;
  output_height: number;
  processing_seconds: number;
  processing_started_at: string | null;
  completed_at: string | null;
  total_clips?: number;
  ready_clips?: number;
  failed_clips?: number;
  language: string;
  error: string;
  created_at: string;
}

export type StageName =
  | "ingest"
  | "transcribe"
  | "highlights"
  | "download"
  | "tracking"
  | "render"
  | "ugc"
  | "dubbing";

export type StageStatus = "running" | "done" | "error";

export interface JobEvent {
  event_id?: number;
  type: "stage" | "clip" | "done" | "error";
  stage?: StageName;
  status?: StageStatus;
  progress?: number;
  message?: string;
  clip?: Clip;
  result?: Record<string, unknown>;
  ready_clips?: number;
  failed_clips?: number;
  total_clips?: number;
  priority_complete?: boolean;
  stage_timings?: Record<string, number>;
  detection_provider?: string;
  transcription_provider?: string;
}

export interface JobHandle {
  jobId: string;
  close: () => void;
}

export interface LicenseState {
  valid: boolean;
  source: "none" | "cache" | "server" | "expired" | "invalid" | "error" | "device_mismatch" | "verification_required" | "dev_test";
  instance_id: string;
  fingerprint_id: string;
  instance_name: string;
  email: string;
  status: string;
  expires_at: string;
  needs_revalidation: boolean;
  has_activation: boolean;
  needs_verification: boolean;
  current_app_version: string;
  last_license_verified_app_version: string;
  error: string;
}

export interface EngineSettings {
  version: string;
  license_api_url: string;
  home: string;
  db_path: string;
  whisper_model: string;
  processing_mode: "offline" | "fast_cloud";
  default_processing_mode: "offline" | "fast_cloud";
  priority_clip_count: string;
  youtube_cookie_browser: "none" | "firefox" | "chrome" | "edge";
  youtube_cookie_profile: string;
  hw_encoder: string;
  highlight_count: string;
  subtitle_font: string;
  subtitle_style: string;
  target_language: string;
  public_base_url: string;
  r2_endpoint: string;
  r2_bucket: string;
  output_dir: string;
  has_gemini_key: boolean;
  has_groq_key: boolean;
  has_assemblyai_key: boolean;
  has_elevenlabs_key: boolean;
  has_fal_key: boolean;
  has_synclabs_key: boolean;
  has_r2_credentials: boolean;
  has_huggingface_token?: boolean;
  has_elevenlabs_voice: boolean;
  has_cloned_voice: boolean;
  restart_required?: boolean;
}

export interface UgcScriptBlock {
  text: string;
  visual_direction: string;
}

export interface UgcScript {
  hook: UgcScriptBlock;
  problem: UgcScriptBlock;
  solution: UgcScriptBlock;
  cta: UgcScriptBlock;
}

export interface PublishResult {
  publish_id: string;
  video_url: string;
  thumb_url: string;
  page_url: string;
}

export interface PublishHistoryItem {
  id: string;
  clip_id: string;
  provider: string;
  video_url: string;
  thumb_url: string;
  page_url: string;
  title: string;
  created_at: string;
}

export const STAGE_LABELS: Record<StageName, string> = {
  ingest: "Ingest & probe",
  transcribe: "Audio transcription",
  highlights: "AI hook detection",
  download: "Targeted 720p slices",
  tracking: "Face tracking",
  render: "Render selected format",
  ugc: "UGC avatar pipeline",
  dubbing: "Dubbing pipeline",
};
