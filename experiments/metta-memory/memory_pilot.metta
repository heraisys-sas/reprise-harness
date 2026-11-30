; Bras (e) : MeTTa pilote l'AFM. Atomes d'entrée : (unit seq src len ack) ; atomes ancrés afm-classify, afm-contradicts.
; Règle de sélection : tour opérateur, au moins 15 caractères, pas un simple accusé (identique à microq.should_classify).
(= (ask $u) (match &self (unit $u "operateur" $n False) (if (>= $n 15) (afm-classify $u) (empty))))
; Contradiction : seulement pour les paires lexicales candidates ; la réponse entre dans l'espace avec sa provenance.
(= (confirm) (match &self (cand $a $b) (if (afm-contradicts $a $b) (add-atom &self (opp $a $b)) (empty))))
