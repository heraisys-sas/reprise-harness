import AppKit
import Foundation
import SwiftUI

// #420 (lot L5 de #411) : Pilotage des projets et des dépôts, Routage (personas),
// Hypervision (arrêts quota/saturation). Chaque écran dit à quoi il sert, chaque
// état porte un texte (jamais la couleur seule) et « non mesuré » / « non lu »
// remplace toute valeur supposée. Les données viennent du CLI \`reprise\` (JSON).

enum RepriseCLI {
    static let activityPrefix = "reprise-activity: "

    /// Lance \`reprise <args>\` hors main actor ; renvoie le JSON même en cas de refus (code ≠ 0).
    /// `input` (JSON) passe par stdin, jamais par argv : une demande peut contenir un secret.
    /// `onActivity` : avancement écrit ligne à ligne sur stderr (project_commands.ACTIVITY_PREFIX).
    static func run(_ args: [String], timeout: TimeInterval = 90, input: [String: Any]? = nil,
                    timeoutMessage: String = "Délai dépassé : la lecture a été arrêtée.",
                    handle: RepriseProcess.StopHandle? = nil, onActivity: (@Sendable (String) -> Void)? = nil) async -> [String: Any] {
        let context = await MainActor.run { () -> (String, URL, Bool)? in
            guard let app = NSApp.delegate as? App, app.runtimeError == nil, app.stateReady else { return nil }
            return (app.python, app.root, app.usesBundledRuntime)
        }
        guard let (python, root, bundled) = context else {
            return ["status": "failed", "message": "Reprise prépare encore son état local. Réessayez dans un instant."]
        }
        return await Task.detached(priority: .userInitiated) { () -> [String: Any] in
            let body = input.flatMap { try? JSONSerialization.data(withJSONObject: $0) }
            guard let output = RepriseProcess.runSync(
                python: python,
                script: root.appendingPathComponent("reprise"),
                bundled: bundled,
                args: args,
                input: body,
                timeout: timeout,
                captureStderr: true,
                onStderrLine: onActivity.map { report in
                    { line in if line.hasPrefix(activityPrefix) { report(String(line.dropFirst(activityPrefix.count))) } }
                },
                handle: handle
            ) else {
                return ["status": "failed", "message": "Impossible de lancer Reprise."]
            }
            let diagnostic = (String(data: output.stderr, encoding: .utf8) ?? "")
                .split(separator: "\n", omittingEmptySubsequences: false).filter { !$0.hasPrefix(activityPrefix) }.joined(separator: "\n")
            if var object = (try? JSONSerialization.jsonObject(with: output.stdout)) as? [String: Any] {
                if object["status"] as? String != "ok", !diagnostic.isEmpty { object["diagnostic"] = String(diagnostic.suffix(1500)) }
                return object
            }
            return ["status": "failed", "message": output.terminationReason == .uncaughtSignal
                        ? timeoutMessage
                        : "Réponse illisible de Reprise.", "diagnostic": String(diagnostic.suffix(1500))]
        }.value
    }
}

extension RepriseCLI {
    /// Ligne de commande à coller dans Terminal (écritures opérateur : confirmation au terminal, #438).
    @MainActor static func commandLine(_ args: [String]) -> String {
        let root = (NSApp.delegate as? App)?.root.appendingPathComponent("reprise").path ?? "reprise"
        return ([root] + args).map { "'" + $0.replacingOccurrences(of: "'", with: "'\\''") + "'" }.joined(separator: " ")
    }
}

/// Résultat d'un chargement : en cours, prêt, ou refus expliqué.
enum Loaded<Value> {
    case idle, loading, ready(Value), failed(String)
}

/// Explication en une phrase, en tête de chaque écran (contrat #118 : état → actions → avancé).
struct PageIntro: View {
    var what: String
    var why: String? = nil
    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(what).font(.callout)
            if let why { Text(why).font(.caption).foregroundStyle(.secondary) }
        }
        .fixedSize(horizontal: false, vertical: true)
    }
}

/// Message d'erreur lisible, avec le détail technique repliable.
struct FailureNote: View {
    var message: String
    var diagnostic: String? = nil
    var retry: (() -> Void)? = nil
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Label(message, systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
            if let diagnostic, !diagnostic.isEmpty {
                DisclosureGroup("Détail technique") { Text(diagnostic).font(.caption.monospaced()).textSelection(.enabled) }
                    .font(.caption)
            }
            if let retry { Button("Réessayer", action: retry) }
        }
    }
}

/// Glossaire contextuel : un terme technique expliqué au survol et à VoiceOver.
struct Term: View {
    var text: String
    var explanation: String
    var body: some View {
        Text(text).underline(pattern: .dot).help(explanation).accessibilityHint(explanation)
    }
}

/// Moteur de disposition horizontale avec retour automatique à la ligne.
private struct FlowLayout: SwiftUI.Layout {
    var spacing: CGFloat = 6
    var lineSpacing: CGFloat = 6

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .greatestFiniteMagnitude
        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowHeight: CGFloat = 0
        var usedWidth: CGFloat = 0
        for subview in subviews {
            let size = subview.sizeThatFits(.unspecified)
            if x > 0 && x + size.width > maxWidth {
                x = 0
                y += rowHeight + lineSpacing
                rowHeight = 0
            }
            usedWidth = max(usedWidth, x + size.width)
            rowHeight = max(rowHeight, size.height)
            x += size.width + spacing
        }
        return CGSize(width: min(usedWidth, maxWidth), height: y + rowHeight)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX
        var y = bounds.minY
        var rowHeight: CGFloat = 0
        for subview in subviews {
            let size = subview.sizeThatFits(.unspecified)
            if x > bounds.minX && x + size.width > bounds.maxX {
                x = bounds.minX
                y += rowHeight + lineSpacing
                rowHeight = 0
            }
            subview.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(size))
            rowHeight = max(rowHeight, size.height)
            x += size.width + spacing
        }
    }
}

/// Disposition horizontale avec retour automatique à la ligne (badges, actions étroites).
struct WrappingHStack<Content: View>: View {
    var spacing: CGFloat = 6
    var lineSpacing: CGFloat = 6
    @ViewBuilder var content: () -> Content

    var body: some View {
        FlowLayout(spacing: spacing, lineSpacing: lineSpacing).callAsFunction(content)
    }
}

/// Libellés français partagés entre PhasesView, TemplatesPage et TemplateEditor (#879).
enum StepMetaLabels {
    static let executionModes = ["single", "council", "lanes", "review_panel"]
    static let shipPolicies = ["no_blocker", "all_approve", "majority", "operator_signoff"]

    static func executionMode(_ raw: String) -> String {
        switch raw {
        case "single": return "Individuel"
        case "council": return "Conseil anonyme"
        case "lanes": return "Couloirs parallèles"
        case "review_panel": return "Panel de revue"
        default: return raw
        }
    }

    static func shipPolicy(_ raw: String) -> String {
        switch raw {
        case "no_blocker": return "Sans bloquant"
        case "all_approve": return "Accord unanime"
        case "majority": return "Majorité"
        case "operator_signoff": return "Validation opérateur"
        default: return raw
        }
    }

    static func shipAdapter(_ raw: String) -> String {
        switch raw {
        case "git_pr": return "PR Git"
        case "export_archive": return "Archive figée"
        case "operator_signoff": return "Validation opérateur"
        default: return raw
        }
    }

    static func spaceKind(_ raw: String, encrypted: Bool) -> String {
        switch raw {
        case "git": return encrypted ? "Dépôt Git chiffré" : "Dépôt Git"
        case "folder": return encrypted ? "Dossier chiffré" : "Dossier"
        case "external": return encrypted ? "Externe chiffré" : "Externe"
        default: return encrypted ? "\(raw) (chiffré)" : raw
        }
    }

    static func rightProfile(_ raw: String) -> String {
        switch raw {
        case "read_only": return "Lecture seule"
        case "write_scoped": return "Écriture bornée"
        case "verify_only": return "Vérification seule"
        case "external_write": return "Écriture externe"
        case "operator_approve": return "Approbation opérateur"
        default: return raw
        }
    }

    static func councilStage(_ raw: String) -> String {
        switch raw {
        case "propose": return "Proposer"
        case "anonymise": return "Anonymiser"
        case "blind_vote": return "Vote anonyme"
        case "merge": return "Fusionner"
        default: return raw
        }
    }

    static func verifierKind(_ raw: String) -> String {
        switch raw {
        case "argv": return "Commande"
        case "builtin": return "Contrôle intégré"
        case "none": return "Aucun contrôle auto"
        default: return raw
        }
    }

    static func phaseOverride(_ raw: String) -> String {
        switch raw {
        case "lancement": return "Lancement"
        case "stabilisation": return "Stabilisation"
        case "cloture_comptable": return "Clôture comptable"
        default: return raw
        }
    }

    static func deliverableOverride(_ raw: String) -> String {
        switch raw {
        case "chemins_sensibles": return "Chemins sensibles"
        case "publication_externe": return "Publication externe"
        default: return raw
        }
    }
}

/// Badges lisibles d'une étape de cycle (partagés entre PhasesView et Gabarits).
struct StepMetaBadges: View {
    var step: [String: Any]
    var showSingle = false

    var body: some View {
        let mode = step["execution_mode"] as? String
        let fresh = step["fresh_context"] as? Bool == true
        let policy = step["ship_policy"] as? String
        let maxCycles = step["max_cycles"] as? Int
        let adapters = step["ship_adapters"] as? [String] ?? []
        let verifiers = step["verifiers"] as? [[String: Any]] ?? []
        let hasMode = mode.map { showSingle || $0 != "single" } ?? false
        if hasMode || fresh || policy != nil || maxCycles != nil || !adapters.isEmpty || !verifiers.isEmpty {
            WrappingHStack(spacing: 5, lineSpacing: 4) {
                if let mode, showSingle || mode != "single" {
                    StatusBadge(label: StepMetaLabels.executionMode(mode),
                                tone: mode == "single" ? .neutral : .ok,
                                context: "Mode",
                                showsSymbol: mode != "single")
                        .help("Identifiant technique : \(mode)")
                }
                if fresh {
                    StatusBadge(label: "Contexte vierge", tone: .ok, context: "Isolation", showsSymbol: true)
                        .help("Identifiant technique : fresh_context=true")
                }
                if let policy {
                    StatusBadge(label: StepMetaLabels.shipPolicy(policy),
                                tone: policy == "all_approve" ? .attention : .neutral,
                                context: "Politique de sortie",
                                showsSymbol: policy == "all_approve")
                        .help("Identifiant technique : \(policy)")
                }
                if let maxCycles {
                    Term(text: "max \(maxCycles) \(maxCycles > 1 ? "cycles" : "cycle")",
                         explanation: "Nombre maximal de boucles revue/correction (\(maxCycles)).")
                        .font(.caption2).foregroundStyle(.secondary)
                }
                if !adapters.isEmpty {
                    let translated = adapters.map(StepMetaLabels.shipAdapter).joined(separator: ", ")
                    Term(text: "Sortie : \(translated)",
                         explanation: "Adaptateurs techniques : \(adapters.joined(separator: ", "))")
                        .font(.caption2).foregroundStyle(.secondary)
                }
                if !verifiers.isEmpty {
                    Term(text: "\(verifiers.count) vérif.",
                         explanation: "Ouvrez « Détails techniques » pour voir chaque contrôle automatique.")
                        .font(.caption2).foregroundStyle(.secondary)
                }
            }
        }
    }
}

private func failure(_ result: [String: Any]) -> String {
    (result["message"] as? String) ?? (result["error"] as? String) ?? "Reprise a refusé la demande sans motif lisible."
}

// MARK: - Pilotage des projets et des dépôts

