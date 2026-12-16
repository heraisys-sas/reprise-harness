import Foundation

/// codexd, enfant de Reprise (#545, décision opérateur 15/12) : `codex app-server --listen
/// unix://~/.reprise/run/codex-app-server.sock`. Reprise le lance à son ouverture, le relance
/// s'il s'arrête (ChildService, #564 : délai croissant, disjoncteur) et l'arrête quand elle se ferme.
/// ChatGPT Desktop garde son propre app-server stdio (#397) : ce processus est celui des experts.
enum CodexDaemon {
    static let socketPath = NSString(string: "~/.reprise/run/codex-app-server.sock").expandingTildeInPath
    static let logPath = NSString(string: "~/Library/Logs/reprise/codexd.log").expandingTildeInPath
    static let candidates = [
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
    ]

    static let shared = ChildService(ChildService.Spec(
        name: "codexd", logPath: logPath,
        launch: {
            guard let program = candidates.first(where: { FileManager.default.isExecutableFile(atPath: $0) }) else { return nil }
            var environment = ProcessInfo.processInfo.environment
            environment.removeValue(forKey: "OPENAI_API_KEY")      // compte ChatGPT seulement, jamais d'API
            environment.removeValue(forKey: "OPENAI_BASE_URL")
            return ChildService.Launch(executable: program,
                                       arguments: ["app-server", "--listen", "unix://" + socketPath],
                                       environment: environment)
        },
        alive: { socketAlive() },
        absentStatus: "cli_absent",
        prepare: { removeStaleSocket() }))

    /// Lien ou socket orphelin d'un codexd arrêté : Codex refuserait de le remplacer.
    /// Appelé seulement quand connect() vient d'échouer (ChildService.launchLocked).
    static func removeStaleSocket() {
        let manager = FileManager.default
        let runDir = (socketPath as NSString).deletingLastPathComponent
        try? manager.createDirectory(atPath: runDir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        if let type = (try? manager.attributesOfItem(atPath: socketPath))?[.type] as? FileAttributeType,
           type == .typeSymbolicLink || type == .typeSocket {
            try? manager.removeItem(atPath: socketPath)
        } else if (try? manager.destinationOfSymbolicLink(atPath: socketPath)) != nil {
            try? manager.removeItem(atPath: socketPath)   // lien pendant (attributesOfItem le suit)
        }
    }

    /// Santé par connect() seul (convention du projet), jamais par l'existence du fichier.
    static func socketAlive() -> Bool { ChildService.unixAlive(socketPath) }
}
