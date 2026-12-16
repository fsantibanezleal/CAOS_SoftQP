// TEST ONLY. Exclusive cooperative fixture ownership, never a production deletion API.
import * as fs from 'node:fs';
import type { BigIntStats } from 'node:fs';
import { basename, dirname, isAbsolute, join, relative, resolve } from 'node:path';

const caseBrand: unique symbol = Symbol('owned-fixture-case');
export type OwnedFixtureCaseToken = Readonly<{ [caseBrand]: true }>;
type GroupState = 'OPEN' | 'FAILED' | 'CLOSED';
type CaseState = 'ACTIVE' | 'CLEANING' | 'CLOSED' | 'FAILED';
type SlotState = 'RESERVED' | 'OWNED' | 'CLEANING' | 'CLOSED' | 'FAILED';
type Stamp = Readonly<{ path: string; physical: string; dev: bigint; ino: bigint }>;
type Slot = { basename: string; path: string; state: SlotState; stamp: Stamp | null };
type CaseRecord = { state: CaseState; slots: Slot[] };

/** Per-group fault ports for these tests only; each default operation has a fixed owned path. */
export interface OwnedFixtureFaults {
  lstat?: (path: string, actual: () => BigIntStats) => BigIntStats;
  mkdir?: (path: string, actual: () => void) => void;
  remove?: (path: string, actual: () => void) => void;
}
export interface OwnedFixtureSnapshot {
  readonly state: GroupState;
  readonly active: CaseState | null;
  readonly slots: readonly Readonly<{ basename: string; state: SlotState; owned: boolean }>[];
}
export interface OwnedFixtureGroup {
  readonly root: string;
  beginCase(): OwnedFixtureCaseToken;
  registerCase(token: OwnedFixtureCaseToken, name: string): string;
  endCase(token: OwnedFixtureCaseToken): void;
  close(): void;
  snapshot(): OwnedFixtureSnapshot;
}

function refusal(code: string): never { throw new Error(code); }
function isMissing(error: unknown): boolean { return (error as NodeJS.ErrnoException | null)?.code === 'ENOENT'; }

