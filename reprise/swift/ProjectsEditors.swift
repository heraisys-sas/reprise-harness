import AppKit
import Foundation
import SwiftUI

// #516 : chaîne d'édition de l'interface. Le moteur (project_workflow, project_registry,
// external_rankings) valide tout ; l'app ne fait que composer une demande, afficher la
// proposition scellée (avant/après, avertissements, sha256) et la confirmer. Écritures
// locales du registre : aucune preuve de présence requise (#438 ne concerne que GitHub).

func editorFailure(_ result: [String: Any]) -> String {
    (result["message"] as? String) ?? (result["error"] as? String) ?? "Reprise a refusé la demande sans motif lisible."
}

func jsonText(_ value: Any?) -> String {
    guard let value, !(value is NSNull), JSONSerialization.isValidJSONObject(value),
          let data = try? JSONSerialization.data(withJSONObject: value, options: [.prettyPrinted, .sortedKeys]),
          let text = String(data: data, encoding: .utf8) else { return "—" }
    return text
}

func jsonArgument(_ value: [String: Any]) -> String {
    guard let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]),
          let text = String(data: data, encoding: .utf8) else { return "{}" }
    return text
}

/// Listes fermées du moteur (rôles, backends, classes de tâche), lues une fois par éditeur.
struct EditorSchema {
    var roles: [String] = []
    var taskClasses: [String] = []
    var backends: [String] = []
    var routedBackends: [String] = []
    var maxRoutes = 10
    var roleLabels: [String: String] = [:]
    var backendLabels: [String: String] = [:]
    var sentinelLabels: [String: String] = [:]

    func role(_ id: String) -> String { roleLabels[id] ?? id }
    func backend(_ id: String) -> String { backendLabels[id] ?? id }

    /// « Codex », « AutoClaw · GLM-5.3 » : jamais d'identifiant brut quand un libellé existe.
    func route(_ route: [String: Any]) -> String {
        let harness = route["harness"] as? String ?? ""
        let model = route["model"] as? String
        return backend(harness) + (model.map { " · " + $0 } ?? "")
    }

    static func load() async -> EditorSchema? {
        let result = await RepriseCLI.run(["catalog-schema"])
        guard result["status"] as? String == "ok" else { return nil }
        var schema = EditorSchema()
        schema.roles = result["roles"] as? [String] ?? []
        schema.taskClasses = result["task_classes"] as? [String] ?? []
        schema.backends = result["backends"] as? [String] ?? []
        schema.routedBackends = result["routed_backends"] as? [String] ?? []
        schema.maxRoutes = (result["limits"] as? [String: Any])?["routes"] as? Int ?? 10
        schema.roleLabels = result["role_labels"] as? [String: String] ?? [:]
        schema.backendLabels = result["backend_labels"] as? [String: String] ?? [:]
        schema.sentinelLabels = result["sentinel_labels"] as? [String: String] ?? [:]
        return schema
    }
}

// MARK: - Proposition puis confirmation

/// Affiche une proposition du moteur : action, avertissements (jamais bloquants), avant/après.
struct ProposalSummary: View {
    var proposal: [String: Any]

    var body: some View {
        let warnings = proposal["warnings"] as? [[String: Any]] ?? []
        let unchecked = proposal["unchecked"] as? [String] ?? []
        VStack(alignment: .leading, spacing: 8) {
            if let action = proposal["action"] as? String {
                Text(action == "suppression" ? "L'entrée sera supprimée." : "L'entrée reviendra à sa version livrée.")
                    .font(.callout.weight(.medium))
            }
            if warnings.isEmpty {
                Label("Aucun avertissement.", systemImage: "checkmark.circle").foregroundStyle(.secondary)
            } else {
                ForEach(warnings.indices, id: \.self) { index in
                    let warning = warnings[index]
                    let projects = (warning["projects"] as? [String] ?? []).joined(separator: ", ")
                    Label((warning["message"] as? String ?? warning["code"] as? String ?? "avertissement")
                          + (projects.isEmpty ? "" : " (" + projects + ")"),
                          systemImage: StatusTone.attention.symbol)
                        .foregroundStyle(StatusTone.attention.color)
                }
                Text("Les avertissements n'empêchent rien : ils signalent un risque, à vous de décider.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if !unchecked.isEmpty {
                Text("Non évalué faute de source : " + unchecked.joined(separator: ", ")).font(.caption).foregroundStyle(.secondary)
            }
            DisclosureGroup("Avant / après") {
                HStack(alignment: .top, spacing: 12) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Avant").font(.caption.weight(.semibold))
                        ScrollView { Text(jsonText(proposal["before"])).font(.caption.monospaced()).textSelection(.enabled) }
                    }
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Après").font(.caption.weight(.semibold))
                        ScrollView { Text(jsonText(proposal["after"])).font(.caption.monospaced()).textSelection(.enabled) }
                    }
                }
                .frame(maxHeight: 220)
            }
        }
    }
}

