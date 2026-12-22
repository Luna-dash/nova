import { fileURLToPath } from 'node:url';
import { resolve } from 'node:path';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import { novaDevBridgePlugin } from './devBridgePlugin';

const rootDir = fileURLToPath(new URL('.', import.meta.url));
const repoRoot = resolve(rootDir, '..');

export default defineConfig(({ command }) => {
  const includePreview = command === 'serve' || process.env.NOVA_INCLUDE_PREVIEW === '1';
  return {
    plugins: [react(), tailwindcss(), novaDevBridgePlugin(repoRoot)],
    define: {
      __NOVA_DEV_BRIDGE__: JSON.stringify(command === 'serve'),
    },
    server: { port: 1420, strictPort: true },
    clearScreen: false,
    build: {
      rollupOptions: {
        input: includePreview
          ? {
              main: resolve(rootDir, 'index.html'),
              'design-preview': resolve(rootDir, 'design-preview.html'),
            }
          : {
              main: resolve(rootDir, 'index.html'),
            },
      },
    },
  };
});
