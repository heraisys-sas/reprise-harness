"""Plugins ASI1 injectés dans DSH : une API absente avertit, sans bloquer l'hôte."""
from pathlib import Path
import shutil
import subprocess
import unittest

REPRISE = Path(__file__).resolve().parents[1]
CONFIG = "{providers:['asi-cloud'],models:['asi1'],effort:'low'}"


@unittest.skipUnless(shutil.which('node'), 'Node unavailable')
class IncompatibleHostTests(unittest.TestCase):
    def run_js(self, plugin, script):
        prelude = ("const assert=require('node:assert/strict');const plugin=require(process.argv[1]);"
                   'const warnings=[];console.warn=(...a)=>warnings.push(a.join(" "));const config=' + CONFIG + ';')
        result = subprocess.run(['node', '-e', prelude + script, str(REPRISE / plugin)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_effort_applied_or_warned(self):
        self.run_js('asi1-orchestrator-effort.cjs', r"""
let created; plugin.apply({on:(_, fn)=>{created=fn;}}, config);
const chosen=[]; const current=()=>({provider:'asi-cloud',model:'asi1'});
created({agent:{model:{current,select:x=>chosen.push(x)}}});
assert.equal(chosen[0].reasoningEffort,'low'); assert.equal(warnings.length,0);
created({agent:{model:{select(){}}}});
assert.equal(warnings.length,1);
""")

    def test_missing_prune_session_keeps_native_order(self):
        self.run_js('asi1-prune-last-resort.cjs', r"""
let hooks=0; const toolResultPruner={};
plugin.apply({toolResultPruner,tokenMeter:{},on(){hooks++;},effect(){hooks++;}}, config);
assert.equal(hooks,0); assert.equal(toolResultPruner.pruneSession,undefined); assert.equal(warnings.length,1);
""")


if __name__ == '__main__':
    unittest.main()
