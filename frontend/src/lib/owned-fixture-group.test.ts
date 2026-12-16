// Test-only ownership controls. Real filesystem targets stay inside a separately owned outer sandbox.
import * as fs from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, dirname, join, relative, resolve } from 'node:path';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { createOwnedFixtureGroup, type OwnedFixtureCaseToken, type OwnedFixtureFaults } from './owned-fixture-group';

type Stamp = Readonly<{ path: string; dev: bigint; ino: bigint }>;
function directory(path: string): Stamp {
  const stat = fs.lstatSync(path, { bigint: true });
  if (!stat.isDirectory() || stat.isSymbolicLink() || relative(path, fs.realpathSync.native(path)) !== '') throw new Error('control sandbox redirected');
  return { path, dev: stat.dev, ino: stat.ino };
}
function ancestors(path: string): Stamp[] {
  const result: Stamp[] = [];
  for (let at = path; ; at = dirname(at)) {
    result.unshift(directory(at));
    if (dirname(at) === at) return result;
  }
}
function intact(stamps: readonly Stamp[]) {
  for (const stamp of stamps) {
    const now = directory(stamp.path);
    if (now.dev !== stamp.dev || now.ino !== stamp.ino) throw new Error('control sandbox identity changed');
  }
}
function gone(path: string) {
  let absent = false;
  try { fs.lstatSync(path); }
  catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') absent = true; else throw error; }
  expect(absent, `expected narrow ENOENT for ${path}`).toBe(true);
}
function sandbox() {
  const parent = resolve(process.env.CAOS_TEMP_ROOT?.trim() || tmpdir());
  const chain = ancestors(parent);
  const root = fs.mkdtempSync(join(parent, 'fixture-lifecycle-controls-'));
  const stamp = directory(root);
  return {
    root,
    dispose() {
      intact(chain); intact([stamp]);
      if (dirname(root) !== parent || !basename(root).startsWith('fixture-lifecycle-controls-')) throw new Error('unissued outer sandbox');
      fs.rmSync(root, { recursive: true, force: false, maxRetries: 0 });
      intact(chain); gone(root);
    },
  };
}
type Sandbox = ReturnType<typeof sandbox>;
function withSandbox(run: (scope: Sandbox) => void) {
  const scope = sandbox();
  // Unexpected assertion/setup failures retain their real scope for diagnosis.
  run(scope);
  scope.dispose();
}
function group(scope: Sandbox, name = 'host', faults: OwnedFixtureFaults = {}) {
  const parent = join(scope.root, name, 'parent');
  fs.mkdirSync(parent, { recursive: true });
  return createOwnedFixtureGroup(parent, 'copy-boundary-', faults);
}
function positive(scope: Sandbox) {
  const g = group(scope, 'positive'); const token = g.beginCase();
  const child = g.registerCase(token, 'r0'); fs.writeFileSync(join(child, 'marker'), 'positive');
  g.endCase(token); gone(child); g.close(); gone(g.root);
}
function link(target: string, at: string) {
  try { fs.symlinkSync(target, at, process.platform === 'win32' ? 'junction' : 'dir'); }
  catch (error) { throw new Error('Real link control unavailable; this is not a platform pass', { cause: error }); }
}
function code(value: string) { return Object.assign(new Error('assigned ' + value), { code: value }); }

