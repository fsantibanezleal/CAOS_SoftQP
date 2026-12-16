// TEST ONLY. Copied byte-for-byte outside discovery and run by the real child Vitest.
import * as fs from 'node:fs';
import { createHash } from 'node:crypto';
import { dirname, join, resolve } from 'node:path';
import { afterAll, afterEach, beforeAll, beforeEach, expect, it } from 'vitest';
import { createOwnedFixtureGroup, type OwnedFixtureCaseToken } from './owned-fixture-group';
import { CASES, EXPECTED_HELPER_SHA, WITNESS_CAP, type Event, type FrameworkCase, type Origin, type Witness } from './owned-fixture-framework.contract';

function required(name: string): string { const value = process.env[name]; if (!value) throw new Error('TCF_missing_' + name); return value; }
const mode = required('TCF_MODE');
if (mode !== 'healthy' && mode !== 'adverse') throw new Error('TCF_mode');
const runRoot = resolve(required('TCF_RUN_ROOT'));
const witnessPath = resolve(required('TCF_WITNESS_PATH'));
if (dirname(witnessPath) !== runRoot) throw new Error('TCF_witness_parent');
const hash = (bytes: Buffer) => createHash('sha256').update(bytes).digest('hex');
const helperSha256 = hash(fs.readFileSync(new URL('./owned-fixture-group.ts', import.meta.url)));
const fixtureSha256 = hash(fs.readFileSync(new URL('./throw.test.ts', import.meta.url)));
if (helperSha256 !== EXPECTED_HELPER_SHA || helperSha256 !== required('TCF_HELPER_SHA') || fixtureSha256 !== required('TCF_FIXTURE_SHA')) throw new Error('TCF_copied_source_binding');
let group: ReturnType<typeof createOwnedFixtureGroup>;
const tokens = new WeakMap<object, OwnedFixtureCaseToken>();
const tasks = new Map<string, object>();
const paths = new Map<string, string>();
const endCounts = new Map<string, number>();
const ended = new Set<string>();
let active: OwnedFixtureCaseToken | undefined;
let activeTask: object | undefined;
let next = 0; let sequence = 0; let witnessBytes = 0;
function definition(title: string): FrameworkCase { const value = CASES.find((entry) => entry.title === title); if (!value) throw new Error('TCF_unassigned_task'); return value; }
function absent(path: string): boolean {
  try { fs.lstatSync(path); return false; }
  catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') return true; throw error; }
}
type Detail = Partial<Omit<Witness, 'schema' | 'seq' | 'event' | 'origin' | 'helperSha256' | 'fixtureSha256'>>;
function event(kind: Event, origin: Origin, detail: Detail = {}) {
  const row: Witness = { schema: 'template-fixture-framework-witness/1', seq: ++sequence, event: kind, origin,
    title: null, phase: null, marker: null, path: null, tokenIssued: false, tokenConsumed: false,
    endCalls: 0, active: null, absent: null, priorTitle: null, priorAbsent: null, priorTokenConsumed: null,
    helperSha256, fixtureSha256, ...detail };
  const bytes = Buffer.from(JSON.stringify(row) + '\n');
  if (sequence > 64 || bytes.length > WITNESS_CAP - witnessBytes) throw new Error('TCF_witness_cap');
  fs.appendFileSync(witnessPath, bytes); witnessBytes += bytes.length;
}
function activeToken(task: object): OwnedFixtureCaseToken {
  const token = tokens.get(task);
  if (!token || token !== active || task !== activeTask) throw new Error('TCF_task_token');
  expect(group.snapshot().state).toBe('OPEN'); expect(group.snapshot().active).toBe('ACTIVE');
  return token;
}
function issue(entry: FrameworkCase, origin: Origin) {
  if (!activeTask) throw new Error('TCF_no_active_task');
  const path = group.registerCase(activeToken(activeTask), 'r' + next++); paths.set(entry.title, path);
  fs.writeFileSync(join(path, 'marker'), entry.title, { flag: 'wx' });
  event('issue', origin, { title: entry.title, phase: entry.phase, path, tokenIssued: true, active: 'ACTIVE', absent: false });
  return path;
}
function assigned(entry: FrameworkCase, origin: Origin) {
  if (mode === 'adverse') {
    if (entry.marker === null) throw new Error('TCF_missing_marker');
    event('throw', origin, { title: entry.title, phase: entry.phase, marker: entry.marker, path: paths.get(entry.title) ?? null, tokenIssued: true, active: 'ACTIVE' });
    throw new Error(entry.marker);
  }
}

