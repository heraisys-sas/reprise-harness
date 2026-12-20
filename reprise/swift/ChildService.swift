import Foundation
import Darwin

/// Service enfant de Reprise.app (#564, décision opérateur 16/12 : Reprise est le père de
/// tout ce qui la sert). Un `Process` lancé par Reprise, dont la fin est signalée par le
/// noyau (`terminationHandler`, source de processus) : aucun sondage de vie.
/// - relance avec délai croissant (1, 2, 4… 60 s), remis à zéro après 2 min de marche stable ;
/// - disjoncteur : plus de 5 sorties en 10 min → « failed », plus de relance automatique
///   jusqu'à un démarrage manuel ;
/// - un socket tenu par un processus extérieur (instance précédente, lancement d'avant #564)
///   n'est jamais remplacé : Reprise le re-sonde toutes les 10 s et prend la main quand il meurt ;
/// - côté enfant, le garde-fou kqueue (`REPRISE_PARENT_PID`, parent_guard.py) le fait sortir
///   si Reprise meurt, même par crash : aucun orphelin. codexd passe par l'intermédiaire
///   `reprise service-run codexd`, qui arrête codex avant de sortir (#564 lot 4).
final class ChildService {
    struct Launch {
        let executable: String
        let arguments: [String]
        let environment: [String: String]
    }
    struct Spec {
        let name: String
        let logPath: String
        /// nil : programme absent (statut `absentStatus`).
        let launch: () -> Launch?
        /// Santé par connect() seul (convention du projet), jamais par l'existence d'un fichier.
        let alive: () -> Bool
        var absentStatus = "absent"
        /// Préparation juste avant le lancement (dossiers, lien orphelin…), file du service.
        var prepare: () -> Void = {}
        /// Délai laissé à l'enfant après SIGTERM avant SIGKILL (le holder ChatGPT ferme sa copie).
        var stopGrace: TimeInterval = 3
        /// L'enfant est chef de son groupe (intermédiaire codexd, #564 lot 4) : le SIGKILL de
        /// dernier recours vise tout le groupe, pour ne pas abandonner son propre enfant.
        var killGroup = false
    }

    static let breakerWindow: TimeInterval = 600
    static let breakerLimit = 5
    static let maxDelay: TimeInterval = 60
    static let stableAfter: TimeInterval = 120
    static let externalProbe: TimeInterval = 10
    /// Code de sortie d'un enfant dont le socket est tenu par un autre processus (verrou occupé) :
    /// pas un plantage, ne compte pas au disjoncteur (claude_desktop_quick.LOCK_HELD_EXIT).
    static let lockHeldExit: Int32 = 73
    /// Programme cible absent (EX_CONFIG, ex. ni ReChatGPT ni ChatGPT installée) : « absent »,
    /// sans relance ni disjoncteur, jusqu'à un démarrage manuel.
    static let unavailableExit: Int32 = 78

    let spec: Spec
    private let queue: DispatchQueue
    private var process: Process?
    private var launchedAt: Date?
    private var stopping = true
    private var exits: [Date] = []
    private var attempt = 0
    private var retry: DispatchWorkItem?
    private var externalWatch: DispatchSourceTimer?
    private var currentStatus = "stopped"
    private var lastExitRecord: Exit?
    // Instantané lisible sans la file du service (page Services, #576) : stop() la garde
    // jusqu'à 6,5 s ; une lecture par queue.sync depuis l'interface gèlerait l'app.
    private let snapshotLock = NSLock()
    private var snapshotPid: Int32?
    private var snapshotExit: Exit?
    private func publishSnapshot(pid: Int32?, exit: Exit? = nil) {
        snapshotLock.lock(); defer { snapshotLock.unlock() }
        snapshotPid = pid
        if let exit { snapshotExit = exit }
    }
    /// Dernière sortie observée d'un enfant de cette instance (page Services, #576).
    struct Exit {
        let date: Date
        let code: Int32
        let bySignal: Bool
    }
    /// Appelé sur la file principale à chaque changement d'état.
    var onChange: ((String) -> Void)?

    init(_ spec: Spec) {
        self.spec = spec
        queue = DispatchQueue(label: "reprise.child." + spec.name)
    }

