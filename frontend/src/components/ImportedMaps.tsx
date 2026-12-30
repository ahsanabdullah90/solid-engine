import { useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, errorMessage } from "../api/client";

const day = (value: string) => new Date(value).toLocaleDateString();

/** Maps written by other computers. They are only searched: nothing in them is opened. */
export default function ImportedMaps({ onChange }: { onChange: () => void }) {
  const [asked, setAsked] = useState<{ file: File; question: string; replace: boolean; ownPc: boolean; kind: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const maps = useQuery({
    queryKey: ["file-maps"],
    queryFn: () => api.importedMaps(),
    refetchInterval: (query) => (query.state.data?.reading?.state === "reading" ? 1000 : false),
  });
  const reading = maps.data?.reading ?? null;

  const send = async (file: File, replace: boolean, ownPc: boolean) => {
    setBusy(true);
    setError(null);
    setAsked(null);
    try {
      const answer = await api.readMap(file, replace, ownPc);
      if (answer.ask) setAsked({ file, question: answer.question ?? "", replace, ownPc, kind: answer.ask });
      else {
        onChange();
        await maps.refetch();
      }
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
      if (input.current) input.current.value = "";
    }
  };

  const forget = async (id: string, pc: string) => {
    if (!window.confirm(`Forget the map of ${pc}? No file is touched. You can read the map file again.`)) return;
    setError(null);
    try {
      await api.forgetMap(id);
      onChange();
      await maps.refetch();
    } catch (e) {
      setError(errorMessage(e));
    }
  };

  return (
    <details className="border-t border-white/10 pt-3 text-xs text-slate-300">
      <summary className="cursor-pointer">Maps from other computers</summary>
      <div className="mt-2 space-y-2">
        <p className="text-slate-400">
          Read a map written by another computer, and Find looks in it too. The database, and so its backup copy, then also holds the other computer's file names.
        </p>
        <ul className="space-y-1">
          {maps.data?.maps.map((map) => (
            <li key={map.id} className="flex flex-wrap items-center gap-2">
              <span>
                <span className="font-semibold text-white">{map.pc}</span>: {map.entries} files, as of {day(map.written_at)}
              </span>
              <button type="button" className="underline" aria-label={`Forget the map of ${map.pc}`} onClick={() => void forget(map.id, map.pc)}>
                Forget
              </button>
            </li>
          ))}
        </ul>
        <label className="block">
          Map file
          <input
            ref={input}
            type="file"
            accept=".gz"
            disabled={busy || reading?.state === "reading"}
            className="ml-2"
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) void send(file, false, false);
            }}
          />
        </label>
        {asked && (
          <div className="space-y-1">
            <p className="text-amber-300">{asked.question}</p>
            <div className="flex gap-2">
              <button
                type="button"
                className="rounded-xl bg-indigo-600 px-3 py-1 font-medium text-white"
                onClick={() => void send(asked.file, asked.replace || asked.kind === "replace", asked.ownPc || asked.kind === "own_pc")}
              >
                Yes, read it
              </button>
              <button type="button" className="underline" onClick={() => setAsked(null)}>
                No
              </button>
            </div>
          </div>
        )}
        {reading && (
          <p role="status">
            Map of {reading.pc}: {reading.message}
          </p>
        )}
        {error && (
          <p role="alert" className="text-rose-300">
            {error}
          </p>
        )}
      </div>
    </details>
  );
}
