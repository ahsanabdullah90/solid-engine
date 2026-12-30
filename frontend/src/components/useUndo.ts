import { useState } from "react";
import { api, AuditLogEntry, changedFileHash, movedToPath } from "../api/client";

/**
 * Undo, for the screens that offer it. A file that changed since it was moved is refused; its entry
 * then appears in `changed`, and the screen offers to move the current version back. A file moved
 * again outside the app appears in `elsewhere`, with the place the screen offers to take it from.
 */
export function useUndo() {
  const [changed, setChanged] = useState<Record<string, string[]>>({});
  const [elsewhere, setElsewhere] = useState<Record<string, string>>({});

  const undo = async (entry: AuditLogEntry, accept: string[] = [], from?: string) => {
    try {
      await api.rollbackAudit(entry.id, accept, from);
    } catch (err) {
      const sha = changedFileHash(err);
      if (sha) setChanged((all) => ({ ...all, [entry.id]: [...accept, sha] }));
      const path = movedToPath(err);
      if (path) setElsewhere((all) => ({ ...all, [entry.id]: path }));
      throw err;
    }
  };

  return { changed, elsewhere, undo };
}
