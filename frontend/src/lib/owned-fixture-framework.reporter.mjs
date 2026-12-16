// TEST ONLY. Actual pinned Reporter API, not a fabricated JsonReporter field.
import { writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
export default class CompletionReporter {
  initialized = 0;
  completed = 0;
  onInit() { if (++this.initialized !== 1) throw new Error('TCF_reporter_init_count'); }
  onTestRunEnd(testModules, unhandledErrors, reason) {
    if (++this.completed !== 1 || this.initialized !== 1 || !Array.isArray(testModules) || !Array.isArray(unhandledErrors) || !['passed', 'failed', 'interrupted'].includes(reason)) throw new Error('TCF_reporter_contract');
    const root = process.env.TCF_RUN_ROOT; const filename = process.env.TCF_COMPLETION_PATH;
    if (!root || !filename || dirname(resolve(filename)) !== resolve(root)) throw new Error('TCF_reporter_path');
    const value = { schema: 'template-fixture-framework-completion/1', event: 'onTestRunEnd', initialized: this.initialized, completed: this.completed,
      moduleCount: testModules.length, unhandledCount: unhandledErrors.length, reason };
    const bytes = Buffer.from(JSON.stringify(value) + '\n');
    if (bytes.length > 4096) throw new Error('TCF_reporter_cap');
    writeFileSync(filename, bytes, { flag: 'wx' });
  }
}
