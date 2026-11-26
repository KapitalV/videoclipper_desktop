import { useEffect, useState } from "react";
import { Languages, Loader2, Volume2, VolumeX } from "lucide-react";
import { ApiError, dubbingApi, jobResultUrl } from "../../lib/api";
import { useAppStore } from "../../stores/useAppStore";

const LANGUAGES: Array<{ code: string; label: string }> = [
  { code: "es", label: "Spanish" },
  { code: "fr", label: "French" },
  { code: "de", label: "German" },
  { code: "pt", label: "Portuguese" },
  { code: "it", label: "Italian" },
  { code: "hi", label: "Hindi" },
  { code: "ja", label: "Japanese" },
  { code: "ko", label: "Korean" },
  { code: "zh", label: "Chinese" },
  { code: "ar", label: "Arabic" },
  { code: "ru", label: "Russian" },
  { code: "tr", label: "Turkish" },
  { code: "id", label: "Indonesian" },
  { code: "nl", label: "Dutch" },
  { code: "pl", label: "Polish" },
];

export default function VoiceDubbingPanel() {
  const clips = useAppStore((state) => state.clips);
  const watchJob = useAppStore((state) => state.watchJob);

  const [clipId, setClipId] = useState("");
  const [language, setLanguage] = useState("es");
  const [voiceId, setVoiceId] = useState("");
  const [ducking, setDucking] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [resultUrl, setResultUrl] = useState("");

  const readyClips = clips.filter((clip) => clip.status === "ready");

  useEffect(() => {
    if (!clipId && readyClips.length > 0) {
      setClipId(readyClips[0].id);
    }
  }, [clipId, readyClips]);

  const start = async () => {
    setError("");
    setResultUrl("");
    setBusy(true);
    try {
      const { job_id: jobId } = await dubbingApi.start({
        source_type: "clip",
        clip_id: clipId,
        target_language: language,
        voice_id: voiceId.trim(),
        ducking,
        ducking_db: -16,
      });
      watchJob(jobId, "dubbing");
      const poll = setInterval(async () => {
        const job = useAppStore.getState().activeJobs[jobId];
        if (job?.done && !job.error) {
          clearInterval(poll);
          setResultUrl(await jobResultUrl(jobId));
          setBusy(false);
        } else if (job?.error) {
          clearInterval(poll);
          setError(job.error);
          setBusy(false);
        }
      }, 2000);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Dubbing failed to start.");
      setBusy(false);
    }
  };

  return (
    <div className="mx-auto w-full max-w-xl space-y-4 overflow-y-auto p-4">
      <div className="panel p-5">
        <h3 className="mb-4 flex items-center gap-2 text-sm font-semibold text-zinc-200">
          <Languages className="h-4 w-4 text-bolt" /> Multilingual dubbing
        </h3>

        <label className="mb-1 block text-xs text-zinc-500">Source clip</label>
        <select className="field mb-3" value={clipId} onChange={(event) => setClipId(event.target.value)}>
          {readyClips.length === 0 && <option value="">— Render a clip first —</option>}
          {readyClips.map((clip) => (
            <option key={clip.id} value={clip.id}>
              {clip.title} ({Math.round(clip.end_time - clip.start_time)}s)
            </option>
          ))}
        </select>

        <label className="mb-1 block text-xs text-zinc-500">Target language</label>
        <select className="field mb-3" value={language} onChange={(event) => setLanguage(event.target.value)}>
          {LANGUAGES.map((lang) => (
            <option key={lang.code} value={lang.code}>
              {lang.label}
            </option>
          ))}
        </select>

        <label className="mb-1 block text-xs text-zinc-500">
          ElevenLabs voice ID (optional — leave empty to use your saved/cloned voice)
        </label>
        <input
          className="field mb-3 font-mono text-xs"
          placeholder="e.g. 21m00Tcm4TlvDq8ikWAM"
          value={voiceId}
          onChange={(event) => setVoiceId(event.target.value)}
          spellCheck={false}
        />

        <button
          type="button"
          onClick={() => setDucking((value) => !value)}
          className={`mb-4 flex w-full items-center justify-between rounded-lg border px-3 py-2.5 text-sm transition ${
            ducking ? "border-bolt/40 bg-bolt/10 text-zinc-100" : "border-ink-700 bg-ink-850 text-zinc-400"
          }`}
        >
          <span className="flex items-center gap-2">
            {ducking ? <Volume2 className="h-4 w-4 text-bolt" /> : <VolumeX className="h-4 w-4" />}
            Background audio ducking
          </span>
          <span className={`text-xs ${ducking ? "text-bolt" : "text-zinc-500"}`}>
            {ducking ? "ON · bed at −16 dB" : "OFF · dub replaces audio"}
          </span>
        </button>

        <button className="btn-primary w-full" onClick={() => void start()} disabled={busy || !clipId}>
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Languages className="h-4 w-4" />}
          {busy ? "Dubbing (diarize → translate → synthesize → mix)…" : `Dub clip to ${language.toUpperCase()}`}
        </button>
        <p className="mt-2 text-[11px] leading-relaxed text-zinc-600">
          Speakers are diarized, translated with syllable-count matching (±10%) so the dub fits lip
          movement, synthesized with Multilingual v2, and mixed over the ducked original bed.
        </p>
      </div>

      {error && <p className="rounded-lg bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}

      {resultUrl && (
        <div className="panel p-5">
          <h3 className="mb-3 text-sm font-semibold text-zinc-200">Dubbed result ({language.toUpperCase()})</h3>
          <video className="w-full max-w-[270px] rounded-lg bg-black" src={resultUrl} controls playsInline />
        </div>
      )}
    </div>
  );
}