/// Barre « Vérifier la modification » → proposition → « Confirmer ».
/// propose renvoie le JSON du moteur ; apply reçoit le sha256 de la proposition affichée.
struct ProposeApplyBar: View {
    var proposeLabel = "Vérifier la modification"
    var propose: () async -> [String: Any]
    var apply: (String) async -> [String: Any]
    var onApplied: () -> Void
    @State private var proposal: [String: Any]?
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let error {
                Label(error, systemImage: StatusTone.problem.symbol).foregroundStyle(StatusTone.problem.color).textSelection(.enabled)
            }
            if let proposal {
                Surface { ProposalSummary(proposal: proposal) }
            }
            HStack {
                if busy { ProgressView().controlSize(.small) }
                Spacer()
                if proposal != nil {
                    Button("Modifier encore") { proposal = nil }
                    Button("Confirmer") { confirm() }.keyboardShortcut(.defaultAction).disabled(busy)
                } else {
                    Button(proposeLabel) { check() }.keyboardShortcut(.defaultAction).disabled(busy)
                }
            }
        }
    }

    private func check() {
        busy = true; error = nil
        Task {
            let result = await propose()
            busy = false
            if result["status"] as? String == "ok" {
                proposal = (result["proposal"] as? [String: Any]) ?? result
            } else { error = editorFailure(result) }
        }
    }

    private func confirm() {
        guard let sha = proposal?["sha256"] as? String else { error = "Proposition sans empreinte : relancer la vérification."; return }
        busy = true; error = nil
        Task {
            let result = await apply(sha)
            busy = false
            if result["status"] as? String == "ok" { onApplied() } else { error = editorFailure(result); proposal = nil }
        }
    }
}

/// En-tête commun des feuilles d'édition.
struct EditorHeader: View {
    var title: String
    var subtitle: String
    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.title2.weight(.semibold))
            Text(subtitle).font(.callout).foregroundStyle(.secondary)
        }
    }
}

// MARK: - Personas

struct RouteDraft: Identifiable, Equatable {
    let id = UUID()
    var harness: String
    var provider: String
    var model: String

    init(harness: String, provider: String = "", model: String = "") {
        self.harness = harness; self.provider = provider; self.model = model
    }

    init(_ raw: [String: Any]) {
        self.init(harness: raw["harness"] as? String ?? "", provider: raw["provider"] as? String ?? "",
                  model: raw["model"] as? String ?? "")
    }

    var json: [String: Any] {
        ["harness": harness, "provider": RouteDraft.optional(provider), "model": RouteDraft.optional(model)]
    }

    static func optional(_ text: String) -> Any {
        let trimmed = text.trimmingCharacters(in: .whitespaces)
        if trimmed.isEmpty { return NSNull() }
        return trimmed
    }
}

struct PersonaDraft {
    var id: String
    var name: String
    var specialty: String
    var instructions: String
    var taskClass: String  // "" = aucune
    var routes: [RouteDraft]

    init(id: String, body: [String: Any]) {
        self.id = id
        name = body["name"] as? String ?? ""
        specialty = body["specialty"] as? String ?? ""
        instructions = body["instructions"] as? String ?? ""
        taskClass = body["task_class"] as? String ?? ""
        routes = (body["routes"] as? [[String: Any]] ?? []).map(RouteDraft.init)
    }

    var json: [String: Any] {
        ["name": name, "specialty": specialty, "instructions": instructions,
         "task_class": RouteDraft.optional(taskClass),
         "routes": routes.map(\.json)]
    }
}

struct PersonaEditor: View {
    enum Mode { case create, edit, duplicate }
    var mode: Mode
    var onDone: (String?) -> Void
    @State private var draft: PersonaDraft
    @State private var schema: EditorSchema?

    init(mode: Mode, id: String, body: [String: Any], onDone: @escaping (String?) -> Void) {
        self.mode = mode
        self.onDone = onDone
        var start = PersonaDraft(id: id, body: body)
        if mode == .duplicate { start.id = id + "-copie"; start.name += " (copie)" }
        if start.routes.isEmpty { start.routes = [RouteDraft(harness: "codex")] }
        _draft = State(initialValue: start)
    }

    static let classText: [String: String] = [
        "rapide": "rapide : une route locale gratuite d'abord, sinon la moins chère",
        "exigeant": "exigeant : qualité proche du meilleur modèle préférée, sinon avertissement",
        "interactif": "interactif : réponse rapide mesurée exigée",
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            EditorHeader(title: mode == .edit ? "Modifier « \(draft.name) »" : "Nouveau persona",
                         subtitle: "Un persona est un rôle tenu par une liste ordonnée de routes : la première disponible répond.")
            ScrollView {
                Form {
                    Section("Identité") {
                        TextField("Identifiant (a-z, 0-9, - et _)", text: $draft.id).disabled(mode == .edit)
                        TextField("Nom affiché", text: $draft.name)
                        TextField("Spécialité", text: $draft.specialty, axis: .vertical).lineLimit(1...3)
                    }
                    Section("Routes, dans l'ordre d'essai") { routesEditor }
                    Section("Routage automatique") {
                        Picker("Classe de tâche", selection: $draft.taskClass) {
                            Text("Aucune : première route disponible").tag("")
                            ForEach(schema?.taskClasses ?? ["rapide", "exigeant", "interactif"], id: \.self) { item in
                                Text(Self.classText[item] ?? item).tag(item)
                            }
                        }
                    }
                    Section {
                        TextEditor(text: $draft.instructions).font(.body.monospaced()).frame(minHeight: 110)
                            .accessibilityLabel("Instructions données au modèle")
                    } header: {
                        Text("Instructions données au modèle")
                    } footer: {
                        Text("Envoyées une fois, au début de chaque conversation du Pilotage confiée à ce persona. Le modèle local ne les reçoit pas.")
                    }
                }
                .formStyle(.grouped)
            }
            ProposeApplyBar(propose: { await run(apply: nil) }, apply: { sha in await run(apply: sha) },
                            onApplied: { onDone(draft.id) })
            HStack { Spacer(); Button("Fermer", role: .cancel) { onDone(nil) } }
        }
        .padding(Layout.cardPadding)
        .frame(minWidth: 720, minHeight: 640)
        .task { if schema == nil { schema = await EditorSchema.load() } }
    }

    @ViewBuilder private var routesEditor: some View {
        ForEach($draft.routes) { $route in
            RouteRow(route: $route, schema: schema,
                     isFirst: draft.routes.first?.id == route.id, isLast: draft.routes.last?.id == route.id,
                     canRemove: draft.routes.count > 1,
                     move: { offset in moveRoute(route.id, by: offset) },
                     remove: { draft.routes.removeAll { $0.id == route.id } })
        }
        Button("Ajouter une route") { draft.routes.append(RouteDraft(harness: schema?.backends.first ?? "codex")) }
            .disabled(draft.routes.count >= (schema?.maxRoutes ?? 10))
        Text("Fournisseur et modèle vides = valeurs par défaut du backend. Obligatoires pour "
             + (schema?.routedBackends ?? ["dsh", "autoclaw"]).joined(separator: ", ") + ".")
            .font(.caption).foregroundStyle(.secondary)
    }

    private func moveRoute(_ id: UUID, by offset: Int) {
        guard let index = draft.routes.firstIndex(where: { $0.id == id }) else { return }
        let target = index + offset
        guard draft.routes.indices.contains(target) else { return }
        draft.routes.swapAt(index, target)
    }

    private func run(apply sha: String?) async -> [String: Any] {
        var args = [sha == nil ? "catalog-propose" : "catalog-apply", "--kind", "persona", "--id", draft.id,
                    "--body", jsonArgument(draft.json)]
        if let sha { args += ["--sha256", sha] }
        return await RepriseCLI.run(args)
    }
}

