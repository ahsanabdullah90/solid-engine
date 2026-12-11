import React from "react";
import { AlertOctagon, Check, ClipboardCopy, RotateCcw } from "lucide-react";

interface ErrorBoundaryState {
  hasError: boolean;
  error: Error | null;
  componentStack: string | null;
  copied: boolean;
}

function redactFrontendText(raw: string): string {
  return raw
    .replace(/sk-ant-[A-Za-z0-9\-_]+/g, "[REDACTED_API_KEY]")
    .replace(/sk-[A-Za-z0-9\-_]{12,}/g, "[REDACTED_API_KEY]")
    .replace(/Bearer\s+[A-Za-z0-9._\-]+/gi, "Bearer [REDACTED]");
}

export default class ErrorBoundary extends React.Component<
  { children: React.ReactNode },
  ErrorBoundaryState
> {
  constructor(props: { children: React.ReactNode }) {
    super(props);
    this.state = {
      hasError: false,
      error: null,
      componentStack: null,
      copied: false,
    };
  }

  static getDerivedStateFromError(error: Error): Partial<ErrorBoundaryState> {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo): void {
    this.setState({
      error,
      componentStack: info.componentStack || null,
    });
  }

  private buildMarkdownReport(): string {
    const err = this.state.error;
    const message = redactFrontendText(err?.message || "Unexpected React render error");
    const stack = redactFrontendText(
      [err?.stack || "", this.state.componentStack || ""].filter(Boolean).join("\n")
    );
    return [
      "### Solid Engine Bug Report",
      "- **Incident ID:** `frontend-render-crash`",
      `- **Timestamp (UTC):** \`${new Date().toISOString()}\``,
      "- **Service / Severity:** `frontend` / `CRITICAL`",
      "- **Error Code:** `REACT_RENDER_CRASH`",
      `- **System Health:** \`url=${window.location.pathname}\``,
      "- **Context:** `boundary=AppErrorBoundary`",
      `- **What Happened:** ${message}`,
      "- **Sanitized Traceback / Logs:**",
      "  ```text",
      `  ${stack || "No stack trace available."}`,
      "  ```",
    ].join("\n");
  }

  private handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(this.buildMarkdownReport());
      this.setState({ copied: true });
      window.setTimeout(() => this.setState({ copied: false }), 2500);
    } catch {
      // Clipboard API unavailable in restricted contexts
    }
  };

  private handleReload = () => {
    this.setState({ hasError: false, error: null, componentStack: null, copied: false });
  };

  render() {
    if (!this.state.hasError) {
      return this.props.children;
    }

    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-950 p-6 text-slate-100">
        <div className="w-full max-w-2xl rounded-2xl border border-rose-500/40 bg-slate-900 p-6 shadow-2xl">
          <div className="flex items-start gap-3">
            <AlertOctagon className="mt-0.5 h-6 w-6 shrink-0 text-rose-400" />
            <div className="flex-1">
              <h1 className="text-lg font-semibold text-white">Control Center UI Encountered an Error</h1>
              <p className="mt-1 text-sm text-slate-300">
                Solid Engine isolated this view crash so your local data and background workers remain safe.
              </p>
              <div className="mt-4 rounded-lg border border-slate-800 bg-slate-950 p-3 font-mono text-xs text-rose-300">
                {redactFrontendText(this.state.error?.message || "Unknown UI crash")}
              </div>
              <div className="mt-5 flex flex-wrap gap-3">
                <button
                  onClick={this.handleReload}
                  className="inline-flex items-center gap-2 rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-500"
                >
                  <RotateCcw className="h-4 w-4" /> Reload View
                </button>
                <button
                  onClick={this.handleCopy}
                  className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-800 px-4 py-2 text-sm font-medium text-slate-200 hover:bg-slate-700"
                >
                  {this.state.copied ? <Check className="h-4 w-4 text-emerald-400" /> : <ClipboardCopy className="h-4 w-4" />}
                  {this.state.copied ? "Copied Bug Report!" : "Copy Bug Report"}
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    );
  }
}
