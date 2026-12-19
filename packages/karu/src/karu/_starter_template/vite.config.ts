import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  base: "/build/",
  plugins: [react(), tailwindcss()],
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
