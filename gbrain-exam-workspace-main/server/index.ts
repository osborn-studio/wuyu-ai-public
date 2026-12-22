import { config } from './config.ts';
import { db } from './db.ts';
import { refreshUserRoles } from './permissions.ts';
import { createApp } from './app.ts';
import { seedDemo } from './seed.ts';
import { settleExpired } from './domain.ts';
import { startGenerationWorker, stopGenerationWorker } from './integrations/codex.ts';
seedDemo(); refreshUserRoles(); settleExpired(); startGenerationWorker();
const timer = setInterval(() => { try { settleExpired(); } catch { console.error('[exam] 自动交卷扫描失败，将在下轮重试'); } }, 15000);
timer.unref();
const server = createApp().listen(config.PORT, '127.0.0.1', () => console.log(`知序 API · http://127.0.0.1:${config.PORT} · ${config.demo ? '独立演示数据库' : '企业模式'}`));
let shuttingDown = false;
for (const signal of ['SIGINT', 'SIGTERM'] as const) process.on(signal, async () => {
  if (shuttingDown) return;
  shuttingDown = true; clearInterval(timer);
  await stopGenerationWorker();
  server.close(() => { db.close(); process.exit(0); });
});
