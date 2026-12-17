export const REQUEST_GUARD_HEADER = "X-Solid-Request";

/**
 * Adds a custom header to every change request (anything except GET/HEAD).
 * A web page on another site cannot send that header without a browser pre-check,
 * which the local API refuses, so a foreign page cannot make changes here.
 */
export function withRequestGuard(baseFetch: typeof fetch): typeof fetch {
  return (input, init) => {
    const method = (init?.method ?? "GET").toUpperCase();
    if (method === "GET" || method === "HEAD") {
      return baseFetch(input, init);
    }
    const headers = new Headers(init?.headers);
    headers.set(REQUEST_GUARD_HEADER, "1");
    return baseFetch(input, { ...init, headers });
  };
}
