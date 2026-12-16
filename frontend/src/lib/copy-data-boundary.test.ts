// Shared copier boundary: invalid declarations must fail before overlay or hook side effects.
// A product takes this file verbatim: these base-script tests must be adopted with the shared copier.
import { spawnSync } from 'node:child_process';
import { copyFileSync, existsSync, lstatSync, mkdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createOwnedFixtureGroup, type OwnedFixtureCaseToken } from './owned-fixture-group';

vi.setConfig({ testTimeout: 60_000 });
const parent = resolve(process.env.CAOS_TEMP_ROOT?.trim() || tmpdir());
const fixtures = createOwnedFixtureGroup(parent, 'copy-boundary-');
const fixtureTokens = new WeakMap<object, OwnedFixtureCaseToken>();
let activeFixtureToken: OwnedFixtureCaseToken | undefined;
beforeEach((context) => {
  const token = fixtures.beginCase();
  fixtureTokens.set(context.task, token);
  activeFixtureToken = token;
});
afterEach((context) => {
  const token = fixtureTokens.get(context.task);
  if (!token) return; // A failed begin never borrows another task's active token.
  fixtures.endCase(token); // Failure preserves this association and terminal helper evidence.
  fixtureTokens.delete(context.task);
  if (activeFixtureToken === token) activeFixtureToken = undefined;
});
afterAll(() => fixtures.close());
const scripts = dirname(fileURLToPath(new URL('../../scripts/copy-data.mjs', import.meta.url)));
let next = 0;
function fixture() {
  if (!activeFixtureToken) throw new Error('fixture requires its active issued case');
  const repo = fixtures.registerCase(activeFixtureToken, `r${next++}`);
  const derived = join(repo, 'source', 'derived');
  const out = join(repo, 'frontend', 'public', 'data');
  const put = (rel: string, value: unknown) => {
    const target = join(derived, rel);
    mkdirSync(dirname(target), { recursive: true });
    writeFileSync(target, JSON.stringify(value));
  };
  mkdirSync(join(repo, 'frontend', 'scripts'), { recursive: true });
  for (const name of ['copy-data.mjs', 'declared.mjs']) copyFileSync(join(scripts, name), join(repo, 'frontend', 'scripts', name));
  writeFileSync(join(repo, 'frontend', 'scripts', 'copy-data.product.mjs'),
    `import { writeFileSync } from 'node:fs'; import { join } from 'node:path';
export default ({ repo }) => { writeFileSync(join(repo, 'hook-ran'), 'ran'); return { copied: [], absent: [], problems: [] }; };`);
  put('manifests/index.json', { cases: [{ case_id: 'A', path: 'manifests/A.json' }] });
  put('manifests/A.json', { artifact: { path: 'runtime/a.json' } });
  put('runtime/a.json', { value: 42 });
  put('readiness.json', { contracts: [] });
  mkdirSync(out, { recursive: true });
  writeFileSync(join(out, 'previous.txt'), 'previous overlay');
  writeFileSync(join(repo, 'source', 'outside.json'), '{"outside":"source marker"}');
  writeFileSync(join(repo, 'frontend', 'public', 'outside.json'), 'outside destination marker');
  const run = (root = derived) => spawnSync(process.execPath, [join(repo, 'frontend', 'scripts', 'copy-data.mjs')],
    { env: { ...process.env, CAOS_DATA_ROOT: root }, encoding: 'utf8' });
  const refused = () => {
    const r = run();
    expect(r.status, r.stderr).toBe(1);
    expect(readFileSync(join(out, 'previous.txt'), 'utf8')).toBe('previous overlay');
    expect(readFileSync(join(repo, 'source', 'outside.json'), 'utf8')).toBe('{"outside":"source marker"}');
    expect(readFileSync(join(repo, 'frontend', 'public', 'outside.json'), 'utf8')).toBe('outside destination marker');
    expect(existsSync(join(out, 'manifests'))).toBe(false);
    expect(existsSync(join(repo, 'hook-ran'))).toBe(false);
  };
  return { repo, derived, out, put, run, refused };
}
function directoryLink(target: string, at: string, skip: (reason?: string) => never) {
  try { symlinkSync(target, at, process.platform === 'win32' ? 'junction' : 'dir'); }
  catch (error) {
    if (['EPERM', 'EACCES', 'ENOTSUP'].includes((error as NodeJS.ErrnoException).code || '')) skip(`directory links unavailable: ${String(error)}`);
    throw error;
  }
}

