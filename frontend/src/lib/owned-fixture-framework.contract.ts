// TEST ONLY. Actual child-framework contract; no runtime acceptance from constants.
export const PARENT_TIMEOUT_MS = 60_000;
export const CHILD_TIMEOUT_MS = 20_000;
export const STREAM_CAP = 262_144;
export const REPORT_CAP = 131_072;
export const WITNESS_CAP = 65_536;
export const COMPLETION_CAP = 4_096;
export const RECEIPT_CAP = 2_097_152;
export const EXPECTED_HELPER_SHA = '14e1027771231c93ce3745b4f7bfdd4ba89295461357eadf821fec8508ea4450';
export const PARENT_GATE = 'adversarial: genuine Vitest body and beforeEach throws clean once before passing companions';
export type Mode = 'healthy' | 'adverse';
export type Phase = 'body-before-fixture' | 'body-after-issue' | 'beforeEach-partial' | 'companion';
export interface FrameworkCase { readonly title: string; readonly phase: Phase; readonly marker: string | null; readonly prior: string | null }
export const CASES: readonly FrameworkCase[] = Object.freeze([
  { title: 'assigned: before fixture issuance', phase: 'body-before-fixture', marker: 'TCF_ASSIGNED_BODY_BEFORE_FIXTURE', prior: null },
  { title: 'companion: after before fixture issuance', phase: 'companion', marker: null, prior: 'assigned: before fixture issuance' },
  { title: 'assigned: after fixture issuance', phase: 'body-after-issue', marker: 'TCF_ASSIGNED_BODY_AFTER_ISSUE', prior: null },
  { title: 'companion: after fixture issuance throw', phase: 'companion', marker: null, prior: 'assigned: after fixture issuance' },
  { title: 'assigned: partial beforeEach setup', phase: 'beforeEach-partial', marker: 'TCF_ASSIGNED_BEFORE_EACH_PARTIAL', prior: null },
  { title: 'companion: after partial beforeEach throw', phase: 'companion', marker: null, prior: 'assigned: partial beforeEach setup' },
]);
export type Event = 'beforeAll' | 'begin' | 'issue' | 'throw' | 'body-return' | 'companion' | 'afterEach' | 'afterAll';
export type Origin = 'beforeAll' | 'beforeEach' | 'test-body' | 'afterEach' | 'afterAll';
export interface Witness {
  readonly schema: 'template-fixture-framework-witness/1'; readonly seq: number; readonly event: Event;
  readonly origin: Origin; readonly title: string | null; readonly phase: Phase | null; readonly marker: string | null;
  readonly path: string | null; readonly tokenIssued: boolean; readonly tokenConsumed: boolean;
  readonly endCalls: number; readonly active: 'ACTIVE' | null; readonly absent: boolean | null;
  readonly priorTitle: string | null; readonly priorAbsent: boolean | null; readonly priorTokenConsumed: boolean | null;
  readonly helperSha256: string; readonly fixtureSha256: string;
}
