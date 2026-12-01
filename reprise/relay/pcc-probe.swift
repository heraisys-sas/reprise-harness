// Sonde PCC (#334, lot 1) : disponibilité de Private Cloud Compute dans le contexte du processus responsable.
// Compilée et lancée par probe-pcc-contexts.zsh, en binaire direct (contexte Terminal) puis en app LaunchServices.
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
if prefix == "app" {
    run("app-fm.txt", ["/usr/bin/fm", "models"])
    run("app-pty.txt", ["/usr/bin/script", "-q", "/dev/null", "/usr/bin/fm", "models"])
}