beforeAll(() => {
  fs.writeFileSync(witnessPath, '', { flag: 'wx' });
  group = createOwnedFixtureGroup(join(runRoot, 'fixtures'), 'framework-child-');
  event('beforeAll', 'beforeAll', { path: group.root, absent: false });
});
beforeEach((context) => {
  const entry = definition(context.task.name);
  const token = group.beginCase(); tokens.set(context.task, token); tasks.set(entry.title, context.task); active = token; activeTask = context.task;
  activeToken(context.task);
  event('begin', 'beforeEach', { title: entry.title, phase: entry.phase, tokenIssued: true, active: 'ACTIVE' });
  if (entry.phase === 'beforeEach-partial') {
    const path = issue(entry, 'beforeEach'); fs.mkdirSync(join(path, 'partial', 'nested'), { recursive: true });
    fs.writeFileSync(join(path, 'partial', 'nested', 'value'), 'partial setup', { flag: 'wx' });
    assigned(entry, 'beforeEach'); // This actual exception escapes the framework beforeEach.
  }
});
afterEach((context) => {
  const entry = definition(context.task.name); const token = activeToken(context.task);
  const calls = (endCounts.get(entry.title) ?? 0) + 1; endCounts.set(entry.title, calls);
  if (calls !== 1) throw new Error('TCF_duplicate_end');
  group.endCase(token); // Only the actual framework hook ends the issued case.
  expect(tokens.delete(context.task)).toBe(true); if (active === token) active = undefined; if (activeTask === context.task) activeTask = undefined;
  const path = paths.get(entry.title) ?? null;
  if (path !== null) expect(absent(path)).toBe(true);
  expect(group.snapshot().active).toBeNull(); expect(tokens.has(context.task)).toBe(false);
  ended.add(entry.title);
  event('afterEach', 'afterEach', { title: entry.title, phase: entry.phase, path, tokenIssued: true, tokenConsumed: true, endCalls: calls, absent: true });
});
afterAll(() => {
  expect(ended.size).toBe(6); expect([...endCounts.values()]).toEqual([1, 1, 1, 1, 1, 1]);
  group.close(); expect(absent(group.root)).toBe(true);
  event('afterAll', 'afterAll', { path: group.root, absent: true });
});
for (const entry of CASES) {
  it(entry.title, (context) => {
    activeToken(context.task);
    if (entry.phase === 'companion') {
      if (entry.prior === null) throw new Error('TCF_companion_prior');
      const priorTask = tasks.get(entry.prior); if (!priorTask) throw new Error('TCF_prior_task_missing');
      expect(ended.has(entry.prior)).toBe(true); expect(tokens.has(priorTask)).toBe(false); expect(endCounts.get(entry.prior)).toBe(1);
      const priorPath = paths.get(entry.prior); if (priorPath !== undefined) expect(absent(priorPath)).toBe(true);
      const path = issue(entry, 'test-body');
      event('companion', 'test-body', { title: entry.title, phase: entry.phase, path, tokenIssued: true, active: 'ACTIVE', priorTitle: entry.prior, priorAbsent: true, priorTokenConsumed: true });
      return;
    }
    if (entry.phase === 'body-after-issue') issue(entry, 'test-body');
    if (entry.phase !== 'beforeEach-partial') assigned(entry, 'test-body');
    event('body-return', 'test-body', { title: entry.title, phase: entry.phase, path: paths.get(entry.title) ?? null, tokenIssued: true, active: 'ACTIVE' });
  });
}
