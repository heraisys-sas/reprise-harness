// #463 : navigation et captures de Reprise sans clic (revue d'interface, captures avant/après des PR).
// Usage : swift tools/ui_pages.swift list | goto <page> | capture <dossier> [pages…]
// Navigation seule : la notification ne déclenche aucune action dans l'app.
import AppKit
import Foundation

let pages = ["overview", "sessions", "history", "stops", "pilotage", "personas", "projects", "templates", "integrations", "tokens", "services"]
let notification = Notification.Name("local.reprise.native.showPage")

func goto(_ page: String) {
    DistributedNotificationCenter.default().postNotificationName(notification, object: page, userInfo: nil, deliverImmediately: true)
}

func repriseWindowID() -> Int? {
    let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
    return info.first { ($0[kCGWindowOwnerName as String] as? String) == "Reprise" && ($0[kCGWindowLayer as String] as? Int) == 0 }?[kCGWindowNumber as String] as? Int
}

let args = Array(CommandLine.arguments.dropFirst())
switch args.first {
case "list":
    print(pages.joined(separator: "\n"))
case "goto" where args.count == 2 && pages.contains(args[1]):
    goto(args[1])
case "capture" where args.count >= 2:
    let dir = URL(fileURLWithPath: args[1])
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    let wanted = args.count > 2 ? Array(args.dropFirst(2)) : pages
    if let bad = wanted.first(where: { !pages.contains($0) }) { FileHandle.standardError.write("page inconnue : \(bad)\n".data(using: .utf8)!); exit(2) }
    NSWorkspace.shared.open(URL(fileURLWithPath: "/Applications/Reprise.app"))
    Thread.sleep(forTimeInterval: 1.5)
    guard let window = repriseWindowID() else { FileHandle.standardError.write("fenêtre Reprise introuvable\n".data(using: .utf8)!); exit(1) }
    for page in wanted {
        goto(page)
        Thread.sleep(forTimeInterval: 1.5)
        let out = dir.appendingPathComponent("\(page).png").path
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
        task.arguments = ["-x", "-o", "-l", String(window), out]
        try task.run(); task.waitUntilExit()
        print(out)
    }
default:
    FileHandle.standardError.write("usage : ui_pages.swift list | goto <page> | capture <dossier> [pages…]\n".data(using: .utf8)!)
    exit(2)
}
