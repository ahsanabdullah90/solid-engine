import { useState } from "react";
import { api } from "../api/client";
import FolderPathInput from "./FolderPathInput";
import SettingsFileRead from "./SettingsFileRead";

type Written = Awaited<ReturnType<typeof api.writeSettingsFile>>;

/** Writes this computer's setup to a file, to carry to another computer. */
export default function SettingsFile() {
  const [folder, setFolder] = useState("");
  const [busy, setBusy] = useState(false);
  const [written, setWritten] = useState<Written | null>(null);
  const [error, setError] = useState<string | null>(null);

  const write = async () => {
    setBusy(true);
    setError(null);
    setWritten(null);
    try {
      setWritten(await api.writeSettingsFile(folder));
    } catch (e) {
      setError(e instanceof Error ? e.message : "The file could not be written.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="space-y-3 rounded-2xl border border-white/10 bg-white/4 p-4">
      <h2 className="text-sm font-semibold text-white">Settings file</h2>
      <p className="text-xs text-slate-300">
        Your projects, categories, rules, folder settings and preferences in one file, to carry to
        another computer.
      </p>
      <p className="text-xs text-amber-300">
        This file is not encrypted. It holds the names of your projects, categories and folders,
        also private ones.
      </p>
      <FolderPathInput
        id="settings-file-folder"
        label="Folder to write the settings file into"
        value={folder}
        onChange={setFolder}
        placeholder="A folder that no cloud drive uploads"
      />
      <button
        type="button"
        disabled={busy || !folder.trim()}
        onClick={() => void write()}
        className="rounded-xl bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
      >
        Write the file
      </button>
      {error && <p role="alert" className="text-xs text-rose-300">{error}</p>}
      {written && (
        <div className="space-y-1 text-xs text-slate-300">
          <p>
            Written: <span className="font-mono">{written.path}</span>
          </p>
          {written.left_out.length > 0 && (
            <>
              <p>Left out of the file:</p>
              <ul className="list-disc pl-5">
                {written.left_out.map((note) => (
                  <li key={`${note.name}:${note.reason}`}>
                    {note.name}: {note.reason}
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}
      <SettingsFileRead />
    </section>
  );
}
