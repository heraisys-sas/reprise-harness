import AppKit
import Foundation
import SwiftUI

// #420 (lot L5 de #411) : Pilotage des projets et des dépôts, Routage (personas),
// Hypervision (arrêts quota/saturation). Chaque écran dit à quoi il sert, chaque
// état porte un texte (jamais la couleur seule) et « non mesuré » / « non lu »
// remplace toute valeur supposée. Les données viennent du CLI \`reprise\` (JSON).

enum RepriseCLI {
    /// Lance \`reprise <args>\` hors main actor ; renvoie le JSON même en cas de refus (code ≠ 0).
    /// `input` (JSON) passe par stdin, jamais par argv : une demande peut contenir un secret.
    static func run(_ args: [String], timeout: TimeInterval = 90, input: [String: Any]? = nil) async -> [String: Any] {
        let context = await MainActor.run { () -> (String, URL, Bool)? in
            guard let app = NSApp.delegate as? App, app.runtimeError == nil, app.stateReady else { return nil }
            return (app.python, app.root, app.usesBundledRuntime)
        }
        guard let (python, root, bundled) = context else {
            return ["status": "failed", "message": "Reprise prépare encore son état local. Réessayez dans un instant."]
        }
        return await Task.detached(priority: .userInitiated) { () -> [String: Any] in
            let process = Process(), output = Pipe(), errors = Pipe(), stdin = Pipe()
            process.executableURL = URL(fileURLWithPath: python)
            process.arguments = (python == "/usr/bin/env" ? ["python3"] : []) + (bundled ? ["-E", "-s", "-B"] : [])
                + [root.appendingPathComponent("reprise").path] + args
            var environment = ProcessInfo.processInfo.environment
            for name in ["PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE", "PYTHONSTARTUP"] { environment.removeValue(forKey: name) }
            environment["PYTHONNOUSERSITE"] = "1"
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            process.environment = environment
            process.standardOutput = output
            process.standardError = errors
            process.standardInput = input == nil ? FileHandle.nullDevice : stdin
            do { try process.run() } catch {
                return ["status": "failed", "message": "Impossible de lancer Reprise : " + error.localizedDescription]
            }
            DispatchQueue.global().asyncAfter(deadline: .now() + timeout) { if process.isRunning { process.terminate() } }
            if let input, let body = try? JSONSerialization.data(withJSONObject: input) {
                stdin.fileHandleForWriting.write(body)
            }
            try? stdin.fileHandleForWriting.close()
            // stderr est vidé en parallèle : un enfant bavard ne bloque pas sur un tube plein.
            let errorData = Task.detached { errors.fileHandleForReading.readDataToEndOfFile() }
            let data = output.fileHandleForReading.readDataToEndOfFile()
            let diagnostic = String(data: await errorData.value, encoding: .utf8) ?? ""
            process.waitUntilExit()
            if var object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] {
                if object["status"] as? String != "ok", !diagnostic.isEmpty { object["diagnostic"] = String(diagnostic.suffix(1500)) }
                return object
            }
            return ["status": "failed", "message": process.terminationReason == .uncaughtSignal
                        ? "Délai dépassé : la lecture a été arrêtée."
                        : "Réponse illisible de Reprise.", "diagnostic": String(diagnostic.suffix(1500))]
        }.value
    }
}

extension RepriseCLI {
    /// Ligne de commande à coller dans Terminal (écritures opérateur : confirmation au terminal, #438).
    @MainActor static func commandLine(_ args: [String]) -> String {
        let root = (NSApp.delegate as? App)?.root.appendingPathComponent("reprise").path ?? "reprise"
        return ([root] + args).map { "'" + $0.replacingOccurrences(of: "'", with: "'\\''") + "'" }.joined(separator: " ")
    }
}

/// Résultat d'un chargement : en cours, prêt, ou refus expliqué.
enum Loaded<Value> {
    case idle, loading, ready(Value), failed(String)
}

/// Explication en une phrase, en tête de chaque écran (contrat #118 : état → actions → avancé).
struct PageIntro: View {
    var what: String
    var why: String? = nil
    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(what).font(.callout)
            if let why { Text(why).font(.caption).foregroundStyle(.secondary) }
        }
        .fixedSize(horizontal: false, vertical: true)
    }
}

/// Message d'erreur lisible, avec le détail technique repliable.
struct FailureNote: View {
    var message: String
    var diagnostic: String? = nil
    var retry: (() -> Void)? = nil
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Label(message, systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
            if let diagnostic, !diagnostic.isEmpty {
                DisclosureGroup("Détail technique") { Text(diagnostic).font(.caption.monospaced()).textSelection(.enabled) }
                    .font(.caption)
            }
            if let retry { Button("Réessayer", action: retry) }
        }
    }
}

/// Glossaire contextuel : un terme technique expliqué au survol et à VoiceOver.
struct Term: View {
    var text: String
    var explanation: String
    var body: some View {
        Text(text).underline(pattern: .dot).help(explanation).accessibilityHint(explanation)
    }
}

private func failure(_ result: [String: Any]) -> String {
    (result["message"] as? String) ?? (result["error"] as? String) ?? "Reprise a refusé la demande sans motif lisible."
}

// MARK: - Pilotage des projets et des dépôts

struct ProjectsPage: View {
    @ObservedObject var app: App
    @State private var projects: Loaded<[[String: Any]]> = .idle
    @State private var selected: String?

