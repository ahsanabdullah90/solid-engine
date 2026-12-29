import { useState } from "react";
import { api, errorMessage } from "../api/client";

/** This computer's folder window, opened by the API. `pick` gives null when nothing was chosen. */
export function useFolderPicker() {
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const pick = async (): Promise<string | null> => {
    setOpen(true);
    setError(null);
    try {
      return (await api.pickFolder()).path;
    } catch (err) {
      setError(errorMessage(err));
      return null;
    } finally {
      setOpen(false);
    }
  };

  return { open, error, pick };
}

/** Windows "Copy as path" puts quotation marks around the path. */
export function unquoted(value: string): string {
  return value.replace(/^\s*"(.*)"\s*$/, "$1");
}

/** The last part of a folder path, as a name to start from. */
export function folderName(path: string): string {
  return path.trim().replace(/[\\/]+$/, "").split(/[\\/]/).pop() ?? "";
}

export const PICKER_HINT = "Choose the folder in the window that opened. It may be behind this one.";
