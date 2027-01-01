import AppKit
import Observation
import SwiftUI

struct PilotageRoute: Equatable {
    var label: String
    var billing: String
    var harness: String
    /// Gratuite ou incluse : part sans boîte de dialogue (#310).
    var isCovered: Bool { billing == "free" || billing == "included" }
}

struct PilotageStep: Identifiable, Hashable {
    var id: String
    var name: String
    var roles: [String]
}

struct PilotageProject: Identifiable, Hashable {
    var id: String
    var name: String
    var root: String
}

/// État du chat Pilotage, partagé par l'app : une réponse en cours continue quand on quitte la page.
/// Un seul envoi à la fois, sans nouvel essai ni changement de route automatique.
@MainActor @Observable final class PilotageModel {
    static let shared = PilotageModel()
    static let auto = "@auto"  // pilotage.AUTO_STEP : modèle local, puis ASI1
    static let appleModel = "foundation-models"

    /// Tout ce qu'un envoi doit garder si le menu ou le projet change pendant l'attente.
    struct Delivery: Identifiable {
        let id = UUID()
        var conversation: UUID
        var question: UUID
        var text: String
        var request: String
        var thread: String?
        var sha: String
        var instructions: String?
        var route: PilotageRoute
        var step: String
        var project: PilotageProject
        var profile: String
        var tool: String?  // outil de Reprise qui suffit à répondre, reconnu par ses règles
        var handoff: String?  // le modèle local a passé la main : pourquoi
        var named = false  // agent nommé dans la demande
        var resumes = false
        var kind: String?  // nature reconnue par les règles : politesse, texte, calcul ou projet (pilotage_tools.kind)
        var config: PilotageMessage?  // réglage demandé : affiché avec son bouton, jamais envoyé
    }

    var projectID = UserDefaults.standard.string(forKey: "pilotageProject") ?? "" {
        didSet {
            guard projectID != oldValue else { return }
            UserDefaults.standard.set(projectID, forKey: "pilotageProject")
            currentID = recent.first?.id
            step = current?.step ?? Self.auto
        }
    }
    /// Type de demande de la conversation affichée ; une nouvelle conversation commence en automatique.
    var step = PilotageModel.auto
    var draft = ""
    var asksPaid = false
    private(set) var paid: Delivery?
    private(set) var projects: [PilotageProject] = []
    private(set) var steps: [PilotageStep] = []
    private(set) var routes: [String: PilotageRoute] = [:]
    private(set) var setup: String?
    private(set) var loading = false
    private(set) var conversations = PilotageArchive.load(from: PilotageArchive.url)
    private(set) var currentID: UUID?
    private(set) var busy = false
    private(set) var stopping = false
    private(set) var saveIssue: String?

    @ObservationIgnored private var profile = ""
    @ObservationIgnored private var backends: [[String: Any]] = []
    @ObservationIgnored private var running: Task<Void, Never>?
    @ObservationIgnored private var handle = RepriseProcess.StopHandle()
    @ObservationIgnored private var begun = Date.now  // votre clic ; une route payante repart à votre accord
    @ObservationIgnored private var unchecked: Set<UUID> = []
    @ObservationIgnored private let local = LocalResponder()

    private init() {
        currentID = recent.first?.id
        step = current?.step ?? Self.auto
    }

    // MARK: Conversations

    var recent: [PilotageConversation] {
        conversations.filter { $0.projectID == projectID && !$0.messages.isEmpty }.sorted { $0.updated > $1.updated }
    }
    var current: PilotageConversation? { conversations.first { $0.id == currentID } }
    var messages: [PilotageMessage] { current?.messages ?? [] }
    /// Conversation où une réponse est en cours, si ce n'est pas celle affichée.
    var answeringElsewhere: PilotageConversation? {
        busy ? conversations.first { $0.id != currentID && $0.messages.contains(where: \.pending) } : nil
    }

    func startNew() {
        currentID = nil
        step = Self.auto
    }

    func open(_ conversation: PilotageConversation) {
        if projectID != conversation.projectID { projectID = conversation.projectID }
        currentID = conversation.id
        step = conversation.step ?? Self.auto
    }