    var body: some View {
        VStack(alignment: .leading, spacing: Layout.sectionSpacing) {
            PageIntro(what: "Un projet = un dépôt Git suivi par Reprise. Choisissez-en un pour voir ses phases, qui fait quoi à chaque étape, et l'avancement de ses issues.",
                      why: "Rien n'est modifié ici sans proposition puis confirmation.")
            switch projects {
            case .idle, .loading:
                InlineStatus(busy: true, message: "Lecture des projets…")
            case .failed(let message):
                FailureNote(message: message, retry: load)
            case .ready(let rows) where rows.isEmpty:
                Surface {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Aucun projet enregistré").font(.headline)
                        Text("Enregistrez un dépôt avec : reprise project-create --name NOM --root DOSSIER --source DOSSIER").font(.callout.monospaced()).textSelection(.enabled)
                    }
                }
            case .ready(let rows):
                Picker("Projet", selection: $selected) {
                    ForEach(rows.indices, id: \.self) { index in
                        let row = rows[index]
                        Text(row["name"] as? String ?? row["id"] as? String ?? "?").tag(row["id"] as? String)
                    }
                }
                .pickerStyle(.menu)
                .frame(maxWidth: 360)
                if let id = selected, let project = rows.first(where: { $0["id"] as? String == id }) {
                    ProjectSheet(project: project).id(id)
                }
            }
        }
        .task { if case .idle = projects { load() } }
    }

    private func load() {
        projects = .loading
        Task {
            let result = await RepriseCLI.run(["project-list"])
            if result["status"] as? String == "ok", let rows = result["projects"] as? [[String: Any]] {
                projects = .ready(rows)
                if selected == nil { selected = rows.first?["id"] as? String }
            } else { projects = .failed(failure(result)) }
        }
    }
}

struct ProjectSheet: View {
    var project: [String: Any]
    @State private var tab = "phases"
    var id: String { project["id"] as? String ?? "" }

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            Picker("Vue", selection: $tab) {
                Text("Phases et rôles").tag("phases")
                Text("Kanban").tag("kanban")
                Text("Pilotage").tag("pilotage")
                Text("CI").tag("ci")
                Text("Résumé").tag("summary")
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            switch tab {
            case "kanban": KanbanView(projectID: id)
            case "pilotage": PilotageCard(projectID: id)
            case "ci": CIView(project: project)
            case "summary": ProjectSummary(project: project)
            default: PhasesView(projectID: id)
            }
        }
    }
}

// MARK: Phases et rôles

struct PhasesView: View {
    var projectID: String
    @State private var state: Loaded<[String: Any]> = .idle
    @State private var phase: String?

    static let warningText: [String: String] = [
        "sod_auteur_relecteur": "Le même persona écrit et relit : la revue perd son indépendance.",
        "sod_auteur_verificateur": "Le même persona écrit et vérifie : la vérification n'est plus un contrôle tiers.",
        "sod_auteur_integrateur": "Le même persona écrit et intègre : personne d'autre ne valide la fusion.",
        "route_non_prouvee": "Aucune route de ce persona n'est prouvée disponible (quota, compte ou service).",
        "phase_sans_orchestrateur": "Cette phase n'a pas d'orchestrateur : personne ne planifie ni n'intègre.",
        "etape_sans_persona": "Une étape n'a personne d'affecté.",
    ]

    var body: some View {
        switch state {
        case .idle, .loading:
            InlineStatus(busy: true, message: "Lecture du modèle de travail du projet…").task { load() }
        case .failed(let message):
            FailureNote(message: message, retry: load)
        case .ready(let result):
            content(result)
        }
    }

