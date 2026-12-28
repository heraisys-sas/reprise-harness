import SwiftUI

/// Un message du fil. La question est une bulle ; la réponse occupe la largeur, comme un texte à lire.
struct PilotageMessageView: View {
    let message: PilotageMessage
    let isLast: Bool
    let model: PilotageModel

    var body: some View {
        switch message.role {
        case .user:
            Text(message.text)
                .textSelection(.enabled)
                .padding(.horizontal, 14).padding(.vertical, 10)
                .foregroundStyle(.white)
                .background(Color.accentColor, in: .rect(cornerRadius: 16))
                .padding(.leading, 120)
                .frame(maxWidth: .infinity, alignment: .trailing)
                .accessibilityLabel("Vous : " + message.text)
        case .assistant:
            PilotageReplyView(message: message, isLast: isLast, model: model)
        case .notice:
            VStack(spacing: 8) {
                Label(message.text, systemImage: message.problem ? "exclamationmark.triangle" : "info.circle")
                    .foregroundStyle(message.problem ? Color.orange : Color.secondary)
                    .textSelection(.enabled)
                if isLast && !message.step.isEmpty {
                    PilotageRetryButton(message: message, model: model)
                }
            }
            .font(.callout)
            .frame(maxWidth: .infinity)
        }
    }
}

struct PilotageReplyView: View {
    let message: PilotageMessage
    let isLast: Bool
    let model: PilotageModel

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 6) {
                Label(message.route, systemImage: "sparkles").font(.caption.bold()).foregroundStyle(.secondary)
                if !message.billing.isEmpty {
                    StatusBadge(label: PilotageModel.billingText(message.billing), tone: PilotageModel.billingTone(message.billing), showsSymbol: false)
                }
                if let seconds = message.seconds, message.isExchange {
                    Text(Duration.seconds(seconds).formatted(.units(allowed: [.minutes, .seconds], width: .abbreviated)))
                        .font(.caption).foregroundStyle(.tertiary)
                        .accessibilityLabel("Répondu en \(seconds) secondes")
                }
            }
            if let handoff = message.handoff {
                Label(handoff, systemImage: "arrow.turn.down.right").font(.caption).foregroundStyle(.secondary)
            }
            if message.pending {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    InlineStatus(busy: true, message: message.text).lineLimit(2)
                    if let started = message.started {
                        Text(started, style: .timer).font(.callout.monospacedDigit()).foregroundStyle(.tertiary)
                    }
                }
                if let app = PilotageModel.linkedApp(message.harness) {
                    Button("Ouvrir \(app.name)") { NSWorkspace.shared.open(app.url) }
                        .controlSize(.small)
                        .help("Cette route passe par l'app \(app.name) : elle doit être ouverte pour répondre.")
                }
            } else if message.problem || message.stopped {
                Label(message.text, systemImage: message.stopped ? "stop.circle" : "exclamationmark.triangle")
                    .foregroundStyle(message.stopped ? Color.secondary : Color.orange)
                    .textSelection(.enabled)
            } else {
                PilotageMarkdownView(message.text)
                if let calculations = message.calculations {
                    VStack(alignment: .leading, spacing: 4) {
                        ForEach(Array(calculations.enumerated()), id: \.offset) { _, calculation in
                            Label(calculation, systemImage: "plus.forwardslash.minus").textSelection(.enabled)
                        }
                    }
                    .font(.callout.monospacedDigit())
                    .foregroundStyle(.secondary)
                    .accessibilityElement(children: .combine)
                    .accessibilityLabel("Calcul effectué par Reprise : " + calculations.joined(separator: " ; "))
                }
            }
            if isLast, !message.pending, let action = message.action {
                HStack(spacing: 10) {
                    Button(action.button) { model.apply(message.id) }.buttonStyle(.borderedProminent)
                    Button("Ne rien changer") { model.decline(message.id) }
                }
                .disabled(model.busy)
            }
            if !message.pending { actions }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var actions: some View {
        HStack(spacing: 14) {
            if message.isExchange { PilotageCopyButton(text: message.text, title: "Copier") }
            if isLast && !message.isExchange { PilotageRetryButton(message: message, model: model) }
            if isLast && message.local {
                Button("Demander à ASI1", systemImage: "arrow.up.forward.circle") { model.askASI1(message.id) }
                    .help("La réponse du modèle local ne suffit pas : envoyer la même demande à ASI1.")
            }
        }
        .buttonStyle(.borderless)
        .controlSize(.small)
        .disabled(model.busy)
    }
}

struct PilotageRetryButton: View {
    let message: PilotageMessage
    let model: PilotageModel

    var body: some View {
        Button(message.key.isEmpty ? "Réessayer" : "Vérifier la réponse", systemImage: "arrow.clockwise") { model.retry(message.id) }
            .buttonStyle(.borderless)
            .controlSize(.small)
            .disabled(model.busy)
            .help(message.key.isEmpty ? "Renvoyer la même question" : "Relire la réponse sans renvoyer la question")
    }
}
