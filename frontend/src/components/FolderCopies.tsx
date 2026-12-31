import { useQuery } from "@tanstack/react-query";

import { api } from "../api/client";

const WHERE: Record<string, string> = {
  same_drive: "On the same drive as the files",
  other_drive: "On another drive",
  cloud: "In the cloud",
  unknown: "A place that cannot be reached now",
};

const VERDICT: Record<string, string> = {
  none: "No backup of this folder yet.",
  nothing_counts: "None of the recorded copies counts as a backup now.",
  old: "The copies are more than a month old.",
  same_drive_only: "Only on the same drive as the files. That does not help if the drive fails.",
  nothing_away: "No copy away from this computer is recorded.",
  one_copy: "One copy in the cloud. A second copy, such as on another drive, is still missing.",
  met: "Two copies, one of them in the cloud: the 3-2-1 rule is met.",
};

const said = (verdict: string, note: string | null) => {
  if (verdict === "not_backed_up") return `Not backed up: ${note}.`;
  if (verdict === "with_outer") return `Copied together with ${note}.`;
  return VERDICT[verdict];
};

const flaws = (c: { complete: boolean; old: boolean; damaged: boolean; gone: boolean }) =>
  [
    !c.complete && "not every file",
    c.old && "more than a month old",
    c.damaged && "damage was found here",
    c.gone && "recorded, but no longer there",
  ]
    .filter(Boolean)
    .join(", ");

const age = (iso: string) => {
  const days = Math.floor((Date.now() - new Date(iso).getTime()) / 86_400_000);
  return days < 1 ? "less than a day ago" : days === 1 ? "1 day ago" : `${days} days ago`;
};

/** For each watched folder: where its copies are and how old, from what the backup runs recorded. */
export default function FolderCopies() {
  const folders = useQuery({
    queryKey: ["backup", "folders"],
    queryFn: () => api.backupFolders(),
    retry: false,
  }).data;

  if (!folders?.length) return null;
  return (
    <section className="surface-card space-y-2 rounded-2xl p-4 text-xs">
      <h3 className="font-display text-sm font-bold text-white">Copies of each watched folder</h3>
      <ul className="space-y-2">
        {folders.map((f, i) => (
          <li key={i}>
            <div className="font-semibold text-slate-200">{f.name}</div>
            <div className={f.verdict === "met" || f.verdict === "with_outer" ? "text-emerald-300" : "text-amber-300"}>{said(f.verdict, f.note)}</div>
            {f.copies.map((c, j) => (
              <div key={j} className="text-slate-400">
                {WHERE[c.kind]}, {age(c.made_at)}
                {flaws(c) && ` (${flaws(c)})`}
              </div>
            ))}
          </li>
        ))}
      </ul>
      <p className="text-slate-500">Two drive letters can be parts of one disk. Then they fail together.</p>
    </section>
  );
}