    @ViewBuilder private func content(_ result: [String: Any]) -> some View {
        let workflow = result["workflow"] as? [String: Any] ?? [:]
        let phases = (workflow["project_template"] as? [String: Any])?["phases"] as? [[String: Any]] ?? []
        let steps = (workflow["cycle_template"] as? [String: Any])?["steps"] as? [[String: Any]] ?? []
        let effective = result["effective"] as? [String: Any] ?? [:]
        let current = phase ?? (workflow["current_phase"] as? String) ?? phases.first?["id"] as? String
        VStack(alignment: .leading, spacing: 18) {
            PageIntro(what: "Un projet traverse des phases (cadrage, prototype…). À chaque phase, chaque étape du cycle est confiée à un persona : un rôle tenu par un modèle précis.",
                      why: "Une phase hérite des choix de base ; « surchargé » signale un choix propre à la phase.")
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    ForEach(phases.indices, id: \.self) { index in
                        let item = phases[index]
                        let pid = item["id"] as? String ?? ""
                        Button { phase = pid } label: {
                            HStack(spacing: 6) {
                                Text("\(index + 1)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                                Text(item["name"] as? String ?? pid)
                                if pid == (workflow["current_phase"] as? String) { StatusBadge(label: "en cours", tone: .ok, showsSymbol: false) }
                            }
                        }
                        .buttonStyle(.bordered)
                        .tint(pid == current ? .accentColor : .secondary)
                        .accessibilityAddTraits(pid == current ? .isSelected : [])
                    }
                }
            }
            if let current {
                let view = (effective[current] as? [String: Any]) ?? [:]
                Surface {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            Text("Orchestrateur de la phase").font(.headline)
                            Spacer()
                            Text(((view["orchestrator"] as? [String: Any])?["persona"] as? String) ?? (view["orchestrator"] as? String) ?? "aucun").foregroundStyle(.secondary)
                        }
                        Divider()
                        Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 8) {
                            GridRow {
                                Text("Étape").font(.caption.weight(.semibold))
                                Text("Rôle requis").font(.caption.weight(.semibold))
                                Text("Persona").font(.caption.weight(.semibold))
                                Text("Origine").font(.caption.weight(.semibold))
                            }
                            ForEach(steps.indices, id: \.self) { index in
                                let step = steps[index]
                                let sid = step["id"] as? String ?? ""
                                let assigned = (view["steps"] as? [String: Any])?[sid] as? [String: Any] ?? [:]
                                GridRow {
                                    Text(step["name"] as? String ?? sid)
                                    Text((step["roles"] as? [String] ?? []).joined(separator: ", ")).foregroundStyle(.secondary)
                                    Text(assigned["persona"] as? String ?? "—")
                                    Text((assigned["origin"] as? String) == "phase" ? "surchargé" : "hérité").foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                }
            }
            let warnings = result["warnings"] as? [[String: Any]] ?? []
            if warnings.isEmpty {
                Label("Aucun avertissement de séparation des rôles.", systemImage: "checkmark.circle").foregroundStyle(.secondary)
            } else {
                Surface {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Avertissements (\(warnings.count))").font(.headline)
                        Text("Ils n'empêchent rien : ils signalent un risque, à vous de décider.").font(.caption).foregroundStyle(.secondary)
                        ForEach(warnings.indices, id: \.self) { index in
                            let warning = warnings[index]
                            let code = warning["code"] as? String ?? ""
                            Label(Self.warningText[code] ?? (warning["message"] as? String ?? code), systemImage: StatusTone.attention.symbol)
                                .foregroundStyle(StatusTone.attention.color)
                                .help(code)
                        }
                    }
                }
            }
            if let unchecked = result["unchecked"] as? [String], !unchecked.isEmpty {
                Text("Non évalué faute de source de disponibilité : " + unchecked.map { Self.warningText[$0] ?? $0 }.joined(separator: " ")).font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private func load() {
        state = .loading
        Task {
            let result = await RepriseCLI.run(["project-workflow-show", "--project-id", projectID])
            state = result["status"] as? String == "ok" ? .ready(result) : .failed(failure(result))
        }
    }
}

// MARK: Kanban

struct KanbanView: View {
    var projectID: String
    @State private var state: Loaded<[String: Any]> = .idle
    @State private var phase = ""
    @State private var deep = false
    @State private var move: [String: Any]?
    @State private var moveError: String?
    @State private var copied = false

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            PageIntro(what: "Les issues ouvertes du dépôt, rangées par étape du cycle (label etape:…). Filtrez par phase (label phase:…).",
                      why: "Lecture seule ici. Une carte se déplace par proposition puis confirmation ; depuis l'app, la confirmation attend #438.")
            HStack(spacing: 12) {
                TextField("Phase (vide = toutes)", text: $phase).frame(maxWidth: 200)
                Toggle("Lire aussi branches liées et réservations (plus lent)", isOn: $deep)
                Button("Actualiser", action: load)
            }
            switch state {
            case .idle, .loading:
                InlineStatus(busy: true, message: "Lecture des issues sur GitHub (lecture auditée)…")
            case .failed(let message):
                FailureNote(message: message, retry: load)
            case .ready(let board):
                if let move { moveView(move) }
                if let moveError { FailureNote(message: moveError) }
                boardView(board)
            }
        }
        .task { if case .idle = state { load() } }
    }

