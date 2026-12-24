// RelayKey (#313) : clé du modèle d'une mission DSH en micro-VM, gardée dans le Trousseau.
// L'élément n'autorise que ce programme : /usr/bin/security, Python ou DSH ne le lisent pas en silence.
// Comme n'importe qui peut lancer ce programme, la clé ne sort qu'après Touch ID ou le mot de passe
// macOS, à chaque lecture. Elle est saisie ici, au Terminal, et ne passe par aucun argument ni fichier.
// Signé avec le runtime durci (native-install) : aucune bibliothèque ne peut y être injectée.
// Signature toujours ad hoc : l'autorisation suit l'empreinte exacte de ce programme. Un certificat
// laisserait lire la clé, sans confirmation, à tout programme signé de même.
// Garder ce fichier petit et stable : le modifier impose de redéposer la clé.
import Foundation
import LocalAuthentication
import Security

final class Outcome: @unchecked Sendable {
    var success = false
    var code: LAError.Code?
}

func reply(_ value: [String: Any], _ status: Int32) -> Never {
    if let data = try? JSONSerialization.data(withJSONObject: value) { FileHandle.standardError.write(data) }
    exit(status)
}

func fail(_ code: String, _ status: OSStatus = 0) -> Never {
    reply(["code": code, "status": Int(status)], 1)
}

func confirm(_ reason: String) {
    #if TESTING
    if ProcessInfo.processInfo.environment["RELAYKEY_REFUSE"] != nil { fail("cancelled") }
    #else
    let context = LAContext()
    guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: nil) else { fail("unavailable") }
    let outcome = Outcome()
    let done = DispatchSemaphore(value: 0)
    context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) { success, error in
        outcome.success = success
        outcome.code = (error as? LAError)?.code
        done.signal()
    }
    done.wait()
    let cancelled: [LAError.Code] = [.userCancel, .appCancel, .systemCancel]
    if !outcome.success { fail(outcome.code.map(cancelled.contains) == true ? "cancelled" : "refused") }
    #endif
}

func typedKey() -> Data {
    #if TESTING
    let text = readLine() ?? ""
    #else
    var buffer = [CChar](repeating: 0, count: 4097)
    guard readpassphrase("Clé (saisie invisible) : ", &buffer, buffer.count, RPP_REQUIRE_TTY) != nil else { fail("no_terminal") }
    let text = String(cString: buffer)
    #endif
    let key = Data(text.trimmingCharacters(in: .whitespaces).utf8)
    guard !key.isEmpty, key.count <= 4096, key.allSatisfy({ $0 > 32 && $0 < 127 }) else { fail("invalid_key") }
    return key
}

let arguments = CommandLine.arguments
guard arguments.count == 3 || arguments.count == 4,
      arguments[2].range(of: "^[A-Za-z_][A-Za-z0-9_]{0,127}$", options: .regularExpression) != nil else { fail("invalid_request") }
let name = arguments[2]
// Aucune boîte du Trousseau : elle proposerait d'autoriser un autre programme pour toujours.
guard SecKeychainSetUserInteractionAllowed(false) == errSecSuccess else { fail("keychain_unavailable") }
var item: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                           kSecAttrService as String: "local.reprise.relay-key.v1", kSecAttrAccount as String: name]
#if TESTING
var testing: SecKeychain?
SecKeychainOpen(ProcessInfo.processInfo.environment["RELAYKEY_KEYCHAIN"]!, &testing)
let place: [String: Any] = [kSecUseKeychain as String: testing!]
item[kSecMatchSearchList as String] = [testing!]
#else
let place: [String: Any] = [:]
#endif

func stored() -> (OSStatus, Data?) {
    var found: CFTypeRef?
    let status = SecItemCopyMatching(item.merging([kSecReturnData as String: true]) { $1 } as CFDictionary, &found)
    return (status, found as? Data)
}

func remove() {
    // SecItemDelete refuse l'élément d'une version précédente ; l'API historique le supprime.
    var found: CFTypeRef?
    let status = SecItemCopyMatching(item.merging([kSecReturnRef as String: true]) { $1 } as CFDictionary, &found)
    if status == errSecItemNotFound { return }
    guard status == errSecSuccess, let found, CFGetTypeID(found) == SecKeychainItemGetTypeID() else { fail("keychain_unavailable", status) }
    let removed = SecKeychainItemDelete(found as! SecKeychainItem)
    if removed != errSecSuccess { fail("keychain_unavailable", removed) }
}

switch arguments[1] {
case "status":
    let (status, _) = stored()
    reply(["code": status == errSecSuccess ? "ready" : status == errSecItemNotFound ? "missing" : "not_authorized",
           "status": Int(status)], 0)
case "store":
    let key = typedKey()
    confirm("enregistrer la clé \(name) des missions DSH en micro-VM")
    remove()
    var access: SecAccess?
    guard SecAccessCreate("Reprise : clé \(name)" as CFString, nil, &access) == errSecSuccess, let access else { fail("keychain_unavailable") }
    var entry = item.merging(place) { $1 }
    entry.removeValue(forKey: kSecMatchSearchList as String)
    entry[kSecAttrLabel as String] = "Reprise : clé \(name) (micro-VM)"
    entry[kSecAttrAccess as String] = access
    entry[kSecValueData as String] = key
    let status = SecItemAdd(entry as CFDictionary, nil)
    if status != errSecSuccess { fail("keychain_unavailable", status) }
    reply(["code": "stored"], 0)
case "delete":
    confirm("supprimer la clé \(name) des missions DSH en micro-VM")
    remove()
    reply(["code": "deleted"], 0)
case "read":
    guard isatty(STDOUT_FILENO) == 0 else { fail("invalid_request") }
    let (status, _) = stored()  // rien à confirmer si la clé manque ou n'est plus lisible
    if status != errSecSuccess { fail(status == errSecItemNotFound ? "missing" : "not_authorized", status) }
    let project = String((arguments.count == 4 ? arguments[3] : "").filter { !$0.isNewline }.prefix(80))
    confirm("lancer une mission DSH en micro-VM avec la clé \(name), projet « \(project) »")
    guard let key = stored().1 else { fail("not_authorized") }
    FileHandle.standardOutput.write(key)
default:
    fail("invalid_request")
}
