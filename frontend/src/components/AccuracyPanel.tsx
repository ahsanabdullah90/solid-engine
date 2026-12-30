import { useQuery } from "@tanstack/react-query";
import { Target } from "lucide-react";
import { api, errorMessage, SortingAccuracy } from "../api/client";

const METHOD_NAMES: Record<string, string> = {
  rule: "Your rules",
  claude: "Claude",
  deepseek: "DeepSeek",
  local_ai: "AI on this computer",
};

type Counted = Pick<SortingAccuracy, "right" | "wrong" | "not_judged">;

const ENOUGH = 20;

/** The share right, only of what was judged. With few answers a percentage would mislead. */
function share({ right, wrong }: Counted): string {
  const judged = right + wrong;
  if (judged === 0) return "No answers yet";
  if (judged < ENOUGH) return `${right} right, ${wrong} wrong. Too few for a percentage.`;
  return `${Math.round((100 * right) / judged)}% of ${judged} answers`;
}

function Rows({ title, rows }: { title: string; rows: (Counted & { key: string; label: string })[] }) {
  if (rows.length === 0) return null;
  return (
    <table className="w-full text-xs">
      <thead>
        <tr className="text-left text-slate-400">
          <th className="py-1 font-medium">{title}</th>
          <th className="py-1 text-right font-medium">Right</th>
          <th className="py-1 text-right font-medium">Wrong</th>
          <th className="py-1 text-right font-medium">Not judged</th>
          <th className="py-1 text-right font-medium">Share right</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.key} className="border-t border-slate-800 text-slate-200">
            <td className="py-1">{row.label}</td>
            <td className="py-1 text-right">{row.right}</td>
            <td className="py-1 text-right">{row.wrong}</td>
            <td className="py-1 text-right">{row.not_judged}</td>
            <td className="py-1 text-right">{share(row)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export default function AccuracyPanel() {
  const query = useQuery({ queryKey: ["proposals", "accuracy"], queryFn: () => api.sortingAccuracy(), gcTime: 0 });
  const report = query.data ?? null;

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900 p-5 space-y-3">
      <div className="flex items-center gap-2 font-medium text-white">
        <Target className="h-5 w-5 text-sky-400" />
        <span>How often sorting is right</span>
      </div>
      {query.isError && (
        <div role="alert" className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
          The accuracy report did not load: {errorMessage(query.error)}
          {report ? ". What you see may be old." : ""}
        </div>
      )}
      {!report ? (
        !query.isError && <p className="text-xs text-slate-400">Loading…</p>
      ) : report.right + report.wrong + report.not_judged === 0 ? (
        <p className="text-xs text-slate-400">Nothing has been sorted yet.</p>
      ) : (
        <>
          <p className="text-sm text-slate-200">
            {share(report).replace(/\.$/, "")}. {report.not_judged} not judged.
          </p>
          <p className="text-xs text-slate-400">
            "Not judged" means you have not said either way, such as a file filed on its own that you have not
            touched. Correcting files that are wrong is what makes this report useful. Counted on this computer.
          </p>
          <Rows
            title="Sorted by"
            rows={report.methods.map((m) => ({
              ...m,
              key: `${m.method}-${m.sure}`,
              label: `${METHOD_NAMES[m.method] ?? m.method}, ${m.sure ? "sure enough to file" : "less sure"}`,
            }))}
          />
          <Rows title="Project" rows={report.projects.map((p) => ({ ...p, key: p.project_id, label: p.name }))} />
        </>
      )}
    </div>
  );
}
