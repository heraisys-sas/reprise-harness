import AppKit
import SwiftUI
func n(_ id: String, _ g: String, _ name: String, _ level: String, _ dep: [String] = []) -> [String: Any] {
    ["id": id, "group": g, "name": name, "level": level, "label": level, "detail": "détail", "depends_on": dep, "config": "services"]
}
let nodes = [
    n("client:claude-code", "clients", "Claude Code", "configured"), n("client:codex", "clients", "Codex", "configured"),
    n("client:claude-desktop", "clients", "Claude Desktop", "configured"), n("client:dsh:desktop", "clients", "DeepSeek Harness · profil desktop", "configured"),
    n("client:antigravity", "clients", "Antigravity", "configured"),
    n("route:codex", "routes", "Codex", "configured", ["codexd"]), n("route:claude-desktop", "routes", "Claude Desktop", "blocked", ["claude-desktopd"]),
    n("route:claude-code", "routes", "Claude Code · CLI", "configured"), n("route:claude-code-worker", "routes", "Claude Code · worker", "todo"),
    n("route:chatgpt", "routes", "ChatGPT (ReChatGPT)", "configured", ["chatgpt-holder"]), n("route:metaai", "routes", "Meta AI (ReMetaAI)", "configured", ["metaai-trigger"]),
    n("route:dsh", "routes", "DeepSeek Harness · CLI headless", "configured"), n("route:autoclaw", "routes", "AutoClaw · zcode headless", "configured"),
    n("route:antigravity-app", "routes", "Antigravity.app · agentapi", "configured"), n("route:antigravity-cli", "routes", "CLI agy · Google AI Studio", "configured"),
    n("route:foundation-models", "routes", "Foundation Models · sur ce Mac", "ready"), n("route:autoclaw-app", "routes", "AutoClaw · app", "todo"),
    n("route:remote-ssh", "routes", "Agent distant · SSH", "configured"),
    n("codexd", "relays", "codexd · socket Codex", "ready"), n("claude-desktopd", "relays", "claude-desktopd · Quick Apply", "problem"),
    n("chatgpt-holder", "relays", "Holder ChatGPT · socket CDP", "todo"), n("metaai-trigger", "relays", "Déclencheur ReMetaAI · socket", "ready"),
]
let services = [n("service:scheduler", "services", "Planificateur", "ready"), n("reprise-checkpoint", "services", "reprise-checkpoint · compaction", "ready")]
let routes = nodes.filter { $0["group"] as? String == "routes" }
for m in AgentMap.merged(routes) { print(m["name"]!, "|", m["level"]!, "|", m["label"]!) }
_ = NSApplication.shared
for (name, width, height) in [("etroit", 460.0, 1000.0), ("large", 860.0, 900.0)] {
    let view = NSHostingView(rootView: AgentMap(nodes: nodes, services: services) { _ in }
        .padding(20).frame(width: width, height: height, alignment: .top).background(Color(nsColor: .windowBackgroundColor)))
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: width, height: height), styleMask: [.borderless], backing: .buffered, defer: false)
    window.contentView = view
    window.orderFrontRegardless()
    RunLoop.main.run(until: Date().addingTimeInterval(2))
    let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds)!
    view.cacheDisplay(in: view.bounds, to: rep)
    try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: "\(name).png"))
}
