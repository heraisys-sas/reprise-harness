"""Plugin DSH asi1-prune-last-resort : compactage d'abord, élagage en dernier recours."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

PLUGIN = Path(__file__).parents[1] / 'asi1-prune-last-resort.cjs'
SCRIPT = r'''
const plugin = require(process.argv[1]);
function setup({ total = 0, model = 'asi1', window = 108000, broken = false } = {}) {
  const on = {}, state = { total, prunes: 0 };
  const session = { requestHeader: () => ({ config: { provider: 'asi-cloud', model, maxTokens: 16384 } }) };
  let dispose;
  const ctx = {
    toolResultPruner: { pruneSession() { state.prunes++; return { pruned: [1], charsRemoved: 9 }; } },
    tokenMeter: {
      contextPressure: () => ({ contextWindow: window }),
      measure: () => { if (broken) throw new Error('mesure'); return { totalTokens: state.total }; },
    },
    on: (name, fn) => { on[name] = fn; },
    effect: (fn) => { dispose = fn(); },
  };
  const original = ctx.toolResultPruner.pruneSession;
  plugin.apply(ctx, { providers: ['asi-cloud'], models: ['asi1'] });
  const prune = (t) => { if (t) state.total = t; const n = state.prunes; ctx.toolResultPruner.pruneSession(session); return state.prunes > n; };
  return { on, session, prune, restored: () => { dispose(); return ctx.toolResultPruner.pruneSession === original; } };
}
(async () => {
  const out = {};
  let s = setup();
  out.at80 = s.prune(87000);
  out.failedBelowLimit = s.prune(90000);
  out.failedAtLimit = s.prune(92000);
  s = setup();
  out.jumpPastLimit = s.prune(92000);
  s.on['session/event'](s.session, { type: 'compaction/summary' });
  out.afterSummary = s.prune(92000);
  out.windowFull = setup().prune(108000);
  out.otherModel = setup({ model: 'autre' }).prune(87000);
  out.broken = setup({ broken: true }).prune(87000);
  out.noWindow = setup({ window: undefined, }).prune(120000);
  s = setup();
  const error = (code) => s.on['agent/request-error']({ agent: { session: s.session }, failure: { code } }, async () => s.prune(50000));
  out.overflow = await error('CONTEXT_WINDOW_EXCEEDED');
  out.afterOverflow = s.prune(50000);
  out.otherError = await error('RATE_LIMITED');
  out.restored = s.restored();
  console.log(JSON.stringify(out));
})();
'''


@unittest.skipUnless(shutil.which('node'), 'Node unavailable')
class PruneLastResort(unittest.TestCase):
    def test_compaction_goes_first(self):
        done = subprocess.run([shutil.which('node'), '-e', SCRIPT, str(PLUGIN)], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {
            'at80': False, 'failedBelowLimit': False, 'failedAtLimit': True,
            'jumpPastLimit': False, 'afterSummary': False, 'windowFull': True,
            'otherModel': True, 'broken': True, 'noWindow': True,
            'overflow': True, 'afterOverflow': False, 'otherError': False, 'restored': True})


if __name__ == '__main__':
    unittest.main()
