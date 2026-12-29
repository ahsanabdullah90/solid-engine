import { FolderOpen } from "lucide-react";
import { PICKER_HINT, unquoted, useFolderPicker } from "./useFolderPicker";

/** A folder path that can be typed, pasted or picked in this computer's folder window. */
export default function FolderPathInput({
  id,
  label,
  value,
  onChange,
  placeholder,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
}) {
  const { open, error, pick } = useFolderPicker();

  const browse = async () => {
    const path = await pick();
    if (path) onChange(path);
  };

  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-center gap-2">
        <input
          id={id}
          aria-label={label}
          value={value}
          onChange={(e) => onChange(unquoted(e.target.value))}
          placeholder={placeholder}
          className="min-w-[12rem] flex-1 rounded-xl border border-white/10 bg-black/40 px-3 py-2 font-mono text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-hidden"
        />
        <button
          type="button"
          disabled={open}
          onClick={() => void browse()}
          className="flex items-center gap-2 rounded-xl border border-white/10 bg-white/4 px-3 py-2 text-xs font-medium text-slate-200 hover:bg-white/8 disabled:opacity-50"
        >
          <FolderOpen className="h-4 w-4" /> Browse…
        </button>
      </div>
      {open && <p className="mt-1 text-xs text-slate-400">{PICKER_HINT}</p>}
      {error && <p className="mt-1 text-xs text-rose-300">{error}</p>}
    </div>
  );
}