function tokenPrimary(scope: Sandbox) {
  positive(scope);
  let calls = 0;
  const g = group(scope, 'tokens', { lstat(_path, actual) { calls++; return actual(); }, mkdir(_path, actual) { calls++; actual(); }, remove(_path, actual) { calls++; actual(); } });
  const tasks = new WeakMap<object, OwnedFixtureCaseToken>();
  const a = {};
  const b = {};
  const token = g.beginCase();
  tasks.set(a, token);
  const child = g.registerCase(token, 'r0');
  fs.writeFileSync(join(child, 'marker'), 'active');
  calls = 0;
  expect(() => { const other = g.beginCase(); tasks.set(b, other); }).toThrow(/fixture_case_busy/);
  const failedBeforeEachToken = tasks.get(b);
  if (failedBeforeEachToken) g.endCase(failedBeforeEachToken);
  expect(fs.readFileSync(join(child, 'marker'), 'utf8')).toBe('active');
  for (const name of ['', '.', '..', '../r1', 'r1/child', '/r1', 'C:/r1', 'D:/r1', 'C:r1', '\\\\host\\share', 'r00', 'sibling', 'r1\\child']) {
      expect(() => g.registerCase(token, name), name).toThrow(/fixture_basename/);
    }
  expect(() => g.registerCase(token, 'r0')).toThrow(/fixture_duplicate_slot/);
  const fake = Object.freeze({}) as OwnedFixtureCaseToken;
  expect(() => g.registerCase(fake, 'r2')).toThrow(/fixture_token/);
  expect(() => g.endCase(fake)).toThrow(/fixture_token/);
  expect(() => g.endCase(child as unknown as OwnedFixtureCaseToken)).toThrow(/fixture_token/);
  expect(calls).toBe(0);
  g.endCase(token);
  tasks.delete(a);
  const next = g.beginCase();
  calls = 0;
  expect(() => g.endCase(token)).toThrow(/fixture_token/);
  expect(() => g.registerCase(token, 'r3')).toThrow(/fixture_token/);
  expect(calls).toBe(0);
  g.endCase(next);
  g.close();
  expect(() => g.beginCase()).toThrow(/fixture_group_closed/);
  expect(() => g.close()).toThrow(/fixture_group_closed/);
}

function crossGroup(scope: Sandbox) {
  positive(scope);
  let calls = 0;
  const g = group(scope, 'tokens', { lstat(_path, actual) { calls++; return actual(); }, mkdir(_path, actual) { calls++; actual(); }, remove(_path, actual) { calls++; actual(); } });
  const token = g.beginCase();
  const child = g.registerCase(token, 'r0');
  fs.writeFileSync(join(child, 'marker'), 'active');
  expect(fs.readFileSync(join(child, 'marker'), 'utf8')).toBe('active');
  const other = group(scope, 'other');
  const otherToken = other.beginCase();
  calls = 0;
  expect(() => g.endCase(otherToken)).toThrow(/fixture_token/);
  expect(calls).toBe(0);
  other.endCase(otherToken);
  other.close();
  g.endCase(token);
  g.close();
}

function setupThrow(scope: Sandbox, index: number, phase: string) {
  positive(scope);
  const g = group(scope, 'throw-' + index);
  const token = g.beginCase();
  const assigned = new Error('assigned setup ' + phase);
  let child: string | undefined;
  let caught: unknown;
  try {
        try {
          if (phase !== 'before-fixture') child = g.registerCase(token, 'r0');
          if (phase === 'after-partial') { fs.mkdirSync(join(child!, 'nested')); fs.writeFileSync(join(child!, 'nested', 'partial'), 'partial'); }
          throw assigned;
        } finally { g.endCase(token); }
      } catch (error) { caught = error; }
  expect(caught).toBe(assigned);
  if (child) gone(child);
  const next = g.beginCase();
  g.endCase(next);
  g.close();
  gone(g.root);
}

function exclusiveExists(scope: Sandbox) {
  positive(scope);
  let removes = 0;
  const g = group(scope, 'eexist', { remove(_path, actual) { removes++; actual(); } });
  const occupied = join(g.root, 'r0');
  fs.mkdirSync(occupied);
  fs.writeFileSync(join(occupied, 'sentinel'), 'unissued');
  const token = g.beginCase();
  expect(() => g.registerCase(token, 'r0')).toThrow();
  expect(g.snapshot().slots[0]).toMatchObject({ state: 'FAILED', owned: false });
  expect(() => g.endCase(token)).toThrow(/fixture_group_failed/);
  expect(() => g.beginCase()).toThrow(/fixture_group_failed/);
  expect(() => g.close()).toThrow(/fixture_group_failed/);
  expect(removes).toBe(0);
  expect(fs.readFileSync(join(occupied, 'sentinel'), 'utf8')).toBe('unissued');
}

function creationFailure(scope: Sandbox, mode: string) {
  positive(scope);
  let target = '';
  let count = 0;
  const assigned = code('EACCES');
  const h = group(scope, mode, {
        lstat(path, actual) { if (mode === 'capture' && path === target) throw assigned; return actual(); },
        mkdir(_path, actual) { actual(); if (mode === 'mkdir-after') throw assigned; },
        remove(_path, actual) { count++; actual(); },
      });
  target = join(h.root, 'r0');
  const t = h.beginCase();
  expect(() => h.registerCase(t, 'r0')).toThrow(assigned);
  fs.writeFileSync(join(target, 'sentinel'), 'created but not captured');
  expect(h.snapshot().slots[0]).toMatchObject({ state: 'FAILED', owned: false });
  expect(() => h.endCase(t)).toThrow(/fixture_group_failed/);
  expect(() => h.close()).toThrow(/fixture_group_failed/);
  expect(count).toBe(0);
  expect(fs.readFileSync(join(target, 'sentinel'), 'utf8')).toBe('created but not captured');
}