struct RouteRow: View {
    @Binding var route: RouteDraft
    var schema: EditorSchema?
    var isFirst: Bool
    var isLast: Bool
    var canRemove: Bool
    var move: (Int) -> Void
    var remove: () -> Void

    var body: some View {
        HStack(spacing: 8) {
            Picker("Backend", selection: $route.harness) {
                ForEach(options, id: \.self) { Text(schema?.backend($0) ?? $0).tag($0) }
            }
            .labelsHidden().frame(width: 150)
            TextField("Fournisseur", text: $route.provider).frame(minWidth: 140)
            TextField("Modèle", text: $route.model).frame(minWidth: 140)
            Button { move(-1) } label: { Image(systemName: "arrow.up") }.disabled(isFirst).help("Essayer plus tôt")
            Button { move(1) } label: { Image(systemName: "arrow.down") }.disabled(isLast).help("Essayer plus tard")
            Button(role: .destructive, action: remove) { Image(systemName: "trash") }.disabled(!canRemove).help("Retirer la route")
        }
        .buttonStyle(.borderless)
    }

    private var options: [String] {
        let known = schema?.backends ?? []
        return known.contains(route.harness) || route.harness.isEmpty ? known : [route.harness] + known
    }
}

/// Retour au défaut livré (entrée modifiée) ou suppression (entrée ajoutée), avec proposition.
struct CatalogResetSheet: View {
    var kind: String
    var id: String
    var label: String
    var onDone: (Bool) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            EditorHeader(title: "Retirer les modifications de « \(label) »",
                         subtitle: "Une entrée livrée reprend sa version d'origine ; une entrée ajoutée est supprimée.")
            ProposeApplyBar(proposeLabel: "Voir l'effet",
                            propose: { await RepriseCLI.run(["catalog-reset-propose", "--kind", kind, "--id", id]) },
                            apply: { sha in await RepriseCLI.run(["catalog-reset-apply", "--kind", kind, "--id", id, "--sha256", sha]) },
                            onApplied: { onDone(true) })
            HStack { Spacer(); Button("Fermer", role: .cancel) { onDone(false) } }
        }
        .padding(Layout.cardPadding)
        .frame(minWidth: 560, minHeight: 300)
    }
}

// MARK: - Gabarits (phases de projet, étapes du cycle)

struct TemplateItemDraft: Identifiable {
    let id = UUID()
    var key: String
    var name: String
    var roles: [String]
}

struct TemplateEditor: View {
    var kind: String  // project_template | cycle_template
    var isNew: Bool
    var onDone: (Bool) -> Void
    @State private var templateID: String
    @State private var name: String
    @State private var items: [TemplateItemDraft]
    @State private var schema: EditorSchema?

    init(kind: String, id: String, body: [String: Any], isNew: Bool, onDone: @escaping (Bool) -> Void) {
        self.kind = kind; self.isNew = isNew; self.onDone = onDone
        let raw = (body["steps"] as? [[String: Any]]) ?? (body["phases"] as? [[String: Any]]) ?? []
        _templateID = State(initialValue: id)
        _name = State(initialValue: body["name"] as? String ?? id)
        _items = State(initialValue: raw.map {
            TemplateItemDraft(key: $0["id"] as? String ?? "", name: $0["name"] as? String ?? "", roles: $0["roles"] as? [String] ?? [])
        })
    }

