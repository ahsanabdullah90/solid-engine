import PathText from "./PathText";
import { CliAuditResult, formatBytes } from "../api/client";

const LIMIT = 100;

type CheckedFile = { path: string; size: number | null };
type Finding = { files: CheckedFile[]; note: string | null };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function readFile(value: unknown): CheckedFile | null {
  if (!isRecord(value) || typeof value.path !== "string" || !value.path) return null;
  const { path, size } = value;
  const known = typeof size === "number" && Number.isFinite(size) && size >= 0;
  return { path, size: known ? size : null };
}

/** A finding of another shape than the chosen check makes gives null. */
function readFinding(mode: CliAuditResult["mode"], value: unknown): Finding | null {
  if (!isRecord(value)) return null;
  if (mode === "similar_videos") {
    if (value.kind !== "similar_video_cluster" || !Array.isArray(value.members)) return null;
    const files = value.members.map(readFile);
    if (files.length < 2 || !files.every((f): f is CheckedFile => f !== null)) return null;
    return { files, note: null };
  }
  const file = readFile(value);
  if (!file) return null;
  if (mode === "broken_files") {
    if (value.kind !== "broken_file" || typeof value.error !== "string") return null;
    return { files: [file], note: `Reason: ${value.error}` };
  }
  const { current_extension: now, proper_extensions: proper } = value;
  if (value.kind !== "bad_extension" || typeof now !== "string" || typeof proper !== "string") {
    return null;
  }
  const note = `Ending now: ${now || "none"}. Should be: ${proper || "not known"}`;
  return { files: [file], note };
}

function heading(mode: CliAuditResult["mode"], count: number): string {
  const one = count === 1;
  if (mode === "broken_files") return `${count} damaged ${one ? "file" : "files"}`;
  if (mode === "similar_videos") return `${count} ${one ? "group" : "groups"} of similar videos`;
  return one
    ? "1 file whose ending does not match its content"
    : `${count} files whose ending does not match their content`;
}

function FileLine({ file }: { file: CheckedFile }) {
  return (
    <div className="flex items-start justify-between gap-3">
      <span className="min-w-0 break-all font-medium text-white">
        <PathText value={file.path} />
      </span>
      {file.size !== null && (
        <span className="shrink-0 font-mono text-slate-400 tabular-nums">
          {formatBytes(file.size)}
        </span>
      )}
    </div>
  );
}

export default function CheckFindings({ result }: { result: CliAuditResult }) {
  if (result.status !== "ok") {
    return (
      <p className="mt-3 text-xs text-amber-200">
        The check did not run.{result.reason ? ` ${result.reason}` : ""}
      </p>
    );
  }
  if (result.findings.length === 0) {
    return <p className="mt-3 text-xs text-slate-400">Nothing found.</p>;
  }

  const findings = result.findings
    .map((value) => readFinding(result.mode, value))
    .filter((finding): finding is Finding => finding !== null);
  const hidden = findings.length - LIMIT;
  const leftOut = result.findings.length - findings.length;

  return (
    <div className="mt-3 space-y-2 text-xs">
      {findings.length > 0 && (
        <>
          <h3 className="font-medium text-white">{heading(result.mode, findings.length)}</h3>
          <ul className="max-h-96 space-y-2 overflow-y-auto scrollbar-thin">
            {findings.slice(0, LIMIT).map((finding, i) => (
              <li key={i} className="surface-inset rounded-xl border p-3">
                {result.mode === "similar_videos" ? (
                  <ul className="space-y-1">
                    {finding.files.map((file, j) => (
                      <li key={j}>
                        <FileLine file={file} />
                      </li>
                    ))}
                  </ul>
                ) : (
                  <FileLine file={finding.files[0]} />
                )}
                {finding.note && <div className="mt-1 text-slate-400">{finding.note}</div>}
              </li>
            ))}
          </ul>
        </>
      )}
      {hidden > 0 && (
        <p className="text-slate-400">
          {hidden === 1 ? "1 more is not shown." : `${hidden} more are not shown.`}
        </p>
      )}
      {leftOut > 0 && (
        <p className="text-amber-200">
          {leftOut === 1
            ? "1 finding could not be read and is not shown."
            : `${leftOut} findings could not be read and are not shown.`}
        </p>
      )}
    </div>
  );
}
