import SwiftUI
import AppKit

/// #576 (demande opérateur 17/12) : services enfants de Reprise gérés « de manière classique »,
/// comme dans le Moniteur d'activité : un tableau, une sélection, des actions et un détail.
/// La page gère son propre défilement (une Table ne se place pas dans un ScrollView).
struct ServiceRow: Identifiable {
    let id: String          // nom du ChildService (codexd, claude-desktopd…)
    let role: String
    let status: String
    let pid: Int32?
    let endpoint: String
    let logPath: String
    let startupKey: String? // nil : lancé avec Reprise, non réglable
    let lastExit: ChildService.Exit?
    let stopConsequence: String
}

enum ServiceStatusDisplay {
    /// Libellé court et ton du badge ; le libellé long (App.childStatusLabel) va dans le détail.
    static func badge(_ status: String) -> (label: String, tone: StatusTone) {
        switch status {
        case "running": return ("Actif", .ok)
        case "running_external": return ("Hors de Reprise", .attention)
        case "backoff": return ("Relance…", .attention)
        case "failed", "launch_failed": return ("En échec", .problem)
        case "cli_absent", "runtime_absent", "absent": return ("Programme absent", .neutral)
        default: return ("Arrêté", .neutral)
        }
    }
    static func canStart(_ status: String) -> Bool {
        ["stopped", "failed", "launch_failed", "backoff", "cli_absent", "runtime_absent", "absent"].contains(status)
    }
    /// « Hors de Reprise » : seul claude-desktopd sait arrêter un daemon extérieur (jeton authentifié) ;
    /// pour les autres, stop() n'agit que sur l'enfant de cette instance.
    static func canStop(_ status: String, service: String) -> Bool {
        status == "running_external" ? service == "claude-desktopd" : ["running", "backoff"].contains(status)
    }
    static func canRestart(_ status: String) -> Bool { status == "running" }
}

extension App {
    /// Lit bridge_root depuis connections/metaai.json (ou défaut réel de metaaid.py si absent ; vide si illisible).
    private static func metaaiBridgeRoot() -> String {
        let cfgPath = NSString(string: "~/Library/Application Support/Reprise/connections/metaai.json").expandingTildeInPath
        if !FileManager.default.fileExists(atPath: cfgPath) {
            return NSString(string: "~/Library/Application Support/Reprise/metaaid-bridge").expandingTildeInPath
        }
        guard let data = FileManager.default.contents(atPath: cfgPath),
              let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            return ""
        }
        if let root = obj["bridge_root"] as? String, !root.isEmpty {
            return NSString(string: root).expandingTildeInPath
        }
        return NSString(string: "~/Library/Application Support/Reprise/metaaid-bridge").expandingTildeInPath
    }

    /// Lignes de la page Services, lues sur chaque ChildService (#576).
    var serviceRows: [ServiceRow] {
        let roles: [String: (String, String, String?, String)] = [
            "codexd": ("experts Codex", CodexDaemon.socketPath, StartupPreferences.codexdStartupKey,
                       "Les délégations Codex échoueront jusqu’au redémarrage."),
            "claude-desktopd": ("Quick Apply", NSString(string: RuntimePaths.quickApplySocket).expandingTildeInPath,
                                StartupPreferences.quickApplyStartupKey, "Quick Apply sera indisponible."),
            "checkpoint-completions": ("compaction DSH", "127.0.0.1:8778", nil,
                                       "La compaction des sessions DSH échouera."),
            "chatgpt-holder": ("holder ChatGPT et copie ReChatGPT",
                               NSString(string: RuntimePaths.chatgptHolderSocket).expandingTildeInPath, nil,
                               "Ferme aussi ReChatGPT ; les délégations ChatGPT échoueront."),
            "metaaid": ("pont fichiers Meta AI",
                        Self.metaaiBridgeRoot(), nil,
                        "Les délégations et revues Meta AI ne seront plus traitées."),
        ]
        return childServices.map { service in
            let name = service.spec.name
            let info = roles[name] ?? (name, "", nil, "")
            return ServiceRow(id: name, role: info.0, status: childStatuses[name] ?? service.status,
                              pid: service.displayPid, endpoint: info.1, logPath: service.spec.logPath,
                              startupKey: info.2, lastExit: service.lastExit, stopConsequence: info.3)
        }
    }
    var failedServiceCount: Int {
        childServices.filter { ["failed", "launch_failed"].contains(childStatuses[$0.spec.name] ?? "") }.count
    }
    func serviceStartupEnabled(_ key: String) -> Bool {
        key == StartupPreferences.codexdStartupKey ? codexdStartupEnabled : quickApplyStartupEnabled
    }
    /// Démarrer / arrêter passent par les chemins historiques quand ils font plus que l'enfant
    /// (codexd : codexdStatus ; claude-desktopd : arrêt authentifié d'un daemon extérieur, desktopNote).
    func serviceAction(_ name: String, _ operation: String) {
        switch (name, operation) {
        case ("codexd", "start"), ("codexd", "stop"): codexdAction(operation)
        case ("claude-desktopd", "start"), ("claude-desktopd", "stop"): desktopAction(operation)
        default: childServiceAction(name, operation)
        }
    }
    func setServiceStartup(_ key: String, _ enabled: Bool) {
        if key == StartupPreferences.codexdStartupKey { setCodexdStartup(enabled) } else { setQuickApplyStartup(enabled) }
    }
}

