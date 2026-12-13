// Sonde PCC (#334, lot 1) : disponibilité de Private Cloud Compute dans le contexte du processus responsable.
// Compilée et lancée par probe-pcc-contexts.zsh, en binaire direct (contexte Terminal) puis en app LaunchServices.
// Mode app : availability, une vraie réponse PCC par l'API (le contrôle d'ascendance est dans fm, pas forcément
// dans le framework), fm enfant, pseudo-terminal de l'app, et un client du « fm serve » tenu par Terminal.
import Foundation
import FoundationModels

let args = CommandLine.arguments
let dir = args.count > 1 ? args[1] : NSTemporaryDirectory()

func save(_ name: String, _ text: String) {
    try? text.write(toFile: dir + "/" + name, atomically: true, encoding: .utf8)
}

// stdout et stderr dans un fichier (pas deux tubes : fm les refuse pour PCC).
func run(_ name: String, _ argv: [String]) {
    let path = dir + "/" + name
    FileManager.default.createFile(atPath: path, contents: nil)
    guard let out = FileHandle(forWritingAtPath: path) else { return }
    let process = Process()
    process.executableURL = URL(fileURLWithPath: argv[0])
    process.arguments = Array(argv.dropFirst())
    process.standardInput = FileHandle.nullDevice
    process.standardOutput = out
    process.standardError = out
    do { try process.run(); process.waitUntilExit() } catch { save(name, "lancement impossible : \(error)") }
}

let prefix = args.count > 2 ? args[2] : "direct"
switch PrivateCloudComputeLanguageModel().availability {
case .available: save(prefix + "-swift.txt", "✓ pcc available")
case .unavailable(let reason): save(prefix + "-swift.txt", "✗ pcc unavailable: \(reason)")
}
func pccRespond() async -> String {
    do {
        let session = LanguageModelSession(model: PrivateCloudComputeLanguageModel(), instructions: "Réponds en un mot.")
        return "✓ pcc respond: \((try await session.respond(to: "Dis ok.")).content)"
    } catch {
        return "✗ pcc respond: \(error)"
    }
}

if prefix == "app" {
    let answer = await withTaskGroup(of: String.self) { group in
        group.addTask { await pccRespond() }
        group.addTask { try? await Task.sleep(for: .seconds(90)); return "✗ pcc respond: délai de 90 s" }
        let first = await group.next() ?? "✗ pcc respond: aucun résultat"
        group.cancelAll()
        return first
    }
    save("app-respond.txt", answer)
    run("app-fm.txt", ["/usr/bin/fm", "models"])
    run("app-pty.txt", ["/usr/bin/script", "-q", "/dev/null", "/usr/bin/fm", "models"])
    if args.count > 3 {
        run("app-serve.txt", ["/usr/bin/curl", "-s", "--max-time", "90", "--unix-socket", args[3], "http://localhost/v1/chat/completions",
                              "-H", "Content-Type: application/json", "--data-binary", "@" + dir + "/pcc-body.json"])
    }
}
