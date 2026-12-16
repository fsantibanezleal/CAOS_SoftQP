import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { test } from 'node:test';
import { normalizeContractDocument } from './normalize-contract-document.mjs';
import { prepareCodegenCompatibility } from './codegen-compatibility.mjs';

const document = (schemas) => ({ openapi: '3.1.0', info: { title: 'Bounded normalization', version: '1' }, paths: {}, components: { schemas } });
const normalize = (schemas, loader) => normalizeContractDocument(document(schemas), loader);
const component = (output, ref) => output.components.schemas[ref.slice('#/components/schemas/'.length).replaceAll('~1', '/').replaceAll('~0', '~')];
const inline = () => ({ Container: { $defs: { Entry: { type: 'object', properties: { value: { type: 'integer' } }, required: ['value'] } },
  oneOf: [{ $ref: '#/components/schemas/Container/$defs/Entry' }] }, Selected: { $ref: '#/components/schemas/Container/$defs/Entry' } });

// Explicit RFC 6901 fragment expectations, independent of the implementation's encoder.
const fragmentCases = [
  ['c%d', 'c%25d'], ['a/b~c%d', 'a~1b~0c%25d'], ['has space', 'has%20space'],
  ['hash#field', 'hash%23field'], ['unicode-ñ', 'unicode-%C3%B1'],
  ['literal%20encoded', 'literal%2520encoded'], ['percent%2Fslash', 'percent%252Fslash'],
  ['allowed:@$&=+,;?', 'allowed:@$&=+,;?'],
];
function fragmentTarget(input, ref) {
  const tokens = decodeURIComponent(ref.slice(1)).slice(1).split('/')
    .map((token) => token.replaceAll('~1', '/').replaceAll('~0', '~'));
  return tokens.reduce((value, token) => value[token], input);
}

for (const [name, encoded] of fragmentCases) {
  test('emits a valid output fragment for ' + name, () => {
    const ref = '#/components/schemas/A/properties/' + encoded;
    const input = document({ A: { type: 'object', properties: { [name]: { type: 'string' } } }, Selected: { $ref: ref } });
    const before = JSON.stringify(input);
    const output = normalizeContractDocument(input);
    assert.equal(output.components.schemas.Selected.$ref, ref, name);
    assert.equal(fragmentTarget(output, output.components.schemas.Selected.$ref).type, 'string');
    assert.deepEqual(normalizeContractDocument(output), output);
    assert.equal(JSON.stringify(input), before);
  });
  test('emits a valid root-component fragment for ' + name, () => {
    const ref = '#/components/schemas/' + encoded;
    const input = document({ [name]: { type: 'string' }, Selected: { $ref: ref } });
    const output = normalizeContractDocument(input);
    assert.equal(output.components.schemas.Selected.$ref, ref, name);
    assert.equal(fragmentTarget(output, output.components.schemas.Selected.$ref).type, 'string');
    assert.deepEqual(normalizeContractDocument(output), output);
  });
}

function nestedFragmentInput() {
  return document({ A: { type: 'object', $defs: { 'Outer/~': { type: 'object', properties: {
    branch: { type: 'object', $defs: { 'Inner%': { type: 'object', properties: { 'x/~%#': { type: 'string' } }, required: ['x/~%#'] } } },
  } } } }, SelectedNested: { $ref: '#/components/schemas/A/$defs/Outer~1~0/properties/branch/$defs/Inner%25/properties/x~1~0%25%23' } });
}

test('adversarial: unencodable output tokens refuse in normalization category', () => {
  const token = String.fromCharCode(0xd800);
  assert.throws(() => normalize({ [token]: { type: 'string' }, Selected: { $ref: '#/components/schemas/' + token } }),
    (error) => error.name !== 'URIError' && error.message === 'Contract normalization: unencodable output URI fragment token');
});

test('roundtrips encoded percent tails through hoisted nested definitions', () => {
  const output = normalizeContractDocument(nestedFragmentInput());
  const [name] = Object.entries(output.components.schemas).find(([, schema]) => schema.properties?.['x/~%#']?.type === 'string');
  const expected = '#/components/schemas/' + name + '/properties/x~1~0%25%23';
  assert.equal(output.components.schemas.SelectedNested.$ref, expected);
  assert.equal(fragmentTarget(output, expected).type, 'string');
  assert.deepEqual(normalizeContractDocument(output), output);
});

