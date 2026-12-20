import AppKit
import SwiftUI

/// Outil de dev (comme REPRISE_PAGE, #463) : REPRISE_ANCHOR=<nom> fait défiler
/// la page jusqu'à cette ancre au lancement, pour les captures sans Accessibilité.
struct LaunchScrollAnchor: NSViewRepresentable {
    let name: String
    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        if ProcessInfo.processInfo.environment["REPRISE_ANCHOR"] == name {
            // Délai : les cartes au-dessus se remplissent après le premier rendu ; second passage
            // à 14 s car la carte des agents grandit encore après 6 s et repousse l'ancre (#612).
            for delay in [6.0, 14.0] {
                DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak view] in
                    guard let view, let scroll = view.enclosingScrollView, let document = scroll.documentView else { return }
                    let frame = view.convert(view.bounds, to: document)
                    let visible = scroll.contentView.bounds.height
                    let top = document.isFlipped ? frame.minY - 16 : frame.maxY + 16 - visible
                    scroll.contentView.scroll(to: NSPoint(x: 0, y: max(0, top)))
                    scroll.reflectScrolledClipView(scroll.contentView)
                }
            }
        }
        return view
    }
    func updateNSView(_ nsView: NSView, context: Context) {}
}

/// #496 : les trois applications clonées (ReChatGPT, ReClaude, ReMetaAI)
/// regroupées dans une seule carte homogène. Une seule action de lecture,
/// « Vérifier » (clone-inspect + état de la copie ReMetaAI), lancée aussi à
/// l'ouverture ; « Régénérer… » passe toujours par un plan puis une confirmation.
struct ClonedAppsCard: View {
    @ObservedObject var app: App
    @State private var recreateCandidate = ""
    @State private var recreateOffered = false

    private struct Spec {
        let key: String        // clé du manifeste app-clones ou "remetaai"
        let name: String
        let role: String
        let symbol: String
    }
    private let specs = [
        Spec(key: "rechatgpt", name: "ReChatGPT", role: "Délégation vers ChatGPT", symbol: "bubble.left.and.bubble.right"),
        Spec(key: "reclaude", name: "ReClaude", role: "Quick Apply vers Claude Desktop", symbol: "text.bubble"),
        Spec(key: "remetaai", name: "ReMetaAI", role: "Délégation vers Meta AI", symbol: "sparkles"),
    ]

    private var ready: Bool { app.stateReady && !app.setupBusy && app.runtimeError == nil }
    private var busy: Bool { !app.cloneActionBusy.isEmpty }

    func verify() {
        guard ready, !busy else { return }
        app.loadAppClones()
        app.cloneInspect()
        app.inspectMetaaiIntegration()
    }