struct ServicesPage: View {
    @ObservedObject var app: App
    @State private var selection: String?
    @State private var stopCandidate: ServiceRow?

    private var rows: [ServiceRow] { app.serviceRows }
    private var selected: ServiceRow? { rows.first { $0.id == selection } }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 6) {
                Text("Services et clones").font(.largeTitle.weight(.bold)).id("cfg-services")
                Text("Ce que Reprise lance et surveille.")
                    .foregroundStyle(.secondary)
            }
            Table(rows, selection: $selection) {
                TableColumn("État") { row in
                    let badge = ServiceStatusDisplay.badge(row.status)
                    StatusBadge(label: badge.label, tone: badge.tone, context: row.id)
                }.width(min: 110, ideal: 130)
                TableColumn("Service") { row in
                    VStack(alignment: .leading, spacing: 1) {
                        Text(row.id).font(.callout.weight(.semibold))
                        Text(row.role).font(.caption).foregroundStyle(.secondary)
                    }
                }.width(min: 160, ideal: 220)
                TableColumn("PID") { row in
                    Text(row.pid.map(String.init) ?? "—").monospacedDigit()
                }.width(min: 50, ideal: 64)
                TableColumn("Socket / port") { row in
                    Text(abbreviate(row.endpoint)).font(.caption.monospaced()).lineLimit(1).truncationMode(.middle)
                        .help(row.endpoint)
                }.width(min: 160, ideal: 260)
                TableColumn("À l’ouverture") { row in
                    if let key = row.startupKey {
                        Toggle("Démarrer \(row.id) à l’ouverture de Reprise",
                               isOn: Binding(get: { app.serviceStartupEnabled(key) }, set: { app.setServiceStartup(key, $0) }))
                            .labelsHidden().toggleStyle(.switch).controlSize(.small)
                    } else {
                        Text("Toujours").font(.caption).foregroundStyle(.secondary)
                            .help("Lancé avec Reprise, non réglable")
                    }
                }.width(min: 80, ideal: 96)
                TableColumn("Dernière sortie") { row in
                    Text(exitText(row.lastExit)).font(.caption).foregroundStyle(.secondary)
                }.width(min: 110, ideal: 150)
            }
            .contextMenu(forSelectionType: String.self) { ids in
                if let id = ids.first, let row = rows.first(where: { $0.id == id }) { actions(row) }
            }
            // #581 : hauteur ajustée aux lignes (en-tête + lignes de deux textes), sans lignes vides.
            // Mesure à l'écran : en-tête ≈ 28 pt, ligne ≈ 37 pt ; 34 pt par ligne coupait la dernière.
            .frame(height: CGFloat(max(rows.count, 1)) * 40 + 36)
            .accessibilityLabel("Services enfants de Reprise")

            ScrollView {   // le détail reste lisible sur une fenêtre basse
            VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 10) {
                if let row = selected { actions(row) } else {
                    Text("Sélectionnez un service pour agir.").font(.callout).foregroundStyle(.secondary)
                }
                Spacer()
            }
            .buttonStyle(.bordered)

            if let row = selected { detail(row) }
            containerService
            ClientReleasesCard(app: app)  // #865 : releases actives des clients MCP + rechargement propre
                .padding(.top, 8)
            ClonedAppsCard(app: app)  // #581 : copies pilotées par ces services (déplacée d'Intégrations)
                .padding(.top, 8)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .confirmationDialog("Arrêter \(stopCandidate?.id ?? "le service") ?",
                            isPresented: Binding(get: { stopCandidate != nil }, set: { if !$0 { stopCandidate = nil } }),
                            titleVisibility: .visible, presenting: stopCandidate) { row in
            Button("Arrêter \(row.id)", role: .destructive) { app.serviceAction(row.id, "stop") }
            Button("Annuler", role: .cancel) {}
        } message: { row in
            Text(row.stopConsequence + " Reprise ne le relance pas d’elle-même avant sa prochaine ouverture ou un clic sur Démarrer.")
        }
    }

    @ViewBuilder private func actions(_ row: ServiceRow) -> some View {
        Button("Démarrer") { app.serviceAction(row.id, "start") }
            .disabled(!ServiceStatusDisplay.canStart(row.status))
        Button("Arrêter…") { stopCandidate = row }
            .disabled(!ServiceStatusDisplay.canStop(row.status, service: row.id))
        Button("Redémarrer") { app.serviceAction(row.id, "restart") }
            .disabled(!ServiceStatusDisplay.canRestart(row.status))
        Divider()
        Button("Ouvrir le journal") { openLog(row.logPath) }
            .disabled(!FileManager.default.fileExists(atPath: row.logPath))
        Button("Afficher dans le Finder") {
            NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: row.logPath)])
        }.disabled(!FileManager.default.fileExists(atPath: row.logPath))
    }

    /// #313 : service launchd partagé, pas un enfant de Reprise ; d'où une ligne à part, sans arrêt.
    @ViewBuilder private var containerService: some View {
        let status = app.containerStartupResult["status"] as? String ?? ""
        if app.containerStarting {
            InlineStatus(busy: true, message: "Vérification du service container…")
        } else if !status.isEmpty {
            HStack(spacing: 10) {
                switch status {
                case "started", "already_running": StatusBadge(label: "Actif au dernier contrôle", tone: .ok, context: "container")
                case "absent": StatusBadge(label: "Programme absent", tone: .neutral, context: "container")
                default: StatusBadge(label: "Non démarré", tone: .attention, context: "container")
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text("container").font(.callout.weight(.semibold))
                    Text(app.containerStartupResult["message"] as? String ?? "")
                        .font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                }
                Spacer()
                Button("Vérifier et démarrer") { app.startContainerService() }.buttonStyle(.bordered)
            }
        }
    }

    private func detail(_ row: ServiceRow) -> some View {
        SettingsCard(title: row.id, summary: row.role, status: ServiceStatusDisplay.badge(row.status).label,
                     ok: row.status == "running") {
            LabeledContent("État", value: App.childStatusLabel(row.status))
            LabeledContent("PID", value: row.pid.map(String.init) ?? "— (pas un enfant de cette instance)")
            LabeledContent("Socket / port") { Text(row.endpoint).font(.caption.monospaced()).textSelection(.enabled) }
            LabeledContent("Journal") { Text(abbreviate(row.logPath)).font(.caption.monospaced()).textSelection(.enabled) }
            LabeledContent("Dernière sortie", value: exitText(row.lastExit))
            if row.id == "claude-desktopd", !app.desktopNote.isEmpty {
                LabeledContent("Dernière opération", value: app.desktopNote)
            }
            if row.id == "claude-desktopd", !app.quickApplyStartupResult.isEmpty {
                SettingsHint(text: "À l’ouverture de Reprise : \(app.quickApplyStartupResult["status"] as? String ?? "état inconnu")",
                             detail: (app.quickApplyStartupResult["message"] as? String ?? "")
                                + "\nLe greeting du daemon ne prouve pas que le relais de l’application est connecté.")
            }
            SettingsHint(text: "Reprise relance un service arrêté avec un délai croissant ; après plus de 5 arrêts en 10 minutes, elle s’arrête et affiche « En échec ».",
                         detail: "Les services se terminent d’eux-mêmes si Reprise se ferme ou plante (garde-fou d’orphelin, décision opérateur 16/12, #564) ; codexd passe par un intermédiaire qui arrête codex avant de sortir (décision opérateur 17/12, #564). Un service « hors de Reprise » a été lancé en dehors de cette instance : Reprise le surveille et le reprend en main dès qu’il s’arrête ; seul claude-desktopd peut être arrêté d’ici dans cet état (arrêt authentifié par son jeton).",
                         detailLabel: "Supervision")
        }
    }

    private func exitText(_ exit: ChildService.Exit?) -> String {
        guard let exit else { return "—" }
        let time = exit.date.formatted(date: .omitted, time: .shortened)
        return exit.bySignal ? "\(time) · signal \(exit.code)" : "\(time) · code \(exit.code)"
    }

    private func abbreviate(_ path: String) -> String {
        let home = NSHomeDirectory()
        return path.hasPrefix(home) ? "~" + path.dropFirst(home.count) : path
    }

    private func openLog(_ path: String) {
        let console = URL(fileURLWithPath: "/System/Applications/Utilities/Console.app")
        let file = URL(fileURLWithPath: path)
        if FileManager.default.fileExists(atPath: console.path) {
            NSWorkspace.shared.open([file], withApplicationAt: console, configuration: NSWorkspace.OpenConfiguration())
        } else {
            NSWorkspace.shared.open(file)
        }
    }
}

