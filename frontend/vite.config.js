import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The UI talks to the backend through this dev-server proxy, so the browser only ever sees
// localhost:5173 and never holds AI provider keys (they stay in backend/.env).
const backend = process.env.AIAB_BACKEND_URL || 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: { '/api': { target: backend, changeOrigin: false }, '/preview': { target: backend, changeOrigin: false } },
  },
  preview: { host: '127.0.0.1', port: 5173, proxy: { '/api': { target: backend }, '/preview': { target: backend } } },
})
