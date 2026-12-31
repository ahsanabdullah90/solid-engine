import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, errorMessage, Project } from "../api/client";

const PARTS = "{year} {month} {date} {type} {project} {name}";
const INPUT = "rounded-lg border border-white/10 bg-black/40 px-2.5 py-1.5 text-xs text-white placeholder-slate-500";

interface Props {
  projects: Project[];
  onSaved: (message: string) => void;
}

function Fields({ project, onSaved }: { project: Project; onSaved: (message: string) => void }) {
  const [folder, setFolder] = useState(project.folder_template ?? "");
  const [name, setName] = useState(project.name_template ?? "");
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const templates = { folder_template: folder, name_template: name };
  // Without a main folder no folders are made, so the example must not show any.
  const shownFolder = project.canonical_folder ? folder : "";
  const wanted = !!(shownFolder.trim() || name.trim());
  const example = useQuery({
    queryKey: ["naming-example", project.name, shownFolder, name],
    queryFn: () =>
      api.namingExample({ folder_template: shownFolder, name_template: name, project_name: project.name }),
    enabled: wanted,
    gcTime: 0,
    retry: false,
  });

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setFailed(null);
    try {
      await api.setProjectNaming(project.id, templates);
      onSaved("Saved. No file was renamed or moved.");
    } catch (err) {
      setFailed(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  const shown = wanted ? example.data : undefined;
  return (
    <form onSubmit={save} className="space-y-2">
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        <input
          aria-label="Folders inside the project folder"
          value={folder}
          onChange={(e) => setFolder(e.target.value)}
          placeholder="Folders, such as {year}/{type}"
          className={INPUT}
        />
        <input
          aria-label="File name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="Name, such as {date} {type} {name}"
          className={INPUT}
        />
      </div>
      <p className="text-xs text-slate-400">
        Parts you can use: {PARTS}. The file ending is kept. Sorting only suggests the new place and name; you approve
        each one in the Inbox.
      </p>
      {wanted && example.isError && (
        <p role="alert" className="text-xs text-rose-300">
          {errorMessage(example.error)}
        </p>
      )}
      {shown && !example.isError && (
        <p className="text-xs text-slate-200">
          Example: {shown.before} becomes {shown.folder ? `${shown.folder}/` : ""}
          {shown.filename}
        </p>
      )}
      {shown && !shown.keeps_old_name && (
        <p className="text-xs text-amber-300">
          This name has no {"{name}"}, so the file's own name is replaced. The old name stays in the history.
        </p>
      )}
      {!project.canonical_folder && folder.trim() && (
        <p className="text-xs text-amber-300">
          This project has no main folder, so no folders are made. Only the name is suggested.
        </p>
      )}
      {failed && (
        <p role="alert" className="text-xs text-rose-300">
          {failed}
        </p>
      )}
      <button disabled={saving} className="rounded-lg bg-indigo-600 px-3 py-1 text-xs text-white disabled:opacity-50">
        Save naming
      </button>
    </form>
  );
}

/** How files filed in a project would be named and which folders they would go in. */
export default function ProjectNaming({ projects, onSaved }: Props) {
  const [chosen, setChosen] = useState("");
  const project = projects.find((p) => p.id === chosen);
  if (projects.length === 0) return null;

  return (
    <div className="mt-3 space-y-2 border-t border-white/10 pt-3">
      {projects
        .filter((p) => p.folder_problem)
        .map((p) => (
          <p key={p.id} className="text-xs text-amber-300">
            Files are not moved into the folder of {p.name}: {p.folder_problem}.
          </p>
        ))}
      <label className="flex flex-wrap items-center gap-2 text-xs text-slate-300">
        File names and folders for
        <select value={chosen} onChange={(e) => setChosen(e.target.value)} className={INPUT}>
          <option value="">Choose a project</option>
          {projects.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </label>
      {project && <Fields key={project.id} project={project} onSaved={onSaved} />}
    </div>
  );
}
