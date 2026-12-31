import Foundation
import FoundationModels

// Mode « Automatique » de Pilotage (demande opérateur 26/12) : le modèle local répond d'abord,
// s'il juge que la conversation suffit. Il ne lit ni le dépôt ni le web : toute question sur le
// projet, une donnée récente ou une action passe à ASI1. En cas d'erreur ou de doute, on passe aussi.
// Il ne calcule pas de tête : il pose l'opération, la calculatrice de Reprise la fait (demande opérateur 28/12).

@Generable struct LocalReply {
    @Guide(description: "Vrai seulement si la réponse est certaine sans lire le projet, un fichier, le web ni une donnée récente")
    var suffisant: Bool
    @Guide(description: "Réponse complète, en français ; vide si suffisant est faux")
    var reponse: String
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
    Mets « suffisant » à vrai uniquement pour : une salutation, une reformulation, une traduction, le résumé d'un texte \
    fourni dans la demande, une question sur les échanges fournis, un calcul fait avec la calculatrice, ou une connaissance générale stable et simple. \
    Mets « suffisant » à faux pour tout ce qui concerne l'état du projet, son code, ses fichiers, ses changements, \
    ses risques ou ses prochaines actions, pour une information récente, une analyse longue, une action à faire, ou au moindre doute. \
    N'invente jamais un fait.
    """

    /// La réponse locale, ou nil si la demande doit partir à ASI1. Délai borné à 20 s.
    /// `text` : la demande et ses échanges précédents ; `request` : la demande seule.
    func reply(to text: String, request: String) async -> LocalAnswer? {
        guard case .ready = RequestStructurer.modelState else { return nil }
        let log = CalculationLog()
        let answer = try? await withThrowingTaskGroup(of: LocalReply?.self) { group in
            group.addTask {
                let session = LanguageModelSession(tools: [CalculatorTool(log: log)], instructions: Self.instructions)
                let options = GenerationOptions(samplingMode: .greedy)
                let reply = try await session.respond(to: text, generating: LocalReply.self, options: options).content
                let calculations = await log.entries
                guard reply.suffisant,
                      !PilotageCalculator.supports(reply.reponse, to: request, given: text, calculations: calculations) else { return reply }
                // Calcul fait de tête : une seule seconde chance, bien plus courte qu'un passage par ASI1.
                return try await session.respond(to: "Refais ce calcul en appelant la calculatrice, puis réponds à la demande.",
                                                 generating: LocalReply.self, options: options).content
            }
            group.addTask { try await Task.sleep(for: .seconds(20)); return nil }
            let first = try await group.next() ?? nil
            group.cancelAll()
            return first
        }
        guard let answer else { return nil }
        let clean = answer.reponse.trimmingCharacters(in: .whitespacesAndNewlines)
        let calculations = await log.entries
        // Une réponse qui donne le résultat de la calculatrice suffit, même si le modèle en doute.
        guard answer.suffisant || calculations.last.map({ PilotageCalculator.states(clean, $0) }) == true, !clean.isEmpty,
              PilotageCalculator.supports(clean, to: request, given: text, calculations: calculations) else { return nil }
        return LocalAnswer(text: clean, calculations: calculations)
    }
}
