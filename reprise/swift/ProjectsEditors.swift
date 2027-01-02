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

/// Affiche une proposition du moteur : action, avertissements (jamais bloquants), résumé et avant/après.
struct ProposalSummary: View {
    var proposal: [String: Any]

    private var semanticBullets: [String] {
        guard let after = proposal["after"] as? [String: Any] else { return [] }
        let before = proposal["before"] as? [String: Any]
        var bullets: [String] = []
        if let before {
            let oldName = before["name"] as? String ?? ""
            let newName = after["name"] as? String ?? ""
            if oldName != newName, !newName.isEmpty {
                bullets.append("Nom : « \(oldName) » → « \(newName) »")
            }
        } else if let name = after["name"] as? String, !name.isEmpty {
            bullets.append("Création de « \(name) »")
        }
        for (listKey, singular) in [("steps", "Étape"), ("phases", "Phase")] {
            guard let afterList = after[listKey] as? [[String: Any]] else { continue }
            let beforeList = before?[listKey] as? [[String: Any]] ?? []
            let beforeMap = Dictionary(uniqueKeysWithValues: beforeList.compactMap { item -> (String, [String: Any])? in
                guard let id = item["id"] as? String else { return nil }
                return (id, item)
            })
            let afterIDs = Set(afterList.compactMap { $0["id"] as? String })
            if before == nil {
                bullets.append("\(afterList.count) \(singular.lowercased())(s)")
                continue
            }
            for item in afterList {
                guard let id = item["id"] as? String else { continue }
                let label = item["name"] as? String ?? id
                guard let old = beforeMap[id] else {
                    bullets.append("\(singular) ajoutée : « \(label) » (\(id))")
                    continue
                }
                let tracked = ["name", "roles", "execution_mode", "fresh_context", "ship_policy", "max_cycles"]
                let changed = tracked.filter { jsonText(old[$0]) != jsonText(item[$0]) }
                if !changed.isEmpty {
                    bullets.append("\(singular) modifiée : « \(label) » (\(changed.joined(separator: ", ")))")
                }
            }
            for item in beforeList {
                if let id = item["id"] as? String, !afterIDs.contains(id) {
                    bullets.append("\(singular) retirée : « \(item["name"] as? String ?? id) » (\(id))")
                }
            }
        }
        return bullets
    }

    var body: some View {
        let warnings = proposal["warnings"] as? [[String: Any]] ?? []
        let unchecked = proposal["unchecked"] as? [String] ?? []
        let bullets = semanticBullets
        VStack(alignment: .leading, spacing: 8) {
            if let action = proposal["action"] as? String {
                Text(action == "suppression" ? "L'entrée sera supprimée." : "L'entrée reviendra à sa version livrée.")
                    .font(.callout.weight(.medium))
            }
            if !bullets.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(Array(bullets.enumerated()), id: \.offset) { _, line in
                        Text("• " + line).font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            if warnings.isEmpty {
                Label("Aucun avertissement.", systemImage: "checkmark.circle").foregroundStyle(.secondary)
            } else {
                ForEach(Array(warnings.enumerated()), id: \.offset) { _, warning in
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
                    diffColumn("Avant", value: proposal["before"])
                    diffColumn("Après", value: proposal["after"])
                }
                .frame(maxHeight: 220)
            }
        }
    }

    private func diffColumn(_ title: String, value: Any?) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.caption.weight(.semibold))
            ScrollView {
                Text(jsonText(value))
                    .font(.caption.monospaced())
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(8)
            .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 8))
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// Barre « Vérifier la modification » → proposition → « Confirmer ».
/// propose renvoie le JSON du moteur ; apply reçoit le sha256 de la proposition affichée.
struct ProposeApplyBar: View {
    var proposeLabel = "Vérifier la modification"
    var confirmLabel = "Confirmer"
    var applyRole: ButtonRole? = nil
    var canPropose = true
    var invalidationKey = ""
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
                    Button(confirmLabel, role: applyRole) { confirm() }
                        .keyboardShortcut(.defaultAction)
                        .disabled(busy)
                } else {
                    Button(proposeLabel) { check() }
                        .keyboardShortcut(.defaultAction)
                        .disabled(busy || !canPropose)
                }
            }
        }
        .onChange(of: invalidationKey) { _, _ in
            if proposal != nil || error != nil {
                proposal = nil
                error = nil
            }
        }
    }

    private func check() {
        guard !busy, canPropose else { return }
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
        guard !busy else { return }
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
                    "--body-file", "-"]
        if let sha { args += ["--sha256", sha] }
        return await RepriseCLI.run(args, input: draft.json)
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
    var isDefault = true
    var users: [String] = []
    var onDone: (Bool) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            EditorHeader(
                title: isDefault ? "Rétablir « \(label) » à sa version d’origine" : "Supprimer « \(label) »",
                subtitle: isDefault
                    ? "Vos modifications locales seront retirées et le modèle fourni par Reprise reprendra sa place."
                    : "Ce gabarit ajouté sera retiré du catalogue. Les projets existants conservent leur copie indépendante."
            )
            if !users.isEmpty {
                Label("Projets utilisant actuellement « \(label) » : " + users.joined(separator: ", "),
                      systemImage: StatusTone.attention.symbol)
                    .font(.caption)
                    .foregroundStyle(StatusTone.attention.color)
            }
            ProposeApplyBar(
                proposeLabel: "Voir l'effet",
                confirmLabel: isDefault ? "Rétablir le modèle d’origine" : "Supprimer",
                applyRole: isDefault ? nil : .destructive,
                propose: { await RepriseCLI.run(["catalog-reset-propose", "--kind", kind, "--id", id]) },
                apply: { sha in await RepriseCLI.run(["catalog-reset-apply", "--kind", kind, "--id", id, "--sha256", sha]) },
                onApplied: { onDone(true) }
            )
            HStack {
                Spacer()
                Button("Fermer", role: .cancel) { onDone(false) }
                    .keyboardShortcut(.cancelAction)
            }
        }
        .padding(Layout.cardPadding)
        .frame(minWidth: 560, minHeight: 320)
    }
}

// MARK: - Gabarits (phases de projet, étapes du cycle)

struct TemplateItemDraft: Identifiable {
    static let managedKeys: Set<String> = ["id", "name", "roles", "execution_mode", "fresh_context", "ship_policy", "max_cycles"]

    let id = UUID()
    var key: String
    var name: String
    var roles: [String]
    var executionMode: String?
    var freshContext: Bool
    var shipPolicy: String?
    var maxCycles: Int?
    var extraFields: [String: Any]

    init(key: String, name: String, roles: [String], executionMode: String? = nil,
         freshContext: Bool = false, shipPolicy: String? = nil, maxCycles: Int? = nil,
         extraFields: [String: Any] = [:]) {
        self.key = key
        self.name = name
        self.roles = roles
        self.executionMode = executionMode
        self.freshContext = freshContext
        self.shipPolicy = shipPolicy
        self.maxCycles = maxCycles
        self.extraFields = extraFields
    }

    init(raw: [String: Any]) {
        let extra = raw.filter { !Self.managedKeys.contains($0.key) }
        let mode = raw["execution_mode"] as? String
        let fresh = (raw["fresh_context"] as? Bool == true) || mode == "review_panel"
        self.init(
            key: raw["id"] as? String ?? "",
            name: raw["name"] as? String ?? "",
            roles: raw["roles"] as? [String] ?? [],
            executionMode: mode,
            freshContext: fresh,
            shipPolicy: raw["ship_policy"] as? String,
            maxCycles: raw["max_cycles"] as? Int,
            extraFields: extra
        )
    }

