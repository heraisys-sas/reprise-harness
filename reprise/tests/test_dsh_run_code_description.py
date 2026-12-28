"""Libellé `description` absent de run_code : rempli par le plugin, installé et ajouté aux délégations."""
from pathlib import Path
import json
import shutil
import subprocess
import sys
import unittest

REPRISE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPRISE))
import dsh_expert
import harness_integration

PLUGIN = REPRISE / 'dsh-run-code-description.cjs'
SCRIPT = r'''
const plugin = require(process.argv[1]);
const warnings = []; console.warn = (...a) => warnings.push(a.join(' '));
let hook; plugin.apply({ on: (name, fn) => { if (name === 'tools/execute') hook = fn; } });
const run = (name, args, freeze) => {
  const exec = { name, arguments: Object.freeze(args) };
  if (freeze) Object.freeze(exec);
  const next = hook(exec, () => 'next');
  return { next, args: exec.arguments };
};
console.log(JSON.stringify({
  missing: run('run_code', { code: '\n  const r = await tools.bash({\n})', timeoutMs: 5 }),
  blank: run('run_code', { code: 'x', description: ' ' }),
  long: run('run_code', { code: 'y'.repeat(200) }),
  empty: run('run_code', { code: '' }),
  kept: run('run_code', { code: 'x', description: 'Lire' }),
  wrongType: run('run_code', { code: 'x', description: 3 }),
  noCode: run('run_code', {}),
  other: run('bash', { command: 'ls', code: 'x' }),
  frozen: [run('run_code', { code: 'x' }, true), run('run_code', { code: 'x' }, true)],
  warnings: warnings.length,
}));
'''


class PluginTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node unavailable')
    def test_only_missing_label_is_filled(self):
        done = subprocess.run(['node', '-e', SCRIPT, str(PLUGIN)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        out = json.loads(done.stdout)
        self.assertEqual(out['missing']['args'], {'code': '\n  const r = await tools.bash({\n})', 'timeoutMs': 5,
                                                  'description': 'const r = await tools.bash({'})
        self.assertEqual(out['blank']['args']['description'], 'x')
        self.assertEqual(len(out['long']['args']['description']), 80)
        self.assertEqual(out['empty']['args']['description'], 'Run program')
        self.assertEqual(out['kept']['args']['description'], 'Lire')
        # Les vraies erreurs d'arguments restent signalées par DSH.
        self.assertEqual(out['wrongType']['args']['description'], 3)
        self.assertEqual(out['noCode']['args'], {})
        self.assertNotIn('description', out['other']['args'])
        # Hôte incompatible : l'appel continue, un seul avertissement.
        self.assertEqual([row['next'] for row in out['frozen']], ['next', 'next'])
        self.assertEqual(out['warnings'], 1)

    def test_managed_entry_only_when_recorded(self):
        def entries(**options):
            return harness_integration._bridge_entries(
                Path('/release'), '/state', ('reprise_backends',), '/project', 'desktop', Path('/managed'), **options)
        self.assertNotIn('reprise-run-code-description', [entry['id'] for entry in entries()])
        added = entries(run_code_description=True)[-1]
        self.assertEqual(added, {'id': 'reprise-run-code-description',
                                 'name': '/release/Contents/Resources/helpers/dsh-run-code-description.cjs'})

    def test_delegation_overlay_follows_ptc(self):
        self.assertIn('dsh-run-code-description', dsh_expert.overlay_text('asi-cloud', 'asi1'))
        self.assertNotIn('dsh-run-code-description', dsh_expert.overlay_text('asi-cloud', 'asi1', ptc=False))


if __name__ == '__main__':
    unittest.main()
