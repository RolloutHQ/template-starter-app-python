import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    port: Number(process.env.PORT || 5173),
    proxy: (() => {
      const target = process.env.BACKEND_URL || "http://127.0.0.1:4567";
      return {
        "/api": {
          target,
          changeOrigin: true
        },
        "/rollout-token": {
          target,
          changeOrigin: true
        },
        "/webhooks": {
          target,
          changeOrigin: true
        },
        "/healthz": {
          target,
          changeOrigin: true
        }
      };
    })()
  }
});
