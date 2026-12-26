import SwiftUI

/// Fiche proposée par « Préciser » (#520, ex-Pilote Apple) : objectif, critères, contraintes, type de demande.
struct PilotageRequestCard: View {
    let request: StructuredRequest
    let stepName: String?
    let ignore: () -> Void
    let sendDraft: () -> Void
    let edit: () -> Void
    let sendCard: () -> Void

    private var role: RepriseRole? { RepriseRole(rawValue: request.role.rawValue) }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Label(request.titre, systemImage: "wand.and.stars").font(.headline)
                Spacer()
                Button("Ignorer", action: ignore)
                Button("Envoyer tel quel", action: sendDraft)
                Button("Modifier la fiche", action: edit).disabled(role == .refus)
                Button("Envoyer la fiche", action: sendCard).buttonStyle(.borderedProminent).disabled(role == .refus)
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
                    StatusBadge(label: "Type proposé : " + (stepName ?? role?.label ?? request.role.rawValue), tone: .neutral, showsSymbol: false)
                    Text(request.raison).font(.caption).foregroundStyle(.secondary)
                }
                if role == .operateur { StatusBadge(label: "engage l'opérateur", tone: .attention) }
            }
        }
        .padding(12)
        .background(.quaternary.opacity(0.35), in: .rect(cornerRadius: 12))
    }
}

/// « Déjà traité ? » : question directe, nombre de notes, et la plus proche lisible sans déplier.
struct PilotageRecallView: View {
    let notes: [String]
    let hide: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline) {
                Label(notes.count == 1 ? "Déjà traité ? Une note du projet parle de ce sujet"
                                       : "Déjà traité ? \(notes.count) notes du projet parlent de ce sujet",
                      systemImage: "exclamationmark.bubble.fill")
                    .font(.callout.bold())
                    .foregroundStyle(StatusTone.attention.color)
                Spacer()
                Button("Masquer", action: hide).buttonStyle(.borderless).controlSize(.small)
            }
            Text("« " + (notes.first ?? "") + " »").font(.callout).lineLimit(3).textSelection(.enabled)
            if notes.count > 1 {
                DisclosureGroup("Voir les \(notes.count - 1) autres") {
                    ForEach(notes.indices.dropFirst(), id: \.self) { index in
                        Text("« " + notes[index] + " »").font(.callout).textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                .font(.callout)
            }
            Text("Relisez-la avant d'envoyer : la demande a peut-être déjà une réponse.").font(.caption).foregroundStyle(.secondary)
        }
        .padding(10)
        .background(StatusTone.attention.color.opacity(0.10), in: .rect(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(StatusTone.attention.color.opacity(0.35)))
        .accessibilityElement(children: .contain)
    }
}