    var status: String { queue.sync { currentStatus } }
    var pid: Int32? { queue.sync { process?.isRunning == true ? process?.processIdentifier : nil } }
    /// Lectures pour l'interface, sans attendre la file du service.
    var displayPid: Int32? { snapshotLock.lock(); defer { snapshotLock.unlock() }; return snapshotPid }
    var lastExit: Exit? { snapshotLock.lock(); defer { snapshotLock.unlock() }; return snapshotExit }

    /// Arrêt puis démarrage de l'enfant de cette instance (page Services, #576).
    func restart() {
        stop()
        start()
    }
    /// Vrai si le service tourne et que ce n'est pas l'enfant de cette instance de Reprise.
    var externallyHeld: Bool { queue.sync { (process?.isRunning != true) && spec.alive() } }

    /// Démarrage demandé (ouverture de Reprise ou bouton) : réarme le disjoncteur.
    @discardableResult
    func start() -> String {
        queue.sync {
            stopping = false
            exits.removeAll(); attempt = 0
            retry?.cancel(); retry = nil
            launchLocked()
            return currentStatus
        }
    }

    /// Arrête l'enfant lancé par cette instance de Reprise (jamais un autre processus).
    func stop() {
        queue.sync {
            stopping = true
            retry?.cancel(); retry = nil
            externalWatch?.cancel(); externalWatch = nil
            if let process, process.isRunning {
                process.terminate()
                let deadline = Date().addingTimeInterval(spec.stopGrace)
                while process.isRunning && Date() < deadline { usleep(50_000) }
                if process.isRunning {
                    let pid = process.processIdentifier
                    // Groupe seulement si l'enfant en est le chef (jamais celui de Reprise).
                    if spec.killGroup && getpgid(pid) == pid { kill(-pid, SIGKILL) }
                    kill(pid, SIGKILL)
                    let killed = Date().addingTimeInterval(0.5)
                    while process.isRunning && Date() < killed { usleep(20_000) }
                }
                // childExited ignorera cette sortie (process remis à nil) : on la note ici.
                if !process.isRunning {   // terminationStatus n'est lisible qu'après la fin
                    let exit = Exit(date: Date(), code: process.terminationStatus,
                                    bySignal: process.terminationReason == .uncaughtSignal)
                    lastExitRecord = exit
                    publishSnapshot(pid: nil, exit: exit)
                }
            }
            process = nil
            publishSnapshot(pid: nil)
            // Un socket encore vivant appartient à un autre processus : ne pas afficher « arrêté ».
            setStatus(spec.alive() ? "running_external" : "stopped")
        }
    }

    private func setStatus(_ value: String) {
        guard value != currentStatus else { return }
        currentStatus = value
        let callback = onChange
        DispatchQueue.main.async { callback?(value) }
    }

    private func launchLocked() {
        guard !stopping else { return }
        if let process, process.isRunning { setStatus("running"); return }
        if spec.alive() { setStatus("running_external"); watchExternalLocked(); return }
        externalWatch?.cancel(); externalWatch = nil
        guard let launch = spec.launch() else { setStatus(spec.absentStatus); return }
        spec.prepare()
        let manager = FileManager.default
        let logDir = (spec.logPath as NSString).deletingLastPathComponent
        try? manager.createDirectory(atPath: logDir, withIntermediateDirectories: true)
        if !manager.fileExists(atPath: spec.logPath) { manager.createFile(atPath: spec.logPath, contents: nil) }
        let log = FileHandle(forWritingAtPath: spec.logPath)
        log?.seekToEndOfFile()
        let child = Process()
        child.executableURL = URL(fileURLWithPath: launch.executable)
        child.arguments = launch.arguments
        var environment = launch.environment
        environment["REPRISE_PARENT_PID"] = String(getpid())   // garde-fou d'orphelin côté enfant
        child.environment = environment
        child.standardInput = FileHandle.nullDevice
        child.standardOutput = log ?? FileHandle.nullDevice
        child.standardError = log ?? FileHandle.nullDevice
        child.terminationHandler = { [weak self, weak child] _ in
            guard let self, let child else { return }
            self.queue.async { self.childExited(child) }
        }
        do {
            try child.run()
            process = child
            launchedAt = Date()
            publishSnapshot(pid: child.processIdentifier)
            setStatus("running")
        } catch {
            // Un lancement impossible compte au disjoncteur et garde son libellé pendant l'attente.
            recordExitLocked()
            if currentStatus == "failed" { return }
            scheduleRetryLocked(status: "launch_failed")
        }
    }

