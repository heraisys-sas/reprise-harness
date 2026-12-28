import Foundation
import FoundationModels

// Mode « Automatique » de Pilotage (demande opérateur 26/12) : le modèle local répond d'abord,
// s'il juge que la conversation suffit. Il ne lit ni le dépôt ni le web : toute question sur le
// projet, une donnée récente ou une action passe à ASI1. En cas d'erreur ou de doute, on passe aussi.

@Generable struct LocalReply {
    @Guide(description: "Vrai seulement si la réponse est certaine sans lire le projet, un fichier, le web ni une donnée récente")
    var suffisant: Bool
    @Guide(description: "Réponse complète, en français ; vide si suffisant est faux")
    var reponse: String
}

actor LocalResponder {
    static let instructions = """
    Tu es l'assistant de conversation de Reprise, une application qui suit des projets logiciels. \
    Tu n'as accès à aucun fichier, dépôt, ticket, journal ni site web, et tu ne peux rien exécuter. \
    Mets « suffisant » à vrai uniquement pour : une salutation, une reformulation, une traduction, le résumé d'un texte \
    fourni dans la demande, une question sur les échanges fournis, ou une connaissance générale stable et simple. \
    Mets « suffisant » à faux pour tout ce qui concerne l'état du projet, son code, ses fichiers, ses changements, \
    ses risques ou ses prochaines actions, pour une information récente, une analyse longue, une action à faire, ou au moindre doute. \
    N'invente jamais un fait.
    """

    /// La réponse locale, ou nil si la demande doit partir à ASI1. Délai borné à 20 s.
    func reply(to text: String) async -> String? {
        guard case .ready = RequestStructurer.modelState else { return nil }
        let answer = try? await withThrowingTaskGroup(of: LocalReply?.self) { group in
            group.addTask {
                let session = LanguageModelSession(instructions: Self.instructions)
                return try await session.respond(to: text, generating: LocalReply.self,
                                                 options: GenerationOptions(samplingMode: .greedy)).content
            }
            group.addTask { try await Task.sleep(for: .seconds(20)); return nil }
            let first = try await group.next() ?? nil
            group.cancelAll()
            return first
        }
        guard let answer, answer.suffisant else { return nil }
        let clean = answer.reponse.trimmingCharacters(in: .whitespacesAndNewlines)
        return clean.isEmpty ? nil : clean
    }
}