    @ViewBuilder private func boardView(_ board: [String: Any]) -> some View {
        let raw = board["columns"] as? [[String: Any]] ?? []
        // Les issues sans label etape: d'abord : sinon le tableau semble vide alors qu'elles sont hors écran.
        let columns = raw.filter { $0["id"] as? String == "non-classe" && !($0["cards"] as? [Any] ?? []).isEmpty }
            + raw.filter { !($0["id"] as? String == "non-classe" && !($0["cards"] as? [Any] ?? []).isEmpty) }
        let unclassified = (raw.first { $0["id"] as? String == "non-classe" }?["cards"] as? [Any] ?? []).count
        if unclassified > 0 {
            Label("\(unclassified) issue(s) sans étape : ajoutez le label etape:<étape> (proposition puis confirmation : reprise project-kanban-move) pour les ranger.", systemImage: "tray.full")
                .font(.callout)
        }
        if board["truncated"] as? Bool == true {
            Label("Plus de 500 issues : la liste est tronquée.", systemImage: "scissors").foregroundStyle(.orange)
        }
        if let unread = board["unread"] as? [String], !unread.isEmpty {
            Text("Non lu dans ce mode : " + unread.map { $0 == "claim" ? "réservations" : "branches liées" }.joined(separator: ", ") + ".")
                .font(.caption).foregroundStyle(.secondary)
        }
        if let hidden = board["hidden_by_phase"] as? Int, hidden > 0 {
            Text("\(hidden) issue(s) masquée(s) par le filtre de phase.").font(.caption).foregroundStyle(.secondary)
        }
        ScrollView(.horizontal) {
            HStack(alignment: .top, spacing: 12) {
                ForEach(columns.indices, id: \.self) { index in
                    let column = columns[index]
                    let cards = column["cards"] as? [[String: Any]] ?? []
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text(column["name"] as? String ?? "").font(.headline)
                            Spacer()
                            Text("\(cards.count)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                        }
                        if cards.isEmpty { Text("Vide").font(.caption).foregroundStyle(.tertiary) }
                        ForEach(cards.indices, id: \.self) { cardIndex in card(cards[cardIndex]) }
                    }
                    .frame(width: 240, alignment: .topLeading)
                    .padding(10)
                    .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: Layout.insetRadius))
                }
            }
        }
    }

    @ViewBuilder private func card(_ card: [String: Any]) -> some View {
        let number = card["number"] as? Int ?? 0
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline) {
                Text("#\(number)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                Text(card["title"] as? String ?? "").font(.callout).lineLimit(3)
            }
            HStack(spacing: 4) {
                ForEach(card["agent"] as? [String] ?? [], id: \.self) { StatusBadge(label: "agent " + $0, tone: .neutral, showsSymbol: false) }
                ForEach(card["work"] as? [String] ?? [], id: \.self) { StatusBadge(label: $0, tone: $0 == "active" ? .ok : .neutral, showsSymbol: false) }
            }
            ForEach((card["pulls"] as? [[String: Any]] ?? []).indices, id: \.self) { index in
                let pull = (card["pulls"] as? [[String: Any]] ?? [])[index]
                let ci = pull["ci"] as? String ?? "non lu"
                HStack(spacing: 4) {
                    Text("PR #\(pull["number"] as? Int ?? 0)").font(.caption)
                    StatusBadge(label: "CI " + ciLabel(ci), tone: ci == "success" ? .ok : ci == "failure" ? .problem : ci == "pending" ? .attention : .neutral, context: "PR")
                }
            }
            if let claim = card["claim"] as? [String: Any] {
                Text("Réservée par \(claim["agent"] as? String ?? "?") · \(claim["branch"] as? String ?? "")").font(.caption).foregroundStyle(.secondary)
            }
            ForEach((card["warnings"] as? [[String: Any]] ?? []).indices, id: \.self) { index in
                let warning = (card["warnings"] as? [[String: Any]] ?? [])[index]
                Label(warning["message"] as? String ?? "", systemImage: StatusTone.attention.symbol).font(.caption).foregroundStyle(.orange)
            }
            HStack {
                if let url = card["url"] as? String, let link = URL(string: url) {
                    Link("Ouvrir sur GitHub", destination: link).font(.caption)
                }
                Spacer()
                if case .ready(let board) = state {
                    Menu("Déplacer vers…") {
                        ForEach((board["columns"] as? [[String: Any]] ?? []).filter { $0["id"] as? String != "non-classe" }.indices, id: \.self) { index in
                            let column = (board["columns"] as? [[String: Any]] ?? []).filter { $0["id"] as? String != "non-classe" }[index]
                            Button(column["name"] as? String ?? "") { proposeMove(number, to: column["id"] as? String ?? "") }
                        }
                    }
                    .menuStyle(.borderlessButton).fixedSize().font(.caption)
                    .accessibilityLabel("Déplacer l'issue \(number) vers une autre étape")
                }
            }
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.background, in: RoundedRectangle(cornerRadius: 8))
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder private func moveView(_ move: [String: Any]) -> some View {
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
                    Text("Pour appliquer, collez cette commande dans Terminal et validez : les écritures sur GitHub se confirment au terminal (#438). La proposition est refusée si l'issue a changé entre-temps.")
                        .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    HStack {
                        Button(copied ? "Commande copiée" : "Copier la commande de confirmation") {
                            let line = RepriseCLI.commandLine(["project-kanban-move", "--project-id", projectID, "--issue", String(number),
                                                               "--field", move["field"] as? String ?? "etape", "--to", (move["target"] as? String) ?? "",
                                                               "--sha256", move["sha256"] as? String ?? ""])
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(line, forType: .string)
                            copied = true
                        }
                        .buttonStyle(.borderedProminent)
                        Button("Annuler") { self.move = nil }
                        Button("Actualiser après application", action: load)
                    }
                }
            }
        }
    }

    private func proposeMove(_ number: Int, to target: String) {
        move = nil; moveError = nil; copied = false
        Task {
            let result = await RepriseCLI.run(["project-kanban-move", "--project-id", projectID, "--issue", String(number), "--field", "etape", "--to", target])
            if result["status"] as? String == "ok" {
                var proposal = result
                proposal["target"] = target
                move = proposal
            } else { moveError = failure(result) }
        }
    }

    private func ciLabel(_ state: String) -> String {
        switch state {
        case "success": return "réussie"
        case "failure": return "en échec"
        case "pending": return "en cours"
        case "none": return "aucune"
        default: return "non lue"
        }
    }

    private func load() {
        state = .loading
        var args = ["project-kanban", "--project-id", projectID]
        let trimmed = phase.trimmingCharacters(in: .whitespaces)
        if !trimmed.isEmpty { args += ["--phase", trimmed] }
        if deep { args.append("--deep") }
        Task {
            let result = await RepriseCLI.run(args, timeout: 180)
            state = result["status"] as? String == "ok" ? .ready(result) : .failed(failure(result))
        }
    }
}

// MARK: Pilotage (carte, lot L6, #421)

/// Règles → itinéraire → confirmation unique → envoi. La portée est choisie ici (l'hôte), jamais par un modèle.
struct PilotageCard: View {
    var projectID: String
    @State private var text = ""
    @State private var step = ""
    @State private var scope = "projet"
    @State private var steps: [(String, String)] = []
    @State private var proposal: Loaded<[String: Any]> = .idle
    @State private var outcome: [String: Any]?
    @State private var sending = false
    @State private var confirming = false

