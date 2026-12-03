import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  return {
    plugins: [vue()],
    build: {
      rollupOptions: {
        output: {
          onlyExplicitManualChunks: true,
          manualChunks(id) {
            // Keep Monaco's per-language tokenizer imports lazy even though the editor core is shared.
            if (
              id.includes('/node_modules/monaco-editor/') &&
              !id.includes('/languages/definitions/')
            )
              return 'monaco-editor'
            // Group the shared table implementation without collecting the package's barrel exports.
            if (id.includes('/node_modules/element-plus/es/components/table/'))
              return 'element-plus-table'
          },
        },
        input: {
          main: fileURLToPath(new URL('./index.html', import.meta.url)),
          admin: fileURLToPath(new URL('./admin/index.html', import.meta.url)),
        },
      },
    },
    server: {
      port: 5173,
      strictPort: true,
      proxy: {
        '/api': { target: env.KF_API_PROXY_TARGET || 'http://127.0.0.1:8000' },
      },
    },
    preview: { port: 4173, strictPort: true },
  }
})
