import Foundation

// Conversations du chat Pilotage (#725) : données pures, gardées sur ce Mac. Testé seul par
// tests/swift/pilotage_core_main.swift : ni interface, ni processus, ni modèle.

/// Réglage proposé sous une réponse : rien ne change avant le clic sur `button`.
struct PilotageAction: Equatable, Codable {
    var button: String
    var service: String?  // service de Reprise, avec `operation`
    var operation: String?
    var sha: String?  // sinon : réglage recalculé depuis `request`, refusé s'il a changé
    var request: String
}

struct PilotageMessage: Identifiable, Equatable, Codable {
    enum Role: String, Codable { case user, assistant, notice }
    var id = UUID()
    var role: Role
    var text: String
    var route = ""
    var billing = ""
    var harness = ""
    var step = ""  // type de demande au moment de l'envoi, repris par « Réessayer »
    var pending = false
    var problem = false
    var stopped = false
    var key = ""  // réponse différée pas encore lue : clé à relire au lieu de renvoyer la question
    var started: Date?  // depuis votre envoi, essai du modèle local compris
    var seconds: Int?  // durée totale une fois la réponse affichée
    var instructions: String?  // empreinte des consignes du persona envoyées avec la question
    var local = false  // réponse du modèle local : « Demander à ASI1 » reste possible
    var action: PilotageAction?
    var calculations: [String]?  // opérations faites par la calculatrice pour cette réponse
    var handoff: String?  // modèle local essayé avant cet envoi, et pourquoi il a passé la main

    /// Un échange réel, à joindre comme contexte : ni attente, ni erreur, ni réponse arrêtée.
    var isExchange: Bool { role != .notice && !pending && !problem && !stopped }
}

/// Conversation ouverte chez le backend : la suite part sans recopier les échanges qu'il connaît.
struct PilotageThread: Equatable, Codable {
    var id: String
    var harness: String
    var route: String
    var last: UUID  // dernière réponse connue du backend
    var instructions: String?  // consignes du persona reçues à l'ouverture ; d'autres consignes ouvrent un nouveau fil
}

struct PilotageConversation: Identifiable, Equatable, Codable {
    static let contextLimit = 8000
    static let removedSecret = "[demande retirée : elle contenait un secret]"
    var id = UUID()
    var projectID: String
    var messages: [PilotageMessage] = []
    var thread: PilotageThread?
    var updated = Date.now
    var step: String?  // type de demande choisi dans cette conversation ; nil : automatique

    var title: String {
        let first = messages.first { $0.role == .user }?.text ?? "Nouvelle conversation"
        let line = first.split(whereSeparator: \.isNewline).first.map(String.init) ?? first
        return line.count > 60 ? String(line.prefix(60)) + "…" : line
    }

    /// Texte à envoyer pour la question `ask` : les échanges qui la précèdent, puis la question.
    /// `known` : dernière réponse déjà connue du backend, dont la suite seule est jointe.
    func text(asking ask: UUID, after known: UUID? = nil, limit: Int = contextLimit) -> String {
        guard let end = messages.firstIndex(where: { $0.id == ask }) else { return "" }
        let start = known.flatMap { id in messages.firstIndex { $0.id == id } }.map { $0 + 1 } ?? 0
        let question = messages[end].text
        guard start < end else { return question }
        var context = messages[start..<end].filter(\.isExchange)
            .map { ($0.role == .user ? "Vous : " : "Réponse : ") + $0.text }.joined(separator: "\n")
        guard !context.isEmpty else { return question }
        if context.count > limit { context = "…" + String(context.suffix(limit)) }
        return "Contexte (échanges précédents de cette conversation) :\n" + context + "\n\nNouvelle demande :\n" + question
    }

    /// Question à laquelle répond ce message.
    func question(before reply: UUID) -> PilotageMessage? {
        guard let index = messages.firstIndex(where: { $0.id == reply }) else { return nil }
        return messages[..<index].last { $0.role == .user }
    }
}

/// Fichier local (0600) des dernières conversations.
struct PilotageArchive: Codable {
    static let limit = 50
    static var url: URL {
        let chosen = ProcessInfo.processInfo.environment["REPRISE_STATE"].map { URL(fileURLWithPath: ($0 as NSString).expandingTildeInPath) }
        let folder = chosen ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Reprise")
        return folder.appendingPathComponent("pilotage-conversations.json")
    }
    static let interrupted = "Réponse interrompue par la fermeture de Reprise."
    var version = 1
    var conversations: [PilotageConversation]

    static func load(from url: URL) -> [PilotageConversation] {
        guard let data = try? Data(contentsOf: url) else { return [] }
        guard let archive = try? JSONDecoder().decode(PilotageArchive.self, from: data) else {
            // Illisible : mis de côté, jamais écrasé par la prochaine sauvegarde.
            try? FileManager.default.moveItem(at: url, to: url.appendingPathExtension("illisible-\(Int(Date.now.timeIntervalSince1970))"))
            return []
        }
        return archive.conversations.map { saved in
            var conversation = saved
            for index in conversation.messages.indices where conversation.messages[index].pending {
                conversation.messages[index].pending = false
                conversation.messages[index].stopped = true
                conversation.messages[index].text = interrupted
            }
            return conversation
        }
    }

    /// `unchecked` : questions que les règles n'ont pas encore lues ; elles peuvent contenir un secret (G2).
    static func save(_ conversations: [PilotageConversation], unchecked: Set<UUID> = [], to url: URL) throws {
        let safe = conversations.map { conversation in
            var copy = conversation
            copy.messages.removeAll { unchecked.contains($0.id) }
            return copy
        }
        let kept = safe.filter { !$0.messages.isEmpty }.sorted { $0.updated > $1.updated }.prefix(limit)
        let data = try JSONEncoder().encode(PilotageArchive(conversations: Array(kept)))
        let folder = url.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let draft = folder.appendingPathComponent(".\(url.lastPathComponent).\(UUID().uuidString)")
        guard FileManager.default.createFile(atPath: draft.path, contents: data, attributes: [.posixPermissions: 0o600]) else {
            throw CocoaError(.fileWriteUnknown)
        }
        guard rename(draft.path, url.path) == 0 else {
            try? FileManager.default.removeItem(at: draft)
            throw CocoaError(.fileWriteUnknown)
        }
    }
}
