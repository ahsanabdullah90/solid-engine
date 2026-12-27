import { createElement, type ReactElement } from "react";
import { QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { vi } from "vitest";

import { createQueryClient } from "../api/queryClient";

/** Renders a screen or component that loads through TanStack Query, with a client of its own unless one is given. */
export function renderWithClient(ui: ReactElement, client = createQueryClient()) {
  return { ...render(createElement(QueryClientProvider, { client }, ui)), client };
}

export interface RecordedFetchCall {
  method: string;
  url: string;
  body: unknown;
}

export interface RouteMockResult {
  status?: number;
  body?: unknown;
}

export type RouteHandler = (
  call: RecordedFetchCall
) => RouteMockResult | unknown | Promise<RouteMockResult | unknown>;

function isRouteMockResult(val: unknown): val is RouteMockResult {
  if (typeof val !== "object" || val === null) return false;
  const obj = val as Record<string, unknown>;
  const keys = Object.keys(obj);
  if (!keys.every((k) => k === "status" || k === "body")) return false;
  if ("status" in obj && typeof obj.status !== "number") return false;
  return "status" in obj || "body" in obj;
}

/**
 * Stub global fetch with a route map keyed by `"METHOD /path"` (or `"/path"` for GET).
 * Returns the recorded call list so tests can assert exact API payloads.
 */
export function mockFetchRoutes(routes: Record<string, RouteHandler>): RecordedFetchCall[] {
  const calls: RecordedFetchCall[] = [];

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
      const rawUrl = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      const url = rawUrl.replace(/^https?:\/\/[^/]+/, "");
      const method = (init?.method ?? "GET").toUpperCase();

      let parsedBody: unknown = undefined;
      if (typeof init?.body === "string" && init.body.length > 0) {
        try {
          parsedBody = JSON.parse(init.body) as unknown;
        } catch {
          parsedBody = init.body;
        }
      }

      const call: RecordedFetchCall = { method, url, body: parsedBody };
      calls.push(call);

      const pathOnly = url.split("?")[0];
      const handler =
        routes[`${method} ${url}`] ??
        routes[`${method} ${pathOnly}`] ??
        (method === "GET" ? routes[url] ?? routes[pathOnly] : undefined);

      if (!handler) {
        return new Response(JSON.stringify({ detail: `Unmocked route: ${method} ${url}` }), {
          status: 404,
          headers: { "Content-Type": "application/json" },
        });
      }

      const result = await handler(call);
      if (isRouteMockResult(result)) {
        const status = result.status ?? 200;
        if (status === 204) {
          return new Response(null, { status: 204 });
        }
        return new Response(JSON.stringify(result.body ?? null), {
          status,
          headers: { "Content-Type": "application/json" },
        });
      }

      return new Response(JSON.stringify(result), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    })
  );

  return calls;
}