    static let scopes = [("projet", "Projet"), ("travail", "Travail en cours"), ("checkpoint", "Checkpoint")]

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            PageIntro(what: "Décrivez ce que vous voulez faire. Reprise vérifie d'abord ses règles (refus, gestes réservés à l'opérateur), puis propose un itinéraire : phase, étape, persona et route. Vous confirmez une seule fois avant tout envoi.",
                      why: "Rien ne part sans votre confirmation ; un refus est affiché tel quel, sans nouvel essai ni changement de backend.")
            HStack(spacing: 6) {
                StatusBadge(label: "non qualifié", tone: .attention, context: "Pilotage")
                Text("Le banc #150/#381 n'a pas encore qualifié ces routes : vérifiez la réponse.").font(.caption).foregroundStyle(.secondary)
            }
            TextEditor(text: $text)
                .font(.body)
                .frame(minHeight: 90, maxHeight: 160)
                .padding(6)
                .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: Layout.insetRadius))
                .accessibilityLabel("Votre demande")
                .onChange(of: text) { _, _ in invalidate() }
            HStack(spacing: 12) {
                Picker("Étape du cycle", selection: $step) {
                    Text("Choisir…").tag("")
                    ForEach(steps, id: \.0) { Text($0.1).tag($0.0) }
                }
                .frame(maxWidth: 320)
                Picker("Portée", selection: $scope) {
                    ForEach(Self.scopes, id: \.0) { Text($0.1).tag($0.0) }
                }
                .frame(maxWidth: 240)
                Spacer()
                Text("\(text.count) / 24 000").font(.caption.monospacedDigit()).foregroundStyle(text.count > 24000 ? .red : .secondary)
            }
            .onChange(of: step) { _, _ in invalidate() }
            .onChange(of: scope) { _, _ in invalidate() }
            Button("Proposer un itinéraire", action: propose)
                .keyboardShortcut(.return, modifiers: .command)
                .disabled(text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            switch proposal {
            case .idle: EmptyView()
            case .loading: InlineStatus(busy: true, message: "Vérification des règles et calcul de l'itinéraire…")
            case .failed(let message): FailureNote(message: message)
            case .ready(let result): itinerary(result)
            }
        }
        .task { await loadSteps() }
        .confirmationDialog("Envoyer cette demande ?", isPresented: $confirming) {
            Button("Envoyer une fois", action: send)
            Button("Annuler", role: .cancel) {}
        } message: {
            Text("La demande part une seule fois sur la route indiquée. Un refus sera affiché sans nouvel essai.")
        }
    }

    @ViewBuilder private func itinerary(_ result: [String: Any]) -> some View {
        let p = result["proposal"] as? [String: Any] ?? [:]
        let route = p["route"] as? [String: Any]
        Surface {
            VStack(alignment: .leading, spacing: 10) {
                Text("Itinéraire proposé").font(.headline)
                if let rules = p["rules"] as? [String: Any] {
                    Label("Règle « \(rules["rule"] as? String ?? "") » : \(rules["reason"] as? String ?? "")",
                          systemImage: (rules["role"] as? String) == "refus" ? StatusTone.problem.symbol : StatusTone.attention.symbol)
                        .foregroundStyle((rules["role"] as? String) == "refus" ? StatusTone.problem.color : StatusTone.attention.color)
                } else {
                    Label("Aucune règle ne s'applique : la demande peut être déléguée.", systemImage: "checkmark.circle").foregroundStyle(.secondary)
                }
                Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 6) {
                    GridRow { Text("Phase").foregroundStyle(.secondary); Text(p["phase"] as? String ?? "—") }
                    GridRow { Text("Étape").foregroundStyle(.secondary); Text(steps.first { $0.0 == (p["step"] as? String) }?.1 ?? "à choisir") }
                    GridRow { Text("Persona").foregroundStyle(.secondary); Text(p["persona"] as? String ?? "—") }
                    GridRow { Text("Route").foregroundStyle(.secondary); Text(route.map(routeName) ?? "aucune") }
                    GridRow { Text("Portée").foregroundStyle(.secondary); Text(Self.scopes.first { $0.0 == (p["scope"] as? String) }?.1 ?? "") }
                }
                let alternatives = p["alternatives"] as? [[String: Any]] ?? []
                if !alternatives.isEmpty {
                    Text("Routes suivantes du persona (non utilisées automatiquement) : " + alternatives.map(routeName).joined(separator: " · "))
                        .font(.caption).foregroundStyle(.secondary)
                }
                Text((p["model"] as? [String: Any])?["message"] as? String ?? "").font(.caption).foregroundStyle(.secondary)
                Divider()
                if let blocked = p["blocked"] as? [String: Any] {
                    Label(blocked["message"] as? String ?? "Envoi impossible.", systemImage: "hand.raised").foregroundStyle(.orange)
                } else if let outcome {
                    outcomeView(outcome)
                } else {
                    Button(sending ? "Envoi…" : "Confirmer et envoyer…") { confirming = true }
                        .buttonStyle(.borderedProminent)
                        .disabled(sending)
                }
            }
        }
    }

    @ViewBuilder private func outcomeView(_ outcome: [String: Any]) -> some View {
        if outcome["status"] as? String == "sent" {
            VStack(alignment: .leading, spacing: 4) {
                StatusBadge(label: "envoyée", tone: .ok, context: "Demande")
                Text("Backend qui a répondu : " + (outcome["backend"] as? String ?? "non indiqué")).font(.callout)
            }
        } else {
            VStack(alignment: .leading, spacing: 4) {
                StatusBadge(label: "refusée · " + (outcome["code"] as? String ?? ""), tone: .problem, context: "Demande")
                Text(outcome["message"] as? String ?? "").font(.callout).textSelection(.enabled)
                if let backend = outcome["backend"] as? String { Text("Backend : " + backend).font(.caption).foregroundStyle(.secondary) }
                Text("Aucun nouvel essai n'a été fait.").font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private func routeName(_ route: [String: Any]) -> String {
        [route["harness"], route["provider"], route["model"]].compactMap { $0 as? String }.joined(separator: " / ")
    }

    private func invalidate() {
        if case .ready = proposal { proposal = .idle }
        outcome = nil
    }

    private var arguments: [String] {
        var args = ["--project-id", projectID, "--scope", scope]
        if !step.isEmpty { args += ["--step", step] }
        return args
    }

    private func loadSteps() async {
        let result = await RepriseCLI.run(["project-workflow-show", "--project-id", projectID])
        let workflow = result["workflow"] as? [String: Any] ?? [:]
        let list = (workflow["cycle_template"] as? [String: Any])?["steps"] as? [[String: Any]] ?? []
        steps = list.compactMap { item in (item["id"] as? String).map { ($0, item["name"] as? String ?? $0) } }
    }

    private func propose() {
        proposal = .loading
        outcome = nil
        Task {
            let result = await RepriseCLI.run(["pilotage-propose"] + arguments, input: ["text": text])
            proposal = result["status"] as? String == "ok" ? .ready(result) : .failed(failure(result))
        }
    }

    private func send() {
        guard case .ready(let result) = proposal, let sha = result["sha256"] as? String else { return }
        sending = true
        Task {
            let reply = await RepriseCLI.run(["pilotage-send"] + arguments + ["--sha256", sha], timeout: 300, input: ["text": text])
            sending = false
            outcome = reply["send"] as? [String: Any] ?? ["status": "refused", "code": "reponse_illisible", "message": failure(reply)]
        }
    }
}

// MARK: CI

struct CIView: View {
    var project: [String: Any]
    @State private var state: Loaded<[String: Any]> = .idle

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            PageIntro(what: "Reprise lance les tests déclarés par le projet (jamais une commande inventée), isolés du réseau, et garde le résultat par état exact du code.",
                      why: "Ciblé = les tests liés aux fichiers modifiés ; Complet = toute la suite, avant une fusion.")
            HStack {
                Button("Lancer les tests ciblés") { run("targeted") }
                Button("Lancer la suite complète") { run("full") }
            }
            .disabled({ if case .loading = state { return true }; return false }())
            switch state {
            case .idle:
                Text("Aucun résultat dans cette session.").foregroundStyle(.secondary)
            case .loading:
                InlineStatus(busy: true, message: "Tests en cours… (jusqu'à 10 minutes)")
            case .failed(let message):
                FailureNote(message: message)
            case .ready(let verdict):
                verdictView(verdict)
            }
        }
    }

    @ViewBuilder private func verdictView(_ verdict: [String: Any]) -> some View {
        let status = verdict["status"] as? String ?? "inconnu"
        let counts = verdict["counts"] as? [String: Any] ?? [:]
        Surface {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("Verdict").font(.headline)
                    Spacer()
                    StatusBadge(label: statusLabel(status), tone: status == "passed" ? .ok : status == "flaky" ? .attention : .problem, context: "Tests")
                }
                Text("\(counts["tests"] as? Int ?? 0) tests · \(counts["failures"] as? Int ?? 0) échecs · \(counts["errors"] as? Int ?? 0) erreurs · \(counts["skipped"] as? Int ?? 0) ignorés")
                    .font(.callout.monospacedDigit())
                if verdict["cached"] as? Bool == true { Text("Résultat repris du cache : même état exact du code.").font(.caption).foregroundStyle(.secondary) }
                ForEach((verdict["failures"] as? [[String: Any]] ?? []).indices, id: \.self) { index in
                    let item = (verdict["failures"] as? [[String: Any]] ?? [])[index]
                    DisclosureGroup(item["test"] as? String ?? "test") {
                        Text(item["excerpt"] as? String ?? "").font(.caption.monospaced()).textSelection(.enabled)
                    }
                }
            }
        }
    }

    private func statusLabel(_ status: String) -> String {
        switch status {
        case "passed": return "réussi"
        case "failed": return "en échec"
        case "flaky": return "instable"
        case "timeout": return "délai dépassé"
        case "error": return "erreur d'exécution"
        default: return status
        }
    }

    private func run(_ level: String) {
        guard let root = project["root_path"] as? String ?? project["source_repository"] as? String else {
            state = .failed("Ce projet n'a pas de dossier enregistré.")
            return
        }
        state = .loading
        Task {
            let result = await RepriseCLI.run(["verify", "--project-root", root, "--level", level], timeout: 660)
            if let status = result["status"] as? String, ["passed", "failed", "flaky", "timeout", "error"].contains(status) {
                state = .ready(result)
            } else if let verdict = result["verdict"] as? [String: Any] {
                state = .ready(verdict)
            } else {
                state = .failed(failure(result))
            }
        }
    }
}

