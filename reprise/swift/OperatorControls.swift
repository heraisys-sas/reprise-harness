import Foundation
import SwiftUI

/// Carte lecture seule pour les signaux de livraison GitHub (#723).
/// N'interroge jamais GitHub automatiquement au démarrage : déclenchement explicite.
struct DeliverySignalsCard: View {
    @ObservedObject var app: App
    @State private var repoDraft = ""
    @State private var days = 14
    @State private var busy = false
    @State private var statusMessage = ""
    @State private var deliveries: [String: Any]?

    private var toCheck: [[String: Any]] {
        deliveries?["to_check"] as? [[String: Any]] ?? []
    }

    private var takeovers: [[String: Any]] {
        deliveries?["takeovers"] as? [[String: Any]] ?? []
    }

    private var hasError: Bool {
        deliveries?["error"] is String
    }

    private var badgeInfo: (String, StatusTone) {
        if busy { return ("Lecture…", .neutral) }
        guard let deliveries else { return ("Non lu", .neutral) }
        if deliveries["error"] is String { return ("Indisponible", .attention) }
        let flagged = toCheck.count + takeovers.count
        return flagged == 0 ? ("Sain", .ok) : ("\(flagged) à vérifier", .attention)
    }

    private func deliveryRowID(_ item: [String: Any]) -> String {
        let pull = item["pull"] as? Int ?? 0
        let fixed = (item["fixed_by"] as? [Int] ?? []).map(String.init).joined(separator: "-")
        let reopened = (item["reopened"] as? [Int] ?? []).map(String.init).joined(separator: "-")
        return "p-\(pull)-\(fixed)-\(reopened)"
    }

    private func takeoverRowID(_ item: [String: Any]) -> String {
        let issue = item["issue"] as? Int ?? 0
        let from = item["from"] as? String ?? ""
        let to = item["to"] as? String ?? ""
        return "t-\(issue)-\(from)-\(to)"
    }

    private func loadSignals() {
        guard !busy, app.stateReady else { return }
        busy = true
        statusMessage = "Lecture GitHub en lecture seule…"
        let repo = repoDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        var args = ["delegation-report", "--deliveries", "--days", String(days), "--json"]
        if !repo.isEmpty { args += ["--repo", repo] }
        let python = app.python
        let script = app.root.appendingPathComponent("reprise")
        let bundled = app.usesBundledRuntime
        DispatchQueue.global(qos: .utility).async {
            let result = RepriseProcess.runJSON(
                python: python,
                script: script,
                bundled: bundled,
                args: args,
                timeout: 60
            )
            DispatchQueue.main.async {
                busy = false
                guard let payload = result?["deliveries"] as? [String: Any] else {
                    statusMessage = "Lecture indisponible (dépôt introuvable ou accès GitHub refusé)."
                    return
                }
                deliveries = payload
                if let error = payload["error"] as? String {
                    statusMessage = error
                } else {
                    statusMessage = ""
                }
            }
        }
    }

