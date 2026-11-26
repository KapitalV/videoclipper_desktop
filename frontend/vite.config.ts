import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import process from "node:process";

// Tauri expects a fixed dev port and no clearing of the console.
export default defineConfig({
  plugins: [react(), {
    name: "dev-engine-origin",
    apply: "serve",
    configureServer(server) {
      server.middlewares.use((request, response, next) => {
        const origin = request.headers.origin;
        if (request.url?.startsWith("/api/") && origin && origin !== `http://${request.headers.host}`) {
          response.statusCode = 403;
          response.end("Untrusted origin");
          return;
        }
        next();
      });
    },
  }],
  clearScreen: false,
  server: {
    port: 5174,
    strictPort: true,
    host: "localhost",
    proxy: {
      "/api": {
        target: "http://127.0.0.1:18080",
        changeOrigin: true,
        headers: {
          Origin: "http://localhost:5174",
          "X-Electro-Token": process.env.ELECTRO_DEV_ENGINE_TOKEN || "",
        },
      },
    },
    watch: {
      ignored: ["**/src-tauri/**", "**/backend/**"],
    },
  },
  envPrefix: ["VITE_", "TAURI_"],
  build: {
    outDir: "dist",
    target: "chrome110",
    minify: "esbuild",
    sourcemap: false,
  },
});
