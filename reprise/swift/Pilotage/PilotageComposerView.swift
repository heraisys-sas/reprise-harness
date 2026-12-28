import SwiftUI

/// Saisie du chat, commandes « / », « Préciser » et « Déjà traité ? » (modèle local : rien ne sort du Mac).
struct PilotageComposerView: View {
    @Bindable var model: PilotageModel
    var focused: FocusState<Bool>.Binding
    @AppStorage("pilotageRefine") private var refineBeforeSend = false
    @State private var card: StructuredRequest?
    @State private var refining = false
    @State private var refineNote: String?
    @State private var recall: [String] = []
    @State private var recallNote: String?
    @State private var accepted = ""  // texte issu d'une fiche : ne se reprécise pas

    static let structurer = RequestStructurer()

    struct SlashCommand: Hashable { var name: String; var help: String }
    static let commands = [
        SlashCommand(name: "/préciser", help: "reformule la demande en fiche avec le modèle local"),
        SlashCommand(name: "/mémoire", help: "vérifie si le projet a déjà traité ce sujet"),
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let card {
                PilotageRequestCard(request: card, stepName: model.step(for: RepriseRole(rawValue: card.role.rawValue))?.name,
                                    ignore: { self.card = nil },
                                    sendDraft: { accepted = trimmed; self.card = nil; send() },
                                    edit: { use(card) },
                                    sendCard: { use(card); send() })
            }
            if let refineNote { InlineStatus(busy: false, message: refineNote) }
            if let recallNote {
                InlineStatus(busy: false, message: recallNote)
            } else if !recall.isEmpty {
                PilotageRecallView(notes: recall) { recall = [] }
            }
            HStack(alignment: .bottom, spacing: 10) {
                TextField("Écrivez votre demande…", text: $model.draft, axis: .vertical)
                    .textFieldStyle(.plain)
                    .lineLimit(1...8)
                    .focused(focused)
                    .onSubmit(send)
                    .padding(.horizontal, 12).padding(.vertical, 10)
                    .background(.quaternary.opacity(0.5), in: .rect(cornerRadius: 14))
                    .accessibilityLabel("Votre demande")
                if model.busy {
                    Button("Arrêter la réponse", systemImage: "stop.circle.fill", action: model.stop)
                        .labelStyle(.iconOnly)
                        .font(.title)
                        .buttonStyle(.plain)
                        .disabled(model.stopping)
                        .keyboardShortcut(".", modifiers: .command)
                        .help("Arrêter la réponse (⌘ .)")
                } else {
                    Button("Envoyer", systemImage: "arrow.up.circle.fill", action: send)
                        .labelStyle(.iconOnly)
                        .font(.title)
                        .buttonStyle(.plain)
                        .foregroundStyle(model.canSend ? Color.accentColor : Color.secondary)
                        .disabled(!model.canSend)
                        .help("Envoyer (Entrée)")
                }
            }
            if model.draft.hasPrefix("/") && !model.draft.contains(" ") { slashHelp }
            HStack(spacing: 12) {
                Toggle("Préciser avant l'envoi", isOn: $refineBeforeSend)
                    .toggleStyle(.checkbox)
                    .help("Avant l'envoi, le modèle Apple local reformule la demande en fiche (objectif, critères, contraintes) et choisit le type de demande. Gratuit ; rien ne sort du Mac.")
                if refining { InlineStatus(busy: true, message: "Précision…") }
                if model.stopping { InlineStatus(busy: true, message: "Arrêt en cours…") }
                Spacer()
                Text("Entrée pour envoyer, ⌥ Entrée pour aller à la ligne, / pour les commandes")
                    .font(.caption).foregroundStyle(.tertiary)
            }
            .controlSize(.small)
        }
        .padding(.horizontal, 24).padding(.vertical, 12)
        .background(.bar)
        // « Déjà traité ? » automatique : après une pause de frappe, sans bouton ni bruit si la mémoire est fermée.
        .task(id: model.draft) {
            recallNote = nil
            try? await Task.sleep(for: .seconds(1.2))
            guard !Task.isCancelled else { return }
            await lookup(silent: true)
        }
    }

    private var slashHelp: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(Self.commands, id: \.self) { command in
                Button { model.draft = command.name + " " } label: {
                    HStack { Text(command.name).font(.callout.monospaced()); Text(command.help).font(.callout).foregroundStyle(.secondary) }
                }
                .buttonStyle(.plain)
            }
        }
        .padding(10)
        .background(.quaternary.opacity(0.35), in: .rect(cornerRadius: 10))
    }

    private var trimmed: String { model.draft.trimmingCharacters(in: .whitespacesAndNewlines) }

    private func send() {
        let text = trimmed
        if runSlash(text) { return }
        if refineBeforeSend && text != accepted && card == nil && !text.isEmpty { refine(); return }
        guard model.canSend else { return }
        accepted = ""
        model.send()
    }

    /// Commandes « / » du champ unique ; true si le texte en était une.
    private func runSlash(_ text: String) -> Bool {
        guard text.hasPrefix("/") else { return false }
        let parts = text.split(separator: " ", maxSplits: 1).map(String.init)
        let rest = parts.count > 1 ? parts[1].trimmingCharacters(in: .whitespacesAndNewlines) : ""
        switch parts[0].folding(options: .diacriticInsensitive, locale: nil).lowercased() {
        case "/preciser":
            guard !rest.isEmpty else { refineNote = "Écrivez la demande après /préciser."; return true }
            model.draft = rest
            refine()
        case "/memoire":
            guard !rest.isEmpty else { recallNote = "Écrivez le sujet après /mémoire."; return true }
            model.draft = rest
            Task { await lookup() }
        default:
            refineNote = "Commande inconnue : " + parts[0] + ". Commandes : " + Self.commands.map(\.name).joined(separator: ", ")
        }
        return true
    }

    private func refine() {
        let text = trimmed
        guard !text.isEmpty else { return }
        refining = true
        refineNote = nil
        card = nil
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
        model.draft = lines.joined(separator: "\n")
        accepted = model.draft
        if model.step != PilotageModel.auto, let step = model.step(for: RepriseRole(rawValue: request.role.rawValue)) { model.step = step.id }
        card = nil
        focused.wrappedValue = true
    }

    /// silent : appel automatique pendant la frappe ; rien n'est affiché si la mémoire est fermée ou vide.
    private func lookup(silent: Bool = false) async {
        let text = trimmed
        guard !model.projectID.isEmpty, !text.hasPrefix("/"), text.split(separator: " ").filter({ $0.count >= 5 }).count >= (silent ? 2 : 1) else {
            if silent { recall = [] }
            return
        }
        if !silent { recall = []; recallNote = "Recherche dans la mémoire du projet…" }
        let result = await RepriseCLI.run(["memory-recall", "--project-id", model.projectID], input: ["text": text])
        guard text == trimmed else { return }  // la demande a changé ou est partie
        if result["status"] as? String == "ok" {
            recall = (result["facts"] as? [[String: Any]] ?? []).compactMap { $0["text"] as? String }
            recallNote = !silent && recall.isEmpty ? "Pas encore traité : aucune note du projet sur ce sujet." : nil
        } else if !silent {
            recallNote = "Mémoire du projet indisponible : " + PilotageModel.failure(result)
        }
    }
}
