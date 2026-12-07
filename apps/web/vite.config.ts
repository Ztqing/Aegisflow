import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');
  const target =
    process.env.VITE_API_PROXY_TARGET ?? env.VITE_API_PROXY_TARGET ?? 'http://localhost:8000';
  return {
    plugins: [react()],
    server: {
      host: '0.0.0.0',
      port: 5173,
      strictPort: true,
      proxy: {
        '/api': {
          target,
          changeOrigin: true,
        },
      },
    },
    preview: {
      host: '0.0.0.0',
      port: 5173,
      strictPort: true,
    },
    build: {
      outDir: 'dist',
      emptyOutDir: true,
      sourcemap: false,
      // 产出 .vite/manifest.json，便于核对入口静态 import 闭包与各懒加载 chunk（不改变运行时行为）
      manifest: true,
      rollupOptions: {
        output: {
          onlyExplicitManualChunks: true,
          /**
           * 给 Recharts 及其专属依赖一个清晰的独立异步 chunk 名（recharts-*.js）。
           * 仅匹配只被懒加载图表模块使用的包，不触碰 react / react-dom / lucide / zustand / SDK 等首屏依赖；
           * onlyExplicitManualChunks 保证未列出的共享依赖不会被并入本 chunk。
           */
          manualChunks(id: string): string | undefined {
            if (
              /[\\/]node_modules[\\/](recharts|recharts-scale|react-smooth|victory-vendor|decimal\.js-light|d3-[a-z-]+|internmap|delaunator|robust-predicates|lodash|lodash-es|react-is|clsx|prop-types|react-transition-group|dom-helpers|eventemitter3|tiny-invariant|fast-equals)[\\/]/.test(
                id,
              )
            ) {
              return 'recharts';
            }
            return undefined;
          },
        },
      },
    },
  };
});
