import { WorkloadStatus } from "../api/client";

/** One line saying what the background work is doing, or why it waits. */
export function stateLine(w: WorkloadStatus): string {
  if (w.state === "paused") return "Paused";
  if (w.state === "up_to_date") return "Up to date";
  if (w.state === "working") return "Working";
  return w.reason || "Waiting";
}