    var body: some View {
        Surface {
            VStack(alignment: .leading, spacing: 14) {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    Text("Signaux de livraison").font(.headline)
                    Spacer(minLength: 8)
                    StatusBadge(label: badgeInfo.0, tone: badgeInfo.1, context: "Signaux de livraison")
                }
                Text("Correctifs ultérieurs, issues rouvertes et reprises concurrentes (< 24 h) lus sur GitHub.")
                    .font(.callout).foregroundStyle(.secondary)
                HStack(spacing: 10) {
                    TextField("Dépôt OWNER/REPO (défaut : dossier courant)", text: $repoDraft)
                        .textFieldStyle(.roundedBorder)
                        .frame(minWidth: 0, maxWidth: .infinity)
                    Picker("Fenêtre", selection: $days) {
                        Text("7 j").tag(7)
                        Text("14 j").tag(14)
                        Text("30 j").tag(30)
                    }
                    .pickerStyle(.segmented)
                    .frame(width: 148)
                    .accessibilityLabel("Fenêtre d’analyse en jours")
                    Button("Analyser") { loadSignals() }
                        .disabled(busy || !app.stateReady)
                        .accessibilityLabel("Analyser les signaux de livraison")
                }
                if !statusMessage.isEmpty {
                    InlineStatus(busy: busy, message: statusMessage)
                }
                if let deliveries, !hasError {
                    let merged = deliveries["merged"] as? Int ?? 0
                    let recent = deliveries["recent"] as? Int ?? 0
                    let followDays = deliveries["follow_days"] as? Int ?? 7
                    HStack(spacing: 14) {
                        Label("\(merged) PR fusionnées (\(days) j)", systemImage: "arrow.triangle.merge")
                        Label("\(recent) < \(followDays) j", systemImage: "clock")
                        Label("\(toCheck.count) à vérifier", systemImage: "exclamationmark.triangle")
                        Label("\(takeovers.count) reprises < 24 h", systemImage: "arrow.left.arrow.right")
                    }
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    if deliveries["truncated"] as? Bool == true {
                        Text("Lecture incomplète : trop d’activité sur la période ; réduire la fenêtre.")
                            .font(.caption).foregroundStyle(.orange)
                    }
                    if !toCheck.isEmpty {
                        DisclosureGroup("Livraisons à vérifier (\(toCheck.count))") {
                            VStack(alignment: .leading, spacing: 6) {
                                ForEach(Array(toCheck.enumerated()), id: \.offset) { _, item in
                                    let pull = item["pull"] as? Int ?? 0
                                    let shared = item["shared"] as? Bool == true
                                    let agent = shared ? "plusieurs agents" : (item["agent"] as? String ?? "agent inconnu")
                                    let fixed = (item["fixed_by"] as? [Int] ?? []).map { "#\($0)" }.joined(separator: ", ")
                                    let reopened = (item["reopened"] as? [Int] ?? []).map { "#\($0)" }.joined(separator: ", ")
                                    let reasons = [
                                        fixed.isEmpty ? "" : "correctif \(fixed)",
                                        reopened.isEmpty ? "" : "issue rouverte \(reopened)"
                                    ].filter { !$0.isEmpty }.joined(separator: " ; ")
                                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                                        Text("PR #\(pull)").font(.caption.weight(.semibold))
                                        Text(agent).font(.caption).foregroundStyle(.secondary)
                                        Text(reasons).font(.caption)
                                    }
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .accessibilityElement(children: .combine)
                                    .accessibilityIdentifier(deliveryRowID(item))
                                }
                            }
                            .padding(.top, 6)
                        }
                    }
                    if !takeovers.isEmpty {
                        DisclosureGroup("Reprises en moins de 24 h (\(takeovers.count))") {
                            VStack(alignment: .leading, spacing: 6) {
                                ForEach(Array(takeovers.enumerated()), id: \.offset) { _, item in
                                    let issue = item["issue"] as? Int ?? 0
                                    let from = item["from"] as? String ?? "?"
                                    let to = item["to"] as? String ?? "?"
                                    let hours = item["hours"] as? Double ?? 0
                                    let branch: String = {
                                        guard let same = item["same_branch"] as? Bool else { return "branche inconnue" }
                                        return same ? "même branche" : "autre branche"
                                    }()
                                    Text(String(format: "#%d : %@ → %@ (%.1f h, %@)", issue, from, to, hours, branch))
                                        .font(.caption)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                        .accessibilityIdentifier(takeoverRowID(item))
                                }
                            }
                            .padding(.top, 6)
                        }
                    }
                    Text("À lire avant de conclure : un correctif ou un transfert peut avoir été prévu ou demandé. Aucun effet sur le seuil du prédicteur.")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
        }
    }
}

/// Actions opérateur explicites (plan/apply Claude Code, enregistrement vérifié #804, échéances #575).
struct OperatorActionsCard: View {
    @ObservedObject var app: App
    @State private var workspaceDraft = ""
    @State private var planPayload: [String: Any]?
    @State private var integrationBusy = false
    @State private var integrationStatus = ""

    @State private var reviewRepoDraft = ""
    @State private var reviewPRDraft = ""
    @State private var reviewKeyDraft = ""
    @State private var reviewBusy = false
    @State private var reviewStatus = ""

    @State private var nextWakeText = "Non lu"
    @State private var nextWakeTone: StatusTone = .neutral
    @State private var nextWakeDetail = ""

