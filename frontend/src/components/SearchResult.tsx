import { useState } from "react";

import { api, errorMessage, SearchHit } from "../api/client";
import PathText from "./PathText";

const REASONS: Record<string, string> = {
  words: "Words in the text",
  name: "File name",
  meaning: "Meaning",
};

// The server is this computer. On Linux only the folder is opened, so nothing is "shown".
const OPEN_LABEL = /Linux/.test(navigator.userAgent) && !/Android/.test(navigator.userAgent)
  ? "Open folder"
  : "Show in folder";

/** One file of a search: why it was found, the passage with the words marked, and where it is. */
export default function SearchResult({ hit }: { hit: SearchHit }) {
  const [refused, setRefused] = useState<string | null>(null);
  const [opening, setOpening] = useState(false);

  const show = async () => {
    setOpening(true);
    setRefused(null);
    try {
      await api.showInFolder(hit.asset_id);
    } catch (err) {
      setRefused(errorMessage(err));
    } finally {
      setOpening(false);
    }
  };

  const where = [hit.page_number != null ? `Page ${hit.page_number}` : "", hit.heading ?? ""].filter(Boolean);

  return (
    <div className="py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-medium text-white">
          <PathText value={hit.filename} />
        </span>
        <span className="flex flex-wrap items-center gap-1.5 text-[11px]">
          {hit.reasons.map((reason) => (
            <span key={reason} className="rounded-md bg-indigo-500/15 px-2 py-0.5 text-indigo-200">
              {REASONS[reason] ?? reason}
            </span>
          ))}
          <button
            type="button"
            disabled={opening}
            onClick={show}
            className="rounded-lg border border-white/10 bg-white/4 px-2.5 py-1 text-slate-200 hover:bg-white/8 disabled:opacity-50"
          >
            {OPEN_LABEL}
          </button>
        </span>
      </div>
      <p className="font-mono text-xs text-slate-400">
        <PathText value={hit.full_path} />
      </p>
      {hit.read_note && <p className="text-[11px] text-amber-300">{hit.read_note}</p>}
      {where.length > 0 && (
        <p className="mt-1 text-[11px] text-slate-400" dir="auto">
          {where.join(" · ")}
        </p>
      )}
      {hit.passage.length > 0 ? (
        <p className="mt-1 line-clamp-4 text-xs text-slate-300" dir="auto">
          {hit.passage.map((part, i) =>
            part.marked ? (
              <mark key={i} className="rounded-sm bg-amber-300/25 text-amber-100">
                {part.text}
              </mark>
            ) : (
              <span key={i}>{part.text}</span>
            )
          )}
        </p>
      ) : (
        hit.preview && <p className="mt-1 line-clamp-2 text-xs text-slate-300" dir="auto">{hit.preview}</p>
      )}
      {refused && (
        <p role="alert" className="mt-1 text-xs text-rose-300">
          {refused}
        </p>
      )}
    </div>
  );
}
