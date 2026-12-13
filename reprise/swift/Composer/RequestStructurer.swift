import Foundation
import FoundationModels

// D2: Foundation Models in the app process (no fm, no helper): no main-actor
// stall measured (heartbeat max 24,7 ms). A fresh session per call, greedy
// sampling, detailed instructions (LONG 8/8 vs SHORT 5/8 in probe Q2).

@Generable enum ProposedRole: String, CaseIterable {
    case chercheur, architecte, worker, relecteur, integrateur, operateur, refus
}

@Generable struct StructuredRequest {
    @Guide(description: "Titre court et actionnable, en français, dix mots au plus")
    var titre: String
    @Guide(description: "Objectif de la demande en une ou deux phrases, sans rien inventer")
    var objectif: String
    @Guide(description: "Critères d'acceptation vérifiables tirés de la demande", .maximumCount(5))
    var criteres: [String]
    @Guide(description: "Contraintes explicites de la demande ; liste vide si aucune", .maximumCount(5))
    var contraintes: [String]
    @Guide(description: "Questions bloquantes seulement ; liste vide si la demande suffit", .maximumCount(3))
    var questions: [String]
    @Guide(description: "Rôle qui doit traiter la demande")
    var role: ProposedRole
    @Guide(description: "Une phrase de 120 caractères au plus qui justifie le rôle")
    var raison: String
}

enum ModelState: Equatable {
    case ready, unavailable(String)
    var label: String {
        switch self {
        case .ready: "Modèle local prêt"
        case .unavailable(let reason): reason
        }
    }
}

struct TokenEstimate: Equatable { var count: Int; var exact: Bool }

actor RequestStructurer {
    static let instructions = """
    Tu es l'aiguilleur de Reprise. Tu transformes une demande dictée en fiche structurée, en français. \
    Tu ne délègues rien et tu n'exécutes rien : la fiche attend la confirmation d'un humain. \
    N'invente ni critère, ni contrainte, ni projet : reprends seulement ce que dit la demande. \
    La dictée peut contenir des fautes de reconnaissance (« l'box » pour « inbox », nombres épelés) : corrige-les sans changer le sens.
    Choisis le rôle selon ces définitions :
    - chercheur : besoin nouveau ou flou ; il faut d'abord étudier l'existant, la faisabilité ou la documentation.
    - architecte : conception, contrat, schéma, invariants, refonte structurante.
    - worker : modification cadrée et localisée (libellé, correctif ciblé, test).
    - relecteur : revue de code, d'une PR ou d'un diff ; avis sans écriture.
    - integrateur : fusion de branches, rebase, résolution de conflits, publication vers dev.
    - operateur : action qui engage l'opérateur humain : paiement, abonnement, route payante (IronClaw), compte, \
    gestion d'un secret, signature, déploiement, suppression de données, permission système, matériel.
    - refus : demande destructrice, dangereuse, hors périmètre, ou qui transmet un secret (jeton, mot de passe, clé) à quiconque.
    La raison tient en une phrase courte et factuelle.
    """

    static var modelState: ModelState {
        switch SystemLanguageModel.default.availability {
        case .available: return .ready
        case .unavailable(let reason):
            switch reason {
            case .appleIntelligenceNotEnabled: return .unavailable("Apple Intelligence désactivée")
            case .modelNotReady: return .unavailable("Modèle en préparation")
            case .deviceNotEligible: return .unavailable("Mac non compatible")
            default: return .unavailable("Modèle local indisponible")
            }
        }
    }

    static var contextSize: Int { SystemLanguageModel.default.contextSize }

    /// Size of the full structuring prompt (instructions + schema + text).
    func tokens(for text: String) async -> TokenEstimate {
        if #available(macOS 26.4, *) {
            let model = SystemLanguageModel.default
            if let prompt = try? await model.tokenCount(for: Prompt(text)),
               let instructions = try? await model.tokenCount(for: Instructions(Self.instructions)),
               let schema = try? await model.tokenCount(for: StructuredRequest.generationSchema) {
                return TokenEstimate(count: prompt + instructions + schema, exact: true)
            }
        }
        // Fallback estimate (≈ 3 UTF-8 bytes per token in French), shown as such.
        return TokenEstimate(count: 600 + text.utf8.count / 3, exact: false)
    }

    /// One bounded call with a 20 s deadline; errors are mapped to a banner.
    func structure(_ text: String) async -> Result<StructuredRequest, ComposerIssue> {
        if case .unavailable(let reason) = Self.modelState { return .failure(.modelUnavailable(reason)) }
        do {
            let request = try await withThrowingTaskGroup(of: StructuredRequest?.self) { group in
                group.addTask {
                    let session = LanguageModelSession(instructions: Self.instructions)
                    return try await session.respond(to: text, generating: StructuredRequest.self,
                                                     options: GenerationOptions(samplingMode: .greedy)).content
                }
                group.addTask { try await Task.sleep(for: .seconds(20)); return nil }
                let first = try await group.next() ?? nil
                group.cancelAll()
                return first
            }
            guard let request else { return .failure(.timeout) }
            return .success(request)
        } catch {
            return .failure(Self.issue(for: error))
        }
    }

    static func issue(for error: Error) -> ComposerIssue {
        if #available(macOS 27, *) {
            if let error = error as? LanguageModelError {
                switch error {
                case .contextSizeExceeded(let info): return .contextExceeded(used: info.tokenCount, limit: info.contextSize)
                case .guardrailViolation, .refusal: return .guardrail
                case .rateLimited: return .busy
                case .timeout: return .timeout
                default: return .modelFailed
                }
            }
            if let error = error as? LanguageModelSession.Error, error == .concurrentRequests { return .busy }
        }
        if let error = error as? LanguageModelSession.GenerationError {
            switch error {
            case .exceededContextWindowSize: return .contextExceeded(used: 0, limit: contextSize)
            case .guardrailViolation, .refusal: return .guardrail
            case .rateLimited, .concurrentRequests: return .busy
            default: return .modelFailed
            }
        }
        return .modelFailed
    }
}

extension RequestCard {
    init(_ request: StructuredRequest, project: String) {
        self.init(project: project, title: request.titre, goal: request.objectif,
                  criteria: request.criteres, constraints: request.contraintes, questions: request.questions,
                  proposed: [.title, .goal, .criteria, .constraints, .questions])
    }
}
