# `reprise/swift/Composer`

Compositeur / panneau de saisie rapide et dictée locale intégré à `Reprise.app`.

## Contenu
- `ComposerCore.swift` : noyau logique testable indépendamment (testé via `reprise/tests/swift/composer_core_main.swift`).
- `ComposerModel.swift` : état observable du panneau.
- `ComposerPanel.swift`, `ComposerView.swift` : fenêtre `NSPanel` AppKit et vue SwiftUI associée.
- `DictationEngine.swift` : dictée locale.
- `LocalResponder.swift` : réponse du modèle Apple local au Pilotage, qui pose les calculs sans les faire (la calculatrice de Reprise les fait).
- `RequestStructurer.swift` : structuration locale de la demande.

## Concepts clés
- Conception liée : [`../../../docs/design/apple-intelligence-ui.md`](../../../docs/design/apple-intelligence-ui.md).
