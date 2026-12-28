/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The launcher picks free ports and passes them in; `npm run dev` on its own uses the usual two.
const apiPort = Number(process.env.API_PORT) || 8000;
const uiPort = Number(process.env.UI_PORT) || 5173;

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    // The first test of a file also pays for the cold start: on a busy Windows runner that alone
    // has passed the 5 s default.
    testTimeout: 15_000,
  },
  preview: { port: uiPort, strictPort: true },
  server: {
    port: uiPort,
    strictPort: true, // the API trusts this port only, so never move to another one
    proxy: {
      "/api": {
        target: `http://localhost:${apiPort}`,
        changeOrigin: true,
      },
      "/ws": {
        target: `ws://localhost:${apiPort}`,
        ws: true,
      },
    },
  },
});