struct ProjectSummary: View {
    var project: [String: Any]
    var body: some View {
        Surface {
            Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 8) {
                row("Nom", project["name"] as? String)
                row("Identifiant", project["id"] as? String)
                row("Dossier de travail", project["root_path"] as? String)
                row("Dépôt source", project["source_repository"] as? String)
            }
        }
    }
    private func row(_ label: String, _ value: String?) -> some View {
        GridRow {
            Text(label).foregroundStyle(.secondary)
            Text(value ?? "non renseigné").textSelection(.enabled)
        }
    }
}

// MARK: - Gabarits (phases et cycle)

struct TemplatesPage: View {
    @State private var kind = "cycle_template"
    @State private var state: Loaded<[String: Any]> = .idle

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            PageIntro(what: "Les gabarits sont des modèles réutilisables : la suite des phases d'un projet, et les étapes du cycle de travail avec le rôle requis à chacune.",
                      why: "Un projet part d'un gabarit ; ses écarts restent propres au projet.")
            Picker("Gabarit", selection: $kind) {
                Text("Cycle de travail").tag("cycle_template")
                Text("Phases de projet").tag("project_template")
            }
            .pickerStyle(.segmented).labelsHidden().frame(maxWidth: 360)
            switch state {
            case .idle, .loading: InlineStatus(busy: true, message: "Lecture du catalogue…")
            case .failed(let message): FailureNote(message: message, retry: load)
            case .ready(let result): entries(result)
            }
        }
        .task(id: kind) { load() }
    }

    @ViewBuilder private func entries(_ result: [String: Any]) -> some View {
        let entries = result["entries"] as? [String: Any] ?? [:]
        ForEach(entries.keys.sorted(), id: \.self) { key in
            let entry = entries[key] as? [String: Any] ?? [:]
            let body = entry["body"] as? [String: Any] ?? [:]
            let items = (body["steps"] as? [[String: Any]]) ?? (body["phases"] as? [[String: Any]]) ?? []
            Surface {
                VStack(alignment: .leading, spacing: 8) {
                    HStack {
                        Text(body["name"] as? String ?? key).font(.headline)
                        Spacer()
                        StatusBadge(label: (entry["origin"] as? String) ?? "défaut", tone: .neutral, showsSymbol: false)
                    }
                    ForEach(items.indices, id: \.self) { index in
                        let item = items[index]
                        HStack(alignment: .firstTextBaseline) {
                            Text("\(index + 1).").font(.caption.monospacedDigit()).foregroundStyle(.secondary).frame(width: 22, alignment: .trailing)
                            Text(item["name"] as? String ?? item["id"] as? String ?? "")
                            if let roles = item["roles"] as? [String] {
                                Text("· " + roles.joined(separator: ", ")).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
            }
        }
    }

    private func load() {
        state = .loading
        Task {
            let result = await RepriseCLI.run(["catalog-list", "--kind", kind])
            state = result["status"] as? String == "ok" ? .ready(result) : .failed(failure(result))
        }
    }
}

// MARK: - Routage des requêtes : personas

struct PersonasPage: View {
    @State private var catalog: Loaded<[String: Any]> = .idle
    @State private var selected: String?
    @State private var routes: Loaded<[String: Any]> = .idle

    static let classText: [String: String] = [
        "rapide": "rapide : priorité à une route locale gratuite, sinon la moins chère.",
        "exigeant": "exigeant : exige un indice de qualité mesuré et suffisant.",
        "interactif": "interactif : exige une latence et un délai de première réponse mesurés et courts.",
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            PageIntro(what: "Un persona est un rôle (chercheur, relecteur…) tenu par une liste ordonnée de routes : harness, fournisseur et modèle.",
                      why: "Le routage automatique ne choisit jamais une route payée à l'usage. Une valeur « non mesuré » n'est jamais remplacée par zéro.")
            switch catalog {
            case .idle, .loading: InlineStatus(busy: true, message: "Lecture des personas…")
            case .failed(let message): FailureNote(message: message, retry: load)
            case .ready(let result):
                let entries = result["entries"] as? [String: Any] ?? [:]
                HStack(alignment: .top, spacing: 18) {
                    List(entries.keys.sorted(), id: \.self, selection: $selected) { key in
                        let body = (entries[key] as? [String: Any])?["body"] as? [String: Any] ?? [:]
                        VStack(alignment: .leading, spacing: 2) {
                            Text(body["name"] as? String ?? key)
                            Text(body["specialty"] as? String ?? "").font(.caption).foregroundStyle(.secondary).lineLimit(2)
                        }.tag(key)
                    }
                    .frame(width: 260, height: 360)
                    detail
                }
            }
        }
        .task { if case .idle = catalog { load() } }
        .onChange(of: selected) { _, key in if let key { loadRoutes(key) } }
    }

    @ViewBuilder private var detail: some View {
        switch routes {
        case .idle: Text("Choisissez un persona.").foregroundStyle(.secondary)
        case .loading: InlineStatus(busy: true, message: "Lecture des caractéristiques des modèles…")
        case .failed(let message): FailureNote(message: message)
        case .ready(let result):
            VStack(alignment: .leading, spacing: 12) {
                if result["measured"] as? Bool == false {
                    Label("Aucune mesure locale disponible : les caractéristiques des modèles n'ont pas encore été récupérées (#436).", systemImage: "info.circle")
                        .foregroundStyle(.secondary)
                }
                let rows = result["routes"] as? [[String: Any]] ?? []
                Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 8) {
                    GridRow {
                        Text("Route").font(.caption.weight(.semibold))
                        Term(text: "Prix", explanation: "Prix par million de jetons, corroboré par au moins deux sources.").font(.caption.weight(.semibold))
                        Term(text: "Qualité", explanation: "Indice de qualité publié par les classements externes.").font(.caption.weight(.semibold))
                        Term(text: "Latence", explanation: "Durée médiane d'une réponse, en millisecondes.").font(.caption.weight(.semibold))
                        Text("").font(.caption)
                    }
                    ForEach(rows.indices, id: \.self) { index in
                        let row = rows[index]
                        let metrics = row["metrics"] as? [String: Any] ?? [:]
                        GridRow {
                            Text(routeName(row["route"] as? [String: Any] ?? [:]))
                            metric(metrics["price_per_mtok"])
                            metric(metrics["quality_index"])
                            metric(metrics["latency_ms"])
                            if row["conflict"] as? Bool == true { StatusBadge(label: "sources en désaccord", tone: .attention) } else { Text("") }
                        }
                    }
                }
                let automatic = result["automatic"] as? [String: Any] ?? [:]
                if let taskClass = automatic["task_class"] as? String {
                    Surface {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("Routage automatique").font(.headline)
                            Text("Classe de tâche " + (Self.classText[taskClass] ?? taskClass)).font(.callout)
                            if let choice = automatic["choice"] as? String {
                                StatusBadge(label: "route choisie : " + choice, tone: .ok)
                            } else {
                                StatusBadge(label: automatic["note"] as? String ?? "aucune route choisie", tone: .attention)
                            }
                        }
                    }
                } else {
                    Text("Pas de classe de tâche : la première route disponible de la liste est utilisée.").font(.caption).foregroundStyle(.secondary)
                }
            }
        }
    }

    private func routeName(_ route: [String: Any]) -> String {
        [route["harness"], route["provider"], route["model"]].compactMap { $0 as? String }.joined(separator: " / ")
    }

    @ViewBuilder private func metric(_ value: Any?) -> some View {
        if let number = value as? Double { Text(String(format: "%.2f", number)).monospacedDigit() }
        else if let number = value as? Int { Text("\(number)").monospacedDigit() }
        else { Text("non mesuré").foregroundStyle(.secondary) }
    }

    private func load() {
        catalog = .loading
        Task {
            let result = await RepriseCLI.run(["catalog-list", "--kind", "persona"])
            catalog = result["status"] as? String == "ok" ? .ready(result) : .failed(failure(result))
            if selected == nil { selected = (result["entries"] as? [String: Any])?.keys.sorted().first }
        }
    }

    private func loadRoutes(_ key: String) {
        routes = .loading
        Task {
            let result = await RepriseCLI.run(["persona-routes", "--persona", key])
            routes = result["status"] as? String == "ok" ? .ready(result) : .failed(failure(result))
        }
    }
}

