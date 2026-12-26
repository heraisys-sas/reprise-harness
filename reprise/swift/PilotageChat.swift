import AppKit
import SwiftUI

// #469 (décision opérateur 12/12) : la rubrique « Pilotage » est un chat. Fil de messages,
// saisie en bas, réponse affichée dans le fil. L'itinéraire (étape → persona → route) vient de
// pilotage-propose ; l'envoi de pilotage-send (voie opérateur #441). Une route gratuite ou
// incluse part sans boîte de dialogue ; une route payante ou de coût inconnu demande toujours
// votre accord (#310). Aucun nouvel essai ni changement de route automatique.

struct PilotageMessage: Identifiable, Equatable {
    enum Role { case user, assistant, notice }
    let id = UUID()
    var role: Role
    var text: String
    var route = ""
    var billing = ""
    var harness = ""
    var pending = false
    var problem = false
    var key = ""
    var retry = ""  // réponse locale : demande complète à renvoyer à ASI1 si elle ne convient pas
}

struct PilotageRoute: Equatable {
    var label: String
    var billing: String
    var harness: String
}

struct PilotageChatPage: View {
    @AppStorage("pilotageProject") private var projectID = ""
    // Nouvelle clé : l'ancien choix mémorisé (« pilotageStep ») ne masque pas le mode automatique.
    @AppStorage("pilotageMode") private var step = Self.auto
    @State private var projects: [[String: String]] = []
    @State private var profile = ""
    @State private var steps: [[String: String]] = []
    @State private var routes: [String: PilotageRoute] = [:]
    @State private var backends: [[String: Any]] = []
    @State private var messages: [PilotageMessage] = []
    @State private var draft = ""
    @State private var busy = false
    @State private var setup: String?
    @State private var loading = true
    @State private var paid: PaidSend?
    // #520 : fonctions reprises du Pilote Apple (modèle local, rien ne sort du Mac).
    @State private var card: StructuredRequest?
    @State private var refining = false
    @State private var refineNote: String?
    @State private var recall: [[String: Any]]?
    @State private var recallNote: String?
    @State private var accepted = ""  // texte issu d'une fiche : ne se reprécise pas
    @AppStorage("pilotageRefine") private var refineBeforeSend = false
    @FocusState private var focused: Bool
    static let structurer = RequestStructurer()
    static let local = LocalResponder()
    static let auto = "@auto"  // pilotage.AUTO_STEP : modèle local, puis ASI1

    struct PaidSend: Identifiable { let id = UUID(); var text: String; var sha: String; var route: PilotageRoute; var step: String }

