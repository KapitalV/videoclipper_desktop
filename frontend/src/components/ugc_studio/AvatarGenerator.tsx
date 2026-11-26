import { useState } from "react";
import { Loader2, Mic, Sparkles, Wand2 } from "lucide-react";
import type { UgcScript } from "../../types";
import { ugcApi, ApiError, jobResultUrl } from "../../lib/api";
import { useAppStore } from "../../stores/useAppStore";
import ScriptEditor from "./ScriptEditor";

const EMPTY_SCRIPT: UgcScript = {
  hook: { text: "", visual_direction: "" },
  problem: { text: "", visual_direction: "" },
  solution: { text: "", visual_direction: "" },
  cta: { text: "", visual_direction: "" },
};

export default function AvatarGenerator() {
  const [productUrl, setProductUrl] = useState("");
  const [brief, setBrief] = useState("");
  const [tone, setTone] = useState("casual and authentic");
  const [script, setScript] = useState<UgcScript>(EMPTY_SCRIPT);

  const [age, setAge] = useState("25");
  const [gender, setGender] = useState("female");
  const [look, setLook] = useState("friendly, relatable");
  const [outfit, setOutfit] = useState("casual modern streetwear");
  const [setting, setSetting] = useState("a cozy well-lit living room");
  const [provider, setProvider] = useState("synclabs");

  const [scriptBusy, setScriptBusy] = useState(false);
  const [renderBusy, setRenderBusy] = useState(false);
  const [error, setError] = useState("");
  const [resultUrl, setResultUrl] = useState("");

  const watchJob = useAppStore((state) => state.watchJob);

  const generateScript = async () => {
    setError("");
    setScriptBusy(true);
    try {
      const { script: generated } = await ugcApi.script({
        product_url: productUrl.trim(),
        product_brief: brief.trim(),
        tone,
        audience: "general consumers",
      });
      setScript(generated);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Script generation failed.");
    } finally {
      setScriptBusy(false);
    }
  };

  const renderAvatar = async () => {
    setError("");
    setResultUrl("");
    setRenderBusy(true);
    try {
      const { job_id: jobId } = await ugcApi.avatar({
        script,
        avatar: { age, gender, look, outfit, setting },
        lipsync_provider: provider,
      });
      watchJob(jobId, "ugc");
      // Poll the result stream URL — the job stream updates the store, the
      // video becomes playable once the job completes.
      const poll = setInterval(async () => {
        const job = useAppStore.getState().activeJobs[jobId];
        if (job?.done && !job.error) {
          clearInterval(poll);
          setResultUrl(await jobResultUrl(jobId));
          setRenderBusy(false);
        } else if (job?.error) {
          clearInterval(poll);
          setError(job.error);
          setRenderBusy(false);
        }
      }, 2000);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Avatar rendering failed.");
      setRenderBusy(false);
    }
  };

  return (
    <div className="grid h-full grid-cols-1 gap-4 overflow-y-auto p-4 lg:grid-cols-2">
      {/* Left: brief + script */}
      <div className="space-y-4">
        <div className="panel p-5">
          <h3 className="mb-3 flex items-center gap-2 text-sm font-semibold text-zinc-200">
            <Wand2 className="h-4 w-4 text-bolt" /> Product brief
          </h3>
          <label className="mb-1 block text-xs text-zinc-500">Landing page URL</label>
          <input
            className="field mb-3"
            placeholder="https://yourproduct.com"
            value={productUrl}
            onChange={(event) => setProductUrl(event.target.value)}
            spellCheck={false}
          />
          <label className="mb-1 block text-xs text-zinc-500">Or describe the product</label>
          <textarea
            className="field mb-3 min-h-[70px]"
            placeholder="What does it do, who is it for, why is it great?"
            value={brief}
            onChange={(event) => setBrief(event.target.value)}
          />
          <label className="mb-1 block text-xs text-zinc-500">Tone</label>
          <select className="field mb-3" value={tone} onChange={(event) => setTone(event.target.value)}>
            <option value="casual and authentic">Casual & authentic</option>
            <option value="energetic and hyped">Energetic & hyped</option>
            <option value="professional and trust-building">Professional</option>
            <option value="funny and meme-y">Funny / meme</option>
          </select>
          <button
            className="btn-primary w-full"
            onClick={() => void generateScript()}
            disabled={scriptBusy || (!productUrl.trim() && !brief.trim())}
          >
            {scriptBusy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
            {scriptBusy ? "Writing script…" : "Generate 30s UGC script"}
          </button>
        </div>

        <ScriptEditor script={script} onChange={setScript} />
      </div>

      {/* Right: avatar params + render */}
      <div className="space-y-4">
        <div className="panel p-5">
          <h3 className="mb-3 flex items-center gap-2 text-sm font-semibold text-zinc-200">
            <Sparkles className="h-4 w-4 text-bolt" /> AI actor (Fal.ai Flux)
          </h3>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1 block text-xs text-zinc-500">Age</label>
              <input className="field" value={age} onChange={(event) => setAge(event.target.value)} />
            </div>
            <div>
              <label className="mb-1 block text-xs text-zinc-500">Gender</label>
              <select className="field" value={gender} onChange={(event) => setGender(event.target.value)}>
                <option value="female">Female</option>
                <option value="male">Male</option>
                <option value="androgynous">Androgynous</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-zinc-500">Look</label>
              <input className="field" value={look} onChange={(event) => setLook(event.target.value)} />
            </div>
            <div>
              <label className="mb-1 block text-xs text-zinc-500">Outfit</label>
              <input className="field" value={outfit} onChange={(event) => setOutfit(event.target.value)} />
            </div>
          </div>
          <label className="mb-1 mt-3 block text-xs text-zinc-500">Setting</label>
          <input className="field mb-3" value={setting} onChange={(event) => setSetting(event.target.value)} />

          <label className="mb-1 block text-xs text-zinc-500">Lip-sync provider</label>
          <select className="field mb-3" value={provider} onChange={(event) => setProvider(event.target.value)}>
            <option value="synclabs">Sync Labs (recommended)</option>
            <option value="fal">Fal.ai SadTalker</option>
          </select>

          <button
            className="btn-primary w-full"
            onClick={() => void renderAvatar()}
            disabled={renderBusy || !script.hook.text.trim()}
          >
            {renderBusy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Mic className="h-4 w-4" />}
            {renderBusy ? "Rendering avatar…" : "Generate voice + lip-synced avatar"}
          </button>
          <p className="mt-2 text-[11px] leading-relaxed text-zinc-600">
            Pipeline: Flux portrait → ElevenLabs voice → lip-sync. Requires Gemini, Fal, ElevenLabs and
            Sync Labs keys (Settings), plus R2 storage or Fal for asset hosting.
          </p>
        </div>

        {error && <p className="rounded-lg bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}

        {resultUrl && (
          <div className="panel p-5">
            <h3 className="mb-3 text-sm font-semibold text-zinc-200">Your AI avatar ad</h3>
            <video className="w-full max-w-[270px] rounded-lg bg-black" src={resultUrl} controls playsInline />
          </div>
        )}
      </div>
    </div>
  );
}