function ordinaryReplacement(scope: Sandbox, mode: string) {
  positive(scope);
  let count = 0;
  const g = group(scope, mode, { remove(_path, actual) { count++; actual(); } });
  const token = g.beginCase();
  const child = g.registerCase(token, 'r0');
  fs.writeFileSync(join(child, 'original'), 'original');
  let replacement: string;
  let saved: string;
  if (mode === 'child') { saved = join(g.root, 'saved'); fs.renameSync(child, saved); fs.mkdirSync(child); replacement = child; }
      else if (mode === 'root') { saved = g.root + '-saved'; fs.renameSync(g.root, saved); fs.mkdirSync(g.root); replacement = g.root; }
      else {
        const host = dirname(dirname(g.root)); saved = host + '-saved'; fs.renameSync(host, saved);
        fs.mkdirSync(join(host, 'parent', basename(g.root)), { recursive: true }); replacement = host;
      }
  fs.writeFileSync(join(replacement, 'sentinel'), 'replacement');
  expect(() => g.endCase(token)).toThrow();
  expect(g.snapshot().state).toBe('FAILED');
  expect(() => g.beginCase()).toThrow(/fixture_group_failed/);
  expect(() => g.close()).toThrow(/fixture_group_failed/);
  expect(count).toBe(0);
  expect(fs.readFileSync(join(replacement, 'sentinel'), 'utf8')).toBe('replacement');
  expect(fs.lstatSync(saved).isDirectory()).toBe(true);
}

function linkReplacement(scope: Sandbox, mode: string) {
  positive(scope);
  let count = 0;
  const g = group(scope, 'links-' + mode, { remove(_path, actual) { count++; actual(); } });
  const token = g.beginCase();
  const child = g.registerCase(token, 'r0');
  const target = join(scope.root, 'target-' + mode);
  fs.mkdirSync(target);
  fs.writeFileSync(join(target, 'sentinel'), 'link target');
  if (mode === 'root') { fs.renameSync(g.root, g.root + '-saved'); link(target, g.root); }
      else if (mode === 'ancestor') { const host = dirname(dirname(g.root)); fs.renameSync(host, host + '-saved'); link(target, host); }
      else { fs.rmdirSync(child); link(mode === 'dangling' ? join(scope.root, 'missing-target') : target, child); }
  expect(() => g.endCase(token)).toThrow();
  expect(g.snapshot().state).toBe('FAILED');
  expect(count).toBe(0);
  expect(fs.readFileSync(join(target, 'sentinel'), 'utf8')).toBe('link target');
  expect(() => g.close()).toThrow(/fixture_group_failed/);
}

function removalFailure(scope: Sandbox, mode: string) {
  positive(scope);
  let removes = 0;
  const assigned = new Error('assigned remove ' + mode);
  const g = group(scope, mode, { remove(path, actual) {
        removes++;
        if (mode === 'before') throw assigned;
        if (mode === 'partial') { fs.unlinkSync(join(path, 'one')); throw assigned; }
        if (mode === 'after-all') { actual(); throw assigned; }
        // returns-present deliberately does not invoke the default removal.
      } });
  const token = g.beginCase();
  const child = g.registerCase(token, 'r0');
  fs.writeFileSync(join(child, 'one'), 'one');
  fs.writeFileSync(join(child, 'two'), 'two');
  if (mode === 'returns-present') expect(() => g.endCase(token)).toThrow(/fixture_child_still_present/);
      else expect(() => g.endCase(token)).toThrow(assigned);
  expect(g.snapshot()).toMatchObject({ state: 'FAILED', active: 'FAILED' });
  expect(g.snapshot().slots[0]).toMatchObject({ state: 'FAILED', owned: true });
  expect(() => g.endCase(token)).toThrow(/fixture_group_failed/);
  expect(() => g.beginCase()).toThrow(/fixture_group_failed/);
  expect(() => g.close()).toThrow(/fixture_group_failed/);
  expect(removes).toBe(1);
  if (mode === 'after-all') gone(child); else expect(fs.readFileSync(join(child, 'two'), 'utf8')).toBe('two');
  if (mode === 'partial') gone(join(child, 'one'));
}

