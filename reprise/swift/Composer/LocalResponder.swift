import Foundation
import FoundationModels

// Mode « Automatique » de Pilotage (demande opérateur 26/12) : le modèle local répond d'abord,
// si la demande n'exige rien d'autre que la conversation. Il ne lit ni le dépôt ni le web : toute question sur le
// projet, une donnée récente ou une action passe à ASI1. En cas d'erreur ou de doute, on passe aussi.
// Il ne calcule pas de tête : il pose l'opération, la calculatrice de Reprise la fait (demande opérateur 28/12).

/// Le modèle classe d'abord la demande : lui demander si sa réponse « suffit » lui faisait refuser une simple
/// reformulation (essais du 28/12). Seul `rien` reste sur le Mac.
@Generable enum LocalNeed: String {
    case rien, projet, actualite, action, analyse

    var reason: String {
        switch self {
        case .rien: "réponse vide"
        case .projet: "la question touche au projet"
        case .actualite: "il faut une information récente"
        case .action: "il y a une action à faire"
        case .analyse: "il faut une analyse plus poussée"
        }
    }
}

@Generable struct LocalReply {
    @Guide(description: "Ce que la demande exige en plus du texte fourni et de connaissances générales")
    var besoin: LocalNeed
    @Guide(description: "Réponse complète et courte, en français ; vide si besoin n'est pas « rien »")
    var reponse: String
}

/// `passed` : la demande doit partir à ASI1, avec la raison affichée dans le chat.
enum LocalOutcome: Sendable {
    case answered(LocalAnswer)
    case passed(String)
}

struct LocalAnswer: Sendable {
    let text: String
    let calculations: [PilotageCalculation]
}

/// Opérations faites pendant une réponse ; le modèle peut appeler l'outil plusieurs fois.
actor CalculationLog {
    private(set) var entries: [PilotageCalculation] = []
    func add(_ calculation: PilotageCalculation) { if !entries.contains(calculation) { entries.append(calculation) } }
}

struct CalculatorTool: Tool {
    let name = "calculatrice"
    let description = "Calcule une expression arithmétique et rend le résultat exact"
    let log: CalculationLog

    @Generable struct Arguments {
        @Guide(description: "Expression avec des nombres, + - * / ^ % et des parenthèses, sans unité ni texte. Exemple : 3 * 49 - 20 %")
        var expression: String
    }

    func call(arguments: Arguments) async throws -> String {
        guard let calculation = PilotageCalculator.evaluate(arguments.expression) else {
            return "Expression refusée : seulement des nombres, + - * / ^ % et des parenthèses, sans division par zéro."
        }
        if calculation.operands.count > 1 { await log.add(calculation) }  // « 1 » seul n'est pas un calcul à montrer
        return calculation.text
    }
}

actor LocalResponder {
    static let instructions = """
    Tu es l'assistant de conversation de Reprise, une application qui suit des projets logiciels. \
    Tu n'as accès à aucun fichier, dépôt, ticket, journal ni site web, et ton seul outil est la calculatrice. \
    Ne calcule jamais de tête : pour tout calcul, appelle la calculatrice, puis réponds avec le résultat qu'elle a rendu. \
    Pour retrouver un montant avant une taxe ou une remise de t %, divise au lieu de retrancher : un prix hors taxes est \
    TTC / (1 + t / 100), un prix avant remise est le prix remisé / (1 - t / 100). \
    Choisis « besoin » d'après la demande seule. \
    « rien » : une salutation, un remerciement, une reformulation, une correction, une traduction, le résumé d'un texte fourni, \
    une idée de nom ou de titre, une question sur les échanges fournis, un calcul, ou une notion générale et stable, informatique comprise. \
    « projet » : l'état du projet suivi, son code, ses fichiers, ses tickets, ses agents, ses changements, ses risques, ou Reprise elle-même. \
    « actualite » : une information récente ou un prix. « action » : quelque chose à faire, modifier, lancer ou résoudre. \
    « analyse » : un travail long ou un avis d'expert. En cas de doute sur un fait, ne choisis pas « rien ». \
    N'invente jamais un fait.
    """

    /// Contexte joint : au-delà, le petit modèle ralentit et confond les anciens échanges avec la demande.
    static let contextLimit = 2000
    private static let options = GenerationOptions(samplingMode: .greedy, maximumResponseTokens: 600)

    /// La réponse locale, ou la raison de passer à ASI1. Délai borné à 20 s.
    /// `text` : la demande et ses échanges précédents ; `request` : la demande seule.
    func reply(to text: String, request: String) async -> LocalOutcome {
        guard case .ready = RequestStructurer.modelState else { return .passed("indisponible sur ce Mac") }
        let log = CalculationLog()
        let answer: LocalReply?
        do {
            answer = try await withThrowingTaskGroup(of: LocalReply?.self) { group in
                group.addTask {
                    let session = LanguageModelSession(tools: [CalculatorTool(log: log)], instructions: Self.instructions)
                    let reply = try await session.respond(to: text, generating: LocalReply.self, options: Self.options).content
                    let calculations = await log.entries
                    guard reply.besoin == .rien,
                          !PilotageCalculator.supports(reply.reponse, to: request, given: text, calculations: calculations) else { return reply }
                    // Calcul fait de tête : une seule seconde chance, bien plus courte qu'un passage par ASI1.
                    return try await session.respond(to: "Refais ce calcul en appelant la calculatrice, puis réponds à la demande.",
                                                     generating: LocalReply.self, options: Self.options).content
                }
                group.addTask { try await Task.sleep(for: .seconds(20)); return nil }
                let first = try await group.next() ?? nil
                group.cancelAll()
                return first
            }
        } catch { return .passed("il n'a pas abouti") }
        guard let answer else { return .passed("trop lent") }
        let clean = answer.reponse.trimmingCharacters(in: .whitespacesAndNewlines)
        let calculations = await log.entries
        // Une réponse qui donne le résultat de la calculatrice suffit, même si le modèle en doute.
        guard answer.besoin == .rien || calculations.last.map({ PilotageCalculator.states(clean, $0) }) == true, !clean.isEmpty else {
            return .passed(answer.besoin.reason)
        }
        guard PilotageCalculator.supports(clean, to: request, given: text, calculations: calculations) else {
            return .passed("calcul non vérifié")
        }
        return .answered(LocalAnswer(text: clean, calculations: calculations))
    }
}
