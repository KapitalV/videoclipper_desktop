export type ViewId = "clipper" | "studio" | "dubbing" | "gallery" | "history";
export type OutputFormat = "9:16" | "1:1" | "16:9";

export type CropMode = "auto" | "center" | "gaming_top_facecam" | "gaming_bottom_facecam";
export type RegionFit = "cover" | "contain_blur" | "contain_black" | "stretch";

export interface NormalizedRegion {
  x: number;
  y: number;
  w: number;
  h: number;
  fit: RegionFit;
}

export interface CropConfig {
  mode: CropMode;
  center: NormalizedRegion;
  facecam: NormalizedRegion;
  gameplay: NormalizedRegion;
  split_ratio: number;
  facecam_position: "top" | "bottom";
}

export type CaptionPresetId = "mrbeast" | "hormozi" | "cyan_pop" | "gaming_neon" | "minimal_pill" | "custom";
export type CaptionPositionPreset = "lower_third" | "center" | "seam" | "top" | "custom";

export interface CaptionConfig {
  enabled: boolean;
  preset: CaptionPresetId;
  font: string;
  font_size: number;
  base_color: string;
  highlight_color: string;
  outline_color: string;
  outline_width: number;
  box_enabled: boolean;
  box_color: string;
  box_opacity: number;
  uppercase: boolean;
  words_per_line: number;
  active_scale: number;
  position_preset: CaptionPositionPreset;
  y_pct: number | null;
}

export const DEFAULT_CROP_CONFIG: CropConfig = {
  mode: "auto",
  center: { x: 0.0, y: 0.0, w: 1.0, h: 1.0, fit: "cover" },
  facecam: { x: 0.02, y: 0.62, w: 0.28, h: 0.34, fit: "cover" },
  gameplay: { x: 0.0, y: 0.0, w: 1.0, h: 1.0, fit: "contain_blur" },
  split_ratio: 0.5,
  facecam_position: "top",
};

export const CAPTION_FONT_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "Impact", label: "Impact (Classic)" },
  { value: "Montserrat Black", label: "Montserrat Black" },
  { value: "Anton", label: "Anton Bold" },
  { value: "Poppins ExtraBold", label: "Poppins ExtraBold" },
  { value: "Bangers", label: "Bangers (Gaming)" },
  { value: "Inter Bold", label: "Inter Bold (Clean)" },
];

export interface CaptionPresetMeta {
  id: Exclude<CaptionPresetId, "custom">;
  label: string;
  badge: string;
  config: Omit<CaptionConfig, "enabled" | "position_preset" | "y_pct">;
}

export const CAPTION_PRESETS: CaptionPresetMeta[] = [
  {
    id: "mrbeast",
    label: "MrBeast Pop",
    badge: "Viral Yellow",
    config: {
      preset: "mrbeast",
      font: "Montserrat Black",
      font_size: 78,
      base_color: "#FFFFFF",
      highlight_color: "#FFD700",
      outline_color: "#000000",
      outline_width: 3.5,
      box_enabled: false,
      box_color: "#000000",
      box_opacity: 0.65,
      uppercase: true,
      words_per_line: 3,
      active_scale: 114,
    },
  },
  {
    id: "hormozi",
    label: "Hormozi Neon",
    badge: "2-Word Green",
    config: {
      preset: "hormozi",
      font: "Montserrat Black",
      font_size: 82,
      base_color: "#FFFFFF",
      highlight_color: "#39FF14",
      outline_color: "#000000",
      outline_width: 4.0,
      box_enabled: false,
      box_color: "#000000",
      box_opacity: 0.65,
      uppercase: true,
      words_per_line: 2,
      active_scale: 116,
    },
  },
  {
    id: "cyan_pop",
    label: "Shorts Cyan",
    badge: "Electric Cyan",
    config: {
      preset: "cyan_pop",
      font: "Poppins ExtraBold",
      font_size: 74,
      base_color: "#FFFFFF",
      highlight_color: "#00E5FF",
      outline_color: "#0A0A0C",
      outline_width: 3.5,
      box_enabled: false,
      box_color: "#000000",
      box_opacity: 0.6,
      uppercase: false,
      words_per_line: 3,
      active_scale: 112,
    },
  },
  {
    id: "gaming_neon",
    label: "Gaming Esports",
    badge: "Neon Red",
    config: {
      preset: "gaming_neon",
      font: "Bangers",
      font_size: 86,
      base_color: "#FFFFFF",
      highlight_color: "#FF2E54",
      outline_color: "#000000",
      outline_width: 4.5,
      box_enabled: false,
      box_color: "#000000",
      box_opacity: 0.65,
      uppercase: true,
      words_per_line: 3,
      active_scale: 115,
    },
  },
  {
    id: "minimal_pill",
    label: "Dark Pill",
    badge: "Clean Box",
    config: {
      preset: "minimal_pill",
      font: "Inter Bold",
      font_size: 62,
      base_color: "#FFFFFF",
      highlight_color: "#FFD700",
      outline_color: "#111114",
      outline_width: 2.0,
      box_enabled: true,
      box_color: "#000000",
      box_opacity: 0.72,
      uppercase: false,
      words_per_line: 4,
      active_scale: 108,
    },
  },
];

export const DEFAULT_CAPTION_CONFIG: CaptionConfig = {
  enabled: true,
  ...CAPTION_PRESETS[0].config,
  position_preset: "lower_third",
  y_pct: null,
};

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
  layout_type: "solo" | "split" | "center" | "gaming_split";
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
