# Apple Intelligence dans l’interface de Reprise (#314)

Étude de conception UI et d’architecture SwiftUI. Elle couvre quatre fonctions : « Parler à Reprise » (voix, puis fiche, puis aiguillage, puis inbox), la recherche sémantique « déjà résolu ? », les actions Siri, Spotlight et Raccourcis, et l’affichage de l’aiguilleur et des capacités Apple.
Maquette : [`apple-intelligence-mockup.html`](apple-intelligence-mockup.html), un fichier autonome en clair et sombre, avec données fictives.
Baseline : `origin/dev` `72fc042`. Études : #144 (Siri), #150 (mesures AFM), #313 (isolation). Aucun `.swift` n’est modifié par ce lot.

## 0. Contraintes lues dans le code (elles façonnent le parcours)

| Fait | Source | Conséquence UI |
|---|---|---|
| L’inbox ne stocke qu’un texte de 1024 octets UTF-8 au plus, pas de champ structuré, 64 demandes en attente au plus. Un même `id` avec un autre contenu lève `Conflict`. | `reprise/siri_inbox_model.py` | On dépose la fiche **sérialisée**, avec une jauge d’octets visible. L’UUID naît au clic « Déposer ». « Capacité atteinte » est un état à part entière. |
| `WriteUncertain` : l’écriture a pu avoir lieu ; on réessaie seulement avec la même identité. | `siri_inbox_store.py` | État « Envoi incertain · doublon possible » (libellé existant, `Dashboard.swift`). « Réessayer » réutilise le même `id`. |
| `FoundationExplain` borne la demande à 1024 octets et l’exécution à 120 s, sans repli. | `FoundationExplain.swift` | Une dictée de deux minutes dépasse ces bornes. Le dépassement est un cas **normal**, jamais une troncature silencieuse. |
| Le contexte AFM fait 8192 tokens. Aiguilleur : 5 demandes sur 7, avec des erreurs typées (dictée envoyée à « architecte », IronClaw payant classé « refus »). Une décision bornée est fiable ; un suivi multi-étapes ne l’est pas. | #150, #314 | La règle déterministe passe d’abord, le modèle ensuite. La « confiance » affichée n’est jamais un pourcentage auto-déclaré. |
| La recherche privée existe déjà (⌘F). Score : 0,65 lexical + 0,35 sémantique, seuil sémantique 0,55, sur 7 jours de sessions et d’analyses. L’index est chiffré et la compatibilité langue/révision est contrôlée. | `private_search.py`, `Embedding.swift` | On étend cette feuille et ce moteur. Pas de seconde surface de recherche. |
| Le shell est AppKit : `NSWindow`, `NSHostingView` et `NSStatusItem` avec le menu « Ouvrir / Quitter ». `App` et `ApplePilotUI` sont des `ObservableObject`. | `Native.swift` | Le panneau vocal est un `NSPanel` qui héberge du SwiftUI. Les nouveaux modèles sont `@Observable` et coexistent avec l’existant sans le migrer. |
| Le claim #144 impose de conserver les brouillons et interdit toute inférence sans consentement. | #144 | Le chemin Siri/Raccourcis dépose du texte brut sans AFM. La structuration ne part que d’un geste explicite. |

Symboles vérifiés dans le SDK 27.2 (`.swiftinterface` arm64e) :
- **Speech** : `actor SpeechAnalyzer`, `SpeechTranscriber` (avec `ReportingOption.volatileResults`, `.fastResults` et les presets `progressiveTranscription` et `timeIndexedProgressiveTranscription`), `DictationTranscriber`, `SpeechDetector`, `AnalyzerInput`, `bestAvailableAudioFormat`, `volatileRangeChangedHandler`, `AssetInventory.status(forModules:)` (`unsupported / supported / downloading / installed`), `assetInstallationRequest(supporting:)` et `reserve(locale:)`.
- **FoundationModels** : `SystemLanguageModel.UnavailableReason` (`deviceNotEligible`, `appleIntelligenceNotEnabled`, `modelNotReady`), `contextSize` et `tokenCount(for:)` pour un prompt, des instructions ou un schéma, puis `LanguageModelError` (nouveau en 27, `GenerationError` est déprécié). Ses cas sont `contextSizeExceeded`, `rateLimited`, `guardrailViolation`, `refusal`, `unsupportedLanguageOrLocale`, `timeout` et `concurrentRequests`. S’y ajoutent `PrivateCloudComputeLanguageModel` avec `availability`, `quotaUsage` (`belowLimit(isApproachingLimit)` / `limitReached`) et `Error.quotaLimitReached`.
- **AppIntents** : `AppIntent`, `AppShortcutsProvider`, `AppShortcut`, `AppEntity`, `IndexedEntity`, `EntityStringQuery`, `OpenIntent`, `SnippetIntent`, `requestConfirmation`, `UndoableIntent` et `AssistantSchemas`. Dans `_AppIntents_SwiftUI` : `View.appEntityIdentifier(_:)` et `appEntityUIElements`, que je retiens comme le mécanisme des « View Annotations » (correspondance de nom **non vérifiée**).
- **Toolchain** : `appintentsmetadataprocessor` est présent dans `XcodeDefault.xctoolchain/usr/bin` mais absent du `PATH`.

