import SwiftUI
import AppKit

/// #317 : gestion des acteurs et jetons GitHub (section « Reprise · ce Mac »).
/// Le secret `rgh_…` ne transite jamais par Swift : la CLI Python l'écrit en 0600
/// après confirmation Touch ID / mot de passe macOS (`Presence.swift`) dans le même processus.
struct GhActorRow: Identifiable, Hashable {
    var id: String { actor }
    let actor: String
    let harness: String
    let tokenId: String?
    let activeCount: Int
    let state: String
    let tokenFile: String?
    let createdAt: Double?
    let revokedAt: Double?
    let accessModes: [String]
    let mcpCapable: Bool
    let note: String?
}

struct GhActorPreset: Identifiable, Hashable {
    var id: String { actor }
    let actor: String
    let harness: String
    let accessModes: [String]
    let mcpCapable: Bool
    let note: String?
}

enum TokenStatusDisplay {
    static func badge(_ state: String) -> (label: String, tone: StatusTone) {
        switch state {
        case "active": return ("Jeton actif", .ok)
        case "revoked": return ("Révoqué", .neutral)
        case "file_missing": return ("Fichier manquant", .problem)
        case "bad_permissions": return ("Permissions incorrectes", .problem)
        case "unknown_token": return ("Jeton inconnu", .problem)
        default: return ("Aucun jeton", .neutral)
        }
    }

    static func canRevoke(_ row: GhActorRow) -> Bool {
        row.activeCount > 0 || row.state == "active" || row.state == "file_missing" || row.state == "bad_permissions"
    }

    static func accessLabel(_ row: GhActorRow) -> String {
        if !row.mcpCapable { return "Sans MCP" }
        return row.accessModes.joined(separator: " / ")
    }

    static func dateLabel(_ timestamp: Double?) -> String {
        guard let timestamp else { return "—" }
        return Date(timeIntervalSince1970: timestamp).formatted(date: .abbreviated, time: .shortened)
    }

    static func presenceMessage(code: String?, fallback: String?) -> String {
        switch code {
        case "cancelled": return "Confirmation annulée. Rien n’a été modifié."
        case "refused": return "Authentification refusée. Rien n’a été modifié."
        case "unavailable": return "Authentification macOS indisponible. Rien n’a été modifié."
        case "helper_absent": return "Composant de confirmation introuvable. Réinstallez Reprise. Rien n’a été modifié."
        default: return fallback ?? "Opération refusée. Rien n’a été modifié."
        }
    }
}

extension App {
    func loadGhActors() {
        guard stateReady, !ghActorsBusy else { return }
        ghActorsBusy = true
        DispatchQueue.global(qos: .userInitiated).async {
            let result = RepriseProcess.runJSON(
                python: self.python,
                script: self.root.appendingPathComponent("reprise"),
                bundled: self.usesBundledRuntime,
                args: ["gh", "actors", "status", "--json"],
                timeout: 20,
                acceptNonZeroJSON: true
            )
            DispatchQueue.main.async {
                self.ghActorsBusy = false
                guard let result, result["status"] as? String == "ok" else {
                    self.ghActorsError = "État des jetons inconnu."
                    self.ghActorsLoaded = false
                    return
                }
                self.ghActorsError = nil
                self.ghActorsLoaded = true
                let rawActors = result["actors"] as? [[String: Any]] ?? []
                self.ghActors = rawActors.compactMap { item in
                    guard let actor = item["actor"] as? String else { return nil }
                    return GhActorRow(
                        actor: actor,
                        harness: item["harness"] as? String ?? actor,
                        tokenId: item["token_id"] as? String,
                        activeCount: item["active_count"] as? Int ?? 0,
                        state: item["state"] as? String ?? "absent",
                        tokenFile: item["token_file"] as? String,
                        createdAt: item["created_at"] as? Double,
                        revokedAt: item["revoked_at"] as? Double,
                        accessModes: item["access_modes"] as? [String] ?? [],
                        mcpCapable: item["mcp_capable"] as? Bool ?? true,
                        note: item["note"] as? String
                    )
                }
                let rawPresets = result["presets"] as? [[String: Any]] ?? []
                self.ghActorPresets = rawPresets.compactMap { item in
                    guard let actor = item["actor"] as? String else { return nil }
                    return GhActorPreset(
                        actor: actor,
                        harness: item["harness"] as? String ?? actor,
                        accessModes: item["access_modes"] as? [String] ?? [],
                        mcpCapable: item["mcp_capable"] as? Bool ?? true,
                        note: item["note"] as? String
                    )
                }
            }
        }
    }

