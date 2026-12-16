// The files the site serves from data/derived (T3): the index, the readiness document, every manifest it lists, every artifact each
// manifest names (one `artifact`, or a list of `artifacts` for variants baked apart), and the further files the
// index declares in `files` (a product's contract declarations, say). Shared by copy-data.mjs and its test, so the
// rule the build applies is the rule the test checks.
import { lstatSync, readFileSync, realpathSync, statSync } from 'node:fs';
import { isAbsolute, join, relative, resolve } from 'node:path';

export const INDEX_REL = 'manifests/index.json';
/** The readiness document (catalog: Missing-data states): always declared, so a build without it stops. */
export const READINESS_REL = 'readiness.json';

/** Canonical portable file declarations, independent of the build host's path parser. */
export function requirePortableFile(rel) {
  if (typeof rel !== 'string' || !rel || /[\x00-\x1f\x7f<>:"\\|?*]/.test(rel)) {
    throw new Error(`invalid portable file path: ${JSON.stringify(rel)}`);
  }
  const parts = rel.split('/');
  if (parts.some((part) => !part || part === '.' || part === '..' || /[. ]$/.test(part) ||
    /^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)/i.test(part))) {
    throw new Error(`invalid portable file path: ${JSON.stringify(rel)}`);
  }
  return parts;
}

/** Component-aware physical containment (including a different Windows volume). */
export function within(root, target) {
  const rel = relative(root, target);
  return rel === '' || (!isAbsolute(rel) && rel !== '..' && !rel.startsWith('../') && !rel.startsWith('..\\'));
}

/** Only ENOENT means absence. Dangling links, permissions and wrong file kinds are errors. */
export function sourceFile(physicalRoot, rel) {
  const parts = requirePortableFile(rel);
  let at = physicalRoot;
  for (let i = 0; i < parts.length; i += 1) {
    at = join(at, parts[i]);
    try { lstatSync(at); }
    catch (error) { if (error.code === 'ENOENT') return null; throw error; }
    const actual = realpathSync(at); // a dangling link must not become a tolerated absence
    if (!within(physicalRoot, actual)) throw new Error(`${rel}: source resolves outside the selected data root`);
    const stat = statSync(at);
    if (i < parts.length - 1 ? !stat.isDirectory() : !stat.isFile()) {
      throw new Error(`${rel}: declared source must be a regular file with directory parents`);
    }
  }
  return at;
}

/** Conservative, locale-independent Unicode portability policy, not a filesystem-specific case table. */
export function requireDistinctPaths(paths) {
  const prefixes = new Map();
  for (const rel of paths) {
    const parts = requirePortableFile(rel);
    for (let i = 1; i <= parts.length; i += 1) {
      const name = parts.slice(0, i).join('/');
      const key = parts.slice(0, i).map((part) => part.normalize('NFC').toUpperCase().normalize('NFC')).join('/');
      const file = i === parts.length;
      const before = prefixes.get(key);
      if (before && (before.name !== name || before.file !== file)) {
        throw new Error(`${rel}: path aliases or file/directory collision with ${before.name}`);
      }
      prefixes.set(key, { name, file });
    }
  }
}

/** Refuse redirects and overlapping providers before clearing the previous public overlay. */
export function requireCopyDestination(repo, out, derived) {
  const physicalRepo = realpathSync(repo);
  const expected = resolve(physicalRepo, 'frontend', 'public', 'data');
  if (resolve(out) !== resolve(repo, 'frontend', 'public', 'data')) throw new Error('unexpected copy destination');
  let at = physicalRepo;
  for (const part of ['frontend', 'public', 'data']) {
    at = join(at, part);
    let stat;
    try { stat = lstatSync(at); }
    catch (error) { if (error.code === 'ENOENT') break; throw error; }
    if (stat.isSymbolicLink() || !stat.isDirectory() || relative(at, realpathSync(at)) !== '') {
      throw new Error('public/data destination or parent is redirected or is not a directory');
    }
  }
  const source = realpathSync(derived);
  if (within(source, expected) || within(expected, source)) throw new Error('source data and public/data overlap');
}