// MARK: - Hypervision : arrêts quota et saturation

struct StopsPage: View {
    @ObservedObject var app: App

    static let stateText: [String: (String, StatusTone)] = [
        "quota_confirmed": ("Quota épuisé (confirmé par le fournisseur)", .problem),
        "quota_candidate": ("Quota probablement épuisé (à confirmer)", .attention),
        "rate_limited": ("Serveur saturé ou limite de débit : nouvel essai prévu", .attention),
    ]

    var body: some View {
        let all: [[String: Any]] = app.snapshot["sessions"] as? [[String: Any]] ?? []
        let rows: [[String: Any]] = all.filter { Self.stateText[$0["state"] as? String ?? ""] != nil }
        VStack(alignment: .leading, spacing: 16) {
            PageIntro(what: "Le rôle premier de Reprise : repérer les sessions d'agents arrêtées parce qu'un quota est épuisé ou que le serveur d'inférence est saturé, et dire quand elles pourront reprendre.",
                      why: "Une échéance « fournisseur » vient du fournisseur ; « attente locale » est une estimation de Reprise.")
            if let coverage = app.snapshot["coverage"] as? [String: Any] {
                ForEach(coverage.keys.sorted(), id: \.self) { provider in
                    let value = coverage[provider] as? [String: Any] ?? [:]
                    let total = value["total"] as? Int ?? 0, read = value["recognized"] as? Int ?? 0
                    HStack {
                        Text("Journaux \(provider) lus").font(.callout)
                        StatusBadge(label: "\(read) sur \(total)", tone: read == total ? .ok : .attention, context: "Couverture \(provider)")
                    }
                }
            }
            if rows.isEmpty {
                Surface { Label("Aucun arrêt pour quota ou saturation dans les sessions récentes.", systemImage: "checkmark.circle") }
            } else {
                ForEach(rows.indices, id: \.self) { index in
                    let row = rows[index]
                    let (label, tone) = Self.stateText[row["state"] as? String ?? ""] ?? ("", .neutral)
                    Surface {
                        VStack(alignment: .leading, spacing: 6) {
                            HStack {
                                Text(row["title"] as? String ?? "Session").font(.headline).lineLimit(1)
                                Spacer()
                                Text(row["provider"] as? String ?? "").foregroundStyle(.secondary)
                            }
                            StatusBadge(label: label, tone: tone)
                            if let retry = row["retry_at"] as? Double {
                                Text("Reprise possible vers " + Date(timeIntervalSince1970: retry).formatted(date: .abbreviated, time: .shortened)
                                     + ((row["retry_source"] as? String) == "local_backoff" ? " (attente locale)" : " (échéance fournisseur)"))
                                    .font(.callout)
                            } else {
                                Text("Échéance inconnue : le fournisseur ne l'a pas donnée.").font(.callout).foregroundStyle(.secondary)
                            }
                            if let cwd = row["cwd"] as? String, !cwd.isEmpty { Text(cwd).font(.caption).foregroundStyle(.secondary).textSelection(.enabled) }
                        }
                    }
                }
            }
        }
    }
}