struct ProjectsPage: View {
    @ObservedObject var app: App
    @State private var projects: Loaded<[[String: Any]]> = .idle
    @State private var loadDiagnostic: String?
    @State private var selected: String?
    @State private var adding = false
    @State private var onboardingWorkflow: (projectID: String, domain: String)?
    @State private var loadGeneration: UInt64 = 0
    @State private var refreshTick = 0

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            headerBar
                .padding(.horizontal, Layout.pagePadding)
                .padding(.top, 20)
            switch projects {
            case .idle, .loading:
                InlineStatus(busy: true, message: "Lecture des projets…")
                    .padding(.horizontal, Layout.pagePadding)
                Spacer(minLength: 0)
            case .failed(let message):
                FailureNote(message: message, diagnostic: loadDiagnostic, retry: { refreshTick += 1 })
                    .padding(.horizontal, Layout.pagePadding)
                Spacer(minLength: 0)
            case .ready(let rows) where rows.isEmpty:
                Surface {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Aucun projet enregistré").font(.headline)
                        Text("Choisissez un dépôt Git déjà présent sur ce Mac : Reprise le suit sans rien y modifier.").font(.callout)
                        Button("Nouveau projet…") { adding = true }
                    }
                }
                .padding(.horizontal, Layout.pagePadding)
                Spacer(minLength: 0)
            case .ready(let rows):
                if let id = selected, let project = rows.first(where: { $0["id"] as? String == id }) {
                    ProjectSheet(app: app, project: project, onChanged: { refreshTick += 1 }).id(id)
                } else {
                    Spacer(minLength: 0)
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .task(id: refreshTick) { await load() }
        .sheet(isPresented: $adding) {
            AddRepositorySheet { created, domain in
                adding = false
                if let created {
                    selected = created
                    refreshTick += 1
                    if let domain {
                        onboardingWorkflow = (created, domain)
                    }
                }
            }
        }
        .sheet(isPresented: Binding(
            get: { onboardingWorkflow != nil },
            set: { if !$0 { onboardingWorkflow = nil } }
        )) {
            if let pending = onboardingWorkflow {
                WorkflowEditor(projectID: pending.projectID, initialSuperTeamDomain: pending.domain) { changed in
                    onboardingWorkflow = nil
                    if changed { refreshTick += 1 }
                }
            }
        }
    }

    private var headerBar: some View {
        let projectRows: [[String: Any]] = {
            if case .ready(let rows) = projects { return rows }
            return []
        }()
        return ViewThatFits(in: .horizontal) {
            HStack(spacing: 12) {
                Text("Projets").font(.title2.weight(.bold))
                if !projectRows.isEmpty { projectPicker(projectRows) }
                Spacer(minLength: 8)
                projectHeaderButtons
            }
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 12) {
                    Text("Projets").font(.title2.weight(.bold))
                    if !projectRows.isEmpty { projectPicker(projectRows) }
                }
                projectHeaderButtons
            }
        }
    }

    private func projectPicker(_ rows: [[String: Any]]) -> some View {
        let ids = rows.compactMap { row -> (String, String)? in
            guard let id = row["id"] as? String else { return nil }
            return (id, row["name"] as? String ?? id)
        }
        return Picker("Projet", selection: $selected) {
            ForEach(ids, id: \.0) { id, name in
                Text(name).tag(Optional(id))
            }
        }
        .labelsHidden()
        .pickerStyle(.menu)
        .frame(maxWidth: 280)
        .accessibilityLabel("Projet sélectionné")
    }

    private var projectHeaderButtons: some View {
        WrappingHStack(spacing: 8, lineSpacing: 6) {
            Button { refreshTick += 1 } label: {
                Label("Actualiser", systemImage: "arrow.clockwise")
            }
            .help("Recharger la liste des projets")
            Button("Nouveau projet…") { adding = true }
            if let id = selected, !id.isEmpty {
                Button("Demander dans Pilotage…") {
                    PilotageModel.shared.openProject(id)
                    app.page = "pilotage"
                }
                .help("Ouvrir ce projet dans Pilotage")
            }
        }
    }

    private func load() async {
        loadGeneration &+= 1
        let generation = loadGeneration
        projects = .loading
        loadDiagnostic = nil
        let result = await RepriseCLI.run(["project-list"])
        guard !Task.isCancelled, generation == loadGeneration else { return }
        if result["status"] as? String == "ok", let rows = result["projects"] as? [[String: Any]] {
            projects = .ready(rows)
            app.projects = rows
            if selected == nil || !rows.contains(where: { $0["id"] as? String == selected }) {
                selected = rows.first?["id"] as? String
            }
        } else {
            loadDiagnostic = result["diagnostic"] as? String
            projects = .failed(failure(result))
        }
    }
}

struct ProjectSheet: View {
    @ObservedObject var app: App
    var project: [String: Any]
    var onChanged: () -> Void = {}
    @State private var tab = "roles"
    var id: String { project["id"] as? String ?? "" }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 12) {
                    tabPicker
                    Spacer(minLength: 8)
                    Text(project["root_path"] as? String ?? "")
                        .font(.caption).foregroundStyle(.secondary)
                        .lineLimit(1).truncationMode(.middle)
                        .help(project["root_path"] as? String ?? "")
                }
                VStack(alignment: .leading, spacing: 6) {
                    tabPicker
                }
            }
            .padding(.horizontal, Layout.pagePadding)

            switch tab {
            case "kanban":
                if (project["workspace_kind"] as? String ?? "git") == "git" {
                    KanbanView(projectID: id)
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                } else {
                    ScrollView {
                        FolderManifestView(project: project)
                            .padding(.horizontal, Layout.pagePadding)
                            .padding(.bottom, Layout.pagePadding)
                            .frame(maxWidth: 1100, alignment: .leading)
                    }
                }
            case "ci":
                ScrollView {
                    CIView(project: project)
                        .padding(.horizontal, Layout.pagePadding)
                        .padding(.bottom, Layout.pagePadding)
                        .frame(maxWidth: 1100, alignment: .leading)
                }
            case "settings":
                ScrollView {
                    ProjectSettingsView(project: project, onChanged: onChanged)
                        .padding(.horizontal, Layout.pagePadding)
                        .padding(.bottom, Layout.pagePadding)
                        .frame(maxWidth: 1100, alignment: .leading)
                }
            default:
                ScrollView {
                    PhasesView(projectID: id, onOpenPersonas: { app.page = "personas" })
                        .padding(.horizontal, Layout.pagePadding)
                        .padding(.bottom, Layout.pagePadding)
                        .frame(maxWidth: 1100, alignment: .leading)
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private var tabPicker: some View {
        Picker("Vue", selection: $tab) {
            Text("Rôles").tag("roles")
            Text("Avancement").tag("kanban")
            Text("Tests").tag("ci")
            Text("Réglages").tag("settings")
        }
        .pickerStyle(.segmented)
        .labelsHidden()
        .frame(minWidth: 260, maxWidth: 420)
    }
}

// MARK: Phases et rôles

struct PhasesView: View {
    var projectID: String
    var onOpenPersonas: (() -> Void)? = nil
    @State private var state: Loaded<[String: Any]> = .idle
    @State private var loadDiagnostic: String?
    @State private var phase: String?
    @State private var editing = false
    @State private var runningStep: [String: Any]?
    @State private var names: [String: String] = [:]  // persona → nom lisible
    @State private var modifiedPersonas: Set<String> = []
    @State private var routeSummaries: [String: [String: Any]] = [:]
    @State private var schema: EditorSchema?
    @State private var loadGeneration: UInt64 = 0
    @State private var refreshTick = 0

    /// Nom lisible d'une affectation : persona du catalogue, sentinelle (@runner…) ou « — ».
    private func label(_ id: String?) -> String {
        guard let id, !id.isEmpty else { return "—" }
        return names[id] ?? schema?.sentinelLabels[id] ?? id
    }

    static let warningText: [String: String] = [
        "sod_auteur_relecteur": "Le même persona écrit et relit : la revue perd son indépendance.",
        "sod_auteur_verificateur": "Le même persona écrit et vérifie : la vérification n'est plus un contrôle tiers.",
        "sod_auteur_integrateur": "Le même persona écrit et intègre : personne d'autre ne valide la fusion.",
        "route_non_prouvee": "Aucune route de ce persona n'est prouvée disponible (quota, compte ou service).",
        "phase_sans_orchestrateur": "Cette phase n'a pas d'orchestrateur : personne ne planifie ni n'intègre.",
        "etape_sans_persona": "Une étape n'a personne d'affecté.",
    ]

    var body: some View {
        Group {
            switch state {
            case .idle, .loading:
                InlineStatus(busy: true, message: "Lecture du modèle de travail du projet…")
            case .failed(let message):
                FailureNote(message: message, diagnostic: loadDiagnostic, retry: { refreshTick += 1 })
            case .ready(let result):
                content(result)
                    .sheet(isPresented: $editing) {
                        WorkflowEditor(projectID: projectID) { changed in
                            editing = false
                            if changed { refreshTick += 1 }
                        }
                    }
                    .sheet(isPresented: Binding(
                        get: { runningStep != nil },
                        set: { if !$0 { runningStep = nil } }
                    )) {
                        if let step = runningStep {
                            SuperTeamRunSheet(projectID: projectID, step: step) { runningStep = nil }
                        }
                    }
            }
        }
        .task(id: "\(projectID)#\(refreshTick)") { await load() }
    }

    @ViewBuilder private func content(_ result: [String: Any]) -> some View {
        let workflow = result["workflow"] as? [String: Any] ?? [:]
        let phases = (workflow["project_template"] as? [String: Any])?["phases"] as? [[String: Any]] ?? []
        let steps = (workflow["cycle_template"] as? [String: Any])?["steps"] as? [[String: Any]] ?? []
        let effective = result["effective"] as? [String: Any] ?? [:]
        let current = phase ?? (workflow["current_phase"] as? String) ?? phases.first?["id"] as? String
        VStack(alignment: .leading, spacing: 16) {
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .top, spacing: 12) {
                    Text("Une phase reprend les choix de base, sauf ce qui est marqué « propre à cette phase ».")
                        .font(.callout).foregroundStyle(.secondary)
                    Spacer(minLength: 8)
                    rolesHeaderButtons
                }
                VStack(alignment: .leading, spacing: 8) {
                    Text("Une phase reprend les choix de base, sauf ce qui est marqué « propre à cette phase ».")
                        .font(.callout).foregroundStyle(.secondary)
                    rolesHeaderButtons
                }
            }
            ScrollView(.horizontal, showsIndicators: true) {
                HStack(spacing: 8) {
                    ForEach(Array(phases.enumerated()), id: \.offset) { index, item in
                        let pid = item["id"] as? String ?? ""
                        Button { phase = pid } label: {
                            HStack(spacing: 6) {
                                Text("\(index + 1)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                                Text(item["name"] as? String ?? pid)
                                if pid == (workflow["current_phase"] as? String) {
                                    StatusBadge(label: "en cours", tone: .ok, context: "Phase", showsSymbol: true)
                                }
                            }
                        }
                        .buttonStyle(.bordered)
                        .tint(pid == current ? .accentColor : .secondary)
                        .accessibilityAddTraits(pid == current ? .isSelected : [])
                    }
                }
                .padding(.bottom, 4)
            }
            if let current {
                let view = (effective[current] as? [String: Any]) ?? [:]
                let orchID = ((view["orchestrator"] as? [String: Any])?["persona"] as? String) ?? (view["orchestrator"] as? String)
                Surface {
                    VStack(alignment: .leading, spacing: 10) {
                        ViewThatFits(in: .horizontal) {
                            HStack(spacing: 8) {
                                Text("Orchestrateur de la phase").font(.headline)
                                Spacer(minLength: 8)
                                personaCell(id: orchID, display: label(orchID), phaseOwn: false)
                            }
                            VStack(alignment: .leading, spacing: 6) {
                                Text("Orchestrateur de la phase").font(.headline)
                                personaCell(id: orchID, display: label(orchID), phaseOwn: false)
                            }
                        }
                        Divider()
                        ViewThatFits(in: .horizontal) {
                            stepsGrid(steps: steps, view: view, orchID: orchID)
                            stepsStacked(steps: steps, view: view, orchID: orchID)
                        }
                    }
                }
            }
            let warnings = result["warnings"] as? [[String: Any]] ?? []
            if warnings.isEmpty {
                Label("Aucun avertissement de séparation des rôles.", systemImage: "checkmark.circle").foregroundStyle(.secondary)
            } else {
                Surface {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Avertissements (\(warnings.count))").font(.headline)
                        Text("Ils n'empêchent rien : ils signalent un risque, à vous de décider.").font(.caption).foregroundStyle(.secondary)
                        ForEach(Array(warnings.enumerated()), id: \.offset) { _, warning in
                            let code = warning["code"] as? String ?? ""
                            Label(Self.warningText[code] ?? (warning["message"] as? String ?? code), systemImage: StatusTone.attention.symbol)
                                .foregroundStyle(StatusTone.attention.color)
                                .help(code)
                        }
                    }
                }
            }
            if let unchecked = result["unchecked"] as? [String], !unchecked.isEmpty {
                Text("Non évalué faute de source de disponibilité : " + unchecked.map { Self.warningText[$0] ?? $0 }.joined(separator: " ")).font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private var rolesHeaderButtons: some View {
        WrappingHStack(spacing: 8, lineSpacing: 6) {
            if let onOpenPersonas {
                Button("Voir les personas") { onOpenPersonas() }
            }
            Button("Modifier les affectations…") { editing = true }
        }
    }

    private func stepsGrid(steps: [[String: Any]], view: [String: Any], orchID: String?) -> some View {
        Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 10) {
            GridRow {
                Text("Étape").font(.caption.weight(.semibold))
                Text("Rôle requis").font(.caption.weight(.semibold))
                Text("Persona & route (G1)").font(.caption.weight(.semibold))
            }
            ForEach(Array(steps.enumerated()), id: \.offset) { _, step in
                let sid = step["id"] as? String ?? ""
                let assigned = (view["steps"] as? [String: Any])?[sid] as? [String: Any] ?? [:]
                let rawAssigned = assigned["assigned"] as? String
                let personaID = assigned["persona"] as? String
                let display = label(rawAssigned == "@orchestrateur" ? "@orchestrateur" : personaID)
                let routeTarget = rawAssigned == "@orchestrateur" ? orchID : personaID
                GridRow {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(step["name"] as? String ?? sid)
                        StepMetaBadges(step: step, showSingle: false)
                    }
                    Text((step["roles"] as? [String] ?? []).map { schema?.role($0) ?? $0 }.joined(separator: ", "))
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    WrappingHStack(spacing: 6, lineSpacing: 4) {
                        personaCell(id: routeTarget, display: display, phaseOwn: (assigned["origin"] as? String) == "phase")
                        if let mode = step["execution_mode"] as? String, ["council", "lanes", "review_panel"].contains(mode) {
                            Button("Lancer…") { runningStep = step }
                                .controlSize(.small)
                                .help("Exécuter « \(StepMetaLabels.executionMode(mode)) » en parallèle (préflight G1 strict)")
                        }
                    }
                }
            }
        }
    }

    private func stepsStacked(steps: [[String: Any]], view: [String: Any], orchID: String?) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(Array(steps.enumerated()), id: \.offset) { _, step in
                let sid = step["id"] as? String ?? ""
                let assigned = (view["steps"] as? [String: Any])?[sid] as? [String: Any] ?? [:]
                let rawAssigned = assigned["assigned"] as? String
                let personaID = assigned["persona"] as? String
                let display = label(rawAssigned == "@orchestrateur" ? "@orchestrateur" : personaID)
                let routeTarget = rawAssigned == "@orchestrateur" ? orchID : personaID
                VStack(alignment: .leading, spacing: 4) {
                    Text(step["name"] as? String ?? sid).font(.callout.weight(.medium))
                    Text((step["roles"] as? [String] ?? []).map { schema?.role($0) ?? $0 }.joined(separator: ", "))
                        .font(.caption).foregroundStyle(.secondary)
                    StepMetaBadges(step: step, showSingle: false)
                    WrappingHStack(spacing: 6, lineSpacing: 4) {
                        personaCell(id: routeTarget, display: display, phaseOwn: (assigned["origin"] as? String) == "phase")
                        if let mode = step["execution_mode"] as? String, ["council", "lanes", "review_panel"].contains(mode) {
                            Button("Lancer…") { runningStep = step }
                                .controlSize(.small)
                        }
                    }
                }
                Divider()
            }
        }
    }

    private func personaCell(id personaID: String?, display: String, phaseOwn: Bool) -> some View {
        let info = personaID.flatMap { routeSummaries[$0] }
        let badge = personaID.flatMap { _ in info.flatMap(Self.routeBadge) }
        return WrappingHStack(spacing: 5, lineSpacing: 4) {
            Text(display)
            if let personaID, modifiedPersonas.contains(personaID) {
                StatusBadge(label: "modifié", tone: .neutral, context: "Persona", showsSymbol: false)
            }
            if phaseOwn {
                StatusBadge(label: "propre à cette phase", tone: .neutral, context: "Origine", showsSymbol: false)
            }
            if let badge {
                StatusBadge(label: badge.label, tone: badge.tone, context: "Route G1", showsSymbol: badge.tone != .ok)
                    .help(badge.help)
            }
        }
    }

    private static func routeBadge(_ summary: [String: Any]) -> (label: String, tone: StatusTone, help: String)? {
        let rows = summary["routes"] as? [[String: Any]] ?? []
        guard let first = rows.first else { return nil }
        let billing = first["billing"] as? String ?? "unknown"
        let billingLabel = PersonasPage.billingText[billing]?.0 ?? billing
        let billingTone = PersonasPage.billingText[billing]?.1 ?? .neutral
        let vetos = (first["vetos"] as? [String] ?? []).filter { $0 != "paid" && $0 != "unknown" }
        let automatic = summary["automatic"] as? [String: Any] ?? [:]
        if first["conflict"] as? Bool == true {
            return ("\(billingLabel) · sources en désaccord", .attention, "Les classements externes divergent.")
        }
        if vetos.contains("refus-recent") {
            return ("\(billingLabel) · refus récent", .problem, "Cette route a récemment été refusée.")
        }
        if let firstVeto = vetos.first {
            let reason = PersonasPage.vetoText[firstVeto] ?? firstVeto
            return ("\(billingLabel) · \(reason)", .attention, "Vérifiez cette route dans Personas.")
        }
        if let warning = automatic["warning"] as? String, !warning.isEmpty {
            return ("\(billingLabel) · qualité à vérifier", .attention, warning)
        }
        if billing == "paid" {
            return ("Payant", .attention, "Jamais choisie automatiquement (G1).")
        }
        if billing == "unknown" {
            return ("Facturation inconnue", .attention, "Jamais choisie automatiquement (G1).")
        }
        return (billingLabel, billingTone == .ok ? .ok : .neutral, "Route principale admissible.")
    }

    private func load() async {
        loadGeneration &+= 1
        let generation = loadGeneration
        state = .loading
        loadDiagnostic = nil
        async let shown = RepriseCLI.run(["project-workflow-show", "--project-id", projectID])
        async let catalog = RepriseCLI.run(["catalog-list", "--kind", "persona"])
        async let routes = RepriseCLI.run(["persona-routes", "--all"])
        let (result, people, allRoutes) = await (shown, catalog, routes)
        guard !Task.isCancelled, generation == loadGeneration else { return }
        let entries = (people["entries"] as? [String: Any]) ?? [:]
        names = entries.reduce(into: [:]) { partial, item in
            partial[item.key] = ((item.value as? [String: Any])?["body"] as? [String: Any])?["name"] as? String ?? item.key
        }
        modifiedPersonas = Set(entries.compactMap { key, val in
            ((val as? [String: Any])?["origin"] as? String) == "catalogue" ? key : nil
        })
        routeSummaries = (allRoutes["routes"] as? [String: [String: Any]]) ?? [:]
        if schema == nil {
            let loadedSchema = await EditorSchema.load()
            guard !Task.isCancelled, generation == loadGeneration else { return }
            schema = loadedSchema
        }
        if result["status"] as? String == "ok" {
            state = .ready(result)
        } else {
            loadDiagnostic = result["diagnostic"] as? String
            state = .failed(failure(result))
        }
    }
}

