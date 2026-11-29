import AppIntents
import AppKit
import Foundation

// #314 L2 : App Intents en lecture et dépôt de texte brut. Aucune délégation, aucun modèle,
// aucune entité indexée (D7). Chaque intent passe par le lanceur `reprise` (intent-*).

extension Notification.Name {
    /// Publiée sur le main actor par `TalkToRepriseIntent` une fois l'app au premier plan.
    /// Contrat L1 : le panneau « Parler à Reprise » l'observe et s'ouvre en écoute. Aucun userInfo.
    static let repriseTalkRequested = Notification.Name("local.agent-resume.native.talk-requested")
}

enum IntentHelper {
    static let maxDepositBytes = 1024  // Borne de l'inbox (siri_inbox_model.MAX_TEXT).
    static let notReady = "Reprise prépare encore son état local. Ouvrez l’app puis réessayez."

    /// Exécute une commande `intent-*` hors main actor ; nil si l'état n'est pas prêt ou la sortie illisible.
    static func run(_ args: [String], input: Data? = nil) async -> [String: Any]? {
        var context: (python: String, root: URL, bundled: Bool)?
        for _ in 0..<6 {  // Lancement par Siri : l'état bundle se vérifie en arrière-plan.
            context = await MainActor.run { () -> (String, URL, Bool)? in
                guard let app = NSApp.delegate as? App, app.runtimeError == nil, app.stateReady else { return nil }
                return (app.python, app.root, app.usesBundledRuntime)
            }.map { (python: $0.0, root: $0.1, bundled: $0.2) }
            if context != nil { break }
            try? await Task.sleep(nanoseconds: 500_000_000)
        }
        guard let context else { return nil }
        let data: Data? = await Task.detached(priority: .userInitiated) {
            let process = Process(), output = Pipe(), stdin = Pipe()
            process.executableURL = URL(fileURLWithPath: context.python)
            process.arguments = (context.python == "/usr/bin/env" ? ["python3"] : []) + (context.bundled ? ["-E", "-s", "-B"] : [])
                + [context.root.appendingPathComponent("reprise").path] + args
            var environment = ProcessInfo.processInfo.environment
            for name in ["PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE", "PYTHONSTARTUP"] { environment.removeValue(forKey: name) }
            environment["PYTHONNOUSERSITE"] = "1"
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            process.environment = environment
            process.standardOutput = output; process.standardError = FileHandle.nullDevice
            process.standardInput = stdin
            do { try process.run() } catch { return nil }
            DispatchQueue.global().asyncAfter(deadline: .now() + 15) { if process.isRunning { process.terminate() } }
            if let input { stdin.fileHandleForWriting.write(input) }
            try? stdin.fileHandleForWriting.close()
            let data = output.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            return process.terminationStatus == 0 ? data : nil
        }.value
        return data.flatMap { (try? JSONSerialization.jsonObject(with: $0)) as? [String: Any] }
    }

    static func dialog(_ args: [String]) async -> String {
        guard let result = await run(args) else { return notReady }
        return (result["dialog"] as? String) ?? "État local illisible pour l’instant."
    }

    /// Même règle que l'inbox : texte non vide, ≤ 1024 octets UTF-8, sans contrôle hors \n et \t. Jamais tronqué.
    static func depositRefusal(_ text: String) -> String? {
        if text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return "Demande vide : rien n’a été déposé." }
        let bytes = text.utf8.count
        if bytes > maxDepositBytes { return "Demande trop longue (\(bytes) / \(maxDepositBytes) octets) : raccourcissez-la, rien n’a été déposé." }
        if text.unicodeScalars.contains(where: { ($0.value < 32 && $0 != "\n" && $0 != "\t") || $0.value == 127 }) {
            return "Caractères de contrôle refusés : rien n’a été déposé."
        }
        return nil
    }

    static let depositMessages = [
        "ok": "Demande déposée dans l’inbox de Reprise. Rien n’est délégué sans votre geste dans l’app.",
        "write_uncertain": "Envoi incertain · doublon possible. Vérifiez l’inbox avant de redéposer.",
        "capacity_exceeded": "Capacité atteinte : l’inbox contient déjà 64 demandes en attente.",
        "registry_missing": "Inbox non initialisée : ouvrez Reprise pour la configurer.",
        "unsafe_permissions": "Inbox refusée : permissions du dossier d’état non sûres.",
        "permissions_unavailable": "Inbox indisponible : permissions du dossier d’état illisibles.",
        "identity_conflict": "Conflit d’identité : rien n’a été déposé.",
        "state_unavailable": "État local Reprise non initialisé : ouvrez l’app.",
    ]
}

