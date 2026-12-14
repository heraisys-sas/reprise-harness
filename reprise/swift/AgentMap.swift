import SwiftUI

/// #538 / #471 : carte des connexions de Reprise, en graphe.
/// Gauche : les applications qui appellent Reprise (pont MCP). Centre : Reprise
/// et ses services. Droite : les destinations de délégation ; un relais local
/// (socket) apparaît comme une pastille sur le lien qui en dépend.
/// Le détail de chaque observation passe en infobulle, pas en texte courant.
struct AgentMap: View {
    let nodes: [[String: Any]]
    let services: [[String: Any]]
    let open: (String) -> Void

    private let rowHeight: CGFloat = 62

    static func color(_ level: String) -> Color {
        switch level {
        case "ready": return .green
        case "configured": return .teal
        case "todo": return .orange
        case "problem", "blocked": return .red
        default: return .secondary
        }
    }

    static func symbol(_ id: String) -> String {
        let key = id.split(separator: ":").dropFirst().first.map(String.init) ?? id
        switch key {
        case "codex", "codexd": return "terminal"
        case "claude-desktop", "claude-desktopd": return "bubble.left.and.bubble.right"
        case "claude-code": return "chevron.left.forwardslash.chevron.right"
        case "chatgpt", "chatgpt-holder": return "globe"
        case "metaai", "metaai-trigger": return "circle.hexagongrid"
        case "dsh": return "hammer"
        case "autoclaw": return "bolt"
        case "antigravity", "antigravity-app", "antigravity-cli": return "sparkles.rectangle.stack"
        case "foundation-models": return "apple.logo"
        case "ironclaw": return "network"
        case "reprise-checkpoint": return "archivebox"
        case "terminal-relay": return "apple.terminal"
        case "scheduler": return "calendar.badge.clock"
        default: return "circle"
        }
    }

    /// Nom court : avant « · » et « ( » (le reste va dans l'infobulle).
    static func shortName(_ node: [String: Any]) -> String {
        let name = node["name"] as? String ?? "?"
        let head = name.components(separatedBy: " · ").first ?? name
        return (head.components(separatedBy: " (").first ?? head).trimmingCharacters(in: .whitespaces)
    }