describe('pre-copy declaration admission', () => {
  it.each(['files', 'manifest', 'artifact', 'artifacts'])('refuses traversal in %s before clearing or copying', (channel) => {
    const f = fixture();
    if (channel === 'files') f.put('manifests/index.json', { cases: [], files: ['../outside.json'] });
    else if (channel === 'manifest') f.put('manifests/index.json', { cases: [{ path: '../outside.json' }] });
    else if (channel === 'artifact') f.put('manifests/A.json', { artifact: { path: '../outside.json' } });
    else f.put('manifests/A.json', { artifacts: [{ path: 'runtime/a.json' }, { path: '../outside.json' }] });
    f.refused();
  });
  it.each(['', '.', '..', '/absolute.json', 'C:/drive.json', 'C:drive.json', '//host/share/file.json', 'a\\b.json',
    'a/../b.json', './b.json', 'a//b.json', 'a/./b.json', 'a/', 'a\u0000.json', 'a\n.json', 'a\u007f.json',
    'a:stream', 'a?.json', 'a*.json', 'a|b.json', 'a<b.json', 'a>b.json', 'a"b.json', 'a./b.json', 'a /b.json',
    'NUL.txt', 'aux.json', 'COM1/data.json', 'com¹.txt', 'LPT³.json'])('refuses nonportable path %j without writes', (path) => {
    const f = fixture(); f.put('manifests/index.json', { cases: [], files: [path] }); f.refused();
  });
  it.each([['A.json', 'a.json'], ['σ.json', 'ς.json'], ['é.json', 'e\u0301.json'], ['dir/a.json', 'DIR/b.json'],
    ['node.json', 'node.json/child.json'], ['node.json/child.json', 'node.json']])('refuses aliases or file/parent collision %j', (first, second) => {
    const f = fixture();
    f.put('manifests/index.json', { cases: [], files: [first, second] });
    f.put('readiness.json', { contracts: [{ state: 'partial', missing: [first, second] }] });
    f.refused();
  });
  it('validates escaping paths even when readiness calls them absent', () => {
    const f = fixture(); f.put('manifests/index.json', { cases: [], files: ['../absent.json'] });
    f.put('readiness.json', { contracts: [{ state: 'partial', missing: ['../absent.json'] }] }); f.refused();
  });
  it('does not copy a directory declared as a file', () => {
    const f = fixture(); f.put('manifests/index.json', { cases: [], files: ['runtime'] }); f.refused();
  });
  it('keeps manifest aliases, variants, refused cases, exact repeats, Unicode and partial absences', () => {
    const f = fixture();
    f.put('manifests/index.json', { cases: [{ path: 'manifests/A.json' }, { manifest_path: 'manifests/B.json' },
      { status: 'refused', path: null }], files: ['runtime/a.json', 'runtime/a.json', 'métricas/one file.json', 'later.json'] });
    f.put('manifests/B.json', { artifacts: [{ path: 'runtime/a.json' }, { path: 'runtime/b.json' }] });
    f.put('runtime/b.json', { value: 7 }); f.put('métricas/one file.json', { value: 9 });
    f.put('readiness.json', { contracts: [{ state: 'partial', missing: ['later.json'] }] });
    const r = f.run(); expect(r.status, r.stderr).toBe(0);
    expect(existsSync(join(f.out, 'previous.txt'))).toBe(false);
    expect(readFileSync(join(f.out, 'runtime/b.json'), 'utf8')).toBe('{"value":7}');
    expect(readFileSync(join(f.out, 'métricas/one file.json'), 'utf8')).toBe('{"value":9}');
    expect(existsSync(join(f.out, 'later.json'))).toBe(false);
    expect(existsSync(join(f.repo, 'hook-ran'))).toBe(true);
  });
  it('refuses an escaping source descendant before any read/copy', ({ skip }) => {
    const f = fixture(); directoryLink(join(f.repo, 'source'), join(f.derived, 'escape'), skip);
    f.put('manifests/index.json', { cases: [], files: ['escape/outside.json'] }); f.refused();
  });
  for (const which of ['manifests', 'readiness']) it(`checks fixed ${which} path before reading a redirected source`, ({ skip }) => {
    const f = fixture();
    if (which === 'manifests') {
      rmSync(join(f.derived, 'manifests'), { recursive: true });
      directoryLink(join(f.repo, 'source'), join(f.derived, 'manifests'), skip);
      writeFileSync(join(f.repo, 'source', 'index.json'), '{"cases":[]}');
    } else {
      // A directory is not a valid readiness file and cannot be tolerated or copied.
      rmSync(join(f.derived, 'readiness.json')); directoryLink(join(f.repo, 'source'), join(f.derived, 'readiness.json'), skip);
    }
    f.refused();
  });
  it('admits an explicitly selected source-root alias and dereferences in-root source links', ({ skip }) => {
    const f = fixture(); const alias = join(f.repo, 'selected');
    directoryLink(f.derived, alias, skip);
    directoryLink(join(f.derived, 'runtime'), join(f.derived, 'linked'), skip);
    f.put('manifests/index.json', { cases: [], files: ['linked/a.json'] });
    const r = f.run(alias); expect(r.status, r.stderr).toBe(0);
    expect(lstatSync(join(f.out, 'linked/a.json')).isFile()).toBe(true);
    expect(lstatSync(join(f.out, 'linked/a.json')).isSymbolicLink()).toBe(false);
    expect(readFileSync(join(f.out, 'linked/a.json'), 'utf8')).toBe('{"value":42}');
  });
  for (const which of ['public', 'data']) it(`refuses a destination ${which} redirect before recursive cleanup`, ({ skip }) => {
    const f = fixture(); const outside = join(f.repo, 'outside'); mkdirSync(outside);
    writeFileSync(join(outside, 'marker'), 'outside directory');
    const at = which === 'data' ? f.out : dirname(f.out);
    rmSync(at, { recursive: true }); directoryLink(outside, at, skip);
    const r = f.run(); expect(r.status, r.stderr).toBe(1);
    expect(readFileSync(join(outside, 'marker'), 'utf8')).toBe('outside directory');
    expect(existsSync(join(outside, 'manifests'))).toBe(false);
    expect(existsSync(join(f.repo, 'hook-ran'))).toBe(false);
  });
  it.each(['equal', 'source-parent', 'output-parent'])('refuses source/output overlap (%s)', (kind) => {
    const f = fixture(); const source = kind === 'equal' ? f.out : kind === 'source-parent' ? dirname(f.out) : join(f.out, 'nested');
    mkdirSync(join(source, 'manifests'), { recursive: true });
    writeFileSync(join(source, 'manifests/index.json'), '{"cases":[]}');
    writeFileSync(join(source, 'readiness.json'), '{"contracts":[]}');
    const r = f.run(source); expect(r.status, r.stderr).toBe(1);
    expect(readFileSync(join(f.out, 'previous.txt'), 'utf8')).toBe('previous overlay');
    expect(existsSync(join(f.repo, 'hook-ran'))).toBe(false);
  });
});