    func toJSON(isCycle: Bool) -> [String: Any] {
        var obj = extraFields
        obj["id"] = key.trimmingCharacters(in: .whitespaces)
        obj["name"] = name.trimmingCharacters(in: .whitespaces)
        if isCycle {
            obj["roles"] = roles
            if let executionMode, !executionMode.isEmpty {
                obj["execution_mode"] = executionMode
            }
            if freshContext || executionMode == "review_panel" {
                obj["fresh_context"] = true
            }
            if let shipPolicy, !shipPolicy.isEmpty {
                obj["ship_policy"] = shipPolicy
            }
            if let maxCycles {
                obj["max_cycles"] = maxCycles
            }
        }
        return obj
    }
}

struct TemplateEditor: View {
    var kind: String  // project_template | cycle_template
    var isNew: Bool
    var existingKeys: Set<String>
    var onDone: (Bool) -> Void
    @State private var templateID: String
    @State private var name: String
    @State private var items: [TemplateItemDraft]
    @State private var schema: EditorSchema?
    @State private var confirmOverwrite = false
    @State private var confirmDiscard = false
    private let initialSignature: String

    private static let idRegex = try! NSRegularExpression(pattern: #"^[a-z0-9][a-z0-9_-]{0,63}$"#)

    private static func isValidID(_ raw: String) -> Bool {
        let range = NSRange(raw.startIndex..<raw.endIndex, in: raw)
        return idRegex.firstMatch(in: raw, range: range) != nil
    }

    init(kind: String, id: String, body: [String: Any], isNew: Bool,
         existingKeys: Set<String> = [], onDone: @escaping (Bool) -> Void) {
        self.kind = kind
        self.isNew = isNew
        self.existingKeys = existingKeys
        self.onDone = onDone
        let raw = (body["steps"] as? [[String: Any]]) ?? (body["phases"] as? [[String: Any]]) ?? []
        let draftItems = raw.map(TemplateItemDraft.init(raw:))
        let initialName = body["name"] as? String ?? id
        _templateID = State(initialValue: id)
        _name = State(initialValue: initialName)
        _items = State(initialValue: draftItems)
        let isCycle = kind == "cycle_template"
        let initialBody: [String: Any] = [
            "name": initialName.trimmingCharacters(in: .whitespaces),
            (isCycle ? "steps" : "phases"): draftItems.map { $0.toJSON(isCycle: isCycle) },
        ]
        self.initialSignature = jsonArgument(["id": id.trimmingCharacters(in: .whitespaces), "body": initialBody])
    }

    var isCycle: Bool { kind == "cycle_template" }

    private var trimmedID: String { templateID.trimmingCharacters(in: .whitespaces) }
    private var trimmedName: String { name.trimmingCharacters(in: .whitespaces) }
    private var willOverwrite: Bool { isNew && !trimmedID.isEmpty && existingKeys.contains(trimmedID) }

    private func composedBody() -> [String: Any] {
        [
            "name": trimmedName,
            (isCycle ? "steps" : "phases"): items.map { $0.toJSON(isCycle: isCycle) },
        ]
    }

    private var currentSignature: String {
        jsonArgument(["id": trimmedID, "body": composedBody()])
    }

    private var isDirty: Bool { currentSignature != initialSignature }

    private var validationErrors: [String] {
        var errors: [String] = []
        if !Self.isValidID(trimmedID) {
            errors.append("Identifiant du gabarit invalide : utilisez 1 à 64 caractères [a-z0-9_-] commençant par une lettre minuscule ou un chiffre.")
        }
        if trimmedName.isEmpty {
            errors.append("Le nom du gabarit est obligatoire.")
        }
        if willOverwrite && !confirmOverwrite {
            errors.append("Un gabarit « \(trimmedID) » existe déjà : choisissez un autre identifiant ou confirmez le remplacement.")
        }
        var seen: Set<String> = []
        for (index, item) in items.enumerated() {
            let label = isCycle ? "L’étape \(index + 1)" : "La phase \(index + 1)"
            let key = item.key.trimmingCharacters(in: .whitespaces)
            if !Self.isValidID(key) {
                errors.append("\(label) a un identifiant invalide (\(key.isEmpty ? "vide" : key)).")
            } else if seen.contains(key) {
                errors.append("\(label) duplique l’identifiant « \(key) ».")
            } else {
                seen.insert(key)
            }
            if item.name.trimmingCharacters(in: .whitespaces).isEmpty {
                errors.append("\(label) doit avoir un nom.")
            }
            if isCycle && item.roles.isEmpty {
                errors.append("\(label) doit avoir au moins un rôle.")
            }
            if let maxCycles = item.maxCycles, !(1...3).contains(maxCycles) {
                errors.append("\(label) : max cycles doit être compris entre 1 et 3.")
            }
        }
        return errors
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            EditorHeader(title: isNew ? "Nouveau gabarit" : "Modifier « \(name) »",
                         subtitle: isCycle ? "Les étapes du cycle de travail, dans l'ordre, avec le rôle requis et les règles d'exécution."
                                           : "Les phases successives d'un projet.")
            Text("Un projet garde sa propre copie : modifier un gabarit ne change pas les projets existants, sauf si vous le leur réappliquez depuis Projets › Rôles › Modifier les affectations.")
                .font(.caption).foregroundStyle(.secondary)
            ScrollView {
                Form {
                    Section("Gabarit") {
                        VStack(alignment: .leading, spacing: 4) {
                            TextField("Identifiant (a-z, 0-9, - et _)", text: $templateID).disabled(!isNew)
                            Text("Format attendu : lettres minuscules, chiffres, « - » ou « _ », commençant par une lettre ou un chiffre.")
                                .font(.caption2).foregroundStyle(.secondary)
                        }
                        TextField("Nom", text: $name)
                        if willOverwrite {
                            VStack(alignment: .leading, spacing: 6) {
                                Label("Un gabarit « \(trimmedID) » existe déjà et sera remplacé.", systemImage: StatusTone.attention.symbol)
                                    .foregroundStyle(StatusTone.attention.color)
                                    .font(.caption)
                                Toggle("Je confirme vouloir remplacer « \(trimmedID) »", isOn: $confirmOverwrite)
                                    .font(.caption)
                            }
                        }
                    }
                    Section(isCycle ? "Étapes" : "Phases") {
                        ForEach($items) { $item in
                            itemRow($item)
                        }
                        Button(isCycle ? "Ajouter une étape" : "Ajouter une phase") {
                            items.append(TemplateItemDraft(key: "", name: "", roles: isCycle ? [schema?.roles.first ?? "worker"] : []))
                        }
                        Text("Chaque \(isCycle ? "étape" : "phase") porte un identifiant unique [a-z0-9_-]. Les paramètres avancés sont conservés.")
                            .font(.caption2).foregroundStyle(.secondary)
                    }
                }
                .formStyle(.grouped)
            }
            if !validationErrors.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    ForEach(Array(validationErrors.enumerated()), id: \.offset) { _, message in
                        Label(message, systemImage: StatusTone.attention.symbol)
                            .font(.caption)
                            .foregroundStyle(StatusTone.attention.color)
                    }
                }
            }
            ProposeApplyBar(
                canPropose: validationErrors.isEmpty,
                invalidationKey: currentSignature,
                propose: { await run(nil) },
                apply: { sha in await run(sha) },
                onApplied: { onDone(true) }
            )
            HStack {
                Spacer()
                Button("Fermer", role: .cancel) {
                    if isDirty { confirmDiscard = true } else { onDone(false) }
                }
                .keyboardShortcut(.cancelAction)
            }
        }
        .padding(Layout.cardPadding)
        .frame(minWidth: 760, idealWidth: 820, minHeight: 680)
        .task { if schema == nil { schema = await EditorSchema.load() } }
        .onChange(of: templateID) { _, _ in confirmOverwrite = false }
        .confirmationDialog("Abandonner les modifications non enregistrées ?",
                            isPresented: $confirmDiscard,
                            titleVisibility: .visible) {
            Button("Abandonner", role: .destructive) { onDone(false) }
            Button("Continuer l'édition", role: .cancel) {}
        }
    }

    @ViewBuilder private func itemRow(_ item: Binding<TemplateItemDraft>) -> some View {
        let label = item.wrappedValue.name.trimmingCharacters(in: .whitespaces).isEmpty
            ? (item.wrappedValue.key.isEmpty ? (isCycle ? "l’étape" : "la phase") : item.wrappedValue.key)
            : "« \(item.wrappedValue.name) »"
        let id = item.wrappedValue.id
        VStack(alignment: .leading, spacing: 6) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) {
                    TextField("Identifiant", text: item.key).frame(width: 140)
                    TextField("Nom", text: item.name)
                    if isCycle { rolesMenu(item) }
                    itemActions(id: id, label: label)
                }
                VStack(alignment: .leading, spacing: 6) {
                    HStack(spacing: 8) {
                        TextField("Identifiant", text: item.key).frame(maxWidth: 160)
                        TextField("Nom", text: item.name)
                        itemActions(id: id, label: label)
                    }
                    if isCycle { rolesMenu(item) }
                }
            }
            if isCycle {
                WrappingHStack(spacing: 10, lineSpacing: 6) {
                    Picker("Mode", selection: Binding(
                        get: { item.wrappedValue.executionMode ?? "" },
                        set: { value in
                            item.wrappedValue.executionMode = value.isEmpty ? nil : value
                            if value == "review_panel" { item.wrappedValue.freshContext = true }
                        }
                    )) {
                        Text("Non défini").tag("")
                        ForEach(StepMetaLabels.executionModes, id: \.self) { mode in
                            Text(StepMetaLabels.executionMode(mode)).tag(mode)
                        }
                    }
                    .frame(width: 210)
                    Toggle("Contexte vierge", isOn: Binding(
                        get: { item.wrappedValue.executionMode == "review_panel" ? true : item.wrappedValue.freshContext },
                        set: { item.wrappedValue.freshContext = $0 }
                    ))
                    .disabled(item.wrappedValue.executionMode == "review_panel")
                    .help(item.wrappedValue.executionMode == "review_panel"
                          ? "Exigé pour un panel de revue (#653)."
                          : "Chaque exécution repart d'un contexte sans historique.")
                    Picker("Sortie", selection: Binding(
                        get: { item.wrappedValue.shipPolicy ?? "" },
                        set: { item.wrappedValue.shipPolicy = $0.isEmpty ? nil : $0 }
                    )) {
                        Text("Par défaut").tag("")
                        ForEach(StepMetaLabels.shipPolicies, id: \.self) { policy in
                            Text(StepMetaLabels.shipPolicy(policy)).tag(policy)
                        }
                    }
                    .frame(width: 220)
                    Picker("Cycles max", selection: Binding(
                        get: { item.wrappedValue.maxCycles ?? 0 },
                        set: { item.wrappedValue.maxCycles = $0 == 0 ? nil : $0 }
                    )) {
                        Text("Par défaut").tag(0)
                        ForEach(1...3, id: \.self) { count in
                            Text("\(count)").tag(count)
                        }
                    }
                    .frame(width: 170)
                }
                .font(.caption)
            }
        }
        .padding(.vertical, 3)
    }

    private func itemActions(id: UUID, label: String) -> some View {
        let noun = isCycle ? "l’étape" : "la phase"
        return HStack(spacing: 4) {
            Button { move(id, -1) } label: { Image(systemName: "arrow.up") }
                .disabled(items.first?.id == id)
                .help("Monter \(noun) \(label)")
                .accessibilityLabel("Monter \(noun) \(label)")
            Button { move(id, 1) } label: { Image(systemName: "arrow.down") }
                .disabled(items.last?.id == id)
                .help("Descendre \(noun) \(label)")
                .accessibilityLabel("Descendre \(noun) \(label)")
            Button(role: .destructive) { items.removeAll { $0.id == id } } label: { Image(systemName: "trash") }
                .disabled(items.count <= 1)
                .help("Supprimer \(noun) \(label)")
                .accessibilityLabel("Supprimer \(noun) \(label)")
        }
        .buttonStyle(.borderless)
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
        var args = [sha == nil ? "catalog-propose" : "catalog-apply", "--kind", kind, "--id", trimmedID,
                    "--body-file", "-"]
        if let sha { args += ["--sha256", sha] }
        return await RepriseCLI.run(args, input: composedBody())
    }
}