## 1. Parcours « Parler à Reprise »

```
déclencheur ─► [Prêt] ─Espace─► [Écoute : onde + texte volatil/final] ─Espace─► [Transcription éditable]
                                                                              │ « Structurer » (consentement)
                                                                              ▼
                       [Fiche structurée éditable + aiguillage + « Déjà vu ? »] ─⌘↩─► [Confirmation] ─► [Déposé ✓]
                                                                              │                         └► [Incertain] / [Capacité]
                                                     « Déposer le texte seul » (sans AFM) ─────────────────┘
```

1. **Prêt** : un bouton micro de 44 pt, le projet cible (Picker, mémorisé) et une ligne de capacités en pied de panneau (§5). Si l’actif fr-FR est absent, le bouton devient « Télécharger la dictée française (≈ n Mo) », avec une progression déterminée. Le téléchargement n’est jamais implicite.
2. **Écoute** : une onde de 24 barres pilotée par le niveau RMS du tap audio, en `Canvas` dans `TimelineView(.animation)`, à 30 fps au plus. Elle s’éteint en 200 ms quand `SpeechDetector` ne détecte plus de voix. Le texte final est en `.primary`. Le texte volatil suit, en `.secondary`, et se fond vers le primaire quand il est finalisé (opacité, 120 ms). Pas de clignotement, pas de curseur animé. Un chronomètre et une jauge « contexte » (§1.3) restent visibles. « Pause » permet d’éditer. « Terminer » (Espace) arrête l’analyse avec `finalizeAndFinish`.
3. **Transcription éditable** : un `TextEditor` qui contient tout le texte final. Une jauge indique `tokenCount` sur `contextSize`, mesuré pour le prompt complet de structuration (règles, schéma et texte). Trois zones : verte sous 70 %, orange de 70 à 100 %, rouge au-delà, avec deux actions : « Raccourcir » (édition) et « Structurer la dernière minute ». Jamais de coupe automatique.
4. **Structuration** (geste explicite) : `RequestStructurer` produit une `@Generable StructuredRequest` (§6). Elle est **éditable champ par champ** : titre, objectif, critères (1 à 5), contraintes, questions bloquantes (3 au plus). Les champs proposés par le modèle portent un liseré « proposé », qui disparaît dès qu’on édite le champ. C’est le contrat « une proposition FM est une hypothèse » de `interface-structure/README.md`.
5. **Aiguillage** (§2), dans la même fiche : le rôle proposé, la raison, la source et une alternative.
6. **Déjà vu ?** (§3) : un encart replié par défaut, qui annonce « 2 travaux proches ».
7. **Confirmation** : une feuille compacte « Déposer dans l’inbox de *Reprise · claude* ? » avec un aperçu du texte sérialisé, sa jauge d’octets (par exemple 612/1024) et la phrase « Aucune délégation n’est lancée ». Boutons : « Déposer » (⌘↩, par défaut) et « Modifier ».
8. **Déposé** : coche, identifiant court `a3f2…` et lien « Ouvrir l’inbox ». Le panneau se ferme seul après 2 s, sauf si VoiceOver est actif. Le brouillon est effacé **après** le reçu `pending`, jamais avant.

Échap ferme le panneau à tout moment. Le brouillon (transcription et fiche) est conservé chiffré par le même `vault` que l’inbox. Il est proposé à la réouverture (« Reprendre le brouillon de 14:32 »). L’audio n’est jamais écrit sur disque.

### États d’erreur (un seul bandeau en tête de fiche, `StatusTone`, symbole et texte)

