import SwiftUI

/// #576 (demande opérateur 17/12) : gabarit commun des fiches connecteurs, tiré de la fiche
/// Antigravity (#542). Volontairement mince : la rangée « Preuve » et la barre d'actions ;
/// cible, options, plan et diagnostic restent propres à chaque connecteur, dans cet ordre :
/// Preuve · cible · options · plan exact + accord · diagnostic · actions.
struct ProofBadge {
    var label: String
    var tone: StatusTone
    static let unknown = ProofBadge(label: "Inconnu", tone: .neutral)
    static let unobserved = ProofBadge(label: "Chargement non observé", tone: .neutral)
}

/// Quatre niveaux de preuve, toujours dans le même ordre : disponible, configuré,
/// chargé par le client, vérifié. Chaque badge annonce son connecteur à VoiceOver.
struct ConnectorProofRow: View {
    var connector: String
    var available: ProofBadge
    var configured: ProofBadge
    var loaded: ProofBadge
    var verified: ProofBadge
    var body: some View {
        Grid(alignment: .leading, horizontalSpacing: 8, verticalSpacing: 6) {
            GridRow {
                Text("Preuve").font(.caption.weight(.medium)).foregroundStyle(.secondary).fixedSize()
                HStack(spacing: 6) {
                    StatusBadge(label: available.label, tone: available.tone, context: connector + " disponible")
                    StatusBadge(label: configured.label, tone: configured.tone, context: connector + " configuré")
                    StatusBadge(label: loaded.label, tone: loaded.tone, context: "Chargement " + connector)
                    StatusBadge(label: verified.label, tone: verified.tone, context: "Vérification " + connector)
                }
            }
        }
    }
}

/// Barre d'actions commune : Vérifier · Installer ou mettre à jour… · Retirer… · actions propres.
struct ConnectorActions<Extra: View>: View {
    var verify: () -> Void
    var install: () -> Void
    var remove: (() -> Void)?
    var installDisabled = false
    var removeDisabled = false
    @ViewBuilder var extra: Extra
    var body: some View {
        HStack(spacing: 10) {
            Button(action: verify) { Label("Vérifier", systemImage: "checkmark.seal") }
            Button("Installer ou mettre à jour…", action: install).disabled(installDisabled)
            if let remove { Button("Retirer…", action: remove).disabled(removeDisabled) }
            extra
            Spacer()
        }
    }
}

extension ConnectorActions where Extra == EmptyView {
    init(verify: @escaping () -> Void, install: @escaping () -> Void, remove: (() -> Void)? = nil,
         installDisabled: Bool = false, removeDisabled: Bool = false) {
        self.init(verify: verify, install: install, remove: remove, installDisabled: installDisabled,
                  removeDisabled: removeDisabled) { EmptyView() }
    }
}
