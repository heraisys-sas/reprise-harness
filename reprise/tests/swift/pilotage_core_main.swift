// Vérifications pures de PilotageConversation.swift et PilotageMarkdown.swift (#725),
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