/** The artifact paths a manifest names, in order. */
export function artifactPaths(manifest) {
  if (Array.isArray(manifest.artifacts)) return manifest.artifacts.map((a) => a.path);
  if (manifest.artifact && typeof manifest.artifact.path === 'string') return [manifest.artifact.path];
  return [];
}

/** The paths the readiness document declares absent: the `missing` of every row whose state is `partial` (catalog:
 * Missing-data states). Empty when the document is absent, unreadable or not the readiness shape: nothing is tolerated
 * then, and the build stops on any absent file as before. */
export function declaredAbsent(derived) {
  try {
    const at = sourceFile(realpathSync(derived), READINESS_REL);
    if (at === null) return [];
    const doc = JSON.parse(readFileSync(at, 'utf8'));
    const rows = Array.isArray(doc?.contracts) ? doc.contracts : [];
    return rows.filter((r) => r && r.state === 'partial' && Array.isArray(r.missing)).flatMap((r) => r.missing.filter((m) => typeof m === 'string'));
  } catch {
    return [];
  }
}

/** The manifest path a case entry names: `manifest_path`, or `path` (a product's case-index contract may name it either way). */
export function manifestOf(entry) {
  const named = entry?.manifest_path ?? entry?.path;
  return typeof named === 'string' && named ? named : null;
}

/** A refused case: the index lists it with `status` `refused`, or with a null manifest path (`manifest_path` or `path` present
 * and null), and it has no manifest to copy; it declares nothing and is not missing. */
export function isRefused(entry) {
  return entry?.status === 'refused' || entry?.manifest_path === null || (entry?.manifest_path === undefined && entry?.path === null);
}

/** Every declared file under `derived`, the ones missing (`missing`), the part of those the readiness declares absent
 * (`tolerated`: a partial bake builds without them), and the manifests that name no artifact. */
export function declaredFiles(derived) {
  const physicalRoot = realpathSync(derived);
  if (!statSync(physicalRoot).isDirectory()) throw new Error('selected data root is not a directory');
  const indexAt = sourceFile(physicalRoot, INDEX_REL);
  if (indexAt === null) throw new Error(`${INDEX_REL} is missing`);
  const index = JSON.parse(readFileSync(indexAt, 'utf8'));
  const declared = [];
  const checked = new Map();
  const problems = [];
  const add = (rel) => {
    if (checked.has(rel)) return true;
    try {
      const at = sourceFile(physicalRoot, rel);
      declared.push(rel); checked.set(rel, at); return true;
    } catch (error) { problems.push(error.message); return false; }
  };
  add(INDEX_REL); add(READINESS_REL);
  if (index.files !== undefined && !Array.isArray(index.files)) problems.push('index.files must be an array');
  for (const rel of Array.isArray(index.files) ? index.files : []) add(rel);
  if (!Array.isArray(index.cases)) problems.push('index.cases must be an array');
  for (const entry of Array.isArray(index.cases) ? index.cases : []) {
    if (isRefused(entry)) continue; // no manifest to copy: declares nothing
    const manifest = manifestOf(entry);
    if (manifest === null) {
      problems.push(`${entry?.case_id ?? '(case without an id)'}: names neither manifest_path nor path`);
      continue;
    }
    if (!add(manifest)) continue;
    const at = checked.get(manifest);
    if (at === null) continue; // reported among the missing files
    const paths = artifactPaths(JSON.parse(readFileSync(at, 'utf8')));
    if (!paths.length) problems.push(`${manifest}: names no artifact (artifact or artifacts)`);
    for (const rel of paths) add(rel);
  }
  const unique = declared;
  try { requireDistinctPaths(unique); } catch (error) { problems.push(error.message); }
  const absent = unique.filter((rel) => checked.get(rel) === null);
  const allowed = new Set(declaredAbsent(derived));
  return { index, declared: unique, missing: absent, tolerated: absent.filter((rel) => allowed.has(rel)), problems };
}