    func issueGhActor(actor: String, harness: String, replace: Bool, completion: @escaping (Bool, String) -> Void) {
        guard stateReady, !ghActorsBusy else { return }
        ghActorsBusy = true
        ghActorsMessage = ""
        var args = ["gh", "actors", "issue-managed", "--actor", actor, "--presence", "--json"]
        if !harness.isEmpty { args += ["--harness", harness] }
        if replace { args.append("--replace") }
        DispatchQueue.global(qos: .userInitiated).async {
            let result = RepriseProcess.runJSON(
                python: self.python,
                script: self.root.appendingPathComponent("reprise"),
                bundled: self.usesBundledRuntime,
                args: args,
                timeout: 180,
                acceptNonZeroJSON: true
            )
            DispatchQueue.main.async {
                self.ghActorsBusy = false
                let ok = result?["status"] as? String == "ok"
                let message: String
                if ok {
                    let tokenId = result?["token_id"] as? String ?? ""
                    message = replace
                        ? "Jeton remplacé pour \(actor) (identifiant \(tokenId))."
                        : "Jeton émis pour \(actor) (identifiant \(tokenId))."
                    self.ghActorsMessageTone = .ok
                } else if let result {
                    message = TokenStatusDisplay.presenceMessage(
                        code: result["code"] as? String,
                        fallback: result["message"] as? String
                    )
                    self.ghActorsMessageTone = .problem
                } else {
                    message = "Résultat inconnu. Actualisez la liste pour vérifier l’état réel."
                    self.ghActorsMessageTone = .attention
                }
                self.ghActorsMessage = message
                AccessibilityNotification.Announcement(message).post()
                self.loadGhActors()
                completion(ok, message)
            }
        }
    }

    func revokeGhActor(actor: String, tokenId: String? = nil) {
        guard stateReady, !ghActorsBusy else { return }
        ghActorsBusy = true
        ghActorsMessage = ""
        var args = ["gh", "actors", "revoke", "--actor", actor, "--presence", "--json"]
        if let tokenId, !tokenId.isEmpty { args += ["--token-id", tokenId] }
        DispatchQueue.global(qos: .userInitiated).async {
            let result = RepriseProcess.runJSON(
                python: self.python,
                script: self.root.appendingPathComponent("reprise"),
                bundled: self.usesBundledRuntime,
                args: args,
                timeout: 180,
                acceptNonZeroJSON: true
            )
            DispatchQueue.main.async {
                self.ghActorsBusy = false
                let message: String
                if result?["status"] as? String == "ok" {
                    let count = result?["revoked"] as? Int ?? 0
                    message = count > 0
                        ? "Jeton révoqué pour \(actor) (\(count))."
                        : "Aucun jeton actif à révoquer pour \(actor)."
                    self.ghActorsMessageTone = .ok
                } else if let result {
                    message = TokenStatusDisplay.presenceMessage(
                        code: result["code"] as? String,
                        fallback: result["message"] as? String
                    )
                    self.ghActorsMessageTone = .problem
                } else {
                    message = "Résultat inconnu. Actualisez la liste pour vérifier l’état réel."
                    self.ghActorsMessageTone = .attention
                }
                self.ghActorsMessage = message
                AccessibilityNotification.Announcement(message).post()
                self.loadGhActors()
            }
        }
    }
}

struct TokensPage: View {
    @ObservedObject var app: App
    @State private var selection: String?
    @State private var addSheet = false
    @State private var replaceCandidate: GhActorRow?
    @State private var revokeCandidate: GhActorRow?
    @FocusState private var tableFocused: Bool

