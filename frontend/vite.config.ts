import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The backend runs on :8000; the dev server proxies /api so there's no CORS setup.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/api": process.env.API_URL ?? "http://127.0.0.1:8000" },
  },
});
