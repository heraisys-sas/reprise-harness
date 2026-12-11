// Presence (#438) : confirmation de présence de l'opérateur (Touch ID ou mot de passe macOS)
// pour une écriture précise, désignée par son empreinte sha256. Appelé par la CLI Reprise
// au moment d'appliquer ; la preuve reste dans le processus qui écrit (équivalent du TTY).
// Aucune clé, aucun secret, aucun réseau : seule la décision de l'utilisateur est rendue.
import Foundation
import LocalAuthentication

struct Request: Decodable {
    let reason: String
    let sha256: String
}

final class Outcome: @unchecked Sendable {
    var success = false
    var code: LAError.Code?
}

func reply(_ value: [String: Any], _ status: Int32) -> Never {
    if let data = try? JSONSerialization.data(withJSONObject: value) {
        FileHandle.standardOutput.write(data)
    }
    exit(status)
}

let input = FileHandle.standardInput.readDataToEndOfFile()
guard input.count <= 16 * 1024,
      let request = try? JSONDecoder().decode(Request.self, from: input),
      request.sha256.range(of: "^[0-9a-f]{64}$", options: .regularExpression) != nil,
      !request.reason.isEmpty, request.reason.count <= 300 else {
    reply(["confirmed": false, "code": "invalid_request"], 2)
}
let context = LAContext()
var availability: NSError?
guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &availability) else {
    reply(["confirmed": false, "code": "unavailable", "message": availability?.localizedDescription ?? ""], 3)
}
let outcome = Outcome()
let done = DispatchSemaphore(value: 0)
let reason = request.reason + " (empreinte " + String(request.sha256.prefix(12)) + ")"
context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) { success, error in
    outcome.success = success
    outcome.code = (error as? LAError)?.code
    done.signal()
}
done.wait()
if outcome.success {
    reply(["confirmed": true, "sha256": request.sha256], 0)
}
let cancelled: Set<LAError.Code> = [.userCancel, .appCancel, .systemCancel]
reply(["confirmed": false, "code": outcome.code.map { cancelled.contains($0) ? "cancelled" : "refused" } ?? "refused"], 1)
