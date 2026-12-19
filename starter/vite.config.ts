import fs from "node:fs";
import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

const SIGNAL_CODES: Readonly<Record<string, number>> = {
  SIGHUP: 1,
  SIGINT: 2,
  SIGQUIT: 3,
  SIGTERM: 15,
};

function karuHotFilePlugin(): Plugin {
  const hotPath = path.resolve(process.cwd(), "public/hot");
  let cleanupRegistered = false;

  const removeHotFile = () => {
    try {
      fs.unlinkSync(hotPath);
    } catch {
      // Ignore missing hot file during shutdown.
    }
  };

  return {
    name: "karu-hot-file",
    apply: "serve",
    configureServer(server) {
      server.httpServer?.once("listening", () => {
        const address = server.httpServer?.address();
        const host =
          address && typeof address === "object"
            ? address.family === "IPv6"
              ? `[${address.address === "::" ? "::1" : address.address}]`
              : address.address === "0.0.0.0"
                ? "127.0.0.1"
                : address.address
            : "127.0.0.1";
        const port = address && typeof address === "object" ? address.port : 5173;
        const protocol = server.config.server.https ? "https" : "http";
        const rawOrigin = server.config.server.origin || `${protocol}://${host}:${port}`;
        const origin = rawOrigin.replace(/\/+$/, "");
        fs.mkdirSync(path.dirname(hotPath), { recursive: true });
        fs.writeFileSync(hotPath, `${origin}\n`, "utf-8");
      });

      server.httpServer?.once("close", removeHotFile);

      if (!cleanupRegistered) {
        cleanupRegistered = true;
        process.once("exit", removeHotFile);
        for (const signal of ["SIGHUP", "SIGINT", "SIGTERM", "SIGQUIT"] as const) {
          process.once(signal, () => {
            removeHotFile();
            if (process.listenerCount(signal) === 0) {
              process.exit(128 + (SIGNAL_CODES[signal] ?? 1));
            }
          });
        }
      }
    },
  };
}

export default defineConfig({
  base: "/build/",
  publicDir: false,
  plugins: [react(), tailwindcss(), karuHotFilePlugin()],
  build: {
    outDir: "public/build",
    manifest: "manifest.json",
    emptyOutDir: true,
    rollupOptions: {
      input: "resources/js/app.tsx",
    },
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    origin: "http://127.0.0.1:5173",
  },
});