// MARK: Kanban

struct KanbanPullDTO: Identifiable, Sendable {
    let number: Int
    let ci: String
    var id: Int { number }
}

struct KanbanClaimDTO: Sendable {
    let agent: String
    let branch: String
}

struct KanbanCardDTO: Identifiable, Sendable {
    let number: Int
    let title: String
    let url: String?
    let agent: [String]
    let work: [String]
    let phase: String?
    let pulls: [KanbanPullDTO]
    let claim: KanbanClaimDTO?
    let warnings: [String]
    var id: Int { number }

    func matches(_ query: String) -> Bool {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return true }
        let bare = q.hasPrefix("#") ? String(q.dropFirst()) : q
        if "#\(number)".contains(q) || String(number) == bare { return true }
        if title.lowercased().contains(q) { return true }
        if agent.contains(where: { "agent:\($0)".lowercased().contains(q) || $0.lowercased().contains(q) }) { return true }
        if work.contains(where: { "work:\($0)".lowercased().contains(q) || $0.lowercased().contains(q) }) { return true }
        if let phase, "phase:\(phase)".lowercased().contains(q) || phase.lowercased().contains(q) { return true }
        return false
    }
}

struct KanbanColumnDTO: Identifiable, Sendable {
    let id: String
    let name: String
    let cards: [KanbanCardDTO]
}

struct KanbanBoardDTO: Sendable {
    let repo: String
    let columns: [KanbanColumnDTO]
    let unread: [String]
    let hiddenByPhase: Int
    let truncated: Bool
    let warnings: [String]

    static func parse(_ raw: [String: Any]) -> KanbanBoardDTO {
        let rawCols = raw["columns"] as? [[String: Any]] ?? []
        let cols: [KanbanColumnDTO] = rawCols.map { col in
            let id = col["id"] as? String ?? ""
            let name = col["name"] as? String ?? id
            let rawCards = col["cards"] as? [[String: Any]] ?? []
            let cards = rawCards.map { card in
                let pulls = (card["pulls"] as? [[String: Any]] ?? []).map {
                    KanbanPullDTO(number: $0["number"] as? Int ?? 0, ci: $0["ci"] as? String ?? "non lu")
                }
                let claim: KanbanClaimDTO? = (card["claim"] as? [String: Any]).map {
                    KanbanClaimDTO(agent: $0["agent"] as? String ?? "?", branch: $0["branch"] as? String ?? "")
                }
                let warnings = (card["warnings"] as? [[String: Any]] ?? []).compactMap { $0["message"] as? String }
                return KanbanCardDTO(
                    number: card["number"] as? Int ?? 0,
                    title: card["title"] as? String ?? "",
                    url: card["url"] as? String,
                    agent: card["agent"] as? [String] ?? [],
                    work: card["work"] as? [String] ?? [],
                    phase: card["phase"] as? String,
                    pulls: pulls,
                    claim: claim,
                    warnings: warnings
                )
            }
            return KanbanColumnDTO(id: id, name: name, cards: cards)
        }
        return KanbanBoardDTO(
            repo: raw["repo"] as? String ?? "",
            columns: cols,
            unread: raw["unread"] as? [String] ?? [],
            hiddenByPhase: raw["hidden_by_phase"] as? Int ?? 0,
            truncated: raw["truncated"] as? Bool == true,
            warnings: raw["warnings"] as? [String] ?? []
        )
    }
}

/// Carte de proposition de déplacement d'issue, partagée entre KanbanView et PilotageAvancementView.
struct KanbanMoveCard: View {
    var move: [String: Any]
    var applying: Bool
    var copied: Bool
    var onApply: () -> Void
    var onCopy: () -> Void
    var onCancel: () -> Void

    var body: some View {
        let number = move["number"] as? Int ?? 0
        let add = (move["add"] as? [String] ?? []).joined(separator: ", ")
        let remove = (move["remove"] as? [String] ?? []).joined(separator: ", ")
        Surface {
            VStack(alignment: .leading, spacing: 8) {
                Text("Déplacement proposé pour l'issue #\(number)").font(.headline)
                if add.isEmpty && remove.isEmpty {
                    Text("L'issue est déjà dans cette étape : rien à faire.").foregroundStyle(.secondary)
                    Button("Fermer", action: onCancel)
                } else {
                    Text("Label ajouté : " + (add.isEmpty ? "aucun" : add) + " · retiré : " + (remove.isEmpty ? "aucun" : remove))
                    Text("« Appliquer » demande votre Touch ID ou votre mot de passe macOS : la fenêtre système rappelle l'issue, le déplacement et son empreinte. Rien n'est écrit sans cette confirmation, et la proposition est refusée si l'issue a changé entre-temps.")
                        .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    WrappingHStack(spacing: 8, lineSpacing: 6) {
                        Button(applying ? "Confirmation…" : "Appliquer (Touch ID)", action: onApply)
                            .buttonStyle(.borderedProminent)
                            .disabled(applying)
                        Button(copied ? "Commande copiée" : "Copier la commande Terminal", action: onCopy)
                        Button("Annuler", action: onCancel)
                    }
                }
            }
        }
    }
}

struct FolderManifestView: View {
    var project: [String: Any]
    @State private var state: Loaded<[String: Any]> = .idle
    @State private var selectedSpace = ""

