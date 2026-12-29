import { useState } from "react";
import { FolderOpen } from "lucide-react";
import { api, errorMessage } from "../api/client";

/** Windows "Copy as path" puts quotation marks around the path. */
export function unquoted(value: string): string {
  return value.replace(/^\s*"(.*)"\s*$/, "$1");
}

/** A folder path that can be typed, pasted or picked in this computer's folder window. */
export default function FolderPathInput({
  id,
  label,
  value,
  onChange,
  placeholder,
  inputRef,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  inputRef?: React.Ref<HTMLInputElement>;
}) {
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const browse = async () => {
    setOpen(true);
    setError(null);
    try {
      const { path } = await api.pickFolder();
      if (path) onChange(path);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setOpen(false);
    }
  };

  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-center gap-2">
        <input
          id={id}
          ref={inputRef}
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
      {open && (
        <p className="mt-1 text-xs text-slate-400">
          Choose the folder in the window that opened. It may be behind this one.
        </p>
      )}
      {error && <p className="mt-1 text-xs text-rose-300">{error}</p>}
    </div>
  );
}
