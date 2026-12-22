import 'dotenv/config';
import path from 'node:path';
import { z } from 'zod';
const env = z.object({
  NODE_ENV: z.string().default('development'), PORT: z.coerce.number().int().min(1).max(65535).default(3001),
  APP_URL: z.url().default('http://localhost:5173'), DEMO_MODE: z.enum(['true', 'false']).default('true'),
  DATABASE_PATH: z.string().default(''), COOKIE_SECURE: z.enum(['true', 'false']).default('false'), ALLOW_HTTP: z.enum(['true', 'false']).default('false'),
  TRUST_PROXY: z.enum(['0', '1']).default('0'), DINGTALK_CORP_ID: z.string().default(''),
  DINGTALK_APP_KEY: z.string().default(''), DINGTALK_APP_SECRET: z.string().default(''), DINGTALK_OPERATOR_USER_ID: z.string().default(''),
  DINGTALK_AGENT_ID: z.string().default(''), ADMIN_USER_IDS: z.string().default(''),
  CODEX_BIN: z.string().default('codex'), CODEX_JS_PATH: z.string().default(''), CODEX_HOME: z.string().default(''),
  CODEX_MODEL: z.string().default(''), GBRAIN_MCP_SERVER: z.string().regex(/^[\w-]+$/).default('gbrain'), GBRAIN_READONLY_TOOLS: z.string().default(''),
  CODEX_TIMEOUT_SECONDS: z.coerce.number().int().min(30).max(1800).default(600), CODEX_MAX_QUESTIONS: z.coerce.number().int().min(1).max(50).default(50),
}).parse(process.env);
export const config = {
  ...env, demo: env.DEMO_MODE === 'true', secure: env.COOKIE_SECURE === 'true',
  root: process.cwd(), database: path.resolve(env.DATABASE_PATH || (env.DEMO_MODE === 'true' ? 'data/exam-demo.sqlite' : 'data/exam.sqlite')),
  adminIds: env.ADMIN_USER_IDS.split(',').map(v => v.trim()).filter(Boolean),
};
if (env.NODE_ENV === 'production') {
  if (config.demo) throw new Error('生产环境必须关闭 DEMO_MODE');
  const protocol = new URL(env.APP_URL).protocol;
  if (protocol === 'https:' && !config.secure) throw new Error('HTTPS 部署必须设置 COOKIE_SECURE=true');
  if (protocol !== 'https:' && !(protocol === 'http:' && env.ALLOW_HTTP === 'true' && !config.secure)) throw new Error('生产环境默认要求 HTTPS；明确使用 HTTP 端口部署时需设置 ALLOW_HTTP=true、COOKIE_SECURE=false');
}
if (!config.demo && !config.adminIds.length) throw new Error('企业模式必须配置 ADMIN_USER_IDS（钉钉 userid）');
