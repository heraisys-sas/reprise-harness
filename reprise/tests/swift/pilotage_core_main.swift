// Vérifications pures de PilotageCalculator, PilotageConversation et PilotageMarkdown (#725),
// lancées par test_pilotage_core_swift.py : ni interface, ni modèle, ni processus.
import Foundation
var failures = 0
func check(_ ok: Bool, _ what: String, line: Int = #line) { if !ok { failures += 1; print("FAIL l.\(line): \(what)") } }

// Contexte envoyé
let q1 = PilotageMessage(role: .user, text: "Un")
let a1 = PilotageMessage(role: .assistant, text: "Réponse un", harness: "dsh")
let broken = PilotageMessage(role: .assistant, text: "Panne", problem: true)
let halted = PilotageMessage(role: .assistant, text: "Arrêtée", stopped: true)
let q2 = PilotageMessage(role: .user, text: "Deux")
var talk = PilotageConversation(projectID: "p", messages: [q1, a1, broken, halted, q2])
check(talk.text(asking: q1.id) == "Un", "première question sans contexte")
let sent = talk.text(asking: q2.id)
check(sent.contains("Vous : Un") && sent.contains("Réponse : Réponse un") && sent.hasSuffix("Nouvelle demande :\nDeux"), "contexte")
check(!sent.contains("Panne") && !sent.contains("Arrêtée"), "échecs et arrêts exclus")
check(talk.text(asking: q2.id, after: a1.id) == "Deux", "suite native sans recopie")
check(talk.question(before: halted.id)?.id == q1.id, "question d'une réponse")
talk.messages[0].text = String(repeating: "x", count: 20_000)
check(talk.text(asking: q2.id).count < PilotageConversation.contextLimit + 200, "contexte borné")
check(talk.title.count == 61 && PilotageConversation(projectID: "p", messages: [q1]).title == "Un", "titre")

// Calculatrice
func result(_ question: String) -> String? { PilotageCalculator.direct(question)?.text.replacingOccurrences(of: "\u{202F}", with: " ") }
let sums: [(String, String)] = [
    ("17 × 23", "17 × 23 = 391"), ("17x23 = ?", "17 × 23 = 391"), ("Combien font 0,1 + 0,2 ?", "0,1 + 0,2 = 0,3"),
    ("calcule 28/12", "28 ÷ 12 ≈ 2,3333333333"), ("(1 234,5 + 1) * 2", "(1 234,5 + 1) × 2 = 2 471"),
    ("147 - 20 %", "147 − 20 % = 117,6"), ("15 % de 80", "15 % × 80 = 12"), ("-2^2 + 1", "−2^2 + 1 = −3"),
    ("2 + 3 × 4", "2 + 3 × 4 = 14"), ("10 / 4 / 5", "10 ÷ 4 ÷ 5 = 0,5"), ("2^-2 * 1", "2^−2 × 1 = 0,25"),
    ("1 000 000 × 1 000 000", "1 000 000 × 1 000 000 = 1 000 000 000 000"), ("1 / 3 000 000 000 000", "1 ÷ 3 000 000 000 000 ≈ 0,00000000000033333333"),
]
for (question, expected) in sums { check(result(question) == expected, "\(question) : \(result(question) ?? "nil")") }
for other in ["28/12", "10-12", "2026-12-28", "#725", "42", "-5", "1 / 0", "17 % 5", "3 licences à 49 €", "2 + ", "(2 + 3", "1.2.3 + 1",
              "10^1000", "2^0,5", "Bonjour", "", "24/7", "+33 6 12 34 56 78", String(repeating: "(", count: 150) + "1"] {
    check(result(other) == nil, "pas un calcul : \(other) : \(result(other) ?? "")")
}
let quote = "3 licences à 49 € avec 20 % de remise, combien ?"
let sale = PilotageCalculator.evaluate("3 * 49 - 20 %")!
func posed(_ expression: String, _ question: String) -> Bool {
    PilotageCalculator.evaluate(expression).map { PilotageCalculator.poses($0, for: question) } ?? false
}
check(posed("3 * 49 - 20 %", quote), "opération posée")
check(posed("240 / (1 + 20 / 100)", "240 € TTC, combien HT à 20 % ?"), "hors taxes posé")
check(!posed("3 * 49", quote), "remise oubliée")
check(!posed("84 / 7", "un repas à 84 € pour 6, combien chacun ?"), "nombre inventé")
func supported(_ answer: String, _ question: String, _ calculations: [PilotageCalculation] = []) -> Bool {
    PilotageCalculator.supports(answer, to: question, given: question, calculations: calculations)
}
check(sale.value == Decimal(string: "117.6")!, "remise")
check(supported("Le total est de 117,60 € pour 3 licences.", quote, [sale]), "résultat de la calculatrice")
check(!supported("Le total est de 117,60 €.", quote), "chiffre sans calculatrice")
check(!supported("Le total est de 118,20 €.", quote, [sale]), "chiffre différent de la calculatrice")
check(supported("Environ 33,33.", "100 divisé par 3", [PilotageCalculator.evaluate("100/3")!]), "arrondi lisible")
check(PilotageCalculator.states("Environ 33,33 €", PilotageCalculator.evaluate("100/3")!) && !PilotageCalculator.states("100 € à 3", PilotageCalculator.evaluate("100/3")!), "résultat donné ou non")
check(supported("1. ASI1\n2. AFM", "Classe ces 2 noms : AFM, ASI1"), "numéros de liste et noms")
check(supported("En 1789.", "En quelle année a eu lieu la prise de la Bastille ?"), "connaissance sans calcul")

// Fichier local : seulement si le test fournit un dossier
if CommandLine.arguments.count > 1 {
let folder = URL(fileURLWithPath: CommandLine.arguments[1]).appendingPathComponent(UUID().uuidString)
let file = folder.appendingPathComponent("conversations.json")
talk.messages.append(PilotageMessage(role: .assistant, text: "…", pending: true))
talk.thread = PilotageThread(id: "s", harness: "dsh", route: "DSH", last: a1.id)
do { try PilotageArchive.save([talk, PilotageConversation(projectID: "vide")], unchecked: [q2.id], to: file) } catch { check(false, "\(error)") }
let mode = (try? FileManager.default.attributesOfItem(atPath: file.path))?[.posixPermissions] as? NSNumber
check(mode?.intValue == 0o600, "fichier privé")
let back = PilotageArchive.load(from: file)
check(back.count == 1 && back[0].thread == talk.thread, "aller-retour, conversation vide non gardée")
check(back[0].messages.last?.stopped == true && back[0].messages.last?.text == PilotageArchive.interrupted, "attente interrompue")
let old = #"{"version":1,"conversations":[{"id":"\#(UUID().uuidString)","projectID":"p","updated":0,"messages":[{"id":"\#(UUID().uuidString)","role":"user","text":"Un","route":"","billing":"","harness":"","step":"","pending":false,"problem":false,"stopped":false,"key":"","local":false}]}]}"#
let before = folder.appendingPathComponent("ancien.json")
try? Data(old.utf8).write(to: before)
check(PilotageArchive.load(from: before).first?.messages.first?.text == "Un", "fichier d'avant la calculatrice relu")
check(!back[0].messages.contains { $0.id == q2.id }, "question non contrôlée jamais écrite")
let many = (0..<60).map { PilotageConversation(projectID: "p", messages: [q1], updated: Date(timeIntervalSince1970: Double($0))) }
try? PilotageArchive.save(many, to: file)
check(PilotageArchive.load(from: file).count == PilotageArchive.limit, "nombre borné")
try? Data("{".utf8).write(to: file)
check(PilotageArchive.load(from: file).isEmpty, "fichier illisible")
check((try? FileManager.default.contentsOfDirectory(atPath: folder.path))?.contains { $0.contains("illisible") } == true, "copie mise de côté")
try? FileManager.default.removeItem(at: folder)
}

// Markdown
typealias Item = PilotageBlock.Item
func same(_ source: String, _ expected: [PilotageBlock], line: Int = #line) {
    let found = PilotageMarkdown.blocks(source)
    check(found == expected, "\(source.debugDescription) → \(found)", line: line)
}
same("# Titre\nTexte\nsuite\n\nAutre", [.heading(1, "Titre"), .paragraph("Texte\nsuite"), .paragraph("Autre")])
same("#725 est ouverte", [.paragraph("#725 est ouverte")])
same("Liste :\n- un\n  - deux\n\n- [x] trois\n1. quatre", [.paragraph("Liste :"), .list([
    Item(level: 0, marker: "•", text: "un"), Item(level: 1, marker: "•", text: "deux"),
    Item(level: 0, marker: "☑", text: "trois"), Item(level: 0, marker: "1.", text: "quatre")])])
same("- un\n  suite\n\nFin", [.list([Item(level: 0, marker: "•", text: "un\nsuite")]), .paragraph("Fin")])
same("**gras** en tête\n-5 degrés", [.paragraph("**gras** en tête\n-5 degrés")])
same("```swift\nlet a = 1\n\n# pas un titre\n```\nfin", [.code("let a = 1\n\n# pas un titre"), .paragraph("fin")])
same("```\nouvert", [.code("ouvert")])
same("> cité\n> encore\n---", [.quote("cité\nencore"), .rule])
same("| a | b |\n|---|:-:|\n| 1 |", [.table([["a", "b"], ["1", ""]])])
same("a | b", [.paragraph("a | b")])
same("", [])

print(failures == 0 ? "OK pilotage core" : "\(failures) échec(s)")
exit(failures == 0 ? 0 : 1)
