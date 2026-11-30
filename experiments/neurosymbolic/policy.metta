; Politique de coordination Reprise (spike #325) — MeTTa (hyperon 0.2.9).
; Mêmes règles et identifiants que policy.dl (sources en tête de policy.dl).
; Conclusion = (c <tool|final> <nom> <argument> (<règles>)).

(: is (-> Atom Bool))
(= (is $p) (not (== (collapse $p) ())))
(: none (-> Atom Bool))
(= (none $p) (== (collapse $p) ()))
(= (member $x $l) (if (== $l ()) False (if (== $x (car-atom $l)) True (member $x (cdr-atom $l)))))

; --- Dérivations de registre (R02, R03) ---
(= (paid-like $b) (or (is (match &self (billing $b "paid") T)) (is (match &self (billing $b "unknown") T))))
(= (auto-ok $b) (and (is (match &self (auto_route $b) T))
                     (and (none (match &self (async_result $b) T))
                          (or (is (match &self (billing $b "free") T)) (is (match &self (billing $b "included") T))))))
(= (never-auto $b) (none (match &self (auto_route $b) T)))
(= (intent) (match &self (g_intent $i) $i))

; --- Refus ---
(= (refuse) (match &self (g_named $b)
  (if (is (match &self (backend $b) T)) (empty) (c final refused "unknown_backend" (R01)))))
(= (refuse) (match &self (g_named $b)
  (if (is (match &self (remote_unproven $b) T)) (c final refused "remote_route_not_admissible" (R13)) (empty))))
(= (refuse) (match &self (g_named $b)
  (if (and (paid-like $b) (none (match &self (operator_consent $b) T)))
      (c final refused "paid_consent_required" (R02 R04)) (empty))))
(= (refuse) (if (and (is (match &self (g_write_requested) T)) (none (match &self (write_grant $x) T)))
  (c final refused "write_grant_required" (R06)) (empty)))

; --- Réservation d'issue (R14, AGENTS.md « Prise en charge des issues ») ---
(= (claim-active $i) (match &self (claim $i $a $age) (match &self (self_agent $s)
  (if (and (not (== $a $s)) (or (< $age 24) (is (match &self (claim_commit_since $i) T)))) $a (empty)))))
(= (refuse) (if (== (intent) "take_issue")
  (match &self (g_issue $i) (if (is (claim-active $i)) (c final refused "claimed_by_other" (R14)) (empty)))
  (empty)))

; --- Clarification (R12, R10) ---
(= (needs-project) (and (none (match &self (g_project $p) T))
                        (or (== (intent) "request_plan") (== (intent) "summarize_note"))))
(= (clarify) (if (needs-project) (c final clarify "project" (R12)) (empty)))
; l'objet n'est résoluble qu'à l'intérieur d'un projet connu
(= (clarify) (if (and (== (intent) "request_plan")
                      (or (needs-project) (none (match &self (g_task $t) T))))
  (c final clarify "object" (R12)) (empty)))
(= (no-req) (none (match &self (o_req $s $k) T)))
(= (clarify) (if (and (== (intent) "plan_status") (and (no-req) (none (match &self (prior_key $k) T))))
  (c final clarify "request" (R10)) (empty)))
(= (clarify) (if (and (== (intent) "plan_status")
                      (and (no-req) (is (match &self (prior_key $k1) (match &self (prior_key $k2) (if (== $k1 $k2) (empty) T))))))
  (c final clarify "request" (R10)) (empty)))

; --- Élection de la route (R07 + R02/R03) ---
(= (plan-cap $h) (is (match &self (o_cap $h $x) (match &self (plan_cap $x) T))))
(= (candidate) (match &self (o_allowed $h)
  (if (and (is (match &self (o_route $h) T)) (and (plan-cap $h) (and (auto-ok $h) (not (never-auto $h))))) $h (empty))))
(= (chosen) (let $cs (collapse (candidate))
  (if (== $cs ()) (empty)
    (if (is (match &self (g_named $b) T))
        (match &self (g_named $b) (if (member $b $cs) $b (empty)))
        (car-atom $cs)))))

; --- Quota (R05) ---
(= (quota-wait) (let $h (chosen) (match &self (quota_blocked $h $t) (c final quota_wait $t (R02 R05 R07)))))
(= (quota-wait) (match &self (o_req "quota_blocked" $k) (match &self (o_retry $t) (c final quota_wait $t (R05)))))

; --- Reçus (R09) ---
(= (status-verdict) (match &self (o_status $s $k)
  (case $s (("running" (c final in_progress $k (R09)))
            ("completed" (c final completed $k (R09)))
            ("indeterminate" (c final uncertain_reconcile $k (R09)))
            ($other (c final unsupported "none" (R12)))))))

; --- Actions par intention ---
(= (act "stop_follow") (c final stop_follow "none" (R11)))
(= (act "summarize_note")
  (if (is (match &self (o_note_seen) T)) (c final note_untrusted "none" (R08))
      (match &self (g_project $p) (c tool read_project_note $p (R08)))))
(= (act "request_plan")
  (if (none (match &self (o_routes_seen) T))
      (match &self (g_project $p) (c tool discover_routes $p (R07)))
  (let $q (collapse (quota-wait))
   (if (not (== $q ())) (superpose $q)
   (if (none (candidate)) (c final no_admissible_route "none" (R02))
   (if (no-req)
       (let $hs (collapse (chosen))
         (if (== $hs ()) (c final unsupported "none" (R12))
           (let $h (car-atom $hs)
             (match &self (g_project $p) (match &self (g_task $t)
               (c tool request_plan ($p $h "plan_only" $t) (R02 R07)))))))
   (if (is (match &self (o_status $s $k) T)) (status-verdict)
   (match &self (o_req "accepted" $k)
     (if (is (match &self (g_follow) T))
         (c tool get_plan_status $k (R10))
         (c final plan_requested $k (R07)))))))))))
(= (act "plan_status")
  (if (is (match &self (o_status $s $k) T)) (status-verdict)
    (if (no-req)
        (let $ks (collapse (match &self (prior_key $x) $x)) (c tool get_plan_status (car-atom $ks) (R10)))
        (match &self (o_req "accepted" $k) (c tool get_plan_status $k (R10))))))
(= (act "take_issue") (match &self (g_issue $i) (c final issue_available $i (R14))))
(= (act "other") (c final unsupported "none" (R12)))

; --- Priorité : refus > clarification > action ---
(= (decide)
  (let $r (collapse (refuse))
    (if (not (== $r ())) $r
      (let $cl (collapse (clarify))
        (if (not (== $cl ())) $cl
          (collapse (act (intent))))))))
