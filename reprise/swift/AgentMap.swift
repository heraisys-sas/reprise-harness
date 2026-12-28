import SwiftUI

/// #538 / #471 / #821 : carte des connexions de Reprise, en graphe.
/// Gauche : Reprise et ses services. Centre : relais locaux (sockets).
/// Droite : destinations de délégation ; un badge ⇄ / → indique si l’application
/// appelle aussi Reprise (pont MCP). Les clients MCP sans route détectée sont
/// affichés dans une ligne compacte sous le graphe.
/// En fenêtre étroite, les mêmes relais sont dessinés entre Reprise et chaque harnais.
/// Un harnais n'a qu'une boîte, même s'il a plusieurs routes : icône, nom et état.
/// Le détail complet de chaque observation passe en infobulle, pas en texte courant.
struct AgentMap: View {
    let nodes: [[String: Any]]
    let services: [[String: Any]]
    let open: (String) -> Void

    @State private var availableWidth: CGFloat = 800

    private let rowHeight: CGFloat = 60
    private let relayWidth: CGFloat = 28

    /// Correspondance explicite entre une route et la famille client MCP associée (#821).
    static let routeClientMap: [String: String] = [
        "antigravity-app": "antigravity",
        "antigravity-cli": "antigravity",
        "claude-code-worker": "claude-code",
    ]

    /// Alignement strict sur les 4 tons de Dashboard.StatusTone (sans .teal, #821).
    /// « configured » reste neutre (sans alerte orange) ; « todo » porte seul .attention (#840).
    static func tone(_ level: String) -> StatusTone {
        switch level {
        case "ready": return .ok
        case "todo": return .attention
        case "problem", "blocked": return .problem
        default: return .neutral
        }
    }

    static func color(_ level: String) -> Color {
        tone(level).color
    }