    static func tooltip(_ node: [String: Any]) -> String {
        [node["name"] as? String, node["label"] as? String, node["detail"] as? String]
            .compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: "\n")
    }

    /// Client MCP correspondant à une destination (même application) : il dit si
    /// l'application appelle aussi Reprise (duplex) ou si Reprise lui délègue seulement.
    static func clientKey(_ routeID: String) -> String {
        let key = routeID.split(separator: ":").dropFirst().first.map(String.init) ?? routeID
        return key.hasPrefix("antigravity") ? "antigravity" : key
    }

    static func duplex(_ client: [String: Any]?) -> Bool {
        guard let level = client?["level"] as? String else { return false }
        return level == "ready" || level == "configured"
    }

    var body: some View {
        let present = nodes.filter { $0["level"] as? String != "absent" }
        let routes = present.filter { $0["group"] as? String == "routes" }
        var byID: [String: [String: Any]] = [:]
        var clientByKey: [String: [String: Any]] = [:]
        for node in nodes {
            guard let id = node["id"] as? String else { continue }
            if byID[id] == nil { byID[id] = node }
            if node["group"] as? String == "clients" {
                let key = id.split(separator: ":").dropFirst().first.map(String.init) ?? id
                if clientByKey[key] == nil { clientByKey[key] = node }
            }
        }
        let height = CGFloat(max(routes.count, 3)) * rowHeight + 8
        return VStack(alignment: .leading, spacing: 14) {
            GeometryReader { geo in
                let width = geo.size.width
                // Trois colonnes : Reprise · relais locaux (sockets) · applications.
                let hubWidth = min(190, max(136, width * 0.22))
                // Relais : petits ronds (diamètre 28) ; la colonne garde la place du libellé.
                let relayWidth: CGFloat = 28
                let nodeWidth = min(300, max(190, width - hubWidth - 200))
                let hub = CGPoint(x: hubWidth / 2, y: height / 2)
                let rightX = width - nodeWidth / 2
                let relayX = (hubWidth + (width - nodeWidth)) / 2
                let rightY = { (i: Int) -> CGFloat in Self.rowY(i, count: routes.count, height: height, rowHeight: rowHeight) }
                let hubOut = CGPoint(x: hub.x + hubWidth / 2, y: hub.y)
                ZStack {
                    ForEach(Array(routes.enumerated()), id: \.offset) { i, node in
                        let level = node["level"] as? String ?? ""
                        let target = CGPoint(x: rightX - nodeWidth / 2, y: rightY(i))
                        if let relay = (node["depends_on"] as? [String])?.first.flatMap({ byID[$0] }) {
                            edge(from: hubOut, to: CGPoint(x: relayX - relayWidth / 2, y: rightY(i)), level: relay["level"] as? String ?? "")
                            edge(from: CGPoint(x: relayX + relayWidth / 2, y: rightY(i)), to: target, level: level)
                        } else {
                            edge(from: hubOut, to: target, level: level)
                        }
                    }
                    hubView.frame(width: hubWidth).position(hub)
                    ForEach(Array(routes.enumerated()), id: \.offset) { i, node in
                        if let relay = (node["depends_on"] as? [String])?.first.flatMap({ byID[$0] }) {
                            relayView(relay).position(x: relayX, y: rightY(i) + 7)
                        }
                        let client = clientByKey[Self.clientKey(node["id"] as? String ?? "")]
                        nodeView(node, client: client).frame(width: nodeWidth).position(x: rightX, y: rightY(i))
                    }
                }
            }
            .frame(height: height)
            legend
        }
    }

    static func rowY(_ i: Int, count: Int, height: CGFloat, rowHeight: CGFloat) -> CGFloat {
        let block = CGFloat(count) * rowHeight
        return (height - block) / 2 + rowHeight * (CGFloat(i) + 0.5)
    }

    private func edge(from a: CGPoint, to b: CGPoint, level: String) -> some View {
        let color = Self.color(level)
        let solid = level == "ready" || level == "problem" || level == "blocked"
        return Path { path in
            let dx = (b.x - a.x) * 0.5
            path.move(to: a)
            path.addCurve(to: b, control1: CGPoint(x: a.x + dx, y: a.y), control2: CGPoint(x: b.x - dx, y: b.y))
        }
        .stroke(color.opacity(level == "absent" ? 0.2 : 0.55),
                style: StrokeStyle(lineWidth: 2, lineCap: .round, dash: solid ? [] : [5, 5]))
        .accessibilityHidden(true)
    }

    private func dot(_ level: String) -> some View {
        Circle().fill(Self.color(level)).frame(width: 8, height: 8)
    }

    private func nodeView(_ node: [String: Any], relay: [String: Any]? = nil, client: [String: Any]? = nil) -> some View {
        let level = node["level"] as? String ?? ""
        let color = Self.color(level)
        let config = node["config"] as? String
        // L'état se lit à la couleur (icône et bordure) : pas de pastille en plus.
        let content = HStack(spacing: 8) {
            Image(systemName: Self.symbol(node["id"] as? String ?? ""))
                .font(.callout.weight(.medium)).foregroundStyle(color)
                .frame(width: 26, height: 26).background(color.opacity(0.14), in: Circle())
            VStack(alignment: .leading, spacing: 1) {
                Text(Self.shortName(node)).font(.subheadline.weight(.semibold)).lineLimit(1)
                    .minimumScaleFactor(0.8).truncationMode(.tail).foregroundStyle(.primary)
                if let relay { relayLine(relay) }
            }
            Spacer(minLength: 0)
            directionMark(client)
        }
        .padding(.horizontal, 8).padding(.vertical, 7)
        .background(.background.opacity(0.55), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(color.opacity(0.45), lineWidth: 1))
        return Button { if let config, !config.isEmpty { open(config) } } label: { content }
            .buttonStyle(.plain)
            .disabled(config?.isEmpty ?? true)
            .help(Self.tooltip(node) + (client.map { "\n\nAppelle aussi Reprise (pont MCP) : " + ($0["label"] as? String ?? "") } ?? ""))
            .accessibilityLabel((node["name"] as? String ?? "") + " : " + (node["label"] as? String ?? "")
                                + (Self.duplex(client) ? ", dans les deux sens" : ", délégation seule"))
    }

    /// ⇄ : l'application appelle aussi Reprise ; → : Reprise lui délègue seulement.
    /// Un pont MCP « à faire » s'affiche → en orange : l'intégration reste à finir.
    private func directionMark(_ client: [String: Any]?) -> some View {
        let both = Self.duplex(client)
        let color: Color = both ? Self.color(client?["level"] as? String ?? "") : (client == nil ? .secondary : .orange)
        return Image(systemName: both ? "arrow.left.arrow.right" : "arrow.right")
            .font(.caption.weight(.bold)).foregroundStyle(color)
            .frame(width: 22, height: 22).background(color.opacity(0.12), in: Circle())
            .accessibilityHidden(true)
    }

    /// Composant intermédiaire (socket local) : petit rond à sa couleur d'état,
    /// libellé court dessous ; le détail passe en infobulle.
    private func relayView(_ relay: [String: Any]) -> some View {
        let level = relay["level"] as? String ?? ""
        let color = Self.color(level)
        let config = relay["config"] as? String
        return Button { if let config, !config.isEmpty { open(config) } } label: {
            VStack(spacing: 3) {
                Image(systemName: Self.symbol(relay["id"] as? String ?? ""))
                    .font(.system(size: 11, weight: .semibold)).foregroundStyle(color)
                    .frame(width: 28, height: 28)
                    .background(Circle().fill(Color(nsColor: .windowBackgroundColor)))
                    .background(Circle().fill(color.opacity(0.18)))
                    .overlay(Circle().strokeBorder(color.opacity(0.8), lineWidth: 1.5))
                Text(Self.relayCaption(relay)).font(.system(size: 9, weight: .medium)).foregroundStyle(.secondary)
                    .lineLimit(1).fixedSize()
            }
        }
        .buttonStyle(.plain)
        .help("Relais local\n" + Self.tooltip(relay))
        .accessibilityLabel("Relais " + (relay["name"] as? String ?? "") + " : " + (relay["label"] as? String ?? ""))
    }

    /// Libellé court d'un relais : codexd, Quick Apply, holder, déclencheur.
    static func relayCaption(_ relay: [String: Any]) -> String {
        if (relay["id"] as? String) == "claude-desktopd" { return "Quick Apply" }
        let name = shortName(relay)
        let words = name.split(separator: " ")
        return words.count > 1 ? String(words[0]).lowercased() : name
    }

    /// Relais local dont dépend la destination : « via codexd », à sa couleur d'état.
    private func relayLine(_ relay: [String: Any]) -> some View {
        let color = Self.color(relay["level"] as? String ?? "")
        return HStack(spacing: 4) {
            Circle().fill(color).frame(width: 6, height: 6)
            Text("via " + Self.shortName(relay)).font(.caption2.weight(.semibold)).foregroundStyle(color)
                .lineLimit(1).minimumScaleFactor(0.85)
        }
        .help("Relais local\n" + Self.tooltip(relay))
        .accessibilityLabel("Relais " + (relay["name"] as? String ?? "") + " : " + (relay["label"] as? String ?? ""))
    }

    private var hubView: some View {
        VStack(spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "arrow.triangle.2.circlepath").font(.title3.weight(.semibold)).foregroundStyle(Color.accentColor)
                Text("Reprise").font(.title3.weight(.bold))
            }
            if !services.isEmpty {
                VStack(alignment: .leading, spacing: 5) {
                    ForEach(Array(services.enumerated()), id: \.offset) { _, service in
                        let config = service["config"] as? String
                        Button { if let config, !config.isEmpty { open(config) } } label: {
                            HStack(spacing: 6) {
                                dot(service["level"] as? String ?? "")
                                Text(Self.shortName(service)).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                            }
                        }
                        .buttonStyle(.plain)
                        .help(Self.tooltip(service))
                    }
                }
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity)
        .background(Color.accentColor.opacity(0.10), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).strokeBorder(Color.accentColor.opacity(0.45), lineWidth: 1.5))
    }

    private var legend: some View {
        HStack(spacing: 16) {
            ForEach([("ready", "Joignable"), ("configured", "Configuré, non testé"), ("todo", "À faire"), ("blocked", "Arrêté ou bloqué")], id: \.0) { level, label in
                HStack(spacing: 5) { dot(level); Text(label) }
            }
            HStack(spacing: 4) { Image(systemName: "arrow.left.arrow.right"); Text("deux sens") }
            HStack(spacing: 4) { Image(systemName: "arrow.right"); Text("délégation seule") }
            Spacer()
            Text("Clic : configuration")
        }
        .font(.caption).foregroundStyle(.secondary)
    }
}
