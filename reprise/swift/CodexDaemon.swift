import Foundation

/// codexd, enfant de Reprise (#545, décision opérateur 15/12) : `codex app-server --listen
/// unix://~/.reprise/run/codex-app-server.sock`. Reprise le lance à son ouverture, le relance
/// s'il s'arrête (ChildService, #564 : délai croissant, disjoncteur) et l'arrête quand elle se ferme.
/// Depuis #564 lot 4 (décision opérateur 17/12), Reprise lance l'intermédiaire
/// `reprise service-run codexd` (codex_daemon.serve_supervised) : garde-fou d'orphelin
/// parent_guard, codex petit-enfant de Reprise, arrêté avec l'intermédiaire. Le choix du
/// binaire et le retrait d'OPENAI_API_KEY/OPENAI_BASE_URL sont faits côté Python.
/// ChatGPT Desktop garde son propre app-server stdio (#397) : ce processus est celui des experts.
enum CodexDaemon {
    static let socketPath = NSString(string: "~/.reprise/run/codex-app-server.sock").expandingTildeInPath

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
