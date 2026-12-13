// Pure checks of reprise/swift/Composer/ComposerCore.swift (#314 L1), run by
// test_composer_core_swift.py: no microphone, no model, no app launch.
import Foundation
var failures = 0
func check(_ ok: Bool, _ what: String, line: Int = #line) { if !ok { failures += 1; print("FAIL l.\(line): \(what)") } }

// Merge rule/model
var d = RoutingDecision(rule: RuleVerdict(rule: "paid_route", role: .operateur, reason: "Payant", secret: false), modelRole: .refus, modelReason: "x")
check(d.agreement == .disagree && d.role == .operateur && d.alternative == .refus && d.source == "rule", "disagree")
d.override = .chercheur
check(d.role == .chercheur && d.source == "operator" && d.alternative == nil && d.reason == nil, "override")
let m = RoutingDecision(rule: nil, modelRole: .worker, modelReason: "cadré")
check(m.agreement == .modelOnly && m.source == "model" && m.reason == "cadré", "model only")
let a = RoutingDecision(rule: RuleVerdict(rule: "deployment", role: .operateur, reason: "r", secret: false), modelRole: .operateur)
check(a.agreement == .agree && a.alternative == nil, "agree")
let refused = RoutingDecision(rule: RuleVerdict(rule: "secret_literal", role: .refus, reason: "r", secret: true), modelRole: nil)
check(refused.source == nil && refused.blocksDeposit && refused.agreement == .ruleOnly, "refus has no source")
check(RuleVerdict(json: ["rule": "deletion", "role": "operateur", "reason": "r"])?.role == .operateur, "json verdict")
check(RuleVerdict(json: ["rule": "x", "role": "chef", "reason": "r"]) == nil, "unknown role")

// Card serialisation within 1024 bytes
var card = RequestCard(project: "reprise-harness", title: "Dictée vocale", goal: "Étudier la dictée", criteria: ["Mesure", " ", "Reco"], constraints: [], questions: [])
check(card.serialized == "Dictée vocale\nProjet : reprise-harness\nObjectif : Étudier la dictée\nCritères :\n- Mesure\n- Reco", "serialized")
check(card.fits && card.byteCount == card.serialized.utf8.count, "fits")
card.goal = String(repeating: "é", count: 600)
check(!card.fits && card.byteCount > 1024, "over 1024 never truncated")
check(!RequestCard().fits, "empty card does not fit")
check(plainDeposit("  texte  ", project: "p") == "Projet : p\ntexte", "plain deposit")

// Reason bounded for the inbox v2 contract
check(inboxReason("  Une\nraison\t\u{7}courte ") == "Une raison courte", "reason one line")
check(inboxReason(" \n ") == nil && inboxReason(nil) == nil, "blank reason")
let long = inboxReason(String(repeating: "é", count: 200))!
check(long.utf8.count <= 280 && long.utf8.count >= 278, "reason capped on character boundary")

// Gauges and tail
check(gaugeZone(100, of: 8192) == .comfortable && gaugeZone(6000, of: 8192) == .tight && gaugeZone(9000, of: 8192) == .over, "zones")
check(transcriptTail("a b c d e f g h i j", fraction: 0.3) == "h i j", "tail")
check(transcriptTail("a b", fraction: 1) == "a b", "tail full")

// Coalescer: ~100 ms grouping
var co = VolatileCoalescer(interval: 0.1)
check(co.offer("a", now: 0) == "a", "first passes")
check(co.offer("ab", now: 0.03) == nil && co.offer("abc", now: 0.06) == nil, "grouped")
check(co.tick(now: 0.08) == nil && co.tick(now: 0.11) == "abc" && co.tick(now: 0.3) == nil, "tick releases latest once")
_ = co.offer("x", now: 0.35); _ = co.offer("xy", now: 0.36); co.finalize()
check(co.tick(now: 1) == nil, "final supersedes")

// Issues
check(ComposerIssue.inbox("ok") == nil && ComposerIssue.inbox("write_uncertain") == .writeUncertain && ComposerIssue.inbox("capacity_exceeded") == .inboxFull, "inbox mapping")
check(ComposerIssue.inbox("secret_detected") == .secretDetected && ComposerIssue.inbox(nil) == .inboxUnavailable, "inbox mapping 2")
check(ComposerIssue.writeUncertain.actions == [.retry], "uncertain retries same id")
check(ComposerIssue.contextExceeded(used: 9140, limit: 8192).title.contains("9 140 / 8 192"), "context title")
check(RepriseRole.assignable.count == 6 && !RepriseRole.assignable.contains(.refus), "assignable roles")
print(failures == 0 ? "OK composer core" : "FAILED \(failures)")
exit(failures == 0 ? 0 : 1)
