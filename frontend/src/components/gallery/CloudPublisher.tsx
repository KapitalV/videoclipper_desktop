import { useEffect, useState } from "react";
import { Check, CloudUpload, Copy, ExternalLink, Globe, Loader2 } from "lucide-react";
import type { Clip, PublishHistoryItem, PublishResult } from "../../types";
import { ApiError, publishApi } from "../../lib/api";

interface CloudPublisherProps {
  clip: Clip | null;
}

export default function CloudPublisher({ clip }: CloudPublisherProps) {
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<PublishResult | null>(null);
  const [history, setHistory] = useState<PublishHistoryItem[]>([]);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (clip) {
      setTitle(clip.seo_title || clip.title);
      setDescription(clip.seo_description || clip.rationale || "");
      setResult(null);
      setError("");
    }
  }, [clip]);

  const loadHistory = async () => {
    try {
      setHistory(await publishApi.history());
    } catch {
      /* engine warming up */
    }
  };

  useEffect(() => {
    void loadHistory();
  }, []);

  const publish = async () => {
    if (!clip) return;
    setBusy(true);
    setError("");
    try {
      const published = await publishApi.publish({ clip_id: clip.id, title, description });
      setResult(published);
      await loadHistory();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Publishing failed.");
    } finally {
      setBusy(false);
    }
  };

  const copyOg = async () => {
    if (!result) return;
    const og = [
      `<meta property="og:video" content="${result.video_url}">`,
      `<meta property="og:video:type" content="video/mp4">`,
      `<meta property="og:video:width" content="1080">`,
      `<meta property="og:video:height" content="1920">`,
    ].join("\n");
    await navigator.clipboard.writeText(og);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div className="mx-auto w-full max-w-2xl space-y-4 overflow-y-auto p-4">
      <div className="panel p-5">
        <h3 className="mb-4 flex items-center gap-2 text-sm font-semibold text-zinc-200">
          <Globe className="h-4 w-4 text-bolt" /> SEO gallery publisher
        </h3>

        {clip ? (
          <>
            <p className="mb-3 rounded-lg bg-ink-850 px-3 py-2 text-xs text-zinc-400">
              Publishing: <span className="text-bolt">{clip.title}</span> ({Math.round(clip.end_time - clip.start_time)}s · 1080×1920)
            </p>
            <label className="mb-1 block text-xs text-zinc-500">Public title</label>
            <input className="field mb-3" value={title} onChange={(event) => setTitle(event.target.value)} />
            <label className="mb-1 block text-xs text-zinc-500">Description</label>
            <textarea
              className="field mb-3 min-h-[60px]"
              value={description}
              onChange={(event) => setDescription(event.target.value)}
            />
            <button className="btn-primary w-full" onClick={() => void publish()} disabled={busy || !title.trim()}>
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <CloudUpload className="h-4 w-4" />}
              {busy ? "Uploading to Cloudflare R2…" : "Publish with SEO metadata"}
            </button>
            <p className="mt-2 text-[11px] leading-relaxed text-zinc-600">
              Uploads the MP4 + WebP thumbnail (zero-egress R2) and generates a landing page with the
              full OpenGraph bundle and JSON-LD VideoObject schema for Google indexation.
            </p>
          </>
        ) : (
          <p className="text-sm text-zinc-500">
            No clip selected. Publish a clip from the Clipper view first.
          </p>
        )}

        {error && <p className="mt-3 rounded-lg bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}

        {result && (
          <div className="mt-4 space-y-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-4 text-sm">
            <p className="flex items-center gap-2 font-medium text-emerald-300">
              <Check className="h-4 w-4" /> Published
            </p>
            <a className="flex items-center gap-1.5 text-xs text-emerald-200 hover:underline" href={result.page_url} target="_blank" rel="noreferrer">
              <ExternalLink className="h-3 w-3" /> {result.page_url}
            </a>
            <button className="btn-secondary !py-1.5 !text-xs" onClick={() => void copyOg()}>
              {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
              {copied ? "OG tags copied" : "Copy OG meta tags"}
            </button>
          </div>
        )}
      </div>

      <div className="panel p-5">
        <h3 className="mb-3 text-sm font-semibold text-zinc-200">Publish history</h3>
        {history.length === 0 ? (
          <p className="text-xs text-zinc-600">Nothing published yet.</p>
        ) : (
          <ul className="space-y-2">
            {history.map((item) => (
              <li key={item.id} className="flex items-center justify-between rounded-lg bg-ink-850 px-3 py-2">
                <div className="min-w-0">
                  <p className="truncate text-sm text-zinc-200">{item.title}</p>
                  <p className="truncate text-[11px] text-zinc-500">{new Date(item.created_at).toLocaleString()}</p>
                </div>
                <a className="ml-3 shrink-0 text-xs text-bolt hover:underline" href={item.page_url} target="_blank" rel="noreferrer">
                  Open
                </a>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