test('actual producer and TypeScript compile encoded fragment targets with exact string types', async (t) => {
  prepareCodegenCompatibility();
  const { default: openapiTS, astToString } = await import('openapi-typescript');
  const require = createRequire(import.meta.url);
  const root = mkdtempSync(join(process.env.CAOS_TEMP_ROOT || tmpdir(), 'encoded-fragment-compile-'));
  t.after(() => rmSync(root, { recursive: true }));
  const input = nestedFragmentInput();
  input.components.schemas.Fields = { type: 'object', additionalProperties: false,
    properties: Object.fromEntries(fragmentCases.map(([name]) => [name, { type: 'string' }])),
    required: fragmentCases.map(([name]) => name) };
  const checks = [];
  for (const [index, [, encoded]] of fragmentCases.entries()) {
    const name = 'Selected_' + index;
    input.components.schemas[name] = { $ref: '#/components/schemas/Fields/properties/' + encoded };
    checks.push(`const good${index}: components["schemas"]["${name}"] = "valid";`,
      `const exact${index} = (value: components["schemas"]["${name}"]): string => value;`,
      '// @ts-expect-error a generated string target must reject a number',
      `const bad${index}: components["schemas"]["${name}"] = 7;`);
  }
  for (const [index, [componentName, encoded]] of fragmentCases.entries()) {
    const name = 'ComponentSelected_' + index;
    input.components.schemas[componentName] = { type: 'string' };
    input.components.schemas[name] = { $ref: '#/components/schemas/' + encoded };
    checks.push(`const componentGood${index}: components["schemas"]["${name}"] = "valid";`,
      `const componentExact${index} = (value: components["schemas"]["${name}"]): string => value;`,
      '// @ts-expect-error a root-component string target must reject a number',
      `const componentBad${index}: components["schemas"]["${name}"] = 7;`);
  }
  checks.push('const nested: components["schemas"]["SelectedNested"] = "valid";',
    '// @ts-expect-error a nested string target must reject a number',
    'const wrongNested: components["schemas"]["SelectedNested"] = 7;');
  const generated = astToString(await openapiTS(normalizeContractDocument(input)));
  const path = join(root, 'generated.ts');
  writeFileSync(path, generated + '\n' + checks.join('\n') + '\n');
  const result = spawnSync(process.execPath, [require.resolve('typescript/bin/tsc'), '--noEmit', '--strict', '--skipLibCheck',
    '--target', 'ES2022', '--module', 'NodeNext', '--moduleResolution', 'NodeNext', path], { encoding: 'utf8' });
  assert.equal(result.status, 0, result.stdout + result.stderr);
});

test('hoists embedded definitions without changing the caller or canonical source', () => {
  const input = document(inline());
  const before = JSON.stringify(input);
  const output = normalizeContractDocument(input);
  assert.equal(JSON.stringify(input), before);
  assert.equal('$defs' in output.components.schemas.Container, false);
  assert.deepEqual(component(output, output.components.schemas.Selected.$ref).properties.value, { type: 'integer' });
  assert.match(output.components.schemas.Selected.$ref, /__caos_inline_def__[0-9a-f]+$/u);
});

test('unrelated payload definitions remain distinct and forward references resolve', () => {
  const input = { A: { $ref: '#/components/schemas/Z/$defs/payload' },
    B: { $defs: { payload: { type: 'string' } }, $ref: '#/components/schemas/B/$defs/payload' },
    Z: { $defs: { payload: { type: 'integer' } }, $ref: '#/components/schemas/Z/$defs/payload' } };
  const output = normalize(input);
  assert.notEqual(output.components.schemas.B.$ref, output.components.schemas.Z.$ref);
  assert.equal(component(output, output.components.schemas.A.$ref).type, 'integer');
  assert.equal(component(output, output.components.schemas.B.$ref).type, 'string');
});

