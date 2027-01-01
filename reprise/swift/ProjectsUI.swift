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
                        ? "Délai dépassé : la lecture a été arrêtée."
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
    @State private var selected: String?
    @State private var adding = false

    var body: some View {
        VStack(alignment: .leading, spacing: Layout.sectionSpacing) {
            PageIntro(what: "Un projet = un dépôt Git suivi par Reprise. Choisissez-en un pour voir ses phases, qui fait quoi à chaque étape, et l'avancement de ses issues.",
                      why: "Rien n'est modifié ici sans proposition puis confirmation.")
            switch projects {
            case .idle, .loading:
                InlineStatus(busy: true, message: "Lecture des projets…")
            case .failed(let message):
                FailureNote(message: message, retry: load)
            case .ready(let rows) where rows.isEmpty:
                Surface {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Aucun projet enregistré").font(.headline)
                        Text("Choisissez un dépôt Git déjà présent sur ce Mac : Reprise le suit sans rien y modifier.").font(.callout)
                        Button("Ajouter un dépôt…") { adding = true }
                    }
                }
            case .ready(let rows):
                HStack {
                    Picker("Projet", selection: $selected) {
                        ForEach(rows.indices, id: \.self) { index in
                            let row = rows[index]
                            Text(row["name"] as? String ?? row["id"] as? String ?? "?").tag(row["id"] as? String)
                        }
                    }
                    .pickerStyle(.menu)
                    .frame(maxWidth: 360)
                    Button("Ajouter un dépôt…") { adding = true }
                }
                if let id = selected, let project = rows.first(where: { $0["id"] as? String == id }) {
                    ProjectSheet(app: app, project: project, onChanged: load).id(id)
                }
            }
        }
        .task { if case .idle = projects { load() } }
        .sheet(isPresented: $adding) {
            AddRepositorySheet { created in
                adding = false
                if let created { selected = created; load() }
            }
        }
    }

    private func load() {
        projects = .loading
        Task {
            let result = await RepriseCLI.run(["project-list"])
            if result["status"] as? String == "ok", let rows = result["projects"] as? [[String: Any]] {
                projects = .ready(rows)
                if selected == nil { selected = rows.first?["id"] as? String }
            } else { projects = .failed(failure(result)) }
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
        VStack(alignment: .leading, spacing: 18) {
            HStack {
                Picker("Vue", selection: $tab) {
                    Text("Rôles").tag("roles")
                    Text("Avancement").tag("kanban")
                    Text("Tests").tag("ci")
                    Text("Réglages").tag("settings")
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(maxWidth: 460)
                Spacer()
                // #466 (revue 12/12, point 3) : un seul « Pilotage », le chat ; le projet y est présélectionné.
                Button("Demander quelque chose sur ce projet…") {
                    UserDefaults.standard.set(id, forKey: "pilotageProject")
                    app.page = "pilotage"
                }
            }
            switch tab {
            case "kanban": KanbanView(projectID: id)
            case "ci": CIView(project: project)
            case "settings": ProjectSettingsView(project: project, onChanged: onChanged)
            default: PhasesView(projectID: id)
            }
        }
    }
}

// MARK: Phases et rôles

struct PhasesView: View {
    var projectID: String
    @State private var state: Loaded<[String: Any]> = .idle
    @State private var phase: String?
    @State private var editing = false
    @State private var names: [String: String] = [:]  // persona → nom lisible
    @State private var schema: EditorSchema?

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
        switch state {
        case .idle, .loading:
            InlineStatus(busy: true, message: "Lecture du modèle de travail du projet…").task { load() }
        case .failed(let message):
            FailureNote(message: message, retry: load)
        case .ready(let result):
            content(result)
                .sheet(isPresented: $editing) {
                    WorkflowEditor(projectID: projectID) { changed in
                        editing = false
                        if changed { load() }
                    }
                }
        }
    }

    @ViewBuilder private func content(_ result: [String: Any]) -> some View {
        let workflow = result["workflow"] as? [String: Any] ?? [:]
        let phases = (workflow["project_template"] as? [String: Any])?["phases"] as? [[String: Any]] ?? []
        let steps = (workflow["cycle_template"] as? [String: Any])?["steps"] as? [[String: Any]] ?? []
        let effective = result["effective"] as? [String: Any] ?? [:]
        let current = phase ?? (workflow["current_phase"] as? String) ?? phases.first?["id"] as? String
        VStack(alignment: .leading, spacing: 18) {
            HStack(alignment: .top) {
                PageIntro(what: "Un projet traverse des phases (cadrage, prototype…). À chaque phase, chaque étape du cycle est confiée à un persona : un rôle tenu par un modèle précis.",
                          why: "Une phase reprend les choix de base, sauf ce qui est marqué « propre à cette phase ».")
                Spacer()
                Button("Modifier les affectations…") { editing = true }
            }
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    ForEach(phases.indices, id: \.self) { index in
                        let item = phases[index]
                        let pid = item["id"] as? String ?? ""
                        Button { phase = pid } label: {
                            HStack(spacing: 6) {
                                Text("\(index + 1)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                                Text(item["name"] as? String ?? pid)
                                if pid == (workflow["current_phase"] as? String) { StatusBadge(label: "en cours", tone: .ok, showsSymbol: false) }
                            }
                        }
                        .buttonStyle(.bordered)
                        .tint(pid == current ? .accentColor : .secondary)
                        .accessibilityAddTraits(pid == current ? .isSelected : [])
                    }
                }
            }
            if let current {
                let view = (effective[current] as? [String: Any]) ?? [:]
                Surface {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            Text("Orchestrateur de la phase").font(.headline)
                            Spacer()
                            Text(label(((view["orchestrator"] as? [String: Any])?["persona"] as? String) ?? (view["orchestrator"] as? String)))
                                .foregroundStyle(.secondary)
                        }
                        Divider()
                        Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 8) {
                            GridRow {
                                Text("Étape").font(.caption.weight(.semibold))
                                Text("Rôle requis").font(.caption.weight(.semibold))
                                Text("Persona").font(.caption.weight(.semibold))
                            }
                            ForEach(steps.indices, id: \.self) { index in
                                let step = steps[index]
                                let sid = step["id"] as? String ?? ""
                                let assigned = (view["steps"] as? [String: Any])?[sid] as? [String: Any] ?? [:]
                                GridRow {
                                    VStack(alignment: .leading, spacing: 3) {
                                        Text(step["name"] as? String ?? sid)
                                        stepMetaBadges(step)
                                    }
                                    Text((step["roles"] as? [String] ?? []).map { schema?.role($0) ?? $0 }.joined(separator: ", ")).foregroundStyle(.secondary)
                                    HStack(spacing: 6) {
                                        Text(label((assigned["assigned"] as? String) == "@orchestrateur" ? "@orchestrateur" : assigned["persona"] as? String))
                                        // « Origine » n'apparaît que pour une valeur propre à la phase (#473, revue 12/12).
                                        if (assigned["origin"] as? String) == "phase" { StatusBadge(label: "propre à cette phase", tone: .neutral, showsSymbol: false) }
                                    }
                                }
                            }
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
                        ForEach(warnings.indices, id: \.self) { index in
                            let warning = warnings[index]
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

    @ViewBuilder private func stepMetaBadges(_ step: [String: Any]) -> some View {
        StepMetaBadges(step: step, showSingle: false)
    }

    private func load() {
        state = .loading
        Task {
            async let shown = RepriseCLI.run(["project-workflow-show", "--project-id", projectID])
            async let catalog = RepriseCLI.run(["catalog-list", "--kind", "persona"])
            let (result, people) = await (shown, catalog)
            names = ((people["entries"] as? [String: Any]) ?? [:]).reduce(into: [:]) { partial, item in
                partial[item.key] = ((item.value as? [String: Any])?["body"] as? [String: Any])?["name"] as? String ?? item.key
            }
            if schema == nil { schema = await EditorSchema.load() }
            state = result["status"] as? String == "ok" ? .ready(result) : .failed(failure(result))
        }
    }
}

// MARK: Kanban

struct KanbanView: View {
    var projectID: String
    @State private var state: Loaded<[String: Any]> = .idle
    @State private var phase = ""
    @State private var deep = false
    @State private var move: [String: Any]?
    @State private var moveError: String?
    @State private var copied = false
    @State private var applying = false
    @State private var moved: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            PageIntro(what: "Les issues ouvertes du dépôt, rangées par étape du cycle (label etape:…). Filtrez par phase (label phase:…).",
                      why: "Lecture seule ici. Une carte se déplace par proposition puis confirmation ; depuis l'app, la confirmation attend #438.")
            HStack(spacing: 12) {
                TextField("Phase (vide = toutes)", text: $phase).frame(maxWidth: 200)
                Toggle("Lire aussi branches liées et réservations (plus lent)", isOn: $deep)
                Button("Actualiser", action: load)
            }
            switch state {
            case .idle, .loading:
                InlineStatus(busy: true, message: "Lecture des issues sur GitHub (lecture auditée)…")
            case .failed(let message):
                FailureNote(message: message, retry: load)
            case .ready(let board):
                if let moved { Label(moved, systemImage: "checkmark.circle").foregroundStyle(StatusTone.ok.color) }
                if let move { moveView(move) }
                if let moveError { FailureNote(message: moveError) }
                boardView(board)
            }
        }
        .task { if case .idle = state { load() } }
    }

    @ViewBuilder private func boardView(_ board: [String: Any]) -> some View {
        let raw = board["columns"] as? [[String: Any]] ?? []
        // Les issues sans label etape: d'abord : sinon le tableau semble vide alors qu'elles sont hors écran.
        let columns = raw.filter { $0["id"] as? String == "non-classe" && !($0["cards"] as? [Any] ?? []).isEmpty }
            + raw.filter { !($0["id"] as? String == "non-classe" && !($0["cards"] as? [Any] ?? []).isEmpty) }
        let unclassified = (raw.first { $0["id"] as? String == "non-classe" }?["cards"] as? [Any] ?? []).count
        if unclassified > 0 {
            Label("\(unclassified) issue(s) sans étape : ajoutez le label etape:<étape> (proposition puis confirmation : reprise project-kanban-move) pour les ranger.", systemImage: "tray.full")
                .font(.callout)
        }
        if board["truncated"] as? Bool == true {
            Label("Plus de 500 issues : la liste est tronquée.", systemImage: "scissors").foregroundStyle(.orange)
        }
        if let unread = board["unread"] as? [String], !unread.isEmpty {
            Text("Non lu dans ce mode : " + unread.map { $0 == "claim" ? "réservations" : "branches liées" }.joined(separator: ", ") + ".")
                .font(.caption).foregroundStyle(.secondary)
        }
        if let hidden = board["hidden_by_phase"] as? Int, hidden > 0 {
            Text("\(hidden) issue(s) masquée(s) par le filtre de phase.").font(.caption).foregroundStyle(.secondary)
        }
        ScrollView(.horizontal) {
            HStack(alignment: .top, spacing: 12) {
                ForEach(columns.indices, id: \.self) { index in
                    let column = columns[index]
                    let cards = column["cards"] as? [[String: Any]] ?? []
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text(column["name"] as? String ?? "").font(.headline)
                            Spacer()
                            Text("\(cards.count)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                        }
                        if cards.isEmpty { Text("Vide").font(.caption).foregroundStyle(.tertiary) }
                        ForEach(cards.indices, id: \.self) { cardIndex in card(cards[cardIndex]) }
                    }
                    .frame(width: 240, alignment: .topLeading)
                    .padding(10)
                    .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: Layout.insetRadius))
                }
            }
        }
    }

    @ViewBuilder private func card(_ card: [String: Any]) -> some View {
        let number = card["number"] as? Int ?? 0
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline) {
                Text("#\(number)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                Text(card["title"] as? String ?? "").font(.callout).lineLimit(3)
            }
            HStack(spacing: 4) {
                ForEach(card["agent"] as? [String] ?? [], id: \.self) { StatusBadge(label: "agent " + $0, tone: .neutral, showsSymbol: false) }
                ForEach(card["work"] as? [String] ?? [], id: \.self) { StatusBadge(label: $0, tone: $0 == "active" ? .ok : .neutral, showsSymbol: false) }
            }
            ForEach((card["pulls"] as? [[String: Any]] ?? []).indices, id: \.self) { index in
                let pull = (card["pulls"] as? [[String: Any]] ?? [])[index]
                let ci = pull["ci"] as? String ?? "non lu"
                HStack(spacing: 4) {
                    Text("PR #\(pull["number"] as? Int ?? 0)").font(.caption)
                    StatusBadge(label: "CI " + ciLabel(ci), tone: ci == "success" ? .ok : ci == "failure" ? .problem : ci == "pending" ? .attention : .neutral, context: "PR")
                }
            }
            if let claim = card["claim"] as? [String: Any] {
                Text("Réservée par \(claim["agent"] as? String ?? "?") · \(claim["branch"] as? String ?? "")").font(.caption).foregroundStyle(.secondary)
            }
            ForEach((card["warnings"] as? [[String: Any]] ?? []).indices, id: \.self) { index in
                let warning = (card["warnings"] as? [[String: Any]] ?? [])[index]
                Label(warning["message"] as? String ?? "", systemImage: StatusTone.attention.symbol).font(.caption).foregroundStyle(.orange)
            }
            HStack {
                if let url = card["url"] as? String, let link = URL(string: url) {
                    Link("Ouvrir sur GitHub", destination: link).font(.caption)
                }
                Spacer()
                if case .ready(let board) = state {
                    Menu("Déplacer vers…") {
                        ForEach((board["columns"] as? [[String: Any]] ?? []).filter { $0["id"] as? String != "non-classe" }.indices, id: \.self) { index in
                            let column = (board["columns"] as? [[String: Any]] ?? []).filter { $0["id"] as? String != "non-classe" }[index]
                            Button(column["name"] as? String ?? "") { proposeMove(number, to: column["id"] as? String ?? "") }
                        }
                    }
                    .menuStyle(.borderlessButton).fixedSize().font(.caption)
                    .accessibilityLabel("Déplacer l'issue \(number) vers une autre étape")
                }
            }
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.background, in: RoundedRectangle(cornerRadius: 8))
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder private func moveView(_ move: [String: Any]) -> some View {
        let number = move["number"] as? Int ?? 0
        let add = (move["add"] as? [String] ?? []).joined(separator: ", ")
        let remove = (move["remove"] as? [String] ?? []).joined(separator: ", ")
        Surface {
            VStack(alignment: .leading, spacing: 8) {
                Text("Déplacement proposé pour l'issue #\(number)").font(.headline)
                if add.isEmpty && remove.isEmpty {
                    Text("L'issue est déjà dans cette étape : rien à faire.").foregroundStyle(.secondary)
                } else {
                    Text("Label ajouté : " + (add.isEmpty ? "aucun" : add) + " · retiré : " + (remove.isEmpty ? "aucun" : remove))
                    Text("« Appliquer » demande votre Touch ID ou votre mot de passe macOS : la fenêtre système rappelle l'issue, le déplacement et son empreinte. Rien n'est écrit sans cette confirmation, et la proposition est refusée si l'issue a changé entre-temps. Sans Touch ID, copiez la commande et collez-la dans Terminal.")
                        .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    HStack {
                        Button(applying ? "Confirmation…" : "Appliquer (Touch ID)") { applyMove(move) }
                            .buttonStyle(.borderedProminent)
                            .disabled(applying)
                        Button(copied ? "Commande copiée" : "Copier la commande Terminal") {
                            let line = RepriseCLI.commandLine(["project-kanban-move", "--project-id", projectID, "--issue", String(number),
                                                               "--field", move["field"] as? String ?? "etape", "--to", (move["target"] as? String) ?? "",
                                                               "--sha256", move["sha256"] as? String ?? ""])
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(line, forType: .string)
                            copied = true
                        }
                        Button("Annuler") { self.move = nil }
                        Button("Actualiser après application", action: load)
                    }
                }
            }
        }
    }

    private func applyMove(_ move: [String: Any]) {
        let number = move["number"] as? Int ?? 0
        let target = move["target"] as? String ?? ""
        applying = true
        moveError = nil
        Task {
            let result = await RepriseCLI.run(["project-kanban-move", "--project-id", projectID, "--issue", String(number),
                                               "--field", move["field"] as? String ?? "etape", "--to", target,
                                               "--sha256", move["sha256"] as? String ?? "", "--confirm-presence"], timeout: 180)
            applying = false
            if result["status"] as? String == "ok", result["applied"] as? Bool == true {
                self.move = nil
                moved = "Issue #\(number) déplacée vers « \(target) »."
                load()
            } else if result["code"] as? String == "cancelled" {
                moveError = "Confirmation annulée : rien n'a été écrit."
            } else {
                moveError = failure(result)
            }
        }
    }

    private func proposeMove(_ number: Int, to target: String) {
        move = nil; moveError = nil; copied = false; moved = nil
        Task {
            let result = await RepriseCLI.run(["project-kanban-move", "--project-id", projectID, "--issue", String(number), "--field", "etape", "--to", target])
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

    private func load() {
        state = .loading
        var args = ["project-kanban", "--project-id", projectID]
        let trimmed = phase.trimmingCharacters(in: .whitespaces)
        if !trimmed.isEmpty { args += ["--phase", trimmed] }
        if deep { args.append("--deep") }
        Task {
            let result = await RepriseCLI.run(args, timeout: 180)
            state = result["status"] as? String == "ok" ? .ready(result) : .failed(failure(result))
        }
    }
}

// MARK: CI

struct CIView: View {
    var project: [String: Any]
    @State private var state: Loaded<[String: Any]> = .idle

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            PageIntro(what: "Reprise lance les tests déclarés par le projet (jamais une commande inventée), isolés du réseau, et garde le résultat par état exact du code.",
                      why: "Ciblé = les tests liés aux fichiers modifiés ; Complet = toute la suite, avant une fusion.")
            HStack {
                Button("Lancer les tests ciblés") { run("targeted") }
                Button("Lancer la suite complète") { run("full") }
            }
            .disabled({ if case .loading = state { return true }; return false }())
            switch state {
            case .idle:
                Text("Aucun résultat dans cette session.").foregroundStyle(.secondary)
            case .loading:
                InlineStatus(busy: true, message: "Tests en cours… (jusqu'à 10 minutes)")
            case .failed(let message):
                FailureNote(message: message)
            case .ready(let verdict):
                verdictView(verdict)
            }
        }
    }

    @ViewBuilder private func verdictView(_ verdict: [String: Any]) -> some View {
        let status = verdict["status"] as? String ?? "inconnu"
        let counts = verdict["counts"] as? [String: Any] ?? [:]
        Surface {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("Verdict").font(.headline)
                    Spacer()
                    StatusBadge(label: statusLabel(status), tone: status == "passed" ? .ok : ["flaky", "known_failures"].contains(status) ? .attention : .problem, context: "Tests")
                }
                Text("\(counts["tests"] as? Int ?? 0) tests · \(counts["failures"] as? Int ?? 0) échecs · \(counts["errors"] as? Int ?? 0) erreurs · \(counts["skipped"] as? Int ?? 0) ignorés")
                    .font(.callout.monospacedDigit())
                if verdict["cached"] as? Bool == true { Text("Résultat repris du cache : même état exact du code.").font(.caption).foregroundStyle(.secondary) }
                ForEach((verdict["failures"] as? [[String: Any]] ?? []).indices, id: \.self) { index in
                    let item = (verdict["failures"] as? [[String: Any]] ?? [])[index]
                    DisclosureGroup(item["test"] as? String ?? "test") {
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
        state = .loading
        Task {
            let result = await RepriseCLI.run(["verify", "--project-root", root, "--level", level], timeout: 660)
            if let status = result["status"] as? String, ["passed", "known_failures", "failed", "flaky", "timeout", "error"].contains(status) {
                state = .ready(result)
            } else if let verdict = result["verdict"] as? [String: Any] {
                state = .ready(verdict)
            } else {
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
    @State private var loadGeneration: UInt64 = 0
    @State private var refreshTick = 0

    /// Feuille d'édition ouverte (#516).
    struct TemplateSheet: Identifiable {
        enum Action { case create, edit, duplicate, reset }
        var action: Action
        var key: String
        var body: [String: Any]
        var isDefault: Bool = true
        var users: [String] = []
        var existingKeys: Set<String> = []
        var id: String { "\(action)-\(key)" }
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
                    Text("Aperçu déclaratif (#653) — lecture seule, non encore sélectionnable dans Projets (projets actuellement limités à Git et aux 9 rôles classiques).")
                        .font(.callout)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Text("Le cycle détaillé (onglet « Cycle de travail ») comporte 9 étapes ; ces patrons Super Team présentent une vue condensée par domaine. Politique par défaut : Sans bloquant · Jalons critiques : Accord unanime.")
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

    private func load(requestedKind: String) async {
        loadGeneration &+= 1
        let generation = loadGeneration
        state = .loading
        loadDiagnostic = nil
        if requestedKind == "super_team" {
            let result = await RepriseCLI.run(["super-team", "templates", "--all"])
            guard !Task.isCancelled, generation == loadGeneration, kind == requestedKind else { return }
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
