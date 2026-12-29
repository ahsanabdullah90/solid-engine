import type { AuditLogEntry } from "../api/client";

/** The one question asked before a rollback, wherever it is offered. */
export function confirmRollback(entry: AuditLogEntry): boolean {
  return window.confirm(
    `Undo "${entry.action_type}"? The file goes back to:\n${entry.source_path ?? "its original place"}`
  );
}
