import { useState } from "react";
import { api, AuditLogEntry, changedFileHash } from "../api/client";

/**
 * Undo, for the screens that offer it. A file that changed since it was moved is refused; its entry
 * then appears in `changed`, and the screen offers to move the current version back.
 */
export function useUndo() {
  const [changed, setChanged] = useState<Record<string, string[]>>({});

  const undo = async (entry: AuditLogEntry, accept: string[] = []) => {
    try {
      await api.rollbackAudit(entry.id, accept);
    } catch (err) {
      const sha = changedFileHash(err);
      if (sha) setChanged((all) => ({ ...all, [entry.id]: [...accept, sha] }));
      throw err;
    }
  };

  return { changed, undo };
}