    private var rows: [GhActorRow] { app.ghActors }
    private var selected: GhActorRow? { rows.first { $0.id == selection } }
    private var activeCount: Int { rows.filter { $0.state == "active" }.count }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Jetons & accès").font(.largeTitle.weight(.bold)).id("cfg-tokens")
                    Text("Qui peut utiliser GitHub depuis ce Mac, et avec quel jeton.")
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Button { app.loadGhActors() } label: { Label("Actualiser", systemImage: "arrow.clockwise") }
                    .disabled(app.ghActorsBusy)
                Button { addSheet = true } label: { Label("Ajouter un acteur…", systemImage: "plus") }
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut("n", modifiers: .command)
                    .disabled(app.ghActorsBusy)
            }

            SettingsBanner(
                ok: true,
                title: "Secret protégé",
                detail: "Le secret n’est jamais affiché ni copié. Seuls l’identifiant, l’état et les dates sont visibles."
            )

            if !app.ghActorsMessage.isEmpty {
                SettingsBanner(
                    ok: app.ghActorsMessageTone == .ok,
                    title: app.ghActorsMessageTone == .ok ? "Opération terminée" : "Action non appliquée",
                    detail: app.ghActorsMessage
                )
            }

            if let error = app.ghActorsError {
                SettingsCard(title: error, summary: "Impossible de lire le registre des jetons GitHub.", status: "Erreur", ok: false) {
                    Button("Réessayer") { app.loadGhActors() }.disabled(app.ghActorsBusy)
                }
            } else {
                ActorsSection(
                    rows: rows,
                    activeCount: activeCount,
                    loaded: app.ghActorsLoaded,
                    busy: app.ghActorsBusy,
                    selection: $selection,
                    tableFocused: $tableFocused,
                    onAdd: { addSheet = true },
                    onReplace: { replaceCandidate = $0 },
                    onRevoke: { revokeCandidate = $0 }
                )
            }
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .onAppear {
            app.loadGhActors()
            tableFocused = true
        }
        .onChange(of: app.lastRefresh) { _, _ in app.loadGhActors() }
        .sheet(isPresented: $addSheet) {
            AddActorSheet(app: app, presets: app.ghActorPresets) {
                addSheet = false
            }
        }
        .confirmationDialog(
            "Remplacer le jeton de \(replaceCandidate?.actor ?? "l’acteur") ?",
            isPresented: Binding(get: { replaceCandidate != nil }, set: { if !$0 { replaceCandidate = nil } }),
            titleVisibility: .visible,
            presenting: replaceCandidate
        ) { row in
            Button("Remplacer avec Touch ID") {
                app.issueGhActor(actor: row.actor, harness: row.harness, replace: true) { _, _ in }
            }
            Button("Annuler", role: .cancel) {}
        } message: { row in
            Text("Un nouveau jeton sera émis puis l’ancien révoqué de façon atomique pour \(row.actor). macOS demandera votre confirmation (Touch ID ou mot de passe).")
        }
        .confirmationDialog(
            "Révoquer le jeton de \(revokeCandidate?.actor ?? "l’acteur") ?",
            isPresented: Binding(get: { revokeCandidate != nil }, set: { if !$0 { revokeCandidate = nil } }),
            titleVisibility: .visible,
            presenting: revokeCandidate
        ) { row in
            Button("Révoquer le jeton de \(row.actor)", role: .destructive) {
                app.revokeGhActor(actor: row.actor, tokenId: nil)
            }
            Button("Annuler", role: .cancel) {}
        } message: { _ in
            Text("Cette action est définitive. macOS demandera votre confirmation (Touch ID ou mot de passe).")
        }
    }
}

/// Isolé pour pouvoir introduire un sélecteur « Jetons | Règles » dès la première règle par harness.
private struct ActorsSection: View {
    let rows: [GhActorRow]
    let activeCount: Int
    let loaded: Bool
    let busy: Bool
    @Binding var selection: String?
    var tableFocused: FocusState<Bool>.Binding
    let onAdd: () -> Void
    let onReplace: (GhActorRow) -> Void
    let onRevoke: (GhActorRow) -> Void