    static let examples = ["Résume l'état du projet et les trois prochaines actions utiles.",
                           "Relis le README et propose une amélioration concrète.",
                           "Quels risques vois-tu dans les changements récents ?"]

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider()
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 16) {
                        if messages.isEmpty { emptyState }
                        ForEach(messages) { bubble($0).id($0.id) }
                    }
                    .padding(24)
                    .frame(maxWidth: 860)
                    .frame(maxWidth: .infinity)
                }
                .onChange(of: messages) { _, list in
                    if let last = list.last { withAnimation(.easeOut(duration: 0.2)) { proxy.scrollTo(last.id, anchor: .bottom) } }
                }
            }
            composer
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task { await load() }
        .confirmationDialog("Envoyer sur une route payante ?", isPresented: Binding(get: { paid != nil }, set: { if !$0 { paid = nil } }), presenting: paid) { pending in
            Button("Envoyer une fois") { deliver(pending.text, sha: pending.sha, route: pending.route, step: pending.step) }
            Button("Annuler", role: .cancel) { busy = false }
        } message: { pending in
            Text("La route « \(pending.route.label) » est \(Self.billingText(pending.route.billing).lowercased()). Elle n'est jamais choisie sans votre accord ; la demande partira une seule fois.")
        }
    }

    // MARK: En-tête : projet et type de demande (route et coût visibles)

    private var header: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 14) {
                if projects.count > 1 {
                    Picker("Projet", selection: $projectID) {
                        ForEach(projects, id: \.self) { Text($0["name"] ?? "").tag($0["id"] ?? "") }
                    }
                    .fixedSize()
                } else if let only = projects.first {
                    Label(only["name"] ?? "", systemImage: "folder").lineLimit(1).fixedSize().help("Projet suivi par Reprise")
                }
                Menu {
                    Button { step = Self.auto } label: { Text("Automatique — modèle local, puis ASI1") }
                        .disabled(routes[Self.auto] == nil)
                    Divider()
                    ForEach(steps, id: \.self) { item in
                        let id = item["id"] ?? ""
                        Button {
                            step = id
                        } label: {
                            Text((item["name"] ?? id) + routeSuffix(routes[id]))
                        }
                        .disabled(routes[id] == nil)
                    }
                } label: {
                    Label(currentStepName, systemImage: "arrow.triangle.branch")
                }
                .fixedSize()
                .help("Automatique : le modèle local répond s'il suffit, sinon ASI1. Un type de demande fixe le rôle qui répond et donc la route.")
                if let route = routes[step] {
                    StatusBadge(label: Self.billingText(route.billing), tone: Self.billingTone(route.billing), context: "Coût")
                }
                Spacer()
                Button { messages = [] } label: { Image(systemName: "square.and.pencil") }
                    .help("Nouvelle conversation")
                    .accessibilityLabel("Nouvelle conversation")
                    .disabled(messages.isEmpty || busy)
            }
            if loading {
                InlineStatus(busy: true, message: "Lecture des projets et des routes…")
            } else if let setup {
                Label(setup, systemImage: "exclamationmark.triangle").font(.callout).foregroundStyle(.orange)
            }
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 12)
        .onChange(of: projectID) { _, _ in Task { await loadProject() } }
    }

    private var currentStepName: String {
        if step == Self.auto { return "Automatique · modèle local, puis ASI1" }
        let name = steps.first { $0["id"] == step }?["name"] ?? "Type de demande"
        guard let route = routes[step] else { return name }
        return name + " · " + route.label
    }

    private func routeSuffix(_ route: PilotageRoute?) -> String {
        guard let route else { return " — pas de route" }
        return " — " + route.label + " · " + Self.billingText(route.billing)
    }

    // MARK: Fil

    private var emptyState: some View {
        VStack(alignment: .leading, spacing: 14) {
            Image(systemName: "bubble.left.and.text.bubble.right").font(.system(size: 34)).foregroundStyle(.secondary)
            Text("Que voulez-vous faire ?").font(.title2.weight(.semibold))
            Text("Écrivez votre demande en bas. En mode automatique, le modèle local répond s'il suffit, sinon ASI1 ; vous pouvez aussi choisir un type de demande. La réponse s'affiche ici. Une route gratuite ou incluse part directement ; une route payante demande toujours votre accord.")
                .foregroundStyle(.secondary)
            ForEach(Self.examples, id: \.self) { example in
                Button { draft = example; focused = true } label: {
                    Label(example, systemImage: "text.bubble").frame(maxWidth: .infinity, alignment: .leading)
                }
                .buttonStyle(.bordered)
            }
        }
        .padding(.top, 40)
    }

    @ViewBuilder private func bubble(_ message: PilotageMessage) -> some View {
        switch message.role {
        case .user:
            HStack {
                Spacer(minLength: 120)
                Text(message.text)
                    .textSelection(.enabled)
                    .padding(.horizontal, 14).padding(.vertical, 10)
                    .foregroundStyle(.white)
                    .background(Color.accentColor, in: RoundedRectangle(cornerRadius: 16))
            }
        case .assistant:
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 6) {
                        Image(systemName: "sparkles").foregroundStyle(.secondary)
                        Text(message.route).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                        if !message.billing.isEmpty {
                            StatusBadge(label: Self.billingText(message.billing), tone: Self.billingTone(message.billing), showsSymbol: false)
                        }
                    }
                    if message.pending {
                        HStack(spacing: 8) {
                            ProgressView().controlSize(.small)
                            Text(message.text).foregroundStyle(.secondary)
                        }
                        if let app = Self.linkedApp(message.harness) {
                            Button("Ouvrir \(app.name)") { NSWorkspace.shared.open(app.url) }
                                .controlSize(.small)
                                .help("Cette route passe par l'app \(app.name) : elle doit être ouverte pour répondre.")
                        }
                    } else {
                        Text(Self.rich(message.text))
                            .textSelection(.enabled)
                            .foregroundStyle(message.problem ? Color.orange : Color.primary)
                        if !message.retry.isEmpty {
                            Button("Demander à ASI1") { escalate(message) }
                                .controlSize(.small)
                                .disabled(busy)
                                .help("La réponse du modèle local ne suffit pas : envoyer la même demande à ASI1.")
                        }
                    }
                }
                .padding(14)
                .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 16))
                Spacer(minLength: 80)
            }
        case .notice:
            Label(message.text, systemImage: message.problem ? "exclamationmark.triangle" : "info.circle")
                .font(.callout)
                .foregroundStyle(message.problem ? Color.orange : Color.secondary)
                .frame(maxWidth: .infinity, alignment: .center)
        }
    }

    // MARK: Saisie

    private var canSend: Bool {
        !busy && setup == nil && routes[step] != nil && !draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private var composer: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let card { cardView(card) }
            if let refineNote { Label(refineNote, systemImage: "info.circle").font(.callout).foregroundStyle(.secondary) }
            recallView
            HStack(alignment: .bottom, spacing: 10) {
                TextField("Écrivez votre demande…", text: $draft, axis: .vertical)
                    .textFieldStyle(.plain)
                    .lineLimit(1...8)
                    .focused($focused)
                    .onSubmit(send)
                    .padding(.horizontal, 12).padding(.vertical, 10)
                    .background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 14))
                    .accessibilityLabel("Votre demande")
                Button(action: send) {
                    Image(systemName: busy ? "ellipsis.circle.fill" : "arrow.up.circle.fill").font(.system(size: 28))
                }
                .buttonStyle(.plain)
                .foregroundStyle(canSend ? Color.accentColor : Color.secondary)
                .disabled(!canSend)
                .help("Envoyer (Entrée)")
                .accessibilityLabel("Envoyer")
            }
            if draft.hasPrefix("/") && !draft.contains(" ") { slashHelp }
            HStack(spacing: 12) {
                Toggle("Préciser avant l'envoi", isOn: $refineBeforeSend)
                    .toggleStyle(.checkbox)
                    .help("Avant l'envoi, le modèle Apple local reformule la demande en fiche (objectif, critères, contraintes) et choisit le type de demande. Gratuit ; rien ne sort du Mac.")
                if refining { ProgressView().controlSize(.small); Text("Précision…").font(.caption).foregroundStyle(.secondary) }
                Spacer()
                Text("Entrée pour envoyer · ⌥ Entrée pour aller à la ligne · / pour les commandes")
                    .font(.caption).foregroundStyle(.tertiary)
            }
            .controlSize(.small)
        }
        .padding(.horizontal, 24).padding(.vertical, 12)
        .background(.bar)
        .onAppear { focused = true }
        // « Déjà traité ? » automatique : après une pause de frappe, sans bouton ni bruit si la mémoire est fermée.
        .task(id: draft) {
            if recallNote != nil { recallNote = nil }
            try? await Task.sleep(for: .seconds(1.2))
            guard !Task.isCancelled else { return }
            lookup(silent: true)
        }
    }

    // MARK: Envoi

    private func send() {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        if runSlash(text) { return }
        if refineBeforeSend && text != accepted && card == nil && !text.isEmpty { refine(); return }
        guard canSend, !text.isEmpty else { return }
        accepted = ""
        let full = withContext(text)
        let step = self.step  // un changement de menu pendant l'envoi ne concerne que le message suivant
        messages.append(PilotageMessage(role: .user, text: text))
        draft = ""
        busy = true
        Task {
            let result = await RepriseCLI.run(["pilotage-propose", "--project-id", projectID, "--scope", "projet", "--step", step], input: ["text": full])
            guard result["status"] as? String == "ok", let proposal = result["proposal"] as? [String: Any], let sha = result["sha256"] as? String else {
                notice(Self.failure(result), problem: true); busy = false; return
            }
            if let rules = proposal["rules"] as? [String: Any], rules["role"] as? String == "refus" {
                notice("Refusé par la règle « \(rules["rule"] as? String ?? "") » : \(rules["reason"] as? String ?? "")", problem: true); busy = false; return
            }
            if let blocked = proposal["blocked"] as? [String: Any] {
                notice(blocked["message"] as? String ?? "Envoi impossible.", problem: true); busy = false; return
            }
            guard let routeObject = proposal["route"] as? [String: Any] else {
                notice("Aucune route pour ce type de demande.", problem: true); busy = false; return
            }
            let route = makeRoute(routeObject)
            if step == Self.auto, await answerLocally(full) { busy = false; return }
            if route.billing == "free" || route.billing == "included" {
                deliver(full, sha: sha, route: route, step: step)
            } else {
                paid = PaidSend(text: full, sha: sha, route: route, step: step)
            }
        }
    }

    /// Mode automatique : true si le modèle local a répondu ; sinon rien n'est ajouté au fil.
    private func answerLocally(_ full: String) async -> Bool {
        let name = Self.harnessNames["foundation-models"] ?? "Modèle local"
        let waiting = PilotageMessage(role: .assistant, text: "\(name) réfléchit…", route: name, billing: "free",
                                      harness: "foundation-models", pending: true)
        messages.append(waiting)
        guard let text = await Self.local.reply(to: full) else {
            messages.removeAll { $0.id == waiting.id }
            return false
        }
        update(waiting.id) { $0.pending = false; $0.text = text; $0.retry = full }
        return true
    }

    /// « Demander à ASI1 » sous une réponse locale : même demande, sans repasser par le modèle local.
    private func escalate(_ message: PilotageMessage) {
        guard !busy else { return }
        busy = true
        update(message.id) { $0.retry = "" }
        Task {
            let result = await RepriseCLI.run(["pilotage-propose", "--project-id", projectID, "--scope", "projet", "--step", Self.auto], input: ["text": message.retry])
            guard let proposal = result["proposal"] as? [String: Any], !(proposal["blocked"] is [String: Any]),
                  let route = proposal["route"] as? [String: Any], let sha = result["sha256"] as? String else {
                notice(Self.failure(result), problem: true); busy = false; return
            }
            let target = makeRoute(route)
            if target.billing == "free" || target.billing == "included" {
                deliver(message.retry, sha: sha, route: target, step: Self.auto)
            } else {
                paid = PaidSend(text: message.retry, sha: sha, route: target, step: Self.auto)
            }
        }
    }

    private func deliver(_ full: String, sha: String, route: PilotageRoute, step: String) {
        paid = nil
        busy = true
        let reply = PilotageMessage(role: .assistant, text: "\(route.label) répond…", route: route.label, billing: route.billing, harness: route.harness, pending: true)
        messages.append(reply)
        Task {
            let result = await RepriseCLI.run(["pilotage-send", "--project-id", projectID, "--scope", "projet", "--step", step,
                                               "--sha256", sha, "--profile", profile, "--message-id", reply.id.uuidString], timeout: 3600, input: ["text": full])
            let outcome = result["send"] as? [String: Any] ?? ["status": "refused", "message": Self.failure(result)]
            guard outcome["status"] as? String == "sent", let receipt = outcome["receipt"] as? [String: Any],
                  let key = receipt["request_key"] as? String else {
                update(reply.id) {
                    $0.pending = false; $0.problem = true
                    $0.text = (outcome["message"] as? String ?? "Envoi refusé.") + "\nAucun nouvel essai n'a été fait automatiquement."
                }
                busy = false
                return
            }
            update(reply.id) { $0.key = key }
            await collect(reply.id, key: key)
            busy = false
        }
    }

    /// Attend la réponse (applications de bureau : réponse différée). `delegate-receipt --view answer`
    /// rend le texte à afficher ou une cause en clair ; le reçu brut n'arrive jamais dans le fil.
    private func collect(_ id: UUID, key: String) async {
        let args = ["delegate-receipt", "--profile", profile, "--project-root", currentRoot, "--request-key", key, "--view", "answer"]
        var waited = 0
        while true {
            let answer = await RepriseCLI.run(args)
            let text = answer["text"] as? String ?? ""
            let message = answer["message"] as? String
            switch answer["state"] as? String {
            case "answered":
                update(id) { $0.pending = false; $0.text = text }
                return
            case "needs_review":
                update(id) { $0.pending = false; $0.text = "À relire : \(message ?? "réponse à vérifier.")\n\n" + text }
                return
            case "waiting" where waited < 900:
                update(id) { $0.text = "En attente de la réponse… (\(waited / 60) min \(waited % 60) s)" }
                try? await Task.sleep(for: .seconds(5))
                waited += 5
            case "waiting":
                update(id) {
                    $0.pending = false; $0.problem = true
                    $0.text = "Toujours pas de réponse après 15 minutes. La demande continue ; vous la retrouverez dans Sessions."
                }
                return
            default:
                update(id) { $0.pending = false; $0.problem = true; $0.text = Self.failure(answer) }
                return
            }
        }
    }

    /// Les échanges précédents accompagnent la nouvelle demande (la suite de fil native viendra avec #485).
    private func withContext(_ text: String) -> String {
        var context = ""
        for message in messages where !message.pending && message.role != .notice && !message.problem {
            context += (message.role == .user ? "Vous : " : "Réponse : ") + message.text + "\n"
        }
        guard !context.isEmpty else { return text }
        if context.count > 8000 { context = "…" + String(context.suffix(8000)) }
        return "Contexte (échanges précédents de cette conversation) :\n" + context + "\nNouvelle demande :\n" + text
    }

    private func notice(_ text: String, problem: Bool = false) {
        messages.append(PilotageMessage(role: .notice, text: text, problem: problem))
    }

    private func update(_ id: UUID, _ change: (inout PilotageMessage) -> Void) {
        if let index = messages.firstIndex(where: { $0.id == id }) { change(&messages[index]) }
    }

    // MARK: Chargement

    private var currentRoot: String { projects.first { $0["id"] == projectID }?["root"] ?? "" }

    private func load() async {
        loading = true
        let list = await RepriseCLI.run(["project-list"])
        projects = (list["projects"] as? [[String: Any]] ?? []).map {
            ["id": $0["id"] as? String ?? "", "name": $0["name"] as? String ?? "", "root": $0["root_path"] as? String ?? ""]
        }
        if !projects.contains(where: { $0["id"] == projectID }) { projectID = projects.first?["id"] ?? "" }
        let found = await RepriseCLI.run(["delegate-profiles"])
        let rows = found["profiles"] as? [[String: Any]] ?? []
        profile = rows.first?["profile"] as? String ?? ""
        await loadProject()
        loading = false
    }

    private func loadProject() async {
        setup = nil
        guard !projectID.isEmpty else { setup = "Aucun projet suivi : ajoutez un dépôt dans « Projets »."; return }
        guard !profile.isEmpty else { setup = "Aucune intégration Reprise installée dans un profil Harness : installez-la depuis « Intégrations »."; return }
        let workflow = await RepriseCLI.run(["project-workflow-show", "--project-id", projectID])
        let list = ((workflow["workflow"] as? [String: Any])?["cycle_template"] as? [String: Any])?["steps"] as? [[String: Any]] ?? []
        steps = list.compactMap { item in
            (item["id"] as? String).map { ["id": $0, "name": item["name"] as? String ?? $0,
                                           "roles": (item["roles"] as? [String] ?? []).joined(separator: ",")] }
        }
        let info = await RepriseCLI.run(["delegate-backends", "--profile", profile, "--project-root", currentRoot])
        backends = info["backends"] as? [[String: Any]] ?? []
        var found: [String: PilotageRoute] = [:]
        for id in [Self.auto] + steps.compactMap({ $0["id"] }) {
            let result = await RepriseCLI.run(["pilotage-propose", "--project-id", projectID, "--scope", "projet", "--step", id], input: ["text": "aperçu de route"])
            if let proposal = result["proposal"] as? [String: Any], !(proposal["blocked"] is [String: Any]), let route = proposal["route"] as? [String: Any] {
                found[id] = makeRoute(route)
            }
        }
        routes = found
        if routes[step] == nil {
            step = routes[Self.auto] != nil ? Self.auto : steps.first { routes[$0["id"] ?? ""] != nil }?["id"] ?? Self.auto
        }
        if routes.isEmpty { setup = "Aucun type de demande n'a de route délégable pour ce projet (voir « Personas »)." }
    }

    private func makeRoute(_ route: [String: Any]) -> PilotageRoute {
        let harness = route["harness"] as? String ?? ""
        let provider = route["provider"] as? String
        let model = route["model"] as? String
        let backend = backends.first { $0["id"] as? String == harness } ?? [:]
        var billing = backend["billing_class"] as? String ?? "unknown"
        if let provider, let table = backend["route_billing"] as? [[String: Any]],
           let entry = table.first(where: { $0["provider"] as? String == provider && ($0["model"] == nil || $0["model"] is NSNull || $0["model"] as? String == model) }) {
            billing = entry["billing"] as? String ?? billing
        }
        let name = Self.harnessNames[harness] ?? harness
        return PilotageRoute(label: model.map { name + " · " + $0 } ?? name, billing: billing, harness: harness)
    }

    // MARK: Préciser ma demande et « Déjà traité ? » (#520, ex-Pilote Apple)

    @ViewBuilder private func cardView(_ request: StructuredRequest) -> some View {
        let role = RepriseRole(rawValue: request.role.rawValue)
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Label(request.titre, systemImage: "wand.and.stars").font(.headline)
                Spacer()
                Button("Ignorer") { card = nil }
                Button("Envoyer tel quel") { accepted = draft.trimmingCharacters(in: .whitespacesAndNewlines); card = nil; send() }
                Button("Modifier la fiche") { use(request) }.disabled(role == .refus)
                Button("Envoyer la fiche") { use(request); send() }.buttonStyle(.borderedProminent).disabled(role == .refus)
            }
            Text(request.objectif)
            if !request.criteres.isEmpty { Text("Critères : " + request.criteres.joined(separator: " ; ")).font(.callout) }
            if !request.contraintes.isEmpty { Text("Contraintes : " + request.contraintes.joined(separator: " ; ")).font(.callout) }
            if !request.questions.isEmpty {
                Label("À préciser avant d'envoyer : " + request.questions.joined(separator: " ; "), systemImage: "questionmark.circle")
                    .font(.callout).foregroundStyle(.orange)
            }
            HStack(spacing: 6) {
                if role == .refus {
                    StatusBadge(label: "Demande à ne pas envoyer : " + request.raison, tone: .problem)
                } else {
                    StatusBadge(label: "Type proposé : " + (stepName(for: role) ?? role?.label ?? request.role.rawValue), tone: .neutral, showsSymbol: false)
                    Text(request.raison).font(.caption).foregroundStyle(.secondary)
                }
                if role == .operateur { StatusBadge(label: "engage l'opérateur", tone: .attention) }
            }
        }
        .padding(12)
        .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 12))
    }

    /// « Déjà traité ? » : question directe, nombre de notes, et la plus proche lisible sans déplier.
    @ViewBuilder private var recallView: some View {
        if let recallNote {
            Label(recallNote, systemImage: "info.circle").font(.callout).foregroundStyle(.secondary)
        } else if let recall, let first = recall.first {
            VStack(alignment: .leading, spacing: 6) {
                HStack(alignment: .firstTextBaseline) {
                    Label(recall.count == 1 ? "Déjà traité ? Une note du projet parle de ce sujet"
                                            : "Déjà traité ? \(recall.count) notes du projet parlent de ce sujet",
                          systemImage: "exclamationmark.bubble.fill")
                        .font(.callout.weight(.semibold))
                        .foregroundStyle(StatusTone.attention.color)
                    Spacer()
                    Button("Masquer") { self.recall = nil }.buttonStyle(.borderless).controlSize(.small)
                }
                Text("« " + (first["text"] as? String ?? "") + " »").font(.callout).lineLimit(3).textSelection(.enabled)
                if recall.count > 1 {
                    DisclosureGroup("Voir les \(recall.count - 1) autres") {
                        ForEach(recall.indices.dropFirst(), id: \.self) { index in
                            Text("« " + (recall[index]["text"] as? String ?? "") + " »").font(.callout).textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                    .font(.callout)
                }
                Text("Relisez-la avant d'envoyer : la demande a peut-être déjà une réponse.").font(.caption).foregroundStyle(.secondary)
            }
            .padding(10)
            .background(StatusTone.attention.color.opacity(0.10), in: RoundedRectangle(cornerRadius: 10))
            .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(StatusTone.attention.color.opacity(0.35)))
            .accessibilityElement(children: .contain)
        }
    }

    struct SlashCommand: Hashable { var name: String; var help: String }
    static let commands = [
        SlashCommand(name: "/préciser", help: "reformule la demande en fiche avec le modèle local"),
        SlashCommand(name: "/mémoire", help: "vérifie si le projet a déjà traité ce sujet"),
    ]

    private var slashHelp: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(Self.commands, id: \.self) { command in
                Button { draft = command.name + " " } label: {
                    HStack { Text(command.name).font(.callout.monospaced()); Text(command.help).font(.callout).foregroundStyle(.secondary) }
                }
                .buttonStyle(.plain)
            }
        }
        .padding(10)
        .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 10))
    }

    /// Commandes « / » du champ unique ; true si le texte en était une.
    private func runSlash(_ text: String) -> Bool {
        guard text.hasPrefix("/") else { return false }
        let parts = text.split(separator: " ", maxSplits: 1).map(String.init)
        let rest = parts.count > 1 ? parts[1].trimmingCharacters(in: .whitespacesAndNewlines) : ""
        switch parts[0].folding(options: .diacriticInsensitive, locale: nil).lowercased() {
        case "/preciser":
            guard !rest.isEmpty else { refineNote = "Écrivez la demande après /préciser."; return true }
            draft = rest; refine()
        case "/memoire":
            guard !rest.isEmpty else { recallNote = "Écrivez le sujet après /mémoire."; return true }
            draft = rest; lookup()
        default:
            refineNote = "Commande inconnue : " + parts[0] + ". Commandes : " + Self.commands.map(\.name).joined(separator: ", ")
        }
        return true
    }

    /// Première étape du cycle qui requiert ce rôle et dispose d'une route.
    private func stepID(for role: RepriseRole?) -> String? {
        guard let role else { return nil }
        return steps.first { ($0["roles"] ?? "").split(separator: ",").map(String.init).contains(role.rawValue) && routes[$0["id"] ?? ""] != nil }?["id"]
    }

    private func stepName(for role: RepriseRole?) -> String? {
        guard let id = stepID(for: role) else { return nil }
        return steps.first { $0["id"] == id }?["name"]
    }

    private func refine() {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        refining = true; refineNote = nil; card = nil
        Task {
            let result = await Self.structurer.structure(text)
            refining = false
            switch result {
            case .success(let request): card = request
            case .failure(let issue): refineNote = "Précision impossible : " + issue.title
            }
        }
    }

    private func use(_ request: StructuredRequest) {
        var lines = [request.titre, "", "Objectif : " + request.objectif]
        if !request.criteres.isEmpty { lines += ["", "Critères d'acceptation :"] + request.criteres.map { "- " + $0 } }
        if !request.contraintes.isEmpty { lines += ["", "Contraintes :"] + request.contraintes.map { "- " + $0 } }
        if !request.questions.isEmpty { lines += ["", "Questions ouvertes :"] + request.questions.map { "- " + $0 } }
        draft = lines.joined(separator: "\n")
        accepted = draft
        if step != Self.auto, let id = stepID(for: RepriseRole(rawValue: request.role.rawValue)) { step = id }
        card = nil
        focused = true
    }

    /// silent : appel automatique pendant la frappe ; rien n'est affiché si la mémoire est fermée ou vide.
    private func lookup(silent: Bool = false) {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !projectID.isEmpty, !text.hasPrefix("/"), text.split(separator: " ").filter({ $0.count >= 5 }).count >= (silent ? 2 : 1) else {
            if silent { recall = nil }
            return
        }
        if !silent { recall = nil; recallNote = "Recherche dans la mémoire du projet…" }
        Task {
            let result = await RepriseCLI.run(["memory-recall", "--project-id", projectID], input: ["text": text])
            if result["status"] as? String == "ok" {
                recall = result["facts"] as? [[String: Any]] ?? []
                recallNote = !silent && (recall ?? []).isEmpty ? "Pas encore traité : aucune note du projet sur ce sujet." : nil
            } else if !silent {
                recallNote = "Mémoire du projet indisponible : " + Self.failure(result)
            }
        }
    }

    // MARK: Textes

    static let harnessNames = ["dsh": "DSH", "chatgpt": "ChatGPT", "claude-desktop": "Claude Desktop", "metaai": "Meta AI",
                               "codex": "Codex", "autoclaw": "AutoClaw", "foundation-models": "Modèle Apple local",
                               "claude-code": "Claude Code", "antigravity-cli": "Antigravity"]

    static func billingText(_ billing: String) -> String {
        switch billing {
        case "free": return "Gratuit"
        case "included": return "Inclus"
        case "paid": return "Payant"
        default: return "Coût inconnu"
        }
    }

    static func billingTone(_ billing: String) -> StatusTone {
        switch billing {
        case "free", "included": return .ok
        case "paid": return .problem
        default: return .attention
        }
    }

    /// Apps liées : le bouton « Ouvrir » apparaît pendant l'attente (lanceur manuel, #489).
    static func linkedApp(_ harness: String) -> (name: String, url: URL)? {
        let names = ["metaai": "ReMetaAI", "chatgpt": "ReChatGPT", "claude-desktop": "ReClaude"]
        guard let name = names[harness] else { return nil }
        let url = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Applications/\(name).app")
        return FileManager.default.fileExists(atPath: url.path) ? (name, url) : nil
    }

    static func rich(_ text: String) -> AttributedString {
        (try? AttributedString(markdown: text, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))) ?? AttributedString(text)
    }

    static func failure(_ result: [String: Any]) -> String {
        (result["message"] as? String) ?? (result["error"] as? String) ?? "Échec sans message (\(result["status"] as? String ?? "inconnu"))."
    }
}
