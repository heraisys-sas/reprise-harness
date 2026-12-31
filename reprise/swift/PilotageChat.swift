import SwiftUI

// #469 (décision opérateur 12/12) : la rubrique « Pilotage » est un chat. Fil de messages,
// saisie en bas, réponse affichée dans le fil. L'itinéraire (étape → persona → route) vient de
// pilotage-propose ; l'envoi de pilotage-send (voie opérateur #441). Une route gratuite ou
// incluse part sans boîte de dialogue ; une route payante ou de coût inconnu demande toujours
// votre accord (#310). L'état vit dans PilotageModel : quitter la page n'arrête rien (#725).
// Le bandeau « Avancement » (#851) affiche l'étape (etape:) et la phase (phase:) des issues
// suivies ; un déplacement passe par le même chemin audité que le Kanban : proposition scellée
// puis application avec Touch ID liée au sha256 (#439, #445).

struct PilotageChatPage: View {
    @Bindable private var model = PilotageModel.shared
    @FocusState private var focused: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(spacing: 0) {
            PilotageHeader(model: model)
            PilotageAvancementView(projectID: model.projectID).id(model.projectID)
            Divider()
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 20) {
                        if model.messages.isEmpty {
                            PilotageWelcome { model.draft = $0; focused = true }
                        }
                        ForEach(model.messages) { message in
                            VStack { PilotageMessageView(message: message, isLast: message.id == model.messages.last?.id, model: model) }
                                .id(message.id)
                        }
                    }
                    .padding(24)
                    .frame(maxWidth: 860)
                    .frame(maxWidth: .infinity)
                }
                .defaultScrollAnchor(.bottom, for: .initialOffset)
                .onChange(of: model.messages.last) { old, last in
                    guard let last else { return }
                    withAnimation(reduceMotion || old == nil ? nil : .easeOut(duration: 0.2)) { proxy.scrollTo(last.id, anchor: .bottom) }
                }
            }
            if let other = model.answeringElsewhere {
                Button("Une réponse est en cours dans « \(other.title) »", systemImage: "ellipsis.bubble") { model.open(other) }
                    .buttonStyle(.borderless)
                    .controlSize(.small)
                    .padding(.vertical, 6)
            }
            PilotageComposerView(model: model, focused: $focused)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task { await model.load() }
        .onAppear { focused = true }
        .confirmationDialog("Envoyer sur une route payante ?", isPresented: $model.asksPaid, presenting: model.paid) { pending in
            Button("Envoyer une fois") { model.confirmPaid(pending) }
            Button("Annuler", role: .cancel) { model.cancelPaid() }
        } message: { pending in
            Text("La route « \(pending.route.label) » est \(PilotageModel.billingText(pending.route.billing).lowercased()). Elle n'est jamais choisie sans votre accord ; la demande partira une seule fois.")
        }
    }
}

/// Projet, type de demande (route et coût visibles) et conversations enregistrées.
struct PilotageHeader: View {
    @Bindable var model: PilotageModel
    @State private var confirmsDeletion = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 14) {
                if model.projects.count > 1 {
                    Picker("Projet", selection: $model.projectID) {
                        ForEach(model.projects) { Text($0.name).tag($0.id) }
                    }
                    .fixedSize()
                } else if let only = model.projects.first {
                    Label(only.name, systemImage: "folder").lineLimit(1).fixedSize().help("Projet suivi par Reprise")
                }
                stepMenu
                if let route = model.routes[model.step] {
                    StatusBadge(label: PilotageModel.billingText(route.billing), tone: PilotageModel.billingTone(route.billing), context: "Coût")
                }
                Spacer()
                conversationMenu
                Button("Nouvelle conversation", systemImage: "square.and.pencil", action: model.startNew)
                    .labelStyle(.iconOnly)
                    .help("Nouvelle conversation")
                    .disabled(model.messages.isEmpty)
            }
            if model.loading && model.routes.isEmpty {
                InlineStatus(busy: true, message: "Lecture des projets et des routes…")
            } else if let issue = model.setup ?? model.saveIssue {
                Label(issue, systemImage: "exclamationmark.triangle").font(.callout).foregroundStyle(.orange)
            }
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 12)
        .onChange(of: model.projectID) { Task { await model.loadProject() } }
        .confirmationDialog("Supprimer cette conversation ?", isPresented: $confirmsDeletion) {
            Button("Supprimer", role: .destructive, action: model.deleteCurrent)
        } message: {
            Text("Elle sera effacée de ce Mac. Cette action est définitive.")
        }
    }

    private var stepMenu: some View {
        Menu(model.currentStepName, systemImage: "arrow.triangle.branch") {
            Button("Automatique : modèle local, puis ASI1") { model.step = PilotageModel.auto }
                .disabled(model.routes[PilotageModel.auto] == nil)
            Divider()
            ForEach(model.steps) { step in
                Button(title(step)) { model.step = step.id }.disabled(model.routes[step.id] == nil)
            }
        }
        .fixedSize()
        .help("Calculs et outils de Reprise passent d'abord dans tous les modes. Automatique : le modèle local répond s'il suffit, sinon ASI1. Un type de demande fixe le rôle qui répond et donc la route.")
    }

    private var conversationMenu: some View {
        Menu("Conversations", systemImage: "clock.arrow.circlepath") {
            ForEach(model.recent.prefix(20)) { conversation in
                Button(conversation.title, systemImage: conversation.id == model.currentID ? "checkmark" : "bubble.left") { model.open(conversation) }
            }
            Divider()
            Button("Supprimer cette conversation…", systemImage: "trash", role: .destructive) { confirmsDeletion = true }
                .disabled(model.messages.isEmpty || model.busy)
        }
        .fixedSize()
        .disabled(model.recent.isEmpty)
        .help("Reprendre une conversation enregistrée sur ce Mac")
    }

    private func title(_ step: PilotageStep) -> String {
        guard let route = model.routes[step.id] else { return step.name + " (pas de route)" }
        return "\(step.name) : \(route.label), \(PilotageModel.billingText(route.billing).lowercased())"
    }
}

struct PilotageWelcome: View {
    let choose: (String) -> Void

    static let examples = ["Résume l'état du projet et les trois prochaines actions utiles.",
                           "Relis le README et propose une amélioration concrète.",
                           "Quels risques vois-tu dans les changements récents ?"]

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Que voulez-vous faire ?").font(.title2.bold())
            Text("Le modèle local répond d'abord ; si la question touche au projet ou le dépasse, ASI1 prend le relais. Une route payante demande toujours votre accord.")
                .foregroundStyle(.secondary)
            ForEach(Self.examples, id: \.self) { example in
                Button { choose(example) } label: {
                    Label(example, systemImage: "text.bubble").frame(maxWidth: .infinity, alignment: .leading)
                }
                .buttonStyle(.bordered)
            }
        }
        .padding(.top, 40)
    }
}
