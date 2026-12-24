import Cocoa
import SwiftUI

private enum IntegrationDateTime {
    // Same 24-hour local formatter as the rest of the app (Dashboard.localDateTime).
    static func string(from date: Date) -> String {
        Dashboard.localDateTime.string(from: date)
    }
}

struct CodexThreadsSection: View {
    @ObservedObject var app: App

    private func activity(_ row: [String: Any]) -> String {
        guard let milliseconds = row["updated_at_ms"] as? Int else { return "Inconnue" }
        return IntegrationDateTime.string(from: Date(timeIntervalSince1970: Double(milliseconds) / 1000))
    }

    private func readability(_ row: [String: Any]) -> String {
        switch row["rpc_readability"] as? String {
        case "confirmed": return "Vérifiée"
        case "identity_mismatch": return "Identité incohérente"
        case "unavailable": return "Indisponible"
        default: return "Non vérifiée"
        }
    }

    private func summary(_ row: [String: Any]) -> String {
        switch row["summary_status"] as? String {
        case "available": return "Disponible"
        case "unavailable": return "Indisponible"
        default: return "Non demandé"
        }
    }

    var body: some View {
        SettingsCard(title: "Fils Codex récents",
                     status: app.codexThreadsBusy ? "Lecture…" : "Lecture locale",
                     ok: !app.codexThreadRows.isEmpty) {
            HStack {
                Text("Reprise peut lire vos conversations Codex, pas les modifier.")
                    .font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button("Actualiser") { app.loadCodexThreads() }
                    .disabled(app.codexThreadsBusy)
            }
            if !app.codexThreadsStatus.isEmpty {
                InlineStatus(busy: app.codexThreadsBusy, message: app.codexThreadsStatus)
            }
            if app.codexThreadRows.isEmpty && !app.codexThreadsBusy {
                Text("Aucune conversation récente disponible dans l’index local.")
                    .font(.caption).foregroundStyle(.secondary)
            } else {
                Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 8) {
                    GridRow {
                        Text("Sujet").font(.caption.weight(.semibold))
                        Text("Dernière activité").font(.caption.weight(.semibold))
                        Text("Lecture RPC").font(.caption.weight(.semibold))
                        Text("Contrôle").font(.caption.weight(.semibold))
                        Text("Résumé").font(.caption.weight(.semibold))
                    }
                    ForEach(Array(app.codexThreadRows.enumerated()), id: \.offset) { _, row in
                        GridRow(alignment: .top) {
                            Text(row["subject"] as? String ?? "Sujet indisponible")
                                .lineLimit(2).frame(minWidth: 220, maxWidth: .infinity, alignment: .leading)
                            Text(activity(row)).font(.caption)
                            Text(readability(row)).font(.caption)
                            Text("Lecture seule").font(.caption)
                            HStack(spacing: 6) {
                                Text(summary(row)).font(.caption)
                                if let threadID = row["thread_id"] as? String {
                                    Button("Demander") { app.loadCodexThreads(summaryThreadID: threadID) }
                                        .controlSize(.small).disabled(app.codexThreadsBusy)
                                        .accessibilityLabel("Demander le résumé : " + (row["subject"] as? String ?? "fil Codex"))
                                }
                            }
                        }
                    }
                }
            }
        }
        .onAppear {
            if app.codexThreadRows.isEmpty && !app.codexThreadsBusy { app.loadCodexThreads() }
        }
    }
}

private struct ClaudeInboxTaskOption: View {
    let key: String
    let state: String
    let resultAvailable: Bool
    let acknowledged: Bool

    init(task: [String: Any]) {
        key = task["request_key"] as? String ?? "Identifiant indisponible"
        state = task["state"] as? String ?? "état inconnu"
        resultAvailable = task["result_available"] as? Bool == true
        acknowledged = task["acknowledged"] as? Bool == true
    }

    private var label: String {
        var value = key + " · " + state
        value += resultAvailable ? " · résultat disponible" : " · en attente"
        if acknowledged { value += " · acquitté" }
        return value
    }

    var body: some View {
        Text(label).tag(key)
    }
}

private struct ClaudeQuotaRendererObservation: View {
    let observation: [String: Any]
    let fallbackStatus: String

    private var sourceStatusLabel: String {
        switch observation["source_status"] as? String ?? "unavailable" {
        case "readable": "lisible"
        case "absent": "absent"
        case "unreadable": "illisible"
        default: "indisponible"
        }
    }

    private var eventStatusLabel: String {
        switch observation["event_status"] as? String ?? "not_checked" {
        case "recognized": "événement de quota reconnu"
        case "no_event": "aucun événement de quota reconnu"
        case "no_event_in_tail": "aucun événement reconnu dans la partie lue (journal tronqué)"
        case "not_checked": "événement non vérifié"
        default: "événement indisponible"
        }
    }

    private var eventStatus: String {
        observation["event_status"] as? String ?? "not_checked"
    }

    private var resetLabel: String? {
        guard let timestamp = observation["resets_at"] as? Double else { return nil }
        let date = IntegrationDateTime.string(from: Date(timeIntervalSince1970: timestamp))
        switch observation["reset_relation"] as? String {
        case "elapsed_at_read":
            return "Échéance déclarée passée au moment de la lecture : " + date + ". Cela n’établit ni le quota actuel ni la reprise."
        case "future_at_read":
            return "Échéance déclarée future, non attribuée : " + date + "."
        default:
            return "Échéance déclarée, relation temporelle inconnue : " + date + "."
        }
    }

    private var readAtLabel: String? {
        guard let timestamp = observation["observed_at"] as? Double else { return nil }
        let prefix = (observation["source_status"] as? String == "readable")
            ? "Journal lu : " : "Tentative de lecture : "
        return prefix + IntegrationDateTime.string(from: Date(timeIntervalSince1970: timestamp))
    }

    private var freshnessLabel: String {
        switch observation["event_freshness"] as? String ?? "unknown" {
        case "recent": "récente (fuseau source attesté)"
        case "stale": "ancienne (fuseau source attesté)"
        case "clock_skew": "inconnue (horodatages incohérents)"
        default: "inconnue (fuseau d’écriture non attesté)"
        }
    }

