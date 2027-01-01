import Cocoa
import SwiftUI

final class App: NSObject, NSApplicationDelegate, ObservableObject {
    var item: NSStatusItem!
    var window: NSWindow!
    let root = CommandLine.arguments.count > 1 ? URL(fileURLWithPath: CommandLine.arguments[1]) : Bundle.main.resourceURL!.appendingPathComponent("helpers")
    let usesBundledRuntime = CommandLine.arguments.count <= 1
    let python: String = {
        if CommandLine.arguments.count <= 1 {
            return Bundle.main.resourceURL!.appendingPathComponent("runtime/bin/python3").path
        }
        return CommandLine.arguments.count > 2 ? CommandLine.arguments[2] : (["/Library/Frameworks/Python.framework/Versions/Current/bin/python3", "/opt/homebrew/bin/python3", "/usr/local/bin/python3"].first { FileManager.default.isExecutableFile(atPath: $0) } ?? "/usr/bin/env")
    }()
    var runtimeError: String? {
        usesBundledRuntime && !FileManager.default.isExecutableFile(atPath: python)
            ? "Runtime Python embarqué absent ou non exécutable. Réinstallez Reprise."
            : nil
    }
    @Published var stateReady = CommandLine.arguments.count > 1
    @Published var setupBusy = false
    @Published var setupStatus: [String: Any] = [:]
    @Published var setupPlan: [String: Any]? = nil
    @Published var setupReceipt: [String: Any]? = nil
    @Published var setupMessage = "Vérification de l’état local…"
    @Published var setupSource = ""
    @Published var setupOperation = "import"
    @Published var setupConfirmNew = false
    @Published var setupSourceStopped = false
    var setupProcess: Process?
    @Published var integrationHome = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".dsh").path
    @Published var integrationProfile = ""
    @Published var integrationProject = ""
    @Published var claudeIntegrationProject = ""
    @Published var projects: [[String: Any]] = []
    @Published var selectedProjectID = ""
    @Published var projectNameDraft = ""
    @Published var projectRootDraft = ""
    @Published var projectSourceDraft = ""
    @Published var projectRenameDraft = ""
    @Published var projectWorkspaceHarness = "harness"
    @Published var projectWorkspaceDraft = ""
    @Published var projectMessage = "Choisissez un projet ou créez-en un."
    @Published var codexIntegrationHarness = false
    @Published var codexIntegrationPlan: [String: Any]?
    @Published var codexIntegrationVerificationPlan: [String: Any]?
    @Published var codexIntegrationResult: [String: Any] = [:]
    @Published var codexIntegrationOperations: [[String: Any]] = []
    @Published var codexIntegrationOperationID = ""
    @Published var codexIntegrationAcknowledged = false
    var codexIntegrationGeneration: UInt64 = 0
    @Published var metaaiIntegrationPlan: [String: Any]?
    @Published var metaaiIntegrationVerificationPlan: [String: Any]?
    @Published var metaaiIntegrationResult: [String: Any] = [:]
    @Published var metaaiIntegrationAcknowledged = false
    var metaaiIntegrationGeneration: UInt64 = 0
        @Published var claudeIntegrationPlan: [String: Any]?
    @Published var claudeIntegrationResult: [String: Any] = [:]
    @Published var claudeIntegrationAcknowledged = false
    @Published var claudeReplaceProbe = false
    @Published var antigravityIntegrationScope = "global"
    @Published var antigravityIntegrationWorkspace = ""
    @Published var antigravityIntegrationProjectRoot = ""
    @Published var antigravityGhAccess = "off"
    @Published var antigravityAdoptExisting = false
    @Published var antigravityIntegrationPlan: [String: Any]?
    @Published var antigravityIntegrationResult: [String: Any] = [:]
        @Published var antigravityIntegrationVerification: [String: Any]?
    @Published var antigravityIntegrationAcknowledged = false
    @Published var antigravityCheckedAt: Date? = nil
    var antigravityIntegrationGeneration: UInt64 = 0
    @Published var claudeInboxTasks: [[String: Any]] = []
    @Published var claudeInboxSelection = ""
    @Published var claudeInboxResult: [String: Any] = [:]
    @Published var claudeInboxStatus = "Actualisez les tâches du projet autorisé pour commencer."
    @Published var claudeInboxResultProject = ""
    @Published var claudeInboxResultSelection = ""
    var claudeInboxGeneration: UInt64 = 0
    @Published var claudeQuotaState: [String: Any] = [:]
    @Published var claudeQuotaSourceObservation: [String: Any] = [:]
    @Published var claudeQuotaSourceStatus = "Aucune lecture du journal Claude effectuée."
    @Published var integrationOutputResume = true  // #496 : coché par défaut
    @Published var integrationOutputResumeProject = ""
    @Published var integrationAsi1Effort = false  // #496 : reste décoché, le plan échoue sans route asi-cloud/asi1
    @Published var integrationAgentRole = "standard"
    // #591 : accès reprise-gh du profil DSH ; l'option n'est passée au plan que si elle change.
    @Published var integrationGhAccess = "off"
    @Published var integrationGhAccessInstalled = "off"
    @Published var integrationAcknowledged = false
    @Published var integrationProfiles: [String] = []
    @Published var appClones: [[String: Any]] = []
    @Published var appClonesMessage = ""
    @Published var cloneActionBusy = ""
    @Published var cloneResult: [String: Any] = [:]
    @Published var cloneInspection: [String: Any] = [:]  // #496 : dernier clone-inspect, lu par la carte Applications clonées
    @Published var cloneResultAction = ""
    @Published var cloneResultAt: Date? = nil
    @Published var clonePlanShown: [String: Any]? = nil
    @Published var cloneMessage = ""
    /// #543 : résultat lisible de la dernière régénération (succès ou refus et quoi faire).
    @Published var cloneApplyMessage = ""
    @Published var relaunchNote = ""
    @Published var relaunchBusy = false
    // #317 : acteurs et jetons GitHub (section « Reprise · ce Mac » → Jetons & accès).
    @Published var ghActors: [GhActorRow] = []
    @Published var ghActorPresets: [GhActorPreset] = []
    @Published var ghActorsLoaded = false
    @Published var ghActorsError: String? = nil
    @Published var ghActorsBusy = false
    @Published var ghActorsMessage = ""
    @Published var ghActorsMessageTone: StatusTone = .neutral

    func relaunchApp() {
        guard let executable = Bundle.main.executablePath else {
            relaunchNote = "Chemin de l’exécutable introuvable — relancez Reprise manuellement."
            return
        }
        relaunchBusy = true
        relaunchNote = ""
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = CommandLine.arguments.filter { $0 != executable }
        do {
            try process.run()
            relaunchNote = "Nouvelle instance lancée — fermeture de l’interface actuelle."
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { NSApp.terminate(nil) }
        } catch {
            relaunchBusy = false
            relaunchNote = "Relance impossible : " + (error as NSError).localizedDescription
        }
    }
    @Published var integrationPlan: [String: Any]? = nil
    var integrationPlanGeneration: UInt64 = 0
    var integrationPlanContext: [String]? = nil
    var integrationPlanRecovered = false
    @Published var integrationResult: [String: Any]? = nil
    @Published var integrationVerification: [String: Any]? = nil
    @Published var integrationMessage = "Inspectez le dossier Harness choisi avant de préparer une modification."
    @Published var aaKey = ""
    @Published var agyKey = ""   // #552 : clé Google AI Studio, jamais relue ni affichée
    @Published var agyNote = ""
    @Published var aaNote = ""
    @Published var ironclawHost = ""
    @Published var ironclawUser = ""
    @Published var ironclawPort = "22"
    @Published var ironclawHTTPPort = "3000"
    @Published var ironclawIdentity = ""
    @Published var ironclawTokenFile = ""
    @Published var ironclawNote = "Configurez un accès SSH explicite ; aucune clé ni aucun jeton n’est copié."
    @Published var schedulerService: [String: Any] = [:]
    @Published var schedulerStartupResult: [String: Any] = [:]
    @Published var schedulerServiceStartupEnabled = StartupPreferences.startupFlag(StartupPreferences.schedulerStartupKey)
    @Published var schedulerServicePlan: [String: Any]? = nil
    @Published var schedulerServiceMessage = "Inspectez le planificateur avant de préparer une modification."
    @Published var schedulerServiceActivate = false
    @Published var schedulerServiceQueueMode = "preserve"
    @Published var schedulerServiceAcknowledged = false
    @Published var shutdownStackBusy = false
    @Published var shutdownStackMessage = ""
    @Published var shutdownConfirm = false
    @Published var scheduler: [String: Any] = [:]
    @Published var quotaKnowledge: [String: Any] = [:]
    @Published var antigravityQuota: [String: Any] = [:]
    // #538 : liaisons entre applications (reprise links-status) et cible de configuration.
    @Published var links: [String: Any] = [:]
    // #690 : sessions Claude Code absentes du registre de délégations (signalement seul).
    @Published var claudeDirect: [String: Any] = [:]
    @Published var integrationFocus: String? = nil
    @Published var quotaBusy = false
    /// #612 : relectures rapprochées quand codexd n'est pas encore prêt (démarrage de l'app).
    private var quotaRetries = 0
    @Published var claudeSessionsStatus: [String: Any] = [:]
    @Published var claudeSessionsBusy = false
    @Published var claudeSessionsNote = ""
    @Published var claudeObserverEnabledDraft = false
    @Published var claudeObserverInterval = "60"
    @Published var claudeSessionChatID = ""
    @Published var claudeSessionConfirmed = false
    var claudeSessionsRefreshInFlight = false
    var claudeSessionsCacheReadInFlight = false
    var claudeObserverSettingsLoaded = false
    var claudeSessionsGeneration: UInt64 = 0
    @Published var snapshot: [String: Any] = [:]
    @Published var navigationNote = ""
    @Published var page = App.initialPage()
    // #463 : pages navigables de l'extérieur (revue en captures, captures avant/après des PR).
    // Doit rester aligné sur Dashboard.allSections (test_ui_pages).
    static let navigablePages: Set<String> = ["overview", "sessions", "history", "stops", "pilotage", "personas", "projects", "templates", "integrations", "tokens", "services"]
    static let showPageNotification = Notification.Name("local.reprise.native.showPage")
    static func initialPage() -> String {
        let requested = ProcessInfo.processInfo.environment["REPRISE_PAGE"] ?? ""
        guard navigablePages.contains(requested) else { return "overview" }
        return requested
    }
    // Navigation seule : un identifiant inconnu est ignoré.
    @objc func showPageRequested(_ note: Notification) {
        guard let requested = note.object as? String, App.navigablePages.contains(requested) else { return }
        DispatchQueue.main.async { self.page = requested }
    }
    // #336 : tableau « À trancher » (audit de provenance des .md).
    @Published var provenance: [String: Any] = [:]
    @Published var provenanceBusy = false
    @Published var provenanceLoaded = false
    @Published var provenanceDecision: [String: Any]? = nil
    // #336 V1.1 : confirmation d’un thème de politique (diff unique) et « Résoudre » en Santé.
    @Published var themeDecision: [String: Any]? = nil
    @Published var healthResolving: String? = nil
    @Published var healthResolveFailure: [String: String] = [:]
    @Published var healthTaskResult: [String: Any]? = nil
    @Published var searchSheet = false
    @Published var sessionFilter = "Récentes"
    @Published var resumeFilter = "À examiner"
    @Published var connection: [String: Any] = [:]
    @Published var socketPath = ""
    @Published var connectionBusy = false
    @Published var connectionNote = ""
    @Published var testedSocket = ""
    @Published var connectionVerified = false
    @Published var connectionTestedAt: Date?
    @Published var codexThreadRows: [[String: Any]] = []
    @Published var codexThreadsStatus = "Aucune consultation des conversations Codex effectuée."
    @Published var codexThreadsBusy = false
    var connectionLoaded = false
    private var reloadDebounce: DispatchWorkItem?
    @Published var desktopConnection: [String: Any] = [:]
    @Published var desktopSocketPath = ""
    @Published var desktopConnectionBusy = false
    @Published var desktopConnectionNote = ""
    @Published var desktopTestedSocket = ""
    @Published var desktopConnectionVerified = false
    @Published var desktopConnectionTestedAt: Date?
    @Published var desktopRoutesCheckedAt: Date?
    var desktopConnectionLoaded = false
    @Published var health: [String: Any] = [:]
    @Published var healthState = "unavailable"
    @Published var healthCheckedAt: Date?
    var healthVerified: Bool {
        healthState == "verified" && healthCheckedAt.map { Date().timeIntervalSince($0) <= 120 } == true
    }
    var chainSupported: Bool {
        !usesBundledRuntime && FileManager.default.fileExists(atPath: root.appendingPathComponent("restart-chain").path)
    }
    @Published var localSynthesis: [String: Any] = [:]
    var lastSynthesisAt: Date = .distantPast
    @Published var desktopBusy = false
    @Published var desktopStartup = StartupPreferences.startupFlag("DesktopLinkedStartup")
    @Published var quickApplyStartupResult: [String: Any] = [:]
    @Published var containerStartupResult: [String: Any] = [:]
    @Published var containerStarting = false
    @Published var quickApplyStartupEnabled = StartupPreferences.startupFlag(StartupPreferences.quickApplyStartupKey)
    @Published var codexdStartupEnabled = StartupPreferences.startupFlag(StartupPreferences.codexdStartupKey)
    @Published var codexdStatus = ""
    /// #564 : état des services enfants de Reprise (codexd, claude-desktopd, checkpoint-completions).
    @Published var childStatuses: [String: String] = [:]
    lazy var quickApplyService = ChildService.python(name: "claude-desktopd", service: "quick-apply", python: python, root: root,
                                                    bundled: usesBundledRuntime, alive: { ChildService.unixAlive(NSString(string: RuntimePaths.quickApplySocket).expandingTildeInPath) })
    lazy var checkpointService = ChildService.python(name: "checkpoint-completions", service: "checkpoint-completions", python: python, root: root,
                                                    bundled: usesBundledRuntime, alive: { ChildService.tcpLoopbackAlive(port: 8778) })
    /// #564 lot 2 : holder ChatGPT, propriétaire de ReChatGPT (pipe CDP), enfant de Reprise.
    lazy var chatgptHolderService = ChildService.python(name: "chatgpt-holder", service: "chatgpt-holder", python: python, root: root,
                                                       bundled: usesBundledRuntime, stopGrace: 8,
                                                       alive: { ChildService.unixAlive(NSString(string: RuntimePaths.chatgptHolderSocket).expandingTildeInPath) })
    /// #564 lot 4 : codexd via l'intermédiaire `reprise service-run codexd` (garde-fou d'orphelin).
    lazy var codexdService = ChildService.python(name: "codexd", service: "codexd", python: python, root: root,
                                                bundled: usesBundledRuntime, stopGrace: 6, absentStatus: "cli_absent",
                                                killGroup: true, prepare: { CodexDaemon.removeStaleSocket() },
                                                alive: { CodexDaemon.socketAlive() })
    /// #564 lot 3 : pont fichiers Meta AI (metaaid) enfant de Reprise.app ; retourne 73 tant que
    /// le LaunchAgent hérité app.reprise.metaaid tourne encore.
    lazy var metaaidService = ChildService.python(name: "metaaid", service: "metaaid", python: python, root: root,
                                                  bundled: usesBundledRuntime, stopGrace: 5, alive: { false })
    var childServices: [ChildService] { [codexdService, quickApplyService, checkpointService, chatgptHolderService, metaaidService] }
    private var childObserversInstalled = false
    @Published var chainBusy = false
    @Published var chainNote = ""
    @Published var connectionTab = "codex"  // codex | quickapply | ironclaw
    @Published var desktopNote = ""
    var projectsRequested = false
    var startupAttempted = false
    var observerStartupAttempted = false
    @Published var observerStartupFailed = false
    var refreshPending = false
    @Published var busy = false
    @Published var verifyEverythingBusy = false
    @Published var verifyEverythingSummary = ""
    @Published var vaultBusy = false
    @Published var vaultChecking = false
    @Published var vaultAvailability: [String: Any] = [:]
    @Published var vaultAvailabilityCheckedAt: Date?
    var vaultAccessVerified: Bool {
        vaultAvailability["status"] as? String == "verified"
            && vaultAvailabilityCheckedAt.map { Date().timeIntervalSince($0) <= 120 } == true
    }
    @Published var vaultNote = "Les accès automatiques au cache ne demandent aucune autorisation à l’écran."
    @Published var analysisBusy = false
    @Published var searching = false
    @Published var query = ""
    @Published var searchHasRun = false
    @Published var searchResults: [[String: Any]] = []
    @Published var searchNote = "Recherchez un diagnostic, une décision ou un nom de fichier."
    @Published var lastRefresh: Date?
    @Published var running = Set<String>()
    var rows: [[String: Any]] { snapshot["sessions"] as? [[String: Any]] ?? [] }
    var resumeTasks: [[String: Any]] { scheduler["tasks"] as? [[String: Any]] ?? [] }
    var resumeSummary: [String: Any] { scheduler["summary"] as? [String: Any] ?? [:] }
    var attention: [[String: Any]] {
        rows.filter { row in
            row["state"] as? String != "stopped" && row["is_subagent"] as? Bool != true && Date().timeIntervalSince1970 - (row["updated"] as? Double ?? 0) < 86400
        }
    }
    var analysis: [String: Any] { snapshot["analysis"] as? [String: Any] ?? [:] }
    var verdicts: [[String: Any]] {
        Array((analysis["results"] as? [String: [String: Any]] ?? [:]).values).filter { ["partial", "probable_failure"].contains($0["status"] as? String ?? "") }
    }
    static let applications: [(name: String, short: String, symbol: String, bundle: String)] = [
        ("Codex", "C", "terminal", "com.openai.codex"),
        ("Harness", "H", "hammer", "com.deepseek.dsh"),
        ("Claude Code", "CC", "chevron.left.forwardslash.chevron.right", "com.microsoft.VSCode"),
        ("Cowork", "CW", "rectangle.stack", "com.anthropic.claudefordesktop"),
        ("AutoClaw", "AC", "bolt", "com.zhipuai.autoclaw"),
    ]
    var counters: [(String, String, String, Int?)] {
        let activity = snapshot["activity"] as? [String: Any] ?? [:]

        return Self.applications.compactMap { name, short, icon, bundle in
            let count = activity[name] as? Int
            let cli = ["Codex", "Claude Code"].contains(name) && (count ?? 0) > 0
            return running.contains(bundle) || cli ? (name, short, icon, count) : nil
        }
    }
    func applicationWillTerminate(_ notification: Notification) {
        // #545, #564 : Reprise est le père de ses services ; ils s'arrêtent en parallèle avec elle.
        let services = childServices
        let group = DispatchGroup()
        let queue = DispatchQueue.global(qos: .userInitiated)
        for service in services {
            queue.async(group: group) { service.stop() }
        }
        if group.wait(timeout: .now() + 10) == .timedOut {
            fputs("Reprise: timeout 10s à l'arrêt des services enfants\n", stderr)
        }
        // #564 lot 2 : ReClaude (relais Quick Apply, ouverte par LaunchServices, père launchd)
        // est fermée avec Reprise : demande de fermeture normale, jamais forcée (décision opérateur 16/12, #564).
        for copy in NSRunningApplication.runningApplications(withBundleIdentifier: "com.anthropic.claudefordesktop.reprise") { copy.terminate() }
    }
    func applicationDidFinishLaunching(_ notification: Notification) {
        if BackupGuard.redirectOrWarnIfRunningFromBackup() { return }
        installChildObservers()   // #564 : crée les superviseurs sur la file principale, avant tout accès concurrent
        if let identifier = Bundle.main.bundleIdentifier {
            for other in NSRunningApplication.runningApplications(withBundleIdentifier: identifier) where other.processIdentifier != ProcessInfo.processInfo.processIdentifier { other.terminate() }
        }
        DistributedNotificationCenter.default().addObserver(self, selector: #selector(showPageRequested(_:)), name: App.showPageNotification, object: nil, suspensionBehavior: .deliverImmediately)
        let menu = NSMenu()
        let appMenu = NSMenu()
        // #314 L1 (D8) : ⇧⌘D dans l’app ; le raccourci global reste celui que l’utilisateur attribue dans Raccourcis.
        let talk = appMenu.addItem(withTitle: "Parler à Reprise…", action: #selector(talkToReprise), keyEquivalent: "d")
        talk.keyEquivalentModifierMask = [.command, .shift]; talk.target = self
        appMenu.addItem(withTitle: "Quitter Reprise", action: #selector(quit), keyEquivalent: "q").target = self
        let editMenu = NSMenu(title: "Édition")
        editMenu.addItem(withTitle: "Copier", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Coller", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Tout sélectionner", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        let editItem = NSMenuItem(); editItem.submenu = editMenu
        let menuItem = NSMenuItem(); menuItem.submenu = appMenu; menu.addItem(menuItem); menu.addItem(editItem); NSApp.mainMenu = menu
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        // #462 : logo Reprise (cercle + fiche française) en barre de menus et comme icône d'app.
        item.button?.image = RepriseBrand.menuBarImage()
        NSApp.applicationIconImage = RepriseBrand.appIconImage()
        item.button?.target = self; item.button?.action = #selector(show)
        // Chantier ① (issue #263) : le menu de l’icône de barre expose l’ouverture
        // de l’interface et l’arrêt propre (codexd, enfant de Reprise, s’arrête avec elle ; #545).
        let statusMenu = NSMenu()
        statusMenu.addItem(withTitle: "Ouvrir Reprise", action: #selector(show), keyEquivalent: "").target = self
        statusMenu.addItem(withTitle: "Parler à Reprise…", action: #selector(talkToReprise), keyEquivalent: "").target = self
        statusMenu.addItem(.separator())
        statusMenu.addItem(withTitle: "Quitter Reprise", action: #selector(quit), keyEquivalent: "").target = self
        item.menu = statusMenu
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1010, height: 720), styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView], backing: .buffered, defer: false)
        window.title = "Reprise"
        window.titlebarAppearsTransparent = true
        window.toolbarStyle = .unified
        window.minSize = NSSize(width: 850, height: 590)
        window.isReleasedWhenClosed = false
        window.setFrameAutosaveName("RepriseDashboard")
        window.contentView = NSHostingView(rootView: Dashboard(app: self))
        window.center()
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(workspaceChanged), name: NSWorkspace.didLaunchApplicationNotification, object: nil)
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(workspaceChanged), name: NSWorkspace.didTerminateApplicationNotification, object: nil)
        show()
        if usesBundledRuntime { checkState() } else { refresh(); analyzeLocal() }
        Timer.scheduledTimer(withTimeInterval: 60, repeats: true) { _ in self.refresh() }
        // #496 : les jauges vivent 300 s (max_age_seconds) ; on les relit avant
        // qu'elles ne passent « périmées », au lieu d'attendre « Lire les quotas ».
        Timer.scheduledTimer(withTimeInterval: 240, repeats: true) { _ in if self.stateReady { self.refreshQuotas() } }
        // The generative synthesis is a slow-changing recap: run it far less
        // often than the lightweight refresh (and it is digest-cached anyway).
        Timer.scheduledTimer(withTimeInterval: 1800, repeats: true) { _ in self.analyzeLocal() }
        // App Intent « Parler à Reprise » (#314) : ouvre le panneau, jamais de bascule fermeture.
        NotificationCenter.default.addObserver(forName: .repriseTalkRequested, object: nil, queue: .main) { _ in
            MainActor.assumeIsolated { ComposerController.shared(for: self).show() }
        }
    }
    @objc func show() { window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true) }
    @objc func quit() { stopAndQuit() }
    @objc func talkToReprise() { MainActor.assumeIsolated { ComposerController.shared(for: self).toggle() } }
    /// Chantier ① (issue #263) : arrêt propre depuis l’interface — le scheduler reste
    /// en place ; codexd, enfant de Reprise (#545), est arrêté par applicationWillTerminate.
    /// NSApp.terminate seul : toute note affichée ici ne serait jamais rendue
    /// (la boucle d’événements se ferme aussitôt).
    func stopAndQuit() {
        NSApp.terminate(nil)
    }
    @objc func workspaceChanged() {
        reloadDebounce?.cancel()
        let item = DispatchWorkItem { [weak self] in self?.refresh() }
        reloadDebounce = item
        DispatchQueue.main.asyncAfter(deadline: .now() + 2, execute: item)
    }
    @objc func reload() {
        reloadDebounce?.cancel()
        reloadDebounce = nil
        refresh()
    }
    func execute(_ args: [String]) -> [String: Any]? {
        guard runtimeError == nil, stateReady || ["state-status", "state-plan", "state-apply"].contains(args.first ?? "") else { return nil }
        let timeout: TimeInterval = args.first == "container-service-startup" ? 300   // noyau installé au premier démarrage
            : (args.first == "vault-authorize" || args.first == "rechatgpt-launch") ? 100
            : (["snapshot", "analyze", "search", "codex-threads", "doc-provenance", "doc-provenance-decide", "health-task", "delegation-report", "delegation-history", "claude-code-integration-plan"].contains(args.first ?? "") ? 45 : 15)
        return RepriseProcess.runJSON(
            python: python,
            script: root.appendingPathComponent("reprise"),
            bundled: usesBundledRuntime,
            args: args,
            timeout: timeout
        )
    }
    func loadCodexThreads(summaryThreadID: String? = nil) {
        guard stateReady, !codexThreadsBusy else { return }
        codexThreadsBusy = true
        codexThreadsStatus = summaryThreadID == nil
            ? "Lecture locale des conversations Codex…"
            : "Résumé demandé explicitement…"
        var args = ["codex-threads"]
        if let summaryThreadID { args += ["--summary-thread", summaryThreadID] }
        DispatchQueue.global(qos: .utility).async {
            let result = self.execute(args)
            DispatchQueue.main.async {
                self.codexThreadsBusy = false
                guard let result else {
                    self.codexThreadsStatus = "Consultation indisponible. Les conversations existantes ne sont pas modifiées."
                    return
                }
                if let summaryThreadID {
                    guard result["status"] as? String == "ok" else {
                        self.codexThreadsStatus = "Résumé indisponible."
                        return
                    }
                    if let index = self.codexThreadRows.firstIndex(where: { $0["thread_id"] as? String == summaryThreadID }) {
                        var row = self.codexThreadRows[index]
                        row["summary_status"] = result["summary_status"] as? String ?? "unavailable"
                        if let summary = result["summary"] as? String { row["summary"] = summary }
                        self.codexThreadRows[index] = row
                    }
                    self.codexThreadsStatus = result["summary_status"] as? String == "available"
                        ? "Résumé disponible."
                        : "Résumé indisponible."
                    return
                }
                self.codexThreadRows = result["rows"] as? [[String: Any]] ?? []
                self.codexThreadsStatus = result["status"] as? String == "ok"
                    ? "Consultation locale terminée."
                    : "Consultation indisponible."
            }
        }
    }
    func refresh() {
        guard stateReady else { return }
        running = Set(NSWorkspace.shared.runningApplications.compactMap { $0.bundleIdentifier })
        if busy { refreshPending = true; return }; busy = true
        refreshClaudeSessionsCache()
        let restoreObserver = !observerStartupAttempted
        observerStartupAttempted = true
        DispatchQueue.global(qos: .utility).async {
            let observerStartup = restoreObserver ? self.execute(["claude-observer-restore-default"]) : nil
            let snap = self.execute(["snapshot"])
            let result = snap?["detect"] as? [String: Any]
            let scheduler = snap?["scheduler"] as? [String: Any]
            let connection = snap?["connection"] as? [String: Any]
            let desktopConnection = snap?["desktop_connection"] as? [String: Any]
            let health = snap?["health"] as? [String: Any]
            let quotaKnowledge = snap?["quota_knowledge"] as? [String: Any]
            let antigravityQuota = snap?["antigravity_quota"] as? [String: Any]
            let links = snap?["links"] as? [String: Any]
            let claudeDirect = snap?["claude_direct"] as? [String: Any]
            DispatchQueue.main.async {
                self.busy = false
                if restoreObserver {
                    if observerStartup?["status"] as? String == "ok" {
                        self.observerStartupFailed = false
                        self.refreshClaudeSessionsCache()
                    } else {
                        self.observerStartupFailed = true
                        self.claudeSessionsNote = "Activation de l’observation non confirmée : " + (observerStartup?["status"] as? String ?? "service indisponible")
                    }
                }
                self.scheduler = scheduler ?? [:]
                self.connection = connection ?? [:]
                self.desktopConnection = desktopConnection ?? [:]
                self.desktopRoutesCheckedAt = desktopConnection == nil ? nil : Date()
                self.acceptHealth(health)
                self.quotaKnowledge = quotaKnowledge ?? [:]
                self.antigravityQuota = antigravityQuota ?? [:]
                self.links = links ?? [:]
                self.claudeDirect = claudeDirect ?? [:]
                if !self.connectionLoaded, let connection {
                    self.socketPath = (connection["candidates"] as? [[String: Any]])?.first?["path"] as? String ?? ""
                    self.connectionLoaded = true
                }
                if !self.desktopConnectionLoaded, let desktopConnection {
                    self.desktopSocketPath = desktopConnection["configured_socket"] as? String ?? (desktopConnection["candidates"] as? [[String: Any]])?.first?["path"] as? String ?? ""
                    self.desktopConnectionLoaded = true
                }
                if !self.startupAttempted {
                    self.startupAttempted = true
                    self.startManagedServices()
                }
                if let result { self.snapshot = result; self.lastRefresh = Date() }
                else { self.snapshot["error"] = self.runtimeError ?? "Actualisation indisponible. Les dernières informations restent affichées." }
                self.item.button?.title = self.counters.map { "\($0.1) \($0.3.map(String.init) ?? "—")" }.joined(separator: " · ")
                if self.refreshPending { self.refreshPending = false; self.refresh() }
            }
        }
    }
    func retryObserverStartup() {
        guard !busy else { return }
        observerStartupAttempted = false
        refresh()
    }
    func refreshClaudeSessionsCache() {
        guard !claudeSessionsCacheReadInFlight, !claudeSessionsRefreshInFlight, !claudeSessionsBusy else { return }
        claudeSessionsCacheReadInFlight = true
        let generation = claudeSessionsGeneration
        DispatchQueue.global(qos: .utility).async {
            let result = self.execute(["claude-sessions-status"])
            DispatchQueue.main.async {
                self.claudeSessionsCacheReadInFlight = false
                guard generation == self.claudeSessionsGeneration else { return }
                if let result {
                    self.claudeSessionsStatus = result
                    let route = result["route"] as? [String: Any] ?? [:]
                    if !self.claudeObserverSettingsLoaded, result["status"] as? String == "ok" {
                        self.claudeObserverEnabledDraft = route["enabled"] as? Bool ?? false
                        self.claudeObserverInterval = String(route["interval_seconds"] as? Int ?? 60)
                        self.claudeObserverSettingsLoaded = true
                    }
                    self.refreshClaudeSessionsIfDue(generation: generation)
                }
            }
        }
    }
    func refreshClaudeSessionsIfDue(generation: UInt64) {
        guard generation == claudeSessionsGeneration,
              !claudeSessionsRefreshInFlight, !claudeSessionsBusy,
              (claudeSessionsStatus["route"] as? [String: Any])?["enabled"] as? Bool == true else { return }
        claudeSessionsRefreshInFlight = true
        DispatchQueue.global(qos: .utility).async {
            let result = self.execute(["claude-sessions-status", "--refresh-if-due"])
            DispatchQueue.main.async {
                self.claudeSessionsRefreshInFlight = false
                guard generation == self.claudeSessionsGeneration else { return }
                if let result { self.claudeSessionsStatus = result }
            }
        }
    }
    func refreshClaudeSessions() {
        guard !claudeSessionsBusy else { return }
        runClaudeSessionsCommand(["claude-sessions-status", "--refresh"], note: "Lecture explicite des sessions…")
    }
    func configureClaudeObserver(enabled: Bool) {
        guard !claudeSessionsBusy else { return }
        guard let interval = Int(claudeObserverInterval), (15...3600).contains(interval) else {
            claudeSessionsNote = "L’intervalle doit être compris entre 15 et 3 600 secondes."
            return
        }
        let args = ["claude-observer-config", "--enabled", enabled ? "true" : "false",
                    "--interval-seconds", String(interval)]
        runClaudeSessionsCommand(args, note: enabled ? "Activation de l’observation…" : "Désactivation de l’observation…")
    }
    func registerClaudeSession(remove: Bool = false) {
        guard !claudeSessionsBusy else { return }
        let chatID = claudeSessionChatID.trimmingCharacters(in: .whitespacesAndNewlines)
        guard UUID(uuidString: chatID) != nil else {
            claudeSessionsNote = "Saisissez l’identifiant UUID d’un chat déjà ouvert dans Claude Desktop."
            return
        }
        guard remove || claudeSessionConfirmed else {
            claudeSessionsNote = "Confirmez que ce chat correspond à une session ouverte dans Claude Desktop."
            return
        }
        let args = remove ? ["claude-session-remove", "--chat", chatID] : ["claude-session-register", "--chat", chatID]
        runClaudeSessionsCommand(args, note: remove ? "Retrait de l’association…" : "Enregistrement déclaratif…")
    }
    private func runClaudeSessionsCommand(_ args: [String], note: String) {
        claudeSessionsGeneration &+= 1
        let generation = claudeSessionsGeneration
        claudeSessionsBusy = true
        claudeSessionsNote = note
        DispatchQueue.global(qos: .utility).async {
            let result = self.execute(args)
            DispatchQueue.main.async {
                self.claudeSessionsBusy = false
                guard generation == self.claudeSessionsGeneration else { return }
                if let result {
                    self.claudeSessionsStatus = result
                    let route = result["route"] as? [String: Any] ?? [:]
                    let status = result["status"] as? String ?? "inconnu"
                    if status == "ok" {
                        self.claudeObserverEnabledDraft = route["enabled"] as? Bool ?? false
                        self.claudeObserverInterval = String(route["interval_seconds"] as? Int ?? 60)
                        self.claudeObserverSettingsLoaded = true
                    }
                    self.claudeSessionsNote = status == "ok" ? "État Claude actualisé." : "Opération terminée · état : \(status)."
                    if !((result["route"] as? [String: Any])?["enabled"] as? Bool ?? false) { self.claudeSessionConfirmed = false }
                } else {
                    self.claudeSessionsNote = "Commande Claude indisponible ; l’état précédent est conservé."
                }
            }
        }
    }
    /// #538 : un nom de la vue Liaisons ouvre la configuration qui le concerne.
    func openConfiguration(_ target: String?) {
        guard let target, !target.isEmpty else { return }
        if target == "services" || target.hasPrefix("service:") {   // #576 : page Services (et clones, #581)
            page = "services"
            return
        }
        page = "integrations"
        if target.hasPrefix("connection:") {
            connectionTab = String(target.dropFirst("connection:".count))
            integrationFocus = nil
            DispatchQueue.main.async { self.integrationFocus = "cfg-connections" }
        } else {
            integrationFocus = nil
            DispatchQueue.main.async { self.integrationFocus = target.hasPrefix("connector:") ? "cfg-" + target.replacingOccurrences(of: ":", with: "-") : "cfg-" + target }
        }
    }
    /// `claude` : demande aussi à Claude Code un relevé immédiat (#612) ; sinon le tick s'en charge.
    func refreshQuotas(claude: Bool = false) {
        guard !quotaBusy else { return }
        quotaBusy = true
        DispatchQueue.global(qos: .utility).async {
            let result = self.execute(["quota-status", "--refresh"])
            let agResult = self.execute(["antigravity-quota-status", "--refresh"])
            let claudeState = claude ? self.execute(["claude-quota-status", "--refresh"])?["state"] as? [String: Any] : nil
            DispatchQueue.main.async {
                self.quotaBusy = false
                self.quotaKnowledge = result ?? [:]
                self.antigravityQuota = agResult ?? [:]
                if let claudeState { self.scheduler["claude_quota_state"] = claudeState }
                // #612 : au lancement, codexd démarre après la première lecture ; sans relecture,
                // la jauge Codex resterait « indisponible » jusqu'au minuteur de 240 s.
                if result?["failure"] as? String == "source_unavailable", self.quotaRetries < 3 {
                    self.quotaRetries += 1
                    DispatchQueue.main.asyncAfter(deadline: .now() + 20) { self.refreshQuotas() }
                } else if result?["failure"] as? String != "source_unavailable" {
                    self.quotaRetries = 0
                }
            }
        }
    }
    func openSession(_ row: [String: Any]) {
        let provider = row["provider"] as? String ?? "Codex"
        let rawID = row["id"] as? String ?? row["session"] as? String ?? ""
        let identifier = rawID.hasPrefix(provider + ":") ? String(rawID.dropFirst(provider.count + 1)) : rawID

        navigationNote = ""
        let bundle = Self.applications.first { $0.name == provider }?.bundle
        if provider == "Claude Code" {
            navigationNote = "Les journaux de Claude Code n’identifient pas son terminal ou son éditeur. Ouvrez l’hôte concerné."
            return
        }
        guard let bundle, let application = NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundle) else {
            navigationNote = "Application introuvable pour cette session."
            return
        }
        let configuration = NSWorkspace.OpenConfiguration()
        configuration.activates = true
        if provider == "Codex", let uuid = UUID(uuidString: identifier), let url = URL(string: "codex://threads/" + uuid.uuidString.lowercased()) {
            NSWorkspace.shared.open([url], withApplicationAt: application, configuration: configuration) { _, error in
                if error != nil { DispatchQueue.main.async { self.navigationNote = "Impossible d’ouvrir cette session dans Codex." } }
            }
        } else {
            navigationNote = "Application affichée ; la sélection de cette session reste manuelle."
            NSWorkspace.shared.openApplication(at: application, configuration: configuration) { _, error in
                if error != nil { DispatchQueue.main.async { self.navigationNote = "Impossible d’afficher l’application." } }
            }
        }
    }
    /// Contrôle Santé reçu : vérifié s’il a la forme attendue, sinon périmé.
    @discardableResult
    func acceptHealth(_ health: [String: Any]?) -> Bool {
        if let health,
           health["versions"] is [String: Any],
           health["actions_for_human"] is [String],
           health["stale_log_signatures"] is [String],
           health["needs_relaunch"] is [String],
           health["quick_entry_features"] is [String: Any],
           health["codex_features"] is [String: Any],
           health["codex_anomalies"] is [[String: Any]] {
            self.health = health
            self.healthCheckedAt = Date()
            self.healthState = "verified"
            return true
        }
        self.healthState = self.healthCheckedAt == nil ? "unavailable" : "stale"
        return false
    }
    /// Éléments à examiner du contrôle (#336 V1.1) ; anciens contrôles : actions + anomalies.
    var healthIssueCount: Int {
        if let issues = health["issues"] as? [[String: Any]] { return issues.count }
        let claude = ((health["quick_entry_features"] as? [String: Any])?["anomalies"] as? [String: Any])?["anomalies"] as? [[String: Any]] ?? []
        let codex = health["codex_anomalies"] as? [[String: Any]] ?? []
        return claude.count + codex.count + (health["actions_for_human"] as? [String] ?? []).count
    }
    /// « Résoudre » : commande confirmée, puis nouveau contrôle ; l’élément disparaît ou l’échec s’affiche.
    func resolveHealth(id: String, command: [String]) {
        guard healthResolving == nil, !command.isEmpty else { return }
        healthResolving = id
        healthResolveFailure[id] = nil
        DispatchQueue.global(qos: .utility).async {
            let result = self.execute(command)
            let ok = result?["ok"] as? Bool ?? (result?["status"] as? String == "ok")
            var health = self.execute(["reprise-health"])
            // Socket lent à écouter : deux nouveaux contrôles au plus, une seconde d’écart.
            for _ in 0..<2 where ok && (health?["issues"] as? [[String: Any]] ?? []).contains(where: { $0["id"] as? String == id }) {
                Thread.sleep(forTimeInterval: 1)
                health = self.execute(["reprise-health"])
            }
            DispatchQueue.main.async {
                self.healthResolving = nil
                let verified = self.acceptHealth(health)
                let remaining = (self.health["issues"] as? [[String: Any]] ?? []).contains { $0["id"] as? String == id }
                if !verified || remaining || !ok {
                    let reason = result?["reason"] as? String ?? result?["message"] as? String ?? "Aucune réponse."
                    self.healthResolveFailure[id] = reason
                }
            }
        }
    }
    func createHealthTask(id: String) {
        guard healthResolving == nil else { return }
        healthResolving = id
        healthTaskResult = nil
        perform(["health-task", "--id", id]) { result in
            self.healthResolving = nil
            self.healthTaskResult = (result ?? ["status": "unavailable", "message": "Tâche non écrite."]).merging(["requested": id]) { current, _ in current }
        }
    }
    func perform(_ args: [String], completion: @escaping ([String: Any]?) -> Void) {
        DispatchQueue.global(qos: .utility).async {
            let result = self.execute(args)
            DispatchQueue.main.async { completion(result) }
        }
    }
    func setAutomatic(_ enabled: Bool) {
        perform(["auto-mode", enabled ? "on" : "off"]) { _ in self.refresh() }
    }
    /// #547 : socket de codexd imposé par Reprise ; test seul, plus d'enregistrement de chemin.
    func testConnection() {
        let path = socketPath.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !path.isEmpty, !connectionBusy else { return }
        connectionBusy = true
        connectionNote = "Vérification du service…"
        perform(["server-check", "--socket", path]) { result in
            self.connectionBusy = false
            self.testedSocket = path
            self.connectionVerified = result?["connected"] as? Bool == true
            self.connectionTestedAt = result?["connected"] is Bool ? Date() : nil
            self.connectionNote = result?["reason"] as? String ?? "Vérification indisponible."
        }
    }
    func testDesktopConnection(save: Bool = false) {
        let path = desktopSocketPath.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !path.isEmpty, !desktopConnectionBusy else { return }
        desktopConnectionBusy = true
        desktopConnectionNote = save ? "Vérification et enregistrement…" : "Vérification du service claude-desktopd…"
        perform([save ? "desktop-connection-config" : "desktop-server-check", "--socket", path]) { result in
            self.desktopConnectionBusy = false
            self.desktopTestedSocket = path
            self.desktopConnectionVerified = result?["connected"] as? Bool == true
            self.desktopConnectionTestedAt = result?["connected"] is Bool ? Date() : nil
            self.desktopConnectionNote = result?["reason"] as? String ?? "Vérification indisponible. Configuration conservée."
            if save && result?["saved"] as? Bool == true { self.refresh() }
        }
    }
    func restoreDesktopConnectionDetection() {
        guard !desktopConnectionBusy else { return }
        desktopConnectionBusy = true
        perform(["desktop-connection-config", "--auto"]) { result in
            self.desktopConnectionBusy = false
            self.desktopConnectionVerified = false
            self.desktopTestedSocket = ""
            self.desktopConnectionNote = result?["reason"] as? String ?? "Configuration indisponible."
            self.refresh()
        }
    }
    func desktopAction(_ operation: String) {
        guard !desktopBusy else { return }
        let command: String
        switch operation {
        case "launch", "launch-start": command = "desktop-launch"
        case "start", "stop":
            // #564 : claude-desktopd est un enfant de Reprise ; démarrage et arrêt de cet enfant seulement.
            desktopBusy = true
            desktopNote = operation == "start" ? "Démarrage du service claude-desktopd…" : "Arrêt du service…"
            DispatchQueue.global(qos: .utility).async {
                var detail = ""
                if operation == "stop" {
                    // Daemon d'avant #564 (détaché) : arrêt authentifié par son jeton, jamais de kill.
                    let external = self.quickApplyService.externallyHeld
                    self.quickApplyService.stop()
                    if external {
                        let result = self.execute(["quick-apply-daemon-stop"])
                        detail = result?["reason"] as? String ?? "Arrêt du daemon extérieur non confirmé."
                    }
                } else {
                    self.quickApplyService.start()
                }
                let status = self.quickApplyService.status
                DispatchQueue.main.async {
                    self.desktopBusy = false
                    self.desktopNote = "claude-desktopd : " + App.childStatusLabel(status) + (detail.isEmpty ? "" : " — " + detail)
                    self.refresh()
                }
            }
            return
        default: command = "desktop-status"
        }
        desktopBusy = true
        desktopNote = ["launch", "launch-start"].contains(operation) ? "Ouverture de l’application liée…" : operation == "start" ? "Démarrage du service claude-desktopd…" : operation == "stop" ? "Arrêt du service…" : "Actualisation…"
        perform([command]) { result in
            self.desktopBusy = false
            if operation == "launch-start", result?["ok"] as? Bool == true {
                self.desktopAction("start")
                return
            }
            self.desktopNote = result?["reason"] as? String ?? "Opération non confirmée. Aucun nouvel essai automatique."
            self.refresh()
        }
    }
    func restartChain() {
        guard !chainBusy else { return }
        guard chainSupported else {
            chainNote = "Redémarrage groupé indisponible dans cette distribution ; aucun service modifié."
            return
        }
        chainBusy = true
        chainNote = "Redémarrage de la chaîne en cours…"
        perform(["restart-chain"]) { result in
            self.chainBusy = false
            if result?["status"] as? String == "finished" {
                let output = result?["output"] as? String ?? ""
                self.chainNote = output.isEmpty ? "Chaîne redémarrée." : output
            } else {
                let error = result?["error"] as? String ?? ""
                self.chainNote = error.isEmpty ? "Redémarrage non confirmé. Aucun nouvel essai automatique." : error
            }
            self.refresh()
        }
    }
    func setDesktopStartup(_ enabled: Bool) {
        desktopStartup = enabled
        UserDefaults.standard.set(enabled, forKey: "DesktopLinkedStartup")
    }
    func setSchedulerServiceStartup(_ enabled: Bool) {
        schedulerServiceStartupEnabled = enabled
        UserDefaults.standard.set(enabled, forKey: StartupPreferences.schedulerStartupKey)
    }
    func setQuickApplyStartup(_ enabled: Bool) {
        quickApplyStartupEnabled = enabled
        UserDefaults.standard.set(enabled, forKey: StartupPreferences.quickApplyStartupKey)
    }
    func setCodexdStartup(_ enabled: Bool) {
        codexdStartupEnabled = enabled
        UserDefaults.standard.set(enabled, forKey: StartupPreferences.codexdStartupKey)
    }
    /// codexd (#545) : enfant de Reprise ; démarrage ou arrêt de cet enfant seulement.
    func codexdAction(_ operation: String) {
        DispatchQueue.global(qos: .utility).async {
            if operation == "stop" { self.codexdService.stop() } else { self.codexdService.start() }
            let status = self.codexdService.status
            DispatchQueue.main.async { self.codexdStatus = status; self.refresh() }
        }
    }
    /// Libellé d'un état de ChildService (#564), affiché dans les réglages.
    static func childStatusLabel(_ status: String) -> String {
        switch status {
        case "running": return "actif, enfant de Reprise"
        case "running_external": return "actif hors de Reprise ; reprise en main à son arrêt"
        case "backoff": return "arrêté, relance programmée"
        case "failed": return "en échec : trop d’arrêts rapprochés, relance manuelle requise"
        case "launch_failed": return "lancement impossible"
        case "cli_absent", "runtime_absent", "absent": return "programme absent"
        case "stopped": return "arrêté"
        default: return status
        }
    }
    private func installChildObservers() {
        guard !childObserversInstalled else { return }
        childObserversInstalled = true
        for service in childServices {
            let name = service.spec.name
            service.onChange = { [weak self] status in
                self?.childStatuses[name] = status
                if name == "codexd" { self?.codexdStatus = status }
            }
        }
    }
    func childServiceAction(_ name: String, _ operation: String) {
        guard let service = childServices.first(where: { $0.spec.name == name }) else { return }
        DispatchQueue.global(qos: .utility).async {
            switch operation {
            case "stop": service.stop()
            case "restart": service.restart()
            default: service.start()
            }
        }
    }
    /// #313 : service Apple container, tenu par launchd et partagé avec Claude Desktop. Reprise le démarre
    /// s'il est arrêté et ne l'arrête jamais ; à part des autres services, un échec n'est qu'un avertissement.
    func startContainerService() {
        guard !containerStarting else { return }
        containerStarting = true
        DispatchQueue.global(qos: .utility).async {
            let result = self.execute(["container-service-startup"])
                ?? ["status": "failed", "message": "Démarrage non confirmé. Dans Terminal : container system start."]
            DispatchQueue.main.async {
                self.containerStarting = false
                self.containerStartupResult = result
            }
        }
    }
    func startManagedServices() {
        let schedulerEnabled = schedulerServiceStartupEnabled
        let quickApplyEnabled = quickApplyStartupEnabled
        let appEnabled = desktopStartup
        installChildObservers()
        if codexdStartupEnabled { codexdAction("start") }
        // #564 : checkpoint-completions (compaction DSH) est un enfant de Reprise, lancé à son ouverture.
        if runtimeError == nil { childServiceAction("checkpoint-completions", "start") }
        // #564 lot 2 : holder ChatGPT (et sa copie ReChatGPT) lancé par Reprise, plus jamais à la demande d'un client.
        if runtimeError == nil { childServiceAction("chatgpt-holder", "start") }
        // #564 lot 3 : pont fichiers Meta AI (metaaid) supervisé par Reprise.
        if runtimeError == nil { childServiceAction("metaaid", "start") }
        startContainerService()
        DispatchQueue.global(qos: .utility).async {
            let scheduler = schedulerEnabled
                ? (self.execute(["scheduler-service-startup"]) ?? ["status": "unavailable", "message": "État du planificateur indisponible."])
                : ["status": "disabled_by_user", "message": "Démarrage automatique désactivé dans les préférences."]
            let quickApply: [String: Any]
            if quickApplyEnabled {
                let status = self.quickApplyService.start()   // #564 : enfant de Reprise
                quickApply = ["status": status, "message": "claude-desktopd : " + App.childStatusLabel(status)]
            } else {
                quickApply = ["status": "disabled_by_user", "message": "Démarrage automatique désactivé dans les préférences."]
            }
            let linkedApp = appEnabled
                ? (self.execute(["desktop-launch"]) ?? ["ok": false, "reason": "État de l’application liée indisponible."])
                : ["ok": false, "reason": "Lancement automatique de l’application désactivé dans les préférences."]
            let serviceInspection = self.execute(["scheduler-service-inspect"]) ?? [:]
            DispatchQueue.main.async {
                self.schedulerStartupResult = scheduler
                if !serviceInspection.isEmpty { self.schedulerService = serviceInspection }
                self.quickApplyStartupResult = quickApply
                self.desktopNote = linkedApp["reason"] as? String ?? "État de l’application liée indisponible."
                self.refresh()
            }
        }
    }
    func cloneInspect() {
        cloneReadCommand("clone-inspect", action: "inspect", label: "Inspection")
    }
    func clonePlan() {
        cloneReadCommand("clone-plan", action: "plan", label: "Plan")
    }
    func cloneVerify() {
        cloneReadCommand("clone-verify", action: "verify", label: "Vérification")
    }
    private func cloneReadCommand(_ command: String, action: String, label: String) {
        guard cloneActionBusy.isEmpty else { return }
        cloneActionBusy = action
        perform([command]) { result in
            self.cloneActionBusy = ""
            guard let result = result else {
                self.cloneResultAction = label
                self.cloneResult = [:]
                self.cloneResultAt = Date()
                self.cloneMessage = "Commande \(command) non confirmée. Aucun nouvel essai automatique."
                return
            }
            self.cloneMessage = ""
            self.cloneResult = result
            self.cloneResultAction = label
            self.cloneResultAt = Date()
            if action == "plan" { self.clonePlanShown = result }
            if action == "inspect" { self.cloneInspection = result }
        }
    }
    /// #543 : « Régénérer » = apply --force (copie refaite même conforme ; le holder
    /// ChatGPT rend puis relance ReChatGPT). Le reçu est toujours affiché.
    func cloneApply(names: [String]) {
        guard cloneActionBusy.isEmpty, !names.isEmpty, clonePlanShown != nil else { return }
        cloneActionBusy = "apply"
        cloneApplyMessage = ""
        var args = ["clone-apply", "--force"]
        args.append(contentsOf: names)
        perform(args) { result in
            self.cloneActionBusy = ""
            self.cloneResultAction = "Application"
            if let result = result {
                self.cloneResult = result
                self.cloneMessage = ""
                self.cloneApplyMessage = names.map { Self.cloneReceiptText($0, result[$0] as? [String: Any]) }.joined(separator: "\n")
            } else {
                self.cloneResult = [:]
                self.cloneMessage = "Régénération non confirmée. Aucun nouvel essai automatique."
            }
            self.cloneResultAt = Date()
            self.loadAppClones()
            self.cloneInspect()
        }
    }
    static func cloneReceiptText(_ key: String, _ row: [String: Any]?) -> String {
        let name = key == "rechatgpt" ? "ReChatGPT" : key == "reclaude" ? "ReClaude" : key
        guard let row else { return name + " : aucun reçu." }
        switch row["status"] as? String ?? "" {
        case "applied":
            var text = name + " régénérée"
            if let version = row["target_version"] as? String { text += " · version gelée " + version }
            if row["holder_relaunch"] as? String == "not_confirmed" { text += " · relance par le holder ChatGPT non confirmée" }
            return text + "."
        case "nothing_to_do":
            return name + " est déjà conforme."
        case "refused":
            let reason = row["reason"] as? String ?? ""
            if reason.hasPrefix("target_running") {
                return name + " est encore lancée (fenêtre ou holder ChatGPT) : quittez-la, puis relancez Régénérer."
            }
            switch reason {
            case "target_state_unknown": return "Impossible de savoir si " + name + " est lancée : quittez-la, puis relancez Régénérer."
            case "source_missing": return name + " : l’application originale est absente de /Applications."
            case "disk_low": return name + " : espace disque insuffisant (2 Go libres requis)."
            default: return name + " : régénération refusée (" + reason + ")."
            }
        default:
            return name + " : résultat inattendu."
        }
    }
    /// Chantier ② (issue #263) : « Vérifier tout » — relance réellement la
    /// vérification de chaque composant de la page : connexions, quotas,
    /// clé de chiffrement, santé, liaisons Codex / Claude Desktop / ReMetaAI,
    /// profil Harness et échange avec les clones d'app (AutoClaw).
    /// Les inspections passent par le processus de préparation (une commande
    /// à la fois) : elles sont chaînées par completion, jamais en parallèle.
    func verifyEverything() {
        guard stateReady, !verifyEverythingBusy, !busy, !setupBusy, cloneActionBusy.isEmpty else { return }
        verifyEverythingBusy = true
        verifyEverythingSummary = "Vérification en cours…"
        refresh()
        refreshQuotas(claude: true)
        testConnection()
        testDesktopConnection()
        checkVaultAvailability()
        cloneInspect()
        inspectCodexIntegration {
            self.inspectClaudeIntegration {
                self.inspectMetaaiIntegration {
                    self.inspectAntigravityIntegration {
                        self.inspectIntegration()
                    }
                }
            }
        }
        let deadline = Date().addingTimeInterval(40)
        Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { timer in
            let quiet = !self.busy && !self.connectionBusy && !self.desktopConnectionBusy
                && !self.vaultChecking && !self.quotaBusy && self.cloneActionBusy.isEmpty && !self.setupBusy
            guard quiet || Date() > deadline else { return }
            timer.invalidate()
            // Une liaison est résumée seulement si sa commande a répondu ;
            // sans réponse, elle reste absente du résumé plutôt que déclarée bonne.
            func statutLiaison(_ nom: String, _ result: [String: Any]) -> String? {
                guard !result.isEmpty, let status = result["status"] as? String, !status.isEmpty else { return nil }
                if ["verified", "completed", "ok", "inspected", "clean"].contains(status) { return nom + " vérifiée" }
                if ["failed", "refused", "error", "drift", "unstable"].contains(status) { return nom + " : problème (" + status + ")" }
                return nom + " : " + status
            }
            var parts: [String] = []
            if self.connectionVerified { parts.append("Codex connecté") } else if !self.connectionNote.isEmpty { parts.append("Codex : " + self.connectionNote) }
            if self.desktopConnectionVerified { parts.append("Claude Desktop connecté") } else if !self.desktopConnectionNote.isEmpty { parts.append("Claude Desktop : " + self.desktopConnectionNote) }
            if self.vaultAccessVerified { parts.append("Clé de chiffrement accessible") }
            if let ligne = statutLiaison("Liaison Codex", self.codexIntegrationResult) { parts.append(ligne) }
            if let ligne = statutLiaison("Liaison Claude Desktop", self.claudeIntegrationResult) { parts.append(ligne) }
            if let ligne = statutLiaison("Copie ReMetaAI", self.metaaiIntegrationResult) { parts.append(ligne) }
            if let ligne = statutLiaison("Connecteur Antigravity", self.antigravityIntegrationResult) { parts.append(ligne) }
            if let ligne = statutLiaison("Profil Harness", self.integrationResult ?? [:]) { parts.append(ligne) }
            if let ligne = statutLiaison("Clones d'app", self.cloneResult) { parts.append(ligne) }
            if self.healthVerified {
                let healthCount = self.healthIssueCount
                parts.append(healthCount == 0 ? "Santé : tout est sain" : healthCount == 1 ? "Santé : 1 élément à examiner" : "Santé : \(healthCount) éléments à examiner")
            }
            self.verifyEverythingSummary = parts.isEmpty
                ? "Vérifications relancées ; les conclusions s’affinent dans quelques secondes."
                : parts.joined(separator: " · ")
            self.verifyEverythingBusy = false
        }
    }
    func checkVaultAvailability() {
        guard stateReady, !vaultChecking, !vaultBusy else { return }
        vaultChecking = true
        perform(["vault-check"]) { result in
            self.vaultChecking = false
            self.vaultAvailability = result ?? ["status": "error", "reason": "no_response"]
            self.vaultAvailabilityCheckedAt = result == nil ? nil : Date()
        }
    }
    func authorizeVault() {
        guard stateReady, !vaultBusy else { return }
        vaultBusy = true
        vaultAvailability = [:]
        vaultAvailabilityCheckedAt = nil
        vaultNote = "Autorisation du cache demandée explicitement…"
        perform(["vault-authorize"]) { result in
            self.vaultBusy = false
            self.vaultNote = result?["message"] as? String ?? "Autorisation non confirmée. Réessayez uniquement depuis ce bouton."
            self.checkVaultAvailability()
            self.refresh()
        }
    }
    func analyzeLocal() {
        guard stateReady, !analysisBusy else { return }
        // Throttle: never re-run the generative synthesis more than once / 10 min.
        if Date().timeIntervalSince(lastSynthesisAt) < 600 { return }
        lastSynthesisAt = Date()
        analysisBusy = true
        perform(["analyze"]) { _ in
            self.analysisBusy = false
            self.perform(["local-synthesis"]) { synth in
                self.localSynthesis = synth ?? [:]
                self.refresh()
            }
        }
    }
    func search() {
        let value = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.isEmpty, !searching else { return }
        searching = true
        searchNote = "Recherche locale en cours…"
        perform(["search", String(value.prefix(500))]) { result in
            self.searching = false
            guard let result else { self.searchNote = "Recherche indisponible. Autorisez le cache dans Confidentialité si le Trousseau bloque son accès."; return }
            self.searchHasRun = true
            self.searchResults = result["results"] as? [[String: Any]] ?? []
            if result["semantic_available"] as? Bool != true {
                self.searchNote = "Mots-clés · modèle sémantique indisponible"
            } else if result["semantic_partial"] as? Bool == true {
                self.searchNote = "Mots-clés et recherche sémantique Apple partielle · certains éléments pas encore indexés avec le modèle actuel"
            } else {
                self.searchNote = "Mots-clés et sens voisin (Apple, sur ce Mac) · index chiffré"
            }
        }
    }
    func clearIndex() {
        guard !searching else { return }
        searching = true
        perform(["clear-index"]) { result in
            self.searching = false; self.searchResults = []; self.searchHasRun = false
            self.searchNote = result == nil ? "Nettoyage indisponible. Réessayez." : "Index vidé. Les sessions sont conservées."
        }
    }
}