| État | Détection | Bandeau | Actions |
|---|---|---|---|
| Micro refusé | `AVCaptureDevice.authorizationStatus(for: .audio)` == `.denied` | problem · « Accès au micro refusé » | « Ouvrir Réglages › Confidentialité » (URL `x-apple.systempreferences:`), « Écrire la demande » (bascule clavier) |
| Dictée fr-FR absente | `AssetInventory.status` ≠ `.installed` | attention · « Dictée française à installer » | « Télécharger » (progression), « Écrire la demande » |
| Modèle indisponible | `SystemLanguageModel.default.availability` → `.unavailable(reason)` | attention, avec le libellé exact de la raison : « Apple Intelligence désactivée », « Modèle en préparation », « Mac non compatible » | « Déposer le texte seul » (sans fiche), « Réessayer » pour `modelNotReady` |
| Contexte dépassé | `tokenCount` avant l’appel, sinon `LanguageModelError.contextSizeExceeded` | attention · « Demande trop longue pour le modèle local (9 140 / 8 192) » | « Raccourcir », « Structurer la dernière minute », « Déposer le texte seul » si le texte tient dans 1024 octets |
| Garde-fou | `.guardrailViolation` / `.refusal` | attention · « Le modèle local a refusé de structurer ce texte » (aucune spéculation sur le motif) | « Déposer le texte seul », « Modifier ». Jamais de reformulation automatique. |
| Débit / concurrence | `.rateLimited`, `.concurrentRequests` | neutral · « Modèle occupé » | Une seule relance automatique après 2 s, puis le bouton « Réessayer » |
| Délai | `.timeout` ou deadline du helper | attention · « Délai dépassé (20 s) » | « Réessayer », « Déposer le texte seul » |
| Inbox pleine | `CapacityExceeded` | attention · « 64 demandes en attente : traitez l’inbox » | « Ouvrir l’inbox ». Le brouillon est conservé. |
| Écriture incertaine | `WriteUncertain` | attention · « Envoi incertain · doublon possible » | « Réessayer » avec le **même** `id`. Le brouillon est conservé. |

## 2. Aiguilleur : affichage d’une décision

- **Rôles** : chercheur, architecte, worker, relecteur, intégrateur, opérateur. Les libellés et le style `.chip` viennent de `roles-mockup.html`. Un rôle est une **catégorie** : puce neutre et symbole SF propre au rôle (`magnifyingglass`, `square.stack.3d.up`, `hammer`, `eye`, `arrow.triangle.merge`, `person.badge.key`). Il n’y a pas de couleur `StatusTone`, car un tone désigne un état.
- **Refus** n’est pas un rôle. C’est un bandeau attention, avec la raison (« hors périmètre du dépôt », « action payante non autorisée »…) et une action « Choisir un rôle ». Ce choix, fait par l’opérateur, devient la décision.
- **Source**, toujours affichée : `Règle « payant → opérateur »` ou `Modèle local`.
- **Accord** (la seule « confiance » honnête dont on dispose) :
  - « Règle et modèle d’accord » (ok) ;
  - « Modèle seul » (neutral) ;
  - « Désaccord : règle → opérateur, modèle → refus » (attention), avec les deux choix proposés côte à côte.
- **Raison** : une phrase de 120 caractères au plus, générée et marquée « proposé ».
- **Alternative** : la deuxième puce cliquable « ou chercheur ». Un `Menu` « Autre rôle… » donne accès aux autres.
- Toute correction est journalisée (`router_correction` : rôle proposé, rôle retenu, source). C’est le futur banc de #150. Aucune donnée n’est envoyée.

Dans la page **Pilote Apple**, une carte « Décisions de l’aiguilleur » liste les 20 dernières décisions : heure (`localTime`), titre, rôle retenu, source, et la mention « corrigé » si l’opérateur a changé le rôle. Le résumé tient sur une ligne : « 14 décisions · 3 corrigées · 2 désaccords ».

## 3. Recherche sémantique et « déjà résolu ? »