function realAbsence(scope: Sandbox) {
  positive(scope);
  const g = group(scope, 'real-absence');
  const token = g.beginCase();
  const child = g.registerCase(token, 'r0');
  fs.rmdirSync(child);
  g.endCase(token);
  g.close();
}

function statFailure(scope: Sandbox, errorCode: string) {
  positive(scope);
  let target = '';
  let fault = false;
  let count = 0;
  const assigned = code(errorCode);
  const h = group(scope, errorCode, { lstat(path, actual) { if (fault && path === target) throw assigned; return actual(); }, remove(_path, actual) { count++; actual(); } });
  const t = h.beginCase();
  target = h.registerCase(t, 'r0');
  fs.writeFileSync(join(target, 'sentinel'), 'stat refusal');
  fault = true;
  expect(() => h.endCase(t)).toThrow(assigned);
  expect(h.snapshot().state).toBe('FAILED');
  expect(count).toBe(0);
  expect(fs.readFileSync(join(target, 'sentinel'), 'utf8')).toBe('stat refusal');
  expect(() => h.close()).toThrow(/fixture_group_failed/);
}

function missingRoot(scope: Sandbox) {
  positive(scope);
  const missing = group(scope, 'missing-root');
  const t = missing.beginCase();
  missing.registerCase(t, 'r0');
  fs.renameSync(missing.root, missing.root + '-saved');
  expect(() => missing.endCase(t)).toThrow();
  expect(missing.snapshot().state).toBe('FAILED');
  expect(() => missing.close()).toThrow(/fixture_group_failed/);
}

it("adversarial: normal nested cleanup observes absence in the next case and closes an empty root", () => withSandbox((scope) => {
  const removed: string[] = [];
  const g = group(scope, 'normal', { remove(path, actual) { removed.push(path); actual(); } });
  const first = g.beginCase();
  const old = g.registerCase(first, 'r0');
  fs.mkdirSync(join(old, 'nested', 'more'), { recursive: true });
  fs.writeFileSync(join(old, 'nested', 'more', 'value'), 'real');
  g.endCase(first);
  gone(old);
  const second = g.beginCase();
  gone(old);
  const next = g.registerCase(second, 'r1');
  fs.writeFileSync(join(next, 'value'), 'next');
  g.endCase(second);
  gone(next);
  expect(removed).toEqual([old, next]);
  g.close();
  gone(g.root);
  expect(removed).not.toContain(g.root);
  expect(g.snapshot().state).toBe('CLOSED');
}));

it("adversarial: tokens reject invalid names concurrency aliases and stale use before filesystem work", () => withSandbox((scope) => tokenPrimary(scope)));

it("adversarial: a different group token cannot end the active case or perform filesystem work", () => withSandbox((scope) => crossGroup(scope)));

it("adversarial: setup throw before fixture issuance preserves its assigned failure and cleans the case", () => withSandbox((scope) => setupThrow(scope, 0, "before-fixture")));

it("adversarial: setup throw after issuance preserves its assigned failure and cleans the case", () => withSandbox((scope) => setupThrow(scope, 1, "after-issue")));

it("adversarial: setup throw after partial nested setup preserves its assigned failure and cleans the case", () => withSandbox((scope) => setupThrow(scope, 2, "after-partial")));

it("adversarial: exclusive creation refuses EEXIST and preserves the unissued sentinel", () => withSandbox((scope) => exclusiveExists(scope)));

it("adversarial: failed identity capture after mkdir preserves the unowned path", () => withSandbox((scope) => creationFailure(scope, "capture")));

it("adversarial: a throw after mkdir preserves the unowned path", () => withSandbox((scope) => creationFailure(scope, "mkdir-after")));

it("adversarial: ordinary root replacement refuses removal and preserves both identities", () => withSandbox((scope) => ordinaryReplacement(scope, "root")));

it("adversarial: ordinary child replacement refuses removal and preserves both identities", () => withSandbox((scope) => ordinaryReplacement(scope, "child")));

it("adversarial: ordinary ancestor replacement refuses removal and preserves both identities", () => withSandbox((scope) => ordinaryReplacement(scope, "ancestor")));

it("adversarial: a root link refuses removal and preserves its separate target", () => withSandbox((scope) => linkReplacement(scope, "root")));

