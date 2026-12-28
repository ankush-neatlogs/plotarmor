import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import { serveApi } from "./mock/server.ts";

const service = process.env.PLOTARMOR_URL; // a running service, to use instead of the examples

export default defineConfig({
  plugins: [
    react(),
    // Only for `vite dev`. A build has no server, and nothing in src/ knows the mock.
    ...(service ? [] : [{
      name: "example-api",
      apply: "serve" as const,
      configureServer: (server: import("vite").ViteDevServer) => {
        server.middlewares.use((request, response, next) =>
          request.url?.startsWith("/v1/") ? serveApi(request, response) : next());
      },
    }]),
  ],
  server: { host: "127.0.0.1", ...(service && { proxy: { "/v1": service } }) },
  build: {
    outDir: fileURLToPath(new URL("../src/plotarmor/webapp", import.meta.url)), // a part of the Python package
    emptyOutDir: true,
    assetsInlineLimit: 0, // a font inside the style sheet would break `default-src 'self'`
    target: "es2023",
  },
});