    private func planIntegration() {
        let workspace = workspaceDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !workspace.isEmpty else {
            integrationStatus = "Indiquez le chemin du workspace Claude Code."
            return
        }
        guard !integrationBusy, app.stateReady else { return }
        integrationBusy = true
        planPayload = nil
        integrationStatus = "Calcul du plan…"
        let python = app.python
        let script = app.root.appendingPathComponent("reprise")
        let bundled = app.usesBundledRuntime
        DispatchQueue.global(qos: .utility).async {
            let result = RepriseProcess.runJSON(
                python: python,
                script: script,
                bundled: bundled,
                args: ["claude-code-integration-plan", "--workspace", workspace],
                timeout: 45,
                acceptNonZeroJSON: true
            )
            DispatchQueue.main.async {
                integrationBusy = false
                if let plan = result?["plan"] as? [String: Any] {
                    planPayload = plan
                    integrationStatus = "Plan prêt. Vérifiez puis cliquez sur « Appliquer »."
                } else {
                    integrationStatus = result?["message"] as? String ?? "Impossible de calculer le plan."
                }
            }
        }
    }

    private func applyIntegration() {
        guard let planPayload, !integrationBusy, app.stateReady else { return }
        guard let body = try? JSONSerialization.data(withJSONObject: ["plan": planPayload]) else {
            integrationStatus = "Plan JSON invalide."
            return
        }
        integrationBusy = true
        integrationStatus = "Application de l’intégration Claude Code…"
        let python = app.python
        let script = app.root.appendingPathComponent("reprise")
        let bundled = app.usesBundledRuntime
        DispatchQueue.global(qos: .utility).async {
            let result = RepriseProcess.runJSON(
                python: python,
                script: script,
                bundled: bundled,
                args: ["claude-code-integration-apply"],
                input: body,
                timeout: 60,
                acceptNonZeroJSON: true
            )
            DispatchQueue.main.async {
                integrationBusy = false
                if result?["status"] as? String == "applied" || result?["ok"] as? Bool == true {
                    self.planPayload = nil
                    integrationStatus = "Intégration Claude Code appliquée (--caller-backend claude-code actif après redémarrage de Claude Code)."
                } else {
                    integrationStatus = result?["message"] as? String ?? "Application refusée."
                }
            }
        }
    }

