# Exploration des surfaces `fm` — résultats (09/12/2026)

Suite de [APPLE-COORDINATOR-EVALUATION.md](APPLE-COORDINATOR-EVALUATION.md) : toutes les surfaces du binaire `/usr/bin/fm` et du catalogue de modèles ont été sondées directement (macOS 27.2, FoundationModels 2.1.14).

## 1. Sous-commandes du binaire

Neuf sous-commandes documentées, **aucune cachée** (12 noms candidats testés, tous rejetés) :
`chat`, `config`, `count-tokens`, `license`, `models`, `quota-usage`, `respond`, `schema`, `serve`.

## 2. Énumérations réelles (validées par messages d'erreur)

| Paramètre | Valeurs acceptées |
|-----------|-------------------|
| `--use-case` | `general`, `content-tagging` |
| `--guardrails` | `default`, `permissive-content-transformations` |
| `--tool` (chat/respond) | `barcode`, `ocr` (outils intégrés vision) |
| `--model` | `system`, `pcc`, ou provider personnalisé |

- `fm models` : `system` = « AFM 3 Core Advanced » ; `pcc` indisponible « dans ce contexte » (réservé au Terminal hors sandbox).
- `fm quota-usage` : **system : « Not applicable » — le quota ne s'applique qu'à PCC.** Confirmation définitive : le modèle on-device est sans quota.
- Outils intégrés OCR testés sur image réelle (PIL) : aucune sortie — l'OCR/`barcode` ne répond pas sur cette image simple ; à re-tester sur une vraie capture.
- `--schema` (sortie structurée) et `schema object` : génération de schémas typés — non encore branchée sur le banc.

## 3. Fenêtre de contexte réelle — mesurée par bissection

Budget de framing inclus, `fm respond` accepte jusqu'à **8 111 tokens** et rejette à **8 146**
(erreur « The session's transcript exceeded the model's context size »). Cohérent avec un
budget de 8 192 tokens.

**Conséquence orchestrateur** : la limite « modèle trop petit » change de nature — le modèle
n'est pas limité à quelques tours, mais toute fenêtre reste ≈ 8 k tokens. Un coordinateur
Reprise doit donc externaliser l'état (reçus, plans) et ne passer que le tour courant + un
résumé compact. Le banc v2 multi-tours dépasse ce budget avec ses historiques d'outils :
piste d'échec pour `multi_turn_plan_continuity`.

Note de mesure : les faux négatifs existent (guardrails peut rejeter un long prompt sans
rapport avec le contexte) — filtrer sur le message « exceeded » exact.

## 4. Catalogue de modèles — modelcatalogd

- Mach service : `com.apple.modelcatalog.catalog` (daemon actif, pid lu via `launchctl`).
- Binaire : `/System/Library/PrivateFrameworks/ModelCatalogRuntime.framework/.../modelcatalogd` (192 Ko, liège du shared cache arm64e ; extraction non tentée).
- Entitlements significatifs : `com.apple.modelcatalog.full-access`, `com.apple.private.intelligenceplatform.use-cases`.
- Types d'assets référencés : `UAF.FM.GenerativeModels`, `UAF.IF.Planner`, `UAF.FM.Visual`, `UAF.FM.CodeLM`, `IntelligentRouting`, `SpotlightKnowledge`.
- Base d'abonnements lisible (lecture seule, sqlite3) : `/private/var/db/assetsubscriptiond/UAFAssetSubscriptions.db` — **catalogue complet des modèles installés/souscrits** obtenu (70+ entrées). Aucun modèle de chat additionnel : pas de « planning » ni « embeddings » accessibles via fm. Notables :
  - `request-resources-key.codelm_small_v1/v2/v3` + `safety.codeIntelligence` — un CodeLM distinct existe (souscrit, **pas téléchargé** : `AssetsV2/com_apple_MobileAsset_UAF_FM_CodeLM` vide).
  - `UAF.IF.Planner` — l'asset du planificateur IntelligenceFlow est référencé mais **non téléchargé** sur cette machine.
  - `com.apple.Shortcuts.AskAFMAction3B_isIFPEnabled_true` — **un raccourci Shortcuts « Ask AFM » (modèle 3B) existe** dans le catalogue : surface d'automatisation alternative à étudier pour Reprise.
  - `IntelligentRouting` téléchargé depuis `gdmf.apple.com` (routing purposes, last check 08/12).
- Limites : l'interrogation XPC directe de modelcatalogd exige des entitlements privés ; la voie praticable reste la lecture de la base d'abonnements et des répertoires `AssetsV2`.

## 5. Bilan pour Reprise

1. **Quota** : `system` = zéro quota, définitif. PCC seul est plafonné (~140/24 h, réservé Terminal réel).
2. **Contexte ≈ 8 k tokens** : contrainte dure — architecture « coordinateur avec état externe » obligatoire, et le banc doit être recentré sur des tours courts.
3. **Pas de modèles cachés** exploitables via fm : un seul modèle de chat on-device (`system`), CodeLM et IF.Planner non téléchargés.
4. **Pistes restantes** : action Shortcuts « Ask AFM » (3B), outils vision `ocr`/`barcode` sur vraies captures, sortie structurée `--schema` pour remplacer les marqueurs textuels fragiles du banc.