    private var selected: GhActorRow? { rows.first { $0.id == selection } }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if loaded {
                Text(rows.isEmpty
                     ? "0 acteur enregistré"
                     : "\(rows.count) acteur(s) · \(activeCount) jeton(s) actif(s)")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            if loaded && rows.isEmpty {
                SettingsCard(
                    title: "Aucun acteur GitHub",
                    summary: "Aucun acteur GitHub. Ajoutez-en un pour lui émettre un jeton.",
                    status: "Vide",
                    ok: true
                ) {
                    Button("Ajouter un acteur…", action: onAdd)
                        .disabled(busy)
                }
            } else {
                Table(rows, selection: $selection) {
                    TableColumn("État") { row in
                        let badge = TokenStatusDisplay.badge(row.state)
                        StatusBadge(label: badge.label, tone: badge.tone, context: row.actor)
                    }.width(min: 130, ideal: 155)
                    TableColumn("Acteur") { row in
                        Text(row.actor).font(.callout.weight(.semibold))
                    }.width(min: 130, ideal: 180)
                    TableColumn("Harness") { row in
                        Text(row.harness).font(.caption).foregroundStyle(.secondary)
                    }.width(min: 90, ideal: 130)
                    TableColumn("Identifiant") { row in
                        Text(row.tokenId ?? "—").font(.caption.monospaced())
                    }.width(min: 110, ideal: 150)
                    TableColumn("Accès") { row in
                        if !row.mcpCapable {
                            StatusBadge(label: "Sans MCP", tone: .attention, context: row.actor)
                        } else {
                            Text(TokenStatusDisplay.accessLabel(row)).font(.caption).foregroundStyle(.secondary)
                        }
                    }.width(min: 95, ideal: 130)
                    TableColumn("Date") { row in
                        Text(TokenStatusDisplay.dateLabel(row.revokedAt ?? row.createdAt))
                            .font(.caption).foregroundStyle(.secondary)
                    }.width(min: 120, ideal: 155)
                }
                .focused(tableFocused)
                .contextMenu(forSelectionType: String.self) { ids in
                    if let id = ids.first, let row = rows.first(where: { $0.id == id }) {
                        Button("Remplacer le jeton de \(row.actor)…") { onReplace(row) }
                        if TokenStatusDisplay.canRevoke(row) {
                            Button("Révoquer le jeton de \(row.actor)…", role: .destructive) { onRevoke(row) }
                        }
                    }
                }
                .frame(height: CGFloat(min(max(rows.count, 1), 8)) * 36 + 34)
                .accessibilityLabel("Acteurs et jetons GitHub")

                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        HStack(spacing: 10) {
                            if let row = selected {
                                Button("Remplacer…") { onReplace(row) }
                                    .keyboardShortcut("r", modifiers: [.option, .command])
                                    .accessibilityLabel("Remplacer le jeton de \(row.actor)")
                                    .disabled(busy)
                                Button("Révoquer…", role: .destructive) { onRevoke(row) }
                                    .keyboardShortcut(.delete, modifiers: .command)
                                    .accessibilityLabel("Révoquer le jeton de \(row.actor)")
                                    .disabled(busy || !TokenStatusDisplay.canRevoke(row))
                            } else {
                                Text("Sélectionnez un acteur pour remplacer ou révoquer son jeton.")
                                    .font(.callout).foregroundStyle(.secondary)
                            }
                            Spacer()
                            if busy { ProgressView().controlSize(.small) }
                        }
                        .buttonStyle(.bordered)

                        if let row = selected { detail(row) }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
    }

    private func detail(_ row: GhActorRow) -> some View {
        let badge = TokenStatusDisplay.badge(row.state)
        return SettingsCard(title: row.actor, summary: "Harness : \(row.harness)", status: badge.label, ok: row.state == "active") {
            LabeledContent("Identifiant") {
                Text(row.tokenId ?? "—").font(.caption.monospaced()).textSelection(.enabled)
            }
            LabeledContent("Fichier de jeton") {
                Text(row.tokenFile ?? "—").font(.caption.monospaced())
            }
            LabeledContent("Créé le", value: TokenStatusDisplay.dateLabel(row.createdAt))
            if let revokedAt = row.revokedAt {
                LabeledContent("Révoqué le", value: TokenStatusDisplay.dateLabel(revokedAt))
            }
            if !row.mcpCapable, let note = row.note {
                SettingsBanner(ok: false, title: "Sans MCP", detail: note)
            }
            SettingsHint(
                text: "Le jeton attribue les écritures GitHub et la règle de revue croisée par harness. Chaque émission, remplacement ou révocation exige Touch ID ou le mot de passe macOS."
            )
        }
    }
}

private struct AddActorSheet: View {
    @ObservedObject var app: App
    let presets: [GhActorPreset]
    let onClose: () -> Void