@main
struct RepriseMain {
    static func main() {
        let application = NSApplication.shared
        application.setActivationPolicy(.accessory)
        let delegate = App()
        application.delegate = delegate
        withExtendedLifetime(delegate) { application.run() }
    }
}

enum BackupGuard {
    static func isBackupPath(_ path: String) -> Bool {
        path.contains("/maintenance/updates/") || path.hasSuffix("/app-before.app")
    }

    static func redirectOrWarnIfRunningFromBackup() -> Bool {
        let currentPath = Bundle.main.bundleURL.standardizedFileURL.path
        guard isBackupPath(currentPath) else { return false }
        let installed = URL(fileURLWithPath: "/Applications/Reprise.app")
        let hasInstalled = FileManager.default.fileExists(atPath: installed.path) && installed.standardizedFileURL.path != currentPath
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = "Reprise ouvert depuis une sauvegarde"
        alert.informativeText = "Cette copie provient d’une ancienne sauvegarde (\(currentPath)) — probablement ouverte via Spotlight ou le Dock."
        if hasInstalled { alert.addButton(withTitle: "Ouvrir /Applications/Reprise.app") }
        alert.addButton(withTitle: "Continuer cette sauvegarde")
        let choice = alert.runModal()
        if hasInstalled && choice == .alertFirstButtonReturn {
            let config = NSWorkspace.OpenConfiguration()
            NSWorkspace.shared.openApplication(at: installed, configuration: config) { _, error in
                DispatchQueue.main.async {
                    if let error {
                        let fail = NSAlert()
                        fail.alertStyle = .critical
                        fail.messageText = "Impossible d’ouvrir /Applications/Reprise.app"
                        fail.informativeText = error.localizedDescription
                        fail.runModal()
                    }
                    NSApp.terminate(nil)
                }
            }
            return true
        }
        return false
    }
}

/// Application unique de la demande d'activation de l'opérateur ; les changements suivants persistent.
enum StartupPreferences {
    static let versionKey = "StartupActivationVersion"
    static let schedulerStartupKey = "SchedulerServiceStartup"
    static let quickApplyStartupKey = "QuickApplyDaemonStartup"
    static let codexdStartupKey = "CodexdStartup"   // #545 : codexd enfant de Reprise
    static func migrate(_ defaults: UserDefaults) {
        let version = defaults.integer(forKey: versionKey)
        if version < 1 { defaults.set(true, forKey: "DesktopLinkedStartup") }
        if version < 2 {
            defaults.set(true, forKey: schedulerStartupKey)
            defaults.set(true, forKey: quickApplyStartupKey)
            defaults.set(2, forKey: versionKey)
        }
        if defaults.integer(forKey: versionKey) < 3 {
            defaults.set(true, forKey: codexdStartupKey)
            defaults.set(3, forKey: versionKey)
        }
    }
    static func startupFlag(_ key: String, defaults: UserDefaults = .standard) -> Bool {
        migrate(defaults)
        return defaults.bool(forKey: key)
    }
}