test('escaped tokens, nested definitions and property tails preserve source targets', () => {
  const input = { A: { $ref: '#/components/schemas/Z/$defs/a~1b~0c/properties/x~1y~0z/$defs/deep/properties/result' },
    Z: { $defs: { 'a/b~c': { type: 'object', properties: { 'x/y~z': {
      $defs: { deep: { type: 'object', properties: { result: { type: 'number' } } } }, type: 'object' } } } }, type: 'object' } };
  const output = normalize(input);
  const ref = output.components.schemas.A.$ref;
  const [root, tail] = ref.split('/properties/');
  assert.equal(tail, 'result');
  assert.equal(component(output, root).properties.result.type, 'number');
  assert.equal(JSON.stringify(output).includes('"$defs":'), false);
});

test('percent-encoded URI fragments and Unicode definition names remain injective', () => {
  const input = { A: { $defs: { 'λ/a': { type: 'string' }, '~λ': { type: 'integer' } },
    oneOf: [{ $ref: '#/components/schemas/A/%24defs/%CE%BB~1a' }, { $ref: '#/components/schemas/A/$defs/~0%CE%BB' }] } };
  const output = normalize(input);
  assert.equal(component(output, output.components.schemas.A.oneOf[0].$ref).type, 'string');
  assert.equal(component(output, output.components.schemas.A.oneOf[1].$ref).type, 'integer');
  assert.notEqual(output.components.schemas.A.oneOf[0].$ref, output.components.schemas.A.oneOf[1].$ref);
});

test('property names, annotations and standard $comment remain literal data', () => {
  const literal = { $ref: 'https://example.invalid/not-a-reference', $defs: { value: 7 }, $id: 'data' };
  const output = normalize({ A: { type: 'object', properties: { $defs: { type: 'string' }, $id: { type: 'integer' } },
    examples: [literal], default: literal, $comment: 'Developer comment, not a reference.' } });
  assert.deepEqual(output.components.schemas.A.default, literal);
  assert.deepEqual(output.components.schemas.A.examples, [literal]);
  assert.equal(output.components.schemas.A.properties.$defs.type, 'string');
  assert.match(output.components.schemas.A.$comment, /Developer comment/u);
});

test('direct external definitions keep names, equivalent sharing and nested ownership', () => {
  const file = { $schema: 'https://json-schema.org/draft/2020-12/schema', $id: 'urn:example:external',
    $defs: { Shared: { $defs: { Nested: { type: 'integer' } }, type: 'object',
      properties: { value: { $ref: '#/$defs/Shared/$defs/Nested' } } } }, $ref: '#/$defs/Shared' };
  const output = normalize({ First: { $ref: 'one.json' }, Second: { $ref: 'two.json' } }, () => structuredClone(file));
  assert.equal(output.components.schemas.First.$ref, '#/components/schemas/Shared');
  assert.equal(output.components.schemas.Second.$ref, '#/components/schemas/Shared');
  assert.equal(component(output, output.components.schemas.Shared.properties.value.$ref).type, 'integer');
  assert.equal(Object.keys(output.components.schemas).filter((name) => name === 'Shared').length, 1);
});

test('cross-component references can target externally owned definitions', () => {
  const output = normalize({ Alias: { $ref: '#/components/schemas/External/$defs/Value' },
    External: { $ref: 'external.json' } }, () => ({ $defs: { Value: { type: 'boolean' } }, type: 'object' }));
  assert.equal(output.components.schemas.Alias.$ref, '#/components/schemas/Value');
});

test('boolean schema definitions and schemas with $ref siblings remain supported', () => {
  const output = normalize({ A: { $defs: { No: false }, $ref: '#/components/schemas/B', description: 'Sibling annotation.' }, B: true });
  assert.equal(output.components.schemas.B, true);
  assert.equal(output.components.schemas.A.description, 'Sibling annotation.');
  assert.ok(Object.values(output.components.schemas).includes(false));
});

