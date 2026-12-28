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
