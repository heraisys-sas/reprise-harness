import Foundation
import FoundationModels

// Mode « Automatique » de Pilotage (demande opérateur 26/12) : le modèle local répond d'abord,
// si la demande n'exige rien d'autre que la conversation. Il ne lit ni le dépôt ni le web : toute question sur le
// projet, une donnée récente ou une action passe à ASI1. En cas d'erreur ou de doute, on passe aussi.
// Il ne calcule pas de tête : il pose l'opération, la calculatrice de Reprise la fait (demande opérateur 28/12).

/// Le modèle trie d'abord la demande : lui demander si sa réponse « suffit » lui faisait refuser une simple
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
    @Guide(description: "La réponse à la demande, prête à lire, sans préambule")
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
    /// Premier appel : une catégorie, sans outil ni réponse, pour passer la main vite.
    static let triage = """
    Tu tries les demandes adressées à un assistant qui ne voit ni fichier, ni dépôt, ni ticket, ni site web. \
    Ne réponds jamais à la demande : donne seulement sa catégorie. \
    « rien » : la demande contient tout ce qu'il faut ou relève de connaissances générales. Salutation, remerciement, texte donné à \
    corriger, reformuler, traduire ou résumer, idée de nom ou de titre, calcul dont les nombres sont donnés, définition ou comparaison \
    de notions connues, informatique comprise. Un texte donné à transformer reste « rien » même s'il parle d'un projet. \
    « projet » : il faudrait voir le projet de l'utilisateur ou Reprise : état, code, fichiers, issues, PR, tickets, agents, connexions, \
    changements, risques, auteurs, ou ce que Reprise fait. \
    « action » : il faudrait agir sur le projet ou l'application : corriger un bug, créer, modifier, lancer, résoudre. \
    « actualite » : prix, version, météo, nouvelle ou autre fait qui change. « analyse » : audit, plan ou avis d'expert. \
    Exemples. « résume ce texte : … » : rien. « trouve un nom pour une fonction de tri » : rien. \
    « qu'est-ce qu'un commit ? » : rien. « combien de tickets sont ouverts ? » : projet. \
    « que sait faire Reprise ? » : projet. « lesquels sont bloqués ? » : projet. « répare l'affichage » : action. \
    « quelle est la dernière version de Python ? » : actualite. « audite la sécurité du code » : analyse. \
    En cas de doute, ne choisis pas « rien ».
    """

    /// Second appel, ou le seul quand les règles de Reprise ont reconnu une demande simple.
    static let instructions = """
    Tu es un assistant de conversation. Tu ne vois ni fichier, ni dépôt, ni ticket, ni site web. \
    Réponds en français, sauf traduction demandée, en peu de mots et sans préambule. \
    Pour corriger, reformuler, traduire ou résumer, garde exactement le sens, négations comprises, et n'ajoute rien. \
    La calculatrice sert seulement aux calculs. Ne calcule jamais de tête : appelle-la, puis donne le résultat qu'elle a rendu. \
    Pour retrouver un montant avant une taxe ou une remise de t %, divise au lieu de retrancher : un prix hors taxes est \
    TTC / (1 + t / 100), un prix avant remise est le prix remisé / (1 - t / 100). \
    N'invente jamais un fait. Si la réponse dépend d'une information que tu n'as pas, réponds seulement : PASSE.
    """

    /// Contexte joint : au-delà, le petit modèle ralentit et confond les anciens échanges avec la demande.
    static let contextLimit = 1000
    private static let triageOptions = GenerationOptions(samplingMode: .greedy, maximumResponseTokens: 40)
    private static let options = GenerationOptions(samplingMode: .greedy, maximumResponseTokens: 500)
    private static let again = "Refais ce calcul en appelant la calculatrice, puis réponds à la demande."

    /// La réponse locale, ou la raison de passer à ASI1. Délai borné à 20 s.
    /// `text` : la demande et ses échanges précédents ; `request` : la demande seule ; `simple` : rien à trier.
    func reply(to text: String, request: String, simple: Bool) async -> LocalOutcome {
        guard case .ready = RequestStructurer.modelState else { return .passed("indisponible sur ce Mac") }
        do {
            let outcome = try await withThrowingTaskGroup(of: LocalOutcome?.self) { group in
                group.addTask { try await Self.answer(simple ? request : text, request: request, simple: simple) }
                group.addTask { try await Task.sleep(for: .seconds(20)); return nil }
                let first = try await group.next() ?? nil
                group.cancelAll()
                return first
            }
            return outcome ?? .passed("trop lent")
        } catch { return .passed("il n'a pas abouti") }
    }

    private static func answer(_ text: String, request: String, simple: Bool) async throws -> LocalOutcome {
        if !simple {
            let need = try await LanguageModelSession(instructions: triage)
                .respond(to: text, generating: LocalNeed.self, options: triageOptions).content
            guard need == .rien else { return .passed(need.reason) }
        }
        let log = CalculationLog()
        let session = LanguageModelSession(tools: [CalculatorTool(log: log)], instructions: instructions)
        var clean = try await say(text, in: session)
        if !PilotageCalculator.supports(clean, to: request, given: text, calculations: await log.entries) {
            // Calcul fait de tête : une seule seconde chance, bien plus courte qu'un passage par ASI1.
            clean = try await say(again, in: session)
        }
        let calculations = await log.entries
        guard !clean.isEmpty, !clean.contains("PASSE") else { return .passed("il lui manque une information") }
        // Appel d'outil raté, rendu comme du texte par le modèle : jamais affiché.
        guard !clean.contains("<ctrl"), !clean.contains("expression:") else { return .passed("réponse illisible") }
        guard PilotageCalculator.supports(clean, to: request, given: text, calculations: calculations) else { return .passed("calcul non vérifié") }
        return .answered(LocalAnswer(text: clean, calculations: calculations))
    }

    private static func say(_ text: String, in session: LanguageModelSession) async throws -> String {
        try await session.respond(to: text, generating: LocalReply.self, options: options).content.reponse
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }
}