export function createOwnedFixtureGroup(parent: string, prefix = 'copy-boundary-', faults: OwnedFixtureFaults = {}): OwnedFixtureGroup {
  if (typeof parent !== 'string' || !isAbsolute(parent) || typeof prefix !== 'string' || !/^[a-z][a-z0-9-]{0,63}-$/.test(prefix)) refusal('fixture_parent_or_prefix');
  const selectedParent = resolve(parent);
  const lstat = (path: string): BigIntStats => {
    const actual = () => fs.lstatSync(path, { bigint: true });
    return faults.lstat ? faults.lstat(path, actual) : actual();
  };
  const capture = (path: string, stat = lstat(path)): Stamp => {
    if (!stat.isDirectory() || stat.isSymbolicLink()) refusal('fixture_nonlink_directory');
    if (typeof stat.dev !== 'bigint' || typeof stat.ino !== 'bigint' || stat.dev < 0n || stat.ino <= 0n) refusal('fixture_native_identity_unavailable');
    const physical = fs.realpathSync.native(path);
    if (relative(path, physical) !== '') refusal('fixture_physical_redirect');
    return Object.freeze({ path, physical, dev: stat.dev, ino: stat.ino });
  };
  const chain: Stamp[] = [];
  for (let path = selectedParent; ; path = dirname(path)) {
    chain.unshift(capture(path));
    if (dirname(path) === path) break;
  }
  const sameDirectory = (expected: Stamp, stat?: BigIntStats) => {
    const now = capture(expected.path, stat);
    if (now.dev !== expected.dev || now.ino !== expected.ino || relative(expected.physical, now.physical) !== '') refusal('fixture_directory_identity_changed');
  };
  const verifyAncestors = () => { for (const stamp of chain) sameDirectory(stamp); };
  verifyAncestors();
  const root = fs.mkdtempSync(join(selectedParent, prefix));
  if (dirname(root) !== selectedParent || !basename(root).startsWith(prefix)) refusal('fixture_unissued_root');
  const rootStamp = capture(root);
  verifyAncestors();
  const verifyBoundary = () => { verifyAncestors(); sameDirectory(rootStamp); };
  const maybeChild = (path: string): BigIntStats | null => {
    try { return lstat(path); }
    catch (error) { if (isMissing(error)) return null; throw error; }
  };
  let state: GroupState = 'OPEN';
  let active: CaseRecord | null = null;
  const cases = new WeakMap<OwnedFixtureCaseToken, CaseRecord>();
  const names = new Set<string>();
  const allSlots: Slot[] = [];
  const open = () => {
    if (state === 'FAILED') refusal('fixture_group_failed');
    if (state === 'CLOSED') refusal('fixture_group_closed');
  };
  const issued = (token: OwnedFixtureCaseToken): CaseRecord => {
    open();
    const record = cases.get(token);
    if (!record || record !== active || record.state !== 'ACTIVE') refusal('fixture_token');
    return record;
  };
  const failed = (record: CaseRecord | null, slot: Slot | null, error: unknown): never => {
    state = 'FAILED';
    if (record) record.state = 'FAILED';
    if (slot && slot.state !== 'CLOSED') slot.state = 'FAILED';
    throw error;
  };
  const group: OwnedFixtureGroup = {
    root,
    beginCase() {
      open();
      if (active !== null) refusal('fixture_case_busy');
      // No filesystem action or token issuance occurs before both state guards.
      const token: OwnedFixtureCaseToken = Object.freeze({ [caseBrand]: true as const });
      const record: CaseRecord = { state: 'ACTIVE', slots: [] };
      cases.set(token, record); active = record;
      return token;
    },
    registerCase(token, name) {
      const record = issued(token);
      if (typeof name !== 'string' || !/^r(?:0|[1-9][0-9]{0,8})$/.test(name)) refusal('fixture_basename');
      if (names.has(name)) refusal('fixture_duplicate_slot');
      const path = join(root, name);
      if (dirname(path) !== root || basename(path) !== name) refusal('fixture_direct_child');
      let slot: Slot | null = null;
      try {
        verifyBoundary();
        slot = { basename: name, path, state: 'RESERVED', stamp: null };
        names.add(name); record.slots.push(slot); allSlots.push(slot);
        const actual = () => { fs.mkdirSync(path); }; // Exclusive, nonrecursive; EEXIST grants no ownership.
        if (faults.mkdir) faults.mkdir(path, actual); else actual();
        const stamp = capture(path);
        if (relative(rootStamp.physical, dirname(stamp.physical)) !== '') refusal('fixture_child_physical_parent');
        verifyBoundary();
        slot.stamp = stamp; slot.state = 'OWNED';
        return path;
      } catch (error) { return failed(record, slot, error); }
    },
    endCase(token) {
      const record = issued(token);
      record.state = 'CLEANING';
      let current: Slot | null = null;
      try {
        verifyBoundary();
        for (const slot of record.slots) {
          current = slot;
          if (slot.state !== 'OWNED' || slot.stamp === null) refusal('fixture_pending_ownership');
          verifyBoundary();
          const stat = maybeChild(slot.path);
          if (stat !== null) {
            if (dirname(slot.path) !== root || basename(slot.path) !== slot.basename) refusal('fixture_direct_child');
            sameDirectory(slot.stamp, stat);
            if (relative(rootStamp.physical, dirname(fs.realpathSync.native(slot.path))) !== '') refusal('fixture_child_physical_parent');
            slot.state = 'CLEANING';
            const actual = () => { fs.rmSync(slot.path, { recursive: true, force: false, maxRetries: 0 }); };
            if (faults.remove) faults.remove(slot.path, actual); else actual();
            verifyBoundary();
            if (maybeChild(slot.path) !== null) refusal('fixture_child_still_present');
          }
          // Even narrow ENOENT cannot close a slot under a missing or redirected boundary.
          verifyBoundary();
          slot.state = 'CLOSED'; current = null;
        }
        record.state = 'CLOSED'; active = null;
      } catch (error) { failed(record, current, error); }
    },
    close() {
      open();
      if (active !== null) refusal('fixture_case_busy');
      if (allSlots.some((slot) => slot.state !== 'CLOSED')) refusal('fixture_pending_ownership');
      try {
        verifyBoundary();
        if (fs.readdirSync(root).length !== 0) refusal('fixture_root_not_empty');
        fs.rmdirSync(root); // Empty and nonrecursive only; no afterAll recursive rescue.
        verifyAncestors();
        if (maybeChild(root) !== null) refusal('fixture_root_still_present');
        state = 'CLOSED';
      } catch (error) { failed(null, null, error); }
    },
    snapshot() {
      return Object.freeze({ state, active: active?.state ?? null, slots: Object.freeze(allSlots.map((slot) => Object.freeze({ basename: slot.basename, state: slot.state, owned: slot.stamp !== null }))) });
    },
  };
  return Object.freeze(group);
}
