import React, { useEffect, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from "lucide-react";

export interface LiveEvent {
  id: string;
  type: string;
  severity: "info" | "success" | "warning" | "error";
  title: string;
  detail?: string;
  payload?: Record<string, unknown>;
  timestamp: string;
}

interface Props {
  onEvent?: (event: LiveEvent) => void;
  /** The socket opened (true) or was lost (false). */
  onConnection?: (up: boolean) => void;
  maxVisible?: number;
}

const SEVERITY_STYLE: Record<string, string> = {
  info: "border-sky-500/40 bg-slate-900/95 text-sky-100",
  success: "border-emerald-500/40 bg-slate-900/95 text-emerald-100",
  warning: "border-amber-500/40 bg-slate-900/95 text-amber-100",
  error: "border-rose-500/40 bg-slate-900/95 text-rose-100",
};

export default function LiveToastFeed({ onEvent, onConnection, maxVisible = 4 }: Props) {
  const [toasts, setToasts] = useState<LiveEvent[]>([]);
  const retryDelayRef = useRef(1500);
  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent;
  const onConnectionRef = useRef(onConnection);
  onConnectionRef.current = onConnection;

  useEffect(() => {
    let closed = false;
    let socket: WebSocket | null = null;
    let reconnectTimer: number | null = null;

    const connect = () => {
      if (closed) return;
      const proto = window.location.protocol === "https:" ? "wss" : "ws";
      const wsUrl = `${proto}://${window.location.host}/ws/events`;
      socket = new WebSocket(wsUrl);

      socket.onopen = () => {
        retryDelayRef.current = 1500;
        onConnectionRef.current?.(true);
      };

      socket.onmessage = (msg) => {
        try {
          const data = JSON.parse(msg.data) as LiveEvent;
          if (data.type === "PING" || data.type === "CONNECTED") return;
          onEventRef.current?.(data);
          setToasts((prev) => [data, ...prev].slice(0, maxVisible));
          window.setTimeout(() => {
            setToasts((prev) => prev.filter((t) => t.id !== data.id));
          }, 7000);
        } catch {
          // Ignore malformed frames
        }
      };

      socket.onclose = () => {
        if (closed) return;
        onConnectionRef.current?.(false);
        reconnectTimer = window.setTimeout(() => {
          retryDelayRef.current = Math.min(retryDelayRef.current * 1.5, 15000);
          connect();
        }, retryDelayRef.current);
      };
    };

    connect();
    return () => {
      closed = true;
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      socket?.close();
    };
  }, [maxVisible]);

  if (toasts.length === 0) return null;

  return (
    <div className="fixed bottom-4 right-4 z-50 flex w-80 flex-col gap-2">
      {toasts.map((t) => (
        <div
          key={t.id}
          className={`flex items-start gap-2.5 rounded-xl border p-3 shadow-xl backdrop-blur-sm ${
            SEVERITY_STYLE[t.severity] || SEVERITY_STYLE.info
          }`}
        >
          <div className="mt-0.5 shrink-0">
            {t.severity === "success" ? (
              <CheckCircle2 className="h-4 w-4 text-emerald-400" />
            ) : t.severity === "warning" ? (
              <AlertTriangle className="h-4 w-4 text-amber-400" />
            ) : t.severity === "error" ? (
              <XCircle className="h-4 w-4 text-rose-400" />
            ) : (
              <Info className="h-4 w-4 text-sky-400" />
            )}
          </div>
          <div className="min-w-0 flex-1 text-xs">
            <div className="font-semibold">{t.title}</div>
            {t.detail && <div className="mt-0.5 truncate text-slate-400">{t.detail}</div>}
          </div>
          <button
            onClick={() => setToasts((prev) => prev.filter((item) => item.id !== t.id))}
            className="text-slate-500 hover:text-slate-200"
            aria-label="Dismiss notification"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      ))}
    </div>
  );
}
