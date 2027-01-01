import SwiftUI

/// #874 : aides statiques (testables sans UI) et visualisation des relations entre harness
/// (graphe biparti `Path` + `Button` inspiré d'`AgentMap`, plus bascule `Matrice`).
/// Une seule couche sémantique affichée à la fois ; `request_changes` reste `.attention` (orange).
enum HistoryDisplay {
    static let unknownKey = "__unknown__"
    static let maxVisibleEdges = 12
    static let compactBreakpoint: CGFloat = 600

    static func harnessLabel(_ id: String?) -> String {
        guard let id, !id.isEmpty else { return "Auteur inconnu" }
        switch id {
        case "antigravity": return "Antigravity"
        case "claude-code": return "Claude Code"
        case "claude-desktop": return "Claude Desktop"
        case "codex": return "Codex"
        case "metaai": return "Meta AI"
        case "chatgpt": return "ChatGPT"
        case "dsh": return "dsh"
        case "autoclaw": return "AutoClaw"
        case "foundation-models": return "Foundation Models"
        case "remote-ssh": return "Remote SSH"
        default: return id
        }
    }

    static func kindLabel(_ kind: String) -> String {
        switch kind {
        case "review": return "Revue"
        case "request": return "Demande"
        case "delegation": return "Délégation"
        case "substitution": return "Substitution"
        case "chains": return "Chaîne"
        default: return kind
        }
    }

    static func layerLabel(_ layer: String) -> String {
        switch layer {
        case "reviews": return "Revues (auteur → relecteur)"
        case "requests": return "Demandes (demandeur → Meta AI)"
        case "chains": return "Chaînes (parent → enfant)"
        case "substitutions": return "Substitutions (demandée → servie)"
        default: return layer
        }
    }

    /// Alignement strict sur `Dashboard.StatusTone` (décision opérateur 01/01/2027 :
    /// `request_changes` en orange `.attention`, doublé d'un symbole et d'un texte).
    static func stateInfo(_ state: String, kind: String = "") -> (label: String, tone: StatusTone, symbol: String) {
        switch state.lowercased() {
        case "approve": return ("Approuvée", .ok, "checkmark.circle.fill")
        case "request_changes": return ("Modifs demandées", .attention, "arrow.uturn.backward.circle.fill")
        case "recorded":
            return kind == "request"
                ? ("Enregistrée", .ok, "checkmark.circle")
                : ("Terminée", .ok, "checkmark.circle.fill")
        case "dispatched", "ok", "finished": return ("Terminée", .ok, "checkmark.circle")
        case "sent": return ("Envoyée", .attention, "paperplane.circle")
        case "indeterminate": return ("Incertaine", .attention, "questionmark.circle")
        case "running", "active": return ("En cours", .neutral, "clock")
        case "awaiting_human", "awaiting_approval": return ("En attente", .attention, "hand.raised.circle")
        case "substituted": return ("Substituée", .neutral, "arrow.triangle.swap")
        case "failed", "error", "refused", "rejected": return ("Échec", .problem, "xmark.octagon.fill")
        case "interrupted": return ("Interrompue", .problem, "stop.circle.fill")
        case "owner_unavailable": return ("Propriétaire absent", .problem, "exclamationmark.triangle.fill")
        case "absent": return ("Parent absent", .neutral, "questionmark.dashed")
        default: return (state.isEmpty ? "Inconnu" : state, .neutral, "minus.circle")
        }
    }

    static func linkLabel(_ source: String) -> (label: String, tone: StatusTone) {
        switch source {
        case "exact": return ("Exact", .ok)
        case "inferred": return ("Probable", .neutral)
        default: return ("Non lié", .neutral)
        }
    }

    static func formatDate(_ ts: Double?) -> String {
        guard let ts else { return "Sans date" }
        return Date(timeIntervalSince1970: ts).formatted(date: .abbreviated, time: .shortened)
    }

    static func shortSHA(_ value: String?, length: Int = 10) -> String {
        guard let value, !value.isEmpty else { return "—" }
        return value.count > length ? String(value.prefix(length)) + "…" : value
    }

    static func edgeFilterKey(_ value: String?) -> String {
        guard let value, !value.isEmpty else { return unknownKey }
        return value
    }

    static func edgeKey(_ from: String?, _ to: String?) -> String {
        edgeFilterKey(from) + "->" + edgeFilterKey(to)
    }

    static func strokeWidth(count: Int, maxCount: Int) -> CGFloat {
        guard maxCount > 0, count > 0 else { return 1.5 }
        let ratio = sqrt(Double(count) / Double(maxCount))
        return CGFloat(1.5 + 4.5 * min(1.0, ratio))
    }