    var isCycle: Bool { kind == "cycle_template" }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            EditorHeader(title: isNew ? "Nouveau gabarit" : "Modifier « \(name) »",
                         subtitle: isCycle ? "Les étapes du cycle de travail, dans l'ordre, avec le rôle requis à chacune."
                                           : "Les phases successives d'un projet.")
            Text("Un projet garde sa propre copie : modifier un gabarit ne change pas les projets existants, sauf si vous le leur réappliquez depuis « Modifier les affectations ».")
                .font(.caption).foregroundStyle(.secondary)
            Form {
                Section("Gabarit") {
                    TextField("Identifiant", text: $templateID).disabled(!isNew)
                    TextField("Nom", text: $name)
                }
                Section(isCycle ? "Étapes" : "Phases") {
                    ForEach($items) { $item in
                        HStack(spacing: 8) {
                            TextField("Identifiant", text: $item.key).frame(width: 140)
                            TextField("Nom", text: $item.name)
                            if isCycle { rolesMenu($item) }
                            Button { move(item.id, -1) } label: { Image(systemName: "arrow.up") }.disabled(items.first?.id == item.id)
                            Button { move(item.id, 1) } label: { Image(systemName: "arrow.down") }.disabled(items.last?.id == item.id)
                            Button(role: .destructive) { items.removeAll { $0.id == item.id } } label: { Image(systemName: "trash") }
                                .disabled(items.count <= 1)
                        }
                        .buttonStyle(.borderless)
                    }
                    Button(isCycle ? "Ajouter une étape" : "Ajouter une phase") {
                        items.append(TemplateItemDraft(key: "", name: "", roles: isCycle ? [schema?.roles.first ?? "worker"] : []))
                    }
                }
            }
            .formStyle(.grouped)
            ProposeApplyBar(propose: { await run(nil) }, apply: { sha in await run(sha) }, onApplied: { onDone(true) })
            HStack { Spacer(); Button("Fermer", role: .cancel) { onDone(false) } }
        }
        .padding(Layout.cardPadding)
        .frame(minWidth: 720, minHeight: 600)
        .task { if schema == nil { schema = await EditorSchema.load() } }
    }

    private func rolesMenu(_ item: Binding<TemplateItemDraft>) -> some View {
        Menu(item.wrappedValue.roles.isEmpty ? "Rôles…" : item.wrappedValue.roles.map { schema?.role($0) ?? $0 }.joined(separator: ", ")) {
            ForEach(schema?.roles ?? [], id: \.self) { role in
                Toggle(schema?.role(role) ?? role, isOn: Binding(
                    get: { item.wrappedValue.roles.contains(role) },
                    set: { on in
                        if on { if !item.wrappedValue.roles.contains(role) { item.wrappedValue.roles.append(role) } }
                        else { item.wrappedValue.roles.removeAll { $0 == role } }
                    }))
            }
        }
        .frame(width: 200)
    }

    private func move(_ id: UUID, _ offset: Int) {
        guard let index = items.firstIndex(where: { $0.id == id }), items.indices.contains(index + offset) else { return }
        items.swapAt(index, index + offset)
    }

    private func run(_ sha: String?) async -> [String: Any] {
        let list: [[String: Any]] = items.map { item in
            isCycle ? ["id": item.key, "name": item.name, "roles": item.roles] : ["id": item.key, "name": item.name]
        }
        let body: [String: Any] = ["id": templateID, "name": name, (isCycle ? "steps" : "phases"): list]
        var args = [sha == nil ? "catalog-propose" : "catalog-apply", "--kind", kind, "--id", templateID, "--body", jsonArgument(body)]
        if let sha { args += ["--sha256", sha] }
        return await RepriseCLI.run(args)
    }
}

// MARK: - Affectations d'un projet (phase courante, orchestrateurs, étapes)

struct WorkflowEditor: View {
    var projectID: String
    var onDone: (Bool) -> Void
    @State private var loaded: Loaded<Void> = .idle
    @State private var workflow: [String: Any] = [:]
    @State private var personas: [String: String] = [:]  // id → nom
    @State private var projectTemplates: [String: [String: Any]] = [:]
    @State private var cycleTemplates: [String: [String: Any]] = [:]
    @State private var currentPhase = ""
    @State private var baseOrchestrator = ""
    @State private var baseSteps: [String: String] = [:]
    @State private var overrides: [String: [String: String]] = [:]  // phase → étape → persona ; clé "orchestrator"
    @State private var editingPhase = ""  // "" = affectations de base
    @State private var projectTemplateChoice = ""  // "" = copie actuelle du projet
    @State private var cycleTemplateChoice = ""
    @State private var schema: EditorSchema?

