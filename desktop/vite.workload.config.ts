/**
 * Standalone single-file ESM build for NOVA's remote NovaLink workload bundle.
 * Enforces strict zero-@tauri-apps/* isolation and scoped CSS output.
 */
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { defineConfig, transformWithEsbuild, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';

const rootDir = dirname(fileURLToPath(import.meta.url));

function forbidTauriImports(): Plugin {
  return {
    name: 'nova-forbid-tauri-imports',
    resolveId(source, importer) {
      if (source === '@tauri-apps' || source.startsWith('@tauri-apps/')) {
        throw new Error(
          `[nova-workload] Forbidden desktop-only import "${source}"` +
          (importer ? ` from "${importer}"` : '') +
          '. Isolate @tauri-apps/* inside desktopTransport.ts / nativeHost.ts.',
        );
      }
      return null;
    },
  };
}

function minifyEsmLib(): Plugin {
  return {
    name: 'nova-minify-esm-lib',
    async renderChunk(code, chunk) {
      const out = await transformWithEsbuild(code, chunk.fileName, {
        minify: true,
        format: 'esm',
        target: 'es2022',
        legalComments: 'none',
      });
      return { code: out.code, map: null };
    },
  };
}

export default defineConfig({
  root: rootDir,
  plugins: [forbidTauriImports(), react(), minifyEsmLib()],
  define: {
    'process.env.NODE_ENV': '"production"',
  },
  build: {
    outDir: process.env.NOVALINK_WORKLOAD_OUT_DIR
      ? resolve(process.env.NOVALINK_WORKLOAD_OUT_DIR)
      : resolve(rootDir, '../src/nova/novalink_web'),
    emptyOutDir: false,
    minify: 'esbuild',
    cssCodeSplit: false,
    lib: {
      entry: resolve(rootDir, 'src/workload/index.tsx'),
      formats: ['es'],
      fileName: () => 'nova-workload.js',
    },
    rollupOptions: {
      output: {
        inlineDynamicImports: true,
      },
    },
  },
});
