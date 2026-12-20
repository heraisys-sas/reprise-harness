import SwiftUI

extension App {
    func inspectSchedulerService() {
        guard stateReady, !setupBusy else { return }
        setupCommand(["scheduler-service-inspect"]) { result in
            self.schedulerService = result
            self.schedulerServicePlan = result["pending_plan"] as? [String: Any]
            self.schedulerServiceAcknowledged = false
            self.schedulerServiceMessage = result["message"] as? String ?? "Inspection non confirmée."
        }
    }
    func planSchedulerService(_ action: String) {
        guard stateReady, !setupBusy else { return }
        var args = ["scheduler-service-plan", "--action", action]
        if schedulerServiceActivate && action == "install" { args.append("--activate") }
        if action == "install" { args += ["--queue-channel", schedulerServiceQueueMode] }
        setupCommand(args) { result in
            self.schedulerServicePlan = result["plan"] as? [String: Any]
            self.schedulerServiceAcknowledged = false
            self.schedulerServiceMessage = result["message"] as? String ?? "Plan indisponible."
        }
    }
    func applySchedulerService() {
        guard stateReady, !setupBusy, schedulerServiceAcknowledged, let plan = schedulerServicePlan else { return }
        setupCommand(["scheduler-service-apply"], input: ["plan": plan]) { result in
            self.schedulerServiceAcknowledged = false
            self.schedulerServiceMessage = result["message"] as? String ?? "Application non confirmée."
            if let backup = result["backup"] as? String { self.schedulerServiceMessage += "\nSauvegarde : " + backup }
            if let queue = result["queue_channel_result"] as? [String: Any] {
                self.schedulerServiceMessage += "\nFile Claude : " + (queue["status"] as? String ?? "inconnue")
            }
            if result["status"] as? String == "completed" { self.schedulerServicePlan = nil }
        }
    }
    // Arrêt demandé depuis le menu Reprise : daemon Quick Apply + scheduler, puis l'app.
    func shutdownStack() {
        guard !setupBusy, !shutdownStackBusy else { return }
        shutdownStackBusy = true
        // #564 : arrêter d'abord l'enfant claude-desktopd, sinon son superviseur le relancerait
        // pendant l'arrêt authentifié ; shutdown-stack ne fait plus qu'un daemon d'avant #564.
        DispatchQueue.global(qos: .userInitiated).async {
        self.quickApplyService.stop()   // jusqu'à ~3 s : hors de la file principale
        DispatchQueue.main.async {
        self.setupCommand(["shutdown-stack"]) { result in
            self.shutdownStackBusy = false
            self.shutdownStackMessage = result["message"] as? String ?? "Arrêt non confirmé."
            if result["status"] as? String != "completed" {
                if let diagnostic = result["diagnostic"] as? String { self.shutdownStackMessage += "\n" + diagnostic }
            }
            // L'app s'arrête après les composants ; sinon le message reste consultable au prochain lancement.
            if result["status"] as? String == "completed" { NSApp.terminate(nil) }
        }
        }
        }
    }
}
struct SchedulerService: View {
    @ObservedObject var app: App
    func flag(_ key: String) -> String {
        guard let value = app.schedulerService[key] as? Bool else { return "inconnu" }
        return value ? "oui" : "non"
    }
    func detail(_ value: Any) -> String {
        guard JSONSerialization.isValidJSONObject(value), let data = try? JSONSerialization.data(withJSONObject: value, options: [.prettyPrinted, .sortedKeys]), let text = String(data: data, encoding: .utf8) else { return String(describing: value) }
        return text
    }
    var loaded: Bool { app.schedulerService["loaded"] as? Bool == true }
    var body: some View {
        SettingsCard(title: "Planificateur utilisateur",
                     status: app.schedulerService.isEmpty ? "Non inspecté" : (loaded ? "Chargé" : "Arrêté"),
                     ok: loaded) {
            if app.schedulerService.isEmpty {
                Text("Inspectez le service pour connaître son état.").font(.callout).foregroundStyle(.secondary)
            } else {
                HStack(spacing: 16) {
                    Text("Configuration préparée : " + flag("state_prepared"))
                    Text("Fichier du service : " + flag("file_present"))
                    Text("En attente : " + (String(describing: app.schedulerService["pending"] as? Int ?? 0)))
                }.font(.caption).foregroundStyle(.secondary)
                if let tick = app.schedulerService["last_tick"] as? Double {
                    Text("Dernier tick : " + Dashboard.localDateTime.string(from: Date(timeIntervalSince1970: tick)))
                        .font(.caption).foregroundStyle(.secondary)
                } else {
                    Label("Aucun tick observé : vérifiez le chargement, puis préparez une réparation si nécessaire.",
                          systemImage: "exclamationmark.triangle").font(.caption).foregroundStyle(.orange)
                }
                if let error = app.schedulerService["last_error"] as? String {
                    Label(error, systemImage: "xmark.octagon").font(.caption).foregroundStyle(.orange)
                }
                SettingsHint(
                    text: "Un service chargé ne prouve pas qu’un travail a réussi.",
                    detail: ["Release configuré à jour : " + flag("configured_current"),
                             "Release chargé à jour : " + flag("loaded_current"),
                             "Registre configuré conforme : " + flag("configured_state_matches"),
                             "Registre chargé conforme : " + flag("loaded_state_matches"),
                             "Exécution et outils intègres : " + flag("runtime_integrity"),
                             "Automatique actif : " + flag("auto_enabled"),
                             "File Claude active : " + flag("claude_queue_channel"),
                             (app.schedulerService["last_exit"] as? String).map { "Dernière sortie launchd : " + $0 } ?? "",
                             "Un service chargé ne prouve ni un tick réussi ni une reprise autorisée."]
                        .filter { !$0.isEmpty }.joined(separator: "\n")
                        + "\n\n" + detail(app.schedulerService),
                    detailLabel: "Preuves du chargement")
            }
            HStack(spacing: 10) {
                Button("Inspecter") { app.inspectSchedulerService() }
                Button("Installer ou réparer…") { app.planSchedulerService("install") }
                Button("Retirer…") { app.planSchedulerService("remove") }
                Spacer()
            }
            Toggle("Démarrer le planificateur Reprise au lancement de Reprise",
                   isOn: Binding(get: { app.schedulerServiceStartupEnabled },
                                 set: { app.setSchedulerServiceStartup($0) }))
            if !app.schedulerStartupResult.isEmpty {
                SettingsHint(text: "Démarrage : \(app.schedulerStartupResult["status"] as? String ?? "état inconnu")",
                             detail: app.schedulerStartupResult["message"] as? String ?? "Le chargement launchd doit être vérifié séparément.")
            }
            Toggle("Activer le service après installation", isOn: $app.schedulerServiceActivate)
            Picker("Continuations Claude en file", selection: $app.schedulerServiceQueueMode) {
                Text("Conserver le réglage actuel").tag("preserve")
                Text("Activer explicitement").tag("enable")
                Text("Désactiver").tag("disable")
            }
            SettingsHint(text: "La file exige un consentement séparé.",
                         detail: "Le mode conserver ne change aucune préférence. Une pause globale ou Claude préexistante reste prioritaire et n’est jamais réactivée.")
            SettingsHint(
                text: "Sans activation, le service installé reste arrêté.",
                detail: "Lors d’un remplacement, le service chargé est déchargé. Si l’activation n’est pas cochée, il reste arrêté : une installation ne lance donc aucun travail. Une pause automatique existante est conservée et sa réactivation se fait séparément dans Reprises.")
            if !app.schedulerServiceMessage.isEmpty { InlineStatus(busy: false, message: app.schedulerServiceMessage) }
            if let plan = app.schedulerServicePlan {
                Divider()
                SettingsHint(text: "Un plan attend votre accord.",
                             detail: detail(plan), detailLabel: "Plan exact")
                Toggle("J’autorise les modifications et l’activation de ce plan.", isOn: $app.schedulerServiceAcknowledged)
                Button("Appliquer ce plan") { app.applySchedulerService() }.disabled(!app.schedulerServiceAcknowledged)
            }
        }
        .disabled(app.setupBusy || !app.stateReady)
        .onChange(of: app.schedulerServiceActivate) { _, _ in app.schedulerServicePlan = nil; app.schedulerServiceAcknowledged = false }
        .onChange(of: app.schedulerServiceQueueMode) { _, _ in app.schedulerServicePlan = nil; app.schedulerServiceAcknowledged = false }
    }
}