    var body: some View {
        SettingsCard(title: "Applications clonées", summary: "Copies figées pilotées par Reprise ; l’original reste intact.",
                     status: overallLabel, ok: overallOK) {
            HStack(spacing: 10) {
                Button { verify() } label: { Label("Vérifier", systemImage: "checkmark.seal") }
                    .disabled(!ready || busy)
                if busy { InlineStatus(busy: true, message: busyLabel) }
                Spacer()
                if let total = extraSpace {
                    Text("Espace en plus des originaux : " + Self.bytes(total))
                        .font(.callout).foregroundStyle(.secondary)
                        .help("Blocs propres aux copies. Un clone APFS partage le reste avec l’application originale.")
                }
            }
            VStack(spacing: 0) {
                ForEach(Array(specs.enumerated()), id: \.offset) { index, spec in
                    if index > 0 { Divider() }
                    row(spec)
                }
            }
            if !app.cloneMessage.isEmpty {
                InlineStatus(busy: false, message: app.cloneMessage)
            }
            if !app.cloneApplyMessage.isEmpty {
                InlineStatus(busy: false, message: app.cloneApplyMessage)
            }
            if let plan = app.metaaiIntegrationPlan {
                SettingsHint(text: plan["feasible"] as? Bool == true ? "Régénération de ReMetaAI prête ; elle attend votre accord." : "Régénération de ReMetaAI bloquée — lisez le détail.",
                             detail: Self.detail(plan), detailLabel: "Plan exact")
                ConfirmApply(title: ConfirmApply.changesTitle(plan), heading: "Régénérer la copie ReMetaAI ?",
                             detail: Self.detail(plan), note: "Quittez Meta AI avant d’appliquer.") {
                    app.metaaiIntegrationAcknowledged = true
                    app.applyMetaaiIntegration()
                }
            }
        }
        .onAppear { verify() }
        // L'état de l'app arrive après le premier rendu : on vérifie dès qu'il est prêt.
        .onChange(of: ready) { _, isReady in if isReady && app.cloneInspection.isEmpty { verify() } }
        .background(LaunchScrollAnchor(name: "cloned-apps"))
        .onChange(of: app.clonePlanShown != nil) { _, shown in
            if shown && !recreateCandidate.isEmpty { recreateOffered = true }
        }
        .confirmationDialog("Régénérer \(recreateCandidate) ?", isPresented: $recreateOffered, titleVisibility: .visible) {
            Button("Régénérer \(recreateCandidate)", role: .destructive) {
                app.cloneApply(names: [recreateCandidate])
                recreateCandidate = ""
            }
            Button("Annuler", role: .cancel) { recreateCandidate = "" }
        } message: {
            Text("La copie est refaite depuis l’application originale, ré-identifiée, signée puis gelée (pas de mise à jour automatique). L’original reste intact. Si le holder ChatGPT garde ReChatGPT ouverte, Reprise la lui reprend puis la relance.")
        }
    }

    // MARK: - Ligne

