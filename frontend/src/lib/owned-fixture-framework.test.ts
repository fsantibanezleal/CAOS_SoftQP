// TEST ONLY. Expected failed child cases stay separate from passed default counts.
import * as fs from 'node:fs';
import { createHash } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { basename, dirname, join, relative, resolve } from 'node:path';
import { performance } from 'node:perf_hooks';
import { expect, it } from 'vitest';
import { createOwnedFixtureGroup } from './owned-fixture-group';
import { CASES, CHILD_TIMEOUT_MS, COMPLETION_CAP, EXPECTED_HELPER_SHA, PARENT_TIMEOUT_MS, RECEIPT_CAP, REPORT_CAP, STREAM_CAP, WITNESS_CAP, type Event, type Mode, type Origin, type Witness } from './owned-fixture-framework.contract';

const sha = (bytes: Buffer) => createHash('sha256').update(bytes).digest('hex');
function absent(path: string): boolean {
  try { fs.lstatSync(path); return false; }
  catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') return true; throw error; }
}
function object(value: unknown): Record<string, unknown> {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) throw new Error('TCF_expected_object');
  return value as Record<string, unknown>;
}
function array(value: unknown): unknown[] { if (!Array.isArray(value)) throw new Error('TCF_expected_array'); return value; }
function bounded(path: string, cap: number): Buffer {
  const before = fs.lstatSync(path, { bigint: true });
  if (!before.isFile() || before.isSymbolicLink() || before.size < 0n || before.size > BigInt(cap)) throw new Error('TCF_regular_file_cap');
  const fd = fs.openSync(path, 'r');
  try {
    const opened = fs.fstatSync(fd, { bigint: true });
    if (opened.dev !== before.dev || opened.ino !== before.ino || opened.size !== before.size) throw new Error('TCF_capture_identity');
    const bytes = Buffer.alloc(Number(opened.size)); let offset = 0;
    while (offset < bytes.length) { const count = fs.readSync(fd, bytes, offset, bytes.length - offset, null); if (count <= 0) throw new Error('TCF_short_capture'); offset += count; }
    if (fs.readSync(fd, Buffer.alloc(1), 0, 1, null) !== 0) throw new Error('TCF_capture_grew');
    const after = fs.fstatSync(fd, { bigint: true });
    if (after.dev !== opened.dev || after.ino !== opened.ino || after.size !== opened.size) throw new Error('TCF_capture_changed');
    return bytes;
  } finally { fs.closeSync(fd); }
}
function encoded(bytes: Buffer) { return { bytes: bytes.length, sha256: sha(bytes), base64: bytes.toString('base64') }; }
function sources() {
  const names = ['owned-fixture-group.ts', 'owned-fixture-framework.fixture.ts', 'owned-fixture-framework.contract.ts', 'owned-fixture-framework.reporter.mjs'];
  return Object.fromEntries(names.map((name) => [name, fs.readFileSync(new URL('./' + name, import.meta.url))])) as Record<string, Buffer>;
}
function toolchain() {
  const require = createRequire(import.meta.url); const packagePath = require.resolve('vitest/package.json');
  const packageBytes = bounded(packagePath, 16_384); const pkg = object(JSON.parse(packageBytes.toString('utf8')));
  expect(pkg.name).toBe('vitest'); expect(pkg.version).toBe('5.0.3'); expect(object(pkg.bin).vitest).toBe('./vitest.mjs');
  expect(object(object(object(pkg.exports)['.']).import).default).toBe('./dist/index.js');
  const root = dirname(packagePath); const cli = resolve(root, 'vitest.mjs'); const api = resolve(root, 'dist/index.js');
  return { cli, api, bindings: [packagePath, cli, api].map((path) => ({ path, sha256: sha(bounded(path, 16_384)) })) };
}
function sameTools(bindings: readonly { path: string; sha256: string }[]) {
  for (const binding of bindings) expect(sha(bounded(binding.path, 16_384))).toBe(binding.sha256);
}
function validateReport(bytes: Buffer, mode: Mode, testFile: string) {
  const report = object(JSON.parse(bytes.toString('utf8')));
  const failed = mode === 'adverse';
  for (const [key, value] of Object.entries({ numTotalTests: 6, numPassedTests: failed ? 3 : 6, numFailedTests: failed ? 3 : 0,
    numPendingTests: 0, numTodoTests: 0, numTotalTestSuites: 1, numPassedTestSuites: failed ? 0 : 1, numFailedTestSuites: failed ? 1 : 0, numPendingTestSuites: 0 })) {
    expect(report[key], key).toBe(value);
  }
  expect(report.success).toBe(!failed);
  const results = array(report.testResults); expect(results.length).toBe(1); const file = object(results[0]);
  expect(typeof file.name).toBe('string'); expect(resolve(file.name as string)).toBe(resolve(testFile));
  expect(file.status).toBe(failed ? 'failed' : 'passed'); expect(file.message).toBe('');
  const assertions = array(file.assertionResults); expect(assertions.length).toBe(6);
  expect(assertions.map((value) => object(value).title)).toEqual(CASES.map((entry) => entry.title));
  for (let index = 0; index < CASES.length; index++) {
    const entry = CASES[index]; const assertion = object(assertions[index]); const expectedFailure = failed && entry.marker !== null;
    expect(assertion.status, entry.title).toBe(expectedFailure ? 'failed' : 'passed');
    const ancestors = array(assertion.ancestorTitles); expect(ancestors.every((title) => typeof title === 'string')).toBe(true);
    expect(assertion.fullName).toBe([...ancestors, entry.title].join(' '));
    const messages = array(assertion.failureMessages); expect(messages.length).toBe(expectedFailure ? 1 : 0);
    if (expectedFailure) {
      expect(typeof messages[0]).toBe('string');
      expect((messages[0] as string).split(/\r?\n/, 1)[0]).toBe('Error: ' + entry.marker);
    }
  }
}
function validateWitness(bytes: Buffer, mode: Mode, run: string, helperSha256: string, fixtureSha256: string) {
  const text = bytes.toString('utf8'); expect(text.endsWith('\n')).toBe(true);
  const lines = text.slice(0, -1).split('\n'); expect(lines.length).toBe(25);
  const actual = lines.map((line) => object(JSON.parse(line)));
  const first = actual[0]; expect(typeof first.path).toBe('string'); const root = first.path as string;
  expect(dirname(root)).toBe(join(run, 'fixtures')); expect(basename(root).startsWith('framework-child-')).toBe(true);
  expect(relative(run, root).startsWith('..')).toBe(false);
  const expected: Witness[] = []; const paths = new Map<string, string>(); let next = 0;
  type Detail = Partial<Omit<Witness, 'schema' | 'seq' | 'event' | 'origin' | 'helperSha256' | 'fixtureSha256'>>;
  function event(event: Event, origin: Origin, detail: Detail = {}) {
    expected.push({ schema: 'template-fixture-framework-witness/1', seq: expected.length + 1, event, origin,
      title: null, phase: null, marker: null, path: null, tokenIssued: false, tokenConsumed: false, endCalls: 0,
      active: null, absent: null, priorTitle: null, priorAbsent: null, priorTokenConsumed: null, helperSha256, fixtureSha256, ...detail });
  }
  event('beforeAll', 'beforeAll', { path: root, absent: false });
  for (const entry of CASES) {
    event('begin', 'beforeEach', { title: entry.title, phase: entry.phase, tokenIssued: true, active: 'ACTIVE' });
    if (entry.phase !== 'body-before-fixture') {
      const path = join(root, 'r' + next++); paths.set(entry.title, path);
      event('issue', entry.phase === 'beforeEach-partial' ? 'beforeEach' : 'test-body', { title: entry.title, phase: entry.phase, path, tokenIssued: true, active: 'ACTIVE', absent: false });
    }
    const path = paths.get(entry.title) ?? null;
    if (entry.phase === 'companion') event('companion', 'test-body', { title: entry.title, phase: entry.phase, path, tokenIssued: true, active: 'ACTIVE', priorTitle: entry.prior, priorAbsent: true, priorTokenConsumed: true });
    else if (mode === 'adverse') event('throw', entry.phase === 'beforeEach-partial' ? 'beforeEach' : 'test-body', { title: entry.title, phase: entry.phase, marker: entry.marker, path, tokenIssued: true, active: 'ACTIVE' });
    else event('body-return', 'test-body', { title: entry.title, phase: entry.phase, path, tokenIssued: true, active: 'ACTIVE' });
    event('afterEach', 'afterEach', { title: entry.title, phase: entry.phase, path, tokenIssued: true, tokenConsumed: true, endCalls: 1, absent: true });
  }
  event('afterAll', 'afterAll', { path: root, absent: true });
  expect(actual).toEqual(expected); expect(absent(root)).toBe(true);
  for (const path of paths.values()) expect(absent(path)).toBe(true);
}
function childEnvironment(run: string, mode: Mode, helperSha256: string, fixtureSha256: string): NodeJS.ProcessEnv {
  const environment = { ...process.env };
  for (const key of Object.keys(environment)) if (key === 'VITEST' || key.startsWith('VITEST_') || ['NODE_OPTIONS', 'NODE_PATH', 'NODE_V8_COVERAGE', 'NODE_TEST_CONTEXT', 'NODE_REDIRECT_WARNINGS', 'NODE_COMPILE_CACHE', 'FORCE_COLOR', 'PWDEBUG', 'DEBUG'].includes(key)) delete environment[key];
  return { ...environment, NO_COLOR: '1', NODE_DISABLE_COMPILE_CACHE: '1', TCF_MODE: mode, TCF_RUN_ROOT: run, TCF_WITNESS_PATH: join(run, 'witness.jsonl'), TCF_COMPLETION_PATH: join(run, 'completion.json'),
    TCF_HELPER_SHA: helperSha256, TCF_FIXTURE_SHA: fixtureSha256, CAOS_TEMP_ROOT: join(run, 'tmp'), TMPDIR: join(run, 'tmp'), TMP: join(run, 'tmp'), TEMP: join(run, 'tmp') };
}
function runChild(outer: string, mode: Mode, source: Record<string, Buffer>, tools: ReturnType<typeof toolchain>) {
  const run = join(outer, mode); fs.mkdirSync(run); for (const name of ['src', 'fixtures', 'tmp']) fs.mkdirSync(join(run, name));
  const files: Record<string, Buffer> = { 'src/owned-fixture-group.ts': source['owned-fixture-group.ts'],
    'src/owned-fixture-framework.contract.ts': source['owned-fixture-framework.contract.ts'], 'src/throw.test.ts': source['owned-fixture-framework.fixture.ts'],
    'completion-reporter.mjs': source['owned-fixture-framework.reporter.mjs'] };
  const config = { root: run, cacheDir: join(run, 'cache'), resolve: { alias: [{ find: 'vitest', replacement: tools.api }] }, test: { environment: 'node', include: ['src/throw.test.ts'] } };
  files['vitest.config.mjs'] = Buffer.from('export default ' + JSON.stringify(config) + ';\n');
  for (const [name, bytes] of Object.entries(files)) fs.writeFileSync(join(run, name), bytes, { flag: 'wx' });
  const reportPath = join(run, 'results.json'); const testFile = join(run, 'src/throw.test.ts');
  const args = [tools.cli, 'run', 'src/throw.test.ts', '--root', run, '--config', join(run, 'vitest.config.mjs'), '--reporter=json', '--reporter', join(run, 'completion-reporter.mjs'), '--outputFile', reportPath];
  const started = performance.now();
  const result = spawnSync(process.execPath, args, { cwd: run, env: childEnvironment(run, mode, sha(source['owned-fixture-group.ts']), sha(source['owned-fixture-framework.fixture.ts'])),
    timeout: CHILD_TIMEOUT_MS, maxBuffer: STREAM_CAP, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
  const elapsedMs = performance.now() - started;
  const stdout = Buffer.isBuffer(result.stdout) ? result.stdout : Buffer.alloc(0); const stderr = Buffer.isBuffer(result.stderr) ? result.stderr : Buffer.alloc(0);
  fs.writeFileSync(join(run, 'stdout.bin'), stdout, { flag: 'wx' }); fs.writeFileSync(join(run, 'stderr.bin'), stderr, { flag: 'wx' });
  const native = { status: result.status, signal: result.signal, pid: result.pid, stdoutCaptured: Buffer.isBuffer(result.stdout), stderrCaptured: Buffer.isBuffer(result.stderr),
    errorType: result.error?.name ?? null, errorCode: (result.error as NodeJS.ErrnoException | undefined)?.code ?? null, elapsedMs, spawnSyncReturned: true };
  fs.writeFileSync(join(run, 'native.json'), JSON.stringify(native) + '\n', { flag: 'wx' });
  expect(result.error).toBeUndefined(); expect(result.signal).toBeNull(); expect(result.status).toBe(mode === 'healthy' ? 0 : 1);
  expect(Number.isInteger(result.pid) && result.pid > 0).toBe(true); expect(native.stdoutCaptured && native.stderrCaptured).toBe(true);
  expect(elapsedMs).toBeLessThanOrEqual(CHILD_TIMEOUT_MS); expect(stdout.length).toBeLessThanOrEqual(STREAM_CAP); expect(stderr.length).toBe(0);
  const report = bounded(reportPath, REPORT_CAP); const witness = bounded(join(run, 'witness.jsonl'), WITNESS_CAP); const completion = bounded(join(run, 'completion.json'), COMPLETION_CAP);
  validateReport(report, mode, testFile); validateWitness(witness, mode, run, sha(source['owned-fixture-group.ts']), sha(source['owned-fixture-framework.fixture.ts']));
  expect(object(JSON.parse(completion.toString('utf8')))).toEqual({ schema: 'template-fixture-framework-completion/1', event: 'onTestRunEnd', initialized: 1, completed: 1, moduleCount: 1, unhandledCount: 0, reason: mode === 'healthy' ? 'passed' : 'failed' });
  for (const [name, bytes] of Object.entries(files)) expect(fs.readFileSync(join(run, name))).toEqual(bytes);
  sameTools(tools.bindings);
  return { mode, command: [process.execPath, ...args], native, source: Object.fromEntries(Object.entries(files).map(([name, bytes]) => [name, { bytes: bytes.length, sha256: sha(bytes) }])),
    stdout: encoded(stdout), stderr: encoded(stderr), report: encoded(report), witness: encoded(witness), completion: encoded(completion) };
}

it('adversarial: genuine Vitest body and beforeEach throws clean once before passing companions', async () => {
  const parent = resolve(process.env.CAOS_TEMP_ROOT?.trim() || tmpdir()); const outerGroup = createOwnedFixtureGroup(parent, 'framework-control-');
  const token = outerGroup.beginCase(); const outer = outerGroup.registerCase(token, 'r0');
  try {
    const source = sources(); expect(sha(source['owned-fixture-group.ts'])).toBe(EXPECTED_HELPER_SHA); const tools = toolchain();
    const healthy = runChild(outer, 'healthy', source, tools); // A failed baseline stops before the adverse launch.
    const adverse = runChild(outer, 'adverse', source, tools);
    const receipt = Buffer.from('TCF_FRAMEWORK_RECEIPT ' + JSON.stringify({ schema: 'template-fixture-framework-receipt/1', healthy, adverse, originalDefaultAcceptance: 'HELD', descendantCertificate: false }) + '\n');
    expect(receipt.length).toBeLessThanOrEqual(RECEIPT_CAP);
    await new Promise<void>((accept, reject) => { process.stdout.write(receipt, (error) => error ? reject(error) : accept()); });
    outerGroup.endCase(token); outerGroup.close();
  } catch (error) {
    process.stderr.write('TCF_FRAMEWORK_RETAINED ' + JSON.stringify({ outer, noRetry: true }) + '\n');
    throw error; // Unexpected failure retains its actual owned scope; no recursive rescue.
  }
}, PARENT_TIMEOUT_MS);