// MARK: - Affectations d'un projet (phase courante, orchestrateurs, étapes)

struct WorkflowEditor: View {
    var projectID: String
    var initialSuperTeamDomain: String? = nil
    var onDone: (Bool) -> Void
    @State private var loaded: Loaded<Void> = .idle
    @State private var workflow: [String: Any] = [:]
    @State private var personas: [String: String] = [:]  // id → nom
    @State private var projectTemplates: [String: [String: Any]] = [:]
    @State private var cycleTemplates: [String: [String: Any]] = [:]
    @State private var superTeamDomains: [(String, String)] = []
    @State private var superTeamChoice = ""
    @State private var superTeamCycle: [String: Any]?
    @State private var superTeamProject: [String: Any]?
    @State private var superTeamRoleMapping: [[String: Any]] = []
    @State private var superTeamLoading = false
    @State private var superTeamError: String?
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
            HStack {
                Spacer()
                Button("Fermer", role: .cancel) { onDone(false) }
                    .keyboardShortcut(.cancelAction)
            }
        }
        .padding(Layout.cardPadding)
        .frame(minWidth: 740, idealWidth: 800, minHeight: 540, idealHeight: 680)
        .task { if case .idle = loaded { load() } }
        .onChange(of: projectTemplateChoice) { _, value in
            if !value.isEmpty { superTeamProject = nil }
            syncPhaseSelection()
        }
        .onChange(of: cycleTemplateChoice) { _, value in
            if !value.isEmpty, !superTeamChoice.isEmpty {
                superTeamChoice = ""
                superTeamCycle = nil
                superTeamProject = nil
                superTeamRoleMapping = []
                superTeamError = nil
            }
        }
        .onChange(of: superTeamChoice) { _, value in
            if value.isEmpty {
                superTeamCycle = nil
                superTeamProject = nil
                superTeamRoleMapping = []
                superTeamError = nil
                syncPhaseSelection()
            } else if case .ready = loaded {
                Task { await applySuperTeamSelection(value) }
            }
        }
    }

    private func syncPhaseSelection() {
        let valid = Set(phases.compactMap { $0["id"] as? String })
        if !editingPhase.isEmpty, !valid.contains(editingPhase) { editingPhase = "" }
        if !valid.contains(currentPhase), let first = phases.first?["id"] as? String { currentPhase = first }
    }

    private var phases: [[String: Any]] {
        let template: [String: Any]? = superTeamProject
            ?? (projectTemplateChoice.isEmpty
                ? workflow["project_template"] as? [String: Any]
                : projectTemplates[projectTemplateChoice])
        return template?["phases"] as? [[String: Any]] ?? []
    }

    private var steps: [[String: Any]] {
        let template: [String: Any]? = superTeamCycle
            ?? (cycleTemplateChoice.isEmpty
                ? workflow["cycle_template"] as? [String: Any]
                : cycleTemplates[cycleTemplateChoice])
        return template?["steps"] as? [[String: Any]] ?? []
    }

    /// Personas du catalogue + identifiants encore affectés mais supprimés du catalogue (#880).
    private var personaOptions: [(String, String)] {
        var ids = Set(personas.keys)
        if !baseOrchestrator.isEmpty { ids.insert(baseOrchestrator) }
        for value in baseSteps.values where !value.isEmpty && !value.hasPrefix("@") { ids.insert(value) }
        for table in overrides.values {
            for value in table.values where !value.isEmpty && !value.hasPrefix("@") { ids.insert(value) }
        }
        return ids.sorted().map { id in (id, personas[id] ?? "\(id) (introuvable)") }
    }

    @ViewBuilder private var editor: some View {
        ScrollView {
            Form {
                Section("Gabarits du projet") {
                    if !superTeamDomains.isEmpty {
                        Picker("Patron Super Team", selection: $superTeamChoice) {
                            Text("Aucun (utiliser les gabarits ci-dessous)").tag("")
                            ForEach(superTeamDomains, id: \.0) { domain, label in
                                Text("\(label) (Super Team)").tag(domain)
                            }
                        }
                        if superTeamLoading {
                            InlineStatus(busy: true, message: "Conversion du patron Super Team…")
                        }
                        if let superTeamError {
                            Label(superTeamError, systemImage: StatusTone.problem.symbol)
                                .font(.caption).foregroundStyle(StatusTone.problem.color)
                        }
                        if !superTeamChoice.isEmpty, !superTeamRoleMapping.isEmpty {
                            VStack(alignment: .leading, spacing: 3) {
                                Text("Correspondance des rôles métier → rôles Reprise :").font(.caption.weight(.semibold))
                                ForEach(Array(superTeamRoleMapping.enumerated()), id: \.offset) { _, row in
                                    let dName = row["domain_name"] as? String ?? row["domain_role"] as? String ?? "?"
                                    let wLabel = row["workflow_role_label"] as? String ?? row["workflow_role"] as? String ?? "?"
                                    Text("• \(dName) → \(wLabel)").font(.caption).foregroundStyle(.secondary)
                                }
                                if superTeamProject != nil {
                                    Text("Les phases du projet seront aussi remplacées par celles de « Lancement produit » (3 phases).")
                                        .font(.caption).foregroundStyle(.secondary)
                                }
                                Text("Les modes conseil / couloirs / panel sont conservés et peuvent être lancés en parallèle depuis Projets › Rôles (préflight G1 strict, prévisualisation à blanc disponible).")
                                    .font(.caption2).foregroundStyle(.secondary)
                            }
                        }
                    }
                    Picker("Phases", selection: $projectTemplateChoice) {
                        Text(superTeamProject != nil ? "Phases du patron Super Team" : "Copie actuelle du projet").tag("")
                        ForEach(projectTemplates.keys.sorted(), id: \.self) { key in
                            Text("Réappliquer « \(projectTemplates[key]?["name"] as? String ?? key) »").tag(key)
                        }
                    }
                    Picker("Cycle", selection: $cycleTemplateChoice) {
                        Text(superTeamCycle != nil ? "Cycle du patron Super Team" : "Copie actuelle du projet").tag("")
                        ForEach(cycleTemplates.keys.sorted(), id: \.self) { key in
                            Text("Réappliquer « \(cycleTemplates[key]?["name"] as? String ?? key) »").tag(key)
                        }
                    }
                    Picker("Phase en cours", selection: $currentPhase) {
                        ForEach(Array(phases.enumerated()), id: \.offset) { _, phase in
                            Text(phase["name"] as? String ?? "").tag(phase["id"] as? String ?? "")
                        }
                    }
                }
                Section("Affectations") {
                    Picker("Modifier", selection: $editingPhase) {
                        Text("Base (toutes les phases)").tag("")
                        ForEach(Array(phases.enumerated()), id: \.offset) { _, phase in
                            Text("Phase « \(phase["name"] as? String ?? "") »").tag(phase["id"] as? String ?? "")
                        }
                    }
                    Picker("Orchestrateur", selection: orchestratorBinding) {
                        if !editingPhase.isEmpty { Text("Hérité de la base").tag(Self.inherit) }
                        Text("Aucun").tag("")
                        ForEach(personaOptions, id: \.0) { key, name in Text(name).tag(key) }
                    }
                    ForEach(Array(steps.enumerated()), id: \.offset) { _, step in
                        let sid = step["id"] as? String ?? ""
                        Picker(selection: stepBinding(sid)) {
                            if !editingPhase.isEmpty { Text("Hérité de la base").tag(Self.inherit) }
                            Text("Personne").tag("")
                            Text("Orchestrateur de la phase").tag("@orchestrateur")
                            Text("Vérification automatique (runner)").tag("@runner")
                            ForEach(personaOptions, id: \.0) { key, name in Text(name).tag(key) }
                        } label: {
                            VStack(alignment: .leading, spacing: 1) {
                                Text(step["name"] as? String ?? sid)
                                let stdRoles = (step["roles"] as? [String] ?? []).map { schema?.role($0) ?? $0 }.joined(separator: ", ")
                                let domainRoles = (step["domain_roles"] as? [String] ?? [])
                                Text("rôle : " + stdRoles + (domainRoles.isEmpty ? "" : " (métier : \(domainRoles.joined(separator: ", ")))"))
                                    .font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
            }
            .formStyle(.grouped)
        }
        ProposeApplyBar(canPropose: !superTeamLoading,
                        invalidationKey: jsonArgument(composedBody()),
                        propose: { await run(nil) },
                        apply: { sha in await run(sha) },
                        onApplied: { onDone(true) })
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
        let projectTemplate: [String: Any]? = superTeamProject
            ?? (projectTemplateChoice.isEmpty
                ? workflow["project_template"] as? [String: Any]
                : projectTemplates[projectTemplateChoice])
        let cycleTemplate: [String: Any]? = superTeamCycle
            ?? (cycleTemplateChoice.isEmpty
                ? workflow["cycle_template"] as? [String: Any]
                : cycleTemplates[cycleTemplateChoice])
        let current = phaseIDs.contains(currentPhase) ? currentPhase : (phaseIDs.first ?? currentPhase)
        return ["project_template": projectTemplate ?? [:], "cycle_template": cycleTemplate ?? [:],
                "current_phase": current, "base": base, "phases": phaseTables]
    }

    private func run(_ sha: String?) async -> [String: Any] {
        var args = [sha == nil ? "project-workflow-propose" : "project-workflow-apply", "--project-id", projectID,
                    "--body-file", "-"]
        if let sha { args += ["--sha256", sha] }
        return await RepriseCLI.run(args, input: composedBody())
    }

    private func applySuperTeamSelection(_ domain: String) async {
        superTeamLoading = true
        superTeamError = nil
        let result = await RepriseCLI.run(["super-team", "export-workflow", "--domain", domain])
        guard superTeamChoice == domain else { return }
        superTeamLoading = false
        guard result["status"] as? String == "ok", let cycle = result["cycle_template"] as? [String: Any] else {
            superTeamError = editorFailure(result)
            superTeamCycle = nil
            superTeamProject = nil
            superTeamRoleMapping = []
            return
        }
        cycleTemplateChoice = ""
        superTeamCycle = cycle
        if let project = result["project_template"] as? [String: Any] {
            projectTemplateChoice = ""
            superTeamProject = project
        } else {
            superTeamProject = nil
        }
        superTeamRoleMapping = result["role_mapping"] as? [[String: Any]] ?? []
        syncPhaseSelection()
    }

    private func load() {
        loaded = .loading
        Task {
            async let shown = RepriseCLI.run(["project-workflow-show", "--project-id", projectID])
            async let personaList = RepriseCLI.run(["catalog-list", "--kind", "persona"])
            async let projectList = RepriseCLI.run(["catalog-list", "--kind", "project_template"])
            async let cycleList = RepriseCLI.run(["catalog-list", "--kind", "cycle_template"])
            async let stList = RepriseCLI.run(["super-team", "templates"])
            let (show, people, projects, cycles, st) = await (shown, personaList, projectList, cycleList, stList)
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
            if let domains = st["domains"] as? [String: [String: Any]] {
                superTeamDomains = domains.keys.sorted().map { key in
                    (key, domains[key]?["name"] as? String ?? key)
                }
            }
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
            if let domain = initialSuperTeamDomain, !domain.isEmpty {
                superTeamChoice = domain
                await applySuperTeamSelection(domain)
            }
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
    var onDone: (String?, String?) -> Void
    @State private var projectKind = "git"  // git | folder
    @State private var name = ""
    @State private var root = ""
    @State private var source = ""
    @State private var encrypted = false
    @State private var superTeamDomain = ""
    @State private var busy = false
    @State private var error: String?

    init(onDone: @escaping (String?) -> Void) {
        self.onDone = { id, _ in onDone(id) }
    }

    init(onCreated: @escaping (String?, String?) -> Void) {
        self.onDone = onCreated
    }

    var canAdd: Bool {
        guard !busy, !name.trimmingCharacters(in: .whitespaces).isEmpty, !root.isEmpty else { return false }
        return projectKind == "folder" || !source.isEmpty
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            EditorHeader(
                title: "Nouveau projet",
                subtitle: projectKind == "git"
                    ? "Reprise suit un dépôt Git déjà présent sur ce Mac. Rien n'est cloné ni modifié dans le dépôt."
                    : "Reprise suit un dossier local hors Git (graphisme, administratif, comptabilité, rédaction) via son empreinte SHA-256."
            )
            Form {
                Picker("Type de projet", selection: $projectKind) {
                    Text("Dépôt Git").tag("git")
                    Text("Dossier local (hors Git)").tag("folder")
                }
                .pickerStyle(.segmented)
                TextField("Nom du projet", text: $name)
                if projectKind == "git" {
                    FolderField(label: "Dossier de travail du projet", path: $root)
                    FolderField(label: "Dépôt Git source (racine du clone)", path: $source)
                    Text("Le dossier de travail peut être le dépôt lui-même.").font(.caption).foregroundStyle(.secondary)
                } else {
                    FolderField(label: "Dossier local du projet", path: $root)
                    Toggle("Espace sensible / chiffré (administratif, comptabilité)", isOn: $encrypted)
                    Picker("Patron Super Team initial", selection: $superTeamDomain) {
                        Text("Aucun (par défaut)").tag("")
                        Text("Création graphique").tag("creation_graphique")
                        Text("Administratif et comptabilité").tag("admin_compta")
                        Text("Lancement produit (hybride)").tag("hybride")
                        Text("Logiciel").tag("logiciel")
                    }
                    Text("Si un patron est choisi, la feuille d'affectations s'ouvrira après création pour validation explicite (sha256).")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            .formStyle(.grouped)
            if let error { Label(error, systemImage: StatusTone.problem.symbol).foregroundStyle(StatusTone.problem.color).textSelection(.enabled) }
            HStack {
                if busy { ProgressView().controlSize(.small) }
                Spacer()
                Button("Annuler", role: .cancel) { onDone(nil, nil) }
                    .keyboardShortcut(.cancelAction)
                Button("Ajouter") { add() }.keyboardShortcut(.defaultAction)
                    .disabled(!canAdd)
            }
        }
        .padding(Layout.cardPadding)
        .frame(minWidth: 640, minHeight: 400)
        .onChange(of: source) { _, value in if root.isEmpty { root = value } }
    }

    private func add() {
        busy = true; error = nil
        var args = ["project-create", "--name", name, "--root", root, "--kind", projectKind]
        if projectKind == "git" {
            args += ["--source", source]
        } else if encrypted {
            args.append("--encrypted")
        }
        let chosenDomain = (projectKind == "folder" && !superTeamDomain.isEmpty) ? superTeamDomain : nil
        let requestArgs = args
        Task {
            let result = await RepriseCLI.run(requestArgs)
            busy = false
            if result["status"] as? String == "ok" {
                onDone((result["project"] as? [String: Any])?["id"] as? String, chosenDomain)
            } else {
                error = editorFailure(result)
            }
        }
    }
}

/// Fiche modifiable d'un projet : nom, workspaces par harness, commande de vérification.
struct ProjectSettingsView: View {
    var project: [String: Any]
    var onChanged: () -> Void
    @State private var name = ""
    @State private var harness = "codex"
    @State private var customHarness = ""
    @State private var workspace = ""
    @State private var verify = ""
    @State private var schema: EditorSchema?
    @State private var message: (String, StatusTone)?
    @State private var busy = false
    @State private var confirmClearVerify = false
    @State private var newSpaceName = ""
    @State private var newSpaceKind = "folder"
    @State private var newSpacePath = ""
    @State private var newSpaceEncrypted = false

    static let customSentinel = "__autre__"
    var id: String { project["id"] as? String ?? "" }
    private var isGit: Bool { (project["workspace_kind"] as? String ?? "git") == "git" }
    private var projectSignature: String { jsonArgument(project) }

    private var harnessOptions: [String] {
        let existing = (project["workspaces"] as? [String: Any] ?? [:]).keys
        var union = Set(["agy", "claude", "codex", "harness"])
        union.formUnion(existing)
        if let backends = schema?.backends { union.formUnion(backends) }
        return union.sorted()
    }

    private var effectiveHarness: String {
        harness == Self.customSentinel ? customHarness.trimmingCharacters(in: .whitespaces) : harness
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Surface {
                Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 8) {
                    row("Identifiant", project["id"] as? String)
                    GridRow {
                        Text("Type").foregroundStyle(.secondary)
                        StatusBadge(label: isGit ? "Dépôt Git" : "Dossier local (hors Git)",
                                    tone: .neutral, context: "Type", showsSymbol: false)
                    }
                    row("Dossier de travail", project["root_path"] as? String)
                    if isGit {
                        row("Dépôt source", project["source_repository"] as? String)
                    }
                }
            }
            Surface {
                VStack(alignment: .leading, spacing: 10) {
                    Text("Nom").font(.headline)
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: 10) {
                            TextField("Nom du projet", text: $name)
                            Button("Renommer") { act(["project-rename", "--project-id", id, "--name", name], done: "Projet renommé.") }
                                .disabled(busy || name.trimmingCharacters(in: .whitespaces).isEmpty || name == project["name"] as? String)
                        }
                        VStack(alignment: .leading, spacing: 8) {
                            TextField("Nom du projet", text: $name)
                            Button("Renommer") { act(["project-rename", "--project-id", id, "--name", name], done: "Projet renommé.") }
                                .disabled(busy || name.trimmingCharacters(in: .whitespaces).isEmpty || name == project["name"] as? String)
                        }
                    }
                }
            }
            Surface {
                VStack(alignment: .leading, spacing: 10) {
                    Text("Espaces du projet (multi-domaines / hybride)").font(.headline)
                    let spaces = project["spaces"] as? [[String: Any]] ?? []
                    if spaces.isEmpty {
                        Text("Aucun espace nommé déclaré.").font(.callout).foregroundStyle(.secondary)
                    } else {
                        ForEach(Array(spaces.enumerated()), id: \.offset) { _, space in
                            let sName = space["name"] as? String ?? ""
                            let sKind = space["kind"] as? String ?? "folder"
                            let sEncrypted = space["encrypted"] as? Bool == true
                            let sPath = space["path_or_uri"] as? String ?? ""
                            HStack(alignment: .firstTextBaseline, spacing: 8) {
                                Text(sName).font(.callout.weight(.medium))
                                StatusBadge(label: StepMetaLabels.spaceKind(sKind, encrypted: sEncrypted),
                                            tone: sEncrypted ? .attention : .neutral,
                                            context: "Espace \(sName)",
                                            showsSymbol: sEncrypted)
                                Text(sPath).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                                    .lineLimit(1).truncationMode(.middle)
                                Spacer(minLength: 4)
                                Button("Retirer", role: .destructive) {
                                    act(["project-space-remove", "--project-id", id, "--name", sName],
                                        done: "Espace « \(sName) » retiré.")
                                }
                                .buttonStyle(.borderless).disabled(busy)
                            }
                        }
                    }
                    Divider()
                    WrappingHStack(spacing: 10, lineSpacing: 8) {
                        TextField("Nom (a-z, 0-9, - et _)", text: $newSpaceName)
                            .frame(minWidth: 160, maxWidth: 200)
                        Picker("Type", selection: $newSpaceKind) {
                            Text("Dossier").tag("folder")
                            Text("Dépôt Git").tag("git")
                            Text("Externe (URI)").tag("external")
                        }
                        .frame(maxWidth: 180)
                        Toggle("Chiffré / sensible", isOn: $newSpaceEncrypted)
                    }
                    if newSpaceKind == "external" {
                        TextField("URI distante sans identifiants (https://…)", text: $newSpacePath)
                    } else {
                        FolderField(label: newSpaceKind == "git" ? "Racine du dépôt Git" : "Dossier local", path: $newSpacePath)
                    }
                    Button("Ajouter l'espace") {
                        var args = ["project-space-add", "--project-id", id,
                                    "--name", newSpaceName.trimmingCharacters(in: .whitespaces),
                                    "--kind", newSpaceKind, "--path", newSpacePath]
                        if newSpaceEncrypted { args.append("--encrypted") }
                        act(args, done: "Espace ajouté.", clearSpace: true)
                    }
                    .disabled(busy || newSpaceName.trimmingCharacters(in: .whitespaces).isEmpty || newSpacePath.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
            if isGit {
                Surface {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("Workspaces des harness").font(.headline)
                        let workspaces = project["workspaces"] as? [String: Any] ?? [:]
                        if workspaces.isEmpty {
                            Text("Aucun workspace associé.").font(.callout).foregroundStyle(.secondary)
                        } else {
                            Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 6) {
                                ForEach(workspaces.keys.sorted(), id: \.self) { key in
                                    GridRow {
                                        Text(schema?.backend(key) ?? key).font(.callout.weight(.medium))
                                        Text(workspaces[key] as? String ?? "").font(.callout).textSelection(.enabled)
                                    }
                                }
                            }
                        }
                        Divider()
                        WrappingHStack(spacing: 10, lineSpacing: 8) {
                            Picker("Harness", selection: $harness) {
                                ForEach(harnessOptions, id: \.self) { key in
                                    Text(schema?.backend(key) ?? key).tag(key)
                                }
                                Divider()
                                Text("Autre…").tag(Self.customSentinel)
                            }
                            .frame(maxWidth: 260)
                            if harness == Self.customSentinel {
                                TextField("Identifiant du harness", text: $customHarness)
                                    .frame(minWidth: 160, maxWidth: 240)
                            }
                        }
                        FolderField(label: "Racine du worktree ou du clone", path: $workspace)
                        Button("Associer") {
                            act(["project-associate", "--project-id", id, "--harness", effectiveHarness, "--workspace", workspace],
                                done: "Workspace associé.", clearWorkspace: true)
                        }
                        .disabled(busy || workspace.isEmpty || effectiveHarness.isEmpty)
                    }
                }
            }
            Surface {
                VStack(alignment: .leading, spacing: 10) {
                    Text("Commande de vérification (CI locale)").font(.headline)
                    if let current = project["verify"] as? [String: Any] {
                        verifySummary(current)
                    } else {
                        Text("Aucune commande de vérification enregistrée.").font(.callout).foregroundStyle(.secondary)
                    }
                    Text("JSON {full, cwd, base, targeted, timeouts, snapshot} : argv en liste, jamais une chaîne shell ; chemins relatifs au dépôt.")
                        .font(.caption).foregroundStyle(.secondary)
                    TextEditor(text: $verify).font(.caption.monospaced()).frame(minHeight: 130)
                        .padding(4)
                        .background(.quaternary.opacity(0.25), in: RoundedRectangle(cornerRadius: 8))
                    WrappingHStack(spacing: 8, lineSpacing: 6) {
                        Button("Enregistrer") { saveVerify() }
                            .disabled(busy || verify.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        Button("Retirer…", role: .destructive) { confirmClearVerify = true }
                            .disabled(busy || project["verify"] == nil || project["verify"] is NSNull)
                    }
                }
            }
            if let message { Label(message.0, systemImage: message.1.symbol).foregroundStyle(message.1.color).textSelection(.enabled) }
        }
        .onAppear(perform: reset)
        .onChange(of: projectSignature) { _, _ in reset() }
        .task { if schema == nil { schema = await EditorSchema.load() } }
        .confirmationDialog("Retirer la commande de vérification ?",
                            isPresented: $confirmClearVerify,
                            titleVisibility: .visible) {
            Button("Retirer", role: .destructive) {
                act(["project-verify-set", "--project-id", id, "--clear"], done: "Commande de vérification retirée.")
            }
            Button("Annuler", role: .cancel) {}
        } message: {
            Text("Les tests ne pourront plus être lancés depuis l'onglet Tests tant qu'une nouvelle configuration ne sera pas enregistrée.")
        }
    }

    @ViewBuilder private func verifySummary(_ cfg: [String: Any]) -> some View {
        let timeouts = cfg["timeouts"] as? [String: Any] ?? [:]
        WrappingHStack(spacing: 8, lineSpacing: 4) {
            if let full = cfg["full"] as? [String], !full.isEmpty {
                StatusBadge(label: "Suite complète : \(full.count) arg(s)", tone: .ok, context: "CI", showsSymbol: true)
            }
            if let targeted = cfg["targeted"] as? [String], !targeted.isEmpty {
                StatusBadge(label: "Ciblé configuré", tone: .ok, context: "CI", showsSymbol: true)
            }
            if let cwd = cfg["cwd"] as? String, !cwd.isEmpty {
                Text("cwd : \(cwd)").font(.caption).foregroundStyle(.secondary)
            }
            if let t = timeouts["targeted"] as? Int {
                Text("max ciblé : \(t) s").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
            }
            if let f = timeouts["full"] as? Int {
                Text("max complet : \(f) s").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
            }
            if cfg["snapshot"] != nil && !(cfg["snapshot"] is NSNull) {
                StatusBadge(label: "snapshot configuré", tone: .neutral, context: "CI", showsSymbol: false)
            }
        }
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
        act(["project-verify-set", "--project-id", id, "--config-file", "-"], done: "Commande de vérification enregistrée.", input: object)
    }

    private func act(_ args: [String], done: String, input: [String: Any]? = nil,
                     clearWorkspace: Bool = false, clearSpace: Bool = false) {
        busy = true; message = nil
        Task {
            let result = await RepriseCLI.run(args, input: input)
            busy = false
            if result["status"] as? String == "ok" {
                message = (done, .ok)
                if clearWorkspace { workspace = ""; customHarness = "" }
                if clearSpace { newSpaceName = ""; newSpacePath = ""; newSpaceEncrypted = false }
                onChanged()
            } else {
                message = (editorFailure(result), .problem)
            }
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

// MARK: - Exécution parallèle Super Team (#886)

struct SuperTeamAssignmentDraft: Identifiable {
    let id = UUID()
    var role: String
    var harness: String
    var lanePaths: String = ""  // utilisé pour execution_mode == "lanes"
}

struct SuperTeamRunSheet: View {
    var projectID: String
    var step: [String: Any]
    var onClose: () -> Void

    @State private var profiles: [String] = []
    @State private var profile = ""
    @State private var availableHarnesses: [String] = ["metaai", "chatgpt", "claude-desktop", "claude-code", "codex", "dsh", "autoclaw"]
    @State private var assignments: [SuperTeamAssignmentDraft] = []
    @State private var prompt = ""
    @State private var criteria = ""
    @State private var busy = false
    @State private var result: [String: Any]?
    @State private var error: String?
    @State private var stopHandle = RepriseProcess.StopHandle()

    private var mode: String { step["execution_mode"] as? String ?? "review_panel" }
    private var stepName: String { step["name"] as? String ?? step["id"] as? String ?? mode }
    private var shipPolicy: String { step["ship_policy"] as? String ?? "no_blocker" }
    private var maxCycles: Int { min(3, max(1, step["max_cycles"] as? Int ?? 3)) }
    private var hasDuplicateRoles: Bool {
        let keys = assignments.map { $0.role.trimmingCharacters(in: .whitespaces) }
        return keys.contains("") || Set(keys).count != keys.count
    }

    private var cliSubcommand: String {
        switch mode {
        case "council": return "execute-council"
        case "lanes": return "execute-lanes"
        default: return "execute-panel"
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            EditorHeader(
                title: "Lancer « \(stepName) » (\(StepMetaLabels.executionMode(mode)))",
                subtitle: "Préflight G1 strict (seules les routes gratuites/incluses sont admises en parallèle, zéro repli payant)."
            )
            ScrollView {
                Form {
                    Section("Paramètres") {
                        Picker("Profil Harness", selection: $profile) {
                            if profiles.isEmpty { Text("Aucun profil trouvé").tag("") }
                            ForEach(profiles, id: \.self) { Text($0).tag($0) }
                        }
                        TextField("Demande opérateur (verbatim)", text: $prompt, axis: .vertical).lineLimit(3...6)
                        TextField("Critères d'acceptation (1 par ligne, optionnel)", text: $criteria, axis: .vertical).lineLimit(1...4)
                    }
                    Section(mode == "lanes" ? "Couloirs disjoints" : "Participants") {
                        ForEach($assignments) { $item in
                            VStack(alignment: .leading, spacing: 4) {
                                HStack(spacing: 8) {
                                    TextField(mode == "lanes" ? "Couloir" : "Rôle", text: $item.role).frame(width: 150)
                                    Picker("Backend", selection: $item.harness) {
                                        ForEach(availableHarnesses, id: \.self) { Text($0).tag($0) }
                                    }
                                    .labelsHidden().frame(width: 160)
                                    Button(role: .destructive) { assignments.removeAll { $0.id == item.id } } label: {
                                        Image(systemName: "trash")
                                    }
                                    .buttonStyle(.borderless)
                                    .disabled(assignments.count <= (mode == "review_panel" ? 3 : 2))
                                    .accessibilityLabel("Retirer \(item.role)")
                                }
                                if mode == "lanes" {
                                    TextField("Chemins autorisés (ex. identite/**, séparés par virgules)", text: $item.lanePaths)
                                        .font(.caption.monospaced())
                                }
                            }
                        }
                        Button(mode == "lanes" ? "Ajouter un couloir" : "Ajouter un rôle") {
                            let idx = assignments.count + 1
                            let defaultRole = mode == "lanes" ? "couloir-\(idx)" : "role-\(idx)"
                            let defaultPaths = mode == "lanes" ? "\(defaultRole)/**" : ""
                            assignments.append(SuperTeamAssignmentDraft(role: defaultRole, harness: "metaai", lanePaths: defaultPaths))
                        }
                        .disabled(mode == "review_panel" && assignments.count >= 4)
                    }
                }
                .formStyle(.grouped)

                if let error {
                    Label(error, systemImage: StatusTone.problem.symbol)
                        .foregroundStyle(StatusTone.problem.color)
                        .textSelection(.enabled)
                        .padding(.top, 6)
                }
                if let result {
                    runResultView(result).padding(.top, 8)
                }
            }
            WrappingHStack(spacing: 8, lineSpacing: 6) {
                if busy {
                    ProgressView().controlSize(.small)
                    Button("Arrêter l'attente", role: .destructive) { stopHandle.stop() }
                        .help("Coupe le processus CLI local : les tours déjà admis côté Bridge peuvent continuer.")
                }
                Spacer()
                Button("Prévisualiser (à blanc)") { run(dryRun: true) }
                    .disabled(busy || prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || hasDuplicateRoles)
                Button("Lancer en parallèle") { run(dryRun: false) }
                    .buttonStyle(.borderedProminent)
                    .disabled(busy || profile.isEmpty || prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || hasDuplicateRoles)
                Button("Fermer", role: .cancel) { onClose() }
                    .keyboardShortcut(.cancelAction)
            }
            if hasDuplicateRoles {
                Label("Chaque participant ou couloir doit avoir un identifiant unique.", systemImage: StatusTone.attention.symbol)
                    .font(.caption).foregroundStyle(StatusTone.attention.color)
            }
            if busy {
                Text("« Arrêter l'attente » coupe uniquement la commande locale : les tours déjà admis côté Bridge peuvent continuer jusqu'à leur échéance.")
                    .font(.caption2).foregroundStyle(.secondary)
            }
        }
        .padding(Layout.cardPadding)
        .frame(minWidth: 740, idealWidth: 800, minHeight: 540, idealHeight: 680)
        .task { await bootstrap() }
    }

    @ViewBuilder private func runResultView(_ res: [String: Any]) -> some View {
        let dryRun = res["dry_run"] as? Bool == true
        let status = res["status"] as? String ?? "?"
        let preflight = res["preflight"] as? [String: Any] ?? [:]
        let report = res["report"] as? [String: Any]
        let tally = res["tally"] as? [String: Any]
        Surface {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text(dryRun ? "Prévisualisation (à blanc)" : "Résultat scellé").font(.headline)
                    Spacer()
                    StatusBadge(
                        label: status == "ok" ? "OK" : status == "refused" ? "Refusé (G1/plan)" : status,
                        tone: status == "ok" ? .ok : (status == "completed" ? .attention : .problem),
                        context: "Exécution",
                        showsSymbol: true
                    )
                }
                if let entries = preflight["entries"] as? [[String: Any]] {
                    WrappingHStack(spacing: 6, lineSpacing: 4) {
                        ForEach(Array(entries.enumerated()), id: \.offset) { _, e in
                            let eligible = e["eligible"] as? Bool == true
                            StatusBadge(
                                label: "\(e["role"] as? String ?? "?") · \(e["harness"] as? String ?? "?") (\(e["billing"] as? String ?? "?"))",
                                tone: eligible ? .ok : .problem,
                                context: "G1",
                                showsSymbol: true
                            )
                        }
                    }
                }
                if let report {
                    if let sha = report["report_sha256"] as? String {
                        Text("report_sha256 : \(sha)").font(.caption.monospaced()).textSelection(.enabled)
                    }
                    if let decision = report["decision"] as? String {
                        Text("Décision : \(decision)").font(.callout.weight(.medium))
                    }
                    if let blockers = report["blockers"] as? [[String: Any]], !blockers.isEmpty {
                        Text("Bloquants (\(blockers.count)) :").font(.caption.weight(.semibold)).foregroundStyle(StatusTone.problem.color)
                        ForEach(Array(blockers.enumerated()), id: \.offset) { _, b in
                            Text("• [\(b["role"] as? String ?? "?")] \(b["summary"] as? String ?? "")").font(.caption)
                        }
                    }
                }
                if let tally {
                    if let sha = tally["tally_sha256"] as? String {
                        Text("tally_sha256 : \(sha)").font(.caption.monospaced()).textSelection(.enabled)
                    }
                    let winner = tally["winner"] as? String
                    Text(winner.map { "Vainqueur du vote anonyme : \($0)" } ?? "Égalité — escalade opérateur")
                        .font(.callout.weight(.medium))
                }
                DisclosureGroup("Détail JSON") {
                    ScrollView {
                        Text(jsonText(res)).font(.caption.monospaced()).textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .frame(maxHeight: 200)
                }
                .font(.caption)
            }
        }
    }

    private func bootstrap() async {
        async let profRes = RepriseCLI.run(["delegate-profiles"])
        async let schemaRes = EditorSchema.load()
        let (profData, schema) = await (profRes, schemaRes)
        if let rows = profData["profiles"] as? [[String: Any]] {
            profiles = rows.compactMap { $0["profile"] as? String }
            if profile.isEmpty { profile = profiles.contains("desktop") ? "desktop" : (profiles.first ?? "") }
        }
        if let schema, !schema.backends.isEmpty {
            availableHarnesses = schema.backends
        }
        let defaultRoles: [String] = {
            if let domainRoles = step["domain_roles"] as? [String], !domainRoles.isEmpty { return domainRoles }
            if let roles = step["roles"] as? [String], !roles.isEmpty { return roles }
            return mode == "review_panel" ? ["correction", "securite", "tests"] : ["architecte", "relecteur"]
        }()
        let cycle = ["metaai", "chatgpt", "claude-desktop", "claude-code"]
        var seeded = defaultRoles.enumerated().map { idx, role in
            SuperTeamAssignmentDraft(
                role: role,
                harness: cycle[idx % cycle.count],
                lanePaths: mode == "lanes" ? "\(role)/**" : ""
            )
        }
        if mode == "review_panel" {
            let extras = ["correction", "securite", "maintenabilite", "tests"]
            for extra in extras where seeded.count < 3 && !seeded.contains(where: { $0.role == extra }) {
                seeded.append(SuperTeamAssignmentDraft(role: extra, harness: cycle[seeded.count % cycle.count]))
            }
        } else if seeded.count < 2 {
            let fallbackRole = mode == "lanes" ? "couloir-2" : "contre-proposition"
            seeded.append(SuperTeamAssignmentDraft(
                role: fallbackRole, harness: "chatgpt",
                lanePaths: mode == "lanes" ? "\(fallbackRole)/**" : ""
            ))
        }
        assignments = seeded
    }

    private func buildPayload() -> [String: Any] {
        let crit = criteria.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        var payload: [String: Any] = [
            "operator_request_verbatim": prompt,
            "acceptance_criteria": crit,
        ]
        if mode == "lanes" {
            payload["lane_specs"] = assignments.map { item in
                let paths = item.lanePaths.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
                return ["lane": item.role, "role": "worker", "paths": paths.isEmpty ? ["\(item.role)/**"] : paths]
            }
            payload["assignments"] = assignments.map { ["lane": $0.role, "harness": $0.harness] }
        } else if mode == "council" {
            payload["assignments"] = assignments.map { ["role": $0.role, "harness": $0.harness] }
        } else {
            payload["panel_spec"] = [
                "roles": assignments.map(\.role),
                "fresh_context": true,
                "ship_policy": shipPolicy,
                "max_cycles": maxCycles,
            ]
            payload["assignments"] = assignments.map { ["role": $0.role, "harness": $0.harness] }
            payload["cycle"] = 1
        }
        return payload
    }

    private func run(dryRun: Bool) {
        guard !busy else { return }
        busy = true; error = nil; result = nil
        stopHandle = RepriseProcess.StopHandle()
        let currentHandle = stopHandle
        var args = ["super-team", cliSubcommand, "--input", "-"]
        if dryRun {
            args.append("--dry-run")
        } else {
            args += ["--project-id", projectID, "--profile", profile, "--wait-seconds", "180"]
        }
        let payload = buildPayload()
        let requestArgs = args
        Task {
            let res = await RepriseCLI.run(requestArgs, timeout: dryRun ? 30 : 420, input: payload,
                                           timeoutMessage: "Attente locale interrompue (délai ou arrêt) : les tours déjà admis côté Bridge peuvent encore se terminer.",
                                           handle: currentHandle)
            busy = false
            if res["status"] as? String == "ok" || res["report"] != nil || res["tally"] != nil || res["preflight"] != nil {
                result = res
            } else {
                error = editorFailure(res)
            }
        }
    }
}