    static func symbol(_ id: String) -> String {
        let key = id.split(separator: ":").dropFirst().first.map(String.init) ?? id
        switch key {
        case "codex", "codexd": return "terminal"
        case "claude-desktop", "claude-desktopd": return "bubble.left.and.bubble.right"
        case "claude-code": return "chevron.left.forwardslash.chevron.right"
        case "claude-code-worker": return "hammer.circle"
        case "chatgpt", "chatgpt-holder": return "globe"
        case "metaai", "metaai-trigger": return "circle.hexagongrid"
        case "dsh": return "hammer"
        case "autoclaw": return "bolt"
        case "antigravity", "antigravity-app", "antigravity-cli": return "sparkles.rectangle.stack"
        case "foundation-models": return "apple.logo"
        case "ironclaw", "remote-ssh": return "network"
        case "autoclaw-app": return "tray"
        case "reprise-checkpoint": return "archivebox"
        case "fm-serve": return "apple.terminal"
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

    static func nodeID(_ node: [String: Any], fallback: Int) -> String {
        (node["id"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "idx:\(fallback)"
    }

    /// Une seule boîte par harnais : les routes de même nom court et de même relais sont
    /// réunies (Claude Code CLI et worker, par exemple). L'état affiché est le moins
    /// favorable ; l'infobulle garde l'état et le détail de chaque route.
    static func merged(_ nodes: [[String: Any]]) -> [[String: Any]] {
        var order: [String] = []
        var groups: [String: [[String: Any]]] = [:]
        for node in nodes {
            let key = shortName(node) + "|" + ((node["depends_on"] as? [String])?.first ?? "")
            if groups[key] == nil { order.append(key) }
            groups[key, default: []].append(node)
        }
        let severity = ["ready": 1, "configured": 2, "todo": 3, "problem": 4, "blocked": 5]
        return order.compactMap { key in
            guard let group = groups[key], var result = group.first else { return nil }
            guard group.count > 1 else { return result }
            let rank = { (node: [String: Any]) -> Int in severity[node["level"] as? String ?? ""] ?? 0 }
            result["level"] = group.max { rank($0) < rank($1) }?["level"]
            result["name"] = shortName(result)
            result["label"] = group.map { "\(variant($0)) : \($0["label"] as? String ?? "")" }.joined(separator: " ; ")
            result["detail"] = group.map { "\(variant($0)) : \($0["detail"] as? String ?? "")" }.joined(separator: "\n")
            result["config"] = group.compactMap { $0["config"] as? String }.first { !$0.isEmpty }
            return result
        }
    }

    /// Ce qui distingue deux routes d'un même harnais : la partie du nom après « · ».
    static func variant(_ node: [String: Any]) -> String {
        let parts = (node["name"] as? String ?? "?").components(separatedBy: " · ")
        return parts.count > 1 ? parts.dropFirst().joined(separator: " · ") : parts[0]
    }

    /// Famille client MCP correspondant à une route (ex. antigravity-app/cli -> antigravity).
    static func clientKey(_ routeID: String) -> String {
        let key = routeID.split(separator: ":").dropFirst().first.map(String.init) ?? routeID
        return routeClientMap[key] ?? key
    }

    static func clientFamily(_ clientID: String) -> String {
        clientID.split(separator: ":").dropFirst().first.map(String.init) ?? clientID
    }

    static func duplex(_ clients: [[String: Any]]) -> Bool {
        clients.contains {
            let level = $0["level"] as? String ?? ""
            return level == "ready" || level == "configured"
        }
    }

    static func relayCaption(_ relay: [String: Any]) -> String {
        if (relay["id"] as? String) == "claude-desktopd" { return "Quick Apply" }
        let name = shortName(relay)
        let words = name.split(separator: " ")
        return words.count > 1 ? String(words[0]).lowercased() : name
    }

    static func rowY(_ i: Int, count: Int, height: CGFloat, rowHeight: CGFloat) -> CGFloat {
        let block = CGFloat(count) * rowHeight
        return (height - block) / 2 + rowHeight * (CGFloat(i) + 0.5)
    }

    var body: some View {
        let present = nodes.filter { $0["level"] as? String != "absent" }
        let routes = Self.merged(present.filter { $0["group"] as? String == "routes" })
        let presentClients = present.filter { $0["group"] as? String == "clients" }
        var byID: [String: [String: Any]] = [:]
        var clientsByKey: [String: [[String: Any]]] = [:]
        for node in nodes {
            guard let id = node["id"] as? String else { continue }
            if byID[id] == nil { byID[id] = node }
            if node["group"] as? String == "clients" {
                let family = Self.clientFamily(id)
                clientsByKey[family, default: []].append(node)
            }
        }
        let matchedFamilies = Set(routes.map { Self.clientKey($0["id"] as? String ?? "") })
        let orphanClients = Self.merged(presentClients.filter { !matchedFamilies.contains(Self.clientFamily($0["id"] as? String ?? "")) })
        let height = CGFloat(max(routes.count, 3)) * rowHeight + 16
        return VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 0) {
                // Sonde découplée : mesurer la largeur proposée sans dépendre de wideGraph (#821).
                Color.clear
                    .frame(height: 0)
                    .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { newWidth in
                        if newWidth > 0 && abs(newWidth - availableWidth) > 0.5 {
                            availableWidth = newWidth
                        }
                    }
                Group {
                    if availableWidth < 600 {
                        compactLayout(routes: routes, byID: byID, clientsByKey: clientsByKey)
                    } else {
                        wideGraph(width: availableWidth, height: height, routes: routes, byID: byID, clientsByKey: clientsByKey)
                    }
                }
                .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)
                .clipped()
            }
            if !orphanClients.isEmpty {
                orphanClientsRow(orphanClients)
            }
            legend
        }
    }

    private func wideGraph(width: CGFloat, height: CGFloat, routes: [[String: Any]],
                           byID: [String: [String: Any]], clientsByKey: [String: [[String: Any]]]) -> some View {
        let hubWidth = min(190, max(140, width * 0.22))
        let nodeWidth = min(300, max(190, width - hubWidth - 200))
        let hub = CGPoint(x: hubWidth / 2, y: height / 2)
        let rightX = width - nodeWidth / 2
        let relayX = (hubWidth + (width - nodeWidth)) / 2
        let rightY = { (i: Int) -> CGFloat in Self.rowY(i, count: routes.count, height: height, rowHeight: rowHeight) }
        let hubOut = CGPoint(x: hub.x + hubWidth / 2, y: hub.y)
        let keyedRoutes = Array(routes.enumerated()).map { (index: $0.offset, id: Self.nodeID($0.element, fallback: $0.offset), node: $0.element) }
        return ZStack {
            ForEach(keyedRoutes, id: \.id) { entry in
                let level = entry.node["level"] as? String ?? ""
                let y = rightY(entry.index)
                let target = CGPoint(x: rightX - nodeWidth / 2, y: y)
                if let relay = (entry.node["depends_on"] as? [String])?.first.flatMap({ byID[$0] }) {
                    edge(from: hubOut, to: CGPoint(x: relayX - relayWidth / 2, y: y), level: relay["level"] as? String ?? "")
                    edge(from: CGPoint(x: relayX + relayWidth / 2, y: y), to: target, level: level)
                } else {
                    // Atteindre sa ligne avant la colonne des relais, puis la traverser droit :
                    // le trait ne passe ni sur un relais ni sur sa légende (#833).
                    let turn = CGPoint(x: relayX - relayWidth / 2, y: y)
                    edge(from: hubOut, to: turn, level: level)
                    edge(from: turn, to: target, level: level)
                }
            }
            hubView.frame(width: hubWidth).position(hub)
            ForEach(keyedRoutes, id: \.id) { entry in
                let y = rightY(entry.index)
                let relay = (entry.node["depends_on"] as? [String])?.first.flatMap { byID[$0] }
                if let relay {
                    relayView(relay).position(x: relayX, y: y)
                }
                let clients = clientsByKey[Self.clientKey(entry.node["id"] as? String ?? "")] ?? []
                nodeView(entry.node, clients: clients, relayName: relay.map(Self.shortName))
                    .frame(width: nodeWidth).position(x: rightX, y: y)
            }
        }
        .frame(minWidth: 0, maxWidth: .infinity)
        .frame(height: height)
    }

    private func compactLayout(routes: [[String: Any]], byID: [String: [String: Any]],
                               clientsByKey: [String: [[String: Any]]]) -> some View {
        let keyedRoutes = Array(routes.enumerated()).map { (index: $0.offset, id: Self.nodeID($0.element, fallback: $0.offset), node: $0.element) }
        return VStack(alignment: .leading, spacing: 0) {
            hubView
            ForEach(keyedRoutes, id: \.id) { entry in
                compactRow(entry.node, isLast: entry.index == routes.count - 1, byID: byID, clientsByKey: clientsByKey)
            }
        }
    }

    /// Fenêtre étroite : un tronc descend de Reprise, chaque branche traverse son relais
    /// (s'il y en a un) avant d'atteindre le harnais.
    private func compactRow(_ node: [String: Any], isLast: Bool, byID: [String: [String: Any]],
                            clientsByKey: [String: [[String: Any]]]) -> some View {
        let trunkX: CGFloat = 16, relayX: CGFloat = 70, boxX: CGFloat = 118
        let y = rowHeight / 2
        let level = node["level"] as? String ?? ""
        let relay = (node["depends_on"] as? [String])?.first.flatMap { byID[$0] }
        let clients = clientsByKey[Self.clientKey(node["id"] as? String ?? "")] ?? []
        let start = CGPoint(x: trunkX, y: y), end = CGPoint(x: boxX, y: y)
        return ZStack(alignment: .topLeading) {
            Path { path in
                path.move(to: CGPoint(x: trunkX, y: 0))
                path.addLine(to: CGPoint(x: trunkX, y: isLast ? y : rowHeight))
            }
            .stroke(Color.secondary.opacity(0.4), lineWidth: 2)
            .accessibilityHidden(true)
            if let relay {
                edge(from: start, to: CGPoint(x: relayX - relayWidth / 2, y: y), level: relay["level"] as? String ?? "")
                edge(from: CGPoint(x: relayX + relayWidth / 2, y: y), to: end, level: level)
                relayView(relay).position(x: relayX, y: y)
            } else {
                edge(from: start, to: end, level: level)
            }
            nodeView(node, clients: clients, relayName: relay.map(Self.shortName))
                .padding(.leading, boxX)
                .frame(height: rowHeight)
        }
        .frame(height: rowHeight)
    }

    private func orphanClientsRow(_ orphanClients: [[String: Any]]) -> some View {
        let keyed = Array(orphanClients.enumerated()).map { (id: Self.nodeID($0.element, fallback: $0.offset), node: $0.element) }
        return VStack(alignment: .leading, spacing: 6) {
            Text("Clients MCP sans route détectée").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 220), spacing: 8)], alignment: .leading, spacing: 8) {
                ForEach(keyed, id: \.id) { entry in
                    nodeView(entry.node, clients: [], relayName: nil, isOrphanClient: true)
                }
            }
        }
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

    private func statusIcon(_ level: String) -> some View {
        let tone = Self.tone(level)
        let symbol = level == "configured" ? "checkmark.circle" : tone.symbol
        return Image(systemName: symbol)
            .font(.caption2.weight(.semibold))
            .foregroundStyle(tone.color)
            .accessibilityHidden(true)
    }

    private func nodeView(_ node: [String: Any], clients: [[String: Any]], relayName: String?,
                          isOrphanClient: Bool = false) -> some View {
        let level = node["level"] as? String ?? ""
        let color = Self.color(level)
        let label = node["label"] as? String ?? level
        let config = node["config"] as? String
        let clickable = !(config?.isEmpty ?? true)
        let clientSummary = clients.map {
            let name = $0["name"] as? String ?? "?"
            let st = $0["label"] as? String ?? ""
            return st.isEmpty ? name : "\(name) : \(st)"
        }.joined(separator: " ; ")
        let roleWord = isOrphanClient ? "Client MCP" : "Route"
        let relayText = relayName.map { ", via relais \($0)" } ?? ""
        let directionText = isOrphanClient ? ", sans route" : (Self.duplex(clients) ? ", dans les deux sens" : ", délégation seule")
        let actionText = clickable ? ", clic pour ouvrir la configuration" : ""
        let content = HStack(spacing: 8) {
            Image(systemName: Self.symbol(node["id"] as? String ?? ""))
                .font(.callout.weight(.medium)).foregroundStyle(color)
                .frame(width: 26, height: 26).background(color.opacity(0.14), in: Circle())
            Text(Self.shortName(node)).font(.subheadline.weight(.semibold)).lineLimit(1)
                .minimumScaleFactor(0.8).truncationMode(.tail).foregroundStyle(.primary)
            statusIcon(level)
            Spacer(minLength: 0)
            if !isOrphanClient {
                directionMark(clients)
            }
        }
        .padding(.horizontal, 8).padding(.vertical, 7)
        .background(.background.opacity(0.55), in: RoundedRectangle(cornerRadius: Layout.insetRadius, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: Layout.insetRadius, style: .continuous).strokeBorder(color.opacity(0.45), lineWidth: 1))
        return Button { if let config, !config.isEmpty { open(config) } } label: { content }
            .buttonStyle(.plain)
            .disabled(!clickable)
            .help(Self.tooltip(node) + (clientSummary.isEmpty ? "" : "\n\nAppelle aussi Reprise (pont MCP) :\n" + clientSummary))
            .accessibilityLabel("\(roleWord) \(node["name"] as? String ?? "") : \(label)\(relayText)\(directionText)\(actionText)")
    }

    /// ⇄ : l'application appelle aussi Reprise ; → : Reprise lui délègue seulement.
    private func directionMark(_ clients: [[String: Any]]) -> some View {
        let both = Self.duplex(clients)
        let color: Color = both ? Self.color(clients.first { ["ready", "configured"].contains($0["level"] as? String ?? "") }?["level"] as? String ?? "") : (clients.isEmpty ? .secondary : StatusTone.attention.color)
        return Image(systemName: both ? "arrow.left.arrow.right" : "arrow.right")
            .font(.caption.weight(.bold)).foregroundStyle(color)
            .frame(width: 22, height: 22).background(color.opacity(0.12), in: Circle())
            .accessibilityHidden(true)
    }

    /// Composant intermédiaire (socket local) : le cercle reste exactement centré sur
    /// l'ancre de la courbe, la légende est superposée en dessous sans décaler le centre (#821).
    private func relayView(_ relay: [String: Any]) -> some View {
        let level = relay["level"] as? String ?? ""
        let color = Self.color(level)
        let label = relay["label"] as? String ?? level
        let config = relay["config"] as? String
        let clickable = !(config?.isEmpty ?? true)
        return Button { if let config, !config.isEmpty { open(config) } } label: {
            Image(systemName: Self.symbol(relay["id"] as? String ?? ""))
                .font(.system(size: 11, weight: .semibold)).foregroundStyle(color)
                .frame(width: relayWidth, height: relayWidth)
                .background(Circle().fill(Color(nsColor: .windowBackgroundColor)))
                .background(Circle().fill(color.opacity(0.18)))
                .overlay(Circle().strokeBorder(color.opacity(0.8), lineWidth: 1.5))
                .overlay(alignment: .top) {
                    HStack(spacing: 2) {
                        statusIcon(level)
                        Text(Self.relayCaption(relay)).font(.system(size: 9, weight: .medium)).foregroundStyle(.secondary)
                    }
                    .lineLimit(1).fixedSize()
                    .offset(y: relayWidth + 3)
                }
        }
        .buttonStyle(.plain)
        .disabled(!clickable)
        .help("Relais local\n" + Self.tooltip(relay))
        .accessibilityLabel("Relais \(relay["name"] as? String ?? "") : \(label)\(clickable ? ", clic pour ouvrir la configuration" : "")")
    }

    private var hubView: some View {
        let keyedServices = Array(services.enumerated()).map { (id: Self.nodeID($0.element, fallback: $0.offset), node: $0.element) }
        return VStack(spacing: 10) {
            RepriseWordmark(size: 20).foregroundStyle(Color.primary) // #462 : couleur absolue sur le matériau
            if !keyedServices.isEmpty {
                VStack(alignment: .leading, spacing: 5) {
                    ForEach(keyedServices, id: \.id) { entry in
                        let config = entry.node["config"] as? String
                        let clickable = !(config?.isEmpty ?? true)
                        let level = entry.node["level"] as? String ?? ""
                        let label = entry.node["label"] as? String ?? level
                        Button { if let config, !config.isEmpty { open(config) } } label: {
                            HStack(spacing: 5) {
                                statusIcon(level)
                                Text(Self.shortName(entry.node)).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                            }
                        }
                        .buttonStyle(.plain)
                        .disabled(!clickable)
                        .help(Self.tooltip(entry.node))
                        .accessibilityLabel("Service \(entry.node["name"] as? String ?? "") : \(label)\(clickable ? ", clic pour ouvrir la configuration" : "")")
                    }
                }
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity)
        .background(Color.accentColor.opacity(0.10), in: RoundedRectangle(cornerRadius: Layout.cardRadius, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: Layout.cardRadius, style: .continuous).strokeBorder(Color.accentColor.opacity(0.45), lineWidth: 1.5))
    }

    private var legend: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 14) {
                ForEach([("ready", "Joignable"), ("configured", "Configuré"), ("todo", "À faire"), ("blocked", "Arrêté ou bloqué"), ("absent", "Absent")], id: \.0) { level, label in
                    HStack(spacing: 4) { statusIcon(level); Text(label) }
                }
                Spacer(minLength: 8)
                Text("Clic : configuration")
            }
            HStack(spacing: 14) {
                HStack(spacing: 5) {
                    Path { p in p.move(to: CGPoint(x: 0, y: 4)); p.addLine(to: CGPoint(x: 18, y: 4)) }
                        .stroke(Color.secondary, style: StrokeStyle(lineWidth: 2, lineCap: .round))
                        .frame(width: 18, height: 8)
                    Text("joignable ou bloqué")
                }
                HStack(spacing: 5) {
                    Path { p in p.move(to: CGPoint(x: 0, y: 4)); p.addLine(to: CGPoint(x: 18, y: 4)) }
                        .stroke(Color.secondary, style: StrokeStyle(lineWidth: 2, lineCap: .round, dash: [4, 4]))
                        .frame(width: 18, height: 8)
                    Text("configuré ou à faire")
                }
                HStack(spacing: 4) { Image(systemName: "arrow.left.arrow.right"); Text("deux sens") }
                HStack(spacing: 4) { Image(systemName: "arrow.right"); Text("délégation seule") }
                Spacer(minLength: 8)
            }
        }
        .font(.caption).foregroundStyle(.secondary)
    }
}
