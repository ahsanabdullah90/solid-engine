import React, { useCallback, useEffect, useState } from "react";
import SwitchedOffNotice from "./SwitchedOffNotice";
import { useModules } from "./useModules";

interface VaultStatus {
  unlocked: boolean;
  seconds_remaining: number;
  age_cli_available: boolean;
  default_backend: string;
  sealed_count: number;
  protected_bytes: number;
}

interface VaultItem {
  id: string;
  asset_id: string | null;
  original_filename: string;
  original_path: string;
  vault_path: string;
  quarantined_original_path: string | null;
  original_size_bytes: number;
  encrypted_size_bytes: number;
  plaintext_sha256: string;
  backend: "AES_256_GCM" | "AGE_CLI";
  status: "SEALED" | "RESTORED" | "ERROR";
  sealed_at: string;
  last_verified_at: string | null;
}

interface VaultCandidate {
  asset_id: string;
  filename: string;
  abs_path: string;
  size_bytes: number;
  mime_type: string | null;
  root_label: string;
  local_only: boolean;
}

interface ReadableOriginal {
  vault_item_id: string;
  filename: string;
  size_bytes: number;
  age_days: number;
  hold_days: number;
  days_left: number;
  ready: boolean;
  note?: string | null;
}

const API_BASE = "";

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let val = bytes / 1024;
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return `${val.toFixed(1)} ${units[idx]}`;
}