- **Une seule surface** : la feuille ⌘F « Recherche privée » reçoit un filtre segmenté *Tout · Sessions · Issues · Checkpoints*. Chaque résultat affiche son type (symbole), son titre, sa date, son état (issue fermée → ok « Fermée ») et un marqueur de pertinence en trois paliers : « Très proche », « Proche », « Mot-clé ». Pas de score brut.
- **Encart « Déjà vu ? »** dans la fiche : la requête est le titre et l’objectif de la fiche. Il montre au plus trois résultats. Chaque ligne propose « Ouvrir » et « Lier à la fiche ». Le lien ajoute `Voir #123` aux contraintes, ce qui consomme des octets ; la jauge le montre. Formulation : « proche de », jamais « doublon de ». Une issue fermée très proche affiche « Peut-être déjà résolu : #123 (fermée le 12/11) ».
- **Étude du chercheur** : à la création d’un travail « chercheur », les trois résultats liés sont joints au contexte de l’étude préalable. Ce sont des références, pas du contenu recopié.
- **Dédoublonnage** : avant « créer issue » (architecte), le même moteur renvoie les issues ouvertes proches. L’UI demande « Commenter #123 plutôt que créer ? » sans rien bloquer.

## 4. Siri, Spotlight et Raccourcis (App Intents)

| Intent | Phrases (`AppShortcut`, fr-FR) | Paramètres | Effet | AFM |
|---|---|---|---|---|
| `TalkToRepriseIntent` (`openAppWhenRun`) | « Parler à ${applicationName} », « Dicter une demande à ${applicationName} » | aucun | Ouvre le panneau en écoute | non (le panneau demande ensuite) |
| `DepositRequestIntent` | « Déposer une demande dans ${applicationName} », « Nouvelle demande ${applicationName} » | `text: String` (demandé si absent), `project: ProjectEntity?` | `requestConfirmation` puis inbox `put`, en texte brut | **non** |
| `SearchRepriseIntent` | « Chercher dans ${applicationName} », « ${applicationName} a-t-il déjà traité ça ? » | `query: String`, `kind: SearchKind?` | Renvoie `[SearchResultEntity]` (Raccourcis) ou ouvre la feuille ⌘F | non |
| `OpenInboxIntent` (`OpenIntent`) | « Ouvrir la boîte de ${applicationName} » | `request: InboxRequestEntity?` | Ouvre l’inbox, et la demande si elle est fournie | non |
| `RepriseStatusIntent` (`SnippetIntent`) | « État de ${applicationName} » | aucun | Snippet en lecture seule : sessions bloquées, quotas, capacités Apple | non |

- **Entités** : `ProjectEntity` (projets enregistrés, `EntityStringQuery`) et `InboxRequestEntity` (titre seulement, pas de texte). `IndexedEntity` (Spotlight) est réservé à `ProjectEntity`, par défaut ; les sessions et les issues ne sont indexées que sur option (question 14).
- **Annotations de vue** : `.appEntityIdentifier(...)` sur les lignes Projet, Inbox et Session. « Siri, dépose ça dans Reprise » peut alors viser l’élément à l’écran (à vérifier sur un build réel).
- **Pas d’intent qui délègue.** Tout départ vers un harness reste dans l’app, après confirmation.

## 5. Capacités Apple affichées (pas de compteur inventé)

Une ligne « Apple sur ce Mac » en pied du panneau, développée en carte dans **Pilote Apple** :

