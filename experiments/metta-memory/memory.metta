; Cycle de vie de la mémoire (spike #328) — mêmes règles M1–M4 que memory_rules.py (SQL).
; Atomes d'entrée : (fact id scope seq kind neg src auth) (dup a b) (opp a b) (horizon h)

(= (authsrc $s) (or (== $s "operateur") (== $s "recu")))

; M1 dédup : a est fusionné dans b (le plus petit b est retenu côté Python, comme MIN en SQL)
(= (merged) (match &self (dup $a $b) (m $a $b)))

; M2 contradiction : arbitrage par autorité puis par ancienneté, jamais par l'AFM
(= (superseded) (match &self (opp $a $b)
  (match &self (fact $a $_sa $qa $_ka $_na $_ra $ua)
    (match &self (fact $b $_sb $qb $_kb $_nb $_rb $ub)
      (if (or (< $ua $ub) (and (== $ua $ub) (< $qa $qb))) (s $a $b) (s $b $a))))))

; M3 promotion : au moins un doublon venant d'une source d'autorité, fait lui-même d'autorité
(= (promoted) (match &self (dup $d $f)
  (match &self (fact $f $_s $_q $_k $_n $src $_u)
    (match &self (fact $d $_s2 $_q2 $_k2 $_n2 $sd $_u2)
      (if (and (authsrc $src) (authsrc $sd)) (p $f) (empty))))))

; M4 élagage temporel : seulement les faits assistant de type "fait", antérieurs à l'horizon
(= (pruned) (match &self (horizon $h)
  (match &self (fact $f $_s $q "fait" $_n "assistant" $_u)
    (if (< $q $h) (x $f) (empty)))))