    private var id: String { project["id"] as? String ?? "" }
    private var folderSpaces: [String] {
        (project["spaces"] as? [[String: Any]] ?? [])
            .filter { ($0["kind"] as? String) == "folder" }
            .compactMap { $0["name"] as? String }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Surface {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Suivi hors Git (manifeste SHA-256)").font(.headline)
                    Text("Ce projet est un dossier local sans dépôt Git : le suivi repose sur le manifeste d'empreintes SHA-256 en lecture seule (aucun appel GitHub, aucun lien symbolique suivi).")
                        .font(.callout).foregroundStyle(.secondary)
                    WrappingHStack(spacing: 10, lineSpacing: 6) {
                        if !folderSpaces.isEmpty {
                            Picker("Espace", selection: $selectedSpace) {
                                Text("Dossier principal").tag("")
                                ForEach(folderSpaces, id: \.self) { Text($0).tag($0) }
                            }
                            .frame(maxWidth: 220)
                        }
                        Button("Calculer l'empreinte SHA-256") { Task { await compute() } }
                            .buttonStyle(.borderedProminent)
                    }
                }
            }
            switch state {
            case .idle:
                Text("Aucun manifeste calculé dans cette session.").font(.callout).foregroundStyle(.secondary)
            case .loading:
                InlineStatus(busy: true, message: "Calcul du manifeste SHA-256…")
            case .failed(let message):
                FailureNote(message: message, retry: { Task { await compute() } })
            case .ready(let result):
                let count = result["file_count"] as? Int ?? 0
                let digest = result["folder_sha256"] as? String ?? ""
                let files = result["files"] as? [[String: Any]] ?? []
                Surface {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text("Manifeste").font(.headline)
                            Spacer()
                            StatusBadge(label: "\(count) fichier(s)", tone: .ok, context: "Manifeste", showsSymbol: true)
                        }
                        Text(digest).font(.caption.monospaced()).textSelection(.enabled)
                        if result["truncated"] as? Bool == true {
                            Text("Affichage limité aux 200 premiers fichiers (l'empreinte couvre tout le dossier).")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        Divider()
                        ForEach(Array(files.prefix(50).enumerated()), id: \.offset) { _, file in
                            HStack(spacing: 8) {
                                Text(file["path"] as? String ?? "").font(.caption.monospaced()).lineLimit(1).truncationMode(.middle)
                                Spacer()
                                Text("\(file["size"] as? Int ?? 0) o").font(.caption2.monospacedDigit()).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
            }
        }
    }

    private func compute() async {
        state = .loading
        var args = ["project-manifest", "--project-id", id]
        if !selectedSpace.isEmpty { args += ["--space", selectedSpace] }
        let result = await RepriseCLI.run(args, timeout: 120)
        state = result["status"] as? String == "ok" ? .ready(result) : .failed(failure(result))
    }
}

struct KanbanView: View {
    var projectID: String
    @State private var state: Loaded<KanbanBoardDTO> = .idle
    @State private var loadDiagnostic: String?
    @State private var phase = ""
    @State private var phaseOptions: [(String, String)] = []
    @State private var deep = false
    @State private var hideEmpty = true
    @State private var layoutMode = "columns"  // columns | table
    @State private var query = ""
    @State private var move: [String: Any]?
    @State private var moveError: String?
    @State private var copied = false
    @State private var applying = false
    @State private var moved: String?
    @State private var copiedIssue: Int?
    @State private var loadGeneration: UInt64 = 0
    @State private var refreshTick = 0
    @FocusState private var searchFocused: Bool

    private var requestKey: String { "\(projectID)#\(phase)#\(deep)#\(refreshTick)" }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            filterBar
                .padding(.horizontal, Layout.pagePadding)
            switch state {
            case .idle, .loading:
                InlineStatus(busy: true, message: "Lecture des issues sur GitHub (lecture auditée)…")
                    .padding(.horizontal, Layout.pagePadding)
                Spacer(minLength: 0)
            case .failed(let message):
                FailureNote(message: message, diagnostic: loadDiagnostic, retry: { refreshTick += 1 })
                    .padding(.horizontal, Layout.pagePadding)
                Spacer(minLength: 0)
            case .ready(let board):
                VStack(alignment: .leading, spacing: 8) {
                    if let moved {
                        Label(moved, systemImage: "checkmark.circle").foregroundStyle(StatusTone.ok.color)
                    }
                    if let move {
                        KanbanMoveCard(
                            move: move,
                            applying: applying,
                            copied: copied,
                            onApply: { applyMove(move) },
                            onCopy: { copyMove(move) },
                            onCancel: { self.move = nil }
                        )
                    }
                    if let moveError { FailureNote(message: moveError) }
                    boardMetaBanner(board)
                }
                .padding(.horizontal, Layout.pagePadding)
                boardContent(board)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background {
            Button("") { searchFocused = true }
                .keyboardShortcut("f", modifiers: [.command, .option])
                .hidden()
        }
        .task(id: requestKey) { await load() }
    }

    private var filterBar: some View {
        VStack(alignment: .leading, spacing: 8) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 10) {
                    searchField
                    phasePicker
                    layoutPicker
                    Spacer(minLength: 4)
                    Button { refreshTick += 1 } label: {
                        Label("Actualiser", systemImage: "arrow.clockwise")
                    }
                    .disabled({ if case .loading = state { return true }; return false }())
                }
                VStack(alignment: .leading, spacing: 8) {
                    searchField
                    WrappingHStack(spacing: 8, lineSpacing: 6) {
                        phasePicker
                        layoutPicker
                        Button { refreshTick += 1 } label: {
                            Label("Actualiser", systemImage: "arrow.clockwise")
                        }
                        .disabled({ if case .loading = state { return true }; return false }())
                    }
                }
            }
            WrappingHStack(spacing: 12, lineSpacing: 6) {
                Toggle("Masquer les colonnes vides", isOn: $hideEmpty)
                    .disabled(layoutMode != "columns")
                Toggle("Branches liées & réservations (plus lent)", isOn: $deep)
                Text("Lecture auditée · déplacer une carte demande Touch ID / mot de passe.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            .font(.caption)
        }
    }

    private var searchField: some View {
        TextField("Filtrer (#numéro, titre, agent:, phase:)", text: $query)
            .textFieldStyle(.roundedBorder)
            .focused($searchFocused)
            .frame(minWidth: 200, maxWidth: 320)
            .help("Filtrer localement les issues (⌥⌘F)")
    }

    private var phasePicker: some View {
        Picker("Phase", selection: $phase) {
            Text("Toutes").tag("")
            ForEach(phaseOptions, id: \.0) { pid, name in
                Text(name).tag(pid)
            }
        }
        .frame(maxWidth: 210)
    }

    private var layoutPicker: some View {
        Picker("Affichage", selection: $layoutMode) {
            Text("Colonnes").tag("columns")
            Text("Tableau").tag("table")
        }
        .pickerStyle(.segmented)
        .labelsHidden()
        .frame(width: 170)
    }

    @ViewBuilder private func boardMetaBanner(_ board: KanbanBoardDTO) -> some View {
        let unclassified = board.columns.first(where: { $0.id == "non-classe" })?.cards.count ?? 0
        let total = board.columns.reduce(0) { $0 + $1.cards.count }
        let emptyCount = board.columns.filter { $0.cards.isEmpty }.count
        WrappingHStack(spacing: 10, lineSpacing: 4) {
            if !board.repo.isEmpty {
                Text(board.repo).font(.caption.monospaced()).foregroundStyle(.secondary)
            }
            Text("\(total) issue(s) ouverte(s)").font(.caption).foregroundStyle(.secondary)
            if unclassified > 0 {
                Label("\(unclassified) sans étape (utilisez « Déplacer vers… »)", systemImage: "tray.full")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if layoutMode == "columns", hideEmpty, emptyCount > 0 {
                Text("· \(emptyCount) colonne(s) vide(s) masquée(s)").font(.caption).foregroundStyle(.secondary)
            }
            if board.hiddenByPhase > 0 {
                Text("· \(board.hiddenByPhase) masquée(s) par phase").font(.caption).foregroundStyle(.secondary)
            }
            if !board.unread.isEmpty {
                Text("· non lu : " + board.unread.map { $0 == "claim" ? "réservations" : "branches liées" }.joined(separator: ", "))
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        if board.truncated {
            Label("Plus de 500 issues : la liste est tronquée.", systemImage: "scissors")
                .font(.caption).foregroundStyle(StatusTone.attention.color)
        }
        if !board.warnings.isEmpty {
            DisclosureGroup("Avertissements GitHub (\(board.warnings.count))") {
                VStack(alignment: .leading, spacing: 3) {
                    ForEach(board.warnings, id: \.self) { warning in
                        Text(warning).font(.caption.monospaced()).foregroundStyle(.secondary).textSelection(.enabled)
                    }
                }
            }
            .font(.caption)
        }
    }

    @ViewBuilder private func boardContent(_ board: KanbanBoardDTO) -> some View {
        let filteredColumns = board.columns.map { col in
            KanbanColumnDTO(id: col.id, name: col.name, cards: col.cards.filter { $0.matches(query) })
        }
        let ordered = filteredColumns.filter { $0.id == "non-classe" && !$0.cards.isEmpty }
            + filteredColumns.filter { !($0.id == "non-classe" && !$0.cards.isEmpty) }
        if layoutMode == "table" {
            let flat: [(KanbanColumnDTO, KanbanCardDTO)] = ordered.flatMap { col in col.cards.map { (col, $0) } }
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 6) {
                    if flat.isEmpty {
                        Surface {
                            Text("Aucune issue ne correspond aux filtres actuels.").font(.callout).foregroundStyle(.secondary)
                        }
                    } else {
                        ForEach(flat, id: \.1.id) { col, item in
                            tableRow(item, column: col, allColumns: board.columns)
                        }
                    }
                }
                .padding(.horizontal, Layout.pagePadding)
                .padding(.bottom, Layout.pagePadding)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else {
            let visible = hideEmpty ? ordered.filter { !$0.cards.isEmpty } : ordered
            if visible.isEmpty {
                Surface {
                    Text("Aucune issue ne correspond aux filtres actuels.").font(.callout).foregroundStyle(.secondary)
                }
                .padding(.horizontal, Layout.pagePadding)
                Spacer(minLength: 0)
            } else {
                ScrollView(.horizontal, showsIndicators: true) {
                    HStack(alignment: .top, spacing: 12) {
                        ForEach(visible) { column in
                            VStack(alignment: .leading, spacing: 8) {
                                HStack {
                                    Text(column.name).font(.headline)
                                    Spacer()
                                    Text("\(column.cards.count)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                                }
                                if column.cards.isEmpty {
                                    Text("Vide").font(.caption).foregroundStyle(.tertiary)
                                    Spacer(minLength: 0)
                                } else {
                                    ScrollView(.vertical, showsIndicators: true) {
                                        LazyVStack(alignment: .leading, spacing: 8) {
                                            ForEach(column.cards) { item in
                                                cardView(item, columnID: column.id, allColumns: board.columns)
                                            }
                                        }
                                        .padding(.trailing, 4)
                                    }
                                }
                            }
                            .frame(width: 264, alignment: .topLeading)
                            .frame(maxHeight: .infinity, alignment: .top)
                            .padding(10)
                            .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: Layout.insetRadius))
                        }
                    }
                    .padding(.horizontal, Layout.pagePadding)
                    .padding(.bottom, 12)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
    }

    private func tableRow(_ card: KanbanCardDTO, column: KanbanColumnDTO, allColumns: [KanbanColumnDTO]) -> some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text("#\(card.number)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                    Text(card.title).font(.callout).lineLimit(2).help(card.title)
                }
                cardBadges(card, extraColumn: column.name)
            }
            .accessibilityElement(children: .combine)
            Spacer(minLength: 8)
            cardActions(card, columnID: column.id, allColumns: allColumns)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.background, in: RoundedRectangle(cornerRadius: 8))
        .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(.primary.opacity(0.06)))
    }

    private func cardView(_ card: KanbanCardDTO, columnID: String, allColumns: [KanbanColumnDTO]) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            // Seuls le texte et les badges sont combinés pour VoiceOver ; Link et Menu restent distincts (#880).
            VStack(alignment: .leading, spacing: 6) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text("#\(card.number)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                    Text(card.title).font(.callout).lineLimit(3).help(card.title)
                }
                cardBadges(card, extraColumn: nil)
            }
            .accessibilityElement(children: .combine)
            cardActions(card, columnID: columnID, allColumns: allColumns)
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.background, in: RoundedRectangle(cornerRadius: 8))
    }

    @ViewBuilder private func cardBadges(_ card: KanbanCardDTO, extraColumn: String?) -> some View {
        WrappingHStack(spacing: 4, lineSpacing: 4) {
            if let extraColumn {
                StatusBadge(label: extraColumn, tone: .neutral, context: "Étape", showsSymbol: false)
            }
            if let cardPhase = card.phase {
                StatusBadge(label: "phase " + cardPhase, tone: .neutral, context: "Phase", showsSymbol: false)
            }
            ForEach(card.agent, id: \.self) {
                StatusBadge(label: "agent " + $0, tone: .neutral, context: "Responsable", showsSymbol: false)
            }
            ForEach(card.work, id: \.self) {
                StatusBadge(label: $0, tone: $0 == "active" ? .ok : .neutral, context: "État", showsSymbol: $0 == "active")
            }
        }
        ForEach(card.pulls) { pull in
            HStack(spacing: 4) {
                Text("PR #\(pull.number)").font(.caption)
                StatusBadge(label: "CI " + ciLabel(pull.ci),
                            tone: pull.ci == "success" ? .ok : pull.ci == "failure" ? .problem : pull.ci == "pending" ? .attention : .neutral,
                            context: "PR")
            }
        }
        if let claim = card.claim {
            Text("Réservée par \(claim.agent) · \(claim.branch)").font(.caption).foregroundStyle(.secondary)
        }
        ForEach(card.warnings, id: \.self) { warning in
            Label(warning, systemImage: StatusTone.attention.symbol)
                .font(.caption).foregroundStyle(StatusTone.attention.color)
        }
    }

    private func cardActions(_ card: KanbanCardDTO, columnID: String, allColumns: [KanbanColumnDTO]) -> some View {
        let targets = allColumns.filter { $0.id != "non-classe" && $0.id != columnID }
        return WrappingHStack(spacing: 8, lineSpacing: 4) {
            if let url = card.url, let link = URL(string: url) {
                Link("Ouvrir", destination: link)
                    .font(.caption)
                    .accessibilityLabel("Ouvrir l'issue \(card.number) sur GitHub")
            }
            Button(copiedIssue == card.number ? "Copié" : "Copier #\(card.number)") {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString("#\(card.number)", forType: .string)
                copiedIssue = card.number
            }
            .buttonStyle(.borderless)
            .font(.caption)
            .accessibilityLabel("Copier le numéro de l'issue \(card.number)")
            Menu("Déplacer vers…") {
                ForEach(targets) { column in
                    Button(column.name) { proposeMove(card.number, to: column.id) }
                }
            }
            .menuStyle(.borderlessButton).fixedSize().font(.caption)
            .accessibilityLabel("Déplacer l'issue \(card.number) vers une autre étape")
        }
    }

    private func copyMove(_ move: [String: Any]) {
        let number = move["number"] as? Int ?? 0
        let line = RepriseCLI.commandLine(["project-kanban-move", "--project-id", projectID, "--issue", String(number),
                                           "--field", move["field"] as? String ?? "etape", "--to", (move["target"] as? String) ?? "",
                                           "--sha256", move["sha256"] as? String ?? ""])
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(line, forType: .string)
        copied = true
    }

    private func applyMove(_ move: [String: Any]) {
        let number = move["number"] as? Int ?? 0
        let target = move["target"] as? String ?? ""
        applying = true
        moveError = nil
        Task {
            let result = await RepriseCLI.run(["project-kanban-move", "--project-id", projectID, "--issue", String(number),
                                               "--field", move["field"] as? String ?? "etape", "--to", target,
                                               "--sha256", move["sha256"] as? String ?? "", "--confirm-presence"],
                                              timeout: 180,
                                              timeoutMessage: "Délai dépassé : la confirmation du déplacement a été arrêtée.")
            applying = false
            if result["status"] as? String == "ok", result["applied"] as? Bool == true {
                self.move = nil
                moved = "Issue #\(number) déplacée vers « \(target) »."
                refreshTick += 1
            } else if result["code"] as? String == "cancelled" {
                moveError = "Confirmation annulée : rien n'a été écrit."
            } else {
                moveError = failure(result)
            }
        }
    }

    private func proposeMove(_ number: Int, to target: String) {
        move = nil; moveError = nil; copied = false; moved = nil
        let token = loadGeneration
        Task {
            let result = await RepriseCLI.run(["project-kanban-move", "--project-id", projectID, "--issue", String(number), "--field", "etape", "--to", target])
            guard token == loadGeneration else { return }
            if result["status"] as? String == "ok" {
                var proposal = result
                proposal["target"] = target
                move = proposal
            } else { moveError = failure(result) }
        }
    }

    private func ciLabel(_ state: String) -> String {
        switch state {
        case "success": return "réussie"
        case "failure": return "en échec"
        case "pending": return "en cours"
        case "none": return "aucune"
        default: return "non lue"
        }
    }

    private func load() async {
        loadGeneration &+= 1
        let generation = loadGeneration
        state = .loading
        loadDiagnostic = nil
        var args = ["project-kanban", "--project-id", projectID]
        if !phase.isEmpty { args += ["--phase", phase] }
        if deep { args.append("--deep") }
        let requestArgs = args
        let needPhases = phaseOptions.isEmpty
        async let boardCall = RepriseCLI.run(requestArgs, timeout: 180)
        let workflowResult: [String: Any]? = needPhases ? await RepriseCLI.run(["project-workflow-show", "--project-id", projectID]) : nil
        let result = await boardCall
        guard !Task.isCancelled, generation == loadGeneration else { return }
        if let workflowResult,
           let phases = ((workflowResult["workflow"] as? [String: Any])?["project_template"] as? [String: Any])?["phases"] as? [[String: Any]] {
            phaseOptions = phases.compactMap { item in
                guard let id = item["id"] as? String else { return nil }
                return (id, item["name"] as? String ?? id)
            }
        }
        if result["status"] as? String == "ok" {
            state = .ready(KanbanBoardDTO.parse(result))
        } else {
            loadDiagnostic = result["diagnostic"] as? String
            state = .failed(failure(result))
        }
    }
}