    private func recordVerifiedReview() {
        guard let number = Int(reviewPRDraft.trimmingCharacters(in: .whitespacesAndNewlines)), number > 0 else {
            reviewStatus = "Numéro de PR invalide."
            return
        }
        let key = reviewKeyDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty else {
            reviewStatus = "request_key requis."
            return
        }
        guard !reviewBusy, app.stateReady else { return }
        reviewBusy = true
        reviewStatus = "Confirmation Touch ID / mot de passe requise…"
        var args = ["gh", "record-review", "--number", String(number), "--request-key", key, "--presence"]
        let repo = reviewRepoDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        if !repo.isEmpty { args += ["--repo", repo] }
        let python = app.python
        let script = app.root.appendingPathComponent("reprise")
        let bundled = app.usesBundledRuntime
        DispatchQueue.global(qos: .utility).async {
            let out = RepriseProcess.runSync(
                python: python,
                script: script,
                bundled: bundled,
                args: args,
                timeout: 90,
                captureStderr: true
            )
            DispatchQueue.main.async {
                reviewBusy = false
                guard let out else {
                    reviewStatus = "Impossible de lancer reprise gh record-review."
                    return
                }
                if out.status == 0,
                   let data = (try? JSONSerialization.jsonObject(with: out.stdout)) as? [String: Any],
                   let verdict = data["verdict"] as? String,
                   let harness = data["harness"] as? String {
                    let already = data["already_recorded"] as? Bool == true
                    reviewStatus = already
                        ? "Déjà enregistré : \(harness) · \(verdict) sur PR #\(number)."
                        : "Enregistré : \(harness) · \(verdict) sur PR #\(number)."
                } else {
                    let err = String(decoding: out.stderr, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
                    reviewStatus = err.isEmpty ? "Enregistrement refusé (code \(out.status))." : err
                }
            }
        }
    }

    private func loadNextWake() {
        let stateURL = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/Reprise/state/next-wake.json")
        guard let data = try? Data(contentsOf: stateURL),
              let doc = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            nextWakeText = "Absent"
            nextWakeTone = .neutral
            nextWakeDetail = "Aucun fichier state/next-wake.json lisible."
            return
        }
        if let dueISO = doc["next_due_iso"] as? String, let source = doc["source"] as? String {
            nextWakeText = source
            nextWakeTone = .attention
            nextWakeDetail = "Prochaine échéance : \(dueISO) (\(source))."
        } else {
            nextWakeText = "Aucune échéance"
            nextWakeTone = .ok
            nextWakeDetail = "Aucune relance planifiée dans next-wake.json."
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Surface {
                VStack(alignment: .leading, spacing: 12) {
                    HStack {
                        Text("Intégration Claude Code").font(.headline)
                        Spacer()
                        StatusBadge(label: planPayload == nil ? "Prêt" : "Plan prêt",
                                    tone: planPayload == nil ? .neutral : .attention,
                                    context: "Intégration Claude Code")
                    }
                    Text("Prévisualise puis applique l’entrée gérée avec --caller-backend claude-code.")
                        .font(.callout).foregroundStyle(.secondary)
                    HStack(spacing: 10) {
                        TextField("Chemin absolu du workspace", text: $workspaceDraft)
                            .textFieldStyle(.roundedBorder)
                            .frame(minWidth: 0, maxWidth: .infinity)
                            .onChange(of: workspaceDraft) {
                                if planPayload != nil {
                                    planPayload = nil
                                    integrationStatus = "Workspace modifié ; veuillez recalculer le plan."
                                }
                            }
                        Button("Prévisualiser") { planIntegration() }
                            .disabled(integrationBusy || !app.stateReady)
                        Button("Appliquer") { applyIntegration() }
                            .disabled(integrationBusy || planPayload == nil || !app.stateReady)
                    }
                    if let planPayload {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Résumé du plan à appliquer").font(.caption.weight(.semibold))
                            if let ws = planPayload["workspace"] as? String {
                                Text("Workspace : \(ws)").font(.caption).textSelection(.enabled)
                            }
                            if let pr = planPayload["project_root"] as? String {
                                Text("Projet lu : \(pr)").font(.caption).foregroundStyle(.secondary)
                            }
                            let action = planPayload["action"] as? String ?? "install"
                            let ghAccess = planPayload["gh_access"] as? String ?? "inchangé"
                            Text("Action : \(action) · GitHub : \(ghAccess)").font(.caption)
                            if let rel = planPayload["release_identity"] as? String {
                                Text("Release : \(String(rel.prefix(12)))").font(.caption).foregroundStyle(.secondary)
                            }
                            if let changes = planPayload["changes"] as? [[String: Any]], !changes.isEmpty {
                                Text("Fichiers/opérations : \(changes.count)").font(.caption).foregroundStyle(.secondary)
                            }
                        }
                        .padding(10)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: Layout.insetRadius))
                    }
                    if !integrationStatus.isEmpty {
                        InlineStatus(busy: integrationBusy, message: integrationStatus)
                    }
                }
            }

            Surface {
                VStack(alignment: .leading, spacing: 12) {
                    Text("Enregistrer une revue vérifiée (#804)").font(.headline)
                    Text("Inscrit dans gh_reviews un reçu durable vérifié (empreinte SHA-256, commit exact, Touch ID).")
                        .font(.callout).foregroundStyle(.secondary)
                    HStack(spacing: 10) {
                        TextField("OWNER/REPO (optionnel)", text: $reviewRepoDraft)
                            .textFieldStyle(.roundedBorder)
                            .frame(minWidth: 0, maxWidth: .infinity)
                        TextField("PR #", text: $reviewPRDraft)
                            .textFieldStyle(.roundedBorder)
                            .frame(width: 84)
                        TextField("request_key", text: $reviewKeyDraft)
                            .textFieldStyle(.roundedBorder)
                            .frame(minWidth: 0, maxWidth: .infinity)
                    }
                    HStack {
                        Button("Vérifier et enregistrer") { recordVerifiedReview() }
                            .disabled(reviewBusy || !app.stateReady)
                            .accessibilityLabel("Vérifier et enregistrer la revue croisée avec Touch ID")
                        Spacer()
                    }
                    if !reviewStatus.isEmpty {
                        InlineStatus(busy: reviewBusy, message: reviewStatus)
                    }
                }
            }

            Surface {
                VStack(alignment: .leading, spacing: 10) {
                    HStack {
                        Text("Échéances de relance").font(.headline)
                        Spacer()
                        StatusBadge(label: nextWakeText, tone: nextWakeTone, context: "Échéances de relance")
                        Button("Actualiser") { loadNextWake() }
                            .controlSize(.small)
                    }
                    Text(nextWakeDetail.isEmpty ? "Lecture locale de state/next-wake.json." : nextWakeDetail)
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            .onAppear { loadNextWake() }
        }
    }
}
