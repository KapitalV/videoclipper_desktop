import { Clock } from "lucide-react";
import type { UgcScript, UgcScriptBlock } from "../../types";

const BLOCKS: Array<{ key: keyof UgcScript; label: string; seconds: number; color: string }> = [
  { key: "hook", label: "Hook", seconds: 3, color: "text-bolt" },
  { key: "problem", label: "Problem", seconds: 10, color: "text-orange-300" },
  { key: "solution", label: "Solution", seconds: 12, color: "text-emerald-300" },
  { key: "cta", label: "CTA", seconds: 5, color: "text-sky-300" },
];

interface ScriptEditorProps {
  script: UgcScript;
  onChange: (script: UgcScript) => void;
  readOnly?: boolean;
}

export default function ScriptEditor({ script, onChange, readOnly = false }: ScriptEditorProps) {
  const updateBlock = (key: keyof UgcScript, patch: Partial<UgcScriptBlock>) => {
    onChange({ ...script, [key]: { ...script[key], ...patch } });
  };

  return (
    <div className="space-y-3">
      {BLOCKS.map(({ key, label, seconds, color }) => (
        <div key={key} className="rounded-lg border border-ink-700 bg-ink-850 p-3">
          <div className="mb-2 flex items-center justify-between">
            <span className={`text-xs font-bold uppercase tracking-widest ${color}`}>{label}</span>
            <span className="flex items-center gap-1 text-[11px] text-zinc-500">
              <Clock className="h-3 w-3" /> ~{seconds}s
            </span>
          </div>
          <textarea
            className="field min-h-[52px] resize-y text-sm"
            placeholder={`Write the ${label.toLowerCase()} line…`}
            value={script[key]?.text ?? ""}
            onChange={(event) => updateBlock(key, { text: event.target.value })}
            readOnly={readOnly}
          />
          <input
            className="field mt-2 !py-1.5 text-xs"
            placeholder="Visual direction (camera, setting, mood)"
            value={script[key]?.visual_direction ?? ""}
            onChange={(event) => updateBlock(key, { visual_direction: event.target.value })}
            readOnly={readOnly}
          />
        </div>
      ))}
      <p className="text-center text-[11px] text-zinc-600">Total pacing ≈ 30 seconds</p>
    </div>
  );
}