    func openProject(_ id: String) {
        guard !id.isEmpty else { return }
        projectID = id
        Task {
            if projects.isEmpty || profile.isEmpty { await load() }
            else { await loadProject() }
        }
    }

    func deleteCurrent() {
        guard !busy, let currentID else { return }
        conversations.removeAll { $0.id == currentID }
        self.currentID = nil
        save()
    }

    private func save() {
        do {
            try PilotageArchive.save(conversations, unchecked: unchecked, to: PilotageArchive.url)
            saveIssue = nil
        } catch {
            saveIssue = "Conversations non enregistrées sur ce Mac : \(error.localizedDescription)"
        }
    }

    private func change(_ id: UUID, _ edit: (inout PilotageConversation) -> Void) {
        guard let index = conversations.firstIndex(where: { $0.id == id }) else { return }
        edit(&conversations[index])
        conversations[index].updated = .now
    }

    private func update(_ message: UUID, in conversation: UUID, _ edit: (inout PilotageMessage) -> Void) {
        change(conversation) { found in
            if let index = found.messages.firstIndex(where: { $0.id == message }) { edit(&found.messages[index]) }
        }
    }

    // MARK: Envoi

    var canSend: Bool {
        !busy && setup == nil && routes[step] != nil && !draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    func send() {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard canSend else { return }
        if current == nil {
            let created = PilotageConversation(projectID: projectID)
            conversations.append(created)
            currentID = created.id
        }
        guard let conversation = currentID else { return }
        let question = PilotageMessage(role: .user, text: text)
        unchecked.insert(question.id)
        change(conversation) { $0.messages.append(question); $0.step = step }
        draft = ""
        ask(question.id, in: conversation, step: step)
    }

    /// « Réessayer » : même question, même type de demande, seulement sur votre clic.
    func retry(_ id: UUID) {
        guard !busy, let current, let message = current.messages.first(where: { $0.id == id }) else { return }
        if !message.key.isEmpty, let project = projects.first(where: { $0.id == current.projectID }) {
            update(id, in: current.id) { $0.pending = true; $0.problem = false; $0.stopped = false; $0.started = .now; $0.text = "Lecture de la réponse…" }
            let profile = profile
            start(in: current.id, step: message.step) { [self] in
                await collect(id, in: current.id, key: message.key, project: project, profile: profile)
            }
            return
        }
        guard let question = current.question(before: id) else { return }
        change(current.id) { $0.messages.removeAll { $0.id == id } }
        let step = message.step.isEmpty ? self.step : message.step
        ask(question.id, in: current.id, step: step, first: message.harness != "dsh")
    }

    /// « Demander à ASI1 » sous une réponse locale : même question, sans repasser par le modèle local.
    func askASI1(_ reply: UUID) {
        guard !busy, let current, let question = current.question(before: reply) else { return }
        update(reply, in: current.id) { $0.local = false }
        ask(question.id, in: current.id, step: Self.auto, first: false)
    }

    func confirmPaid(_ delivery: Delivery) {
        paid = nil
        start(in: delivery.conversation, step: delivery.step) { [self] in await deliver(delivery) }
    }

    func cancelPaid() {
        guard let delivery = paid else { return }
        paid = nil
        notice("Envoi annulé : rien n'est parti.", in: delivery.conversation, step: delivery.step)
        save()
    }

    /// Arrête la réponse en cours ; le processus libère d'abord ses ressources (15 s au plus).
    func stop() {
        guard busy, !stopping else { return }
        stopping = true
        running?.cancel()
        handle.stop()
    }

    private func start(in conversation: UUID, step: String, _ work: @escaping @MainActor () async -> Void) {
        busy = true
        stopping = false
        begun = .now
        handle = RepriseProcess.StopHandle()
        running = Task {
            await work()
            if Task.isCancelled { markStopped(in: conversation, step: step) }
            busy = false
            stopping = false
            save()
        }
    }

    private func markStopped(in conversation: UUID, step: String) {
        guard let pending = conversations.first(where: { $0.id == conversation })?.messages.last(where: \.pending) else {
            // Arrêt avant l'envoi : la question reste, sans réponse.
            if conversations.first(where: { $0.id == conversation })?.messages.last?.role == .user {
                notice("Envoi arrêté : rien n'est parti.", in: conversation, step: step)
            }
            return
        }
        let app = ["chatgpt": "ChatGPT", "codex": "Codex", "claude-desktop": "Claude Desktop", "metaai": "Meta AI"][pending.harness]
        update(pending.id, in: conversation) {
            $0.pending = false
            $0.stopped = true
            $0.text = "Réponse arrêtée." + (app.map { " \($0) peut encore terminer de son côté." } ?? "")
        }
        // Le fil du backend peut contenir une question sans réponse : la suite repart avec le contexte.
        change(conversation) { $0.thread = nil }
    }

    /// `first` : la calculatrice, les outils et les réglages de Reprise passent avant tout modèle, quel que soit
    /// le type de demande ; le modèle local n'essaie qu'en automatique. Faux : la question part directement.
    private func ask(_ question: UUID, in conversation: UUID, step: String, first: Bool = true) {
        guard let project = projects.first(where: { $0.id == projectID }) else { return }
        let profile = profile
        start(in: conversation, step: step) { [self] in
            if first, calculate(question, in: conversation, step: step) { return }
            guard var delivery = await propose(question, in: conversation, step: step, project: project, profile: profile) else { return }
            if first, let config = delivery.config {
                change(conversation) { $0.messages.append(config) }
                return
            }
            if delivery.resumes {
                guard let halted = unanswered(before: question, in: conversation) else { _ = await use("demandes", for: delivery); return }
                if let again = await propose(halted, in: conversation, step: step, project: project, profile: profile) { await dispatch(again) }
                return
            }
            if first, !delivery.named {
                if let tool = delivery.tool, await use(tool, for: delivery) { return }
                guard !Task.isCancelled else { return }
                if step == Self.auto {
                    guard let handoff = await answerLocally(question, in: conversation, kind: delivery.kind) else { return }
                    delivery.handoff = handoff
                }
            }
            await dispatch(delivery)
        }
    }

    // MARK: Configuration (un bouton, décision opérateur 28/12)

    private static func configuration(_ found: [String: Any]?, request: String, step: String) -> PilotageMessage? {
        guard let found, let text = found["text"] as? String else { return nil }
        let action = (found["button"] as? String).map {
            PilotageAction(button: $0, service: found["service"] as? String, operation: found["operation"] as? String,
                           sha: found["sha256"] as? String, request: request)
        }
        return PilotageMessage(role: .assistant, text: text, route: "Reprise", step: step, action: action)
    }

    func decline(_ message: UUID) {
        guard !busy, let current else { return }
        update(message, in: current.id) { $0.action = nil; $0.text += "\n\nRien n'a été changé." }
        save()
    }

    /// Votre clic : applique le réglage affiché, une seule fois.
    func apply(_ message: UUID) {
        guard !busy, let current, let action = current.messages.first(where: { $0.id == message })?.action else { return }
        let id = current.id, project = current.projectID
        update(message, in: id) { $0.action = nil }
        start(in: id, step: Self.auto) { [self] in
            let outcome: String
            if let service = action.service, let operation = action.operation {
                outcome = await control(service, operation)
            } else {
                let result = await RepriseCLI.run(["pilotage-config-apply", "--project-id", project, "--sha256", action.sha ?? ""],
                                                  input: ["request": action.request], handle: handle)
                outcome = result["status"] as? String == "ok" ? result["text"] as? String ?? "Réglage appliqué." : Self.failure(result)
                await load()
            }
            update(message, in: id) { $0.text += "\n\n" + outcome }
        }
    }

    /// Même chemin que la page Services ; l'état affiché est relu, jamais supposé.
    private func control(_ service: String, _ operation: String) async -> String {
        guard let app = NSApp.delegate as? App, let before = app.serviceRows.first(where: { $0.id == service }) else {
            return "Service introuvable : \(service)."
        }
        let operation = operation == "restart" && !ServiceStatusDisplay.canRestart(before.status) ? "start" : operation
        let allowed = operation == "stop" ? ServiceStatusDisplay.canStop(before.status, service: service)
            : operation == "start" ? ServiceStatusDisplay.canStart(before.status) : true
        guard allowed else { return "\(service) : \(App.childStatusLabel(before.status)). Rien à faire." }
        app.serviceAction(service, operation)
        var status = before.status
        for _ in 0..<20 {
            try? await Task.sleep(for: .seconds(1))
            guard let row = app.serviceRows.first(where: { $0.id == service }) else { break }
            status = row.status
            if operation == "stop" ? status == "stopped" : status == "running" && row.pid != before.pid { break }
        }
        return "\(service) : \(App.childStatusLabel(status))."
    }

    /// Part sans validation, sauf route payante ou agent d'une autre machine au coût inconnu.
    private func dispatch(_ delivery: Delivery) async {
        let chosen = delivery.named && delivery.route.billing != "paid" && delivery.route.harness != "remote-ssh"
        if delivery.route.isCovered || chosen { await deliver(delivery) } else { paid = delivery; asksPaid = true }
    }

    /// Dernière question arrêtée ou en échec avant ce message : « reprends la tâche coupée » la repose une fois.
    private func unanswered(before question: UUID, in id: UUID) -> UUID? {
        guard let conversation = conversations.first(where: { $0.id == id }),
              let end = conversation.messages.firstIndex(where: { $0.id == question }),
              let halted = conversation.messages[..<end].last(where: { $0.stopped || $0.problem }) else { return nil }
        return conversation.question(before: halted.id)?.id
    }

    /// Règles et route de la demande. Rien ne part ; nil : la cause est déjà dans le fil.
    private func propose(_ question: UUID, in id: UUID, step: String, project: PilotageProject, profile: String) async -> Delivery? {
        guard let conversation = conversations.first(where: { $0.id == id }),
              let request = conversation.messages.first(where: { $0.id == question })?.text else { return nil }
        // Suite native seulement si le fil appartient à la route attendue et précède la question.
        var thread = conversation.thread.flatMap { $0.harness == routes[step]?.harness && $0.route == routes[step]?.label ? $0 : nil }
        while true {
            let text = conversation.text(asking: question, after: thread?.last)
            let result = await RepriseCLI.run(["pilotage-propose", "--project-id", project.id, "--scope", "projet", "--step", step],
                                              input: ["text": text, "request": request], handle: handle)
            guard !Task.isCancelled else { return nil }
            guard result["status"] as? String == "ok", let proposal = result["proposal"] as? [String: Any],
                  let sha = result["sha256"] as? String else {
                notice(Self.failure(result), in: id, step: step, problem: true)
                return nil
            }
            if let rules = proposal["rules"] as? [String: Any], rules["role"] as? String == "refus" {
                if rules["secret"] as? Bool == true { removeSecret(question, in: id, inContext: rules["context"] as? Bool == true) }
                notice("Non envoyé. \(rules["reason"] as? String ?? "Une règle de Reprise l'interdit.")", in: id, problem: true)
                return nil
            }
            unchecked.remove(question)
            save()
            if let blocked = proposal["blocked"] as? [String: Any] {
                notice(blocked["message"] as? String ?? "Envoi impossible.", in: id, step: step, problem: true)
                return nil
            }
            guard let found = proposal["route"] as? [String: Any] else {
                notice("Aucune route pour ce type de demande : choisissez-en un autre dans le menu.", in: id, step: step, problem: true)
                return nil
            }
            let route = makeRoute(found)
            let instructions = proposal["instructions_sha256"] as? String
            if let known = thread, known.harness != route.harness || known.route != route.label || known.instructions != instructions {
                thread = nil
                continue
            }
            return Delivery(conversation: id, question: question, text: text, request: request, thread: thread?.id, sha: sha,
                            instructions: instructions, route: route, step: step, project: project, profile: profile,
                            tool: result["tool"] as? String, named: proposal["recipient"] is String, resumes: result["resumes"] as? Bool ?? false,
                            kind: result["kind"] as? String,
                            config: Self.configuration(result["config"] as? [String: Any], request: request, step: step))
        }
    }

    /// Retire du fil la question refusée, rendue à la saisie pour correction, et toute question jamais contrôlée.
    private func removeSecret(_ question: UUID, in id: UUID, inContext: Bool) {
        guard let messages = conversations.first(where: { $0.id == id })?.messages else { return }
        for message in messages where unchecked.contains(message.id) && !(inContext && message.id == question) {
            if message.id == question, draft.isEmpty { draft = message.text }
            update(message.id, in: id) { $0.text = PilotageConversation.removedSecret }
            unchecked.remove(message.id)
        }
    }

    /// La question est un calcul, Reprise le fait sans modèle. Rien d'autre qu'une
    /// opération n'est reconnu : la question ne peut pas contenir de secret et ne quitte pas l'app.
    private func calculate(_ question: UUID, in id: UUID, step: String) -> Bool {
        guard let request = conversations.first(where: { $0.id == id })?.messages.first(where: { $0.id == question })?.text,
              let calculation = PilotageCalculator.direct(request) else { return false }
        unchecked.remove(question)
        change(id) {
            $0.messages.append(PilotageMessage(role: .assistant, text: calculation.text, route: "Calculatrice de Reprise",
                                               billing: "free", step: step, local: true))
        }
        return true
    }

    /// Mode automatique : nil si le modèle local a répondu ou si l'envoi est arrêté ; sinon, pourquoi il passe la main.
    private func answerLocally(_ question: UUID, in id: UUID, kind: String?) async -> String? {
        guard let conversation = conversations.first(where: { $0.id == id }),
              let request = conversation.messages.first(where: { $0.id == question })?.text else { return nil }
        if kind == "projet" { return "Question sur le projet, que le modèle local ne voit pas : directement à ASI1" }
        let name = Self.harnessNames[Self.appleModel] ?? "Modèle local"
        let waiting = PilotageMessage(role: .assistant, text: "\(name) réfléchit…", route: name, billing: "free",
                                      harness: Self.appleModel, step: Self.auto, pending: true, started: begun)
        change(id) { $0.messages.append(waiting) }
        let clock = Date.now
        let outcome = await local.reply(to: conversation.text(asking: question, limit: LocalResponder.contextLimit), request: request, kind: kind)
        guard !Task.isCancelled else { return nil }
        guard case .answered(let answer) = outcome else {
            change(id) { $0.messages.removeAll { $0.id == waiting.id } }
            guard case .passed(let reason) = outcome else { return nil }
            return "\(name) essayé pendant \(max(1, Int(Date.now.timeIntervalSince(clock).rounded()))) s, puis la main à ASI1 : \(reason)"
        }
        update(waiting.id, in: id) {
            $0.pending = false
            $0.text = answer.text
            $0.calculations = answer.calculations.isEmpty ? nil : answer.calculations.map(\.text)
            $0.local = true
            $0.seconds = Self.elapsed($0)
        }
        return nil
    }

    private static let toolActivities = [
        "routes": "Reprise lit les routes…", "quotas": "Reprise lit les quotas…", "demandes": "Reprise lit les demandes…",
        "diagnostic": "Reprise contrôle les liaisons…", "tests": "Reprise lance les tests du projet…",
        "essai": "Reprise essaie la route…", "memoire": "Reprise cherche dans la mémoire du projet…",
        "issues": "Reprise lit les issues sur GitHub…",
    ]

    /// Outil de Reprise reconnu par ses règles (pilotage_tools.py). Un seul par question ; son résultat s'affiche
    /// tel quel et n'en déclenche aucun autre. false : rien trouvé, la question continue vers les modèles.
    private func use(_ tool: String, for delivery: Delivery) async -> Bool {
        let id = delivery.conversation
        let waiting = PilotageMessage(role: .assistant, text: Self.toolActivities[tool] ?? "Reprise cherche…", route: "Reprise",
                                      step: delivery.step, pending: true, started: begun)
        change(id) { $0.messages.append(waiting) }
        var args = ["pilotage-tool", "--tool", tool, "--project-id", delivery.project.id]
        if !delivery.profile.isEmpty { args += ["--profile", delivery.profile] }
        let result = await RepriseCLI.run(args, timeout: 2000, input: ["request": delivery.request], handle: handle)
        guard !Task.isCancelled else { return true }
        if result["status"] as? String == "none" {
            change(id) { $0.messages.removeAll { $0.id == waiting.id } }
            return false
        }
        guard result["status"] as? String == "ok", let text = result["text"] as? String else {
            fail(waiting.id, in: id, Self.failure(result))
            return true
        }
        update(waiting.id, in: id) {
            $0.pending = false
            $0.text = text
            $0.local = true
            $0.seconds = Self.elapsed($0)
        }
        return true
    }

    private func deliver(_ delivery: Delivery) async {
        let id = delivery.conversation
        let route = delivery.route
        let reply = PilotageMessage(role: .assistant, text: "\(route.label) répond…", route: route.label, billing: route.billing,
                                    harness: route.harness, step: delivery.step, pending: true, started: begun, instructions: delivery.instructions,
                                    handoff: delivery.handoff)
        change(id) { $0.messages.append(reply) }
        save()
        var args = ["pilotage-send", "--project-id", delivery.project.id, "--scope", "projet", "--step", delivery.step,
                    "--sha256", delivery.sha, "--profile", delivery.profile, "--message-id", reply.id.uuidString]
        if let thread = delivery.thread { args += ["--thread-id", thread] }
        let result = await RepriseCLI.run(args, timeout: 3600, input: ["text": delivery.text, "request": delivery.request], handle: handle) { activity in
            Task { @MainActor in self.show(activity, for: reply.id, in: id) }
        }
        guard !Task.isCancelled else { return }
        let outcome = result["send"] as? [String: Any] ?? ["status": "refused", "message": Self.failure(result)]
        guard outcome["status"] as? String == "sent", let receipt = outcome["receipt"] as? [String: Any],
              let key = receipt["request_key"] as? String else {
            fail(reply.id, in: id, (outcome["message"] as? String ?? "Envoi refusé.") + "\nRien n'a été renvoyé automatiquement.")
            return
        }
        await collect(reply.id, in: id, key: key, project: delivery.project, profile: delivery.profile)
    }

    /// Avancement du tour en cours (« exécute une commande… »), tant que la réponse n'est pas là.
    private func show(_ activity: String, for reply: UUID, in id: UUID) {
        guard !stopping else { return }
        update(reply, in: id) { if $0.pending { $0.text = "\($0.route) \(activity)…" } }
    }

    private static func elapsed(_ message: PilotageMessage) -> Int? {
        message.started.map { max(1, Int(Date.now.timeIntervalSince($0).rounded())) }
    }

    /// Attend la réponse (applications de bureau : réponse différée). `delegate-receipt --view answer`
    /// rend le texte à afficher ou une cause en clair ; le reçu brut n'arrive jamais dans le fil.
    private func collect(_ reply: UUID, in id: UUID, key: String, project: PilotageProject, profile: String) async {
        let args = ["delegate-receipt", "--profile", profile, "--project-root", project.root, "--request-key", key, "--view", "answer"]
        let begun = Date.now
        while !Task.isCancelled {
            let answer = await RepriseCLI.run(args, handle: handle)
            guard !Task.isCancelled else { return }
            let text = answer["text"] as? String ?? ""
            let message = answer["message"] as? String
            switch answer["state"] as? String {
            case "answered":
                update(reply, in: id) { $0.pending = false; $0.key = ""; $0.text = text; $0.seconds = Self.elapsed($0) }
                keepThread(answer["thread_id"] as? String, reply: reply, in: id)
                return
            case "needs_review":
                update(reply, in: id) { $0.pending = false; $0.key = ""; $0.text = "À relire : \(message ?? "réponse à vérifier.")\n\n" + text }
                return
            case "waiting":
                let waited = Date.now.timeIntervalSince(begun)
                let first = waited < 5
                update(reply, in: id) { $0.key = key }
                if first { save() }
                guard waited < 900 else {
                    update(reply, in: id) {
                        $0.pending = false
                        $0.problem = true
                        $0.text = "Toujours pas de réponse après 15 minutes. La demande continue : vérifiez-la plus tard ici ou dans Sessions."
                    }
                    return
                }
                update(reply, in: id) { $0.text = "En attente de la réponse…" }
                try? await Task.sleep(for: .seconds(5))
            default:
                fail(reply, in: id, Self.failure(answer))
                return
            }
        }
    }

    /// Suite native limitée à DSH : c'est la voie du mode automatique et sa session se reprend par identifiant.
    private func keepThread(_ thread: String?, reply: UUID, in id: UUID) {
        change(id) { conversation in
            guard let message = conversation.messages.first(where: { $0.id == reply }), message.harness == "dsh" else { return }
            conversation.thread = thread.map { PilotageThread(id: $0, harness: message.harness, route: message.route, last: reply,
                                                                     instructions: message.instructions) }
        }
    }

    private func fail(_ reply: UUID, in id: UUID, _ text: String) {
        update(reply, in: id) { $0.pending = false; $0.problem = true; $0.key = ""; $0.text = text }
        change(id) { $0.thread = nil }  // la prochaine demande repart avec le contexte complet
    }

    private func notice(_ text: String, in id: UUID, step: String = "", problem: Bool = false) {
        change(id) { $0.messages.append(PilotageMessage(role: .notice, text: text, step: step, problem: problem)) }
    }

    // MARK: Chargement

    func load() async {
        loading = true
        defer { loading = false }
        let list = await RepriseCLI.run(["project-list"])
        projects = (list["projects"] as? [[String: Any]] ?? []).map {
            PilotageProject(id: $0["id"] as? String ?? "", name: $0["name"] as? String ?? "", root: $0["root_path"] as? String ?? "")
        }
        if !projects.contains(where: { $0.id == projectID }) { projectID = projects.first?.id ?? "" }
        let found = await RepriseCLI.run(["delegate-profiles"])
        profile = (found["profiles"] as? [[String: Any]])?.first?["profile"] as? String ?? ""
        await loadProject()
    }

    func loadProject() async {
        setup = nil
        let id = projectID
        guard let project = projects.first(where: { $0.id == id }) else { setup = "Aucun projet suivi : ajoutez un dépôt dans « Projets »."; return }
        guard !profile.isEmpty else { setup = "Aucune intégration Reprise installée dans un profil Harness : installez-la depuis « Intégrations »."; return }
        let workflow = await RepriseCLI.run(["project-workflow-show", "--project-id", id])
        let list = ((workflow["workflow"] as? [String: Any])?["cycle_template"] as? [String: Any])?["steps"] as? [[String: Any]] ?? []
        let info = await RepriseCLI.run(["delegate-backends", "--profile", profile, "--project-root", project.root])
        guard id == projectID else { return }  // autre projet choisi entre-temps
        backends = info["backends"] as? [[String: Any]] ?? []
        steps = list.compactMap { item in
            (item["id"] as? String).map { PilotageStep(id: $0, name: item["name"] as? String ?? $0, roles: item["roles"] as? [String] ?? []) }
        }
        var found: [String: PilotageRoute] = [:]
        for step in [Self.auto] + steps.map(\.id) {
            let result = await RepriseCLI.run(["pilotage-propose", "--project-id", id, "--scope", "projet", "--step", step], input: ["text": "aperçu de route"])
            guard id == projectID else { return }
            if let proposal = result["proposal"] as? [String: Any], !(proposal["blocked"] is [String: Any]), let route = proposal["route"] as? [String: Any] {
                found[step] = makeRoute(route)
            }
        }
        routes = found
        if routes[step] == nil {
            step = routes[Self.auto] != nil ? Self.auto : steps.first { routes[$0.id] != nil }?.id ?? Self.auto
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

    // MARK: Types de demande

    /// Première étape du cycle qui requiert ce rôle et dispose d'une route.
    func step(for role: RepriseRole?) -> PilotageStep? {
        guard let role else { return nil }
        return steps.first { $0.roles.contains(role.rawValue) && routes[$0.id] != nil }
    }

    var currentStepName: String {
        if step == Self.auto { return "Automatique · modèle local, puis ASI1" }
        let name = steps.first { $0.id == step }?.name ?? "Type de demande"
        guard let route = routes[step] else { return name }
        return name + " · " + route.label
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

    static func failure(_ result: [String: Any]) -> String {
        (result["message"] as? String) ?? (result["error"] as? String) ?? "Échec sans message (\(result["status"] as? String ?? "inconnu"))."
    }
}