    @ViewBuilder private func row(_ spec: Spec) -> some View {
        let state = rowState(spec)
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: spec.symbol)
                .font(.title3).frame(width: 30, height: 30)
                .foregroundStyle(.tint)
                .background(Circle().fill(Color.accentColor.opacity(0.12)))
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 8) {
                    Text(spec.name).font(.headline)
                    StatusBadge(label: state.label, tone: state.tone)
                    if let running = state.running {
                        Text(running ? "Ouverte" : "Fermée").font(.caption).foregroundStyle(.secondary)
                    }
                }
                Text(spec.role).font(.callout).foregroundStyle(.secondary)
                if let disk = diskLine(spec) {
                    Text(disk).font(.caption).foregroundStyle(.secondary)
                }
                if !state.detail.isEmpty {
                    Text(state.detail).font(.caption).foregroundStyle(state.tone == .ok ? Color.secondary : state.tone.color)
                        .textSelection(.enabled)
                }
            }
            Spacer(minLength: 8)
            HStack(spacing: 8) {
                Button("Ouvrir") { open(spec) }
                    .disabled(state.present == false)
                Button("Régénérer…") { recreate(spec) }
                    .disabled(!ready || busy)
            }
        }
        .padding(.vertical, 10)
    }

    private struct RowState {
        var label: String
        var tone: StatusTone
        var detail: String
        var running: Bool?
        var present: Bool?
    }

    private func rowState(_ spec: Spec) -> RowState {
        if spec.key == "remetaai" {
            let result = app.metaaiIntegrationResult
            if result.isEmpty { return RowState(label: "Non vérifiée", tone: .attention, detail: "", running: nil, present: nil) }
            let ok = result["ok"] as? Bool == true
            return RowState(label: ok ? "Conforme" : (result["status_label"] as? String ?? "À vérifier"),
                            tone: ok ? .ok : .attention,
                            detail: ok ? "" : (result["message"] as? String ?? ""), running: nil, present: nil)
        }
        guard let info = app.cloneInspection[spec.key] as? [String: Any] else {
            return RowState(label: app.cloneInspection.isEmpty ? "Non vérifiée" : "Absente",
                            tone: .attention, detail: "", running: nil,
                            present: app.cloneInspection.isEmpty ? nil : false)
        }
        let present = info["present"] as? Bool ?? false
        let running = info["running_pid"] is Int
        let issues = info["issues"] as? [String] ?? []
        var parts: [String] = []
        let frozen = info["frozen_version"] as? String ?? ""
        let source = info["source_version"] as? String ?? ""
        if !frozen.isEmpty { parts.append("Version gelée " + frozen) }
        if info["upstream_newer"] as? Bool == true, !source.isEmpty { parts.append("original plus récent : " + source) }
        parts.append(contentsOf: issues.map(Self.issueLabel))
        let tone: StatusTone = !present ? .problem : (issues.isEmpty ? .ok : .attention)
        let label = !present ? "Absente" : (issues.isEmpty ? "Conforme" : "À régénérer")
        return RowState(label: label, tone: tone, detail: parts.joined(separator: " · "), running: running, present: present)
    }

    static func issueLabel(_ code: String) -> String {
        switch code {
        case "update-off": return "mises à jour automatiques non coupées"
        case "updater-off": return "module de mise à jour présent"
        case "refresh": return "régénération conseillée"
        case "signature": return "signature invalide"
        case "identity": return "identité de l’app incorrecte"
        default: return code
        }
    }

    // MARK: - Actions

    private func open(_ spec: Spec) {
        switch spec.key {
        case "reclaude":
            app.desktopAction("launch")
        case "rechatgpt":
            // Le holder (enfant de Reprise, #564) possède l’instance dédiée : on le démarre s’il
            // est arrêté, puis on passe par la commande prévue, qui attend son socket.
            app.childServiceAction("chatgpt-holder", "start")
            app.perform(["rechatgpt-launch"]) { _ in }
        default:
            let url = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Applications/\(spec.name).app")
            let configuration = NSWorkspace.OpenConfiguration()
            configuration.activates = false
            NSWorkspace.shared.openApplication(at: url, configuration: configuration) { _, _ in }
        }
    }

    private func recreate(_ spec: Spec) {
        if spec.key == "remetaai" {
            app.previewMetaaiIntegration()
        } else {
            recreateCandidate = spec.key
            app.clonePlanShown = nil  // un nouveau plan rouvre toujours la confirmation
            app.clonePlan()
        }
    }

    // MARK: - Espace disque (#581)

    private func disk(_ spec: Spec) -> [String: Any]? {
        (app.cloneInspection[spec.key] as? [String: Any])?["disk"] as? [String: Any]
    }

    private func diskLine(_ spec: Spec) -> String? {
        guard let disk = disk(spec), let own = disk["private_bytes"] as? Int else { return nil }
        let shared = disk["shared_bytes"] as? Int ?? 0
        switch disk["apfs"] as? String {
        case "clone": return "Clone APFS · \(Self.bytes(own)) en propre, \(Self.bytes(shared)) partagés avec l’original"
        case "copy": return "Copie complète, pas un clone APFS · \(Self.bytes(own))"
        default: return "Partage APFS non mesurable · \(Self.bytes(own)) au plus"
        }
    }

    private var extraSpace: Int? {
        let values = specs.compactMap { disk($0)?["private_bytes"] as? Int }
        return values.isEmpty ? nil : values.reduce(0, +)
    }

    static func bytes(_ count: Int) -> String {
        ByteCountFormatter.string(fromByteCount: Int64(count), countStyle: .file)
    }

    // MARK: - Synthèse

    private var busyLabel: String {
        switch app.cloneActionBusy {
        case "inspect": return "Vérification…"
        case "plan": return "Préparation du plan…"
        case "apply": return "Régénération en cours…"
        default: return "En cours…"
        }
    }

    private var overallOK: Bool { specs.allSatisfy { rowState($0).tone == .ok } }
    private var overallLabel: String {
        let states = specs.map { rowState($0) }
        let todo = states.filter { $0.tone != .ok }.count
        return todo == 0 ? "3 conformes" : "\(todo) à traiter"
    }

    static func detail(_ value: Any) -> String {
        if let text = value as? String { return text }
        guard JSONSerialization.isValidJSONObject(value),
              let data = try? JSONSerialization.data(withJSONObject: value, options: [.prettyPrinted, .sortedKeys]),
              let text = String(data: data, encoding: .utf8) else { return String(describing: value) }
        return text
    }
}
