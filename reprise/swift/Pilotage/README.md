# `reprise/swift/Pilotage`

Composants SwiftUI de l'interface de chat Pilotage (hébergée par `reprise/swift/PilotageChat.swift`).

## Contenu
- `PilotageModel.swift` : modèle d'état de la session de chat.
- `PilotageConversation.swift` : représentation et gestion de l'historique local.
- `PilotageComposerView.swift` : champ de saisie et envoi.
- `PilotageMessageView.swift`, `PilotageMarkdown.swift`, `PilotageMarkdownView.swift` : affichage des messages et rendu Markdown.
- `PilotageRequestCard.swift` : carte de suivi des demandes et statuts.
- `PilotageAvancement.swift` : bandeau « Avancement des étapes » (#851) — étape (etape:) et phase (phase:) des issues suivies, déplacement par le chemin audité du Kanban (proposition puis Touch ID, #439/#445).

## Concepts clés
- Test noyau : `reprise/tests/swift/pilotage_core_main.swift`.
- Contrats et règles du canal Pilotage : [`../../../docs/contracts/DELEGATION-CHANNELS.md`](../../../docs/contracts/DELEGATION-CHANNELS.md).