    static func sortedSides(edges: [[String: Any]]) -> (sources: [String], targets: [String]) {
        var srcWeight: [String: Int] = [:]
        var dstWeight: [String: Int] = [:]
        for edge in edges {
            let count = edge["count"] as? Int ?? 0
            let src = edgeFilterKey(edge["from"] as? String)
            let dst = edgeFilterKey(edge["to"] as? String)
            srcWeight[src, default: 0] += count
            dstWeight[dst, default: 0] += count
        }
        // « Auteur inconnu » toujours placé en bas de colonne, jamais masqué ni fusionné.
        let sortFn: ([String: Int]) -> (String, String) -> Bool = { weights in
            { a, b in
                if a == unknownKey && b != unknownKey { return false }
                if b == unknownKey && a != unknownKey { return true }
                let wa = weights[a] ?? 0
                let wb = weights[b] ?? 0
                if wa != wb { return wa > wb }
                return a < b
            }
        }
        return (srcWeight.keys.sorted(by: sortFn(srcWeight)),
                dstWeight.keys.sorted(by: sortFn(dstWeight)))
    }

    static func edgeSummary(_ edge: [String: Any], layer: String) -> String {
        let count = edge["count"] as? Int ?? 0
        let fromName = harnessLabel(edge["from"] as? String)
        let toName = harnessLabel(edge["to"] as? String)
        if layer == "reviews", let verdicts = edge["verdicts"] as? [String: Int] {
            let ok = verdicts["approve"] ?? 0
            let rc = verdicts["request_changes"] ?? 0
            return "\(fromName) vers \(toName), \(count) revues, \(ok) approbations, \(rc) demandes de modification"
        }
        return "\(fromName) vers \(toName), \(count) événement(s)"
    }
}

struct HistoryRelationsCard: View {
    let layer: String
    let edges: [[String: Any]]
    let selectedEdge: (from: String, to: String)?
    let selectedNode: (side: String, key: String)?
    let onSelectLayer: (String) -> Void
    let onSelectEdge: (String, String) -> Void
    let onSelectNode: (String, String) -> Void
    let onClearSelection: () -> Void

    @State private var mode: String = "graph"
    @State private var showExtra = false
    @State private var width: CGFloat = 800

    private var primaryEdges: [[String: Any]] {
        Array(edges.prefix(HistoryDisplay.maxVisibleEdges))
    }

    private var extraEdges: [[String: Any]] {
        edges.count > HistoryDisplay.maxVisibleEdges
            ? Array(edges.dropFirst(HistoryDisplay.maxVisibleEdges))
            : []
    }

    private var maxCount: Int {
        edges.compactMap { $0["count"] as? Int }.max() ?? 1
    }

