import { QueryClient } from "@tanstack/react-query";

/**
 * One client for the screens' data. It behaves as the screens did without it: a failed request
 * is not repeated and coming back to the window asks nothing. `networkMode: "always"` because the
 * API is on this computer, so requests must run with no internet connection too.
 */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, refetchOnWindowFocus: false, networkMode: "always" },
      mutations: { retry: false, networkMode: "always" },
    },
  });
}
