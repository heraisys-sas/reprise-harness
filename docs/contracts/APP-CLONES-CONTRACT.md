# APP-CLONES — clones d'app à identité propre et version gelée

Contrat pour les copies gérées des apps de chat sous nouvelle identité :
`ReChatGPT.app` (ChatGPT Desktop) et `ReClaude.app` (Claude Desktop patché,
pipeline #124). Ces clones donnent à l'opérateur une app distincte dans le
Dock tout en laissant **l'originale `/Applications` pristine**.

## Définition

Un clone est une copie APFS (`cp -c -R`, clonefile) de l'originale, placée dans
`~/Applications`. Il partage ses blocs avec l'originale, sauf les fichiers que
l'identité et la signature réécrivent : mesuré le 18/12, environ 290 Mo propres
pour ReChatGPT (1,5 Go alloués) et 260 Mo pour ReClaude ; ReMetaAI est une copie
complète (environ 60 Mo). `clone-inspect` publie ces chiffres (#581). Il a :

1. **Identité propre** : `CFBundleIdentifier` et `CFBundleName`/
   `CFBundleDisplayName` modifiés dans `Contents/Info.plist`
   — ReChatGPT : `com.reprise.rechatgpt` ; ReClaude :
   `com.anthropic.claudefordesktop.reprise` (posé par le pipeline #124).
2. **Re-signature ad-hoc profonde** (`codesign --force --deep --sign -`) :
   la modification du plist invalide la signature Developer ID d'origine ;
   l'ad-hoc local est valide et suffisant (aucun lancement hors machine).
3. **Version gelée** : auto-update du clone désactivé via les réglages de
   SON identité (séparée de l'originale) — `SUEnableAutomaticChecks` et
   `SUAutomaticallyUpdate` à `false`. Sans cela, Sparkle/Squirrel
   remplacerait le clone par le bundle officiel et écraserait l'identité
   et (pour ReClaude) le patch Reprise. Exception ReChatGPT : la copie remet
   ces réglages à vrai à chaque lancement, mais Sparkle refuse de la
   remplacer ; ce réglage n'y est donc pas un défaut, seule une dérive de
   version l'est (`updates_tolerated`, décision opérateur 19/12, #584).
   ReChatGPT retire en plus de sa copie le seul module qui charge Sparkle
   (`Contents/Resources/native/sparkle.node`, `updater_module`) avant la
   signature : ChatGPT désactive alors son updater sans erreur, et
   l'inspection signale `updater-off` si le module revient (décision
   opérateur 19/12, #586).
4. **Gel enregistré** : le manifeste `~/Library/Application
   Support/Reprise/app-clones.json` porte la version upstream au moment du
   gel, la version du clone, la date et le bundle id.

## Invariants

- **L'originale `/Applications` n'est jamais mutée** : tout écrit cible
  `~/Applications/<Clone>.app`. Aucune exception.
- **L'app cible ne doit pas tourner pendant une mutation** : le PID est
  authentifié par chemin d'exécutable (jamais un nom de processus seul,
  leçon #198/#94) ; refus sinon.
- **Le patch Claude reste le pipeline #124** : `app_clones` gère identité,
  gel et signature ; le patch asar/slot d'un nouveau clone ReClaude passe
  par `desktop_patch.py`, puis `app_clones apply` finalise identité + gel.
- **Le holder dédie sa binaire au clone** : `chatgpt_desktop_pipe.py`
  résout `~/Applications/ReChatGPT.app/.../ChatGPT` pour le profil
  `dedicated` quand la copie existe (sinon `/Applications/ChatGPT.app`).
- **Le mode ChatGPT pur est vérifié avant tout dispatch (#248)** : avant
  l'envoi irréversible, le holder relit le sélecteur de mode en haut à
  gauche et, si « Codex » est actif, bascule vers « ChatGPT » puis **relit**
  ; le reçu ne porte `mode: "ChatGPT"` et `mode_verified: true` qu'après
  une relecture positive. Sans preuve positive (sélecteur absent, ambigu,
  état inconnu, clic sans effet, erreur CDP), l'envoi est refusé — jamais
  de `_dispatch` — et le reçu emporte la raison précise et les candidats
  DOM observés (borne 8 Kio). Ne comptent comme candidats que les éléments
  dont le texte **est exactement** « ChatGPT » ou « Codex »
  (insensible à la casse) : une simple mention comme la puce latérale
  « Trouver une skill UX/UI pour Codex » (reçu live) n'est ni un candidat
  ni une cible de clic — sonde, clic déclencheur et détection du mode
  appliquent ce libellé exact, `classify()` le re-filtre en défense
  complémentaire.
- **Bascule de mode : séquence pointeur + poll borné du menu (#248,
  correctif 2)** : le menu Radix du sélecteur ignore un `click` synthétique
  (reçu live `chatgpt-mode-248-live-a2`) — le clic déclencheur et le clic
  sur l'item simulent une séquence pointeur complète
  (`pointerdown`/`mousedown`/`pointerup`/`mouseup`/`click`, bouton 0, centre
  du rect, repli `el.click()` sans `PointerEvent`). Après le clic
  déclencheur, une sonde bornée (0,45 s max, pas de 0,1 s) attend
  l'ouverture du menu (`[role=menuitem]`/`[role=option]`, y compris sous le
  wrapper Radix) ; menu non ouvert = refus dédié `menu_not_opened`
  (distincte de `click_no_change`, réservée au clic sans effet et à la
  relecture inchangée), le reçu emportant un échantillon borné du
  menu/popper.
- **Holder enfant de Reprise (#564, lot 2)** : le holder est lancé, relancé et
  arrêté par Reprise.app (`reprise service-run chatgpt-holder`, page « Services et clones ») ; il sort si Reprise meurt (garde-fou kqueue) (décision
  opérateur 16/12, #564). ReChatGPT reste l'enfant du holder, donc petit-enfant de
  Reprise : `--remote-debugging-pipe` n'est utilisable que par le processus qui a
  lancé l'instance, ce qui exclut un lancement par LaunchServices (choix d'agent, à valider, #564).
  - Fin du holder (arrêt, relance, fermeture ou plantage de Reprise) : l'instance
    ReChatGPT possédée est fermée avec lui (décision opérateur 16/12, #564).
  - ReClaude (ouverte par LaunchServices, père launchd) est fermée par Reprise quand
    elle quitte, par une demande de fermeture normale (décision opérateur 16/12, #564).
  - Au démarrage, une instance de ce profil sans père (ppid 1, holder tué) est
    arrêtée et un verrou sans propriétaire vivant retiré ; une instance dont le
    père vit encore (holder en démarrage) n'est jamais touchée (choix d'agent, à valider, #564).
  - Plus aucun holder détaché : `send`, le bouton ReChatGPT et
    `reprise chatgpt-holder-start` ouvrent Reprise sans activation (`open -g -b
    local.reprise.native`) puis attendent le socket (décision opérateur 16/12, #564) ;
    `chatgpt_desktop_pipe.py serve` répond `managed_by_reprise`.
  - Un holder détaché d'avant #564 encore vivant reste « actif hors de Reprise » :
    l'arrêter (SIGTERM) suffit, Reprise lance le sien et récupère l'instance orpheline.
  Jamais de Chrome partagé avec un usage manuel (conflit de verrou singleton).
- **Identité du holder (#305)** : `serve` écrit `dedicated.holder.json`
  (0600, à côté du socket) une fois le socket lié — `pid`, `script`,
  `python`, `managed` (script sous les helpers d'une release ou du bundle de
  l'app, `app_bundle: true` depuis #564 ; à jour s'il a démarré après le début de
  la mise à jour, sinon `holder_app_not_relaunched`),
  `release_identity`, `started_at` — et le supprime à l'arrêt. `verify`
  (mise à jour gérée) le lit : holder hors release →
  `holder_unmanaged_path`, autre release → `holder_release_outdated` dans
  `connector_updates` (composant `chatgpt-holder`), **non bloquant** (hors
  `ok`) ; fichier absent → `unknown` ; socket muet → fichier périmé, ignoré.
- Divergence de versions admise : si l'originale avance, le clone reste
  gelé ; une refonte DOM peut nécessiter un recalage sélecteurs (leçon
  #226) visible dans les reçus (`selectors_stale`).

## Opérations gérées (inspect / plan / apply / verify)

Même logique que les composants gérés :

- **inspect** : présence, version clone vs upstream, identité, signature,
  auto-update, PID en cours ; `disk` (octets alloués, propres, partagés, nature
  `clone`/`copy`/`unknown`) mesuré par `getattrlist` (`ATTR_CMNEXT_PRIVATESIZE`),
  aussi pour la copie ReMetaAI (#581).
- **plan** : actions à exécuter (`clone`, `identity`, `updater-off`,
  `sign`, `update-off`, `refresh`, `freeze-record`) par clone.
- **apply** : exécution bornée avec gardes (disque, PID, cible) ; écrit le
  manifeste après chaque clone.
- **verify** : post-conditions (identité, signature valide, SU off,
  versions cohérentes avec le manifeste).

Le branchement comme composant natif de `managed_update.py`
(`COMPONENTS`) est prévu avec la release v0.1.20 ; en attendant,
`reprise/app_clones.py` porte les quatre opérations avec son manifeste
local et la même sémantique.

## Refresh après update upstream

Quand l'originale a été mise à jour et que le clone doit suivre :

1. quit + suppression du clone courant (c'est une sauvegarde possédée par
   l'opération, jamais une release référencée) ;
2. re-clone + identité + re-sign + SU off (`app_clones apply`) ;
3. ReClaude uniquement : re-run du pipeline #124 avant la finalisation ;
4. recalage éventuel des sélecteurs de capture (leçon #226 : le DOM peut
   avoir changé — vérifier sur une delegation t1 avant toute délégation
   réelle).

## Limites

- Le clone n'est **pas distribué** : il vit sur le Mac qui l'a créé (D3/D4
  hors périmètre).
- L'app opérateur peut tourner en parallèle ; le nom dans la barre de
  menus du clone est le sien (`ReChatGPT`/`ReClaude`), l'icône est la même
  (icns partagé).
- `operator_isolation_verified` reste false tant que la coexistence
  n'est pas prouvée formellement (#161).