    var body: some View {
        Surface {
            VStack(alignment: .leading, spacing: 12) {
                header
                if let activeLabel = activeFilterLabel {
                    HStack(spacing: 8) {
                        StatusBadge(label: activeLabel, tone: .neutral, showsSymbol: false)
                        Button("Effacer le filtre", action: onClearSelection)
                            .buttonStyle(.borderless)
                            .font(.caption)
                    }
                }
                if edges.isEmpty {
                    Text("Aucune relation enregistrée pour cette couche et ces filtres.")
                        .font(.callout).foregroundStyle(.secondary)
                        .padding(.vertical, 8)
                } else if mode == "matrix" {
                    matrixView
                } else if width < HistoryDisplay.compactBreakpoint {
                    compactList(edges)
                } else {
                    bipartiteGraph
                    if !extraEdges.isEmpty {
                        DisclosureGroup("Autres relations (\(extraEdges.count))", isExpanded: $showExtra) {
                            compactList(extraEdges).padding(.top, 6)
                        }
                        .font(.callout)
                    }
                }
            }
            .background(GeometryReader { geo in
                Color.clear
                    .onAppear { width = geo.size.width }
                    .onChange(of: geo.size.width) { _, newValue in width = newValue }
            })
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                Text("Relations entre harness").font(.headline)
                Spacer(minLength: 8)
                Picker("Vue", selection: $mode) {
                    Text("Graphe").tag("graph")
                    Text("Matrice").tag("matrix")
                }
                .pickerStyle(.segmented)
                .frame(width: 150)
                .accessibilityLabel("Représentation des relations")
            }
            Picker("Couche", selection: Binding(get: { layer }, set: onSelectLayer)) {
                Text("Revues").tag("reviews")
                Text("Demandes").tag("requests")
                Text("Chaînes").tag("chains")
                Text("Substitutions").tag("substitutions")
            }
            .pickerStyle(.segmented)
            .accessibilityLabel("Couche sémantique du graphe")
            Text(HistoryDisplay.layerLabel(layer) + " · une seule couche à la fois.")
                .font(.caption).foregroundStyle(.secondary)
        }
    }

    private var activeFilterLabel: String? {
        if let selectedEdge {
            let from = selectedEdge.from == HistoryDisplay.unknownKey ? "Auteur inconnu" : HistoryDisplay.harnessLabel(selectedEdge.from)
            let to = selectedEdge.to == HistoryDisplay.unknownKey ? "Inconnu" : HistoryDisplay.harnessLabel(selectedEdge.to)
            return "Filtre : \(from) → \(to)"
        }
        if let selectedNode {
            let side = selectedNode.side == "from" ? "Source" : "Cible"
            let name = selectedNode.key == HistoryDisplay.unknownKey ? "Auteur inconnu" : HistoryDisplay.harnessLabel(selectedNode.key)
            return "Filtre : \(side) = \(name)"
        }
        return nil
    }

    private func isEdgeDimmed(_ edge: [String: Any]) -> Bool {
        let src = HistoryDisplay.edgeFilterKey(edge["from"] as? String)
        let dst = HistoryDisplay.edgeFilterKey(edge["to"] as? String)
        if let selectedEdge { return !(selectedEdge.from == src && selectedEdge.to == dst) }
        if let selectedNode { return selectedNode.side == "from" ? src != selectedNode.key : dst != selectedNode.key }
        return false
    }

    private var bipartiteGraph: some View {
        let sides = HistoryDisplay.sortedSides(edges: primaryEdges)
        let rowH: CGFloat = 42
        let nodeW: CGFloat = 152
        let countRows = max(sides.sources.count, sides.targets.count)
        let height = max(120, CGFloat(countRows) * rowH + 16)
        let srcPos = Dictionary(uniqueKeysWithValues: sides.sources.enumerated().map { idx, k in
            (k, CGFloat(idx) * rowH + rowH / 2 + 8)
        })
        let dstPos = Dictionary(uniqueKeysWithValues: sides.targets.enumerated().map { idx, k in
            (k, CGFloat(idx) * rowH + rowH / 2 + 8)
        })
        return ScrollView(.vertical, showsIndicators: true) {
            GeometryReader { geo in
            let totalW = max(460, geo.size.width)
            let leftX = nodeW
            let rightX = totalW - nodeW
            ZStack(alignment: .topLeading) {
                // Traits décoratifs masqués à VoiceOver (les boutons portent le sens).
                Canvas { ctx, _ in
                    for (idx, edge) in primaryEdges.enumerated() {
                        let src = HistoryDisplay.edgeFilterKey(edge["from"] as? String)
                        let dst = HistoryDisplay.edgeFilterKey(edge["to"] as? String)
                        guard let y1 = srcPos[src], let y2 = dstPos[dst] else { continue }
                        let offset = CGFloat((idx % 3) - 1) * 3.0
                        var path = Path()
                        path.move(to: CGPoint(x: leftX, y: y1 + offset))
                        let mid = (leftX + rightX) / 2
                        path.addCurve(
                            to: CGPoint(x: rightX, y: y2 + offset),
                            control1: CGPoint(x: mid, y: y1 + offset),
                            control2: CGPoint(x: mid, y: y2 + offset)
                        )
                        let count = edge["count"] as? Int ?? 0
                        let lw = HistoryDisplay.strokeWidth(count: count, maxCount: maxCount)
                        let dimmed = isEdgeDimmed(edge)
                        let dashed = src == HistoryDisplay.unknownKey
                        let style = StrokeStyle(lineWidth: lw, lineCap: .round, dash: dashed ? [5, 4] : [])
                        ctx.stroke(path, with: .color(Color.secondary.opacity(dimmed ? 0.14 : 0.45)), style: style)
                    }
                }
                .accessibilityHidden(true)

                // Nœuds gauche (sources)
                ForEach(sides.sources, id: \.self) { key in
                    if let y = srcPos[key] {
                        nodeButton(side: "from", key: key, width: nodeW - 8)
                            .position(x: (nodeW - 8) / 2, y: y)
                    }
                }
                // Nœuds droite (cibles)
                ForEach(sides.targets, id: \.self) { key in
                    if let y = dstPos[key] {
                        nodeButton(side: "to", key: key, width: nodeW - 8)
                            .position(x: totalW - (nodeW - 8) / 2, y: y)
                    }
                }
                // Pastilles interactives au milieu des arêtes
                ForEach(primaryEdges.indices, id: \.self) { idx in
                    let edge = primaryEdges[idx]
                    let src = HistoryDisplay.edgeFilterKey(edge["from"] as? String)
                    let dst = HistoryDisplay.edgeFilterKey(edge["to"] as? String)
                    if let y1 = srcPos[src], let y2 = dstPos[dst] {
                        let frac = 0.34 + 0.32 * Double(idx % 3) / 2.0
                        let x = leftX + (rightX - leftX) * CGFloat(frac)
                        let y = y1 + (y2 - y1) * CGFloat(frac)
                        edgePill(edge, src: src, dst: dst)
                            .position(x: x, y: y)
                    }
                }
            }
        }
        .frame(height: height)
        }
        .frame(height: min(height, 260))
    }

    private func nodeButton(side: String, key: String, width: CGFloat) -> some View {
        let isUnknown = key == HistoryDisplay.unknownKey
        let label = isUnknown ? "Auteur inconnu" : HistoryDisplay.harnessLabel(key)
        let isSelected = selectedNode?.side == side && selectedNode?.key == key
        let dimmed = selectedNode != nil && !isSelected
        return Button {
            onSelectNode(side, key)
        } label: {
            HStack(spacing: 6) {
                Image(systemName: isUnknown ? "questionmark.circle" : AgentMap.symbol(key))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Text(label)
                    .font(.caption.weight(.medium))
                    .lineLimit(1)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .frame(width: width)
            .background(RoundedRectangle(cornerRadius: 7).fill(Color(nsColor: .controlBackgroundColor)))
            .overlay(
                RoundedRectangle(cornerRadius: 7)
                    .strokeBorder(
                        isSelected ? Color.accentColor : Color.secondary.opacity(0.35),
                        style: StrokeStyle(lineWidth: isSelected ? 1.5 : 1, dash: isUnknown ? [4, 3] : [])
                    )
            )
            .opacity(dimmed ? 0.45 : 1.0)
        }
        .buttonStyle(.plain)
        .help(isUnknown ? "Harness auteur absent du registre (PR ouverte hors Reprise)" : label)
        .accessibilityLabel("\(side == "from" ? "Source" : "Cible") \(label)")
    }

    private func edgePill(_ edge: [String: Any], src: String, dst: String) -> some View {
        let dimmed = isEdgeDimmed(edge)
        let count = edge["count"] as? Int ?? 0
        let isSelected = selectedEdge?.from == src && selectedEdge?.to == dst
        return Button {
            onSelectEdge(src, dst)
        } label: {
            HStack(spacing: 5) {
                if layer == "reviews", let verdicts = edge["verdicts"] as? [String: Int] {
                    let ok = verdicts["approve"] ?? 0
                    let rc = verdicts["request_changes"] ?? 0
                    if ok > 0 {
                        Label("\(ok)", systemImage: "checkmark.circle.fill")
                            .foregroundStyle(StatusTone.ok.color)
                    }
                    if rc > 0 {
                        Label("\(rc)", systemImage: "arrow.uturn.backward.circle.fill")
                            .foregroundStyle(StatusTone.attention.color)
                    }
                    if ok == 0 && rc == 0 {
                        Text("\(count)")
                    }
                } else {
                    Text("\(count)")
                }
            }
            .font(.caption2.monospacedDigit().weight(.semibold))
            .padding(.horizontal, 6)
            .padding(.vertical, 3)
            .background(Capsule().fill(Color(nsColor: .windowBackgroundColor)))
            .overlay(Capsule().strokeBorder(isSelected ? Color.accentColor : Color.secondary.opacity(0.4), lineWidth: isSelected ? 1.5 : 1))
            .opacity(dimmed ? 0.25 : 1.0)
        }
        .buttonStyle(.plain)
        .help(HistoryDisplay.edgeSummary(edge, layer: layer))
        .accessibilityLabel(HistoryDisplay.edgeSummary(edge, layer: layer))
    }

    private func compactList(_ rows: [[String: Any]]) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(rows.indices, id: \.self) { idx in
                let edge = rows[idx]
                let src = HistoryDisplay.edgeFilterKey(edge["from"] as? String)
                let dst = HistoryDisplay.edgeFilterKey(edge["to"] as? String)
                let isSelected = selectedEdge?.from == src && selectedEdge?.to == dst
                Button {
                    onSelectEdge(src, dst)
                } label: {
                    HStack(spacing: 8) {
                        Text("\(HistoryDisplay.harnessLabel(edge["from"] as? String)) → \(HistoryDisplay.harnessLabel(edge["to"] as? String))")
                            .font(.callout)
                            .lineLimit(1)
                        Spacer()
                        edgeCountBadges(edge)
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 5)
                    .background(RoundedRectangle(cornerRadius: 6).fill(isSelected ? Color.accentColor.opacity(0.12) : Color(nsColor: .controlBackgroundColor)))
                }
                .buttonStyle(.plain)
                .accessibilityLabel(HistoryDisplay.edgeSummary(edge, layer: layer))
            }
        }
    }

    @ViewBuilder private func edgeCountBadges(_ edge: [String: Any]) -> some View {
        if layer == "reviews", let verdicts = edge["verdicts"] as? [String: Int] {
            let ok = verdicts["approve"] ?? 0
            let rc = verdicts["request_changes"] ?? 0
            HStack(spacing: 6) {
                if ok > 0 { Label("\(ok)", systemImage: "checkmark.circle.fill").foregroundStyle(StatusTone.ok.color) }
                if rc > 0 { Label("\(rc)", systemImage: "arrow.uturn.backward.circle.fill").foregroundStyle(StatusTone.attention.color) }
                if ok == 0 && rc == 0 { Text("\(edge["count"] as? Int ?? 0)").foregroundStyle(.secondary) }
            }
            .font(.caption.monospacedDigit())
        } else {
            Text("\(edge["count"] as? Int ?? 0)")
                .font(.caption.monospacedDigit())
                .foregroundStyle(.secondary)
        }
    }

    private var matrixView: some View {
        let sides = HistoryDisplay.sortedSides(edges: edges)
        let lookup = Dictionary(uniqueKeysWithValues: edges.map { edge in
            (HistoryDisplay.edgeKey(edge["from"] as? String, edge["to"] as? String), edge)
        })
        return ScrollView([.horizontal], showsIndicators: true) {
            Grid(alignment: .leading, horizontalSpacing: 4, verticalSpacing: 4) {
                GridRow {
                    Text("Source \\ Cible").font(.caption2).foregroundStyle(.secondary).frame(width: 120, alignment: .leading)
                    ForEach(sides.targets, id: \.self) { dst in
                        Text(HistoryDisplay.harnessLabel(dst == HistoryDisplay.unknownKey ? nil : dst))
                            .font(.caption2.weight(.semibold))
                            .frame(minWidth: 74)
                            .lineLimit(1)
                    }
                }
                ForEach(sides.sources, id: \.self) { src in
                    GridRow {
                        Text(HistoryDisplay.harnessLabel(src == HistoryDisplay.unknownKey ? nil : src))
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(src == HistoryDisplay.unknownKey ? .secondary : .primary)
                            .frame(width: 120, alignment: .leading)
                            .lineLimit(1)
                        ForEach(sides.targets, id: \.self) { dst in
                            let key = src + "->" + dst
                            if let edge = lookup[key] {
                                let selected = selectedEdge?.from == src && selectedEdge?.to == dst
                                Button {
                                    onSelectEdge(src, dst)
                                } label: {
                                    matrixCell(edge)
                                        .frame(minWidth: 74, minHeight: 28)
                                        .background(RoundedRectangle(cornerRadius: 5).fill(selected ? Color.accentColor.opacity(0.16) : Color(nsColor: .controlBackgroundColor)))
                                        .overlay(RoundedRectangle(cornerRadius: 5).strokeBorder(selected ? Color.accentColor : Color.secondary.opacity(0.25), style: StrokeStyle(lineWidth: 1, dash: src == HistoryDisplay.unknownKey ? [3, 2] : [])))
                                }
                                .buttonStyle(.plain)
                                .accessibilityLabel(HistoryDisplay.edgeSummary(edge, layer: layer))
                            } else {
                                Text("·").foregroundStyle(.tertiary).frame(minWidth: 74, minHeight: 28)
                            }
                        }
                    }
                }
            }
            .padding(.vertical, 4)
        }
    }

    @ViewBuilder private func matrixCell(_ edge: [String: Any]) -> some View {
        if layer == "reviews", let verdicts = edge["verdicts"] as? [String: Int] {
            let ok = verdicts["approve"] ?? 0
            let rc = verdicts["request_changes"] ?? 0
            HStack(spacing: 4) {
                if ok > 0 { Text("✓\(ok)").foregroundStyle(StatusTone.ok.color) }
                if rc > 0 { Text("↺\(rc)").foregroundStyle(StatusTone.attention.color) }
                if ok == 0 && rc == 0 { Text("\(edge["count"] as? Int ?? 0)") }
            }
            .font(.caption2.monospacedDigit().weight(.semibold))
        } else {
            Text("\(edge["count"] as? Int ?? 0)")
                .font(.caption2.monospacedDigit().weight(.semibold))
        }
    }
}
