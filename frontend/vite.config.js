import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  return {
    plugins: [react()],
    // Plotly is already split into its own chunk and loaded on demand by the chart components.
    build: { chunkSizeWarningLimit: 5000 },
    server: {
      // Dev only: forward /api to the local backend. Production uses same-origin /api or VITE_API_URL.
      proxy: { "/api": env.VITE_DEV_API_PROXY || "http://127.0.0.1:8000" },
    },
  };
});
