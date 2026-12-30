import type { AuditLogEntry } from "../api/client";

/** The one question asked before a move is undone, wherever it is offered. */
export function confirmRollback(entry: AuditLogEntry): boolean {
  return window.confirm(
    `Undo "${entry.action_type}"? The file goes back to:\n${entry.source_path ?? "its original place"}`
  );
}

/** Asked before moving back a file that no longer holds what was moved. */
export function confirmMoveChanged(entry: AuditLogEntry): boolean {
  return window.confirm(
    `The file changed after it was moved. Move the version there now back to:\n${entry.source_path ?? "its original place"}`
  );
}
