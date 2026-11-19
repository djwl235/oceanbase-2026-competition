import { defineConfig } from 'vite';
export default defineConfig({
  server: { proxy: { '/api': 'http://127.0.0.1:8879', '/models': 'http://127.0.0.1:8879', '/ort': 'http://127.0.0.1:8879' } },
  worker: { format: 'es' },
  build: { target: 'esnext' },
});