export const PersonalVaultPanel: React.FC = () => {
  const [status, setStatus] = useState<VaultStatus | null>(null);
  const [items, setItems] = useState<VaultItem[]>([]);
  const [candidates, setCandidates] = useState<VaultCandidate[]>([]);
  const [tab, setTab] = useState<"sealed" | "candidates">("sealed");
  const [passphrase, setPassphrase] = useState("");
  const [ttlSeconds, setTtlSeconds] = useState(900);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [readables, setReadables] = useState<ReadableOriginal[]>([]);
  const [confirmingId, setConfirmingId] = useState<string | null>(null);

  const modules = useModules();
  const sealing = modules.isOn("vault"); // off: nothing new is sealed; opening stays
  const askCandidates = modules.ready && sealing;

  const loadAll = useCallback(async () => {
    try {
      const [sRes, iRes, cRes, rRes] = await Promise.all([
        fetch(`${API_BASE}/api/vault/status`),
        fetch(`${API_BASE}/api/vault/items`),
        askCandidates ? fetch(`${API_BASE}/api/vault/candidates`) : Promise.resolve(null),
        fetch(`${API_BASE}/api/vault/readable-originals`),
      ]);
      if (sRes.ok) setStatus(await sRes.json());
      if (iRes.ok) setItems(await iRes.json());
      if (cRes?.ok) setCandidates(await cRes.json());
      if (rRes.ok) setReadables((await rRes.json()).items ?? []);
    } catch (err) {
      setError(`Failed to reach vault API: ${String(err)}`);
    }
  }, [askCandidates]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const handleUnlock = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    const res = await fetch(`${API_BASE}/api/vault/unlock`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ passphrase, ttl_seconds: ttlSeconds }),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      setError(data.detail || "Could not unlock vault.");
      return;
    }
    setPassphrase("");
    setNotice("Vault unlocked in RAM. It will auto-lock when the timer expires.");
    await loadAll();
  };

  const handleLock = async () => {
    await fetch(`${API_BASE}/api/vault/lock`, { method: "POST" });
    setNotice("Vault locked and RAM key cleared.");
    await loadAll();
  };

  const handleRemoveReadable = async (itemId: string) => {
    if (confirmingId !== itemId) {
      setConfirmingId(itemId); // first click only asks; nothing is deleted yet
      return;
    }
    setBusyId(itemId);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(`${API_BASE}/api/vault/readable-originals/${itemId}/remove`, {
        method: "POST",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setError(data.detail || "Could not remove the readable copy.");
      } else {
        setNotice(`Readable copy removed (${formatBytes(data.freed_bytes ?? 0)} freed). The sealed copy is untouched.`);
        await loadAll();
      }
    } finally {
      setConfirmingId(null);
      setBusyId(null);
    }
  };

  const handleSeal = async (assetId: string) => {
    setBusyId(assetId);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(`${API_BASE}/api/vault/seal`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          asset_id: assetId,
          backend: "AES_256_GCM",
          quarantine_original: true,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setError(data.detail || "Failed to seal asset.");
      } else {
        setNotice("File encrypted into .solid_vault/ and original safely quarantined.");
        await loadAll();
      }
    } finally {
      setBusyId(null);
    }
  };

  const handleUnseal = async (itemId: string) => {
    setBusyId(itemId);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(`${API_BASE}/api/vault/unseal/${itemId}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ overwrite: false }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setError(data.detail || "Failed to restore file.");
      } else {
        setNotice(`Verified SHA-256 and restored to: ${data.restored_path}`);
        await loadAll();
      }
    } finally {
      setBusyId(null);
    }
  };

  const handleVerify = async (itemId: string) => {
    setBusyId(itemId);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(`${API_BASE}/api/vault/verify/${itemId}`);
      const data = await res.json().catch(() => ({}));
      if (data.verified) {
        setNotice("Ciphertext SHA-256 verified intact on disk.");
      } else {
        setError(data.reason || "Integrity mismatch detected!");
      }
      await loadAll();
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/80 p-5 text-slate-100 shadow-lg">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-4">
        <div>
          <h2 className="text-lg font-semibold text-white">
            Encrypted Personal Vault (AES-256-GCM / age)
          </h2>
          <p className="text-xs text-slate-400">
            Keys stay in RAM only. Originals are moved to .solid_quarantine/vault_originals/ rather than hard-deleted.
          </p>
        </div>
        <div className="flex items-center gap-3 text-xs">
          <span
            className={`rounded-full px-3 py-1 font-medium ${
              status?.unlocked
                ? "bg-emerald-500/20 text-emerald-300"
                : "bg-amber-500/20 text-amber-300"
            }`}
          >
            {status?.unlocked
              ? `Unlocked (${Math.ceil((status.seconds_remaining || 0) / 60)}m left)`
              : "Locked"}
          </span>
          {status?.unlocked && (
            <button
              onClick={handleLock}
              className="rounded-lg bg-slate-800 px-3 py-1.5 text-slate-200 hover:bg-slate-700"
            >
              Lock Now
            </button>
          )}
        </div>
      </div>

      {!status?.unlocked && (
        <form onSubmit={handleUnlock} className="mt-4 flex flex-wrap items-center gap-2">
          <input
            type="password"
            value={passphrase}
            onChange={(e) => setPassphrase(e.target.value)}
            placeholder="Enter vault passphrase (min 8 chars)"
            className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white focus:border-indigo-500 focus:outline-hidden"
          />
          <select
            value={ttlSeconds}
            onChange={(e) => setTtlSeconds(Number(e.target.value))}
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-sm text-slate-200"
          >
            <option value={300}>Auto-lock: 5 min</option>
            <option value={900}>Auto-lock: 15 min</option>
            <option value={1800}>Auto-lock: 30 min</option>
          </select>
          <button
            type="submit"
            disabled={passphrase.length < 8}
            className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-500 disabled:opacity-40"
          >
            Unlock Vault
          </button>
        </form>
      )}

      {notice && (
        <div className="mt-3 rounded-lg border border-emerald-700/60 bg-emerald-950/40 px-3 py-2 text-xs text-emerald-300">
          {notice}
        </div>
      )}
      {error && (
        <div className="mt-3 rounded-lg border border-rose-700/60 bg-rose-950/40 px-3 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}

      {readables.length > 0 && (
        <div className="mt-4 rounded-lg border border-amber-700/60 bg-amber-950/30 px-3 py-2 text-xs text-amber-200">
          <p className="font-medium">
            Readable copies of sealed files are still on disk (kept {readables[0].hold_days} days
            after sealing).
          </p>
          <ul className="mt-2 space-y-1.5">
            {readables.map((r) => (
              <li key={r.vault_item_id} className="flex flex-wrap items-center gap-2">
                <span className="min-w-0 flex-1 truncate">
                  {r.filename} ({formatBytes(r.size_bytes)})
                </span>
                {r.ready ? (
                  <button
                    onClick={() => handleRemoveReadable(r.vault_item_id)}
                    disabled={busyId === r.vault_item_id}
                    className={`rounded-lg px-2.5 py-1 font-medium disabled:opacity-40 ${
                      confirmingId === r.vault_item_id
                        ? "bg-rose-600 text-white hover:bg-rose-500"
                        : "bg-slate-800 text-slate-200 hover:bg-slate-700"
                    }`}
                  >
                    {confirmingId === r.vault_item_id
                      ? "Click again to remove it for good"
                      : "Remove the readable copy now"}
                  </button>
                ) : (
                  <span className="text-slate-400">{r.days_left} day(s) left</span>
                )}
                {r.note && <span className="w-full text-slate-400">{r.note}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}

      {!sealing && (
        <div className="mt-4">
          <SwitchedOffNotice detail="Nothing new can be sealed. Sealed files can still be unlocked and opened." />
        </div>
      )}

      <div className="mt-4 flex items-center justify-between">
        <div className="flex gap-2 text-xs">
          <button
            onClick={() => setTab("sealed")}
            className={`rounded-lg px-3 py-1.5 font-medium ${
              tab === "sealed"
                ? "bg-indigo-600 text-white"
                : "bg-slate-800 text-slate-300 hover:bg-slate-700"
            }`}
          >
            Sealed Vault ({items.length})
          </button>
          {sealing && (
          <button
            onClick={() => setTab("candidates")}
            className={`rounded-lg px-3 py-1.5 font-medium ${
              tab === "candidates"
                ? "bg-indigo-600 text-white"
                : "bg-slate-800 text-slate-300 hover:bg-slate-700"
            }`}
          >
            Sensitive Candidates ({candidates.length})
          </button>
          )}
        </div>
        {status && (
          <span className="text-xs text-slate-400">
            Protected: {formatBytes(status.protected_bytes)}
            {status.age_cli_available ? " • age CLI detected" : ""}
          </span>
        )}
      </div>

      {tab === "sealed" || !sealing ? (
        <div className="mt-3 space-y-2">
          {items.length === 0 ? (
            <p className="py-6 text-center text-xs text-slate-500">
              {sealing
                ? "No files sealed yet. Switch to Sensitive Candidates to protect local-only personal files."
                : "No files are sealed."}
            </p>
          ) : (
            items.map((item) => (
              <div
                key={item.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs"
              >
                <div className="min-w-0 flex-1">
                  <div className="truncate font-medium text-slate-100">
                    {item.original_filename}
                  </div>
                  <div className="truncate text-slate-400">
                    {formatBytes(item.original_size_bytes)} • {item.backend} • {item.status}
                  </div>
                </div>
                <div className="flex gap-2">
                  <button
                    onClick={() => handleVerify(item.id)}
                    disabled={busyId === item.id}
                    className="rounded-md bg-slate-800 px-2.5 py-1 text-slate-200 hover:bg-slate-700 disabled:opacity-50"
                  >
                    Verify
                  </button>
                  <button
                    onClick={() => handleUnseal(item.id)}
                    disabled={!status?.unlocked || busyId === item.id}
                    className="rounded-md bg-emerald-700 px-2.5 py-1 text-white hover:bg-emerald-600 disabled:opacity-40"
                  >
                    Restore
                  </button>
                </div>
              </div>
            ))
          )}
        </div>
      ) : (
        <div className="mt-3 space-y-2">
          {candidates.length === 0 ? (
            <p className="py-6 text-center text-xs text-slate-500">
              All sensitive and local-only files are already protected.
            </p>
          ) : (
            candidates.map((cand) => (
              <div
                key={cand.asset_id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs"
              >
                <div className="min-w-0 flex-1">
                  <div className="truncate font-medium text-slate-100">{cand.filename}</div>
                  <div className="truncate text-slate-400">
                    {cand.root_label} • {formatBytes(cand.size_bytes)}
                  </div>
                </div>
                <button
                  onClick={() => handleSeal(cand.asset_id)}
                  disabled={!status?.unlocked || busyId === cand.asset_id}
                  className="rounded-md bg-indigo-600 px-3 py-1 font-medium text-white hover:bg-indigo-500 disabled:opacity-40"
                >
                  {busyId === cand.asset_id ? "Sealing..." : "Seal to Vault"}
                </button>
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
};

export default PersonalVaultPanel;