struct RepriseStatusIntent: AppIntent {
    static let title: LocalizedStringResource = "État de Reprise"
    static let description = IntentDescription("Résume les sessions suivies, les anomalies et les quotas, en lecture seule.")
    func perform() async throws -> some IntentResult & ProvidesDialog {
        .result(dialog: IntentDialog(stringLiteral: await IntentHelper.dialog(["intent-status"])))
    }
}

struct LastDelegationIntent: AppIntent {
    static let title: LocalizedStringResource = "Dernier résultat de délégation"
    static let description = IntentDescription("Lit l’état et un extrait du dernier résultat de délégation, sans l’acquitter.")
    func perform() async throws -> some IntentResult & ProvidesDialog {
        .result(dialog: IntentDialog(stringLiteral: await IntentHelper.dialog(["intent-last-delegation"])))
    }
}

struct DepositRequestIntent: AppIntent {
    static let title: LocalizedStringResource = "Déposer une demande"
    static let description = IntentDescription("Dépose un texte brut dans l’inbox de Reprise, sans modèle ni délégation.")
    @Parameter(title: "Demande", requestValueDialog: "Quelle demande déposer dans Reprise ?")
    var text: String

    func perform() async throws -> some IntentResult & ProvidesDialog {
        if let refusal = IntentHelper.depositRefusal(text) { return .result(dialog: IntentDialog(stringLiteral: refusal)) }
        try await requestConfirmation(actionName: .add, dialog: "Déposer cette demande dans l’inbox de Reprise ?")
        let request: [String: Any] = ["action": "put", "id": UUID().uuidString.lowercased(), "text": text]
        guard let payload = try? JSONSerialization.data(withJSONObject: request) else {
            return .result(dialog: "Demande illisible : rien n’a été déposé.")
        }
        guard let result = await IntentHelper.run(["intent-deposit"], input: payload) else {
            return .result(dialog: IntentDialog(stringLiteral: IntentHelper.notReady))
        }
        let status = result["status"] as? String ?? "unavailable"
        return .result(dialog: IntentDialog(stringLiteral: IntentHelper.depositMessages[status] ?? "Inbox indisponible : rien n’a été déposé."))
    }
}

struct TalkToRepriseIntent: AppIntent {
    static let title: LocalizedStringResource = "Ouvrir Parler à Reprise"
    static let description = IntentDescription("Ouvre Reprise sur le panneau de dictée.")
    static let supportedModes: IntentModes = .foreground

    @MainActor
    func perform() async throws -> some IntentResult {
        NSApp.activate(ignoringOtherApps: true)
        NotificationCenter.default.post(name: .repriseTalkRequested, object: nil)
        return .result()
    }
}

struct RepriseShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: TalkToRepriseIntent(), phrases: ["Parler à \(.applicationName)", "Dicter une demande à \(.applicationName)"],
                    shortTitle: "Parler à Reprise", systemImageName: "waveform")
        AppShortcut(intent: DepositRequestIntent(), phrases: ["Déposer une demande dans \(.applicationName)", "Nouvelle demande \(.applicationName)"],
                    shortTitle: "Déposer une demande", systemImageName: "tray.and.arrow.down")
        AppShortcut(intent: RepriseStatusIntent(), phrases: ["État de \(.applicationName)", "Quel est l’état de \(.applicationName)"],
                    shortTitle: "État", systemImageName: "gauge.with.dots.needle.33percent")
        AppShortcut(intent: LastDelegationIntent(), phrases: ["Dernier résultat de \(.applicationName)", "Dernière délégation de \(.applicationName)"],
                    shortTitle: "Dernier résultat", systemImageName: "checkmark.bubble")
    }
}
