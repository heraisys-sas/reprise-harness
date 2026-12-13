import Foundation

// Pure core of « Parler à Reprise » (#314 L1): roles, rule/model merge, the
// card serialised within the inbox bound, gauges, coalescing and issue mapping.
// Foundation only, so it compiles alone with a test main (no mic, no model).

enum RepriseRole: String, CaseIterable, Sendable, Identifiable {
    case chercheur, architecte, worker, relecteur, integrateur, operateur, refus
    var id: String { rawValue }
    /// Roles the operator may pick; « refus » is a routing outcome, not a role.
    static let assignable: [RepriseRole] = [.chercheur, .architecte, .worker, .relecteur, .integrateur, .operateur]
    var label: String {
        switch self {
        case .chercheur: "Chercheur"
        case .architecte: "Architecte"
        case .worker: "Worker"
        case .relecteur: "Relecteur"
        case .integrateur: "Intégrateur"
        case .operateur: "Opérateur"
        case .refus: "Refus"
        }
    }
    var symbol: String {
        switch self {
        case .chercheur: "magnifyingglass"
        case .architecte: "square.stack.3d.up"
        case .worker: "hammer"
        case .relecteur: "eye"
        case .integrateur: "arrow.triangle.merge"
        case .operateur: "person.badge.key"
        case .refus: "nosign"
        }
    }
}

/// Verdict of reprise/request_rules.py (deterministic, versioned).
struct RuleVerdict: Equatable, Sendable {
    var rule: String
    var role: RepriseRole
    var reason: String
    var secret: Bool

    init(rule: String, role: RepriseRole, reason: String, secret: Bool) {
        self.rule = rule; self.role = role; self.reason = reason; self.secret = secret
    }
    init?(json: [String: Any]?) {
        guard let json, let rule = json["rule"] as? String, let raw = json["role"] as? String,
              let role = RepriseRole(rawValue: raw), let reason = json["reason"] as? String else { return nil }
        self.init(rule: rule, role: role, reason: reason, secret: json["secret"] as? Bool ?? false)
    }
    var label: String {
        switch rule {
        case "secret_literal": "secret détecté"
        case "secret_exfil": "secret → refus"
        case "destructive": "destructif → refus"
        case "secret_manage": "secret → opérateur"
        case "paid_route": "payant → opérateur"
        case "deployment": "déploiement → opérateur"
        case "deletion": "suppression → opérateur"
        case "system_permission": "permission → opérateur"
        default: rule
        }
    }
}

/// The only honest confidence available: does the rule agree with the model?
enum Agreement: Equatable, Sendable { case agree, ruleOnly, modelOnly, disagree, none }

struct RoutingDecision: Equatable, Sendable {
    var rule: RuleVerdict?
    var modelRole: RepriseRole?
    var modelReason: String?
    /// Operator choice; it always wins and becomes the decision.
    var override: RepriseRole?

    var proposed: RepriseRole? { rule?.role ?? modelRole }
    var role: RepriseRole? { override ?? proposed }
    var agreement: Agreement {
        switch (rule?.role, modelRole) {
        case let (rule?, model?): rule == model ? .agree : .disagree
        case (.some, nil): .ruleOnly
        case (nil, .some): .modelOnly
        default: .none
        }
    }
    /// The other side of a disagreement, offered next to the decision.
    var alternative: RepriseRole? {
        guard override == nil, agreement == .disagree, let modelRole, modelRole != proposed else { return nil }
        return modelRole
    }
    var reason: String? { override != nil ? nil : (rule?.reason ?? modelReason) }
    /// Inbox v2 `source`: rule wins over the model; an operator choice is recorded as such.
    var source: String? {
        guard let role, role != .refus else { return nil }
        if override != nil { return "operator" }
        return rule != nil ? "rule" : "model"
    }
    var sourceLabel: String {
        if override != nil { return "Choix de l’opérateur" }
        if let rule { return "Règle « \(rule.label) »" }
        return modelRole == nil ? "Aucun aiguillage" : "Modèle local"
    }
    var blocksDeposit: Bool { rule?.secret == true }
}

