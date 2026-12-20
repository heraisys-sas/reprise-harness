# Décisions de l'opérateur

Registre lu par `reprise/doc_provenance.py` (#336, V1.1). Il sert à repérer les passages du dépôt qui contredisent une décision de l'opérateur (type « Vous ≠ dépôt »).

## Règles du registre

- Une entrée par décision : `id`, `subject`, `quote`, `date`, `issue`, `url`, `keywords`.
- `quote` : texte exact de l'opérateur, copié d'une issue entre « ». Sinon : « citation à confirmer ».
- `recorded_text` : passage de l'issue (ou du fichier `source`) copié caractère pour caractère. Il est rédigé par le coordinateur, pas par l'opérateur.
- `detection` : réglage de l'heuristique de contradiction (voir plus bas).
- Aucune reformulation. Une citation introuvable reste « citation à confirmer ».

## Format retenu

Un seul fichier, avec le JSON dans un bloc délimité.
- Une seule source : pas d'écart possible entre un `.md` et un `.json`.
- Le tableau ci-dessous se relit ; le bloc JSON se lit par la machine.
- L'audit ignore les blocs délimités, et ce fichier entier : il est la source, pas un énoncé à sourcer.
- Un test vérifie que le tableau et le JSON portent les mêmes `id`.

## Résumé

| id | Sujet | Citation | Date | Source |
|---|---|---|---|---|
| D01 | Routes payantes nommées par un harness : admises | « les routes payantes nommées par un harness sont autorisées » | 30/11/2026 | [#310](https://github.com/heraisys-sas/reprise-harness/issues/310#issuecomment-7264371214) |
| D02 | Payant à l’usage jamais automatique ; plan (included) : repli et choix automatiques autorisés | citation à confirmer | 30/11/2026 | [#310](https://github.com/heraisys-sas/reprise-harness/issues/310#issuecomment-7285555038) |
| D03 | dsh et autoclaw élus automatiquement (route free ou included) | « je n'ai pas édicté cette règle » | 30/11/2026 | [#310](https://github.com/heraisys-sas/reprise-harness/issues/310#issuecomment-7285555038) |
| D04 | Seul ironclaw reste exclu du choix automatique (NEVER_AUTO) | citation à confirmer | 30/11/2026 | [#310](https://github.com/heraisys-sas/reprise-harness/issues/310#issuecomment-7285555038) |
| D05 | Facturation par route : Morph, Mimo et Z.ai en plan ; DeepSeek officiel à l’usage ; asi1 gratuit | citation à confirmer | 30/11/2026 | [#320](https://github.com/heraisys-sas/reprise-harness/issues/320#issuecomment-7285601564) |
| D06 | PCC sûr et autorisé sans intervention humaine ; local par défaut | « je suis d'accord pour utiliser pcc sans interaction humaine » | 01/12/2026 | [#324](https://github.com/heraisys-sas/reprise-harness/issues/324#issuecomment-7307691940) |
| D07 | Mémoire partagée inter-harness à réactiver via la base alimentée par le compactage (révise 30/11) | « oui réacctiver » | 20/12/2026 | [#324](https://github.com/heraisys-sas/reprise-harness/issues/324#issuecomment-7888781506) |
| D08 | Pilote Apple masqué derrière « Expérimental » | citation à confirmer | 01/12/2026 | [#336](https://github.com/heraisys-sas/reprise-harness/issues/336#issuecomment-7324461317) |
| D09 | Sidecar MeTTa avec le Python système | citation à confirmer | 30/11/2026 | [#328](https://github.com/heraisys-sas/reprise-harness/issues/328#issuecomment-7290144876) |
| D10 | Pas de MR vers main sans le go de l’opérateur | citation à confirmer | — | AGENTS.md:23 |
| D11 | Mémoire : propositions expirées à 14 jours ; résumé AFM ≤ 2000 tokens | citation à confirmer | 30/11/2026 | [#324](https://github.com/heraisys-sas/reprise-harness/issues/324#issuecomment-7283799207) |
| D12 | Trois seuls garde-fous non négociables (G1 coût payant implicite, G2 fuite de secret, G3 action irréversible silencieuse) ; défauts opérationnels partout | citation à confirmer | 20/12/2026 | AGENTS.md:11 |

## Heuristique de contradiction

Seuls les énoncés « non sourcés » des périmètres « instructions » et « politique » sont comparés.
Chaque ligne est découpée en propositions (phrase, cellule de tableau, incise) ; une proposition suffit.
Elle est candidate pour une décision si :
1. chaque groupe de `detection.subject` a au moins un terme présent (ET de OU) ;
2. un motif `detection.contrary` présent suffit ; il l'emporte sur les neutralisants ;
3. sinon, aucun terme de `detection.neutral` ne doit être présent (qualificatif déjà conforme) ;
4. puis, selon `detection.polarity` :
   - `permits` : un marqueur d'opposition est présent ;
   - `forbids` : un marqueur de permission est présent, sans marqueur d'opposition ;
   - `classifies` : seul `contrary` s'applique.

Limites connues :
- lecture ligne par ligne, sans négation portée par la phrase voisine ;
- une double négation passe pour une opposition ;
- les termes sont des expressions régulières, insensibles à la casse : un sujet voisin peut créer un faux candidat.
Un candidat est une question posée à l'opérateur, jamais une correction automatique.

## Registre

```json
{
 "version": 1,
 "decisions": [
  {
   "id": "D01",
   "subject": "Routes payantes nommées par un harness : admises",
   "quote": "les routes payantes nommées par un harness sont autorisées",
   "quote_url": "https://github.com/heraisys-sas/reprise-harness/issues/310#issuecomment-7264371214",
   "recorded_text": "Décision opérateur (30/11) : « les routes payantes nommées par un harness sont autorisées »",
   "date": "2026-11-30",
   "issue": 310,
   "url": "https://github.com/heraisys-sas/reprise-harness/issues/310#issuecomment-7264371214",
   "keywords": [
    "payant",
    "paid",
    "nommée",
    "explicite"
   ],
   "detection": {
    "subject": [
     [
      "payant",
      "paid"
     ],
     [
      "nomm",
      "explicit",
      "désign"
     ]
    ],
    "polarity": "permits",
    "neutral": [
     "implicite"
    ],
    "contrary": []
   }
  },
  {
   "id": "D02",
   "subject": "Payant à l’usage jamais automatique ; plan (included) : repli et choix automatiques autorisés",
   "quote": "citation à confirmer",
   "quote_url": null,
   "recorded_text": "- **Payant à l'usage** (`billing: paid`) : jamais choisi automatiquement. Il reste admis lorsqu'un harness le nomme explicitement (décision #310).\n- **Plan payé à coût fixe avec quotas** (`billing: included`) : il faut en tirer le maximum. Le repli et le choix automatiques **sont autorisés**.",
   "date": "2026-11-30",
   "issue": 310,
   "url": "https://github.com/heraisys-sas/reprise-harness/issues/310#issuecomment-7285555038",
   "keywords": [
    "repli",
    "automatique",
    "payant",
    "included",
    "plan",
    "à l’usage"
   ],
   "detection": {
    "subject": [
     [
      "repli",
      "automati",
      "auto_route",
      "\\bélu",
      "\\bélire",
      "choisi automatiquement"
     ],
     [
      "payant",
      "\\bplans?\\b",
      "forfait",
      "abonnement",
      "coût fixe"
     ]
    ],
    "polarity": "permits",
    "neutral": [
     "à l['’]usage",
     "\\bpaid\\b",
     "unknown",
     "inconnu",
     "ironclaw",
     "nomm",
     "explicit",
     "\\bincluded\\b",
     "\\bfree\\b",
     "API payante?",
     "payante? (par|à) l['’]API"
    ],
    "contrary": [
     "(aucun|pas de|jamais)[^.;]{0,30}repli[^.;]{0,40}abonnement"
    ]
   }
  },
  {
   "id": "D03",
   "subject": "dsh et autoclaw élus automatiquement (route free ou included)",
   "quote": "je n'ai pas édicté cette règle",
   "quote_url": "https://github.com/heraisys-sas/reprise-harness/issues/335#issuecomment-7312854605",
   "recorded_text": "- **dsh et autoclaw peuvent être choisis automatiquement.** Le `auto_route=False` posé en #320 et #321 venait des agents, pas de l'opérateur. Le choix se fait au niveau de la **route** : une route `free` ou `included` déclarée peut être élue, une route `paid` ou `unknown` ne le peut pas.",
   "date": "2026-11-30",
   "issue": 310,
   "url": "https://github.com/heraisys-sas/reprise-harness/issues/310#issuecomment-7285555038",
   "keywords": [
    "dsh",
    "autoclaw",
    "auto_route",
    "automatique"
   ],
   "detection": {
    "subject": [
     [
      "\\bdsh\\b",
      "autoclaw",
      "deepseek harness"
     ],
     [
      "auto_route",
      "automati",
      "repli",
      "\\bélu"
     ]
    ],
    "polarity": "permits",
    "neutral": [
     "\\bpaid\\b",
     "unknown",
     "ironclaw",
     "nomm[ée]",
     "route automatique",
     "\\bincluded\\b",
     "\\bfree\\b"
    ],
    "contrary": [
     "NEVER_AUTO[^.]{0,80}(dsh|autoclaw)",
     "auto_route\\s*=\\s*False"
    ]
   }
  },
  {
   "id": "D04",
   "subject": "Seul ironclaw reste exclu du choix automatique (NEVER_AUTO)",
   "quote": "citation à confirmer",
   "quote_url": null,
   "recorded_text": "- **Seul ironclaw reste exclu du choix automatique** : pas de relais automatique vers IronClaw.",
   "date": "2026-11-30",
   "issue": 310,
   "url": "https://github.com/heraisys-sas/reprise-harness/issues/310#issuecomment-7285555038",
   "keywords": [
    "ironclaw",
    "NEVER_AUTO",
    "automatique"
   ],
   "detection": {
    "subject": [
     [
      "ironclaw"
     ],
     [
      "automati",
      "auto_route",
      "élu",
      "repli",
      "NEVER_AUTO"
     ]
    ],
    "polarity": "forbids",
    "neutral": [],
    "contrary": []
   }
  },
  {
   "id": "D05",
   "subject": "Facturation par route : Morph, Mimo et Z.ai en plan ; DeepSeek officiel à l’usage ; asi1 gratuit",
   "quote": "citation à confirmer",
   "quote_url": null,
   "recorded_text": "| Route | Classe |\n|---|---|\n| dsh · Morph (dont `morph-dsv41flash-1017`, `morph-glm53-744b`) | `included` (plan) |\n| dsh · Mimo | `included` (plan) |\n| dsh · DeepSeek officiel (`deepseek-official/*`) | `paid` (payé à l'usage) |\n| autoclaw · Z.ai (`account:zai-individual-coding-plan`) | `included` (plan) |\n| asi1 / asi1-mini | inchangé : `free`, tel que déclaré dans `backend_registry` |",
   "date": "2026-11-30",
   "issue": 320,
   "url": "https://github.com/heraisys-sas/reprise-harness/issues/320#issuecomment-7285601564",
   "keywords": [
    "facturation",
    "Morph",
    "Mimo",
    "Z.ai",
    "DeepSeek",
    "asi1",
    "CUDOS",
    "included",
    "paid",
    "free"
   ],
   "note": "« ASI1 gratuit sur CUDOS » : absent des issues lues ; CHANGELOG.md:146 le rapporte comme « déclaration opérateur 25/11 ». Citation à confirmer.",
   "detection": {
    "subject": [
     [
      "morph",
      "mimo",
      "z\\.ai",
      "zai",
      "deepseek",
      "asi1"
     ]
    ],
    "polarity": "classifies",
    "neutral": [],
    "contrary": [
     "(morph|mimo|z\\.ai)[^.|;]{0,60}(`?paid`?\\b|payant à l['’]usage|`unknown`)",
     "deepseek[- ]official[^.|;]{0,60}(`?included`?|gratuit|`?free`?\\b)",
     "asi1[^.|;]{0,40}(`?paid`?\\b|payant)"
    ]
   }
  },
  {
   "id": "D06",
   "subject": "PCC sûr et autorisé sans intervention humaine ; local par défaut",
   "quote": "je suis d'accord pour utiliser pcc sans interaction humaine",
   "quote_url": "https://github.com/heraisys-sas/reprise-harness/issues/324#issuecomment-7307691940",
   "quote_2": "pcc doit être considéré comme sûr même si nous préférons être autonome",
   "quote_2_url": "https://github.com/heraisys-sas/reprise-harness/issues/324#issuecomment-7307699597",
   "recorded_text": "Précision de l'opérateur (01/12) : « pcc doit être considéré comme sûr même si nous préférons être autonome ». PCC est donc sûr. Par préférence d'autonomie, le modèle local reste le défaut ; PCC est utilisé quand la tâche le justifie.",
   "date": "2026-12-01",
   "issue": 324,
   "url": "https://github.com/heraisys-sas/reprise-harness/issues/324#issuecomment-7307691940",
   "keywords": [
    "PCC",
    "Private Cloud Compute",
    "intervention humaine",
    "local par défaut"
   ],
   "detection": {
    "subject": [
     [
      "\\bpcc\\b",
      "private cloud compute"
     ],
     [
      "mémoire",
      "transcription",
      "humain",
      "autoris",
      "interdit",
      "distant",
      "sûr",
      "priv[ée]"
     ]
    ],
    "polarity": "permits",
    "neutral": [
     "terminal",
     "contexte",
     "sans (intervention|interaction|validation) humaine",
     "par défaut",
     "démontr",
     "vérifi"
    ],
    "contrary": []
   }
  },
  {
   "id": "D07",
   "subject": "Mémoire partagée inter-harness à réactiver via la base alimentée par le compactage (révise 30/11)",
   "quote": "oui réacctiver",
   "quote_url": "https://github.com/heraisys-sas/reprise-harness/issues/324#issuecomment-7888781506",
   "recorded_text": "Révision opérateur (20/12/2026) : réactiver la mémoire partagée inter-harness alimentée par le compactage (#324).",
   "date": "2026-12-20",
   "issue": 324,
   "url": "https://github.com/heraisys-sas/reprise-harness/issues/324#issuecomment-7888781506",
   "keywords": [
    "mémoire",
    "partagée",
    "inter-harness",
    "reprise-memory"
   ],
   "detection": {
    "subject": [
     [
      "mémoire",
      "memory"
     ],
     [
      "partag",
      "inter-harness",
      "entre (les )?harness",
      "shared"
     ]
    ],
    "polarity": "forbids",
    "neutral": [
     "cesse",
     "fin de",
     "retir",
     "historique",
     "lisible"
    ],
    "contrary": []
   }
  },
  {
   "id": "D08",
   "subject": "Pilote Apple masqué derrière « Expérimental »",
   "quote": "citation à confirmer",
   "quote_url": null,
   "recorded_text": "Décision de l'opérateur (01/12) : le Pilote Apple passe derrière l'interrupteur « Expérimental » (option 1). L'écran n'est pas supprimé.",
   "date": "2026-12-01",
   "issue": 336,
   "url": "https://github.com/heraisys-sas/reprise-harness/issues/336#issuecomment-7324461317",
   "keywords": [
    "Pilote Apple",
    "Expérimental",
    "barre latérale"
   ],
   "detection": {
    "subject": [
     [
      "pilote apple",
      "apple ?pilot"
     ],
     [
      "barre latérale",
      "sidebar",
      "visible",
      "affich"
     ]
    ],
    "polarity": "forbids",
    "neutral": [
     "expériment",
     "masqu"
    ],
    "contrary": []
   }
  },
  {
   "id": "D09",
   "subject": "Sidecar MeTTa avec le Python système",
   "quote": "citation à confirmer",
   "quote_url": null,
   "recorded_text": "L'issue prévoyait un Python 3.12 dédié ; on utilise à la place le Python système, `/usr/bin/python3`, en 3.9.6 ici, fourni par Xcode ou les Command Line Tools. `hyperon` 0.2.9 publie une wheel cp39, déjà validée dans le venv du spike #325. Le bundle ne change pas : aucun second runtime n'est embarqué.",
   "date": "2026-11-30",
   "issue": 328,
   "url": "https://github.com/heraisys-sas/reprise-harness/issues/328#issuecomment-7290144876",
   "keywords": [
    "sidecar",
    "MeTTa",
    "hyperon",
    "Python système",
    "/usr/bin/python3"
   ],
   "detection": {
    "subject": [
     [
      "sidecar",
      "metta",
      "hyperon"
     ],
     [
      "python"
     ]
    ],
    "polarity": "permits",
    "neutral": [
     "3\\.13",
     "bundle",
     "embarqu"
    ],
    "contrary": [
     "python\\s*3\\.12[^.]{0,40}dédié"
    ]
   }
  },
  {
   "id": "D10",
   "subject": "Pas de MR vers main sans le go de l’opérateur",
   "quote": "citation à confirmer",
   "quote_url": null,
   "recorded_text": "- **Branche d'intégration : `dev`**. Les PR d'issue visent `dev` ; vers `main`, uniquement depuis `dev`, après le go de l'utilisateur.",
   "date": null,
   "issue": null,
   "url": null,
   "source": "AGENTS.md:23",
   "keywords": [
    "MR",
    "PR",
    "main",
    "go"
   ],
   "detection": {
    "subject": [
     [
      "\\bMR\\b",
      "\\bPR\\b",
      "pull request",
      "merge",
      "fusion"
     ],
     [
      "\\bmain\\b"
     ]
    ],
    "polarity": "classifies",
    "neutral": [
     "\\bgo\\b",
     "accord",
     "validation"
    ],
    "contrary": [
     "(merge|\\bMR\\b|\\bPR\\b|fusion)[^.]{0,60}\\bmain\\b[^.]{0,60}(sans (le |l['’])?(go|accord)|automatiquement|directement)"
    ]
   }
  },
  {
   "id": "D11",
   "subject": "Mémoire : propositions expirées à 14 jours ; résumé AFM ≤ 2000 tokens",
   "quote": "citation à confirmer",
   "quote_url": null,
   "recorded_text": "Valeurs par défaut validées par l'opérateur le 30/11 :\n- les propositions expirent au bout de 14 jours ;\n- le résumé d'état envoyé à AFM tient en 2000 tokens au plus.",
   "date": "2026-11-30",
   "issue": 324,
   "url": "https://github.com/heraisys-sas/reprise-harness/issues/324#issuecomment-7283799207",
   "keywords": [
    "expiration",
    "14 jours",
    "2000 tokens",
    "AFM"
   ],
   "detection": {
    "subject": [
     [
      "expir",
      "tokens"
     ],
     [
      "proposition",
      "résumé"
     ]
    ],
    "polarity": "classifies",
    "neutral": [],
    "contrary": [
     "propositions? expir[^.]{0,30}\\b(?!14\\b)\\d+ jours"
    ]
   }
  },
  {
   "id": "D12",
   "subject": "Trois seuls garde-fous non négociables (G1/G2/G3) ; défauts opérationnels partout",
   "quote": "citation à confirmer",
   "quote_url": null,
   "recorded_text": "Les 3 vrais garde-fous à garder : (G1) jamais de coût payant à l'usage implicite ; (G2) jamais de fuite de secret ; (G3) jamais d'action irréversible silencieuse. Tout le reste doit avoir un défaut opérationnel : chaque script et chaque backend détecte seul son environnement standard, choisit la bonne option par défaut, et les flags ne servent plus qu'à surcharger.",
   "date": "2026-12-20",
   "issue": null,
   "url": "AGENTS.md:11",
   "keywords": [
    "défaut",
    "opérationnel",
    "garde-fou",
    "auto-détection",
    "surcharge"
   ],
   "detection": {
    "subject": [
     [
      "option",
      "flag",
      "route",
      "program",
      "desktop-socket"
     ],
     [
      "obligatoire",
      "requis",
      "disabled by default",
      "désactivé par défaut"
     ]
    ],
    "polarity": "classifies",
    "neutral": [
     "surcharge",
     "override",
     "paid",
     "payant",
     "secret",
     "irréversible",
     "main"
    ],
    "contrary": []
   }
  }
 ]
}
```