    @State private var selectedPreset = ""
    @State private var actor = ""
    @State private var harness = ""
    @State private var replaceExisting = false
    @State private var localError: String?
    @FocusState private var presetFocused: Bool

    private static let customTag = "__custom__"
    private var chosenPreset: GhActorPreset? { presets.first { $0.actor == selectedPreset } }
    private var validName: Bool {
        let pattern = "^[A-Za-z0-9._-]{1,64}$"
        return actor != "operator"
            && actor.range(of: pattern, options: .regularExpression) != nil
            && harness.range(of: pattern, options: .regularExpression) != nil
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Ajouter un acteur GitHub").font(.title2.weight(.bold))
            Text("Un jeton privé (0600) sera écrit directement par la CLI après confirmation macOS. Le secret n’est jamais affiché.")
                .font(.callout).foregroundStyle(.secondary)

            Form {
                Picker("Préréglage", selection: $selectedPreset) {
                    ForEach(presets) { preset in
                        Text(preset.mcpCapable ? preset.actor : "\(preset.actor) (sans MCP)").tag(preset.actor)
                    }
                    Divider()
                    Text("Saisie libre…").tag(Self.customTag)
                }
                .focused($presetFocused)
                .onChange(of: selectedPreset) { _, value in
                    if let preset = presets.first(where: { $0.actor == value }) {
                        actor = preset.actor
                        harness = preset.harness
                        localError = nil
                    } else if value == Self.customTag {
                        actor = ""
                        harness = ""
                    }
                }

                TextField("Acteur", text: $actor, prompt: Text("ex. claude-desktop, chatgpt, metaai, autre-agent"))
                    .font(.body.monospaced())
                    .onChange(of: actor) { _, value in
                        if selectedPreset == Self.customTag && (harness.isEmpty || value.hasPrefix("dsh-")) {
                            harness = value.hasPrefix("dsh-") ? "dsh" : value
                        }
                    }
                TextField("Harness", text: $harness, prompt: Text("ex. claude-desktop, dsh, chatgpt"))
                    .font(.body.monospaced())
                Toggle("Remplacer le jeton existant s’il y en a un", isOn: $replaceExisting)
            }
            .formStyle(.grouped)

            if let preset = chosenPreset, !preset.mcpCapable, let note = preset.note {
                SettingsBanner(ok: false, title: "Sans MCP", detail: note)
            }

            if let localError {
                SettingsBanner(ok: false, title: "Impossible d’émettre", detail: localError)
            }

            HStack {
                Button("Annuler", action: onClose).keyboardShortcut(.escape)
                Spacer()
                Button("Émettre avec Touch ID…") {
                    localError = nil
                    app.issueGhActor(actor: actor, harness: harness, replace: replaceExisting) { ok, message in
                        if ok { onClose() } else { localError = message }
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(!validName || app.ghActorsBusy)
            }
        }
        .padding(20)
        .frame(width: 520)
        .onAppear {
            if let first = presets.first {
                selectedPreset = first.actor
                actor = first.actor
                harness = first.harness
            } else {
                selectedPreset = Self.customTag
            }
            presetFocused = true
        }
    }
}