    /// Note une sortie ; plus de `breakerLimit` en `breakerWindow` → « failed », sans relance.
    private func recordExitLocked() {
        let now = Date()
        if let launchedAt, now.timeIntervalSince(launchedAt) >= Self.stableAfter { attempt = 0 }
        exits = exits.filter { now.timeIntervalSince($0) < Self.breakerWindow } + [now]
        if exits.count > Self.breakerLimit { setStatus("failed") }
    }

    private func childExited(_ child: Process) {
        guard process === child else { return }   // ancienne instance déjà remplacée
        process = nil
        lastExitRecord = Exit(date: Date(), code: child.terminationStatus,
                              bySignal: child.terminationReason == .uncaughtSignal)
        publishSnapshot(pid: nil, exit: lastExitRecord)
        guard !stopping else { setStatus("stopped"); return }
        if child.terminationReason == .exit && child.terminationStatus == Self.lockHeldExit {
            // Socket tenu par un daemon d'avant #564 (verrou occupé) : on attend sa fin.
            scheduleRetryLocked(status: "running_external")
            return
        }
        if child.terminationReason == .exit && child.terminationStatus == Self.unavailableExit {
            setStatus(spec.absentStatus)
            return
        }
        recordExitLocked()
        if currentStatus == "failed" { return }
        scheduleRetryLocked()
    }

    private func scheduleRetryLocked(status: String = "backoff") {
        let delay = min(pow(2, Double(attempt)), Self.maxDelay)
        attempt += 1
        setStatus(status)
        let work = DispatchWorkItem { [weak self] in
            guard let self, !self.stopping else { return }
            self.retry = nil
            self.launchLocked()
        }
        retry = work
        queue.asyncAfter(deadline: .now() + delay, execute: work)
    }

    /// Socket tenu par un autre processus : on ne le remplace pas, on attend sa fin.
    private func watchExternalLocked() {
        guard externalWatch == nil else { return }
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now() + Self.externalProbe, repeating: Self.externalProbe, leeway: .seconds(2))
        timer.setEventHandler { [weak self] in
            guard let self, !self.stopping, self.process == nil else { return }
            if !self.spec.alive() { self.launchLocked() }
        }
        externalWatch = timer
        timer.resume()
    }

    // MARK: - Sondes

    static func unixAlive(_ path: String) -> Bool {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8)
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

    static func tcpLoopbackAlive(port: UInt16) -> Bool {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        var address = sockaddr_in()
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = port.bigEndian
        address.sin_addr.s_addr = inet_addr("127.0.0.1")
        let length = socklen_t(MemoryLayout<sockaddr_in>.size)
        return withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, length) == 0 }
        }
    }

    /// Service Python de Reprise servi au premier plan : `reprise service-run <service>`,
    /// même interpréteur, mêmes drapeaux et même environnement assaini que App.execute.
    static func python(name: String, service: String, python: String, root: URL, bundled: Bool,
                       stopGrace: TimeInterval = 3, absentStatus: String = "runtime_absent",
                       killGroup: Bool = false, prepare: @escaping () -> Void = {},
                       alive: @escaping () -> Bool) -> ChildService {
        let logPath = NSString(string: "~/Library/Logs/reprise/\(name).log").expandingTildeInPath
        return ChildService(Spec(name: name, logPath: logPath, launch: {
            guard FileManager.default.isExecutableFile(atPath: python) else { return nil }
            var environment = ProcessInfo.processInfo.environment
            for key in ["PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE", "PYTHONSTARTUP"] { environment.removeValue(forKey: key) }
            environment["PYTHONNOUSERSITE"] = "1"
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            let arguments = (python == "/usr/bin/env" ? ["python3"] : []) + (bundled ? ["-E", "-s", "-B"] : [])
                + [root.appendingPathComponent("reprise").path, "service-run", service]
            return Launch(executable: python, arguments: arguments, environment: environment)
        }, alive: alive, absentStatus: absentStatus, prepare: prepare, stopGrace: stopGrace, killGroup: killGroup))
    }
}