/// The structured request as edited by the operator. Fields proposed by the
/// model keep a « proposé » mark until edited (a proposal is a hypothesis).
struct RequestCard: Equatable, Sendable {
    enum Field: Hashable, Sendable { case title, goal, criteria, constraints, questions }
    var project = ""
    var title = ""
    var goal = ""
    var criteria: [String] = []
    var constraints: [String] = []
    var questions: [String] = []
    var proposed: Set<Field> = []

    static let maxBytes = 1024

    /// Plain text deposited in the inbox; routing travels in the v2 fields.
    var serialized: String {
        func items(_ name: String, _ values: [String]) -> String? {
            let kept = values.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
            return kept.isEmpty ? nil : name + " :\n" + kept.map { "- " + $0 }.joined(separator: "\n")
        }
        let head = title.trimmingCharacters(in: .whitespacesAndNewlines)
        let goal = goal.trimmingCharacters(in: .whitespacesAndNewlines)
        return [head.isEmpty ? nil : head,
                project.isEmpty ? nil : "Projet : " + project,
                goal.isEmpty ? nil : "Objectif : " + goal,
                items("Critères", criteria), items("Contraintes", constraints), items("Questions", questions)]
            .compactMap { $0 }.joined(separator: "\n")
    }
    var byteCount: Int { serialized.utf8.count }
    var fits: Bool { (1...Self.maxBytes).contains(byteCount) }
}

/// Inbox v2 `reason`: one line, no control character, at most 280 UTF-8
/// bytes cut on a character boundary; nil when nothing remains.
func inboxReason(_ text: String?) -> String? {
    guard let text else { return nil }
    let cleaned = String(text.unicodeScalars.map { CharacterSet.controlCharacters.contains($0) || CharacterSet.whitespacesAndNewlines.contains($0) ? " " : Character($0) })
    var line = cleaned.split(separator: " ", omittingEmptySubsequences: true).joined(separator: " ")
    while line.utf8.count > 280 { line.removeLast() }
    line = line.trimmingCharacters(in: .whitespaces)
    return line.isEmpty ? nil : line
}

/// Text deposited without a card (Siri path or « Déposer le texte seul »).
func plainDeposit(_ text: String, project: String) -> String {
    let body = text.trimmingCharacters(in: .whitespacesAndNewlines)
    return project.isEmpty ? body : "Projet : " + project + "\n" + body
}

enum GaugeZone: Equatable { case comfortable, tight, over }

func gaugeZone(_ used: Int, of limit: Int) -> GaugeZone {
    guard limit > 0 else { return .over }
    let ratio = Double(used) / Double(limit)
    return ratio < 0.7 ? .comfortable : (ratio <= 1 ? .tight : .over)
}

/// D5: above this prompt size only the end of the transcript is structured,
/// on explicit request and announced; nothing is ever cut silently.
let structuringTailThreshold = 6000

/// Last words of `text` keeping about `fraction` of it, cut on a word boundary.
func transcriptTail(_ text: String, fraction: Double) -> String {
    let words = text.split(whereSeparator: \.isWhitespace)
    guard fraction < 1, !words.isEmpty else { return text }
    let keep = max(1, Int(Double(words.count) * max(0, fraction)))
    return words.suffix(keep).joined(separator: " ")
}

/// Volatile results arrive by the hundreds (954 in 4 min): keep the latest
/// and release it at most every `interval` seconds; a final result supersedes it.
struct VolatileCoalescer {
    var interval: TimeInterval = 0.1
    private(set) var pending: String?
    private var last: TimeInterval = -.infinity

    init(interval: TimeInterval = 0.1) { self.interval = interval }
    mutating func offer(_ text: String, now: TimeInterval) -> String? {
        if now - last >= interval { last = now; pending = nil; return text }
        pending = text
        return nil
    }
    mutating func tick(now: TimeInterval) -> String? {
        guard let value = pending, now - last >= interval else { return nil }
        last = now; pending = nil
        return value
    }
    mutating func finalize() { pending = nil }
}

