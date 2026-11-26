import { CloudUpload, History, Languages, Scissors, Settings, Sparkles, Zap } from "lucide-react";
import type { LucideIcon } from "lucide-react";

import type { ViewId } from "../../types";
import { useAppStore } from "../../stores/useAppStore";

interface NavItem {
  id: ViewId;
  label: string;
  icon: LucideIcon;
  description: string;
  disabled?: boolean;
  badge?: string;
}

const NAV_ITEMS: NavItem[] = [
  { id: "clipper", label: "Clipper", icon: Scissors, description: "Video to viral shorts" },
  { id: "dubbing", label: "Dubbing", icon: Languages, description: "Multilingual voices" },
  { id: "gallery", label: "Publish", icon: CloudUpload, description: "SEO cloud gallery" },
  { id: "studio", label: "UGC Studio", icon: Sparkles, description: "AI avatar ads", disabled: true, badge: "Coming soon" },
  { id: "history", label: "History", icon: History, description: "Projects & conversion time" },
];

export default function Sidebar() {
  const activeView = useAppStore((state) => state.activeView);
  const setView = useAppStore((state) => state.setView);
  const engineOnline = useAppStore((state) => state.engineOnline);
  const setSettingsOpen = useAppStore((state) => state.setSettingsOpen);

  return (
    <aside className="flex w-60 shrink-0 flex-col border-r border-ink-700 bg-ink-900">
      <nav className="flex-1 space-y-1 p-3">
        {NAV_ITEMS.map((item) => {
          const active = item.id === activeView;
          const Icon = item.icon;
          return (
            <button
              key={item.id}
              onClick={() => {
                if (!item.disabled) setView(item.id);
              }}
              disabled={item.disabled}
              aria-disabled={item.disabled}
              title={item.disabled ? "UGC Studio is coming soon" : item.description}
              className={`flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-left transition-colors ${
                item.disabled
                  ? "cursor-not-allowed text-zinc-600 opacity-65"
                  : active
                    ? "bg-ink-800 text-zinc-50 ring-1 ring-emerald-500/35"
                    : "text-zinc-400 hover:bg-ink-850 hover:text-zinc-200"
              }`}
            >
              <Icon className={`h-5 w-5 shrink-0 ${active ? "text-emerald-400" : ""}`} strokeWidth={2} />
              <span className="flex min-w-0 flex-1 flex-col">
                <span className="flex items-center justify-between gap-2 text-sm font-medium">
                  {item.label}
                  {item.badge && (
                    <span className="rounded-full border border-emerald-800/70 bg-emerald-950/50 px-1.5 py-0.5 font-mono text-[8px] uppercase tracking-wide text-emerald-500">
                      {item.badge}
                    </span>
                  )}
                </span>
                <span className="text-[11px] text-zinc-500">{item.description}</span>
              </span>
            </button>
          );
        })}
      </nav>

      <div className="space-y-2 border-t border-ink-700 p-3">
        <button
          onClick={() => setSettingsOpen(true)}
          className="flex w-full items-center gap-3 rounded-lg px-3 py-2 text-sm text-zinc-400 transition-colors hover:bg-ink-850 hover:text-zinc-200"
        >
          <Settings className="h-5 w-5" />
          Settings
        </button>
        <div className="flex items-center gap-2 rounded-lg bg-ink-850 px-3 py-2">
          <span className="relative flex h-2.5 w-2.5">
            {engineOnline && (
              <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-60" />
            )}
            <span className={`relative inline-flex h-2.5 w-2.5 rounded-full ${engineOnline ? "bg-emerald-400" : "bg-red-500"}`} />
          </span>
          <span className="flex items-center gap-1.5 text-xs text-zinc-400">
            <Zap className="h-3 w-3" />
            {engineOnline ? "Engine online" : "Engine offline"}
          </span>
        </div>
      </div>
    </aside>
  );
}
