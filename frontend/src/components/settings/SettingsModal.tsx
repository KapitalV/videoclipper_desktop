import { useEffect, useState } from "react";
import { Eye, EyeOff, FolderOpen, KeyRound, Loader2, Pencil, RefreshCw, RotateCcw, Save, ServerCog, Trash2, X } from "lucide-react";
import type { EngineSettings } from "../../types";
import { ApiError, clearBackendCache, settingsApi } from "../../lib/api";
import { useAppStore } from "../../stores/useAppStore";

interface SettingsModalProps {
  open: boolean;
  onClose: () => void;
}

const API_KEY_FIELDS = new Set([
  "groq_api_key",
  "gemini_api_key",
  "assemblyai_api_key",
  "elevenlabs_api_key",
  "fal_key",
  "synclabs_api_key",
  "huggingface_token",
  "r2_access_key",
  "r2_secret_key",
]);

export default function SettingsModal({ open, onClose }: SettingsModalProps) {
  const [settings, setSettings] = useState<EngineSettings | null>(null);
  const [values, setValues] = useState<Record<string, string>>({});
  const [editingKeys, setEditingKeys] = useState<Record<string, boolean>>({});
  const [removedKeys, setRemovedKeys] = useState<Record<string, boolean>>({});
  const [visibleKeys, setVisibleKeys] = useState<Record<string, boolean>>({});
  const [saving, setSaving] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [saved, setSaved] = useState(false);
  const [restartRequired, setRestartRequired] = useState(false);
  const [error, setError] = useState("");
  const jobsRunning = useAppStore((state) => Object.values(state.activeJobs).some((job) => !job.done));

  const browseOutputDir = async () => {
    setError("");
    try {
      const { isTauri } = await import("@tauri-apps/api/core");
      if (!isTauri()) {
        setError("Folder browsing requires the desktop app; type or paste the folder path directly.");
        return;
      }
      const { open } = await import("@tauri-apps/plugin-dialog");
      const current = (values.output_dir ?? settings?.output_dir ?? "").trim();
      const selected = await open({
        directory: true,
        multiple: false,
        defaultPath: current || undefined,
        title: "Choose folder for saved output shorts",
      });
      if (typeof selected === "string" && selected.trim()) {
        update("output_dir", selected.trim());
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not open folder picker.");
    }
  };

  useEffect(() => {
    if (!open) return;
    setEditingKeys({});
    setRemovedKeys({});
    setVisibleKeys({});
    setValues({});
    void settingsApi
      .get()
      .then((loaded) => {
        setSettings(loaded);
        setRestartRequired(Boolean(loaded.restart_required));
      })
      .catch((err) => setError(err instanceof ApiError ? err.message : "Could not load settings."));
  }, [open]);

  if (!open) return null;

  const update = (key: string, value: string) => {
    setRemovedKeys((prev) => ({ ...prev, [key]: false }));
    setValues((prev) => ({ ...prev, [key]: value }));
  };

  const cancelKeyEdit = (key: string) => {
    setEditingKeys((prev) => ({ ...prev, [key]: false }));
    setRemovedKeys((prev) => ({ ...prev, [key]: false }));
    setVisibleKeys((prev) => ({ ...prev, [key]: false }));
    setValues((prev) => {
      const next = { ...prev };
      delete next[key];
      return next;
    });
  };

  const markKeyRemoved = (key: string) => {
    setEditingKeys((prev) => ({ ...prev, [key]: false }));
    setRemovedKeys((prev) => ({ ...prev, [key]: true }));
    setValues((prev) => ({ ...prev, [key]: "" }));
  };

  const save = async () => {
    setSaving(true);
    setError("");
    const payload: Record<string, string> = {};
    for (const [key, val] of Object.entries(values)) {
      if (API_KEY_FIELDS.has(key)) {
        if (removedKeys[key]) {
          payload[key] = "";
        } else if (val.trim()) {
          payload[key] = val.trim();
        }
      } else {
        payload[key] = val;
      }
    }
    const apiKeyEdited = Object.keys(payload).some((key) => API_KEY_FIELDS.has(key));
    try {
      const next = await settingsApi.update(payload);
      setSettings(next);
      setValues({});
      setEditingKeys({});
      setRemovedKeys({});
      setVisibleKeys({});
      setRestartRequired(Boolean(next.restart_required || apiKeyEdited));
      setSaved(true);
      setTimeout(() => setSaved(false), 2000);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Save failed.");
    } finally {
      setSaving(false);
    }
  };

  const restartApplication = async () => {
    if (jobsRunning || restarting) return;
    setRestarting(true);
    setError("");
    try {
      const { invoke, isTauri } = await import("@tauri-apps/api/core");
      if (isTauri()) {
        await invoke("restart_engine");
        clearBackendCache();
        window.location.reload();
        return;
      }
      setError("In browser dev mode, restart the backend process manually to load new API keys.");
      setRestarting(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err || "Restart failed."));
      setRestarting(false);
    }
  };

  const keyField = (key: string, label: string, placeholder: string, has: boolean | undefined) => {
    const pendingRemoval = Boolean(removedKeys[key]);
    const isEditing = Boolean(editingKeys[key]) || (!has && !pendingRemoval);
    const isVisible = Boolean(visibleKeys[key]);

    return (
      <div key={key}>
        <label className="mb-1 flex items-center justify-between text-xs text-zinc-500">
          <span>
            {label}{" "}
            {has !== undefined && (
              <span className={pendingRemoval ? "text-amber-400" : has ? "text-emerald-400" : "text-zinc-600"}>
                ({pendingRemoval ? "will remove on save" : has ? "saved" : "not set"})
              </span>
            )}
          </span>
        </label>

        {!isEditing && has ? (
          <div className="flex items-center gap-2">
            <div className="field flex-1 font-mono text-xs text-zinc-400">
              {pendingRemoval ? "Removed (pending save)" : "••••••••••••••••••••••••"}
            </div>
            {pendingRemoval ? (
              <button
                type="button"
                className="btn-secondary px-2.5 py-2 text-xs"
                onClick={() => cancelKeyEdit(key)}
              >
                Undo
              </button>
            ) : (
              <>
                <button
                  type="button"
                  className="btn-secondary flex items-center gap-1 px-2.5 py-2 text-xs"
                  onClick={() => {
                    setRemovedKeys((prev) => ({ ...prev, [key]: false }));
                    setEditingKeys((prev) => ({ ...prev, [key]: true }));
                  }}
                >
                  <Pencil className="h-3.5 w-3.5" /> Edit
                </button>
                <button
                  type="button"
                  className="btn-secondary flex items-center gap-1 px-2.5 py-2 text-xs text-red-300 hover:text-red-200"
                  onClick={() => markKeyRemoved(key)}
                  title="Remove saved key"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </>
            )}
          </div>
        ) : (
          <div className="flex items-center gap-2">
            <div className="relative flex-1">
              <input
                className="field pr-9 font-mono text-xs"
                type={isVisible ? "text" : "password"}
                placeholder={has ? `Enter new ${label} key...` : placeholder}
                value={values[key] ?? ""}
                onChange={(event) => update(key, event.target.value)}
                spellCheck={false}
                autoComplete="off"
              />
              <button
                type="button"
                className="absolute right-2.5 top-1/2 -translate-y-1/2 text-zinc-500 hover:text-zinc-300"
                onClick={() => setVisibleKeys((prev) => ({ ...prev, [key]: !isVisible }))}
                title={isVisible ? "Hide key" : "Show key"}
              >
                {isVisible ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
              </button>
            </div>
            {has && (
              <button
                type="button"
                className="btn-secondary px-2.5 py-2 text-xs"
                onClick={() => cancelKeyEdit(key)}
              >
                Cancel
              </button>
            )}
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="absolute inset-0 z-50 flex items-center justify-center bg-black/60 p-6" onClick={onClose}>
      <div
        className="panel max-h-[85vh] w-full max-w-lg overflow-y-auto p-6"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <h2 className="flex items-center gap-2 text-base font-semibold text-zinc-100">
            <ServerCog className="h-5 w-5 text-bolt" /> Settings
          </h2>
          <button className="rounded-lg p-1.5 text-zinc-500 hover:bg-ink-800 hover:text-zinc-200" onClick={onClose}>
            <X className="h-4 w-4" />
          </button>
        </div>

        {error && <p className="mb-3 rounded-lg bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}

        <section className="mb-5">
          <h3 className="mb-3 flex items-center gap-1.5 text-xs font-bold uppercase tracking-widest text-zinc-500">
            <KeyRound className="h-3.5 w-3.5" /> API keys <span className="normal-case text-zinc-600">(AES-256 / DPAPI encrypted at rest)</span>
          </h3>
          <div className="space-y-3">
            {keyField("groq_api_key", "Groq Whisper", "gsk_...", settings?.has_groq_key)}
            {keyField("gemini_api_key", "Google Gemini", "AIza…", settings?.has_gemini_key)}
            {keyField("assemblyai_api_key", "Assembly AI", "Paste Assembly AI key", settings?.has_assemblyai_key)}
            {keyField("elevenlabs_api_key", "ElevenLabs", "sk_…", settings?.has_elevenlabs_key)}
            {keyField("fal_key", "Fal.ai", "key_id:key_secret", settings?.has_fal_key)}
            {keyField("synclabs_api_key", "Sync Labs", "sl_…", settings?.has_synclabs_key)}
            {keyField("huggingface_token", "HuggingFace token (pyannote diarization, optional)", "hf_…", settings?.has_huggingface_token)}
          </div>
        </section>

        <section className="mb-5">
          <h3 className="mb-3 text-xs font-bold uppercase tracking-widest text-zinc-500">Engine</h3>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1 block text-xs text-zinc-500">Processing mode</label>
              <select
                className="field"
                value={values.processing_mode ?? settings?.processing_mode ?? "offline"}
                onChange={(event) => update("processing_mode", event.target.value)}
              >
                <option value="fast_cloud">Fast Cloud (Groq + targeted video)</option>
                <option value="offline">Offline (local transcription + local highlights)</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-zinc-500">Priority clips</label>
              <select
                className="field"
                value={values.priority_clip_count ?? settings?.priority_clip_count ?? "3"}
                onChange={(event) => update("priority_clip_count", event.target.value)}
              >
                {[1, 2, 3, 4, 5, 6].map((count) => (
                  <option key={count} value={String(count)}>{count}</option>
                ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-zinc-500">Whisper model</label>
              <select
                className="field"
                value={values.whisper_model ?? settings?.whisper_model ?? "auto"}
                onChange={(event) => update("whisper_model", event.target.value)}
              >
                <option value="auto">Auto (CUDA → large-v3-turbo)</option>
                <option value="base">base (fast CPU)</option>
                <option value="small">small (balanced CPU)</option>
                <option value="large-v3-turbo">large-v3-turbo (CUDA)</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-zinc-500">Video encoder</label>
              <select
                className="field"
                value={values.hw_encoder ?? settings?.hw_encoder ?? "auto"}
                onChange={(event) => update("hw_encoder", event.target.value)}
              >
                <option value="auto">Auto (QSV → NVENC → x264)</option>
                <option value="h264_nvenc">NVIDIA NVENC</option>
                <option value="h264_qsv">Intel Quick Sync</option>
                <option value="libx264">CPU x264</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-zinc-500">Subtitle font</label>
              <select
                className="field"
                value={values.subtitle_font ?? settings?.subtitle_font ?? "Impact"}
                onChange={(event) => update("subtitle_font", event.target.value)}
              >
                <option value="Impact">Impact</option>
                <option value="Montserrat Black">Montserrat Black</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-zinc-500">Subtitle style</label>
              <select
                className="field"
                value={values.subtitle_style ?? settings?.subtitle_style ?? "lower_third"}
                onChange={(event) => update("subtitle_style", event.target.value)}
              >
                <option value="lower_third">Lower third</option>
                <option value="center">Center screen</option>
              </select>
            </div>
          </div>

          <div className="mt-3">
            <label className="mb-1 block text-xs text-zinc-500">Saved shorts location</label>
            <div className="flex items-center gap-2">
              <input
                className="field flex-1 font-mono text-xs"
                type="text"
                placeholder="Default (%APPDATA%\\ElectroShorts\\projects)"
                value={values.output_dir ?? settings?.output_dir ?? ""}
                onChange={(event) => update("output_dir", event.target.value)}
                spellCheck={false}
              />
              <button
                type="button"
                className="btn-secondary flex shrink-0 items-center gap-1.5 px-2.5 py-2 text-xs"
                onClick={() => void browseOutputDir()}
                title="Browse output folder"
              >
                <FolderOpen className="h-3.5 w-3.5" /> Browse
              </button>
              <button
                type="button"
                className="btn-secondary flex shrink-0 items-center gap-1 px-2.5 py-2 text-xs"
                onClick={() => update("output_dir", "")}
                title="Reset to default projects folder"
              >
                <RotateCcw className="h-3.5 w-3.5" /> Default
              </button>
            </div>
            <p className="mt-1.5 text-[11px] leading-relaxed text-zinc-500">
              Each rendered clip is saved here using its clip title (.mp4). Leave empty to use the default projects folder.
            </p>
          </div>
        </section>

        <section className="mb-5">
          <h3 className="mb-3 text-xs font-bold uppercase tracking-widest text-zinc-500">Licensing</h3>
          <label className="mb-1 block text-xs text-zinc-500">Private license API URL</label>
          <input
            className="field font-mono text-xs"
            type="url"
            placeholder="https://license.example.com"
            value={values.license_api_url ?? settings?.license_api_url ?? ""}
            onChange={(event) => update("license_api_url", event.target.value)}
            spellCheck={false}
            autoComplete="off"
          />
          <p className="mt-2 text-[11px] leading-relaxed text-zinc-500">
            The desktop sends only the license key, device fingerprint, and instance ID to this private service.
          </p>
        </section>

        <section className="mb-5">
          <h3 className="mb-3 text-xs font-bold uppercase tracking-widest text-zinc-500">YouTube authentication</h3>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1 block text-xs text-zinc-500">Cookie browser</label>
              <select
                className="field"
                value={values.youtube_cookie_browser ?? settings?.youtube_cookie_browser ?? "none"}
                onChange={(event) => update("youtube_cookie_browser", event.target.value)}
              >
                <option value="none">None (public access)</option>
                <option value="firefox">Firefox (recommended)</option>
                <option value="chrome">Chrome</option>
                <option value="edge">Microsoft Edge</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-zinc-500">Browser profile (optional)</label>
              <input
                className="field"
                placeholder="Default or profile folder name"
                value={values.youtube_cookie_profile ?? settings?.youtube_cookie_profile ?? ""}
                onChange={(event) => update("youtube_cookie_profile", event.target.value)}
                spellCheck={false}
              />
            </div>
          </div>
          <p className="mt-2 text-[11px] leading-relaxed text-zinc-500">
            Cookies are read directly by yt-dlp and are not exported. Sign in to YouTube in the selected browser first.
            Firefox is recommended on this PC because Chrome and Edge block third-party DPAPI cookie decryption.
          </p>
        </section>

        <section className="mb-5">
          <h3 className="mb-3 text-xs font-bold uppercase tracking-widest text-zinc-500">Cloud storage (R2 / S3)</h3>
          <div className="space-y-3">
            <div>
              <label className="mb-1 block text-xs text-zinc-500">S3 endpoint (e.g. https://&lt;account&gt;.r2.cloudflarestorage.com)</label>
              <input
                className="field"
                placeholder="https://xxxx.r2.cloudflarestorage.com"
                value={values.r2_endpoint ?? settings?.r2_endpoint ?? ""}
                onChange={(event) => update("r2_endpoint", event.target.value)}
                spellCheck={false}
              />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block text-xs text-zinc-500">Bucket</label>
                <input
                  className="field"
                  value={values.r2_bucket ?? settings?.r2_bucket ?? ""}
                  onChange={(event) => update("r2_bucket", event.target.value)}
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-zinc-500">Public base URL</label>
                <input
                  className="field"
                  value={values.public_base_url ?? settings?.public_base_url ?? ""}
                  onChange={(event) => update("public_base_url", event.target.value)}
                />
              </div>
            </div>
            <div className="grid grid-cols-2 gap-3">
              {keyField("r2_access_key", "Access key ID", "…", settings?.has_r2_credentials)}
              {keyField("r2_secret_key", "Secret access key", "…", undefined)}
            </div>
          </div>
        </section>

        {restartRequired && (
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200">
            <span className="flex-1">
              API key changes are saved and will connect automatically after restarting the application.
              {jobsRunning ? " Finish running jobs before restarting." : ""}
            </span>
            <button
              type="button"
              className="flex items-center gap-1.5 rounded-lg bg-amber-500 px-3 py-1.5 font-medium text-ink-950 hover:bg-amber-400 disabled:opacity-40"
              disabled={restarting || jobsRunning}
              onClick={() => void restartApplication()}
            >
              {restarting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
              {restarting ? "Restarting…" : "Restart now"}
            </button>
          </div>
        )}

        {settings && (
          <p className="mb-4 rounded-lg bg-ink-850 p-3 text-[11px] leading-relaxed text-zinc-500">
            Engine v{settings.version} · data: {settings.home} · output: {settings.output_dir}
          </p>
        )}

        <div className="flex justify-end gap-2">
          <button className="btn-secondary" onClick={onClose}>
            Close
          </button>
          <button className="btn-primary" onClick={() => void save()} disabled={saving || restarting}>
            {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
            {saved ? "Saved" : "Save settings"}
          </button>
        </div>
      </div>
    </div>
  );
}