// MARK: CI

struct CIView: View {
    var project: [String: Any]
    @State private var state: Loaded<[String: Any]> = .idle
    @State private var loadDiagnostic: String?
    @State private var runningLevel = "targeted"
    @State private var stopHandle = RepriseProcess.StopHandle()

    private func configuredTimeout(for level: String) -> TimeInterval {
        let timeouts = (project["verify"] as? [String: Any])?["timeouts"] as? [String: Any]
        let raw = (timeouts?[level] as? Int).map(TimeInterval.init)
            ?? (timeouts?[level] as? Double)
            ?? (level == "full" ? 1800 : 600)
        return max(60, raw)
    }

    private func formatDuration(_ seconds: Double) -> String {
        if seconds >= 60 {
            let mins = Int((seconds / 60).rounded())
            return "\(mins) min"
        }
        return String(format: "%.1f s", seconds)
    }

    var body: some View {
        let targeted = configuredTimeout(for: "targeted")
        let full = configuredTimeout(for: "full")
        let isRunning: Bool = { if case .loading = state { return true }; return false }()
        VStack(alignment: .leading, spacing: 14) {
            PageIntro(what: "Reprise lance les tests déclarés par le projet (jamais une commande inventée), isolés du réseau, et garde le résultat par état exact du code.",
                      why: "Ciblé (max \(formatDuration(targeted))) = les tests liés aux fichiers modifiés ; Complet (max \(formatDuration(full))) = toute la suite, avant une fusion.")
            WrappingHStack(spacing: 8, lineSpacing: 6) {
                Button("Lancer les tests ciblés") { run("targeted") }
                    .disabled(isRunning)
                    .help("Délai configuré : \(formatDuration(targeted))")
                Button("Lancer la suite complète") { run("full") }
                    .disabled(isRunning)
                    .help("Délai configuré : \(formatDuration(full))")
                if isRunning {
                    Button("Arrêter", role: .destructive) { stopHandle.stop() }
                }
            }
            switch state {
            case .idle:
                Text("Aucun résultat dans cette session.").foregroundStyle(.secondary)
            case .loading:
                InlineStatus(busy: true, message: "Tests en cours… (jusqu'à \(formatDuration(configuredTimeout(for: runningLevel))))")
            case .failed(let message):
                FailureNote(message: message, diagnostic: loadDiagnostic)
            case .ready(let verdict):
                verdictView(verdict)
            }
        }
    }

