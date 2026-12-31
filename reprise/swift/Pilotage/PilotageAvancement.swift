import SwiftUI

// #851 : bandeau « Avancement » de Pilotage. Lecture du tableau des issues (project-kanban,
// lecture auditée) pour afficher l'étape et la phase de chaque issue suivie ; déplacement par
// le même chemin audité que le Kanban (#439) : proposition de project-kanban-move, puis
// application avec Touch ID / mot de passe macOS liée au sha256 (#445). Rien n'est écrit hors
// de ce chemin ; un refus est nommé et rien ne repart sans un nouveau clic.

struct PilotageAvancementView: View {
    let projectID: String
    @State private var board: [String: Any]?
    @State private var loading = false
    @State private var loadError: String?
    @State private var move: [String: Any]?
    @State private var moveError: String?
    @State private var applying = false
    @State private var copied = false
    @State private var applied: String?
    @State private var expanded = false

    var body: some View {
        Group {
            if !projectID.isEmpty {
                DisclosureGroup(isExpanded: $expanded) {
                    content.padding(.top, 8).padding(.bottom, 4)
                } label: {
                    Label("Avancement des étapes", systemImage: "checklist")
                }
                .padding(.horizontal, 24)
                .padding(.vertical, 6)
                .onChange(of: expanded) { _, isExpanded in
                    if isExpanded, board == nil, !loading, loadError == nil { load() }
                }
            }
        }
    }

    @ViewBuilder private var content: some View {
        if loading {
            InlineStatus(busy: true, message: "Lecture du tableau des issues (lecture seule)…")
        } else if let loadError {
            FailureNote(message: loadError, retry: load)
        } else if let board {
            if let applied { Label(applied, systemImage: "checkmark.circle").foregroundStyle(StatusTone.ok.color) }
            if let move { proposalView(move) }
            if let moveError { FailureNote(message: moveError) }
            boardSummary(board)
        }
    }

    @ViewBuilder private func boardSummary(_ board: [String: Any]) -> some View {
        let columns = board["columns"] as? [[String: Any]] ?? []
        let total = columns.reduce(0) { $0 + (($1["cards"] as? [Any] ?? []).count) }
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text(total == 0 ? "Aucune issue ouverte rangée par étape (label etape:)."
                                 : "\(total) issue(s) ouverte(s), par étape du cycle :")
                    .font(.callout).foregroundStyle(.secondary)
                Spacer()
                Button("Actualiser", action: load).controlSize(.small)
            }
            ForEach(columns.indices, id: \.self) { index in
                let column = columns[index]
                let cards = column["cards"] as? [[String: Any]] ?? []
                if !cards.isEmpty {
                    VStack(alignment: .leading, spacing: 4) {
                        HStack {
                            Text(column["name"] as? String ?? "").font(.headline)
                            Text("\(cards.count)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                        }
                        ForEach(cards.indices, id: \.self) { cardIndex in
                            cardRow(cards[cardIndex], stepID: column["id"] as? String ?? "", columns: columns)
                        }
                    }
                }
            }
            if board["truncated"] as? Bool == true {
                Label("Plus de 500 issues : la liste est tronquée.", systemImage: "scissors").font(.caption).foregroundStyle(.orange)
            }
        }
    }

    private func cardRow(_ card: [String: Any], stepID: String, columns: [[String: Any]]) -> some View {
        let number = card["number"] as? Int ?? 0
        let others = columns.filter { ($0["id"] as? String) != stepID && ($0["id"] as? String) != "non-classe" }
        return HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text("#\(number)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
            Text(card["title"] as? String ?? "").font(.callout).lineLimit(2)
            if let phase = card["phase"] as? String {
                StatusBadge(label: "phase " + phase, tone: .neutral, showsSymbol: false)
            }
            Spacer()
            Menu("Faire avancer…") {
                ForEach(others.indices, id: \.self) { index in
                    let column = others[index]
                    Button(column["name"] as? String ?? "") { propose(number, to: column["id"] as? String ?? "") }
                }
            }
            .menuStyle(.borderlessButton).fixedSize().font(.caption)
            .accessibilityLabel("Faire avancer l'issue \(number) vers une autre étape")
        }
    }

    @ViewBuilder private func proposalView(_ move: [String: Any]) -> some View {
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
                    Text("« Appliquer » demande votre Touch ID ou votre mot de passe macOS : rien n'est écrit sans cette confirmation, et la proposition est refusée si l'issue a changé entre-temps. Sans Touch ID, copiez la commande et collez-la dans Terminal.")
                        .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    HStack {
                        Button(applying ? "Confirmation…" : "Appliquer (Touch ID)") { apply(move) }
                            .buttonStyle(.borderedProminent).disabled(applying)
                        Button(copied ? "Commande copiée" : "Copier la commande Terminal") { copy(move) }
                        Button("Annuler") { self.move = nil }
                    }
                }
            }
        }
    }

    private func load() {
        guard !projectID.isEmpty else { return }
        loading = true
        loadError = nil
        Task {
            let result = await RepriseCLI.run(["project-kanban", "--project-id", projectID], timeout: 120)
            loading = false
            if result["status"] as? String == "ok" {
                board = result
            } else {
                loadError = PilotageModel.failure(result)
            }
        }
    }

    private func propose(_ number: Int, to target: String) {
        move = nil
        moveError = nil
        copied = false
        applied = nil
        Task {
            let result = await RepriseCLI.run(["project-kanban-move", "--project-id", projectID, "--issue", String(number),
                                               "--field", "etape", "--to", target])
            if result["status"] as? String == "ok" {
                var proposal = result
                proposal["target"] = target
                move = proposal
            } else {
                // Refus nommé, aucune nouvelle tentative : l'opérateur relance s'il le veut.
                moveError = PilotageModel.failure(result)
            }
        }
    }

    private func apply(_ move: [String: Any]) {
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
                applied = "Issue #\(number) déplacée vers « \(target) »."
                load()
            } else if result["code"] as? String == "cancelled" {
                moveError = "Confirmation annulée : rien n'a été écrit."
            } else {
                moveError = PilotageModel.failure(result)
            }
        }
    }

    private func copy(_ move: [String: Any]) {
        let line = RepriseCLI.commandLine(["project-kanban-move", "--project-id", projectID,
                                           "--issue", String(move["number"] as? Int ?? 0),
                                           "--field", move["field"] as? String ?? "etape", "--to", move["target"] as? String ?? "",
                                           "--sha256", move["sha256"] as? String ?? ""])
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(line, forType: .string)
        copied = true
    }
}