for (const [label, schemas] of [
  ['dangling definition', { A: { $ref: '#/components/schemas/A/$defs/Missing' } }],
  ['bare inline document fragment', { A: { $defs: { X: true }, $ref: '#/$defs/X' } }],
  ['malformed tilde', { A: { $ref: '#/components/schemas/A/~2' } }],
  ['malformed percent', { A: { $ref: '#/%ZZ' } }],
  ['non-schema target', { A: { type: 'object', title: 'text', $ref: '#/components/schemas/A/title' } }],
  ['inline resource ID', { A: { $id: 'urn:local:A', type: 'string' } }],
  ['nested resource ID', { A: { type: 'object', properties: { x: { $id: 'urn:local:x' } } } }],
  ['anchor', { A: { $anchor: 'named', type: 'string' } }],
  ['dynamic reference', { A: { $dynamicRef: '#dynamic' } }],
  ['legacy dependencies', { A: { dependencies: { x: { $ref: '#/components/schemas/A' } } } }],
  ['legacy additionalItems', { A: { additionalItems: { $ref: '#/components/schemas/A' } } }],
  ['reference-only cycle', { A: { $ref: '#/components/schemas/B' }, B: { $ref: '#/components/schemas/A' } }],
]) {
  test('adversarial: refuses ' + label + ' without mutating input', () => {
    const input = document(schemas);
    const before = JSON.stringify(input);
    assert.throws(() => normalizeContractDocument(input), /Contract normalization:/u);
    assert.equal(JSON.stringify(input), before);
  });
}

test('adversarial: generated names cannot collide with an original component', () => {
  const schemas = inline();
  const output = normalize(schemas);
  const name = output.components.schemas.Selected.$ref.slice('#/components/schemas/'.length);
  schemas[name] = true;
  assert.throws(() => normalize(schemas), /collides with a component/u);
});

test('adversarial: a reference cannot target an annotation value instead of a schema', () => {
  assert.throws(() => normalize({ A: { $defs: { Entry: { type: 'string', default: { answer: 7 } } },
    $ref: '#/components/schemas/A/$defs/Entry/default' } }), /non-schema reference/u);
});

test('adversarial: incompatible external definitions and component collisions retain refusal', () => {
  const schemas = { A: { $ref: 'a.json' }, B: { $ref: 'b.json' } };
  assert.throws(() => normalize(schemas, (file) => ({ $defs: { Shared: { type: file === 'a.json' ? 'string' : 'number' } } })), /incompatible shared definition/u);
  assert.throws(() => normalize({ ...schemas, Shared: true }, () => ({ $defs: { Shared: true } })), /collides/u);
});

test('adversarial: remote or parent external documents never invoke the loader', () => {
  for (const file of ['https://example.invalid/source.json', '../outside.json', 'file.json#/$defs/X']) {
    let called = false;
    assert.throws(() => normalize({ A: { $ref: file } }, () => { called = true; return {}; }), /Contract normalization:/u);
    assert.equal(called, false);
  }
});

test('adversarial: refuses external component siblings rather than discarding assertions or comments', () => {
  for (const siblings of [{ maxLength: 2 }, { $comment: 'Keep this developer annotation.' }]) {
    assert.throws(() => normalize({ A: { $ref: 'external.json', ...siblings } }, () => ({ type: 'string' })),
      /external component siblings/u);
  }
});

test('actual producer and TypeScript compile inline unions, unrelated payloads and structural recursion', async (t) => {
  prepareCodegenCompatibility();
  const { default: openapiTS, astToString } = await import('openapi-typescript');
  const require = createRequire(import.meta.url);
  const root = mkdtempSync(join(process.env.CAOS_TEMP_ROOT || tmpdir(), 'normalizer-compile-'));
  t.after(() => rmSync(root, { recursive: true }));
  const input = inline();
  input.Container.$defs.Entry.properties.next = { $ref: '#/components/schemas/Container/$defs/Entry' };
  input.Other = { $defs: { payload: { type: 'string' } }, $ref: '#/components/schemas/Other/$defs/payload' };
  const generated = astToString(await openapiTS(normalize(input)));
  const path = join(root, 'generated.ts');
  writeFileSync(path, generated + '\nconst value: components["schemas"]["Selected"] = { value: 3, next: { value: 4 } };\nconst other: components["schemas"]["Other"] = "text";\n');
  const compiler = require.resolve('typescript/bin/tsc');
  const result = spawnSync(process.execPath, [compiler, '--noEmit', '--strict', '--skipLibCheck', '--target', 'ES2022',
    '--module', 'NodeNext', '--moduleResolution', 'NodeNext', path], { encoding: 'utf8' });
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(readFileSync(path, 'utf8').includes('"$defs":'), false);
});
