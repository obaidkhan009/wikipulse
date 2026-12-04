import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

// In development the dashboard runs on Vite (port 5173) and the API on FastAPI (port 8000).
// The proxy makes both look like one origin, so the browser needs no CORS and the
// WebSocket URL can always be "same host, /ws".
const backend = process.env.WIKIPULSE_BACKEND ?? 'http://localhost:8000'

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': backend,
      '/health': backend,
      '/ws': { target: backend.replace(/^http/, 'ws'), ws: true },
    },
  },
  test: {
    environment: 'jsdom',
  },
})