    static let inherit = "__herite__"

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            EditorHeader(title: "Modifier les affectations",
                         subtitle: "La base vaut pour toutes les phases ; une phase peut surcharger l'orchestrateur ou une étape.")
            switch loaded {
            case .idle, .loading: InlineStatus(busy: true, message: "Lecture du projet et du catalogue…")
            case .failed(let message): FailureNote(message: message, retry: load)
            case .ready: editor
            }
            HStack { Spacer(); Button("Fermer", role: .cancel) { onDone(false) } }
        }
        .padding(Layout.cardPadding)
        .frame(minWidth: 760, minHeight: 680)
        .task { if case .idle = loaded { load() } }
    }

    private var phases: [[String: Any]] {
        let template: [String: Any]? = projectTemplateChoice.isEmpty
            ? workflow["project_template"] as? [String: Any] : projectTemplates[projectTemplateChoice]
        return template?["phases"] as? [[String: Any]] ?? []
    }

    private var steps: [[String: Any]] {
        let template: [String: Any]? = cycleTemplateChoice.isEmpty
            ? workflow["cycle_template"] as? [String: Any] : cycleTemplates[cycleTemplateChoice]
        return template?["steps"] as? [[String: Any]] ?? []
    }

    @ViewBuilder private var editor: some View {
        Form {
            Section("Gabarits du projet") {
                Picker("Phases", selection: $projectTemplateChoice) {
                    Text("Copie actuelle du projet").tag("")
                    ForEach(projectTemplates.keys.sorted(), id: \.self) { key in
                        Text("Réappliquer « \(projectTemplates[key]?["name"] as? String ?? key) »").tag(key)
                    }
                }
                Picker("Cycle", selection: $cycleTemplateChoice) {
                    Text("Copie actuelle du projet").tag("")
                    ForEach(cycleTemplates.keys.sorted(), id: \.self) { key in
                        Text("Réappliquer « \(cycleTemplates[key]?["name"] as? String ?? key) »").tag(key)
                    }
                }
                Picker("Phase en cours", selection: $currentPhase) {
                    ForEach(phases.indices, id: \.self) { index in
                        Text(phases[index]["name"] as? String ?? "").tag(phases[index]["id"] as? String ?? "")
                    }
                }
            }
            Section("Affectations") {
                Picker("Modifier", selection: $editingPhase) {
                    Text("Base (toutes les phases)").tag("")
                    ForEach(phases.indices, id: \.self) { index in
                        Text("Phase « \(phases[index]["name"] as? String ?? "") »").tag(phases[index]["id"] as? String ?? "")
                    }
                }
                Picker("Orchestrateur", selection: orchestratorBinding) {
                    if !editingPhase.isEmpty { Text("Hérité de la base").tag(Self.inherit) }
                    Text("Aucun").tag("")
                    ForEach(personas.keys.sorted(), id: \.self) { key in Text(personas[key] ?? key).tag(key) }
                }
                ForEach(steps.indices, id: \.self) { index in
                    let step = steps[index]
                    let sid = step["id"] as? String ?? ""
                    Picker(selection: stepBinding(sid)) {
                        if !editingPhase.isEmpty { Text("Hérité de la base").tag(Self.inherit) }
                        Text("Personne").tag("")
                        Text("Orchestrateur de la phase").tag("@orchestrateur")
                        Text("Vérification automatique (runner)").tag("@runner")
                        ForEach(personas.keys.sorted(), id: \.self) { key in Text(personas[key] ?? key).tag(key) }
                    } label: {
                        VStack(alignment: .leading, spacing: 1) {
                            Text(step["name"] as? String ?? sid)
                            Text("rôle : " + (step["roles"] as? [String] ?? []).map { schema?.role($0) ?? $0 }.joined(separator: ", "))
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
            }
        }
        .formStyle(.grouped)
        ProposeApplyBar(propose: { await run(nil) }, apply: { sha in await run(sha) }, onApplied: { onDone(true) })
    }

    private var orchestratorBinding: Binding<String> {
        Binding(get: {
            if editingPhase.isEmpty { return baseOrchestrator }
            return overrides[editingPhase]?["orchestrator"] ?? Self.inherit
        }, set: { value in
            if editingPhase.isEmpty { baseOrchestrator = value; return }
            var table = overrides[editingPhase] ?? [:]
            table["orchestrator"] = value == Self.inherit ? nil : value
            overrides[editingPhase] = table
        })
    }

    private func stepBinding(_ sid: String) -> Binding<String> {
        Binding(get: {
            if editingPhase.isEmpty { return baseSteps[sid] ?? "" }
            return overrides[editingPhase]?["step:" + sid] ?? Self.inherit
        }, set: { value in
            if editingPhase.isEmpty { baseSteps[sid] = value; return }
            var table = overrides[editingPhase] ?? [:]
            table["step:" + sid] = value == Self.inherit ? nil : value
            overrides[editingPhase] = table
        })
    }

    private func assignee(_ value: String) -> Any {
        if value.isEmpty { return NSNull() }
        return value
    }

    /// Corps complet attendu par project-workflow-propose ; les étapes et phases absentes
    /// du gabarit choisi sont écartées (le moteur les refuserait).
    private func composedBody() -> [String: Any] {
        let stepIDs = Set(steps.compactMap { $0["id"] as? String })
        let phaseIDs = phases.compactMap { $0["id"] as? String }
        var base: [String: Any] = ["orchestrator": assignee(baseOrchestrator)]
        base["steps"] = baseSteps.filter { stepIDs.contains($0.key) }.mapValues { assignee($0) }
        var phaseTables: [String: Any] = [:]
        for (phase, table) in overrides where phaseIDs.contains(phase) {
            var clean: [String: Any] = [:]
            if let orchestrator = table["orchestrator"] { clean["orchestrator"] = assignee(orchestrator) }
            var stepTable: [String: Any] = [:]
            for (key, value) in table where key.hasPrefix("step:") {
                let sid = String(key.dropFirst(5))
                if stepIDs.contains(sid) { stepTable[sid] = assignee(value) }
            }
            clean["steps"] = stepTable
            if clean["orchestrator"] != nil || !stepTable.isEmpty { phaseTables[phase] = clean }
        }
        let projectTemplate: [String: Any]? = projectTemplateChoice.isEmpty
            ? workflow["project_template"] as? [String: Any] : projectTemplates[projectTemplateChoice]
        let cycleTemplate: [String: Any]? = cycleTemplateChoice.isEmpty
            ? workflow["cycle_template"] as? [String: Any] : cycleTemplates[cycleTemplateChoice]
        let current = phaseIDs.contains(currentPhase) ? currentPhase : (phaseIDs.first ?? currentPhase)
        return ["project_template": projectTemplate ?? [:], "cycle_template": cycleTemplate ?? [:],
                "current_phase": current, "base": base, "phases": phaseTables]
    }

    private func run(_ sha: String?) async -> [String: Any] {
        var args = [sha == nil ? "project-workflow-propose" : "project-workflow-apply", "--project-id", projectID,
                    "--body", jsonArgument(composedBody())]
        if let sha { args += ["--sha256", sha] }
        return await RepriseCLI.run(args)
    }

    private func load() {
        loaded = .loading
        Task {
            async let shown = RepriseCLI.run(["project-workflow-show", "--project-id", projectID])
            async let personaList = RepriseCLI.run(["catalog-list", "--kind", "persona"])
            async let projectList = RepriseCLI.run(["catalog-list", "--kind", "project_template"])
            async let cycleList = RepriseCLI.run(["catalog-list", "--kind", "cycle_template"])
            let (show, people, projects, cycles) = await (shown, personaList, projectList, cycleList)
            for result in [show, people, projects, cycles] where result["status"] as? String != "ok" {
                loaded = .failed(editorFailure(result)); return
            }
            workflow = show["workflow"] as? [String: Any] ?? [:]
            personas = ((people["entries"] as? [String: Any]) ?? [:]).reduce(into: [:]) { partial, item in
                let body = (item.value as? [String: Any])?["body"] as? [String: Any]
                partial[item.key] = body?["name"] as? String ?? item.key
            }
            func bodies(_ result: [String: Any]) -> [String: [String: Any]] {
                ((result["entries"] as? [String: Any]) ?? [:]).reduce(into: [:]) { partial, item in
                    if let body = (item.value as? [String: Any])?["body"] as? [String: Any] { partial[item.key] = body }
                }
            }
            projectTemplates = bodies(projects)
            cycleTemplates = bodies(cycles)
            currentPhase = workflow["current_phase"] as? String ?? ""
            let base = workflow["base"] as? [String: Any] ?? [:]
            baseOrchestrator = base["orchestrator"] as? String ?? ""
            baseSteps = (base["steps"] as? [String: Any] ?? [:]).mapValues { $0 as? String ?? "" }
            var tables: [String: [String: String]] = [:]
            for (phase, raw) in workflow["phases"] as? [String: Any] ?? [:] {
                let table = raw as? [String: Any] ?? [:]
                var flat: [String: String] = [:]
                if table.keys.contains("orchestrator") { flat["orchestrator"] = table["orchestrator"] as? String ?? "" }
                for (sid, value) in table["steps"] as? [String: Any] ?? [:] { flat["step:" + sid] = value as? String ?? "" }
                tables[phase] = flat
            }
            overrides = tables
            schema = await EditorSchema.load()
            loaded = .ready(())
        }
    }
}

// MARK: - Dépôts : ajout, renommage, workspaces, vérification

func chooseFolder(_ message: String) -> String? {
    let panel = NSOpenPanel()
    panel.canChooseDirectories = true
    panel.canChooseFiles = false
    panel.allowsMultipleSelection = false
    panel.message = message
    return panel.runModal() == .OK ? panel.url?.path : nil
}

struct FolderField: View {
    var label: String
    @Binding var path: String
    var body: some View {
        HStack {
            TextField(label, text: $path)
            Button("Choisir…") { if let chosen = chooseFolder(label) { path = chosen } }
        }
    }
}

struct AddRepositorySheet: View {
    var onDone: (String?) -> Void
    @State private var name = ""
    @State private var root = ""
    @State private var source = ""
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            EditorHeader(title: "Ajouter un dépôt",
                         subtitle: "Reprise suit un dépôt Git déjà présent sur ce Mac. Rien n'est cloné ni modifié dans le dépôt.")
            Form {
                TextField("Nom du projet", text: $name)
                FolderField(label: "Dossier de travail du projet", path: $root)
                FolderField(label: "Dépôt Git source (racine du clone)", path: $source)
                Text("Le dossier de travail peut être le dépôt lui-même.").font(.caption).foregroundStyle(.secondary)
            }
            .formStyle(.grouped)
            if let error { Label(error, systemImage: StatusTone.problem.symbol).foregroundStyle(StatusTone.problem.color).textSelection(.enabled) }
            HStack {
                if busy { ProgressView().controlSize(.small) }
                Spacer()
                Button("Annuler", role: .cancel) { onDone(nil) }
                Button("Ajouter") { add() }.keyboardShortcut(.defaultAction)
                    .disabled(busy || name.isEmpty || root.isEmpty || source.isEmpty)
            }
        }
        .padding(Layout.cardPadding)
        .frame(minWidth: 620, minHeight: 360)
        .onChange(of: source) { _, value in if root.isEmpty { root = value } }
    }

    private func add() {
        busy = true; error = nil
        Task {
            let result = await RepriseCLI.run(["project-create", "--name", name, "--root", root, "--source", source])
            busy = false
            if result["status"] as? String == "ok" { onDone((result["project"] as? [String: Any])?["id"] as? String) }
            else { error = editorFailure(result) }
        }
    }
}

