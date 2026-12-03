"""#341 Lot 2 : machine d'état UI Antigravity ↔ Reprise compilée et vérifiée."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'swift' / 'Integrations.swift'
NATIVE = ROOT / 'swift' / 'Native.swift'


def _swift_member(source, signature):
    start = source.index('    ' + signature)
    opened = source.index('{', start)
    depth = 0
    for cursor in range(opened, len(source)):
        if source[cursor] == '{':
            depth += 1
        elif source[cursor] == '}':
            depth -= 1
            if depth == 0:
                return source[start:cursor + 1]
    raise AssertionError('Unterminated Swift member: ' + signature)


class AntigravityIntegrationUITests(unittest.TestCase):
    def test_wiring_and_badges_present_in_swift_sources(self):
        source = SOURCE.read_text()
        native = NATIVE.read_text()
        for prop in ('antigravityIntegrationScope', 'antigravityIntegrationWorkspace',
                     'antigravityIntegrationProjectRoot', 'antigravityGhAccess',
                     'antigravityAdoptExisting'):
            self.assertIn('.onChange(of: app.' + prop + ')', source)
        self.assertIn('AntigravityConnectorCard(app: app)', source)
        self.assertIn('Gratuit · Non privé', source)
        self.assertIn('Client chargé', source)
        self.assertIn('Client non chargé', source)
        self.assertIn('État indéterminé', source)
        self.assertIn('disabled: !app.antigravityPlanReady', source)
        self.assertIn('inspectAntigravityIntegration', native)
        self.assertIn('Connecteur Antigravity', native)

    @unittest.skipUnless(os.uname().sysname == 'Darwin', 'requires macOS Swift')
    def test_actual_swift_state_machine_prevents_stale_plan_and_chains_verify(self):
        source = SOURCE.read_text()
        members = [
            'var antigravityEffectiveProjectRoot:',
            'var antigravityPlanContext:',
            'func antigravityPlanMatchesSelection(',
            'var antigravityPlanReady:',
            'func invalidateAntigravityIntegrationPlan(',
            'private func antigravityScopeArgs(',
            'func inspectAntigravityIntegration(',
            'func previewAntigravityIntegration(',
            'func applyAntigravityIntegration(',
            'func verifyAntigravityIntegration(',
        ]
        methods = '\n'.join(_swift_member(source, signature) for signature in members)
        swift = r'''import Foundation
final class App {
    var stateReady = true, setupBusy = false
    var integrationProject = "/tmp/ag-project"
    var antigravityIntegrationScope = "global"
    var antigravityIntegrationWorkspace = ""
    var antigravityIntegrationProjectRoot = "/tmp/ag-project"
    var antigravityGhAccess = "off"
    var antigravityAdoptExisting = false
    var antigravityIntegrationPlan: [String: Any]? = nil
    var antigravityIntegrationResult: [String: Any] = [:]
    var antigravityIntegrationVerification: [String: Any]? = nil
    var antigravityIntegrationAcknowledged = false
    var antigravityCheckedAt: Date? = nil
    var antigravityIntegrationGeneration: UInt64 = 0
    var calls: [[String]] = []
    var callback: (([String: Any]) -> Void)?
    var lastInput: [String: Any]? = nil
    func setupCommand(_ args: [String], input: [String: Any]? = nil,
                      completion: @escaping ([String: Any]) -> Void) {
        calls.append(args)
        callback = completion
        lastInput = input
    }
''' + methods + r'''
}
@main struct Test {
 static func main() {
    let app = App()
    func plan(scope: String = "global", workspace: String? = nil,
              project: String = "/tmp/ag-project", gh: String = "off",
              adopt: Bool = false) -> [String: Any] {
        var value: [String: Any] = [
            "action": "install", "scope": scope, "project_root": project,
            "gh": ["access": gh], "adopt_existing": adopt,
            "operations": ["write_plugin"],
            "fingerprint": String(repeating: "b", count: 64)
        ]
        if let workspace { value["workspace"] = workspace }
        return value
    }

    // ABA scope transition drops an in-flight preview callback.
    app.previewAntigravityIntegration("install")
    let oldPreview = app.callback!
    app.antigravityIntegrationScope = "project"
    app.invalidateAntigravityIntegrationPlan()
    app.antigravityIntegrationScope = "global"
    app.invalidateAntigravityIntegrationPlan()
    oldPreview(["status": "planned", "plan": plan()])
    precondition(app.antigravityIntegrationPlan == nil, "ABA callback revived stale plan")

    // Changing gh_access immediately invalidates antigravityPlanReady.
    app.previewAntigravityIntegration("install")
    app.callback!(["status": "planned", "plan": plan()])
    precondition(app.antigravityPlanReady && app.antigravityIntegrationPlan != nil)
    app.antigravityIntegrationAcknowledged = true
    app.antigravityGhAccess = "write"
    precondition(!app.antigravityPlanReady, "changed gh access still matched old plan")
    app.invalidateAntigravityIntegrationPlan()
    app.antigravityGhAccess = "off"

    // Apply consumes the plan immediately and chains verify ONLY on completed.
    app.previewAntigravityIntegration("install")
    app.callback!(["status": "planned", "plan": plan()])
    app.antigravityIntegrationAcknowledged = true
    let countBeforeApply = app.calls.count
    app.applyAntigravityIntegration()
    precondition(app.calls.count == countBeforeApply + 1)
    precondition(app.calls.last!.first == "antigravity-integration-apply")
    precondition(app.antigravityIntegrationPlan == nil && !app.antigravityIntegrationAcknowledged)
    precondition(app.lastInput?["plan"] is [String: Any])
    app.applyAntigravityIntegration()
    precondition(app.calls.count == countBeforeApply + 1, "duplicate apply dispatched")

    // Completed apply automatically triggers verify and records checked_at only on verified.
    app.callback!(["status": "completed", "action": "install"])
    precondition(app.calls.count == countBeforeApply + 2)
    precondition(app.calls.last!.first == "antigravity-integration-verify")
    app.callback!(["status": "verified", "ok": true, "client_loaded": "not_loaded"])
    precondition(app.antigravityCheckedAt != nil)
    precondition(app.antigravityIntegrationVerification?["ok"] as? Bool == true)

    // Failed apply never chains verify.
    app.previewAntigravityIntegration("install")
    app.callback!(["status": "planned", "plan": plan()])
    app.antigravityIntegrationAcknowledged = true
    let countBeforeRefused = app.calls.count
    app.applyAntigravityIntegration()
    app.callback!(["status": "refused", "message": "err"])
    precondition(app.calls.count == countBeforeRefused + 1, "refused apply chained verify")
 }
}
'''
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'AntigravityPlanTest.swift'
            binary = Path(folder) / 'AntigravityPlanTest'
            path.write_text(swift)
            subprocess.run(['swiftc', '-parse-as-library', '-module-cache-path',
                            str(Path(folder) / 'cache'), str(path), '-o', str(binary)],
                           check=True, timeout=60)
            subprocess.run([str(binary)], check=True, timeout=10)


if __name__ == '__main__':
    unittest.main()