it("adversarial: a child link refuses removal and preserves its separate target", () => withSandbox((scope) => linkReplacement(scope, "child")));

it("adversarial: an ancestor link refuses removal and preserves its separate target", () => withSandbox((scope) => linkReplacement(scope, "ancestor")));

it("adversarial: a dangling child link is not owned absence", () => withSandbox((scope) => linkReplacement(scope, "dangling")));

it("adversarial: an inner directory link is unlinked and its separate target survives", () => withSandbox((scope) => {
  positive(scope);
  const g = group(scope, 'inner');
  const token = g.beginCase();
  const child = g.registerCase(token, 'r0');
  const target = join(scope.root, 'separate-target');
  fs.mkdirSync(target);
  fs.writeFileSync(join(target, 'sentinel'), 'survives');
  link(target, join(child, 'inside-link'));
  g.endCase(token);
  gone(child);
  expect(fs.readFileSync(join(target, 'sentinel'), 'utf8')).toBe('survives');
  g.close();
}));

it("adversarial: removal throw before work stays pending and is never retried", () => withSandbox((scope) => removalFailure(scope, "before")));

it("adversarial: removal throw after partial work stays pending and is never retried", () => withSandbox((scope) => removalFailure(scope, "partial")));

it("adversarial: removal throw after all work stays failed and is never retried", () => withSandbox((scope) => removalFailure(scope, "after-all")));

it("adversarial: returned child presence stays pending and is never retried", () => withSandbox((scope) => removalFailure(scope, "returns-present")));

it("adversarial: real child absence is accepted only under its intact root and ancestors", () => withSandbox((scope) => realAbsence(scope)));

it("adversarial: EACCES is refused without removing or losing the stat sentinel", () => withSandbox((scope) => statFailure(scope, "EACCES")));

it("adversarial: ENOTDIR is refused without removing or losing the stat sentinel", () => withSandbox((scope) => statFailure(scope, "ENOTDIR")));

it("adversarial: a missing root is not owned child absence", () => withSandbox((scope) => missingRoot(scope)));

it("adversarial: unknown leftovers block nonrecursive close and remain terminal", () => withSandbox((scope) => {
  positive(scope);
  let count = 0;
  const g = group(scope, 'leftover', { remove(_path, actual) { count++; actual(); } });
  const token = g.beginCase();
  g.endCase(token);
  fs.writeFileSync(join(g.root, 'unknown'), 'unissued leftover');
  expect(() => g.close()).toThrow(/fixture_root_not_empty/);
  expect(g.snapshot().state).toBe('FAILED');
  expect(() => g.close()).toThrow(/fixture_group_failed/);
  expect(() => g.beginCase()).toThrow(/fixture_group_failed/);
  expect(count).toBe(0);
  expect(fs.readFileSync(join(g.root, 'unknown'), 'utf8')).toBe('unissued leftover');
}));

describe('actual Vitest per-case lifecycle with an intentional dynamic-skip probe', () => {
  let scope: Sandbox; let fixtures: ReturnType<typeof createOwnedFixtureGroup>;
  const tokens = new WeakMap<object, OwnedFixtureCaseToken>(); let active: OwnedFixtureCaseToken | undefined; let skipped = '';
  beforeAll(() => { scope = sandbox(); fixtures = group(scope, 'hook-flow'); });
  beforeEach((context) => { const token = fixtures.beginCase(); tokens.set(context.task, token); active = token; });
  afterEach((context) => {
    const token = tokens.get(context.task); if (!token) return;
    fixtures.endCase(token); tokens.delete(context.task); if (active === token) active = undefined;
  });
  afterAll(() => { fixtures.close(); scope.dispose(); });
  it('adversarial: intentional dynamic skip after issued partial setup is witnessed by the following case', ({ skip }) => {
    if (!active) throw new Error('missing actual hook token');
    skipped = fixtures.registerCase(active, 'r0'); fs.mkdirSync(join(skipped, 'partial')); fs.writeFileSync(join(skipped, 'partial', 'value'), 'partial');
    skip('Intentional dynamic-skip lifecycle probe; only the following case establishes cleanup');
  });
  it('adversarial: the case after a dynamic skip observes its issued fixture absent', () => {
    expect(skipped).not.toBe(''); gone(skipped); expect(fixtures.snapshot().active).toBe('ACTIVE');
  });
});