/// Fiche modifiable d'un projet : nom, workspaces par harness, commande de vérification.
struct ProjectSettingsView: View {
    var project: [String: Any]
    var onChanged: () -> Void
    @State private var name = ""
    @State private var harness = "codex"
    @State private var workspace = ""
    @State private var verify = ""
    @State private var message: (String, StatusTone)?
    @State private var busy = false

    var id: String { project["id"] as? String ?? "" }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Surface {
                Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 8) {
                    row("Identifiant", project["id"] as? String)
                    row("Dossier de travail", project["root_path"] as? String)
                    row("Dépôt source", project["source_repository"] as? String)
                }
            }
            Form {
                Section("Nom") {
                    HStack {
                        TextField("Nom du projet", text: $name)
                        Button("Renommer") { act(["project-rename", "--project-id", id, "--name", name], done: "Projet renommé.") }
                            .disabled(busy || name.isEmpty || name == project["name"] as? String)
                    }
                }
                Section("Workspaces des harness") {
                    let workspaces = project["workspaces"] as? [String: Any] ?? [:]
                    if workspaces.isEmpty { Text("Aucun workspace associé.").foregroundStyle(.secondary) }
                    ForEach(workspaces.keys.sorted(), id: \.self) { key in
                        LabeledContent(key) { Text(workspaces[key] as? String ?? "").textSelection(.enabled) }
                    }
                    Picker("Harness", selection: $harness) {
                        ForEach(["codex", "harness", "claude"], id: \.self) { Text($0).tag($0) }
                    }
                    FolderField(label: "Racine du worktree ou du clone", path: $workspace)
                    Button("Associer") {
                        act(["project-associate", "--project-id", id, "--harness", harness, "--workspace", workspace], done: "Workspace associé.")
                    }
                    .disabled(busy || workspace.isEmpty)
                }
                Section("Commande de vérification (CI locale)") {
                    Text("JSON {full, cwd, base, targeted, timeouts} : argv en liste, jamais une chaîne shell ; chemins relatifs au dépôt.")
                        .font(.caption).foregroundStyle(.secondary)
                    TextEditor(text: $verify).font(.caption.monospaced()).frame(minHeight: 120)
                    HStack {
                        Button("Enregistrer") { saveVerify() }.disabled(busy || verify.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        Button("Retirer", role: .destructive) {
                            act(["project-verify-set", "--project-id", id, "--clear"], done: "Commande de vérification retirée.")
                        }
                        .disabled(busy || project["verify"] == nil || project["verify"] is NSNull)
                    }
                }
            }
            .formStyle(.grouped)
            if let message { Label(message.0, systemImage: message.1.symbol).foregroundStyle(message.1.color).textSelection(.enabled) }
        }
        .onAppear(perform: reset)
    }

    private func reset() {
        name = project["name"] as? String ?? ""
        let current = project["verify"]
        verify = current == nil || current is NSNull ? "" : jsonText(current)
    }

    private func row(_ label: String, _ value: String?) -> some View {
        GridRow {
            Text(label).foregroundStyle(.secondary)
            Text(value ?? "non renseigné").textSelection(.enabled)
        }
    }

    private func saveVerify() {
        guard let data = verify.data(using: .utf8), let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            message = ("JSON illisible : un objet {…} est attendu.", .problem); return
        }
        act(["project-verify-set", "--project-id", id, "--config", jsonArgument(object)], done: "Commande de vérification enregistrée.")
    }

    private func act(_ args: [String], done: String) {
        busy = true; message = nil
        Task {
            let result = await RepriseCLI.run(args)
            busy = false
            if result["status"] as? String == "ok" { message = (done, .ok); onChanged() }
            else { message = (editorFailure(result), .problem) }
        }
    }
}

