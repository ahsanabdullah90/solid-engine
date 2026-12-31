import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, errorMessage, formatBytes } from "../api/client";
import FolderPathInput from "./FolderPathInput";
import ImportedMaps from "./ImportedMaps";

type Hits = Awaited<ReturnType<typeof api.searchFileMap>>;
type Written = Awaited<ReturnType<typeof api.exportFileMap>>;

const day = (value: string | null) => (value ? new Date(value).toLocaleDateString() : "never");

const WHY = {
  private_folder: "in private folders",
  private_file: "private files",
  unsafe_name: "with a name that cannot go in a map",
  over_limit: "over the size limit",
} as const;

/** "Which drive was that file on?", from what was last seen. No drive is asked. */
export default function FileMap() {
  const [words, setWords] = useState("");
  const [hits, setHits] = useState<Hits | null>(null);
  const [folder, setFolder] = useState("");
  // Never remembered: every export starts with nothing private in it.
  const [ticked, setTicked] = useState<string[]>([]);
  const [privateFiles, setPrivateFiles] = useState(false);
  const [written, setWritten] = useState<Written | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const roots = useQuery({ queryKey: ["roots"], queryFn: () => api.listRoots() });
  const privateRoots = (roots.data ?? []).filter((r) => r.local_only || r.is_intake);

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const search = () => run(async () => setHits(await api.searchFileMap(words.trim())));

  const write = () =>
    run(async () => {
      setWritten(null);
      setWritten(await api.exportFileMap(folder, ticked, privateFiles));
      setTicked([]);
      setPrivateFiles(false);
    });

  return (
    <section className="surface-card space-y-3 rounded-2xl p-4">
      <h2 className="text-sm font-semibold text-white">Find a file on any drive</h2>
      <form
        className="flex flex-wrap gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          void search();
        }}
      >
        <input
          aria-label="Part of the file name"
          value={words}
          onChange={(e) => setWords(e.target.value)}
          className="min-w-[12rem] flex-1 rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-sm text-white"
          placeholder="Part of the file name"
        />
        <button type="submit" disabled={busy || words.trim().length < 2} className="rounded-xl bg-indigo-600 px-4 py-2 text-xs font-medium text-white disabled:opacity-50">
          Find
        </button>
      </form>
      {hits && hits.hits.length === 0 && <p className="text-xs text-slate-400">No file with that in its name is known.</p>}
      {hits && hits.hits.length > 0 && (
        <ul className="space-y-1 text-xs text-slate-300">
          {hits.hits.map((hit) => (
            <li key={`${hit.pc}/${hit.folder}/${hit.inside}`} className="break-words">
              <span className="font-semibold text-white">{hit.name}</span> in {hit.folder}: {hit.inside} ({formatBytes(hit.size_bytes)})
              <span className="block text-slate-400">
                {hit.pc && `On ${hit.pc}, as of ${day(hit.as_of)}. `}
                {hit.drive ?? "Drive not known"}
                {hit.drive_connected === false && `, not connected (last seen ${day(hit.drive_seen_at)})`}
                {hit.missing_since ? `. Missing since ${day(hit.missing_since)}` : `. File seen ${day(hit.seen_at)}`}
                {hit.private && ". Private"}
              </span>
            </li>
          ))}
        </ul>
      )}
      {hits?.more && <p className="text-xs text-slate-400">Only the first 100 are shown. Type more of the name.</p>}

      <ImportedMaps onChange={() => setHits(null)} />

      <details className="border-t border-white/10 pt-3 text-xs text-slate-300">
        <summary className="cursor-pointer">Write this computer's map to a file</summary>
        <div className="mt-2 space-y-2">
          <p className="text-amber-300">
            The file is not encrypted. It holds file and folder names. Private folders and private files are left out unless you tick them.
          </p>
          {privateRoots.map((root) => (
            <div key={root.id}>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={ticked.includes(root.id)}
                  onChange={(e) => setTicked(e.target.checked ? [...ticked, root.id] : ticked.filter((i) => i !== root.id))}
                />
                Put in the private folder "{root.name}"
              </label>
              {ticked.includes(root.id) && <p className="pl-6 text-amber-300">Names in this folder will stand in a file that is not encrypted.</p>}
            </div>
          ))}
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={privateFiles} onChange={(e) => setPrivateFiles(e.target.checked)} />
            Put in files that are private by their content or category
          </label>
          <FolderPathInput id="file-map-folder" label="Folder to write the map into" value={folder} onChange={setFolder} placeholder="A folder that no cloud drive uploads" />
          <button type="button" disabled={busy || !folder.trim()} onClick={() => void write()} className="rounded-xl bg-indigo-600 px-4 py-2 font-medium text-white disabled:opacity-50">
            Write the map
          </button>
          {written && (
            <p>
              Written: <span className="font-mono">{written.path}</span> with {written.files} files.
              {(Object.keys(WHY) as (keyof typeof WHY)[])
                .filter((key) => written.left_out[key] > 0)
                .map((key) => ` Left out: ${written.left_out[key]} ${WHY[key]}.`)}
            </p>
          )}
        </div>
      </details>
      {error && <p role="alert" className="text-xs text-rose-300">{error}</p>}
    </section>
  );
}
