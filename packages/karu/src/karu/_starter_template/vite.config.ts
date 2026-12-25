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

// Placeholder for asset URLs in dev; replaced with the dev server's real origin once it
// listens, so `vite --port 8123` needs no other edit.
const DEV_ORIGIN_PLACEHOLDER = "__karu_vite_dev_origin__";

function karuHotFilePlugin(): Plugin {
  const hotPath = path.resolve(process.cwd(), "public/hot");
  let cleanupRegistered = false;
  let userOrigin: string | undefined;
  let devOrigin = "";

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
    config(userConfig) {
      userOrigin = userConfig.server?.origin;
      return { server: { origin: userOrigin ?? DEV_ORIGIN_PLACEHOLDER } };
    },
    transform(code) {
      if (devOrigin && code.includes(DEV_ORIGIN_PLACEHOLDER)) {
        return code.replaceAll(DEV_ORIGIN_PLACEHOLDER, devOrigin);
      }
      return undefined;
    },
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
        devOrigin = (userOrigin || `${protocol}://${host}:${port}`).replace(/\/+$/, "");
        // Karu joins @vite/client and entrypoints onto this URL, so include the dev base.
        const base = server.config.base.startsWith("/") ? server.config.base : "/";
        fs.mkdirSync(path.dirname(hotPath), { recursive: true });
        fs.writeFileSync(hotPath, `${devOrigin}${base}\n`, "utf-8");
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

export default defineConfig(({ isSsrBuild }) => ({
  base: "/build/",
  publicDir: false,
  plugins: [react(), tailwindcss(), karuHotFilePlugin()],
  // The renderer holds its dependencies, with React's production build: it runs without
  // node_modules and without NODE_ENV.
  ssr: isSsrBuild ? { noExternal: true } : {},
  define: isSsrBuild ? { "process.env.NODE_ENV": JSON.stringify("production") } : {},
  // `vite build --ssr resources/js/ssr.tsx` writes the server-side renderer, outside public/.
  build: isSsrBuild
    ? { outDir: "build/ssr", emptyOutDir: true }
    : {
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
  },
}));