// MARK: - Classements des modèles : état des sources et correspondances (#436)

struct RankingsPanel: View {
    var routes: [[String: Any]]  // routes du persona affiché : cibles proposées
    var onChanged: () -> Void
    @State private var status: Loaded<[String: Any]> = .idle
    @State private var mapRows: [[String: Any]] = []
    @State private var query = ""
    @State private var found: [[String: Any]] = []
    @State private var target = ""
    @State private var busy = false
    @State private var message: (String, StatusTone)?

    static let sourceName = ["artificial-analysis": "Artificial Analysis", "openrouter": "OpenRouter"]

    var body: some View {
        Surface {
            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    Text("Classements des modèles").font(.headline)
                    Spacer()
                    if busy { ProgressView().controlSize(.small) }
                    Button("Relever maintenant") { refresh() }.disabled(busy)
                }
                Text("Prix, qualité et délais publiés par des classements externes. Ils ne servent qu'à choisir entre des routes déjà autorisées.")
                    .font(.caption).foregroundStyle(.secondary)
                switch status {
                case .idle, .loading: InlineStatus(busy: true, message: "Lecture de l'état des classements…")
                case .failed(let text): FailureNote(message: text, retry: load)
                case .ready(let result): sources(result)
                }
                if let message { Label(message.0, systemImage: message.1.symbol).foregroundStyle(message.1.color).textSelection(.enabled) }
                DisclosureGroup("Correspondances modèle de route → modèle classé (\(mapRows.count))") { mapEditor }
            }
        }
        .task { if case .idle = status { load() } }
    }

    @ViewBuilder private func sources(_ result: [String: Any]) -> some View {
        let all = result["sources"] as? [String: Any] ?? [:]
        ForEach(all.keys.sorted(), id: \.self) { key in
            let source = all[key] as? [String: Any] ?? [:]
            let count = source["records"] as? Int ?? 0
            let error = source["last_error"] as? String
            HStack(alignment: .firstTextBaseline) {
                Text(Self.sourceName[key] ?? key).frame(width: 150, alignment: .leading)
                if let error {
                    StatusBadge(label: Self.errorText(error), tone: .problem, context: key)
                } else if count == 0 {
                    StatusBadge(label: "jamais relevé", tone: .attention, context: key)
                } else {
                    StatusBadge(label: "\(count) valeurs", tone: (source["stale"] as? Bool ?? false) ? .attention : .ok, context: key)
                }
                if let fetched = source["fetched_at"] as? Double {
                    Text("relevé " + Date(timeIntervalSince1970: fetched).formatted(.relative(presentation: .named))).font(.caption).foregroundStyle(.secondary)
                }
                if let next = source["next_attempt_at"] as? Double {
                    Text("· prochain essai " + Date(timeIntervalSince1970: next).formatted(date: .omitted, time: .shortened)).font(.caption).foregroundStyle(.secondary)
                }
            }
        }
    }

    static func errorText(_ code: String) -> String {
        switch code {
        case "ValueError": return "échec : clé absente ou réponse inattendue"
        case "HTTPError": return "échec : refus du service"
        case "URLError", "OSError", "TimeoutError": return "échec : réseau indisponible"
        default: return "échec : " + code
        }
    }

    private var targets: [String] {
        var seen: [String] = []
        for row in routes {
            let channel = row["channel"] as? String ?? ""
            let model = (row["route"] as? [String: Any])?["model"] as? String
            for item in [channel] + (model.map { [channel + "/" + $0] } ?? []) where !item.isEmpty && !seen.contains(item) { seen.append(item) }
        }
        return seen
    }

    @ViewBuilder private var mapEditor: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(mapRows.indices, id: \.self) { index in
                let row = mapRows[index]
                HStack {
                    Text(row["target"] as? String ?? "").frame(width: 200, alignment: .leading)
                    Text(row["external_model"] as? String ?? "").font(.callout.monospaced())
                    if row["measured"] as? Bool != true { StatusBadge(label: "absent des relevés", tone: .attention, showsSymbol: false) }
                    Spacer()
                    Button("Retirer") {
                        act(["rankings-map-unset", "--target", row["target"] as? String ?? "", "--model", row["external_model"] as? String ?? ""])
                    }
                    .buttonStyle(.borderless).disabled(busy)
                }
            }
            Divider()
            HStack {
                Picker("Rattacher à", selection: $target) {
                    ForEach(targets, id: \.self) { Text($0).tag($0) }
                }
                .frame(maxWidth: 280)
                TextField("Chercher un modèle relevé (ex. glm-5, gpt-6.2)", text: $query).onSubmit(search)
                Button("Chercher", action: search).disabled(query.isEmpty || busy)
            }
            ForEach(found.indices, id: \.self) { index in
                let model = found[index]
                let ids = model["ids"] as? [String] ?? []
                HStack {
                    Text(model["key"] as? String ?? "").font(.callout.monospaced())
                    Text(Self.summary(model["metrics"] as? [String: Any] ?? [:])).font(.caption).foregroundStyle(.secondary)
                    Spacer()
                    Button("Rattacher") { if let first = ids.first { act(["rankings-map-set", "--target", target, "--model", first]) } }
                        .buttonStyle(.borderless).disabled(busy || target.isEmpty || ids.isEmpty)
                }
            }
            Text("Seuls les modèles réellement relevés peuvent être rattachés : aucun identifiant n'est inventé.").font(.caption).foregroundStyle(.secondary)
        }
        .onAppear { if target.isEmpty { target = targets.first ?? "" } }
    }

    static func summary(_ metrics: [String: Any]) -> String {
        var parts: [String] = []
        if let price = (metrics["price_per_mtok"] as? [String: Any])?.values.compactMap({ $0 as? Double }).min() {
            parts.append(String(format: "%.2f $ / M jetons", price))
        }
        if let quality = (metrics["quality_index"] as? [String: Any])?.values.compactMap({ $0 as? Double }).min() {
            parts.append(String(format: "qualité %.0f", quality))
        }
        if let ttft = (metrics["ttft_ms"] as? [String: Any])?.values.compactMap({ $0 as? Double }).min() {
            parts.append(String(format: "1re réponse %.1f s", ttft / 1000))
        }
        return parts.joined(separator: " · ")
    }

    private func load() {
        status = .loading
        Task {
            async let state = RepriseCLI.run(["rankings-status"])
            async let map = RepriseCLI.run(["rankings-map"])
            let (result, rows) = await (state, map)
            status = result["status"] as? String == "ok" ? .ready(result) : .failed(editorFailure(result))
            mapRows = rows["map"] as? [[String: Any]] ?? []
        }
    }

    private func refresh() {
        busy = true; message = nil
        Task {
            let result = await RepriseCLI.run(["rankings-refresh"], timeout: 120)
            busy = false
            if result["status"] as? String == "ok" {
                status = .ready(result)
                let report = result["report"] as? [String: Any] ?? [:]
                let accepted = report.values.compactMap { ($0 as? [String: Any])?["accepted"] as? Int }.reduce(0, +)
                message = ("Relevé terminé : \(accepted) valeurs reçues.", accepted > 0 ? .ok : .attention)
                onChanged()
            } else { message = (editorFailure(result), .problem) }
        }
    }

    private func search() {
        busy = true
        Task {
            let result = await RepriseCLI.run(["rankings-models", "--query", query, "--limit", "20"])
            busy = false
            found = result["models"] as? [[String: Any]] ?? []
            if found.isEmpty { message = ("Aucun modèle relevé ne correspond à « \(query) ».", .attention) }
        }
    }

    private func act(_ args: [String]) {
        busy = true; message = nil
        Task {
            let result = await RepriseCLI.run(args)
            busy = false
            if result["status"] as? String == "ok" { load(); onChanged() } else { message = (editorFailure(result), .problem) }
        }
    }
}
