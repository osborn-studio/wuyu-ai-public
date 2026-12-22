import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { themeInitScript } from './shared/themes';
export default defineConfig({
  plugins: [react(), {
    name: 'zhixu-theme-init',
    configureServer(server) { server.middlewares.use('/theme-init.js', (_req, res) => { res.setHeader('Content-Type', 'application/javascript'); res.end(themeInitScript); }); },
    generateBundle() { this.emitFile({ type: 'asset', fileName: 'theme-init.js', source: themeInitScript }); },
    transformIndexHtml() { return [{ tag: 'script', attrs: { src: '/theme-init.js' }, injectTo: 'head-prepend' }]; },
  }],
  server: { host: '127.0.0.1', port: 5173, strictPort: true, proxy: { '/api': 'http://127.0.0.1:3001' } },
  preview: { port: 4173 },
});