/// #865 : releases actives des clients MCP et rechargement propre (jamais de kill forcé).
struct ClientReleasesCard: View {
    @ObservedObject var app: App
    @State private var loaded: Loaded<[String: Any]> = .idle
    @State private var reloadTargets: [[String: Any]] = []
    @State private var reloadOnlyStale = false
    @State private var showConfirm = false
    @State private var reloading = false
    @State private var note: (String, StatusTone)?

    private static let allowedApps: Set<String> = [
        "DeepSeek Harness.app", "Antigravity.app", "ReClaude.app",
        "Claude.app", "ReChatGPT.app", "ChatGPT.app",
    ]
    private static let allowedBundleIDs: [String: Set<String>] = [
        "dsh": ["com.deepseek.dsh"],
        "antigravity": ["com.google.antigravity"],
        "claude-desktop": ["com.anthropic.claudefordesktop.reprise", "com.anthropic.claudefordesktop"],
        "codex": ["com.reprise.rechatgpt", "com.openai.codex"],
    ]
    private static var allowedRoots: Set<String> {
        [URL(fileURLWithPath: "/Applications").resolvingSymlinksInPath().path,
         URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Applications").resolvingSymlinksInPath().path]
    }

    private var ready: Bool { app.stateReady && !app.setupBusy && app.runtimeError == nil }

    var body: some View {
        SettingsCard(title: "Clients MCP et releases",
                     summary: "Version réellement chargée par chaque client ouvert (lecture seule, sans secret).",
                     status: cardStatus.label, ok: cardStatus.ok) {
            HStack(spacing: 10) {
                Button { load() } label: { Label("Actualiser", systemImage: "arrow.clockwise") }
                    .disabled(!ready || reloading)
                if staleTargets.count > 0 {
                    Button {
                        reloadTargets = staleTargets
                        reloadOnlyStale = true
                        showConfirm = true
                    } label: {
                        Label("Recharger les clients périmés (\(staleTargets.count))…", systemImage: "arrow.triangle.2.circlepath")
                    }
                    .disabled(reloading)
                }
                if reloading { InlineStatus(busy: true, message: "Fermeture propre et relance en cours…") }
                Spacer()
                if case .ready(let report) = loaded, let latest = report["latest_short"] as? String {
                    let full = report["latest_release"] as? String ?? latest
                    let count = report["releases_on_disk"] as? Int ?? 0
                    Text("Dernière : \(latest) · \(count) sur disque")
                        .font(.caption.monospaced()).foregroundStyle(.secondary)
                        .help(full)
                }
            }
            if let note {
                Label(note.0, systemImage: note.1.symbol)
                    .font(.caption).foregroundStyle(note.1.color)
            }
            switch loaded {
            case .idle, .loading:
                InlineStatus(busy: true, message: "Lecture des clients MCP actifs…")
            case .failed(let message):
                FailureNote(message: message, retry: load)
            case .ready(let report):
                content(report)
            }
        }
        .onAppear { if ready, case .idle = loaded { load() } }
        .onChange(of: ready) { _, isReady in if isReady, case .idle = loaded { load() } }
        .confirmationDialog(confirmTitle, isPresented: $showConfirm, titleVisibility: .visible) {
            Button("Quitter et relancer", role: .destructive) {
                let targets = reloadTargets
                let onlyStale = reloadOnlyStale
                reloadTargets = []
                reloadOnlyStale = false
                reloadClients(targets, onlyIfStale: onlyStale)
            }
            Button("Annuler", role: .cancel) { reloadTargets = []; reloadOnlyStale = false }
        } message: {
            Text(confirmMessage)
        }
    }

    private var staleTargets: [[String: Any]] {
        guard case .ready(let report) = loaded else { return [] }
        return (report["clients"] as? [[String: Any]] ?? []).filter {
            let status = $0["status"] as? String ?? ""
            return (status == "stale" || status == "mixed") && ($0["reloadable"] as? Bool == true)
        }
    }

    private var cardStatus: (label: String, ok: Bool) {
        switch loaded {
        case .ready(let report):
            let stale = report["stale_count"] as? Int ?? 0
            if stale > 0 { return ("\(stale) à recharger", false) }
            let unknown = report["unknown_count"] as? Int ?? 0
            if (report["latest_release"] as? String) == nil || unknown > 0 {
                return ("État inconnu", false)
            }
            let clients = report["clients"] as? [[String: Any]] ?? []
            if clients.isEmpty { return ("Aucun client MCP", true) }
            return ("À jour", true)
        case .failed:
            return ("Erreur", false)
        default:
            return ("Lecture…", true)
        }
    }

    private var confirmTitle: String {
        if reloadTargets.count == 1, let name = reloadTargets[0]["name"] as? String {
            return "Quitter et relancer \(name) ?"
        }
        return "Quitter et relancer \(reloadTargets.count) client(s) ?"
    }

    private var confirmMessage: String {
        let details = reloadTargets.map { target -> String in
            let name = target["name"] as? String ?? "?"
            let path = target["app_path"] as? String ?? "—"
            let bid = target["bundle_id"] as? String ?? "?"
            return "\(name) (\(path), \(bid))"
        }.joined(separator: " ; ")
        let hasAgy = reloadTargets.contains { ($0["id"] as? String) == "antigravity" }
        return "Demande proprement de quitter puis rouvre : \(details) (équivalent Cmd+Q, aucun arrêt forcé). Les échanges en cours seront interrompus."
            + (hasAgy ? " Attention : relancer Antigravity interrompt aussi la conversation d’agent active." : "")
    }

    @ViewBuilder private func content(_ report: [String: Any]) -> some View {
        let clients = report["clients"] as? [[String: Any]] ?? []
        if clients.isEmpty {
            Text("Aucun processus MCP (`claude_mcp`, `expert_mcp`, `reprise_gh_mcp`) détecté.")
                .font(.callout).foregroundStyle(.secondary)
        } else {
            VStack(spacing: 0) {
                ForEach(clients.indices, id: \.self) { index in
                    if index > 0 { Divider() }
                    clientRow(clients[index])
                }
            }
        }
        if let metaaid = report["metaaid"] as? [String: Any] {
            Divider()
            HStack(spacing: 10) {
                StatusBadge(label: "LaunchAgent hérité", tone: .attention, context: "metaaid", showsSymbol: false)
                VStack(alignment: .leading, spacing: 1) {
                    Text("metaaid (ReMetaAI)").font(.callout.weight(.semibold))
                    Text("PID \(metaaid["pid"] as? Int ?? 0) · hors Reprise.app · \(formatAge(metaaid["age_s"] as? Int ?? 0))")
                        .font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
            }
            .padding(.vertical, 6)
        }
    }

    @ViewBuilder private func clientRow(_ client: [String: Any]) -> some View {
        let name = client["name"] as? String ?? (client["id"] as? String ?? "?")
        let status = client["status"] as? String ?? "unknown"
        let shortReleases = (client["releases_short"] as? [String] ?? []).joined(separator: ", ")
        let fullReleases = (client["releases"] as? [String] ?? []).joined(separator: "\n")
        let count = client["process_count"] as? Int ?? 0
        let age = client["oldest_age_s"] as? Int ?? 0
        let reloadable = client["reloadable"] as? Bool == true
        let scripts = (client["scripts"] as? [String] ?? []).joined(separator: ", ")
        HStack(alignment: .center, spacing: 12) {
            statusBadge(status, context: name)
            VStack(alignment: .leading, spacing: 2) {
                Text(name).font(.callout.weight(.semibold))
                Text("\(count) proc. · release \(shortReleases.isEmpty ? "—" : shortReleases) · \(formatAge(age))")
                    .font(.caption.monospaced()).foregroundStyle(.secondary)
                    .help(fullReleases + (scripts.isEmpty ? "" : "\n" + scripts))
                if !reloadable && (client["id"] as? String) == "claude-code" {
                    Text("Sessions terminal : redémarrer les sessions claude.").font(.caption2).foregroundStyle(.secondary)
                }
            }
            Spacer()
            if reloadable {
                Button("Quitter et relancer…") {
                    reloadTargets = [client]
                    reloadOnlyStale = false
                    showConfirm = true
                }
                .buttonStyle(.bordered)
                .disabled(reloading)
            }
        }
        .padding(.vertical, 6)
    }

    @ViewBuilder private func statusBadge(_ status: String, context: String) -> some View {
        switch status {
        case "up_to_date": StatusBadge(label: "À jour", tone: .ok, context: context)
        case "stale": StatusBadge(label: "Ancienne version", tone: .attention, context: context)
        case "mixed": StatusBadge(label: "Versions mixtes", tone: .attention, context: context)
        default: StatusBadge(label: "Inconnu", tone: .neutral, context: context)
        }
    }

    private func formatAge(_ seconds: Int) -> String {
        if seconds >= 86400 { return "\(seconds / 86400) j \((seconds % 86400) / 3600) h" }
        if seconds >= 3600 { return "\(seconds / 3600) h \((seconds % 3600) / 60) min" }
        if seconds >= 60 { return "\(seconds / 60) min" }
        return "\(seconds) s"
    }

    private func load() {
        guard ready else { return }
        loaded = .loading
        Task {
            let result = await RepriseCLI.run(["client-releases"])
            if result["status"] as? String == "ok" {
                loaded = .ready(result)
            } else {
                let msg = (result["message"] as? String) ?? (result["error"] as? String) ?? "Lecture des clients impossible."
                loaded = .failed(msg)
            }
        }
    }

    private func validatedBundle(clientID: String, path: String, expectedBundleID: String) -> URL? {
        guard let allowedIDs = Self.allowedBundleIDs[clientID], allowedIDs.contains(expectedBundleID) else { return nil }
        let raw = URL(fileURLWithPath: path)
        guard Self.allowedApps.contains(raw.lastPathComponent),
              (try? raw.resourceValues(forKeys: [.isSymbolicLinkKey]).isSymbolicLink) != true,
              FileManager.default.fileExists(atPath: raw.path) else { return nil }
        let resolved = raw.resolvingSymlinksInPath().standardizedFileURL
        guard Self.allowedApps.contains(resolved.lastPathComponent),
              Self.allowedRoots.contains(resolved.deletingLastPathComponent().path),
              Bundle(url: resolved)?.bundleIdentifier == expectedBundleID else { return nil }
        return resolved
    }

    private func reloadClients(_ targets: [[String: Any]], onlyIfStale: Bool) {
        guard !targets.isEmpty else { return }
        reloading = true
        note = nil
        Task {
            let fresh = await RepriseCLI.run(["client-releases"])
            guard fresh["status"] as? String == "ok" else {
                reloading = false
                note = ("Réinspection impossible avant relance : aucune application fermée.", .problem)
                return
            }
            let freshByID = Dictionary(
                uniqueKeysWithValues: (fresh["clients"] as? [[String: Any]] ?? []).compactMap { row in
                    (row["id"] as? String).map { ($0, row) }
                }
            )
            var reloaded: [String] = []
            var skipped: [String] = []
            var closed: [String] = []
            var pending: [String] = []
            for target in targets {
                guard let clientID = target["id"] as? String else { continue }
                let name = target["name"] as? String ?? clientID
                guard let current = freshByID[clientID],
                      current["reloadable"] as? Bool == true,
                      let path = current["app_path"] as? String,
                      let bundleID = current["bundle_id"] as? String,
                      path == (target["app_path"] as? String),
                      bundleID == (target["bundle_id"] as? String),
                      let url = validatedBundle(clientID: clientID, path: path, expectedBundleID: bundleID) else {
                    skipped.append("\(name) (état modifié ou chemin refusé)")
                    continue
                }
                let currentStatus = current["status"] as? String ?? "unknown"
                if onlyIfStale && currentStatus != "stale" && currentStatus != "mixed" {
                    skipped.append("\(name) (déjà à jour)")
                    continue
                }
                let running = NSWorkspace.shared.runningApplications.filter {
                    $0.bundleURL?.resolvingSymlinksInPath().standardizedFileURL.path == url.path
                        && $0.bundleIdentifier == bundleID
                        && $0.bundleIdentifier != Bundle.main.bundleIdentifier
                }
                guard !running.isEmpty else {
                    closed.append(name)
                    continue
                }
                for proc in running { _ = proc.terminate() }
                let deadline = Date().addingTimeInterval(15)
                while Date() < deadline {
                    if running.allSatisfy({ $0.isTerminated }) { break }
                    try? await Task.sleep(nanoseconds: 250_000_000)
                }
                let ok: Bool
                if running.allSatisfy({ $0.isTerminated }) {
                    let config = NSWorkspace.OpenConfiguration()
                    ok = (try? await NSWorkspace.shared.openApplication(at: url, configuration: config)) != nil
                } else {
                    ok = false
                }
                if ok { reloaded.append(name) } else { pending.append(name) }
            }
            reloading = false
            var parts: [String] = []
            if !reloaded.isEmpty { parts.append("Relancé : " + reloaded.joined(separator: ", ")) }
            if !closed.isEmpty { parts.append("Déjà fermée (non relancée) : " + closed.joined(separator: ", ")) }
            if !skipped.isEmpty { parts.append("Ignoré : " + skipped.joined(separator: ", ")) }
            if !pending.isEmpty { parts.append("Relance incomplète : " + pending.joined(separator: ", ")) }
            let tone: StatusTone = pending.isEmpty ? (parts.isEmpty ? .neutral : .ok) : .attention
            note = (parts.isEmpty ? "Aucune action effectuée." : parts.joined(separator: " · ") + ".", tone)
            try? await Task.sleep(nanoseconds: 2_000_000_000)
            load()
        }
    }
}
