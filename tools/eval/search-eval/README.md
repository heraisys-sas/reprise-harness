# Banc de recherche (#314, D9)

Mesure hors ligne du classement de `reprise/private_search.py`, le moteur de la feuille ⌘F et de `reprise near`. Le script n'appelle ni le réseau ni GitHub.

- `issues.json` : 60 titres d'issues réels (#255 à #314), figés.
- `queries.json` : les pertinences ont été fixées avant tout calcul.
  - `main` (8 requêtes, celles de la sonde q3) : sert au calibrage. Les requêtes ont été rédigées après lecture des titres, ce qui favorise le lexical.
  - `paraphrase` (10 requêtes) : reformulations sans aucun terme commun avec leurs titres pertinents. `tools/tests/test_search_eval.py` le vérifie après repli des accents, retrait des mots vides et troncature à 6 caractères. Ce jeu est tenu à part et n'a jamais servi au réglage.
- Métriques :
  - rappel@3 = |top 3 ∩ pertinents| / min(3, |pertinents|) ;
  - MRR = inverse du rang du premier document pertinent retourné (0 si aucun n'est retourné).

```sh
python3 tools/eval/search-eval/run.py                                   # lexical seul
python3 tools/eval/search-eval/run.py --embedding reprise/Reprise.app/Contents/MacOS/Embedding \
    [--before-embedding ANCIEN_BINAIRE] [--sweep]
```

`ANCIEN_BINAIRE` s'obtient en compilant `git show 6f4cc68:reprise/swift/Embedding.swift` (NLEmbedding sentence, fr ou en selon la langue détectée).

## Mesure du 29/11/2026

Conditions : macOS 27.2.1 (26B131), modèle `NLContextualEmbedding(script: .latin)`, identifiant `5C45D94E-BAB4-4927-94B6-8B5745C46289`, révision 1, 512 dimensions, 256 tokens au plus par morceau.

| méthode | rappel@3 main | MRR main | rappel@3 paraphrases | MRR paraphrases |
|---|---|---|---|---|
| avant : 0,65 recouvrement + 0,35 sentence, seuil 0,55 | 0.646 | 0.906 | 0.133 | 0.253 |
| BM25 (k1 1,2, b 0,75, préfixe 6) | 0.812 | 0.938 | 0.0 | 0.0 |
| contextuel seul (moyenne des tokens) | 0.667 | 0.812 | 0.133 | 0.269 |
| **hybride RRF (production)** | **0.875** | **0.938** | 0.133 | 0.133 |

Réglage retenu (balayage `--sweep` sur `main`) :
- RRF avec k = 60 ;
- poids sémantique 0,5 : 0.875 contre 0.833 avec un poids de 1 ;
- plancher sémantique à moyenne + 1,5 σ des cosinus du corpus : 2 σ supprime tout apport sémantique, 1 σ dégrade à 0.792–0.833 ;
- 5 rangs sémantiques au plus.

Lecture :
- Les cosinus bruts sont anisotropes (0,85 à 0,95 pour tout couple). C'est pourquoi le plancher est relatif au corpus. Le centrage des vecteurs a été essayé et ne gagne rien (0.562 sur `main`).
- Sur les paraphrases, le gain vient du sens seul. Il reste faible : la moyenne des tokens n'est pas un modèle de similarité de phrases.
- Huit requêtes de calibrage : les écarts de ±0,04 sont dans le bruit.
- Le gain sur `main` vient surtout de BM25 (0.646 → 0.812). Le sens ajoute 0.06. Sur les paraphrases, aucun gain en rappel@3 (0.133 avant comme après).
- Les MRR ne se comparent pas strictement d'une ligne à l'autre :
  - « contextuel seul » classe les 60 titres ;
  - « avant » et « hybride » ne renvoient que les documents qui passent leur seuil ou leur plancher.
- Piste non testée : l'expansion de requête par AFM vers BM25.