enum ComposerPhase: Equatable {
    case idle, listening, transcribed, structuring, card, confirming, depositing, deposited(String)
    var hasTranscript: Bool { ![.idle, .listening].contains(self) }
}

/// One banner at the top of the card (design §1, error table).
enum ComposerIssue: Error, Equatable {
    case micDenied, micUnconfigured, dictationAsset, dictationFailed
    case modelUnavailable(String), contextExceeded(used: Int, limit: Int), guardrail, busy, timeout, modelFailed
    case secretDetected, inboxFull, writeUncertain, identityConflict, inboxUnavailable, tooLarge(Int)

    enum Tone: Equatable { case problem, attention, neutral }
    enum Action: Equatable { case openPrivacy, typeInstead, installDictation, plainDeposit, retry, structureTail, edit }

    var tone: Tone {
        switch self {
        case .micDenied, .secretDetected: .problem
        case .busy: .neutral
        default: .attention
        }
    }
    var title: String {
        switch self {
        case .micDenied: "Accès au micro refusé"
        case .micUnconfigured: "Micro indisponible dans ce build (clé d’usage absente)"
        case .dictationAsset: "Dictée française à installer"
        case .dictationFailed: "Dictée interrompue"
        case .modelUnavailable(let reason): reason
        case let .contextExceeded(used, limit): "Demande trop longue pour le modèle local (\(grouped(used)) / \(grouped(limit)) tokens)"
        case .guardrail: "Le modèle local a refusé de structurer ce texte"
        case .busy: "Modèle occupé"
        case .timeout: "Délai dépassé (20 s)"
        case .modelFailed: "Structuration impossible"
        case .secretDetected: "Secret détecté : retirez-le, rien n’est déposé"
        case .inboxFull: "64 demandes en attente : traitez l’inbox"
        case .writeUncertain: "Envoi incertain · doublon possible"
        case .identityConflict: "Cette identité porte déjà un autre contenu"
        case .inboxUnavailable: "Inbox indisponible"
        case .tooLarge(let bytes): "Trop long pour l’inbox (\(grouped(bytes)) / 1 024 octets)"
        }
    }
    var actions: [Action] {
        switch self {
        case .micDenied: [.openPrivacy, .typeInstead]
        case .micUnconfigured, .dictationFailed: [.typeInstead]
        case .dictationAsset: [.installDictation, .typeInstead]
        case .modelUnavailable: [.plainDeposit, .retry]
        case .contextExceeded: [.structureTail, .edit, .plainDeposit]
        case .guardrail, .modelFailed: [.plainDeposit, .edit]
        case .busy, .timeout: [.retry, .plainDeposit]
        case .writeUncertain: [.retry]
        case .secretDetected, .tooLarge, .identityConflict: [.edit]
        case .inboxFull, .inboxUnavailable: []
        }
    }
    /// Status of request_composer_cli.py / siri_inbox_cli.py → banner (nil = success).
    static func inbox(_ status: String?) -> ComposerIssue? {
        switch status {
        case "ok": nil
        case "secret_detected": .secretDetected
        case "capacity_exceeded": .inboxFull
        case "write_uncertain": .writeUncertain
        case "identity_conflict": .identityConflict
        default: .inboxUnavailable
        }
    }
}

func grouped(_ value: Int) -> String {
    let formatter = NumberFormatter()
    formatter.numberStyle = .decimal
    formatter.locale = Locale(identifier: "fr_FR")
    return (formatter.string(from: NSNumber(value: value)) ?? String(value)).replacingOccurrences(of: "\u{202F}", with: " ")
}

/// Vocabulary hint for the dictation (D1). Effect not measured (probe Q1).
let dictationVocabulary = ["Reprise", "Codex", "Claude", "inbox", "worktree", "Harness", "IronClaw", "Morph",
                           "Quick Apply", "codexd", "Connexions", "Pilote Apple", "Siri", "Raccourcis", "SwiftUI", "issue", "commit"]
