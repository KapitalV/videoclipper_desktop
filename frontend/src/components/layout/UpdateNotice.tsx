import { useEffect, useState } from "react";
import { invoke, isTauri } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useAppStore } from "../../stores/useAppStore";

interface UpdateStatus { configured: boolean; available: boolean; current_version: string; version: string | null; migration_required?: boolean }
interface UpdateProgress { downloaded: number; total?: number | null }

const MSI_MIGRATION_MESSAGE = "Automatic updates require an MSI installation. Follow the manual MSI migration instructions from your official release provider. Keep your saved activation data in your user data folder. You can continue using this version.";

/** The native layer owns trust, download verification and installer launch. */
export default function UpdateNotice() {
  const [status, setStatus] = useState<UpdateStatus | null>(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState("");
  const [installing, setInstalling] = useState(false);
  const [progress, setProgress] = useState<UpdateProgress | null>(null);
  const [dismissed, setDismissed] = useState(false);
  const jobsRunning = useAppStore((state) => Object.values(state.activeJobs).some((job) => !job.done));

  const check = async () => {
    if (checking) return;
    setChecking(true);
    setError("");
    try { setStatus(await invoke<UpdateStatus>("check_update")); }
    catch (failure) {
      const detail = typeof failure === "string" && failure.trim()
        ? failure.trim()
        : "Could not check for updates. You can continue using this version.";
      setError(detail);
    } finally {
      setChecking(false);
    }
  };
  useEffect(() => { if (isTauri()) void check(); }, []);

  useEffect(() => {
    if (!isTauri() || !installing) return;
    let active = true;
    let unlisten: (() => void) | undefined;
    void listen<UpdateProgress>("update://progress", (event) => {
      if (active) setProgress(event.payload);
    }).then((fn) => {
      if (active) unlisten = fn;
      else fn();
    }).catch(() => {});
    return () => {
      active = false;
      unlisten?.();
    };
  }, [installing]);

  const install = async () => {
    if (jobsRunning || installing) return;
    setInstalling(true);
    setProgress(null);
    setError("");
    try { await invoke("install_update"); }
    catch (failure) { setError(String(failure)); setInstalling(false); setProgress(null); }
  };

  const progressText = (() => {
    if (!progress) return "Downloading and verifying update. The installer will restart ElectroShorts.";
    const mbDone = (progress.downloaded / (1024 * 1024)).toFixed(1);
    if (progress.total && progress.total > 0) {
      const pct = Math.min(100, Math.round((progress.downloaded / progress.total) * 100));
      const mbTotal = (progress.total / (1024 * 1024)).toFixed(1);
      return `Downloading update: ${pct}% (${mbDone} / ${mbTotal} MB). The installer will restart ElectroShorts.`;
    }
    return `Downloading update: ${mbDone} MB. The installer will restart ElectroShorts.`;
  })();

  if (dismissed || (!status?.available && !status?.migration_required && !error)) return null;
  return (
    <div role="status" className="flex shrink-0 items-center gap-3 border-b border-emerald-500/30 bg-emerald-500/10 px-5 py-2 text-xs text-zinc-200">
      <span className="flex-1">{installing ? progressText : error || (status?.migration_required ? MSI_MIGRATION_MESSAGE : `Update ${status?.version} available`)}
        {jobsRunning && !installing && !status?.migration_required ? " Finish processing before installing." : ""}</span>
      {!status?.migration_required && (status?.available ? <button className="rounded bg-emerald-600 px-3 py-1 disabled:opacity-40" disabled={installing || jobsRunning} onClick={() => void install()}>Update Now</button>
        : <button className="disabled:opacity-40" disabled={checking} onClick={() => void check()}>{checking ? "Checking..." : "Retry"}</button>)}
      {!installing && <button onClick={() => setDismissed(true)}>Later</button>}
    </div>
  );
}
