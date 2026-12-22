import { DatabaseSync } from 'node:sqlite';
import fs from 'node:fs';
import path from 'node:path';
import { config } from './config.ts';
export function openDatabase(filename: string) {
  if (filename !== ':memory:') fs.mkdirSync(path.dirname(filename), { recursive: true });
  const db = new DatabaseSync(filename);
  db.exec(`PRAGMA foreign_keys=ON; PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;
    CREATE TABLE IF NOT EXISTS departments (id TEXT PRIMARY KEY, name TEXT NOT NULL, parent_id TEXT);
    CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, name TEXT NOT NULL, avatar TEXT NOT NULL DEFAULT '', department_ids TEXT NOT NULL DEFAULT '[]', role TEXT NOT NULL CHECK(role IN ('admin','employee')), active INTEGER NOT NULL DEFAULT 1, union_id TEXT UNIQUE);
    CREATE TABLE IF NOT EXISTS admin_grants (user_id TEXT PRIMARY KEY REFERENCES users(id), id TEXT NOT NULL UNIQUE, granted_by TEXT NOT NULL REFERENCES users(id), granted_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS admin_grant_events (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), actor_id TEXT NOT NULL REFERENCES users(id), action TEXT NOT NULL CHECK(action IN ('grant','revoke')), grant_id TEXT NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), csrf TEXT NOT NULL, expires_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS login_challenges (token_hash TEXT PRIMARY KEY, expires_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS templates (id TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL, current_version_id TEXT, created_by TEXT NOT NULL REFERENCES users(id), created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS template_versions (id TEXT PRIMARY KEY, template_id TEXT NOT NULL REFERENCES templates(id), version INTEGER NOT NULL, data_json TEXT NOT NULL, source TEXT NOT NULL, prompt TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL REFERENCES users(id), created_at TEXT NOT NULL, UNIQUE(template_id,version));
    CREATE TABLE IF NOT EXISTS generation_jobs (id TEXT PRIMARY KEY, status TEXT NOT NULL, progress TEXT NOT NULL, error TEXT, template_id TEXT REFERENCES templates(id), request_json TEXT NOT NULL, evidence_json TEXT NOT NULL DEFAULT '[]', created_by TEXT NOT NULL REFERENCES users(id), created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS exams (id TEXT PRIMARY KEY, title TEXT NOT NULL, template_id TEXT NOT NULL REFERENCES templates(id), template_version_id TEXT NOT NULL REFERENCES template_versions(id), questions_json TEXT NOT NULL, duration_minutes INTEGER NOT NULL, pass_score INTEGER NOT NULL, starts_at TEXT NOT NULL, ends_at TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('draft','published','closed')), review_policy TEXT NOT NULL, created_by TEXT NOT NULL REFERENCES users(id), created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS exam_assignments (exam_id TEXT NOT NULL REFERENCES exams(id), user_id TEXT NOT NULL REFERENCES users(id), assigned_at TEXT NOT NULL, PRIMARY KEY(exam_id,user_id));
    CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, exam_id TEXT NOT NULL REFERENCES exams(id), user_id TEXT NOT NULL REFERENCES users(id), answers_json TEXT NOT NULL DEFAULT '{}', started_at TEXT NOT NULL, deadline_at TEXT NOT NULL, submitted_at TEXT, score INTEGER, correct_count INTEGER, graded_json TEXT, auto_submitted INTEGER NOT NULL DEFAULT 0, UNIQUE(exam_id,user_id));
    CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS attempts_deadline ON attempts(deadline_at) WHERE submitted_at IS NULL;
    CREATE INDEX IF NOT EXISTS assignments_user ON exam_assignments(user_id);
    PRAGMA user_version=3;
  `);
  return db;
}
export const db = openDatabase(config.database);
export type Db = ReturnType<typeof openDatabase>;
export type Row = Record<string, any>;
export function one(sql: string, ...values: any[]): Row | undefined { return db.prepare(sql).get(...values) as Row | undefined; }
export function all(sql: string, ...values: any[]): Row[] { return db.prepare(sql).all(...values) as Row[]; }
export function run(sql: string, ...values: any[]) { return db.prepare(sql).run(...values); }
export function transaction<T>(fn: () => T): T {
  db.exec('BEGIN IMMEDIATE');
  try { const result = fn(); db.exec('COMMIT'); return result; } catch (e) { db.exec('ROLLBACK'); throw e; }
}
