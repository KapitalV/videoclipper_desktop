import { Fingerprint, Minus, ShieldCheck, Square, X } from "lucide-react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { useLicenseStore } from "../../stores/useLicenseStore";
import BrandLogo from "../BrandLogo";

const safeGetWindow = () => {
  try {
    return getCurrentWindow();
  } catch {
    return null;
  }
};

export default function TitleBar() {
  const license = useLicenseStore((state) => state.license);
  const handleMinimize = () => {
    try {
      void safeGetWindow()?.minimize();
    } catch {
      /* browser fallback */
    }
  };

  const handleMaximize = () => {
    try {
      void safeGetWindow()?.toggleMaximize();
    } catch {
      /* browser fallback */
    }
  };

  const handleClose = () => {
    try {
      void safeGetWindow()?.close();
    } catch {
      /* browser fallback */
    }
  };

  return (
    <header
      data-tauri-drag-region
      className="flex h-10 shrink-0 select-none items-center justify-between border-b border-ink-700 bg-ink-900 pl-4"
    >
      <div data-tauri-drag-region className="flex items-center gap-2">
        <BrandLogo className="h-6 w-6" alt="" />
        <span data-tauri-drag-region className="text-sm font-semibold tracking-wide text-zinc-200">
          ElectroShorts
        </span>
        <span data-tauri-drag-region className="rounded bg-ink-800 px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wider text-bolt">
          Studio
        </span>
      </div>

      <div className="flex h-full items-center">
        {license?.valid && (
          <div
            className="mr-2 flex h-7 items-center gap-2 border border-emerald-500/25 bg-emerald-500/10 px-2.5 text-[10px] text-emerald-200"
            title={`Instance ID: ${license.instance_id || "local"}\nFingerprint: ${license.fingerprint_id}`}
          >
            <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
            <span className="font-semibold uppercase tracking-wider">Licensed</span>
            <span className="h-3 w-px bg-emerald-400/25" />
            <span className="font-mono text-zinc-300">{license.instance_name}</span>
            <Fingerprint className="ml-1 h-3 w-3 text-zinc-500" />
            <span className="font-mono text-zinc-400">{license.fingerprint_id.slice(0, 8)}</span>
          </div>
        )}
        <button
          aria-label="Minimize"
          className="flex h-full w-12 items-center justify-center text-zinc-400 transition hover:bg-ink-700 hover:text-zinc-100"
          onClick={handleMinimize}
        >
          <Minus className="h-4 w-4" />
        </button>
        <button
          aria-label="Maximize"
          className="flex h-full w-12 items-center justify-center text-zinc-400 transition hover:bg-ink-700 hover:text-zinc-100"
          onClick={handleMaximize}
        >
          <Square className="h-3.5 w-3.5" />
        </button>
        <button
          aria-label="Close"
          className="flex h-full w-12 items-center justify-center text-zinc-400 transition hover:bg-red-600 hover:text-white"
          onClick={handleClose}
        >
          <X className="h-4 w-4" />
        </button>
      </div>
    </header>
  );
}