| Élément | Source | Exemples |
|---|---|---|
| Modèle local | `SystemLanguageModel.default.availability` | ok « Prêt » · attention « En préparation » · problem « Désactivé » |
| Contexte | `tokenCount` / `contextSize` de la demande courante | « 3 120 / 8 192 tokens » (jauge) |
| Dictée fr-FR | `AssetInventory.status` | ok « Installée » · attention « Téléchargement 42 % » · neutral « Non installée » |
| Private Cloud Compute | `PrivateCloudComputeLanguageModel().availability`, puis `quotaUsage` | neutral « Indisponible pour Reprise » (cas actuel, #144). Si un jour il est disponible : ok « Sous la limite » · attention « Limite proche » (`isApproachingLimit`) · problem « Limite atteinte ». Jamais de repli automatique. |
| Débit local | dernier `.rateLimited` observé | neutral « Limité à 14:32 » (observation, pas un quota) |

## 6. Architecture SwiftUI

```
reprise/swift/
  Composer/ComposerPanel.swift      NSPanel (nonactivating, floating, canJoinAllSpaces|fullScreenAuxiliary), position, hotkey
  Composer/ComposerView.swift       ComposerView, WaveformView, LiveTranscriptView, RequestCardEditor, ConfirmSheet
  Composer/ComposerModel.swift      @MainActor @Observable RequestComposerModel (machine d’états Phase, brouillon)
  Composer/DictationEngine.swift    actor DictationEngine (AVAudioEngine → AsyncStream<AnalyzerInput> → SpeechAnalyzer)
  Composer/RequestStructurer.swift  @Generable StructuredRequest, actor RequestStructurer (session neuve par appel)
  Composer/RequestRouter.swift      enum RepriseRole, struct RuleRouter (déterministe), @Generable RoleProposal, RoutingDecision
  Composer/RoutingViews.swift       RoleChip, RoutingRow, RefusalBanner, RouterDecisionsCard
  AppleCapabilities.swift           @MainActor @Observable AppleCapabilities (+ AppleCapabilityStrip)
  RepriseIntents.swift              AppIntents, AppShortcutsProvider, entités
```

- `RequestComposerModel.Phase` : `.idle`, `.needsAsset(progress)`, `.listening`, `.paused`, `.transcribed`, `.structuring`, `.card`, `.confirming`, `.depositing(id)`, `.deposited(id)`, `.uncertain(id)`, `.failed(ComposerIssue)`. Les transitions sont pures et testables. Le texte final, le texte volatil et le niveau d’onde viennent d’un `AsyncStream<TranscriptEvent>` (`.volatile(String)`, `.final(String)`, `.level(Float)`, `.speech(Bool)`) consommé sur le `MainActor`.
- **Injection** : `App` (`ObservableObject`, `Native.swift`) possède `let composer = RequestComposerModel(inbox: InboxClient(app))` et `let apple = AppleCapabilities()`. `ComposerView(model:)` les lit directement (`@Observable` n’a pas besoin de wrapper), `@Bindable` sert à l’édition. L’existant n’est pas migré.
- **Inbox** : `InboxClient` appelle `siri_inbox_cli.py` par le runtime Python embarqué (`app.execute`). Un seul appel est en vol, et l’identité reste stable entre deux tentatives.
- **Aiguillage** : `RuleRouter` (table déterministe versionnée, testée) passe d’abord, puis `RoleProposal` du modèle. La décision fusionnée porte `source`, `agreement` et `alternative`.
- **Tests** : la machine d’états, `RuleRouter`, la sérialisation de la fiche dans les 1024 octets, et le mapping des erreurs vers les bandeaux sont testés en Python (contrats CLI) et en Swift pur, sans micro ni modèle.

## 7. Accessibilité, clair/sombre, clavier

- VoiceOver : le texte **volatil n’est jamais annoncé**. Chaque segment finalisé produit une annonce `AccessibilityNotification.Announcement` groupée, au plus une toutes les 3 s. Pendant l’écoute, les annonces sont suspendues par défaut, pour que le micro ne capte pas la synthèse vocale. L’onde est `accessibilityHidden`. Le bouton micro dit « Commencer la dictée » ou « Terminer la dictée ». Les puces de rôle se lisent « Rôle proposé : chercheur, par règle ».
- Mouvement réduit : l’onde est remplacée par un indicateur de niveau statique, et le fondu volatil vers final devient instantané.
- Contraste : le volatil en `.secondary` sur matériau `glassEffect` est vérifié en clair, en sombre et en contraste augmenté. Sinon on passe en `.primary.opacity(0.6)` et en italique.
- Clavier : Espace pour démarrer ou terminer (hors éditeur), ⌘↩ pour structurer ou déposer selon la phase, ⌘E pour éditer, Échap pour fermer (le brouillon est gardé), ⌘1 à ⌘6 pour choisir un rôle.

## 8. Emplacement dans l’app

- **Panneau flottant** de 560 pt de large, avec `glassEffect`, centré dans le tiers haut de l’écran actif, à la manière de Spotlight. Choisi pour ne pas voler le focus de l’éditeur en cours : on parle à Reprise pendant qu’on code.
- **Déclencheurs** : l’item « Parler à Reprise… » du menu de l’icône de barre (`Native.swift`), un bouton micro dans la barre d’outils de la fenêtre principale (⇧⌘D), l’App Shortcut « Parler à Reprise » (l’utilisateur peut lui attribuer un raccourci dans Raccourcis), et un raccourci global optionnel (question 15).
- **Inbox** : une section « Demandes » de la page Pilote Apple, avec un badge de compteur dans la barre latérale. Pas de nouvel onglet de premier niveau.

## 9. Questions techniques difficiles à trancher

1. **Schéma de l’inbox.** La v1 ne connaît que le texte, sur 1024 octets. Faut-il une inbox v2 (`kind: card` avec des champs bornés `role`, `reason`, `source`, `links`), un encodage dans le texte, ou un registre de décisions séparé ? Proposition : une v2 qui accepte encore la v1, avec une migration testée.
2. **Dictée longue contre les bornes.** Les bornes sont 1024 octets (inbox et `FoundationExplain`) et 8192 tokens. Faut-il une structuration par segments (résumé hiérarchique, plusieurs appels), une durée bornée (par exemple 3 min), ou seulement de l’édition ? Comment l’opérateur voit-il ce qui a été condensé ?
3. **`SpeechTranscriber` ou `DictationTranscriber`**, et lequel des presets `progressiveTranscription` et `timeIndexedProgressiveTranscription` ? Il faut mesurer la ponctuation, la latence du volatil et la tenue sur 3 min de français technique (anglicismes, noms de fichiers).
4. **Actif fr-FR** : qui déclenche `assetInstallationRequest` ? Que se passe-t-il si `reserve(locale:)` refuse, si le téléchargement est hors ligne, ou si l’actif est retiré par le système (`endRetention`) ?
5. **Fusion du volatil et du final.** Quelle stratégie avec `volatileRangeChangedHandler` ? Peut-on éditer pendant l’écoute ? Proposition : non, il faut passer en Pause.
6. **Où tourne AFM** : dans le processus de l’app (framework, voie sans ambiguïté de licence) ou dans le helper `FoundationExplain` (deadline imposée par le processus, isolation en cas de crash) ? Comment sérialiser pour éviter `.concurrentRequests` ?
7. **Confiance de l’aiguilleur** sans logprobs. L’accord règle/modèle suffit-il ? Comment versionner `RuleRouter` et rejouer les corrections comme banc (#150) ?
8. **Refus ou opérateur.** Il faut une définition opposable : par exemple, « opérateur » pour une action hors sandbox ou payante que l’opérateur peut faire, « refus » pour une demande hors périmètre ou interdite. Le cas IronClaw payant est mal classé aujourd’hui.
9. **Faux positifs du garde-fou** sur le français technique (`kill`, `exploit`, `injection`). Le texte brut sans fiche suffit-il comme issue ?
10. **Moteur d’embedding** : `NLEmbedding.sentenceEmbedding` (actuel) ou `NLContextualEmbedding` (actif à télécharger, pooling à écrire, réindexation à chaque `revision`) ? Faut-il recalibrer le seuil de 0,55 et la pondération 0,65/0,35 pour « Très proche » ?
11. **Corpus issues et checkpoints** : faut-il une source gh via le service de Reprise (fraîcheur, hors ligne, pas de jeton dans le helper), étendre la fenêtre au-delà de 7 jours et indexer en bilingue ?
12. **Métadonnées App Intents sans Xcode** : faut-il appeler `appintentsmetadataprocessor` depuis `release_build.py` (`Metadata.appintents` dans le bundle), et dans quel ordre par rapport à la signature ? Cela peut bloquer Siri et Spotlight.
13. **Siri sur une app signée localement** : l’invocation n’est pas vérifiée (#144). Que devient l’enregistrement des App Shortcuts après chaque rebuild ?
14. **Clés et TCC** : il faut `NSMicrophoneUsageDescription` (absente de `release_build.py`). `NSSpeechRecognitionUsageDescription` est-elle nécessaire pour `SpeechAnalyzer` ? Le consentement TCC tient-il d’un build à l’autre si l’identité de signature change ?
15. **Spotlight et vie privée** : `IndexedEntity` écrit dans CoreSpotlight, ce qui contredit la politique `.noindex` des dossiers privés. Que faut-il indexer, avec quel opt-in, et comment purger ?
16. **Raccourci global** : faut-il Carbon `RegisterEventHotKey` (sans permission) ou le seul raccourci attribuable à l’App Shortcut ? Comment éviter les collisions avec la dictée système et Siri ?
17. **`NSPanel` non activant** : prise de focus clavier pour l’édition, VoiceOver, comportement en plein écran et sur plusieurs écrans.
18. **Brouillon** : faut-il le chiffrer avec la même clé que l’inbox, avec quelle durée de rétention et quel effacement après le reçu ? Garantir que l’audio n’est jamais persisté, y compris par `AnalysisContext`.
19. **PCC** : il n’est affiché que s’il est disponible. L’opérateur peut-il en vouloir une option explicite ? Aucun repli implicite (contrat quota).
20. **Isolation (#313)** : le modèle et Siri restent sur l’hôte. Le panneau ne doit rien exposer qui suppose un conteneur avant la conception D14.
