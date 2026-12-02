import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// Hostnames the dev server accepts besides localhost and IP addresses, for running behind a
// reverse proxy: FRONTEND_ALLOWED_HOSTS is a comma-separated list. Unset or empty leaves only Vite's defaults.
const allowedHosts = (process.env.FRONTEND_ALLOWED_HOSTS ?? '')
  .split(',')
  .map((host) => host.trim())
  .filter(Boolean)

// The dev server proxies /api to the backend, so the app and its API share an origin.
export default defineConfig({
  plugins: [react()],
  server: {
    allowedHosts,
    proxy: {
      '/api': process.env.API_URL ?? 'http://localhost:8000',
    },
  },
})
