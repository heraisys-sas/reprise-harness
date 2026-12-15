import Foundation
import Darwin

/// codexd, enfant de Reprise (#545, décision opérateur 15/12) : `codex app-server --listen
/// unix://~/.reprise/run/codex-app-server.sock`. Reprise le lance à son ouverture, le relance
/// s'il s'arrête (au plus 3 fois en 5 min) et l'arrête quand elle se ferme.
/// ChatGPT Desktop garde son propre app-server stdio (#397) : ce processus est celui des experts.
final class CodexDaemon {
    static let shared = CodexDaemon()
    static let socketPath = NSString(string: "~/.reprise/run/codex-app-server.sock").expandingTildeInPath
    static let logPath = NSString(string: "~/Library/Logs/reprise/codexd.log").expandingTildeInPath
    static let candidates = [
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
    ]
    private let queue = DispatchQueue(label: "reprise.codexd")
    private var process: Process?
    private var stopping = false
    private var exits: [Date] = []
    private(set) var status = "stopped"

    /// Lance codexd s'il ne répond pas ; ne remplace jamais un socket vivant.
    @discardableResult
    func start() -> String {
        queue.sync {
            stopping = false
            return launchLocked()
        }
    }

    /// Arrête l'enfant lancé par cette instance de Reprise (jamais un autre processus).
    func stop() {
        queue.sync {
            stopping = true
            if let process, process.isRunning {
                process.terminate()
                let deadline = Date().addingTimeInterval(3)
                while process.isRunning && Date() < deadline { usleep(50_000) }
                if process.isRunning { kill(process.processIdentifier, SIGKILL) }
            }
            process = nil
            status = "stopped"
        }
    }

    private func launchLocked() -> String {
        if let process, process.isRunning { status = "running"; return status }
        if Self.socketAlive() { status = "running_external"; return status }
        guard let program = Self.candidates.first(where: { FileManager.default.isExecutableFile(atPath: $0) }) else {
            status = "cli_absent"; return status
        }
        let manager = FileManager.default
        let runDir = (Self.socketPath as NSString).deletingLastPathComponent
        try? manager.createDirectory(atPath: runDir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        // Lien ou socket orphelin d'un codexd arrêté : Codex refuserait de le remplacer.
        if let type = (try? manager.attributesOfItem(atPath: Self.socketPath))?[.type] as? FileAttributeType,
           type == .typeSymbolicLink || type == .typeSocket {
            try? manager.removeItem(atPath: Self.socketPath)
        } else if (try? manager.destinationOfSymbolicLink(atPath: Self.socketPath)) != nil {
            try? manager.removeItem(atPath: Self.socketPath)   // lien pendant (attributesOfItem le suit)
        }
        let logDir = (Self.logPath as NSString).deletingLastPathComponent
        try? manager.createDirectory(atPath: logDir, withIntermediateDirectories: true)
        if !manager.fileExists(atPath: Self.logPath) { manager.createFile(atPath: Self.logPath, contents: nil) }
        let log = FileHandle(forWritingAtPath: Self.logPath)
        log?.seekToEndOfFile()
        let child = Process()
        child.executableURL = URL(fileURLWithPath: program)
        child.arguments = ["app-server", "--listen", "unix://" + Self.socketPath]
        var environment = ProcessInfo.processInfo.environment
        environment.removeValue(forKey: "OPENAI_API_KEY")      // compte ChatGPT seulement, jamais d'API
        environment.removeValue(forKey: "OPENAI_BASE_URL")
        child.environment = environment
        child.standardInput = FileHandle.nullDevice
        child.standardOutput = log ?? FileHandle.nullDevice
        child.standardError = log ?? FileHandle.nullDevice
        child.terminationHandler = { [weak self] _ in self?.childExited() }
        do {
            try child.run()
            process = child
            status = "running"
        } catch {
            status = "launch_failed"
        }
        return status
    }

    private func childExited() {
        queue.async {
            self.process = nil
            guard !self.stopping else { self.status = "stopped"; return }
            let now = Date()
            self.exits = self.exits.filter { now.timeIntervalSince($0) < 300 } + [now]
            if self.exits.count > 3 { self.status = "crash_loop"; return }
            self.queue.asyncAfter(deadline: .now() + 2) {
                if !self.stopping { _ = self.launchLocked() }
            }
        }
    }

    /// Santé par connect() seul (convention du projet), jamais par l'existence du fichier.
    static func socketAlive() -> Bool {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(socketPath.utf8)
        let capacity = MemoryLayout.size(ofValue: address.sun_path)
        guard bytes.count < capacity else { return false }
        withUnsafeMutableBytes(of: &address.sun_path) { raw in
            for (index, byte) in bytes.enumerated() { raw[index] = byte }
            raw[bytes.count] = 0
        }
        let length = socklen_t(MemoryLayout<sockaddr_un>.size)
        return withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, length) == 0 }
        }
    }
}