    @ViewBuilder private func verdictView(_ verdict: [String: Any]) -> some View {
        let status = verdict["status"] as? String ?? "inconnu"
        let counts = verdict["counts"] as? [String: Any]
        let failures = verdict["failures"] as? [[String: Any]] ?? []
        let omitted = verdict["failures_omitted"] as? Int ?? 0
        let unnamed = verdict["unnamed_failures"] as? Bool == true
        let duration = (verdict["duration_s"] as? Double) ?? (verdict["duration_s"] as? Int).map(Double.init)
        let exitCode = verdict["exit_code"] as? Int
        let isolation = verdict["isolation"] as? [String: Any]
        let reason = verdict["reason"] as? String
        Surface {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("Verdict").font(.headline)
                    Spacer()
                    StatusBadge(label: statusLabel(status),
                                tone: status == "passed" ? .ok : ["flaky", "known_failures"].contains(status) ? .attention : .problem,
                                context: "Tests")
                }
                if let counts {
                    Text("\(counts["tests"] as? Int ?? 0) tests · \(counts["failures"] as? Int ?? 0) échecs · \(counts["errors"] as? Int ?? 0) erreurs · \(counts["skipped"] as? Int ?? 0) ignorés")
                        .font(.callout.monospacedDigit())
                } else {
                    Text("Compteurs non mesurés.").font(.callout).foregroundStyle(.secondary)
                }
                WrappingHStack(spacing: 8, lineSpacing: 4) {
                    if let duration {
                        Text("Durée : \(formatDuration(duration))").font(.caption).foregroundStyle(.secondary)
                    }
                    if let exitCode {
                        Text("Code : \(exitCode)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                    }
                    if let kind = isolation?["kind"] as? String {
                        let net = isolation?["network"] as? String
                        Text("Isolation : \(kind)" + (net.map { " (\($0))" } ?? "")).font(.caption).foregroundStyle(.secondary)
                    }
                    if let reason, !reason.isEmpty {
                        Text("Motif : \(reason)").font(.caption).foregroundStyle(.secondary)
                    }
                }
                if verdict["cached"] as? Bool == true {
                    Text("Résultat repris du cache : même état exact du code.").font(.caption).foregroundStyle(.secondary)
                }
                if unnamed {
                    Label("Certains échecs n'ont pas pu être nommés (sortie interrompue ou tronquée).", systemImage: StatusTone.attention.symbol)
                        .font(.caption).foregroundStyle(StatusTone.attention.color)
                }
                if omitted > 0 {
                    Text("\(omitted) échec(s) supplémentaire(s) non affiché(s).").font(.caption).foregroundStyle(.secondary)
                }
                ForEach(Array(failures.enumerated()), id: \.offset) { index, item in
                    let title = (item["test"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "Échec \(index + 1)"
                    DisclosureGroup(title) {
                        Text(item["excerpt"] as? String ?? "").font(.caption.monospaced()).textSelection(.enabled)
                    }
                }
            }
        }
    }

    private func statusLabel(_ status: String) -> String {
        switch status {
        case "passed": return "réussi"
        case "known_failures": return "échecs déjà connus"
        case "failed": return "en échec"
        case "flaky": return "instable"
        case "timeout": return "délai dépassé"
        case "error": return "erreur d'exécution"
        default: return status
        }
    }

    private func run(_ level: String) {
        guard let root = project["root_path"] as? String ?? project["source_repository"] as? String else {
            state = .failed("Ce projet n'a pas de dossier enregistré.")
            return
        }
        runningLevel = level
        stopHandle = RepriseProcess.StopHandle()
        loadDiagnostic = nil
        state = .loading
        let budget = configuredTimeout(for: level) + 60
        let currentHandle = stopHandle
        Task {
            let result = await RepriseCLI.run(["verify", "--project-root", root, "--level", level],
                                              timeout: budget,
                                              timeoutMessage: "Délai dépassé ou arrêt demandé : la vérification a été arrêtée.",
                                              handle: currentHandle)
            if let status = result["status"] as? String, ["passed", "known_failures", "failed", "flaky", "timeout", "error"].contains(status) {
                state = .ready(result)
            } else if let verdict = result["verdict"] as? [String: Any] {
                state = .ready(verdict)
            } else {
                loadDiagnostic = result["diagnostic"] as? String
                state = .failed(failure(result))
            }
        }
    }
}

// MARK: - Gabarits (phases et cycle)

struct TemplatesPage: View {
    var onOpenPersonas: (() -> Void)? = nil
    @State private var kind = "cycle_template"
    @State private var state: Loaded<[String: Any]> = .idle
    @State private var loadDiagnostic: String?
    @State private var schema: EditorSchema?
    @State private var sheet: TemplateSheet?
    @State private var availableProjects: [(String, String)] = []
    @State private var existingCycleKeys: Set<String> = []
    @State private var actionError: String?
    @State private var loadGeneration: UInt64 = 0
    @State private var refreshTick = 0

    /// Feuille d'édition ouverte (#516 / #883).
    struct TemplateSheet: Identifiable {
        enum Action { case create, edit, duplicate, reset, importSuperTeam, applySuperTeam }
        var action: Action
        var key: String
        var body: [String: Any]
        var isDefault: Bool = true
        var users: [String] = []
        var existingKeys: Set<String> = []
        var targetProjectID: String = ""
        var id: String { "\(action)-\(key)-\(targetProjectID)" }
    }

    private struct IdentifiableDict: Identifiable {
        let id: String
        let dict: [String: Any]
    }

    private func identifiable(_ raw: [[String: Any]], keyField: String = "id") -> [IdentifiableDict] {
        var seen: Set<String> = []
        return raw.enumerated().map { index, dict in
            let base = (dict[keyField] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "item-\(index)"
            let unique = seen.contains(base) ? "\(base)-\(index)" : base
            seen.insert(unique)
            return IdentifiableDict(id: unique, dict: dict)
        }
    }

    private static func freeDuplicateKey(from key: String, existing: Set<String>) -> String {
        let first = "\(key)-copie"
        if !existing.contains(first) { return first }
        var suffix = 2
        while existing.contains("\(first)-\(suffix)") { suffix += 1 }
        return "\(first)-\(suffix)"
    }

    private func duplicateBody(for item: TemplateSheet) -> [String: Any] {
        var dupBody = item.body
        let baseName = (dupBody["name"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? item.key
        dupBody["name"] = "\(baseName) (copie)"
        return dupBody
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Un projet garde sa propre copie : modifier un modèle ici ne change un projet que si vous le lui réappliquez dans Projets › Rôles › Modifier les affectations.")
                .font(.callout).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            toolbar
            if let actionError {
                FailureNote(message: actionError)
            }
            switch state {
            case .idle, .loading:
                InlineStatus(busy: true, message: "Lecture du catalogue…")
            case .failed(let message):
                FailureNote(message: message, diagnostic: loadDiagnostic, retry: { refreshTick += 1 })
            case .ready(let result):
                if kind == "super_team" { superTeamEntries(result) } else { entries(result) }
            }
        }
        .task(id: "\(kind)#\(refreshTick)") { await load(requestedKind: kind) }
        .sheet(item: $sheet) { item in
            switch item.action {
            case .reset:
                CatalogResetSheet(kind: kind, id: item.key, label: item.body["name"] as? String ?? item.key,
                                  isDefault: item.isDefault, users: item.users) { changed in
                    sheet = nil
                    if changed { refreshTick += 1 }
                }
            case .duplicate:
                let dupKey = Self.freeDuplicateKey(from: item.key, existing: item.existingKeys)
                TemplateEditor(kind: kind, id: dupKey, body: duplicateBody(for: item), isNew: true,
                               existingKeys: item.existingKeys) { changed in
                    sheet = nil
                    if changed { refreshTick += 1 }
                }
            case .importSuperTeam:
                let importedKey = item.existingKeys.contains(item.key)
                    ? Self.freeDuplicateKey(from: item.key, existing: item.existingKeys)
                    : item.key
                TemplateEditor(kind: "cycle_template", id: importedKey, body: item.body, isNew: true,
                               existingKeys: item.existingKeys) { changed in
                    sheet = nil
                    if changed { kind = "cycle_template"; refreshTick += 1 }
                }
            case .applySuperTeam:
                WorkflowEditor(projectID: item.targetProjectID, initialSuperTeamDomain: item.key) { changed in
                    sheet = nil
                    if changed { refreshTick += 1 }
                }
            default:
                TemplateEditor(kind: kind, id: item.key, body: item.body, isNew: item.action == .create,
                               existingKeys: item.existingKeys) { changed in
                    sheet = nil
                    if changed { refreshTick += 1 }
                }
            }
        }
    }

    private var kindPicker: some View {
        Picker("Gabarit", selection: $kind) {
            Text("Cycle de travail").tag("cycle_template")
            Text("Phases de projet").tag("project_template")
            Text("Super Team").tag("super_team")
        }
        .pickerStyle(.segmented)
        .labelsHidden()
        .frame(minWidth: 260, maxWidth: 420)
    }

    private var toolbarActions: some View {
        HStack(spacing: 8) {
            Button { refreshTick += 1 } label: {
                Label("Actualiser", systemImage: "arrow.clockwise")
            }
            .help("Recharger les gabarits affichés")
            if kind != "super_team" {
                let currentKeys: Set<String> = {
                    if case .ready(let result) = state, let map = result["entries"] as? [String: Any] {
                        return Set(map.keys)
                    }
                    return []
                }()
                Button("Nouveau gabarit") {
                    let empty: [String: Any] = kind == "cycle_template"
                        ? ["name": "", "steps": [["id": "etape", "name": "Étape", "roles": ["worker"]]]]
                        : ["name": "", "phases": [["id": "phase", "name": "Phase"]]]
                    sheet = TemplateSheet(action: .create, key: "", body: empty, existingKeys: currentKeys)
                }
            }
        }
    }

    private var toolbar: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 12) {
                kindPicker
                Spacer(minLength: 8)
                toolbarActions
            }
            VStack(alignment: .leading, spacing: 8) {
                kindPicker
                toolbarActions
            }
        }
    }

    @ViewBuilder private func entries(_ result: [String: Any]) -> some View {
        let entriesMap = result["entries"] as? [String: Any] ?? [:]
        let usage = result["usage"] as? [String: [String]] ?? [:]
        let defaults = Set(result["defaults"] as? [String] ?? [])
        let existingKeys = Set(entriesMap.keys)
        let isCycle = kind == "cycle_template"
        if entriesMap.isEmpty {
            Surface {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Aucun gabarit dans cette catégorie").font(.headline)
                    Text("Créez un nouveau gabarit ou cliquez sur Actualiser pour relire le catalogue.")
                        .font(.callout).foregroundStyle(.secondary)
                }
            }
        } else {
            ForEach(entriesMap.keys.sorted(), id: \.self) { key in
                let entry = entriesMap[key] as? [String: Any] ?? [:]
                let body = entry["body"] as? [String: Any] ?? [:]
                let items = (body["steps"] as? [[String: Any]]) ?? (body["phases"] as? [[String: Any]]) ?? []
                let modified = (entry["origin"] as? String) == "catalogue"
                let isDefault = defaults.isEmpty ? !modified : defaults.contains(key)
                let users = usage[key] ?? []
                Surface {
                    VStack(alignment: .leading, spacing: 10) {
                        ViewThatFits(in: .horizontal) {
                            HStack(spacing: 8) {
                                templateTitleLine(body: body, key: key, modified: modified)
                                Spacer(minLength: 8)
                                templateButtons(key: key, body: body, modified: modified, isDefault: isDefault,
                                                users: users, existingKeys: existingKeys)
                            }
                            VStack(alignment: .leading, spacing: 8) {
                                templateTitleLine(body: body, key: key, modified: modified)
                                templateButtons(key: key, body: body, modified: modified, isDefault: isDefault,
                                                users: users, existingKeys: existingKeys)
                            }
                        }
                        let countLabel = "\(items.count) \(isCycle ? (items.count > 1 ? "étapes" : "étape") : (items.count > 1 ? "phases" : "phase"))"
                        Text((users.isEmpty ? "Aucun projet ne l'utilise" : "Utilisé par : " + users.joined(separator: ", ")) + " · " + countLabel)
                            .font(.caption).foregroundStyle(.secondary)
                        ForEach(Array(identifiable(items).enumerated()), id: \.element.id) { index, wrapped in
                            let item = wrapped.dict
                            HStack(alignment: .firstTextBaseline, spacing: 6) {
                                Text("\(index + 1).").font(.caption.monospacedDigit()).foregroundStyle(.secondary).frame(width: 22, alignment: .trailing)
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(item["name"] as? String ?? item["id"] as? String ?? "")
                                    if let roles = item["roles"] as? [String], !roles.isEmpty {
                                        Text(roles.map { schema?.role($0) ?? $0 }.joined(separator: ", "))
                                            .font(.caption).foregroundStyle(.secondary)
                                            .fixedSize(horizontal: false, vertical: true)
                                    }
                                    if isCycle {
                                        StepMetaBadges(step: item, showSingle: false)
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    private func templateTitleLine(body: [String: Any], key: String, modified: Bool) -> some View {
        HStack(spacing: 8) {
            Text(body["name"] as? String ?? key).font(.headline)
            StatusBadge(label: modified ? "Modifié" : "Modèle fourni",
                        tone: .neutral,
                        context: "Origine",
                        showsSymbol: false)
                .help("Identifiant technique : \(key)")
        }
    }

    private func templateButtons(key: String, body: [String: Any], modified: Bool, isDefault: Bool,
                                 users: [String], existingKeys: Set<String>) -> some View {
        WrappingHStack(spacing: 8, lineSpacing: 6) {
            Button("Modifier") {
                sheet = TemplateSheet(action: .edit, key: key, body: body, isDefault: isDefault,
                                      users: users, existingKeys: existingKeys)
            }
            Button("Dupliquer") {
                sheet = TemplateSheet(action: .duplicate, key: key, body: body, isDefault: false,
                                      users: users, existingKeys: existingKeys)
            }
            if modified {
                Button(isDefault ? "Rétablir le modèle d’origine…" : "Supprimer…",
                       role: isDefault ? nil : .destructive) {
                    sheet = TemplateSheet(action: .reset, key: key, body: body, isDefault: isDefault,
                                          users: users, existingKeys: existingKeys)
                }
            }
        }
    }

    @ViewBuilder private func superTeamEntries(_ result: [String: Any]) -> some View {
        let details = result["details"] as? [String: [String: Any]] ?? [:]
        Surface {
            VStack(alignment: .leading, spacing: 6) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Image(systemName: "info.circle").foregroundStyle(.secondary)
                    Text("Modèles Super Team sélectionnables dans Projets › Rôles › Modifier les affectations, ou copiables dans Cycle de travail (#883).")
                        .font(.callout)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Text("Les rôles métier sont traduits explicitement vers les 9 rôles Reprise (#307). Les modes conseil, couloirs et panel se lancent en parallèle depuis Projets › Rôles (préflight G1 strict, prévisualisation à blanc disponible). Politique par défaut : Sans bloquant · Jalons critiques : Accord unanime.")
                    .font(.caption).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                if let onOpenPersonas {
                    Button("Voir les routes des personas") { onOpenPersonas() }
                        .buttonStyle(.link)
                        .font(.caption)
                }
            }
        }
        if details.isEmpty {
            Surface {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Aucun patron Super Team disponible").font(.headline)
                    Text("Cliquez sur Actualiser pour relire les modèles multi-domaines.")
                        .font(.callout).foregroundStyle(.secondary)
                }
            }
        } else {
            ForEach(details.keys.sorted(), id: \.self) { key in
                let detail = details[key] ?? [:]
                let template = detail["template"] as? [String: Any] ?? [:]
                let rolesMap = detail["roles"] as? [String: Any] ?? [:]
                let spaces = template["spaces"] as? [[String: Any]] ?? []
                let phases = template["phases"] as? [[String: Any]] ?? []
                let steps = template["steps"] as? [[String: Any]] ?? []
                let overrides = template["policy_overrides"] as? [String: Any] ?? [:]
                let phaseOverrides = (overrides["phases"] as? [String: String] ?? [:]).keys.sorted()
                let deliverableOverrides = (overrides["deliverables"] as? [String: String] ?? [:]).keys.sorted()
                let spacesByName = Dictionary(uniqueKeysWithValues: spaces.compactMap { space -> (String, [String: Any])? in
                    guard let name = space["name"] as? String else { return nil }
                    return (name, space)
                })
                let defaultPolicy = template["ship_policy"] as? String ?? "no_blocker"
                Surface {
                    VStack(alignment: .leading, spacing: 10) {
                        ViewThatFits(in: .horizontal) {
                            HStack(spacing: 8) {
                                superTeamTitleLine(template: template, key: key, defaultPolicy: defaultPolicy)
                                Spacer(minLength: 8)
                                spaceBadges(spaces)
                            }
                            VStack(alignment: .leading, spacing: 6) {
                                superTeamTitleLine(template: template, key: key, defaultPolicy: defaultPolicy)
                                spaceBadges(spaces)
                            }
                        }
                        if !phases.isEmpty {
                            VStack(alignment: .leading, spacing: 6) {
                                Text("Phases (\(phases.count))").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                                ForEach(identifiable(phases)) { wrapped in
                                    let phase = wrapped.dict
                                    let tplRef = phase["template"] as? String ?? ""
                                    let tplName = ((details[tplRef]?["template"] as? [String: Any])?["name"] as? String) ?? tplRef
                                    let spaceName = phase["space"] as? String ?? ""
                                    let space = spacesByName[spaceName]
                                    let encrypted = space?["encrypted"] as? Bool == true
                                    let kindLabel = StepMetaLabels.spaceKind(space?["kind"] as? String ?? "?", encrypted: encrypted)
                                    WrappingHStack(spacing: 6, lineSpacing: 4) {
                                        Text("• " + (phase["name"] as? String ?? wrapped.id)).font(.callout)
                                        Text("→ \(tplName)").font(.callout).foregroundStyle(.secondary)
                                        if !spaceName.isEmpty {
                                            StatusBadge(label: "\(kindLabel) : \(spaceName)",
                                                        tone: encrypted ? .attention : .neutral,
                                                        context: "Espace \(spaceName)",
                                                        showsSymbol: encrypted)
                                                .help("Gabarit référencé : \(tplRef) · espace technique : \(spaceName)")
                                        }
                                    }
                                }
                            }
                        }
                        if !steps.isEmpty {
                            if !phases.isEmpty {
                                Text("Jalon transverse").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                            }
                            ForEach(Array(identifiable(steps).enumerated()), id: \.element.id) { index, wrapped in
                                let step = wrapped.dict
                                let roleIDs = step["roles"] as? [String] ?? []
                                let roleNames = roleIDs.map { ((rolesMap[$0] as? [String: Any])?["name"] as? String) ?? $0 }
                                HStack(alignment: .firstTextBaseline, spacing: 6) {
                                    Text("\(index + 1).").font(.caption.monospacedDigit()).foregroundStyle(.secondary).frame(width: 22, alignment: .trailing)
                                    VStack(alignment: .leading, spacing: 4) {
                                        Text(step["name"] as? String ?? wrapped.id)
                                        if !roleNames.isEmpty {
                                            Text(roleNames.joined(separator: ", "))
                                                .font(.caption).foregroundStyle(.secondary)
                                                .fixedSize(horizontal: false, vertical: true)
                                        }
                                        StepMetaBadges(step: step, showSingle: true)
                                    }
                                }
                            }
                        }
                        if !phaseOverrides.isEmpty || !deliverableOverrides.isEmpty {
                            WrappingHStack(spacing: 6, lineSpacing: 4) {
                                Text("Surcharges :").font(.caption).foregroundStyle(.secondary)
                                StatusBadge(label: StepMetaLabels.shipPolicy("all_approve"),
                                            tone: .attention,
                                            context: "Politique surchargée",
                                            showsSymbol: true)
                                    .help("Identifiant technique : all_approve")
                                if !phaseOverrides.isEmpty {
                                    Text("phases (\(phaseOverrides.map(StepMetaLabels.phaseOverride).joined(separator: ", ")))")
                                        .font(.caption).foregroundStyle(.secondary)
                                }
                                if !deliverableOverrides.isEmpty {
                                    Text("livrables (\(deliverableOverrides.map(StepMetaLabels.deliverableOverride).joined(separator: ", ")))")
                                        .font(.caption).foregroundStyle(.secondary)
                                }
                            }
                        }
                        DisclosureGroup("Détails techniques (rôles, vérifieurs, couloirs, conseil)") {
                            superTeamTechnicalDetails(rolesMap: rolesMap, steps: steps)
                        }
                        .font(.caption)
                        Divider()
                        superTeamActions(domain: key)
                    }
                }
            }
        }
    }

    private func superTeamTitleLine(template: [String: Any], key: String, defaultPolicy: String) -> some View {
        HStack(spacing: 8) {
            Text(template["name"] as? String ?? key).font(.headline)
            StatusBadge(label: StepMetaLabels.shipPolicy(defaultPolicy),
                        tone: defaultPolicy == "all_approve" ? .attention : .neutral,
                        context: "Politique de sortie",
                        showsSymbol: defaultPolicy == "all_approve")
                .help("Identifiant technique : \(key) · politique par défaut : \(defaultPolicy)")
        }
    }

    private func spaceBadges(_ spaces: [[String: Any]]) -> some View {
        WrappingHStack(spacing: 4, lineSpacing: 4) {
            ForEach(identifiable(spaces, keyField: "name")) { wrapped in
                let space = wrapped.dict
                let spaceName = space["name"] as? String ?? wrapped.id
                let kindText = space["kind"] as? String ?? "?"
                let encrypted = space["encrypted"] as? Bool == true
                StatusBadge(label: "\(StepMetaLabels.spaceKind(kindText, encrypted: encrypted)) : \(spaceName)",
                            tone: encrypted ? .attention : .neutral,
                            context: "Espace \(spaceName)",
                            showsSymbol: encrypted)
                    .help("Type technique : \(kindText)\(encrypted ? " (chiffré)" : "")")
            }
        }
    }

    private func superTeamTechnicalDetails(rolesMap: [String: Any], steps: [[String: Any]]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            if !rolesMap.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    Text("Rôles et profils de droits").font(.caption.weight(.semibold))
                    ForEach(rolesMap.keys.sorted(), id: \.self) { roleID in
                        let role = rolesMap[roleID] as? [String: Any] ?? [:]
                        let name = role["name"] as? String ?? roleID
                        let profile = role["right_profile"] as? String ?? "?"
                        Text("• \(name) — \(StepMetaLabels.rightProfile(profile)) (\(profile))")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            ForEach(identifiable(steps)) { wrapped in
                let step = wrapped.dict
                let stages = step["council_stages"] as? [String] ?? []
                let proposals = step["proposals"] as? Int
                let lanes = step["lanes"] as? [[String: Any]] ?? []
                let lanesSource = step["lanes_source"] as? String
                let verifiers = step["verifiers"] as? [[String: Any]] ?? []
                if !stages.isEmpty || !lanes.isEmpty || lanesSource != nil || !verifiers.isEmpty {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(step["name"] as? String ?? wrapped.id).font(.caption.weight(.semibold))
                        if !stages.isEmpty {
                            let stageText = stages.map(StepMetaLabels.councilStage).joined(separator: " → ")
                            Text("• Conseil : \(stageText)" + (proposals.map { " (\($0) propositions)" } ?? ""))
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        if lanesSource == "project" {
                            Text("• Couloirs : définis par chaque projet (modules et tests).")
                                .font(.caption).foregroundStyle(.secondary)
                        } else if !lanes.isEmpty {
                            let laneText = lanes.map { lane in
                                let name = lane["lane"] as? String ?? "?"
                                let paths = (lane["paths"] as? [String] ?? []).joined(separator: ", ")
                                return "\(name) (\(paths))"
                            }.joined(separator: " · ")
                            Text("• Couloirs : \(laneText)")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        ForEach(identifiable(verifiers)) { wrappedVerifier in
                            let verifier = wrappedVerifier.dict
                            let vKind = verifier["kind"] as? String ?? "?"
                            let detailText: String = {
                                if vKind == "argv" {
                                    return (verifier["argv"] as? [String] ?? []).joined(separator: " ")
                                } else if vKind == "builtin" {
                                    return verifier["builtin"] as? String ?? "?"
                                } else {
                                    return verifier["reason"] as? String ?? ""
                                }
                            }()
                            let timeout = (verifier["timeout_s"] as? Int).map { " · max \($0) s" } ?? ""
                            let cwd = (verifier["cwd"] as? String).map { " · dossier : \($0)" } ?? ""
                            Text("• Vérifieur « \(wrappedVerifier.id) » (\(StepMetaLabels.verifierKind(vKind))) : \(detailText)\(cwd)\(timeout)")
                                .font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                        }
                    }
                }
            }
        }
        .padding(.top, 4)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func superTeamActions(domain: String) -> some View {
        WrappingHStack(spacing: 8, lineSpacing: 6) {
            Button("Copier dans le catalogue…") {
                Task { await openSuperTeamImport(domain: domain) }
            }
            .help("Convertir ce modèle vers les 9 rôles Reprise et l'ouvrir dans l'éditeur de cycle")
            if availableProjects.count == 1, let only = availableProjects.first {
                Button("Appliquer à « \(only.1) »…") {
                    actionError = nil
                    sheet = TemplateSheet(action: .applySuperTeam, key: domain, body: [:], targetProjectID: only.0)
                }
                .buttonStyle(.borderedProminent)
            } else if availableProjects.count > 1 {
                Menu("Appliquer à un projet…") {
                    ForEach(availableProjects, id: \.0) { pid, name in
                        Button(name) {
                            actionError = nil
                            sheet = TemplateSheet(action: .applySuperTeam, key: domain, body: [:], targetProjectID: pid)
                        }
                    }
                }
                .fixedSize()
            } else {
                Button("Appliquer à un projet…") {}
                    .disabled(true)
                    .help("Ajoutez d'abord un dépôt dans Projets.")
            }
        }
    }

    private func openSuperTeamImport(domain: String) async {
        actionError = nil
        let result = await RepriseCLI.run(["super-team", "export-workflow", "--domain", domain])
        guard result["status"] as? String == "ok",
              let cycle = result["cycle_template"] as? [String: Any],
              let cycleID = cycle["id"] as? String else {
            actionError = failure(result)
            return
        }
        sheet = TemplateSheet(action: .importSuperTeam, key: cycleID, body: cycle, existingKeys: existingCycleKeys)
    }

    private func load(requestedKind: String) async {
        loadGeneration &+= 1
        let generation = loadGeneration
        state = .loading
        loadDiagnostic = nil
        actionError = nil
        if requestedKind == "super_team" {
            async let templatesCall = RepriseCLI.run(["super-team", "templates", "--all"])
            async let projectsCall = RepriseCLI.run(["project-list"])
            async let cyclesCall = RepriseCLI.run(["catalog-list", "--kind", "cycle_template"])
            let (result, projectsRes, cyclesRes) = await (templatesCall, projectsCall, cyclesCall)
            guard !Task.isCancelled, generation == loadGeneration, kind == requestedKind else { return }
            if let rows = projectsRes["projects"] as? [[String: Any]] {
                availableProjects = rows.compactMap { row in
                    guard let id = row["id"] as? String else { return nil }
                    return (id, row["name"] as? String ?? id)
                }
            }
            if let entries = cyclesRes["entries"] as? [String: Any] {
                existingCycleKeys = Set(entries.keys)
            }
            if let details = result["details"] as? [String: [String: Any]] {
                state = .ready(["details": details])
            } else {
                loadDiagnostic = result["diagnostic"] as? String
                state = .failed(failure(result))
            }
            return
        }
        if schema == nil {
            let loadedSchema = await EditorSchema.load()
            guard !Task.isCancelled, generation == loadGeneration, kind == requestedKind else { return }
            schema = loadedSchema
        }
        let result = await RepriseCLI.run(["catalog-list", "--kind", requestedKind])
        guard !Task.isCancelled, generation == loadGeneration, kind == requestedKind else { return }
        if result["status"] as? String == "ok" {
            state = .ready(result)
        } else {
            loadDiagnostic = result["diagnostic"] as? String
            state = .failed(failure(result))
        }
    }
}

// MARK: - Routage des requêtes : personas

struct PersonasPage: View {
    @ObservedObject var app: App
    @State private var catalog: Loaded<[String: Any]> = .idle
    @State private var schema: EditorSchema?
    @State private var selected: String?
    @State private var routes: Loaded<[String: Any]> = .idle
    @State private var sheet: PersonaSheet?

    /// Feuille d'édition ouverte (#516).
    enum PersonaSheet: Identifiable {
        case create, edit(String), duplicate(String), reset(String)
        var id: String {
            switch self {
            case .create: "create"
            case .edit(let key): "edit:" + key
            case .duplicate(let key): "duplicate:" + key
            case .reset(let key): "reset:" + key
            }
        }
    }

    static let classText: [String: String] = [
        "rapide": "rapide : priorité à une route locale gratuite, sinon la moins chère.",
        "exigeant": "exigeant : préfère une qualité proche du meilleur modèle ; avertit si elle est insuffisante ou non mesurée.",
        "interactif": "interactif : exige une réponse mesurée rapide (premier mot et réponse complète).",
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            PageIntro(what: "Un persona est un rôle (chercheur, relecteur…) tenu par une liste ordonnée de routes : harness, fournisseur et modèle.",
                      why: "Le routage automatique ne choisit jamais une route payée à l'usage. Une valeur « non mesuré » n'est jamais remplacée par zéro.")
            switch catalog {
            case .idle, .loading: InlineStatus(busy: true, message: "Lecture des personas…")
            case .failed(let message): FailureNote(message: message, retry: load)
            case .ready(let result):
                let entries = result["entries"] as? [String: Any] ?? [:]
                toolbar(entries)
                HStack(alignment: .top, spacing: 18) {
                    List(entries.keys.sorted(), id: \.self, selection: $selected) { key in
                        let entry = entries[key] as? [String: Any] ?? [:]
                        let body = entry["body"] as? [String: Any] ?? [:]
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 6) {
                                Text(body["name"] as? String ?? key)
                                if entry["origin"] as? String == "catalogue" { StatusBadge(label: "modifié", tone: .neutral, showsSymbol: false) }
                            }
                            Text(body["specialty"] as? String ?? "").font(.caption).foregroundStyle(.secondary).lineLimit(2)
                        }.tag(key)
                    }
                    .frame(minWidth: 240, idealWidth: 280, maxWidth: 320, minHeight: 360)
                    detail
                }
            }
        }
        .task { if case .idle = catalog { load() } }
        .onChange(of: selected) { _, key in if let key { loadRoutes(key) } }
        .sheet(item: $sheet) { item in sheetView(item) }
    }

    @ViewBuilder private func toolbar(_ entries: [String: Any]) -> some View {
        let entry = selected.flatMap { entries[$0] as? [String: Any] }
        HStack {
            Button("Nouveau persona") { sheet = .create }
            Button("Modifier") { if let selected { sheet = .edit(selected) } }.disabled(entry == nil)
            Button("Dupliquer") { if let selected { sheet = .duplicate(selected) } }.disabled(entry == nil)
            Button("Retirer les modifications…") { if let selected { sheet = .reset(selected) } }
                .disabled(entry?["origin"] as? String != "catalogue")
                .help("Revenir à la version livrée, ou supprimer un persona ajouté")
            Spacer()
            Button("Essayer dans le chat") { app.page = "pilotage" }
                .help("Ouvrir Pilotage : la demande y est confiée au persona affecté à l'étape choisie")
        }
    }

    @ViewBuilder private func sheetView(_ item: PersonaSheet) -> some View {
        let entries: [String: Any] = { if case .ready(let result) = catalog { return result["entries"] as? [String: Any] ?? [:] }; return [:] }()
        let bodyOf: (String) -> [String: Any] = { key in (entries[key] as? [String: Any])?["body"] as? [String: Any] ?? [:] }
        switch item {
        case .create:
            PersonaEditor(mode: .create, id: "", body: ["routes": [["harness": "codex"]]], onDone: closed)
        case .edit(let key):
            PersonaEditor(mode: .edit, id: key, body: bodyOf(key), onDone: closed)
        case .duplicate(let key):
            PersonaEditor(mode: .duplicate, id: key, body: bodyOf(key), onDone: closed)
        case .reset(let key):
            CatalogResetSheet(kind: "persona", id: key, label: bodyOf(key)["name"] as? String ?? key) { changed in
                sheet = nil
                if changed { selected = nil; load() }
            }
        }
    }

    private func closed(_ saved: String?) {
        sheet = nil
        guard let saved else { return }
        selected = saved
        load()
        loadRoutes(saved)
    }

    @ViewBuilder private var detail: some View {
        switch routes {
        case .idle: Text("Choisissez un persona.").foregroundStyle(.secondary)
        case .loading: InlineStatus(busy: true, message: "Lecture des caractéristiques des modèles…")
        case .failed(let message): FailureNote(message: message)
        case .ready(let result):
            VStack(alignment: .leading, spacing: 12) {
                if result["measured"] as? Bool == false {
                    Label("Les caractéristiques des modèles n'ont pas encore été relevées.", systemImage: "info.circle")
                        .foregroundStyle(.secondary)
                }
                let rows = result["routes"] as? [[String: Any]] ?? []
                let measured = rows.contains { row in
                    (row["metrics"] as? [String: Any] ?? [:]).values.contains { $0 is Double || $0 is Int }
                }
                Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 8) {
                    GridRow {
                        Text("Route").font(.caption.weight(.semibold))
                        Term(text: "Facturation", explanation: "Gratuit et Inclus (abonnement) peuvent être choisis automatiquement ; Payant ou Inconnu jamais.").font(.caption.weight(.semibold))
                        if measured {
                            Term(text: "Prix", explanation: "Prix pour un million de jetons (3 en entrée pour 1 en sortie), en dollars.").font(.caption.weight(.semibold))
                            Term(text: "Qualité", explanation: "Indice de qualité publié par les classements externes, sur 100.").font(.caption.weight(.semibold))
                            Term(text: "Premier mot", explanation: "Délai médian avant le premier mot de la réponse, publié par les classements.").font(.caption.weight(.semibold))
                        }
                        Text("État").font(.caption.weight(.semibold))
                    }
                    ForEach(rows.indices, id: \.self) { index in
                        let row = rows[index]
                        let metrics = row["metrics"] as? [String: Any] ?? [:]
                        GridRow {
                            Text(schema?.route(row["route"] as? [String: Any] ?? [:]) ?? routeName(row["route"] as? [String: Any] ?? [:]))
                            billingBadge(row["billing"] as? String ?? "unknown")
                            if measured {
                                metric(metrics["price_per_mtok"], unit: .price)
                                metric(metrics["quality_index"], unit: .score)
                                metric(metrics["ttft_ms"], unit: .seconds)
                            }
                            routeState(row)
                        }
                    }
                }
                if !measured {
                    Text("Prix, qualité et délais apparaîtront ici dès qu'un classement aura relevé ces modèles.").font(.caption).foregroundStyle(.secondary)
                }
                let automatic = result["automatic"] as? [String: Any] ?? [:]
                if let taskClass = automatic["task_class"] as? String {
                    Surface {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("Routage automatique").font(.headline)
                            Text("Classe de tâche " + (Self.classText[taskClass] ?? taskClass)).font(.callout)
                            if let choice = automatic["choice"] as? String {
                                StatusBadge(label: "route choisie : " + choice, tone: .ok)
                                if let warning = automatic["warning"] as? String {
                                    Label(warning, systemImage: StatusTone.attention.symbol).font(.caption).foregroundStyle(.orange)
                                }
                            } else {
                                StatusBadge(label: automatic["note"] as? String ?? "aucune route choisie", tone: .attention)
                            }
                        }
                    }
                } else {
                    Text("Pas de classe de tâche : la première route disponible de la liste est utilisée.").font(.caption).foregroundStyle(.secondary)
                }
                RankingsPanel(routes: rows) { if let selected { loadRoutes(selected) } }
            }
        }
    }

    static let billingText: [String: (String, StatusTone)] = [
        "free": ("Gratuit", .ok), "included": ("Inclus", .ok), "paid": ("Payant", .attention), "unknown": ("Inconnu", .neutral),
    ]

    @ViewBuilder private func billingBadge(_ billing: String) -> some View {
        let (label, tone) = Self.billingText[billing] ?? (billing, .neutral)
        StatusBadge(label: label, tone: tone, context: "Facturation", showsSymbol: false)
    }

    static let vetoText: [String: String] = [
        "refus-recent": "refus récent", "quota-perime": "quota non vérifié depuis 24 h",
    ]

    /// Trois états seulement (revue 12/12, point 6) : OK, À vérifier, Problème.
    @ViewBuilder private func routeState(_ row: [String: Any]) -> some View {
        let reasons = (row["vetos"] as? [String] ?? []).filter { $0 != "paid" && $0 != "unknown" }
        if row["conflict"] as? Bool == true {
            StatusBadge(label: "À vérifier : sources en désaccord", tone: .attention)
        } else if reasons.contains("refus-recent") {
            StatusBadge(label: "Problème : " + (Self.vetoText["refus-recent"] ?? ""), tone: .problem)
        } else if let first = reasons.first {
            StatusBadge(label: "À vérifier : " + (Self.vetoText[first] ?? first), tone: .attention)
        } else {
            StatusBadge(label: "OK", tone: .ok)
        }
    }

    private func routeName(_ route: [String: Any]) -> String {
        [route["harness"], route["provider"], route["model"]].compactMap { $0 as? String }.joined(separator: " / ")
    }

    enum MetricUnit { case price, score, seconds }

    @ViewBuilder private func metric(_ value: Any?, unit: MetricUnit) -> some View {
        if let number = (value as? Double) ?? (value as? Int).map(Double.init) {
            switch unit {
            case .price: Text(String(format: "%.2f $", number)).monospacedDigit()
            case .score: Text(String(format: "%.0f", number)).monospacedDigit()
            case .seconds: Text(String(format: "%.1f s", number / 1000)).monospacedDigit()
            }
        } else { Text("non mesuré").foregroundStyle(.secondary) }
    }

    private func load() {
        catalog = .loading
        Task {
            if schema == nil { schema = await EditorSchema.load() }
            let result = await RepriseCLI.run(["catalog-list", "--kind", "persona"])
            catalog = result["status"] as? String == "ok" ? .ready(result) : .failed(failure(result))
            if selected == nil { selected = (result["entries"] as? [String: Any])?.keys.sorted().first }
        }
    }

    private func loadRoutes(_ key: String) {
        routes = .loading
        Task {
            let result = await RepriseCLI.run(["persona-routes", "--persona", key])
            routes = result["status"] as? String == "ok" ? .ready(result) : .failed(failure(result))
        }
    }
}

// MARK: - Hypervision : arrêts quota et saturation

struct StopsPage: View {
    @ObservedObject var app: App

    static let stateText: [String: (String, StatusTone)] = [
        "quota_confirmed": ("Quota épuisé (confirmé par le fournisseur)", .problem),
        "quota_candidate": ("Quota probablement épuisé (à confirmer)", .attention),
        "rate_limited": ("Serveur saturé ou limite de débit : nouvel essai prévu", .attention),
    ]

    var body: some View {
        let all: [[String: Any]] = app.snapshot["sessions"] as? [[String: Any]] ?? []
        let rows: [[String: Any]] = all.filter { Self.stateText[$0["state"] as? String ?? ""] != nil }
        VStack(alignment: .leading, spacing: 16) {
            PageIntro(what: "Le rôle premier de Reprise : repérer les sessions d'agents arrêtées parce qu'un quota est épuisé ou que le serveur d'inférence est saturé, et dire quand elles pourront reprendre.",
                      why: "Une échéance « fournisseur » vient du fournisseur ; « attente locale » est une estimation de Reprise.")
            if let coverage = app.snapshot["coverage"] as? [String: Any] {
                ForEach(coverage.keys.sorted(), id: \.self) { provider in
                    let value = coverage[provider] as? [String: Any] ?? [:]
                    let total = value["total"] as? Int ?? 0, read = value["recognized"] as? Int ?? 0
                    HStack {
                        Text("Journaux \(provider) lus").font(.callout)
                        StatusBadge(label: "\(read) sur \(total)", tone: read == total ? .ok : .attention, context: "Couverture \(provider)")
                    }
                }
            }
            if rows.isEmpty {
                Surface { Label("Aucun arrêt pour quota ou saturation dans les sessions récentes.", systemImage: "checkmark.circle") }
            } else {
                ForEach(rows.indices, id: \.self) { index in
                    let row = rows[index]
                    let (label, tone) = Self.stateText[row["state"] as? String ?? ""] ?? ("", .neutral)
                    Surface {
                        VStack(alignment: .leading, spacing: 6) {
                            HStack {
                                Text(row["title"] as? String ?? "Session").font(.headline).lineLimit(1)
                                Spacer()
                                Text(row["provider"] as? String ?? "").foregroundStyle(.secondary)
                            }
                            StatusBadge(label: label, tone: tone)
                            if let retry = row["retry_at"] as? Double {
                                Text("Reprise possible vers " + Date(timeIntervalSince1970: retry).formatted(date: .abbreviated, time: .shortened)
                                     + ((row["retry_source"] as? String) == "local_backoff" ? " (attente locale)" : " (échéance fournisseur)"))
                                    .font(.callout)
                            } else {
                                Text("Échéance inconnue : le fournisseur ne l'a pas donnée.").font(.callout).foregroundStyle(.secondary)
                            }
                            if let cwd = row["cwd"] as? String, !cwd.isEmpty { Text(cwd).font(.caption).foregroundStyle(.secondary).textSelection(.enabled) }
                        }
                    }
                }
            }
        }
    }
}
