import type { AuditLogEntry } from "../api/client";

/** The one question asked before a move is undone, wherever it is offered. */
export function confirmRollback(entry: AuditLogEntry): boolean {
  return window.confirm(
    `Undo "${entry.action_type}"? The file goes back to:\n${entry.source_path ?? "its original place"}`
  );
}

/** Asked before taking a file back from a place it was moved to outside the app. */
export function confirmMoveElsewhere(entry: AuditLogEntry, from: string, changed = false): boolean {
  const differs = changed ? "Its content is not what was moved: it changed since.\n\n" : "";
  return window.confirm(
    `${differs}Move the file from:\n${from}\n\nback to:\n${entry.source_path ?? "its original place"}`
  );
}

/** Asked before moving back a file that no longer holds what was moved. */
export function confirmMoveChanged(entry: AuditLogEntry): boolean {
  return window.confirm(
    `The file changed after it was moved. Move the version there now back to:\n${entry.source_path ?? "its original place"}`
  );
}
