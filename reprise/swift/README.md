# `reprise/swift`

Sources SwiftUI/AppKit de l'application macOS native `Reprise.app` et des exécutables auxiliaires (`Vault`, `Embedding`, `FoundationExplain`, etc.).

## Contenu principal
- **Coquille et vues** : `Native.swift`, `Dashboard.swift`, `AgentMap.swift`, `HistoryGraph.swift`, `HistoryPage.swift`, `BrandMark.swift`, `ConnectorCard.swift`, `EcosystemStatus.swift`, `Integrations.swift`, `ProjectsUI.swift`, `ProjectsEditors.swift`, `ServicesPage.swift`, `StateSetup.swift`, `TokensPage.swift`, `ClonedApps.swift`.
- **Services et ponts système** : `ChildService.swift`, `CodexDaemon.swift`, `IronClawConnection.swift`, `Presence.swift`, `RelayKey.swift`, `RepriseProcess.swift`, `SchedulerService.swift`, `Vault.swift`, `Intents.swift`.
- **Helpers compilés à part** : `Embedding.swift` (NLEmbedding pour recherche privée), `FoundationExplain.swift` (diagnostic/explication via `/usr/bin/fm`).
- **Sous-modules** : [`Composer/`](Composer/README.md) (panneau vocal / structuration) et [`Pilotage/`](Pilotage/README.md) (chat Pilotage et rendu Markdown).

## Concepts clés
- L'inventaire des sources Swift est vérifié par `reprise/tests/test_native_sources.py`.
- Les clés Trousseau et la logique de chiffrement AES-256-GCM vivent dans `Vault.swift` (la clé ne transite jamais vers Python).
