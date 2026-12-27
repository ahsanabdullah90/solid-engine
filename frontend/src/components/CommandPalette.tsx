import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  Archive,
  CloudCog,
  CopyCheck,
  Cpu,
  DatabaseBackup,
  FolderKanban,
  Gauge,
  HardDrive,
  Inbox,
  LayoutDashboard,
  Lock,
  MessageSquare,
  Radar,
  Search,
  Sparkles,
  ToggleRight,
  X,
} from "lucide-react";
import { Project } from "../api/client";
import { AppView, useModules } from "./useModules";

/** Entries that lead only to a feature; they are left out while it is off. */
const NEEDS_MODULE: Record<string, string> = {
  "view-duplicates": "duplicates",
  "view-cloud": "cloud-storage",
  "act-chat": "chat",
  "act-sim": "rules",
};

interface PaletteItem {
  id: string;
  label: string;
  detail: string;
  group: "Views" | "Actions" | "Projects";
  shortcut?: string;
  icon: React.ReactNode;
  run: () => void;
}

interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  onSelectTab: (tab: AppView) => void;
  onOpenChat: () => void;
  onQuickScan: () => void;
  projects: Project[];
}

export default function CommandPalette({
  open,
  onClose,
  onSelectTab,
  onOpenChat,
  onQuickScan,
  projects,
}: CommandPaletteProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const [selectedIndex, setSelectedIndex] = useState(0);
  const { isOn } = useModules();

  const items: PaletteItem[] = useMemo(() => {
    const viewItems: PaletteItem[] = [
      {
        id: "view-dashboard",
        label: "Command Center",
        detail: "Telemetry, system alerts, project health & watched folders",
        group: "Views",
        shortcut: "1",
        icon: <LayoutDashboard className="h-4 w-4 text-indigo-400" />,
        run: () => onSelectTab("dashboard"),
      },
      {
        id: "view-hub",
        label: "Projects & Hub",
        detail: "Hybrid search, projects, timelines & asset browser",
        group: "Views",
        shortcut: "2",
        icon: <FolderKanban className="h-4 w-4 text-sky-400" />,
        run: () => onSelectTab("hub"),
      },
      {
        id: "view-inbox",
        label: "Inbox & Smart Rules",
        detail: "LangGraph approvals, dry-run rule simulation & audit rollback",
        group: "Views",
        shortcut: "3",
        icon: <Inbox className="h-4 w-4 text-violet-400" />,
        run: () => onSelectTab("inbox"),
      },
      {
        id: "view-duplicates",
        label: "Duplicates & Diff",
        detail: "Exact SHA-256, near-text & near-image duplicate resolution",
        group: "Views",
        shortcut: "4",
        icon: <CopyCheck className="h-4 w-4 text-amber-400" />,
        run: () => onSelectTab("duplicates"),
      },
      {
        id: "view-cloud",
        label: "Cloud Offload",
        detail: "Checksum-verified rclone & Google Drive reconciliation",
        group: "Views",
        shortcut: "5",
        icon: <CloudCog className="h-4 w-4 text-emerald-400" />,
        run: () => onSelectTab("cloud"),
      },
      {
        id: "view-vault",
        label: "Personal Vault",
        detail: "RAM-locked AES-256-GCM / age encrypted personal documents",
        group: "Views",
        shortcut: "6",
        icon: <Lock className="h-4 w-4 text-rose-400" />,
        run: () => onSelectTab("vault"),
      },
      {
        id: "view-quarantine",
        label: "Quarantine & Space",
        detail: "Storage analytics & guarded PERMANENTLY_PURGE review",
        group: "Views",
        shortcut: "7",
        icon: <Archive className="h-4 w-4 text-slate-400" />,
        run: () => onSelectTab("quarantine"),
      },
      {
        id: "view-drives",
        label: "Drives & Fleet",
        detail: "Drive roster, safe eject & SHA-256 integrity sweeps",
        group: "Views",
        shortcut: "8",
        icon: <HardDrive className="h-4 w-4 text-teal-400" />,
        run: () => onSelectTab("drives"),
      },
      {
        id: "view-gpu",
        label: "AI & GPU Pipeline",
        detail: "VRAM, vision model load/evict, job queue & spend cap",
        group: "Views",
        shortcut: "9",
        icon: <Cpu className="h-4 w-4 text-emerald-400" />,
        run: () => onSelectTab("gpu"),
      },
      {
        id: "view-backups",
        label: "Backups & Restore",
        detail: "Snapshot history, restore drills & schedules",
        group: "Views",
        shortcut: "0",
        icon: <DatabaseBackup className="h-4 w-4 text-sky-400" />,
        run: () => onSelectTab("backups"),
      },
      {
        id: "view-system",
        label: "System Check",
        detail: "What this computer can run, module by module",
        group: "Views",
        icon: <Gauge className="h-4 w-4 text-amber-400" />,
        run: () => onSelectTab("system"),
      },
      {
        id: "view-features",
        label: "Features",
        detail: "Switch each feature on or off",
        group: "Views",
        icon: <ToggleRight className="h-4 w-4 text-emerald-400" />,
        run: () => onSelectTab("features"),
      },
    ];
    const actionItems: PaletteItem[] = [
      {
        id: "act-chat",
        label: "Ask Your Projects",
        detail: "Open privacy-routed RAG drawer with verifiable file citations",
        group: "Actions",
        icon: <MessageSquare className="h-4 w-4 text-indigo-400" />,
        run: onOpenChat,
      },
      {
        id: "act-scan",
        label: "Quick Scan Watched Folders",
        detail: "Run non-blocking reconciliation across enabled watched roots",
        group: "Actions",
        icon: <Radar className="h-4 w-4 text-teal-400" />,
        run: onQuickScan,
      },
      {
        id: "act-sim",
        label: "Simulate Smart Rules (Dry Run)",
        detail: "Open Inbox & Smart Rules to preview rule matches & conflicts",
        group: "Actions",
        icon: <Sparkles className="h-4 w-4 text-violet-400" />,
        run: () => onSelectTab("inbox"),
      },
    ];

    const projectItems: PaletteItem[] = projects.map((p) => ({
      id: `proj-${p.id}`,
      label: p.name,
      detail: p.canonical_folder || p.description || "Jump to Projects & Hub",
      group: "Projects",
      icon: <FolderKanban className="h-4 w-4 text-sky-400" />,
      run: () => onSelectTab("hub"),
    }));

    return [...viewItems, ...actionItems, ...projectItems].filter(
      (item) => !NEEDS_MODULE[item.id] || isOn(NEEDS_MODULE[item.id])
    );
  }, [projects, onSelectTab, onOpenChat, onQuickScan, isOn]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return items;
    return items.filter(
      (item) =>
        item.label.toLowerCase().includes(q) ||
        item.detail.toLowerCase().includes(q) ||
        item.group.toLowerCase().includes(q)
    );
  }, [items, query]);

  useEffect(() => {
    setSelectedIndex(0);
  }, [query, open]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    if (open) {
      setQuery("");
      setSelectedIndex(0);
      if (!dialog.open) {
        dialog.showModal();
      }
      window.setTimeout(() => inputRef.current?.focus(), 0);
    } else if (dialog.open) {
      dialog.returnValue = "";
      dialog.close();
    }
  }, [open]);

  // Light-dismiss fallback for browsers without <dialog closedby="any">
  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog || "closedBy" in HTMLDialogElement.prototype) return;

    let pressedOutside = false;
    const isOutside = (e: PointerEvent) => {
      const r = dialog.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    const onDown = (e: PointerEvent) => {
      pressedOutside = isOutside(e);
    };
    const onUp = (e: PointerEvent) => {
      if (pressedOutside && isOutside(e)) {
        dialog.close();
      }
    };
    dialog.addEventListener("pointerdown", onDown);
    dialog.addEventListener("pointerup", onUp);
    return () => {
      dialog.removeEventListener("pointerdown", onDown);
      dialog.removeEventListener("pointerup", onUp);
    };
  }, []);

  const executeItem = (item: PaletteItem | undefined) => {
    if (!item) return;
    onClose();
    item.run();
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setSelectedIndex((prev) => (filtered.length > 0 ? (prev + 1) % filtered.length : 0));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setSelectedIndex((prev) =>
        filtered.length > 0 ? (prev - 1 + filtered.length) % filtered.length : 0
      );
    } else if (e.key === "Enter" && filtered.length > 0) {
      e.preventDefault();
      executeItem(filtered[selectedIndex] ?? filtered[0]);
    }
  };

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby="cmd-palette-title"
      onClose={() => {
        if (dialogRef.current) dialogRef.current.returnValue = "";
        onClose();
      }}
      {...({ closedby: "any" } as Record<string, string>)}
      className="mt-[12vh] w-full max-w-xl overflow-hidden rounded-2xl border border-white/15 bg-[#0c111d]/95 p-0 text-slate-100 shadow-2xl shadow-black/80 ring-1 ring-indigo-500/20"
    >
      <h2 id="cmd-palette-title" className="sr-only">
        Solid Engine Command Palette
      </h2>
      <div className="flex items-center gap-3 border-b border-white/8 px-4 py-3.5">
        <Search className="h-4 w-4 shrink-0 text-indigo-400" />
        <input
          ref={inputRef}
          autoFocus
          type="text"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder="Type a command or jump to a project, view, or action..."
          className="flex-1 bg-transparent text-sm text-white placeholder-slate-500 focus:outline-hidden"
        />
        <span className="kbd-key">ESC</span>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close command palette"
          className="rounded-lg p-1 text-slate-400 hover:bg-white/10 hover:text-white"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      </div>

      <div className="max-h-80 overflow-y-auto p-2 scrollbar-thin">
        {filtered.length === 0 ? (
          <div className="px-3 py-6 text-center text-xs text-slate-400">
            No matching views, actions, or projects.
          </div>
        ) : (
          filtered.map((item, idx) => (
            <button
              key={item.id}
              type="button"
              onClick={() => executeItem(item)}
              onMouseEnter={() => setSelectedIndex(idx)}
              className={`flex w-full items-center justify-between rounded-xl px-3 py-2.5 text-left text-xs transition ${
                idx === selectedIndex
                  ? "border border-indigo-400/30 bg-indigo-500/15 text-white"
                  : "border border-transparent text-slate-300 hover:bg-white/4"
              }`}
            >
              <div className="flex min-w-0 items-center gap-3">
                <span className="shrink-0">{item.icon}</span>
                <div className="min-w-0">
                  <div className="truncate font-medium text-white">{item.label}</div>
                  <div className="truncate text-[11px] text-slate-400">{item.detail}</div>
                </div>
              </div>
              <div className="ml-3 flex shrink-0 items-center gap-2">
                <span className="font-mono text-[10px] uppercase text-slate-500">{item.group}</span>
                {item.shortcut && <span className="kbd-key">{item.shortcut}</span>}
              </div>
            </button>
          ))
        )}
      </div>

      <div className="flex items-center justify-between border-t border-white/[0.07] bg-black/30 px-4 py-2 font-mono text-[10px] text-slate-500">
        <span>↑↓ Navigate · ↵ Execute · Esc Dismiss</span>
        <span>Solid Engine Local Command Bus</span>
      </div>
    </dialog>
  );
}