    private var resetView: some View {
        Group {
            if let resetLabel {
                Text(resetLabel).font(.caption)
            } else if eventStatus == "recognized" {
                Text("Événement reconnu sans échéance exploitable.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private var readAtView: some View {
        Group {
            if let readAtLabel {
                Text(readAtLabel).font(.caption).foregroundStyle(.secondary)
            } else {
                Text(fallbackStatus).font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    var body: some View {
        Group {
            Text("Source de réinitialisation : Claude Desktop · journal (renderer)")
                .font(.caption).foregroundStyle(.secondary)
            Text("Lecture : \(sourceStatusLabel) · \(eventStatusLabel)")
                .font(.caption).foregroundStyle(.secondary)
            resetView
            readAtView
            Text("Fraîcheur de l’événement : \(freshnessLabel)")
                .font(.caption).foregroundStyle(.secondary)
            Text("Jauge chiffrée (Claude Code · cache local, plan, fraîcheur) : page Sessions.")
                .font(.caption).foregroundStyle(.secondary)
        }
    }
}

extension App {
    var codexIntegrationEntries: [String] {
        var entries: [String] = []
        if codexIntegrationHarness { entries.append("reprise-harness") }
        return entries
    }
    func invalidateCodexIntegrationPlan() {
        codexIntegrationGeneration &+= 1
        codexIntegrationPlan = nil
        codexIntegrationAcknowledged = false
    }
    func inspectCodexIntegration(completion: (() -> Void)? = nil) {
        guard stateReady, !setupBusy else { return }
        setupCommand(["codex-integration-inspect"]) { result in
            self.codexIntegrationResult = result
            self.codexIntegrationOperations = result["operations"] as? [[String: Any]] ?? []
            if !self.codexIntegrationOperations.contains(where: { $0["id"] as? String == self.codexIntegrationOperationID }) {
                self.codexIntegrationOperationID = ""
            }
            completion?()
        }
    }
    func verifyCodexIntegrationOperation() {
        guard stateReady, !setupBusy, !codexIntegrationOperationID.isEmpty,
              codexIntegrationOperations.contains(where: { $0["id"] as? String == codexIntegrationOperationID }) else { return }
        setupCommand(["codex-integration-verify-operation", "--id", codexIntegrationOperationID]) { result in
            self.codexIntegrationResult = result
        }
    }
    func previewCodexIntegration() {
        guard stateReady, !setupBusy, !codexIntegrationEntries.isEmpty else { return }
        invalidateCodexIntegrationPlan()
        let generation = codexIntegrationGeneration
        let selected = codexIntegrationEntries
        var args = ["codex-integration-plan"]
        for entry in selected { args += ["--entry", entry] }
        setupCommand(args) { result in
            guard generation == self.codexIntegrationGeneration, selected == self.codexIntegrationEntries else { return }
            self.codexIntegrationResult = result
            self.codexIntegrationPlan = result["plan"] as? [String: Any]
        }
    }
    func applyCodexIntegration() {
        guard stateReady, !setupBusy, codexIntegrationAcknowledged,
              let plan = codexIntegrationPlan,
              let names = plan["names"] as? [String], names == codexIntegrationEntries,
              let target = plan["target"] as? String, !target.isEmpty else { return }
        // Consume the plan before starting: a timeout or lost reply must not be replayed.
        codexIntegrationVerificationPlan = plan
        invalidateCodexIntegrationPlan()
        setupCommand(["codex-integration-apply"], input: ["plan": plan]) { result in
            self.codexIntegrationResult = result
        }
    }
    func verifyCodexIntegration() {
        guard stateReady, !setupBusy, let plan = codexIntegrationVerificationPlan else { return }
        setupCommand(["codex-integration-verify"], input: ["plan": plan]) { result in
            self.codexIntegrationResult = result
        }
    }
    func inspectMetaaiIntegration(completion: (() -> Void)? = nil) {
        guard stateReady, !setupBusy else { return }
        setupCommand(["metaai-integration-inspect"]) { result in
            self.metaaiIntegrationResult = result
            completion?()
        }
    }
    func invalidateMetaaiIntegrationPlan() {
        metaaiIntegrationGeneration &+= 1
        metaaiIntegrationPlan = nil
        metaaiIntegrationAcknowledged = false
    }
    func previewMetaaiIntegration() {
        guard stateReady, !setupBusy else { return }
        invalidateMetaaiIntegrationPlan()
        let generation = metaaiIntegrationGeneration
        setupCommand(["metaai-integration-plan"]) { result in
            guard generation == self.metaaiIntegrationGeneration else { return }
            self.metaaiIntegrationResult = result
            self.metaaiIntegrationPlan = result["plan"] as? [String: Any]
        }
    }
    func applyMetaaiIntegration() {
        guard stateReady, !setupBusy, metaaiIntegrationAcknowledged,
              let plan = metaaiIntegrationPlan,
              let names = plan["names"] as? [String], names == ["metaai-reprise"] else { return }
        // Consume the plan before starting: a timeout or lost reply must not be replayed.
        metaaiIntegrationVerificationPlan = plan
        invalidateMetaaiIntegrationPlan()
        setupCommand(["metaai-integration-apply"], input: ["plan": plan]) { result in
            self.metaaiIntegrationResult = result
        }
    }
    func verifyMetaaiIntegration() {
        guard stateReady, !setupBusy, let plan = metaaiIntegrationVerificationPlan else { return }
        setupCommand(["metaai-integration-verify"], input: ["plan": plan]) { result in
            self.metaaiIntegrationResult = result
        }
    }
    func inspectClaudeIntegration(completion: (() -> Void)? = nil) {
        guard stateReady, !setupBusy else { return }
        setupCommand(["claude-integration-inspect"]) { result in
            self.claudeIntegrationResult = result
            completion?()
        }
    }
    func previewClaudeIntegration(_ action: String) {
        guard stateReady, !setupBusy else { return }
        guard !claudeIntegrationProject.isEmpty else { return }
        var args = ["claude-integration-plan", "--project", claudeIntegrationProject, "--action", action]
        if action == "install", claudeReplaceProbe { args.append("--replace-probe") }
        setupCommand(args) { result in
            self.claudeIntegrationResult = result
            self.claudeIntegrationPlan = result["plan"] as? [String: Any]
            self.claudeIntegrationAcknowledged = false
        }
    }
    func applyClaudeIntegration() {
        guard stateReady, !setupBusy, claudeIntegrationAcknowledged, let plan = claudeIntegrationPlan else { return }
        guard plan["project"] as? String == claudeIntegrationProject else { invalidateClaudeIntegrationPlan(); return }
        setupCommand(["claude-integration-apply"], input: ["plan": plan]) { result in
            var displayedResult = result
            displayedResult["action"] = plan["action"]
            displayedResult["project"] = plan["project"]
            self.claudeIntegrationResult = displayedResult
            self.claudeIntegrationAcknowledged = false
            if result["status"] as? String == "completed" {
                self.claudeIntegrationPlan = nil
                if plan["action"] as? String == "remove" {
                    self.invalidateClaudeInbox()
                    self.claudeInboxStatus = "Connecteur retiré ; les tâches du registre ne sont plus accessibles depuis Reprise."
                }
            }
        }
    }
    func verifyClaudeIntegration() {
        guard stateReady, !setupBusy else { return }
        guard !claudeIntegrationProject.isEmpty else {
            claudeIntegrationResult = ["status": "refused", "message": "Associez un workspace Claude au projet sélectionné avant la vérification."]
            return
        }
        setupCommand(["claude-integration-verify", "--project", claudeIntegrationProject]) { self.claudeIntegrationResult = $0 }
    }

    var antigravityEffectiveProjectRoot: String {
        let trimmed = antigravityIntegrationProjectRoot.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty { return trimmed }
        if !antigravityIntegrationWorkspace.isEmpty { return antigravityIntegrationWorkspace }
        return integrationProject
    }

    var antigravityPlanContext: [String] {
        [antigravityIntegrationScope, antigravityIntegrationWorkspace,
         antigravityEffectiveProjectRoot, antigravityGhAccess, antigravityAdoptExisting ? "1" : "0"]
    }

    func antigravityPlanMatchesSelection(_ plan: [String: Any]) -> Bool {
        func canonical(_ path: String) -> String {
            URL(fileURLWithPath: path).resolvingSymlinksInPath().standardizedFileURL.path
        }
        guard let scope = plan["scope"] as? String, scope == antigravityIntegrationScope else { return false }
        guard let action = plan["action"] as? String, ["install", "remove"].contains(action) else { return false }
        if scope == "project" {
            let expectedWs = antigravityIntegrationWorkspace.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !expectedWs.isEmpty, let planWs = plan["workspace"] as? String,
                  canonical(planWs) == canonical(expectedWs) else { return false }
        }
        if action == "install" {
            let expectedProj = antigravityEffectiveProjectRoot
            guard !expectedProj.isEmpty, let planProj = plan["project_root"] as? String,
                  canonical(planProj) == canonical(expectedProj) else { return false }
        }
        let planGh = ((plan["gh"] as? [String: Any])?["access"] as? String) ?? "off"
        if planGh != antigravityGhAccess { return false }
        return (plan["adopt_existing"] as? Bool == true) == antigravityAdoptExisting
    }

    var antigravityPlanReady: Bool {
        guard let plan = antigravityIntegrationPlan else { return false }
        return antigravityPlanMatchesSelection(plan)
    }

    func invalidateAntigravityIntegrationPlan() {
        antigravityIntegrationGeneration &+= 1
        antigravityIntegrationPlan = nil
        antigravityIntegrationAcknowledged = false
        let status = antigravityIntegrationResult["status"] as? String ?? ""
        if !["completed", "verified", "inspected"].contains(status) {
            antigravityIntegrationResult = [:]
        }
    }

    func chooseAntigravityDirectory(workspace: Bool) {
        guard stateReady, !setupBusy else { return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.showsHiddenFiles = false
        panel.message = workspace
            ? "Choisissez le workspace Antigravity."
            : "Choisissez le dépôt ou projet exposé au connecteur Reprise Antigravity."
        if panel.runModal() == .OK, let url = panel.url {
            if workspace {
                antigravityIntegrationWorkspace = url.path
            } else {
                antigravityIntegrationProjectRoot = url.path
            }
            invalidateAntigravityIntegrationPlan()
        }
    }

    private func antigravityScopeArgs(includeProjectRoot: Bool) -> [String]? {
        // #542 : portée globale native uniquement ; la portée project est refusée par Reprise.
        var args = ["--scope", "global"]
        if includeProjectRoot, !antigravityEffectiveProjectRoot.isEmpty {
            args += ["--project-root", antigravityEffectiveProjectRoot]
        }
        return args
    }

    func inspectAntigravityIntegration(completion: (() -> Void)? = nil) {
        guard stateReady, !setupBusy else { return }
        guard let scopeArgs = antigravityScopeArgs(includeProjectRoot: false) else {
            antigravityIntegrationResult = [
                "status": "refused",
                "scope": antigravityIntegrationScope,
                "message": "Choisissez un workspace Antigravity existant pour inspecter la portée Projet."
            ]
            completion?()
            return
        }
        let generation = antigravityIntegrationGeneration
        let selection = antigravityPlanContext
        setupCommand(["antigravity-integration-inspect"] + scopeArgs) { result in
            if generation == self.antigravityIntegrationGeneration && selection == self.antigravityPlanContext {
                self.antigravityIntegrationResult = result
                self.antigravityIntegrationVerification = nil
                self.antigravityCheckedAt = nil
                if let gh = result["gh"] as? [String: Any], let access = gh["gh_access"] as? String {
                    self.antigravityGhAccess = access
                }
                if self.antigravityIntegrationProjectRoot.isEmpty,
                   let project = result["project_root"] as? String, !project.isEmpty {
                    self.antigravityIntegrationProjectRoot = project
                }
            }
            completion?()
        }
    }

    func previewAntigravityIntegration(_ action: String) {
        guard stateReady, !setupBusy else { return }
        if action == "install", antigravityEffectiveProjectRoot.isEmpty {
            antigravityIntegrationResult = [
                "status": "refused",
                "message": "Indiquez un dossier projet (--project-root) avant de préparer un plan."
            ]
            return
        }
        guard let scopeArgs = antigravityScopeArgs(includeProjectRoot: action == "install") else {
            antigravityIntegrationResult = [
                "status": "refused",
                "message": "Choisissez un workspace Antigravity avant de planifier la portée Projet."
            ]
            return
        }
        invalidateAntigravityIntegrationPlan()
        let generation = antigravityIntegrationGeneration
        let selection = antigravityPlanContext
        var args = ["antigravity-integration-plan"] + scopeArgs + ["--action", action, "--gh-access", antigravityGhAccess]
        if antigravityAdoptExisting { args.append("--adopt-existing") }
        setupCommand(args) { result in
            guard generation == self.antigravityIntegrationGeneration,
                  selection == self.antigravityPlanContext else { return }
            self.antigravityIntegrationResult = result
            self.antigravityIntegrationPlan = result["plan"] as? [String: Any]
            self.antigravityIntegrationAcknowledged = false
        }
    }

    func applyAntigravityIntegration() {
        guard stateReady, !setupBusy, antigravityIntegrationAcknowledged,
              let plan = antigravityIntegrationPlan, antigravityPlanReady else { return }
        // Consommer le plan avant envoi : un timeout ou une réponse perdue ne doit jamais être rejoué.
        invalidateAntigravityIntegrationPlan()
        setupCommand(["antigravity-integration-apply"], input: ["plan": plan]) { result in
            self.antigravityIntegrationResult = result
            self.antigravityAdoptExisting = false
            if result["status"] as? String == "completed" {
                self.verifyAntigravityIntegration()
            }
        }
    }

    func verifyAntigravityIntegration() {
        guard stateReady, !setupBusy else { return }
        guard let scopeArgs = antigravityScopeArgs(includeProjectRoot: true) else {
            antigravityIntegrationResult = [
                "status": "refused",
                "message": "Choisissez un workspace Antigravity avant la vérification en portée Projet."
            ]
            return
        }
        setupCommand(["antigravity-integration-verify"] + scopeArgs) { result in
            self.antigravityIntegrationVerification = result
            self.antigravityIntegrationResult = result
            if result["status"] as? String == "verified" {
                self.antigravityCheckedAt = Date()
            } else {
                self.antigravityCheckedAt = nil
            }
        }
    }

    func invalidateClaudeInbox(clearTasks: Bool = true) {
        claudeInboxGeneration &+= 1
        if clearTasks {
            claudeInboxTasks = []
            claudeInboxSelection = ""
        }
        claudeInboxResult = [:]
        claudeInboxResultProject = ""
        claudeInboxResultSelection = ""
        claudeInboxStatus = "Actualisez les tâches du projet autorisé pour commencer."
    }

    func invalidateClaudeInboxSelection() {
        claudeInboxGeneration &+= 1
        claudeInboxResult = [:]
        claudeInboxResultProject = ""
        claudeInboxResultSelection = ""
        claudeInboxStatus = claudeInboxSelection.isEmpty
            ? "Sélectionnez une tâche avec un résultat disponible."
            : "Sélection modifiée ; relisez le résultat avant tout acquittement."
    }

    func refreshClaudeInbox() {
        guard stateReady, !setupBusy else { return }
        let project = claudeIntegrationProject.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !project.isEmpty else {
            invalidateClaudeInbox()
            claudeInboxStatus = "Choisissez d’abord le projet autorisé du connecteur."
            return
        }
        claudeInboxGeneration &+= 1
        let generation = claudeInboxGeneration
        claudeInboxTasks = []
        claudeInboxSelection = ""
        claudeInboxResult = [:]
        claudeInboxResultProject = ""
        claudeInboxResultSelection = ""
        claudeInboxStatus = "Vérification du projet et lecture du registre…"
        setupCommand(["claude-inbox-list", "--project", project]) { result in
            guard generation == self.claudeInboxGeneration,
                  project == self.claudeIntegrationProject.trimmingCharacters(in: .whitespacesAndNewlines) else { return }
            guard result["status"] as? String == "ok",
                  result["project"] is String,
                  let tasks = result["tasks"] as? [[String: Any]] else {
                self.claudeInboxTasks = []
                self.claudeInboxStatus = (result["message"] as? String ?? "Registre indisponible ou liaison projet non confirmée.")
                    + " État actuel : " + (result["status"] as? String ?? "indisponible") + "."
                return
            }
            self.claudeInboxTasks = tasks
            self.claudeInboxStatus = tasks.isEmpty
                ? "Aucune tâche dans le registre de ce projet."
                : (tasks.count == 1 ? "1 tâche du projet vérifié." : "\(tasks.count) tâches du projet vérifié.") + " Aucun prompt ni secret n’est affiché."
        }
    }

    func readClaudeInboxResult() {
        guard stateReady, !setupBusy else { return }
        let project = claudeIntegrationProject.trimmingCharacters(in: .whitespacesAndNewlines)
        let key = claudeInboxSelection
        guard !project.isEmpty, !key.isEmpty,
              claudeInboxTasks.contains(where: {
                  $0["request_key"] as? String == key && $0["result_available"] as? Bool == true
              }) else {
            claudeInboxStatus = "Sélectionnez une tâche affichée comme résultat disponible."
            return
        }
        claudeInboxGeneration &+= 1
        let generation = claudeInboxGeneration
        claudeInboxResult = [:]
        claudeInboxResultProject = ""
        claudeInboxResultSelection = ""
        claudeInboxStatus = "Lecture intégrale et vérification SHA-256…"
        setupCommand(["claude-inbox-read", "--project", project, "--request-key", key]) { result in
            guard generation == self.claudeInboxGeneration,
                  project == self.claudeIntegrationProject.trimmingCharacters(in: .whitespacesAndNewlines),
                  key == self.claudeInboxSelection else { return }
            guard result["status"] as? String == "ok",
                  result["project"] is String,
                  result["request_key"] as? String == key,
                  result["answer"] is String,
                  result["result_sha256"] is String,
                  result["total_length"] is Int else {
                self.claudeInboxStatus = (result["message"] as? String ?? "Résultat indisponible ou changé pendant la collecte.")
                    + " État actuel : " + (result["status"] as? String ?? "indisponible") + "."
                return
            }
            self.claudeInboxResult = result
            self.claudeInboxResultProject = project
            self.claudeInboxResultSelection = key
            self.claudeInboxStatus = "Résultat intégral collecté et vérifié ; examinez-le avant acquittement."
        }
    }

    func acknowledgeClaudeInboxResult() {
        guard stateReady, !setupBusy,
              claudeInboxResultProject == claudeIntegrationProject.trimmingCharacters(in: .whitespacesAndNewlines),
              claudeInboxResultSelection == claudeInboxSelection,
              let sha = claudeInboxResult["result_sha256"] as? String,
              let length = claudeInboxResult["total_length"] as? Int,
              claudeInboxResult["acknowledged"] as? Bool != true else {
            claudeInboxStatus = "Relisez le résultat sélectionné avant de l’acquitter."
            return
        }
        let project = claudeInboxResultProject
        let key = claudeInboxResultSelection
        claudeInboxGeneration &+= 1
        let generation = claudeInboxGeneration
        claudeInboxStatus = "Vérification du même SHA puis acquittement explicite…"
        setupCommand(["claude-inbox-ack", "--project", project, "--request-key", key,
                      "--result-sha256", sha, "--total-length", String(length), "--confirm-viewed"]) { result in
            guard generation == self.claudeInboxGeneration,
                  project == self.claudeIntegrationProject.trimmingCharacters(in: .whitespacesAndNewlines),
                  key == self.claudeInboxSelection else { return }
            guard result["status"] as? String == "ok",
                  result["result_sha256"] as? String == sha,
                  result["total_length"] as? Int == length,
                  result["acknowledged"] as? Bool == true else {
                self.claudeInboxStatus = (result["message"] as? String ?? "Acquittement non confirmé ; relisez et actualisez le résultat.")
                    + " État actuel : " + (result["status"] as? String ?? "indisponible") + "."
                if result["status"] as? String == "result_changed" {
                    self.claudeInboxResult = [:]
                    self.claudeInboxResultProject = ""
                    self.claudeInboxResultSelection = ""
                }
                return
            }
            self.claudeInboxResult["acknowledged"] = true
            for index in self.claudeInboxTasks.indices where self.claudeInboxTasks[index]["request_key"] as? String == key {
                self.claudeInboxTasks[index]["acknowledged"] = true
            }
            self.claudeInboxStatus = "Résultat consulté et acquitté explicitement."
        }
    }

    // #552 : clé Google AI Studio enregistrée hors dépôt (0600), injectée seulement dans agy.
    func saveAgyKey() {
        let value = agyKey
        guard stateReady, !setupBusy, !value.trimmingCharacters(in: .whitespaces).isEmpty else { return }
        agyNote = "Écriture de la clé…"
        setupCommand(["agy-key-save"], input: ["key": value]) { result in
            self.agyKey = ""
            if result["saved"] as? Bool == true {
                self.agyNote = "Clé Google AI Studio enregistrée dans Reprise. Empreinte SHA-256 : \(result["fingerprint"] as? String ?? "indisponible"). Vous pouvez retirer GEMINI_API_KEY de ~/.zshrc."
                self.inspectAntigravityIntegration()
            } else {
                self.agyNote = result["message"] as? String ?? "Enregistrement non confirmé."
            }
        }
    }

    // #552 : ouvre agy dans le projet (Terminal), clé AI Studio et réglages de session du projet.
    func openAgyInProject() {
        let root = antigravityEffectiveProjectRoot
        guard stateReady, !setupBusy, !root.isEmpty else {
            agyNote = "Choisissez d’abord le projet exposé au connecteur."
            return
        }
        setupCommand(["agy-launcher", "--root", root]) { result in
            guard result["status"] as? String == "ready", let path = result["path"] as? String else {
                self.agyNote = result["message"] as? String ?? "Lanceur agy indisponible."
                return
            }
            let model = (result["settings"] as? [String: Any])?["model"] as? String ?? "modèle par défaut"
            self.agyNote = "agy ouvert dans le Terminal (\(result["project_name"] as? String ?? "hors projet Reprise") · \(model) · clé AI Studio)."
            NSWorkspace.shared.open(URL(fileURLWithPath: path))
        }
    }

    func saveAAKey() {
        let value = aaKey
        guard stateReady, !setupBusy, !value.trimmingCharacters(in: .whitespaces).isEmpty else { return }
        aaNote = "Écriture de la clé…"
        setupCommand(["aa-key-save"], input: ["key": value]) { result in
            self.aaKey = ""
            if result["saved"] as? Bool == true {
                self.aaNote = "Clé enregistrée hors dépôt. Empreinte SHA-256 : \(result["fingerprint"] as? String ?? "indisponible")."
            } else {
                self.aaNote = result["message"] as? String ?? "Enregistrement non confirmé."
            }
        }
    }

    func refreshClaudeQuota() {
        guard stateReady, !setupBusy else { return }
        guard runtimeError == nil else {
            claudeQuotaSourceObservation = [:]
            claudeQuotaSourceStatus = runtimeError ?? "Runtime indisponible."
            return
        }
        // Clear first so a failed refresh never leaves an older reset looking current.
        claudeQuotaSourceObservation = [:]
        claudeQuotaSourceStatus = "Lecture bornée du journal renderer Claude…"
        setupCommand(["claude-quota-status", "--observe-renderer-log"]) { result in
            var quotaState = result
            let sourceObservation = quotaState.removeValue(forKey: "source_observation") as? [String: Any]
            self.claudeQuotaState = quotaState
            guard let sourceObservation,
                  sourceObservation["schema_version"] as? Int == 1,
                  sourceObservation["source"] as? String == "claude.renderer_log" else {
                self.claudeQuotaSourceObservation = [:]
                self.claudeQuotaSourceStatus = (result["message"] as? String)
                    ?? "Lecture du journal indisponible ; aucune observation récente n’est affichée."
                return
            }
            self.claudeQuotaSourceObservation = sourceObservation
            self.claudeQuotaSourceStatus = "Observation locale reçue."
        }
    }
    func configureClaudeQuota(_ enabled: Bool, transport: String? = nil) {
        guard stateReady, !setupBusy else { return }
        var args = ["claude-quota-config", "--enabled", enabled ? "true" : "false"]
        if let transport { args += ["--transport", transport] }
        setupCommand(args) { result in
            if let transport { self.claudeQuotaState["transport"] = transport }
            self.claudeQuotaState["enabled"] = result["claude_desktop_auto_enabled"] as? Bool ?? false
        }
    }

    // Bind one preview to both its selected project and its exact draft options.
    // The generation also rejects selection A -> B -> A while a command is running.
    var harnessPlanContext: [String] {
        [selectedProjectID, integrationHome, integrationProfile, integrationProject,
         integrationOutputResume ? "1" : "0", integrationOutputResumeProject,
         integrationAsi1Effort ? "1" : "0", integrationAgentRole, integrationGhAccess]
    }
    /// #591 : option omise si le choix n'a pas changé, pour garder le repli en read d'un jeton révoqué (#270).
    var integrationGhAccessRequested: String? {
        integrationGhAccess == integrationGhAccessInstalled ? nil : integrationGhAccess
    }
    func harnessPlanMatchesDestination(_ plan: [String: Any]) -> Bool {
        guard let home = plan["home"] as? String, let project = plan["project"] as? String,
              let profile = plan["profile"] as? String, !profile.isEmpty else { return false }
        func canonical(_ path: String) -> String {
            URL(fileURLWithPath: path).resolvingSymlinksInPath().standardizedFileURL.path
        }
        return canonical(home) == canonical(integrationHome)
            && canonical(project) == canonical(integrationProject)
            && profile == integrationProfile
    }
    func harnessPlanMatchesOptions(_ plan: [String: Any]) -> Bool {
        guard let action = plan["action"] as? String, ["install", "remove"].contains(action) else { return false }
        let resume = plan["output_resume"] as? Bool == true
        let resumeProject = integrationOutputResumeProject.isEmpty ? integrationProject : integrationOutputResumeProject
        return (plan["agent_role"] as? String ?? "standard") == integrationAgentRole
            && resume == integrationOutputResume
            && (!resume || URL(fileURLWithPath: plan["output_resume_project"] as? String ?? "").resolvingSymlinksInPath().standardizedFileURL.path
                == URL(fileURLWithPath: resumeProject).resolvingSymlinksInPath().standardizedFileURL.path)
            && (action == "remove" || (plan["asi1_effort"] as? Bool == true) == integrationAsi1Effort)
            && (action == "remove" || ((plan["gh"] as? [String: Any])?["requested"] as? String) == integrationGhAccessRequested)
    }
    var harnessPlanReady: Bool {
        guard let plan = integrationPlan, integrationPlanContext == harnessPlanContext else { return false }
        return harnessPlanMatchesDestination(plan) && (integrationPlanRecovered || harnessPlanMatchesOptions(plan))
    }
    func invalidateIntegrationPlan() {
        integrationPlanGeneration &+= 1
        integrationPlan = nil
        integrationPlanContext = nil
        integrationPlanRecovered = false
        integrationAcknowledged = false
        integrationResult = nil
        integrationVerification = nil
    }
    func invalidateClaudeIntegrationPlan() {
        claudeIntegrationPlan = nil
        claudeIntegrationAcknowledged = false
        let status = claudeIntegrationResult["status"] as? String
        if !["completed", "verified", "inspected"].contains(status ?? "") {
            claudeIntegrationResult = [:]
        }
    }
    func chooseIntegrationDirectory(project: Bool) {
        guard stateReady, !setupBusy else { return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true; panel.canChooseFiles = false; panel.allowsMultipleSelection = false
        panel.showsHiddenFiles = !project
        panel.message = project ? "Choisissez le projet auquel Reprise pourra accéder." : "Choisissez le dossier de configuration Harness."
        if panel.runModal() == .OK, let url = panel.url {
            if project { integrationProject = url.path } else { integrationHome = url.path; integrationProfiles = [] }
            invalidateIntegrationPlan()
        }
    }
    func inspectIntegration(completion: (() -> Void)? = nil) {
        guard stateReady, !setupBusy else { return }
        invalidateIntegrationPlan()
        let generation = integrationPlanGeneration, selection = harnessPlanContext
        var args = ["harness-integration-inspect", "--home", integrationHome]
        if !integrationProfile.isEmpty { args += ["--profile", integrationProfile] }
        setupCommand(args) { result in
            completion?()
            guard generation == self.integrationPlanGeneration,
                  selection == self.harnessPlanContext else { return }
            self.integrationProfiles = result["profiles"] as? [String] ?? []
            let pending = result["pending_plan"] as? [String: Any]
            // A durable, interrupted plan must be inspected deliberately and
            // explicitly re-acknowledged. Never silently grant its old options.
            if pending == nil {
                if let project = result["output_resume_project"] as? String { self.integrationOutputResumeProject = project }
                if let enabled = result["output_resume"] as? Bool { self.integrationOutputResume = enabled }
                self.integrationAsi1Effort = result["asi1_effort"] as? Bool ?? false
                if let role = result["agent_role"] as? String { self.integrationAgentRole = role }
                let installedGh = (result["gh"] as? [String: Any])?["access"] as? String ?? "off"
                self.integrationGhAccessInstalled = installedGh
                self.integrationGhAccess = installedGh
                if self.integrationProject.isEmpty, let project = result["project"] as? String { self.integrationProject = project }
            }
            self.integrationResult = result
            self.integrationMessage = result["message"] as? String ?? "Inspection non confirmée."
            if let pending {
                if self.harnessPlanMatchesDestination(pending) {
                    self.integrationPlan = pending
                    self.integrationPlanContext = self.harnessPlanContext
                    self.integrationPlanRecovered = true
                    self.integrationAcknowledged = false
                    self.integrationMessage += "\nPlan interrompu retrouvé : relisez ses changements avant toute nouvelle autorisation."
                } else {
                    self.integrationMessage += "\nPlan interrompu pour une autre destination ; aucune application autorisée."
                }
            }
            if let diagnostic = result["diagnostic"] as? String { self.integrationMessage += "\n" + diagnostic }
        }
    }
    func previewIntegration(action: String) {
        guard stateReady, !setupBusy, !integrationProfile.isEmpty, !integrationProject.isEmpty else { return }
        invalidateIntegrationPlan()
        let generation = integrationPlanGeneration, selection = harnessPlanContext
        var args = ["harness-integration-plan", "--home", integrationHome, "--profile", integrationProfile, "--project", integrationProject, "--action", action]
        if integrationOutputResume {
            args.append("--output-resume")
            if !integrationOutputResumeProject.isEmpty { args += ["--output-resume-project", integrationOutputResumeProject] }
        }
        if integrationAsi1Effort { args.append("--asi1-effort") }
        args += ["--agent-role", integrationAgentRole]
        if action == "install", let gh = integrationGhAccessRequested { args += ["--gh-access", gh] }
        setupCommand(args) { result in
            guard generation == self.integrationPlanGeneration,
                  selection == self.harnessPlanContext else { return }
            self.integrationResult = result
            self.integrationVerification = nil
            self.integrationMessage = result["message"] as? String ?? "Plan indisponible."
            if let plan = result["plan"] as? [String: Any],
               self.harnessPlanMatchesDestination(plan), self.harnessPlanMatchesOptions(plan) {
                self.integrationPlan = plan
                self.integrationPlanContext = selection
                self.integrationPlanRecovered = false
                self.integrationAcknowledged = false
            } else if result["plan"] != nil {
                self.integrationMessage += "\nPlan refusé : sélection ou options modifiées."
            }
            if let diagnostic = result["diagnostic"] as? String { self.integrationMessage += "\n" + diagnostic }
        }
    }
    func applyIntegration() {
        guard stateReady, !setupBusy, integrationAcknowledged, harnessPlanReady,
              let plan = integrationPlan else { return }
        let selection = harnessPlanContext
        // Consume before dispatch: timeout or lost reply cannot repeat this plan.
        invalidateIntegrationPlan()
        let generation = integrationPlanGeneration
        setupCommand(["harness-integration-apply"], input: ["plan": plan]) { result in
            guard generation == self.integrationPlanGeneration,
                  selection == self.harnessPlanContext else { return }
            self.integrationResult = result
            self.integrationVerification = nil
            if let pending = result["pending_plan"] as? [String: Any],
               self.harnessPlanMatchesDestination(pending) {
                self.integrationPlan = pending
                self.integrationPlanContext = selection
                self.integrationPlanRecovered = true
            }
            self.integrationAcknowledged = false
            self.integrationMessage = result["message"] as? String ?? "Application non confirmée."
            if let diagnostic = result["diagnostic"] as? String { self.integrationMessage += "\n" + diagnostic }
        }
    }
    func verifyIntegration() {
        guard stateReady, !setupBusy else { return }
        let generation = integrationPlanGeneration, selection = harnessPlanContext
        setupCommand(["harness-integration-verify", "--home", integrationHome, "--profile", integrationProfile]) { result in
            guard generation == self.integrationPlanGeneration,
                  selection == self.harnessPlanContext else { return }
            self.integrationVerification = result
            self.integrationMessage = result["message"] as? String ?? "Vérification non confirmée."
            if let diagnostic = result["diagnostic"] as? String { self.integrationMessage += "\n" + diagnostic }
        }
    }

    var selectedProject: [String: Any]? {
        projects.first { $0["id"] as? String == selectedProjectID }
    }

    func projectResultMessage(_ result: [String: Any], fallback: String) -> String {
        var parts = [result["message"] as? String ?? fallback]
        if let diagnostic = result["diagnostic"] as? String, !diagnostic.isEmpty { parts.append(diagnostic) }
        else if let error = result["error"] as? String, !error.isEmpty { parts.append(error) }
        return parts.joined(separator: "\n")
    }

    func projectCommandReady() -> Bool {
        guard stateReady else { projectMessage = "L’état Reprise n’est pas prêt."; return false }
        guard !setupBusy else { projectMessage = "Une commande de préparation est déjà en cours."; return false }
        if let runtimeError { projectMessage = runtimeError; return false }
        return true
    }

    func loadAppClones() {
        let path = ("~/Library/Application Support/Reprise/app-clones.json" as NSString).expandingTildeInPath
        guard let data = FileManager.default.contents(atPath: path),
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let clones = root["clones"] as? [String: [String: Any]] else {
            appClones = []
            appClonesMessage = "Manifeste absent — créez un clone avec la CLI gérée (app_clones.py apply)."
            return
        }
        appClones = clones.keys.sorted().map { name in
            var row = clones[name] ?? [:]
            row["name"] = name
            return row
        }
        appClonesMessage = appClones.count == 1 ? "1 clone géré." : "\(appClones.count) clones gérés."
    }

    func refreshProjects(select projectID: String? = nil, completion: (() -> Void)? = nil) {
        guard projectCommandReady() else { return }
        setupCommand(["project-list"]) { result in
            guard result["status"] as? String == "ok",
                  let rows = result["projects"] as? [[String: Any]] else {
                self.projectMessage = self.projectResultMessage(result, fallback: "Impossible de charger les projets.")
                completion?()
                return
            }
            self.projects = rows
            if let projectID, rows.contains(where: { $0["id"] as? String == projectID }) {
                self.selectProject(projectID)
            } else if !self.selectedProjectID.isEmpty,
                      !rows.contains(where: { $0["id"] as? String == self.selectedProjectID }) {
                self.selectProject("")
            }
            self.projectMessage = rows.isEmpty ? "Aucun projet enregistré." : (rows.count == 1 ? "1 projet chargé." : "\(rows.count) projets chargés.")
            completion?()
        }
    }

    func selectProject(_ projectID: String) {
        selectedProjectID = projectID
        projectWorkspaceDraft = ""
        invalidateClaudeInbox()
        guard let project = projects.first(where: { $0["id"] as? String == projectID }) else {
            projectRenameDraft = ""
            integrationProject = ""
            claudeIntegrationProject = ""
            antigravityIntegrationProjectRoot = ""
            antigravityIntegrationWorkspace = ""
            invalidateIntegrationPlan()
            invalidateClaudeIntegrationPlan()
            invalidateAntigravityIntegrationPlan()
            return
        }
        projectRenameDraft = project["name"] as? String ?? ""
        let workspaces = project["workspaces"] as? [String: String] ?? [:]
        integrationProject = workspaces["harness"] ?? ""
        claudeIntegrationProject = workspaces["claude"] ?? ""
        antigravityIntegrationProjectRoot = project["source_repository"] as? String
            ?? project["root_path"] as? String ?? workspaces["harness"] ?? ""
        if antigravityIntegrationWorkspace.isEmpty {
            antigravityIntegrationWorkspace = workspaces["harness"] ?? project["root_path"] as? String ?? ""
        }
        invalidateIntegrationPlan()
        invalidateClaudeIntegrationPlan()
        invalidateAntigravityIntegrationPlan()
    }

    func chooseProjectDirectory(_ target: String) {
        guard stateReady, !setupBusy else { return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        let selection = target == "root" ? "Choisissez le dossier racine du projet." :
            target == "source" ? "Choisissez le dépôt Git source." : "Choisissez le workspace existant à associer."
        panel.message = selection + " Le dossier peut être synchronisé avec iCloud ; rendez-le disponible localement. Reprise ne vérifie pas son état iCloud."
        if panel.runModal() == .OK, let url = panel.url {
            switch target {
            case "root": projectRootDraft = url.path
            case "source": projectSourceDraft = url.path
            default: projectWorkspaceDraft = url.path
            }
        }
    }

    func createProject() {
        guard projectCommandReady() else { return }
        guard !projectNameDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              !projectRootDraft.isEmpty, !projectSourceDraft.isEmpty else {
            projectMessage = "Indiquez un nom, un dossier racine et un dépôt source existants."
            return
        }
        setupCommand(["project-create", "--name", projectNameDraft, "--root", projectRootDraft,
                      "--source", projectSourceDraft]) { result in
            guard result["status"] as? String == "ok", let project = result["project"] as? [String: Any],
                  let projectID = project["id"] as? String else {
                self.projectMessage = self.projectResultMessage(result, fallback: "Création du projet impossible.")
                return
            }
            self.projectRootDraft = ""
            self.projectSourceDraft = ""
            self.projectNameDraft = ""
            self.projects.removeAll { $0["id"] as? String == projectID }
            self.projects.append(project)
            self.projectMessage = self.projectResultMessage(result, fallback: "Projet créé.")
            self.selectProject(projectID)
        }
    }

    func renameProject() {
        guard projectCommandReady(), !selectedProjectID.isEmpty else { return }
        setupCommand(["project-rename", "--project-id", selectedProjectID, "--name", projectRenameDraft]) { result in
            guard result["status"] as? String == "ok", let project = result["project"] as? [String: Any] else {
                self.projectMessage = self.projectResultMessage(result, fallback: "Renommage du projet impossible.")
                return
            }
            self.projects.removeAll { $0["id"] as? String == self.selectedProjectID }
            self.projects.append(project)
            self.projectMessage = self.projectResultMessage(result, fallback: "Projet renommé.")
        }
    }

    func associateProjectWorkspace() {
        guard projectCommandReady(), !selectedProjectID.isEmpty else { return }
        guard !projectWorkspaceDraft.isEmpty else {
            projectMessage = "Choisissez un dossier de workspace existant."
            return
        }
        setupCommand(["project-associate", "--project-id", selectedProjectID, "--harness", projectWorkspaceHarness,
                      "--workspace", projectWorkspaceDraft]) { result in
            guard result["status"] as? String == "ok", let project = result["project"] as? [String: Any] else {
                self.projectMessage = self.projectResultMessage(result, fallback: "Association du workspace impossible.")
                return
            }
            self.projects.removeAll { $0["id"] as? String == self.selectedProjectID }
            self.projects.append(project)
            self.projectWorkspaceDraft = ""
            self.projectMessage = self.projectResultMessage(result, fallback: "Workspace associé.")
            self.selectProject(self.selectedProjectID)
        }
    }
}

struct Integrations: View {
    @ObservedObject var app: App
    var hasProfile: Bool { !app.integrationProfile.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    // #576 : niveaux de preuve des fiches, lus sur les résultats existants ; « Inconnu » tant
    // qu'aucune inspection ne l'a établi, jamais un vert supposé.
    var harnessProof: (available: ProofBadge, configured: ProofBadge, verified: ProofBadge) {
        let verification = app.integrationVerification
        let levels = verification?["levels"] as? [String: Any] ?? [:]
        // Profils relevés par l'inspection (integration-inspect), pas le champ saisi.
        let available = app.integrationProfiles.isEmpty ? ProofBadge.unknown : ProofBadge(label: "Disponible", tone: .ok)
        let configured: ProofBadge = verification == nil ? .unknown
            : levels["configuration_written"] as? Bool == true ? ProofBadge(label: "Configuré", tone: .ok)
            : ProofBadge(label: "Non confirmé", tone: .attention)
        let verified: ProofBadge = verification?["status"] as? String != "verified" ? ProofBadge(label: "Non vérifié", tone: .neutral)
            : verification?["update_required"] as? Bool == true ? ProofBadge(label: "Mise à jour requise", tone: .attention)
            : ProofBadge(label: "Vérifié", tone: .ok)
        return (available, configured, verified)
    }
    var codexProof: (available: ProofBadge, configured: ProofBadge, verified: ProofBadge) {
        // codex-integration-inspect ne détecte pas l'app Codex : « Disponible » reste inconnu.
        // Configuré : entrées relevées dans config.toml. Vérifié : codex-integration-verify
        // (configuration_written + ok, sans champ status).
        let result = app.codexIntegrationResult
        let configured: ProofBadge
        if let entries = result["entries"] as? [[String: Any]], !entries.isEmpty {
            let count = entries.filter { $0["configured"] as? Bool == true }.count
            configured = count == entries.count ? ProofBadge(label: "Configuré", tone: .ok)
                : count == 0 ? ProofBadge(label: "Non installé", tone: .neutral)
                : ProofBadge(label: "Partiel", tone: .attention)
        } else if let written = result["configuration_written"] as? Bool {
            configured = written ? ProofBadge(label: "Configuré", tone: .ok) : ProofBadge(label: "Non confirmé", tone: .attention)
        } else {
            configured = .unknown
        }
        let verified: ProofBadge = result["ok"] as? Bool == true && result["configuration_written"] as? Bool == true
            ? ProofBadge(label: "Conforme (local)", tone: .ok)
            : result["ok"] as? Bool == false ? ProofBadge(label: "Échec", tone: .problem) : ProofBadge(label: "Non vérifié", tone: .neutral)
        return (.unknown, configured, verified)
    }
    var claudeProof: (available: ProofBadge, configured: ProofBadge, verified: ProofBadge) {
        let result = app.claudeIntegrationResult
        let status = result["status"] as? String ?? ""
        // config_exists : fichier de configuration de Claude Desktop relevé par l'inspection.
        let available: ProofBadge = result["config_exists"] as? Bool == true ? ProofBadge(label: "Disponible", tone: .ok)
            : result["config_exists"] as? Bool == false ? ProofBadge(label: "Configuration absente", tone: .neutral) : .unknown
        let configured: ProofBadge
        if status == "completed" {
            configured = result["action"] as? String == "remove" ? ProofBadge(label: "Retiré", tone: .neutral) : ProofBadge(label: "Configuré", tone: .ok)
        } else if status == "inspected" {
            configured = result["managed"] as? Bool == true ? ProofBadge(label: "Configuré", tone: .ok) : ProofBadge(label: "Non installé", tone: .neutral)
        } else {
            configured = .unknown
        }
        let verified = status == "verified" ? ProofBadge(label: "Vérifié", tone: .ok) : ProofBadge(label: "Non vérifié", tone: .neutral)
        return (available, configured, verified)
    }
    func path(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 3) { Text(label).font(.caption).foregroundStyle(.secondary); Text(value.isEmpty ? "Non choisi" : value).textSelection(.enabled) }
    }
    func planDetail(_ value: Any) -> String {
        if let text = value as? String { return text }
        guard JSONSerialization.isValidJSONObject(value), let data = try? JSONSerialization.data(withJSONObject: value, options: [.prettyPrinted, .sortedKeys]), let text = String(data: data, encoding: .utf8) else { return String(describing: value) }
        return text
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            GroupBox("Projets et workspaces") {
                VStack(alignment: .leading, spacing: 10) {
                    HStack {
                        Picker("Projet", selection: $app.selectedProjectID) {
                            Text("Choisir un projet…").tag("")
                            ForEach(app.projects.indices, id: \.self) { index in
                                let project = app.projects[index]
                                Text(project["name"] as? String ?? "Projet sans nom")
                                    .tag(project["id"] as? String ?? "")
                            }
                        }
                        Button("Actualiser") { app.refreshProjects() }
                    }
                    if let project = app.selectedProject {
                        path("Identité stable", project["id"] as? String ?? "")
                        path("Racine choisie", project["root_path"] as? String ?? "")
                        path("Dépôt source", project["source_repository"] as? String ?? "")
                        HStack {
                            TextField("Nom du projet", text: $app.projectRenameDraft)
                            Button("Renommer") { app.renameProject() }
                                .disabled(app.projectRenameDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        }
                        let workspaces = project["workspaces"] as? [String: String] ?? [:]
                        path("Workspace Codex", workspaces["codex"] ?? "")
                        path("Workspace Harness", workspaces["harness"] ?? "")
                        path("Workspace Claude", workspaces["claude"] ?? "")
                        HStack {
                            Picker("Associer pour", selection: $app.projectWorkspaceHarness) {
                                Text("Codex").tag("codex")
                                Text("Harness").tag("harness")
                                Text("Claude").tag("claude")
                            }
                            Button("Choisir un dossier existant…") { app.chooseProjectDirectory("workspace") }
                        }
                        path("Workspace à associer", app.projectWorkspaceDraft)
                        Button("Associer le workspace") { app.associateProjectWorkspace() }
                            .disabled(app.projectWorkspaceDraft.isEmpty)
                        Text("Une association déjà renseignée n’est pas remplacée automatiquement ; une autre destination sera refusée par le registre.")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    Divider()
                    Text("Créer un projet")
                        .font(.headline)
                    TextField("Nom du projet", text: $app.projectNameDraft)
                    HStack {
                        Button("Choisir la racine…") { app.chooseProjectDirectory("root") }
                        Text(app.projectRootDraft.isEmpty ? "Racine non choisie" : app.projectRootDraft)
                            .font(.caption).textSelection(.enabled)
                    }
                    HStack {
                        Button("Choisir le dépôt source…") { app.chooseProjectDirectory("source") }
                        Text(app.projectSourceDraft.isEmpty ? "Dépôt source non choisi" : app.projectSourceDraft)
                            .font(.caption).textSelection(.enabled)
                    }
                    Button("Créer le projet") { app.createProject() }
                        .disabled(app.projectNameDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ||
                                  app.projectRootDraft.isEmpty || app.projectSourceDraft.isEmpty)
                    Text(app.projectMessage).font(.caption).textSelection(.enabled)
                    Text("Le dossier choisi peut être synchronisé avec iCloud. Rendez-le disponible localement avant de créer le projet ou d’associer un workspace. Cette interface ne vérifie pas son état iCloud.")
                        .font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                }.padding(6)
            }
            Color.clear.frame(height: 0).id("cfg-connectors")
            VStack(alignment: .leading, spacing: 4) {
                Text("Connecteurs").font(.title2.weight(.semibold))
                    .background(LaunchScrollAnchor(name: "connectors"))
                Text("Pour chacun : Vérifier, puis Installer… (plan exact et accord) ou Retirer….")
                    .font(.callout).foregroundStyle(.secondary)
            }.padding(.top, 8)
            Color.clear.frame(height: 0).id("cfg-connector-harness")
            SettingsCard(title: "Connecteur Harness",
                         status: hasProfile ? "Profil : " + app.integrationProfile : "Aucun profil",
                         ok: hasProfile) {
                ConnectorProofRow(connector: "Harness", available: harnessProof.available, configured: harnessProof.configured,
                                  loaded: .unobserved, verified: harnessProof.verified)
                Divider()
                HStack {
                    path("Dossier Harness", app.integrationHome)
                    Spacer()
                    Button("Choisir le dossier…") { app.chooseIntegrationDirectory(project: false) }
                }
                HStack(spacing: 10) {
                    TextField("Profil Harness", text: $app.integrationProfile).frame(maxWidth: 260)
                    if !app.integrationProfiles.isEmpty {
                        Picker("Profils détectés", selection: $app.integrationProfile) {
                            ForEach(app.integrationProfiles, id: \.self) { profile in Text(profile).tag(profile) }
                        }.labelsHidden().frame(maxWidth: 220)
                    }
                    Spacer()
                }
                SettingsHint(
                    text: "Reprise lit ce dossier pour connaître votre configuration ; elle ne l’applique pas.",
                    detail: "L’inspection n’écrit rien et ne lance aucune inférence. Elle relève les profils présents, les outils déjà exposés et le dernier plan éventuellement en attente.")
                // #496 : réglages de l'ex-carte « Délégation vers un expert externe », cochés par défaut.
                Toggle("Reprendre après une limite de tokens de sortie (2 fois au plus)", isOn: $app.integrationOutputResume)
                if app.integrationOutputResume {
                    TextField("Projet de reprise (vide : projet du connecteur)", text: $app.integrationOutputResumeProject)
                }
                Toggle("Forcer un effort de raisonnement bas pour asi1", isOn: $app.integrationAsi1Effort)
                HStack(spacing: 10) {
                    Text("Rôle de l’agent").font(.callout)
                    Picker("Rôle de l’agent", selection: $app.integrationAgentRole) {
                        Text("Standard").tag("standard")
                        Text("Coordinateur").tag("coordinator")
                    }.labelsHidden().frame(maxWidth: 200)
                    Spacer()
                }
                HStack(spacing: 10) {
                    Text("Accès reprise-gh").font(.callout)
                    Picker("Accès reprise-gh", selection: $app.integrationGhAccess) {
                        Text("Désactivé (off)").tag("off")
                        Text("Lecture seule (read)").tag("read")
                        Text("Lecture et écriture (write)").tag("write")
                    }.labelsHidden().frame(maxWidth: 230)
                    Spacer()
                }
                Text("Acteur « dsh-\(app.integrationProfile.isEmpty ? "<profil>" : app.integrationProfile) » ; en écriture, son jeton est émis à l’application du plan. Installé : \(app.integrationGhAccessInstalled).")
                    .font(.caption).foregroundStyle(.secondary)
                if let verification = app.integrationVerification,
                   verification["status"] as? String == "verified" {
                    let missing = verification["missing_delegation_tools"] as? [String] ?? []
                    SettingsHint(
                        text: verification["update_required"] as? Bool == true ? "Outils de délégation : mise à jour nécessaire" : "Outils de délégation exposés",
                        detail: missing.isEmpty ? "Aucun outil manquant. Rechargez le profil dans Harness après application." : "Outils manquants : " + missing.joined(separator: ", "),
                        detailLabel: "Contrôle")
                }
                if let plan = app.integrationPlan, app.harnessPlanReady {
                    Divider()
                    HStack(spacing: 24) {
                        path("Action", plan["action"] as? String ?? "")
                        path("Profil", plan["profile"] as? String ?? "")
                    }
                    path("Projet du plan", plan["project"] as? String ?? "inconnu")
                    path("Dossier de configuration", plan["home"] as? String ?? "inconnu")
                    if app.integrationPlanRecovered {
                        Text("Plan durable retrouvé après interruption : examinez chaque modification et autorisez de nouveau son application.")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    Text("Rôle : " + ((plan["agent_role"] as? String == "coordinator") ? "Coordinateur" : "Standard"))
                    SettingsHint(
                        text: "Les modifications ci-dessous sont exactes et réversibles.",
                        detail: planDetail((plan["changes"] as? [[String: Any]] ?? [])), detailLabel: "Fichiers avant / après")
                    if let project = plan["output_resume_project"] as? String { path("Projet de reprise", project) }
                    Text("Reprise après limite de sortie : " + ((plan["output_resume"] as? Bool == true) ? "autorisée" : "désactivée"))
                    Text("Effort ASI1 bas : " + ((plan["asi1_effort"] as? Bool == true) ? "installé" : "non installé"))
                    Text("Délégation : " + ((plan["delegate"] as? Bool == true) ? "les outils d’action seront exposés" : "observation seule, aucun outil d’action"))
                    if let gh = plan["gh"] as? [String: Any] {
                        let token = (plan["gh_token"] as? [String: Any])?["action"] as? String ?? "none"
                        let tokenLabel = ["issue": "émis à l’application", "reuse": "réutilisé", "revoke": "révoqué", "none": "aucun"][token] ?? token
                        Text("Accès reprise-gh : \(gh["access"] as? String ?? "off") · acteur \(gh["actor"] as? String ?? "?") · jeton \(tokenLabel)"
                             + ((gh["reason"] as? String).map { " · repli : " + $0 } ?? ""))
                    }
                    if let release = plan["release"], let state = plan["state"] {
                        SettingsHint(text: "Version et état utilisés par le connecteur.",
                                     detail: planDetail(release) + "\n\n" + planDetail(state), detailLabel: "Détail technique")
                    }
                    Text("Empreinte du plan : " + (plan["fingerprint"] as? String ?? "indisponible")).font(.caption)
                    ConfirmApply(title: ConfirmApply.changesTitle(plan), heading: "Appliquer ce plan au profil " + (plan["profile"] as? String ?? app.integrationProfile) + " ?",
                                 detail: planDetail((plan["changes"] as? [[String: Any]] ?? [])), disabled: !app.harnessPlanReady) {
                        app.integrationAcknowledged = true
                        app.applyIntegration()
                    }
                }
                if let result = app.integrationResult {
                    if let backup = result["backup"] as? String { path("Sauvegarde", backup) }
                    ForEach(result["backups"] as? [String] ?? [], id: \.self) { path("Sauvegarde", $0) }
                }
                if let verification = app.integrationVerification {
                    let levels = verification["levels"] as? [String: Any] ?? [:]
                    SettingsHint(
                        text: "Ce qui est prouvé, et ce qui reste à confirmer.",
                        detail: [
                            "Configuration écrite : " + ((levels["configuration_written"] as? Bool == true) ? "vérifiée" : "non confirmée"),
                            "Intégration chargée par Harness : inconnue",
                            "Outils découverts par le client : inconnu",
                            "Échange confirmé avec le client : inconnu",
                            (verification["bridge_tools"] as? [String]).map { "Outils annoncés : " + $0.joined(separator: ", ") } ?? "",
                            (verification["gh"] as? [String: Any]).map { gh in
                                "reprise-gh : accès \(gh["access"] as? String ?? "off"), effectif \(gh["effective_access"] as? String ?? gh["access"] as? String ?? "off"), jeton \(gh["auth"] as? String ?? "absent")"
                                    + ((gh["token_id"] as? String).map { " (ID \($0))" } ?? "")
                                    + (gh["residual_token_file"] as? Bool == true ? ", jeton résiduel" : "")
                            } ?? "",
                            "Le test de version ne prouve pas le chargement par Harness ni un échange depuis le client. Le profil complet et ses surcharges restent à valider dans Harness."
                        ].filter { !$0.isEmpty }.joined(separator: "\n"),
                        detailLabel: "Bornes de preuve")
                }
                // #496/#576 : barre d'actions commune à tous les connecteurs, en bas de fiche.
                ConnectorActions(verify: { app.inspectIntegration { if hasProfile { app.verifyIntegration() } } },
                                 install: { app.previewIntegration(action: "install") },
                                 remove: { app.previewIntegration(action: "remove") },
                                 installDisabled: !hasProfile || app.integrationProject.isEmpty,
                                 removeDisabled: !hasProfile || app.integrationProject.isEmpty)
            }
            Color.clear.frame(height: 0).id("cfg-connector-codex")
            SettingsCard(title: "Connecteur Codex",
                         summary: "Entrées MCP reprise-harness ; projets et autorisations intacts.",
                         status: codexProof.verified.tone == .ok ? "Conforme · chargement inconnu" : "Chargement client inconnu",
                         ok: codexProof.verified.tone == .ok) {
                ConnectorProofRow(connector: "Codex", available: codexProof.available, configured: codexProof.configured,
                                  loaded: .unobserved, verified: codexProof.verified)
                Divider()
                SettingsHint(text: "La configuration locale peut être vérifiée ; son chargement par Codex reste inconnu.",
                             detail: "La mise à jour conserve les projets et autorisations des entrées reconnues. Elle ne recharge ni ne redémarre Codex. En cas de réponse perdue, vérifiez l’état avant toute nouvelle opération.")
                Toggle("Mettre à jour reprise-harness", isOn: $app.codexIntegrationHarness)
                if !app.codexIntegrationOperations.isEmpty {
                    Picker("Opération enregistrée", selection: $app.codexIntegrationOperationID) {
                        Text("Choisir une opération…").tag("")
                        ForEach(app.codexIntegrationOperations.indices, id: \.self) { index in
                            let operation = app.codexIntegrationOperations[index]
                            let identifier = operation["id"] as? String ?? ""
                            let status = operation["status"] as? String ?? "indeterminate"
                            Text(identifier + " · " + (status == "recorded" ? "reçu enregistré" : "état indéterminé"))
                                .tag(identifier)
                        }
                    }
                    Button("Vérifier l’opération enregistrée") { app.verifyCodexIntegrationOperation() }
                        .disabled(app.codexIntegrationOperationID.isEmpty)
                    SettingsHint(text: "La conformité actuelle ne prouve pas qu’une opération indéterminée a écrit la configuration.")
                }
                if let plan = app.codexIntegrationPlan {
                    let target = plan["target"] as? String ?? "Cible non disponible"
                    path("Release cible", target)
                    path("Identité de la release", URL(fileURLWithPath: target).lastPathComponent)
                    SettingsHint(text: "Vérifiez les entrées et chemins avant application.", detail: planDetail(plan), detailLabel: "Plan exact")
                    ConfirmApply(title: ConfirmApply.changesTitle(plan), heading: "Appliquer ce plan à Codex ?",
                                 detail: planDetail(plan)) {
                        app.codexIntegrationAcknowledged = true
                        app.applyCodexIntegration()
                    }
                }
                if let operationStatus = app.codexIntegrationResult["operation_status"] as? String {
                    let proof = operationStatus == "recorded" ? "Reçu de l’opération enregistré." : "Opération indéterminée : écriture non attribuée."
                    let current = app.codexIntegrationResult["configuration_written"] as? Bool == true ? " Configuration actuelle conforme." : " Configuration actuelle non confirmée."
                    Text(proof + current).font(.caption)
                }
                if !app.codexIntegrationResult.isEmpty {
                    SettingsHint(text: app.codexIntegrationResult["message"] as? String ?? "Résultat local ; chargement client inconnu.",
                                 detail: planDetail(app.codexIntegrationResult), detailLabel: "Réponse complète")
                }
                // Pas de « Retirer… » : le connecteur Codex n'a pas d'opération de retrait.
                ConnectorActions(verify: { app.inspectCodexIntegration { if app.codexIntegrationVerificationPlan != nil { app.verifyCodexIntegration() } } },
                                 install: { app.previewCodexIntegration() },
                                 installDisabled: app.codexIntegrationEntries.isEmpty)
            }
            Color.clear.frame(height: 0).id("cfg-connector-claude-desktop")
            SettingsCard(title: "Connecteur Claude Desktop",
                         status: app.claudeIntegrationResult["status"] as? String == "verified" ? "Release vérifiée" :
                             app.claudeIntegrationResult["status"] as? String == "completed" ?
                                 ((app.claudeIntegrationResult["action"] as? String == "remove") ? "Retrait appliqué" : "Plan appliqué") :
                             app.claudeIntegrationResult["status"] as? String == "inspected" ? "Inspection relancée" : "État inconnu",
                         ok: ["completed", "verified", "inspected"].contains(app.claudeIntegrationResult["status"] as? String ?? "")) {
                ConnectorProofRow(connector: "Claude Desktop", available: claudeProof.available, configured: claudeProof.configured,
                                  loaded: .unobserved, verified: claudeProof.verified)
                Divider()
                HStack {
                    path("Workspace Claude du projet sélectionné", app.claudeIntegrationProject)
                }
                // #496 : remplace la carte « Reprise après quota Claude Desktop » (cochée par défaut).
                Toggle("Reprendre le chat après le renouvellement du quota", isOn: Binding(
                    get: { app.claudeQuotaState["enabled"] as? Bool ?? true },
                    set: { app.configureClaudeQuota($0) }))
                    .onAppear { app.refreshClaudeQuota() }
                SettingsHint(
                    text: "Les autorisations se donnent dans Claude, pas ici.",
                    detail: "Un seul connecteur suffit : il reçoit les tâches, rend les résultats et demande une expertise aux autres harness configurés. L’exécution Python est incluse ; aucun Python système n’est requis. Dans Claude, autorisez les outils du connecteur reprise-harness. Reprise ne peut pas accorder ces autorisations à votre place et n’arrête pas Claude : la nouvelle configuration y est chargée après un rechargement. Une vérification de version ne prouve pas le chargement dans Claude ; le déclenchement Quick Apply reste une capacité distincte.",
                    detailLabel: "Autorisations et limites")
                Toggle("Remplacer le connecteur Reprise déjà reconnu (sauvegardé)", isOn: $app.claudeReplaceProbe)
                SettingsHint(text: "Le connecteur expose toujours await_task et claim_next, en plus de get_task, submit_result et get_result.")
                if let plan = app.claudeIntegrationPlan {
                    SettingsHint(text: "Un plan est prêt ; il attend votre accord.",
                                 detail: planDetail(plan), detailLabel: "Plan exact du connecteur")
                    if plan["action"] as? String == "remove" {
                        Text("Aperçu : l’entrée gérée sera retirée.").font(.caption)
                    }
                    ConfirmApply(title: ConfirmApply.changesTitle(plan), heading: "Appliquer ce plan au connecteur Claude ?",
                                 detail: planDetail(plan), note: "Projet : " + app.claudeIntegrationProject) {
                        app.claudeIntegrationAcknowledged = true
                        app.applyClaudeIntegration()
                    }
                }
                if app.claudeIntegrationResult["status"] as? String == "completed" {
                    let changed = app.claudeIntegrationResult["changed"] as? Bool == true
                    let action = app.claudeIntegrationResult["action"] as? String ?? "install"
                    if action == "remove" {
                        SettingsHint(text: changed ? "Connecteur retiré de la configuration locale." : "Le connecteur était déjà retiré.",
                                     detail: "Chargement par Claude Desktop : non observé.",
                                     detailLabel: "Dernier résultat")
                    } else {
                        SettingsHint(text: changed ? "Configuration locale écrite."
                                                   : "Configuration locale déjà conforme ; aucune écriture.",
                                     detail: "Ce résultat concerne le dernier plan appliqué. Chargement par Claude Desktop : non observé ; recharger Claude et vérifier l’outil dans le client.",
                                     detailLabel: "Dernier résultat")
                    }
                } else if app.claudeIntegrationResult["status"] as? String == "verified" {
                    SettingsHint(text: "Vérification locale : outils du connecteur complets dans la release testée.",
                                 detail: "La release a répondu à initialize/tools/list sans inférence. Chargement par Claude Desktop : non observé ; recharger Claude et vérifier l’outil dans le client.",
                                 detailLabel: "Dernière vérification")
                } else if app.claudeIntegrationResult["status"] as? String == "inspected" {
                    if app.claudeIntegrationResult["managed"] as? Bool == true {
                        let retired = app.claudeIntegrationResult["retired_options"] as? [String] ?? []
                        SettingsHint(text: retired.isEmpty ? "Connecteur géré à jour."
                                                           : "Connecteur installé avant la mise à jour : préparez un nouveau plan pour retirer " + retired.joined(separator: ", ") + ".",
                                     detail: "Inspection de la configuration locale ; chargement par Claude Desktop non observé.",
                                     detailLabel: "Dernière inspection")
                    } else {
                        SettingsHint(text: "Aucun connecteur géré actif.",
                                     detailLabel: "Dernière inspection")
                    }
                }
                if !app.claudeIntegrationResult.isEmpty {
                    SettingsHint(text: app.claudeIntegrationResult["message"] as? String ?? "Dernier résultat du connecteur.",
                                 detail: planDetail(app.claudeIntegrationResult), detailLabel: "Réponse complète")
                }
                ConnectorActions(verify: { app.inspectClaudeIntegration { if !app.claudeIntegrationProject.isEmpty { app.verifyClaudeIntegration() } } },
                                 install: { app.previewClaudeIntegration("install") },
                                 remove: { app.previewClaudeIntegration("remove") },
                                 installDisabled: app.claudeIntegrationProject.isEmpty,
                                 removeDisabled: app.claudeIntegrationProject.isEmpty)
            }.disabled(app.setupBusy)
            // #576 : la collecte des résultats n'est pas une étape du connecteur ; carte à part.
            SettingsCard(title: "Résultats rendus par Claude",
                         summary: "Tâches du projet sélectionné, lues dans le registre du socket du connecteur.") {
                SettingsHint(
                    text: "La collecte lit le registre du socket déjà actif ; elle ne démarre ni service ni client Claude.",
                    detail: "Reprise compare le projet sélectionné et l’empreinte d’état du socket au manifeste géré avant chaque opération. Cela vérifie le rattachement local, pas le chargement du connecteur dans Claude.",
                    detailLabel: "Portée et preuve")
                Button("Actualiser les tâches du projet") { app.refreshClaudeInbox() }
                    .disabled(app.setupBusy || app.claudeIntegrationProject.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                if !app.claudeInboxTasks.isEmpty {
                    Picker("Tâche", selection: Binding(
                        get: { app.claudeInboxSelection },
                        set: { value in
                            guard value != app.claudeInboxSelection else { return }
                            app.claudeInboxSelection = value
                            app.invalidateClaudeInboxSelection()
                        })) {
                        Text("Choisir une tâche…").tag("")
                        ForEach(Array(app.claudeInboxTasks.enumerated()), id: \.offset) { entry in
                            ClaudeInboxTaskOption(task: entry.element)
                        }
                    }
                    Button("Lire intégralement et vérifier") { app.readClaudeInboxResult() }
                        .disabled(app.setupBusy || app.claudeInboxSelection.isEmpty ||
                                  !app.claudeInboxTasks.contains(where: {
                                      $0["request_key"] as? String == app.claudeInboxSelection && $0["result_available"] as? Bool == true
                                  }))
                }
                Text(app.claudeInboxStatus).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                if app.claudeInboxResultProject == app.claudeIntegrationProject.trimmingCharacters(in: .whitespacesAndNewlines),
                   app.claudeInboxResultSelection == app.claudeInboxSelection,
                   let answer = app.claudeInboxResult["answer"] as? String,
                   let sha = app.claudeInboxResult["result_sha256"] as? String,
                   let length = app.claudeInboxResult["total_length"] as? Int {
                    Text("Résultat complet · \(length) caractères dans la représentation vérifiée")
                        .font(.caption).foregroundStyle(.secondary)
                    Text("SHA-256 : " + sha).font(.caption.monospaced()).textSelection(.enabled)
                    ScrollView {
                        Text(answer).textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .frame(maxHeight: 260)
                    .padding(8)
                    .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 8))
                    if app.claudeInboxResult["acknowledged"] as? Bool == true {
                        SettingsHint(text: "Ce résultat a été acquitté.")
                    } else {
                        Button("Marquer comme lu") { app.acknowledgeClaudeInboxResult() }
                            .disabled(app.setupBusy)
                    }
                }
            }.disabled(app.setupBusy)
            Color.clear.frame(height: 0).id("cfg-connector-antigravity")
            AntigravityConnectorCard(app: app)
                .background(LaunchScrollAnchor(name: "antigravity"))
                .task(id: "\(app.stateReady)-\(app.setupBusy)") {
                    // #542 : constat lecture seule à l'affichage (et dès que l'état est prêt),
                    // pour montrer une migration requise sans clic.
                    if app.antigravityIntegrationResult.isEmpty { app.inspectAntigravityIntegration() }
                }
            SettingsCard(title: "Clé Artificial Analysis",
                         status: app.aaNote.contains("empreinte") ? "Enregistrée" : "Non vérifiée",
                         ok: app.aaNote.contains("empreinte")) {
                HStack {
                    SecureField("Clé (masquée)", text: $app.aaKey)
                    Button("Enregistrer") { app.saveAAKey() }.disabled(app.setupBusy || app.aaKey.trimmingCharacters(in: .whitespaces).isEmpty)
                }
                if !app.aaNote.isEmpty { Text(app.aaNote).font(.caption).foregroundStyle(.secondary).textSelection(.enabled) }
                SettingsHint(
                    text: "Écrite hors dépôt, permissions 0600, sauvegarde avant écrasement.",
                    detail: "Emplacement : REPRISE_SUPPORT/credentials/artificial-analysis.key. La clé est vérifiée par empreinte SHA-256 et n’est jamais affichée ni journalisée.")
            }
            Color.clear.frame(height: 0).id("cfg-scheduler")
            SchedulerService(app: app)

            if app.setupBusy { InlineStatus(busy: true, message: "Opération en cours…") }
        }
        .disabled(app.setupBusy || !app.stateReady)
        .onChange(of: app.codexIntegrationHarness) { _, _ in app.invalidateCodexIntegrationPlan() }
        .onChange(of: app.integrationHome) { _, _ in app.invalidateIntegrationPlan() }
        .onChange(of: app.integrationProject) { _, _ in app.invalidateIntegrationPlan() }
        .onChange(of: app.integrationProfile) { _, _ in app.invalidateIntegrationPlan() }
        .onChange(of: app.integrationAsi1Effort) { _, _ in app.invalidateIntegrationPlan() }
        .onChange(of: app.integrationOutputResumeProject) { _, _ in app.invalidateIntegrationPlan() }
        .onChange(of: app.integrationOutputResume) { _, _ in app.invalidateIntegrationPlan() }
        .onChange(of: app.integrationAgentRole) { _, _ in app.invalidateIntegrationPlan() }
        .onChange(of: app.integrationGhAccess) { _, _ in app.invalidateIntegrationPlan() }
        .onChange(of: app.selectedProjectID) { _, projectID in app.selectProject(projectID) }
        .onChange(of: app.integrationProject) { _, _ in
            app.invalidateClaudeIntegrationPlan()
            app.invalidateClaudeInbox()
        }
        .onChange(of: app.claudeIntegrationProject) { _, _ in
            app.invalidateClaudeIntegrationPlan()
            app.invalidateClaudeInbox()
        }
        .onChange(of: app.claudeReplaceProbe) { _, _ in app.invalidateClaudeIntegrationPlan() }
        .onChange(of: app.antigravityIntegrationScope) { _, _ in
            app.invalidateAntigravityIntegrationPlan()
            app.inspectAntigravityIntegration()
        }
        .onChange(of: app.antigravityIntegrationWorkspace) { _, _ in app.invalidateAntigravityIntegrationPlan() }
        .onChange(of: app.antigravityIntegrationProjectRoot) { _, _ in app.invalidateAntigravityIntegrationPlan() }
        .onChange(of: app.antigravityGhAccess) { _, _ in app.invalidateAntigravityIntegrationPlan() }
        .onChange(of: app.antigravityAdoptExisting) { _, _ in app.invalidateAntigravityIntegrationPlan() }
    }
}

private struct AntigravityConnectorCard: View {
    @ObservedObject var app: App

    private var result: [String: Any] { app.antigravityIntegrationResult }
    private var status: String { result["status"] as? String ?? "" }
    private var surface: [String: Any] { result["surface"] as? [String: Any] ?? [:] }
    private var hasInspectedOrVerified: Bool {
        ["inspected", "verified", "completed"].contains(status)
    }

    // #542 : agy découvre nativement ~/.gemini/config/plugins/<plugin> ; plus d'entrée plugins.json.
    private var pluginDirDisplay: String {
        if let path = result["plugin_dir"] as? String, !path.isEmpty { return path }
        return "~/.gemini/config/plugins/reprise-harness"
    }

    private var legacy: [String: Any]? { result["legacy"] as? [String: Any] }

    private var migrationRequired: Bool {
        if result["migration_required"] as? Bool == true { return true }
        let findings = result["findings"] as? [String] ?? []
        return findings.contains { $0.hasPrefix("legacy_") }
    }

    private func operationLabel(_ op: String) -> String {
        switch op {
        case "write_plugin": return "publier le plugin dans ~/.gemini/config/plugins"
        case "remove_plugin": return "retirer le plugin"
        case "remove_legacy_entry": return "retirer l’ancienne entrée Reprise de plugins.json"
        case "remove_legacy_copy": return "supprimer l’ancienne copie du plugin"
        default: return op
        }
    }

    private var cardBadge: (label: String, ok: Bool) {
        if let v = app.antigravityIntegrationVerification, let at = app.antigravityCheckedAt {
            if v["ok"] as? Bool == true {
                return ("Vérifié · " + IntegrationDateTime.string(from: at), true)
            }
            return ("Anomalie", false)
        }
        switch status {
        case "completed":
            let action = result["action"] as? String ?? "install"
            return (action == "remove" ? "Retrait appliqué" : "Configuré · non vérifié", action == "remove")
        case "inspected":
            if migrationRequired { return ("Migration requise", false) }
            if result["managed"] as? Bool == true {
                let loaded = result["client_loaded"] as? String == "loaded"
                return (loaded ? "Configuré · chargé" : "Configuré", loaded)
            }
            return ("Non installé", false)
        case "refused":
            return ("Refusé", false)
        default:
            return ("État inconnu", false)
        }
    }

    private var availableBadge: (label: String, tone: StatusTone) {
        guard !surface.isEmpty || hasInspectedOrVerified else { return ("Inconnu", .neutral) }
        let appPresent = surface["app_present"] as? Bool == true
        let agyPresent = surface["agy_present"] as? Bool == true
        return (appPresent || agyPresent) ? ("Disponible", .ok) : ("Absent", .neutral)
    }

    private var configuredBadge: (label: String, tone: StatusTone) {
        guard hasInspectedOrVerified else { return ("Inconnu", .neutral) }
        if migrationRequired { return ("Ancienne installation ignorée par agy", .problem) }
        if result["managed"] as? Bool == true { return ("Configuré", .ok) }
        let pluginPresent = result["plugin_present"] as? Bool == true
        return pluginPresent ? ("Non géré", .attention) : ("Non installé", .neutral)
    }

    private var loadedBadge: (label: String, tone: StatusTone) {
        switch result["client_loaded"] as? String ?? "unknown" {
        case "loaded": return ("Client chargé", .ok)
        case "not_loaded": return ("Client non chargé", .attention)
        default: return ("État indéterminé", .neutral)
        }
    }

    private var verifiedBadge: (label: String, tone: StatusTone) {
        if let v = app.antigravityIntegrationVerification, let at = app.antigravityCheckedAt,
           v["ok"] as? Bool == true {
            return ("Vérifié · " + IntegrationDateTime.string(from: at), .ok)
        }
        if let v = app.antigravityIntegrationVerification, v["ok"] as? Bool == false {
            return ("Échec vérification", .problem)
        }
        return ("Non vérifié", .neutral)
    }

    private func planDetail(_ value: Any) -> String {
        if let text = value as? String { return text }
        guard JSONSerialization.isValidJSONObject(value),
              let data = try? JSONSerialization.data(withJSONObject: value, options: [.prettyPrinted, .sortedKeys]),
              let text = String(data: data, encoding: .utf8) else { return String(describing: value) }
        return text
    }

    private func planConfirmTitle(_ plan: [String: Any]) -> String {
        let ops = plan["operations"] as? [String] ?? []
        if ops.isEmpty { return "Appliquer le plan" }
        return ops.count == 1 ? "Appliquer 1 opération" : "Appliquer \(ops.count) opérations"
    }

    var body: some View {
        SettingsCard(
            title: "Connecteur Antigravity",
            summary: "Plugin Reprise découvert par agy ; droits reprise-gh et authentification séparés.",
            status: cardBadge.label,
            ok: cardBadge.ok
        ) {
            ConnectorProofRow(connector: "Antigravity",
                              available: ProofBadge(label: availableBadge.label, tone: availableBadge.tone),
                              configured: ProofBadge(label: configuredBadge.label, tone: configuredBadge.tone),
                              loaded: ProofBadge(label: loadedBadge.label, tone: loadedBadge.tone),
                              verified: ProofBadge(label: verifiedBadge.label, tone: verifiedBadge.tone))
            if hasInspectedOrVerified {
                let alive = result["daemon_alive"] as? Bool == true
                Text(alive
                     ? "Daemon hub Antigravity actif ; le chargement effectif du connecteur reste une preuve distincte."
                     : "Aucun daemon hub Antigravity détecté ; seule la configuration sur disque est inspectable.")
                    .font(.caption).foregroundStyle(.secondary)
            }

            Divider()

            VStack(alignment: .leading, spacing: 3) {
                Text("Dossier du plugin (découvert par agy)")
                    .font(.caption).foregroundStyle(.secondary)
                Text(pluginDirDisplay).font(.caption).textSelection(.enabled)
            }
            if migrationRequired {
                SettingsHint(
                    text: "Ancienne installation détectée : agy refuse un plugin situé hors du workspace. « Installer ou mettre à jour… » publie le plugin au bon endroit et retire l’ancienne entrée Reprise.",
                    detail: "Fichier concerné : \(legacy?["config_path"] as? String ?? "plugins.json"). Seule l’entrée Reprise est retirée ; les autres entrées et inherits sont conservés, avec une sauvegarde.",
                    detailLabel: "Migration (#542)"
                )
            }
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                VStack(alignment: .leading, spacing: 3) {
                    Text("Projet exposé au connecteur").font(.caption).foregroundStyle(.secondary)
                    Text(app.antigravityEffectiveProjectRoot.isEmpty ? "Non choisi" : app.antigravityEffectiveProjectRoot)
                        .font(.caption).textSelection(.enabled)
                }
                Spacer()
                Button("Choisir projet…") { app.chooseAntigravityDirectory(workspace: false) }
            }

            Divider()

            Grid(alignment: .leading, horizontalSpacing: 10, verticalSpacing: 8) {
                GridRow {
                    Text("Antigravity.app (Google OAuth)").font(.caption.weight(.medium))
                    let appPresent = surface["app_present"] as? Bool == true
                    StatusBadge(
                        label: surface.isEmpty ? "Non vérifiée" : (appPresent ? "Application détectée" : "Application absente"),
                        tone: surface.isEmpty ? .neutral : (appPresent ? .ok : .neutral),
                        context: "Antigravity.app"
                    )
                    Text("Quotas OAuth distincts (Lot 5)").font(.caption).foregroundStyle(.secondary)
                }
                GridRow {
                    Text("CLI agy · Google AI Studio").font(.caption.weight(.medium))
                    HStack(spacing: 6) {
                        StatusBadge(
                            label: surface["ai_studio_label"] as? String ?? "Gratuit · Non privé",
                            tone: .attention,
                            context: "Google AI Studio"
                        )
                        let agyPresent = surface["agy_present"] as? Bool == true
                        StatusBadge(
                            label: surface.isEmpty ? "Non vérifié" : (agyPresent ? "CLI détecté" : "CLI absent"),
                            tone: surface.isEmpty ? .neutral : (agyPresent ? .ok : .neutral),
                            context: "CLI agy"
                        )
                    }
                    let hasKey = surface["ai_studio_key_configured"] as? Bool == true
                    Text(surface.isEmpty
                         ? "Clé Google AI Studio : inconnue"
                         : (hasKey ? "Clé Google AI Studio présente (non affichée)" : "Clé Google AI Studio absente"))
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            HStack(spacing: 10) {
                SecureField("Clé Google AI Studio (masquée)", text: $app.agyKey).frame(maxWidth: 320)
                Button("Enregistrer") { app.saveAgyKey() }
                    .disabled(app.setupBusy || app.agyKey.trimmingCharacters(in: .whitespaces).isEmpty)
                Spacer()
                Button("Ouvrir agy dans ce projet") { app.openAgyInProject() }
                    .disabled(app.setupBusy || app.antigravityEffectiveProjectRoot.isEmpty)
            }
            SettingsHint(
                text: app.agyNote.isEmpty
                    ? "agy s’authentifie par clé Google AI Studio (pas OAuth) ; réglages de session propres au projet, sans chemin dans ~/.gemini."
                    : app.agyNote,
                detail: "La clé est conservée hors dépôt (Application Support/Reprise/credentials, 0600) et injectée seulement dans le processus agy lancé par Reprise. Les réglages du projet (modèle, fournisseur gemini) sont dans ~/.reprise/settings/agy et passés par --settings : ~/.gemini/antigravity-cli/settings.json et ~/.zshrc ne sont jamais modifiés (#552).",
                detailLabel: "Clé et réglages"
            )

            Divider()

            HStack(spacing: 10) {
                Text("Accès reprise-gh").font(.callout)
                Picker("Accès reprise-gh", selection: $app.antigravityGhAccess) {
                    Text("Désactivé (off)").tag("off")
                    Text("Lecture seule (read)").tag("read")
                    Text("Lecture et écriture (write)").tag("write")
                }.labelsHidden().frame(maxWidth: 230)
                Spacer()
            }
            Text("Acteur dédié « antigravity » ; en écriture, un jeton spécifique est émis uniquement lors de ConfirmApply.")
                .font(.caption).foregroundStyle(.secondary)
            if let gh = result["gh"] as? [String: Any] {
                HStack(spacing: 8) {
                    Text("Constat reprise-gh : \(gh["gh_access"] as? String ?? "off")")
                        .font(.caption).foregroundStyle(.secondary)
                    if let tokenId = gh["token_id"] as? String, !tokenId.isEmpty {
                        Text("· ID jeton : \(tokenId)").font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                    }
                    if gh["residual_token_file"] as? Bool == true {
                        StatusBadge(label: "Jeton résiduel", tone: .attention, context: "reprise-gh antigravity")
                    }
                }
            }

            if result["requires_consent"] as? String == "adopt_existing" || app.antigravityAdoptExisting {
                Toggle("Adopter un plugin déjà présent ou retirer une ancienne entrée modifiée (consentement explicite)",
                       isOn: $app.antigravityAdoptExisting)
            }

            if let plan = app.antigravityIntegrationPlan, app.antigravityPlanReady {
                Divider()
                SettingsHint(text: "Plan calculé en attente d’accord explicite.",
                             detail: planDetail(plan), detailLabel: "Plan exact")
                let ops = (plan["operations"] as? [String] ?? []).map(operationLabel).joined(separator: ", ")
                let filesSha = (plan["files_sha256"] as? String).map { String($0.prefix(12)) } ?? "aucun"
                let tokenAction = ((plan["gh_token"] as? [String: Any])?["action"] as? String) ?? "none"
                Text("Opérations : \(ops.isEmpty ? "aucun changement" : ops) · Droit gh : \((plan["gh"] as? [String: Any])?["access"] as? String ?? "off") (jeton : \(tokenAction))")
                    .font(.caption)
                if plan["claude_program"] != nil {
                    Text(plan["claude_workspace_write"] as? Bool == true
                         ? "Claude Code : expertise et implémentation (worktree de l’issue, sans shell ; jeton claude-code-worker requis)"
                         : "Claude Code : expertise seule")
                        .font(.caption)
                }
                Text("Empreintes : files \(filesSha) · plan \(String((plan["fingerprint"] as? String ?? "").prefix(16)))")
                    .font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                ConfirmApply(
                    title: planConfirmTitle(plan),
                    heading: "Appliquer ce plan au connecteur Antigravity ?",
                    detail: planDetail(plan),
                    note: "Plugin : \(plan["plugin_dir"] as? String ?? pluginDirDisplay)" + (((plan["legacy"] as? [String: Any])?["config_path"] as? String).map { " · migration de \($0)" } ?? ""),
                    disabled: !app.antigravityPlanReady
                ) {
                    app.antigravityIntegrationAcknowledged = true
                    app.applyAntigravityIntegration()
                }
            }

            let findings = result["findings"] as? [String] ?? []
            if status == "refused" || !findings.isEmpty {
                let errText = (result["message"] as? String)
                    ?? (findings.isEmpty ? "Anomalie signalée par la vérification Antigravity."
                        : "Anomalies détectées : " + findings.joined(separator: ", "))
                SettingsHint(
                    text: errText,
                    detail: "Aucune nouvelle tentative destructive automatique n’est lancée : corrigez la précondition (ex. adopt_existing si entrée tierce reconnue ou repair_plan) puis prévisualisez un nouveau plan.",
                    detailLabel: "Diagnostic et récupération"
                )
            }
            if !result.isEmpty {
                SettingsHint(
                    text: result["message"] as? String ?? "Dernière réponse locale du connecteur Antigravity.",
                    detail: planDetail(result),
                    detailLabel: "Réponse complète"
                )
            }

            ConnectorActions(verify: { app.inspectAntigravityIntegration { app.verifyAntigravityIntegration() } },
                             install: { app.previewAntigravityIntegration("install") },
                             remove: { app.previewAntigravityIntegration("remove") })
        }
    }
}
