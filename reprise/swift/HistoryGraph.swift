import SwiftUI

/// #874 / #877 : modèles `Sendable`, aides statiques et visualisation des relations entre harness.
/// Implémente tous les correctifs P0/P1/P2 de l'audit `pro` du 01/01/2027 :
/// - Évaluation exacte de la courbe Bézier cubique `B(t)` + solveur anti-collision des pastilles.
/// - Carte repliable, `compactList` bornée (`maxHeight: 200`), clamp graphe `300 pt`.
/// - Libellés contextuels (*Auteur inconnu* vs *Appelant non tracé* vs *Cible inconnue*).
/// - Badge `auto-revue` (`.attention`), compteurs sur les nœuds, SF Symbols et totaux dans `Matrice`.
/// - `onGeometryChange` avec hystérésis `0.5 pt` et identités `ForEach` stables.
struct HistoryEdge: Identifiable, Hashable, Sendable {
    var id: String { HistoryDisplay.edgeKey(from, to) }
    let kind: String
    let from: String?
    let to: String?
    let count: Int
    let verdicts: [String: Int]
    let statuses: [String: Int]
    let states: [String: Int]

    var fromKey: String { HistoryDisplay.edgeFilterKey(from) }
    var toKey: String { HistoryDisplay.edgeFilterKey(to) }
    var isSelfReview: Bool { kind == "reviews" && from != nil && from == to }

    static func parse(_ dict: [String: Any]) -> HistoryEdge? {
        guard let kind = dict["kind"] as? String else { return nil }
        return HistoryEdge(
            kind: kind,
            from: dict["from"] as? String,
            to: dict["to"] as? String,
            count: dict["count"] as? Int ?? 0,
            verdicts: dict["verdicts"] as? [String: Int] ?? [:],
            statuses: dict["statuses"] as? [String: Int] ?? [:],
            states: dict["states"] as? [String: Int] ?? [:]
        )
    }
}

struct HistorySubject: Identifiable, Hashable, Sendable {
    var id: String { (repo ?? HistoryDisplay.noRepoKey) + "#" + String(number) }
    let repo: String?
    let number: Int
    let issue: Int?
    let lastActivity: Double?
    let linkSource: String
    let reviews: Int
    let requests: Int
    let exactDelegations: Int
    let inferredDelegations: Int
    let substitutions: Int

    var shortRepo: String {
        repo?.split(separator: "/").last.map(String.init) ?? "dépôt non précisé"
    }

    var displayLabel: String {
        guard let repo, !repo.isEmpty else {
            return "issue #\(number) · dépôt non précisé"
        }
        let base = "\(shortRepo)#\(number)"
        if let issue, issue != number { return "\(base) · issue #\(issue)" }
        return base
    }

    static func parse(_ dict: [String: Any]) -> HistorySubject? {
        guard let number = dict["number"] as? Int else { return nil }
        let counts = dict["counts"] as? [String: Int] ?? [:]
        return HistorySubject(
            repo: dict["repo"] as? String,
            number: number,
            issue: dict["issue"] as? Int,
            lastActivity: dict["last_activity"] as? Double,
            linkSource: dict["link_source"] as? String ?? "inferred",
            reviews: counts["reviews"] ?? 0,
            requests: counts["requests"] ?? 0,
            exactDelegations: counts["exact_delegations"] ?? 0,
            inferredDelegations: counts["inferred_delegations"] ?? 0,
            substitutions: counts["substitutions"] ?? 0
        )
    }
}

struct HistoryChainNode: Identifiable, Hashable, Sendable {
    var id: String { nodeID ?? "absent:\(requestKey)" }
    let nodeID: String?
    let requestKey: String
    let parent: String?
    let depth: Int
    let to: String?
    let rawTo: String?
    let state: String
    let ts: Double?
    let selected: Bool
    let absent: Bool

    static func parse(_ dict: [String: Any]) -> HistoryChainNode? {
        guard let rk = dict["request_key"] as? String else { return nil }
        return HistoryChainNode(
            nodeID: dict["id"] as? String,
            requestKey: rk,
            parent: dict["parent"] as? String,
            depth: dict["depth"] as? Int ?? 0,
            to: dict["to"] as? String,
            rawTo: dict["raw_to"] as? String,
            state: dict["state"] as? String ?? "unknown",
            ts: dict["ts"] as? Double,
            selected: dict["selected"] as? Bool == true,
            absent: dict["absent"] as? Bool == true
        )
    }
}

struct HistorySourceStatus: Identifiable, Hashable, Sendable {
    let id: String
    let status: String
}

enum HistoryDisplay {
    static let unknownKey = "__unknown__"
    static let noRepoKey = "__none__"
    static let maxVisibleEdges = 12
    static let compactBreakpoint: CGFloat = 600

    static func harnessLabel(_ id: String?, role: String = "from", kind: String = "review") -> String {
        guard let id, !id.isEmpty, id != unknownKey else {
            if role == "to" { return kind == "delegation" ? "Backend inconnu" : "Cible inconnue" }
            if kind == "delegation" || kind == "delegations" { return "Appelant non tracé" }
            if kind == "chains" { return "Parent absent" }
            if kind == "requests" || kind == "request" { return "Demandeur inconnu" }
            return "Auteur inconnu"
        }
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
        case "all": return "Tout"
        case "review", "reviews": return "Revue"
        case "request", "requests": return "Demande"
        case "delegation", "delegations": return "Délégation"
        case "substitution", "substitutions": return "Substitution"
        case "chains": return "Chaîne"
        default: return kind
        }
    }

    static func kindPlural(_ kind: String) -> String {
        switch kind {
        case "all": return "Tout"
        case "reviews": return "Revues"
        case "delegations": return "Délégations"
        case "requests": return "Demandes"
        case "chains": return "Chaînes"
        case "substitutions": return "Substitutions"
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

    static func linkBasisFrench(_ basis: String) -> String {
        switch basis {
        case "gh_reviews": return "Revue GitHub enregistrée"
        case "gh_review_requests": return "Demande de revue GitHub"
        case "gh_recorded_delegations": return "Délégation de revue vérifiée"
        case "review_source.issue": return "Issue transmise à l’expert"
        case "request_key_pattern": return "Motif détecté dans la clé (probable)"
        case "parent_chain": return "Hérité du parent (probable)"
        case "routing_request_key": return "Rapproché par clé unique (probable)"
        default: return "Aucun lien structuré"
        }
    }

    static func tsSourceFrench(_ source: String) -> String {
        switch source {
        case "gh_reviews.ts": return "Horodatage revue GitHub"
        case "gh_review_requests.ts": return "Horodatage demande GitHub"
        case "delegation_turns.started_at": return "Début du tour enregistré"
        case "delegation_turns.updated_at": return "Dernière mise à jour du tour"
        case "routing_events.ts": return "Événement de routage"
        default: return "Date non enregistrée"
        }
    }

    static func authorBasisFrench(_ basis: String?) -> String {
        switch basis {
        case "gh_pulls": return "PR ouverte via Reprise"
        case "missing_from_gh_pulls": return "PR absente du registre local (ouverte hors Reprise)"
        case "null_author_harness": return "PR sans harness auteur enregistré"
        default: return "Source non précisée"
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

    /// Position exacte sur une courbe Bézier cubique `B(t)` à tangentes horizontales.
    static func cubicPoint(p0: CGPoint, p3: CGPoint, t: CGFloat) -> CGPoint {
        let midX = (p0.x + p3.x) / 2
        let p1 = CGPoint(x: midX, y: p0.y)
        let p2 = CGPoint(x: midX, y: p3.y)
        let u = 1 - t
        let x = u * u * u * p0.x + 3 * u * u * t * p1.x + 3 * u * t * t * p2.x + t * t * t * p3.x
        let y = u * u * u * p0.y + 3 * u * u * t * p1.y + 3 * u * t * t * p2.y + t * t * t * p3.y
        return CGPoint(x: x, y: y)
    }

    static func pillSize(for edge: HistoryEdge, layer: String) -> CGSize {
        if layer == "reviews" {
            let ok = edge.verdicts["approve"] ?? 0
            let rc = edge.verdicts["request_changes"] ?? 0
            var w: CGFloat = 14
            if ok > 0 { w += 26 + CGFloat(String(ok).count * 6) }
            if rc > 0 { w += 26 + CGFloat(String(rc).count * 6) }
            if ok == 0 && rc == 0 { w += 22 }
            if edge.isSelfReview { w += 34 }
            return CGSize(width: max(36, w), height: 22)
        }
        return CGSize(width: max(28, 16 + CGFloat(String(edge.count).count * 7)), height: 20)
    }

    /// Solveur anti-collision glissant le long de `B(t)` (`t ∈ [0.20, 0.80]`).
    static func placePills(edges: [HistoryEdge], srcPos: [String: CGFloat], dstPos: [String: CGFloat],
                           leftX: CGFloat, rightX: CGFloat, layer: String) -> [String: CGPoint] {
        var placed: [CGRect] = []
        var positions: [String: CGPoint] = [:]
        let candidates: [CGFloat] = [0.50, 0.36, 0.64, 0.28, 0.72, 0.43, 0.57, 0.22, 0.78]
        for (idx, edge) in edges.enumerated() {
            guard let y1 = srcPos[edge.fromKey], let y2 = dstPos[edge.toKey] else { continue }
            let offset = CGFloat((idx % 3) - 1) * 3.0
            let p0 = CGPoint(x: leftX, y: y1 + offset)
            let p3 = CGPoint(x: rightX, y: y2 + offset)
            let sz = pillSize(for: edge, layer: layer)
            var chosen = cubicPoint(p0: p0, p3: p3, t: candidates[idx % 3])
            var found = false
            for t in candidates {
                let pt = cubicPoint(p0: p0, p3: p3, t: t)
                let rect = CGRect(x: pt.x - sz.width / 2 - 2, y: pt.y - sz.height / 2 - 2,
                                  width: sz.width + 4, height: sz.height + 4)
                if !placed.contains(where: { $0.intersects(rect) }) {
                    chosen = pt
                    placed.append(rect)
                    found = true
                    break
                }
            }
            if !found {
                // Ultime décalage vertical minimal si toute la courbe est saturée.
                for dy in [CGFloat(-16), 16, -28, 28] {
                    let pt = CGPoint(x: chosen.x, y: max(12, chosen.y + dy))
                    let rect = CGRect(x: pt.x - sz.width / 2 - 2, y: pt.y - sz.height / 2 - 2,
                                      width: sz.width + 4, height: sz.height + 4)
                    if !placed.contains(where: { $0.intersects(rect) }) {
                        chosen = pt
                        placed.append(rect)
                        break
                    }
                }
            }
            positions[edge.id] = chosen
        }
        return positions
    }

    static func sortedSides(edges: [HistoryEdge]) -> (sources: [String], targets: [String],
                                                      srcTotals: [String: Int], dstTotals: [String: Int]) {
        var srcWeight: [String: Int] = [:]
        var dstWeight: [String: Int] = [:]
        for edge in edges {
            srcWeight[edge.fromKey, default: 0] += edge.count
            dstWeight[edge.toKey, default: 0] += edge.count
        }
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
                dstWeight.keys.sorted(by: sortFn(dstWeight)),
                srcWeight,
                dstWeight)
    }

    static func edgeSummary(_ edge: HistoryEdge, layer: String) -> String {
        let fromName = harnessLabel(edge.from, role: "from", kind: layer)
        let toName = harnessLabel(edge.to, role: "to", kind: layer)
        let autoTag = edge.isSelfReview ? ", auto-revue" : ""
        if layer == "reviews" {
            let ok = edge.verdicts["approve"] ?? 0
            let rc = edge.verdicts["request_changes"] ?? 0
            return "\(fromName) vers \(toName), \(edge.count) revues, \(ok) approbations, \(rc) demandes de modification\(autoTag)"
        }
        return "\(fromName) vers \(toName), \(edge.count) événement(s)\(autoTag)"
    }
}

struct HistoryRelationsCard: View {
    let layer: String
    let activeKind: String
    let edges: [HistoryEdge]
    let selectedEdge: (from: String, to: String)?
    let selectedNode: (side: String, key: String)?
    @Binding var isExpanded: Bool
    let onSelectLayer: (String) -> Void
    let onSelectEdge: (String, String) -> Void
    let onSelectNode: (String, String) -> Void
    let onClearSelection: () -> Void

    @State private var mode: String = "graph"
    @State private var showExtra = false
    @State private var width: CGFloat = 800

    private var primaryEdges: [HistoryEdge] {
        Array(edges.prefix(HistoryDisplay.maxVisibleEdges))
    }

    private var extraEdges: [HistoryEdge] {
        edges.count > HistoryDisplay.maxVisibleEdges
            ? Array(edges.dropFirst(HistoryDisplay.maxVisibleEdges))
            : []
    }

    private var maxCount: Int {
        edges.map(\.count).max() ?? 1
    }

    private var layerMismatchNote: String? {
        guard activeKind != "all", activeKind != "delegations", activeKind != layer else { return nil }
        return "Couche du graphe : \(HistoryDisplay.kindPlural(layer)) (indépendante du filtre \(HistoryDisplay.kindPlural(activeKind)))."
    }

    var body: some View {
        Surface {
            DisclosureGroup(isExpanded: $isExpanded) {
                VStack(alignment: .leading, spacing: 10) {
                    layerControls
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
                            .padding(.vertical, 6)
                    } else if mode == "matrix" {
                        matrixView
                    } else if width < HistoryDisplay.compactBreakpoint {
                        ScrollView(.vertical, showsIndicators: true) {
                            compactList(edges)
                        }
                        .frame(maxHeight: 200)
                    } else {
                        bipartiteGraph
                        if !extraEdges.isEmpty {
                            DisclosureGroup("Autres relations (\(extraEdges.count))", isExpanded: $showExtra) {
                                ScrollView(.vertical, showsIndicators: true) {
                                    compactList(extraEdges)
                                }
                                .frame(maxHeight: 160)
                                .padding(.top, 4)
                            }
                            .font(.caption)
                        }
                    }
                }
                .padding(.top, 8)
            } label: {
                HStack(spacing: 10) {
                    Text("Relations entre harness").font(.headline)
                    if !isExpanded {
                        Text("· \(HistoryDisplay.kindPlural(layer)) (\(edges.count))")
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.secondary)
                    }
                    if let activeLabel = activeFilterLabel, !isExpanded {
                        StatusBadge(label: activeLabel, tone: .neutral, showsSymbol: false)
                    }
                    Spacer()
                }
            }
            .background(
                Color.clear
                    .frame(height: 0)
                    .onGeometryChange(for: CGFloat.self, of: { $0.size.width }) { newValue in
                        if abs(newValue - width) > 0.5 { width = newValue }
                    }
            )
        }
    }

    private var layerControls: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 10) {
                Picker("Couche", selection: Binding(get: { layer }, set: onSelectLayer)) {
                    Text("Revues").tag("reviews")
                    Text("Demandes").tag("requests")
                    Text("Chaînes").tag("chains")
                    Text("Substitutions").tag("substitutions")
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .accessibilityLabel("Couche sémantique du graphe")
                Spacer(minLength: 8)
                Picker("Vue", selection: $mode) {
                    Text("Graphe").tag("graph")
                    Text("Matrice").tag("matrix")
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(width: 148)
                .accessibilityLabel("Représentation des relations")
            }
            HStack(spacing: 6) {
                Text(HistoryDisplay.layerLabel(layer) + " · une seule couche à la fois.")
                    .font(.caption2).foregroundStyle(.secondary)
                if let note = layerMismatchNote {
                    Text("· " + note).font(.caption2).foregroundStyle(StatusTone.attention.color)
                }
            }
        }
    }

    private var activeFilterLabel: String? {
        if let selectedEdge {
            let from = HistoryDisplay.harnessLabel(selectedEdge.from == HistoryDisplay.unknownKey ? nil : selectedEdge.from, role: "from", kind: layer)
            let to = HistoryDisplay.harnessLabel(selectedEdge.to == HistoryDisplay.unknownKey ? nil : selectedEdge.to, role: "to", kind: layer)
            return "Filtre : \(from) → \(to)"
        }
        if let selectedNode {
            let side = selectedNode.side == "from" ? "Source" : "Cible"
            let name = HistoryDisplay.harnessLabel(selectedNode.key == HistoryDisplay.unknownKey ? nil : selectedNode.key, role: selectedNode.side, kind: layer)
            return "Filtre : \(side) = \(name)"
        }
        return nil
    }

    private func isEdgeDimmed(_ edge: HistoryEdge) -> Bool {
        if let selectedEdge { return !(selectedEdge.from == edge.fromKey && selectedEdge.to == edge.toKey) }
        if let selectedNode { return selectedNode.side == "from" ? edge.fromKey != selectedNode.key : edge.toKey != selectedNode.key }
        return false
    }

    private var bipartiteGraph: some View {
        let sides = HistoryDisplay.sortedSides(edges: primaryEdges)
        let rowH: CGFloat = 38
        let nodeW: CGFloat = 166
        let countRows = max(sides.sources.count, sides.targets.count)
        let height = max(100, CGFloat(countRows) * rowH + 12)
        let srcPos = Dictionary(uniqueKeysWithValues: sides.sources.enumerated().map { idx, k in
            (k, CGFloat(idx) * rowH + rowH / 2 + 6)
        })
        let dstPos = Dictionary(uniqueKeysWithValues: sides.targets.enumerated().map { idx, k in
            (k, CGFloat(idx) * rowH + rowH / 2 + 6)
        })
        return ScrollView(.vertical, showsIndicators: true) {
            GeometryReader { geo in
                let totalW = max(460, geo.size.width)
                let leftX = nodeW
                let rightX = totalW - nodeW
                let pillCoords = HistoryDisplay.placePills(
                    edges: primaryEdges, srcPos: srcPos, dstPos: dstPos,
                    leftX: leftX, rightX: rightX, layer: layer
                )
                ZStack(alignment: .topLeading) {
                    Canvas { ctx, _ in
                        for (idx, edge) in primaryEdges.enumerated() {
                            guard let y1 = srcPos[edge.fromKey], let y2 = dstPos[edge.toKey] else { continue }
                            let offset = CGFloat((idx % 3) - 1) * 3.0
                            var path = Path()
                            let mid = (leftX + rightX) / 2
                            path.move(to: CGPoint(x: leftX, y: y1 + offset))
                            path.addCurve(
                                to: CGPoint(x: rightX, y: y2 + offset),
                                control1: CGPoint(x: mid, y: y1 + offset),
                                control2: CGPoint(x: mid, y: y2 + offset)
                            )
                            let lw = HistoryDisplay.strokeWidth(count: edge.count, maxCount: maxCount)
                            let dimmed = isEdgeDimmed(edge)
                            let dashed = edge.fromKey == HistoryDisplay.unknownKey
                            let style = StrokeStyle(lineWidth: lw, lineCap: .round, dash: dashed ? [5, 4] : [])
                            ctx.stroke(path, with: .color(Color.secondary.opacity(dimmed ? 0.14 : 0.42)), style: style)
                        }
                    }
                    .accessibilityHidden(true)

                    ForEach(sides.sources, id: \.self) { key in
                        if let y = srcPos[key] {
                            nodeButton(side: "from", key: key, total: sides.srcTotals[key] ?? 0, width: nodeW - 8)
                                .position(x: (nodeW - 8) / 2, y: y)
                        }
                    }
                    ForEach(sides.targets, id: \.self) { key in
                        if let y = dstPos[key] {
                            nodeButton(side: "to", key: key, total: sides.dstTotals[key] ?? 0, width: nodeW - 8)
                                .position(x: totalW - (nodeW - 8) / 2, y: y)
                        }
                    }
                    ForEach(primaryEdges) { edge in
                        if let pt = pillCoords[edge.id] {
                            edgePill(edge)
                                .position(x: pt.x, y: pt.y)
                        }
                    }
                }
            }
            .frame(height: height)
        }
        .frame(height: min(height, 300))
    }

    private func nodeButton(side: String, key: String, total: Int, width: CGFloat) -> some View {
        let isUnknown = key == HistoryDisplay.unknownKey
        let label = HistoryDisplay.harnessLabel(isUnknown ? nil : key, role: side, kind: layer)
        let isSelected = selectedNode?.side == side && selectedNode?.key == key
        let dimmed = selectedNode != nil && !isSelected
        let helpText: String = {
            if !isUnknown { return "\(label) · \(total) événement(s)" }
            if layer == "reviews" { return "Harness auteur absent du registre (PR ouverte hors Reprise)" }
            if layer == "chains" { return "Délégation parente absente du registre" }
            return "Harness non tracé dans le registre"
        }()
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
                Spacer(minLength: 2)
                Text("\(total)")
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(.secondary)
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 5)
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
        .help(helpText)
        .accessibilityLabel("\(side == "from" ? "Source" : "Cible") \(label), \(total) événements")
    }

    private func edgePill(_ edge: HistoryEdge) -> some View {
        let dimmed = isEdgeDimmed(edge)
        let isSelected = selectedEdge?.from == edge.fromKey && selectedEdge?.to == edge.toKey
        return Button {
            onSelectEdge(edge.fromKey, edge.toKey)
        } label: {
            HStack(spacing: 4) {
                if layer == "reviews" {
                    let ok = edge.verdicts["approve"] ?? 0
                    let rc = edge.verdicts["request_changes"] ?? 0
                    if ok > 0 {
                        Label("\(ok)", systemImage: "checkmark.circle.fill")
                            .foregroundStyle(StatusTone.ok.color)
                    }
                    if rc > 0 {
                        Label("\(rc)", systemImage: "arrow.uturn.backward.circle.fill")
                            .foregroundStyle(StatusTone.attention.color)
                    }
                    if ok == 0 && rc == 0 {
                        Text("\(edge.count)")
                    }
                    if edge.isSelfReview {
                        Text("auto")
                            .font(.system(size: 9, weight: .semibold))
                            .padding(.horizontal, 3)
                            .padding(.vertical, 1)
                            .background(Capsule().fill(StatusTone.attention.color.opacity(0.18)))
                            .foregroundStyle(StatusTone.attention.color)
                    }
                } else {
                    Text("\(edge.count)")
                }
            }
            .font(.caption2.monospacedDigit().weight(.semibold))
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(Capsule().fill(Color(nsColor: .windowBackgroundColor)))
            .overlay(Capsule().strokeBorder(isSelected ? Color.accentColor : Color.secondary.opacity(0.42), lineWidth: isSelected ? 1.5 : 1))
            .opacity(dimmed ? 0.25 : 1.0)
        }
        .buttonStyle(.plain)
        .help(HistoryDisplay.edgeSummary(edge, layer: layer))
        .accessibilityLabel(HistoryDisplay.edgeSummary(edge, layer: layer))
    }

    private func compactList(_ rows: [HistoryEdge]) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            ForEach(rows) { edge in
                let isSelected = selectedEdge?.from == edge.fromKey && selectedEdge?.to == edge.toKey
                Button {
                    onSelectEdge(edge.fromKey, edge.toKey)
                } label: {
                    HStack(spacing: 8) {
                        Text("\(HistoryDisplay.harnessLabel(edge.from, role: "from", kind: layer)) → \(HistoryDisplay.harnessLabel(edge.to, role: "to", kind: layer))")
                            .font(.callout)
                            .lineLimit(1)
                        if edge.isSelfReview {
                            StatusBadge(label: "auto-revue", tone: .attention, showsSymbol: false)
                        }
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

    @ViewBuilder private func edgeCountBadges(_ edge: HistoryEdge) -> some View {
        if layer == "reviews" {
            let ok = edge.verdicts["approve"] ?? 0
            let rc = edge.verdicts["request_changes"] ?? 0
            HStack(spacing: 6) {
                if ok > 0 { Label("\(ok)", systemImage: "checkmark.circle.fill").foregroundStyle(StatusTone.ok.color) }
                if rc > 0 { Label("\(rc)", systemImage: "arrow.uturn.backward.circle.fill").foregroundStyle(StatusTone.attention.color) }
                if ok == 0 && rc == 0 { Text("\(edge.count)").foregroundStyle(.secondary) }
            }
            .font(.caption.monospacedDigit())
        } else {
            Text("\(edge.count)")
                .font(.caption.monospacedDigit())
                .foregroundStyle(.secondary)
        }
    }

    private var matrixView: some View {
        let sides = HistoryDisplay.sortedSides(edges: edges)
        let lookup = Dictionary(uniqueKeysWithValues: edges.map { ($0.id, $0) })
        return ScrollView([.horizontal], showsIndicators: true) {
            Grid(alignment: .leading, horizontalSpacing: 4, verticalSpacing: 4) {
                GridRow {
                    Text("Source \\ Cible").font(.caption2).foregroundStyle(.secondary).frame(width: 128, alignment: .leading)
                    ForEach(sides.targets, id: \.self) { dst in
                        Button {
                            onSelectNode("to", dst)
                        } label: {
                            Text(HistoryDisplay.harnessLabel(dst == HistoryDisplay.unknownKey ? nil : dst, role: "to", kind: layer))
                                .font(.caption2.weight(.semibold))
                                .frame(minWidth: 78)
                                .lineLimit(1)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Filtrer cible \(HistoryDisplay.harnessLabel(dst == HistoryDisplay.unknownKey ? nil : dst, role: "to", kind: layer))")
                    }
                    Text("Total").font(.caption2.weight(.semibold)).foregroundStyle(.secondary).frame(width: 44)
                }
                ForEach(sides.sources, id: \.self) { src in
                    GridRow {
                        Button {
                            onSelectNode("from", src)
                        } label: {
                            Text(HistoryDisplay.harnessLabel(src == HistoryDisplay.unknownKey ? nil : src, role: "from", kind: layer))
                                .font(.caption2.weight(.semibold))
                                .foregroundStyle(src == HistoryDisplay.unknownKey ? .secondary : .primary)
                                .frame(width: 128, alignment: .leading)
                                .lineLimit(1)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Filtrer source \(HistoryDisplay.harnessLabel(src == HistoryDisplay.unknownKey ? nil : src, role: "from", kind: layer))")
                        ForEach(sides.targets, id: \.self) { dst in
                            let key = src + "->" + dst
                            if let edge = lookup[key] {
                                let selected = selectedEdge?.from == src && selectedEdge?.to == dst
                                Button {
                                    onSelectEdge(src, dst)
                                } label: {
                                    matrixCell(edge)
                                        .frame(minWidth: 78, minHeight: 28)
                                        .background(RoundedRectangle(cornerRadius: 5).fill(selected ? Color.accentColor.opacity(0.16) : Color(nsColor: .controlBackgroundColor)))
                                        .overlay(RoundedRectangle(cornerRadius: 5).strokeBorder(selected ? Color.accentColor : Color.secondary.opacity(0.25), style: StrokeStyle(lineWidth: 1, dash: src == HistoryDisplay.unknownKey ? [3, 2] : [])))
                                }
                                .buttonStyle(.plain)
                                .accessibilityLabel(HistoryDisplay.edgeSummary(edge, layer: layer))
                            } else {
                                Text("·").foregroundStyle(.tertiary).frame(minWidth: 78, minHeight: 28)
                            }
                        }
                        Text("\(sides.srcTotals[src] ?? 0)")
                            .font(.caption2.monospacedDigit()).foregroundStyle(.secondary)
                            .frame(width: 44)
                    }
                }
                GridRow {
                    Text("Total").font(.caption2.weight(.semibold)).foregroundStyle(.secondary).frame(width: 128, alignment: .leading)
                    ForEach(sides.targets, id: \.self) { dst in
                        Text("\(sides.dstTotals[dst] ?? 0)")
                            .font(.caption2.monospacedDigit()).foregroundStyle(.secondary)
                            .frame(minWidth: 78)
                    }
                    Text("\(edges.reduce(0) { $0 + $1.count })")
                        .font(.caption2.monospacedDigit().weight(.semibold))
                        .frame(width: 44)
                }
            }
            .padding(.vertical, 4)
        }
    }

    @ViewBuilder private func matrixCell(_ edge: HistoryEdge) -> some View {
        if layer == "reviews" {
            let ok = edge.verdicts["approve"] ?? 0
            let rc = edge.verdicts["request_changes"] ?? 0
            HStack(spacing: 4) {
                if ok > 0 {
                    HStack(spacing: 2) {
                        Image(systemName: "checkmark.circle.fill")
                        Text("\(ok)")
                    }
                    .foregroundStyle(StatusTone.ok.color)
                }
                if rc > 0 {
                    HStack(spacing: 2) {
                        Image(systemName: "arrow.uturn.backward.circle.fill")
                        Text("\(rc)")
                    }
                    .foregroundStyle(StatusTone.attention.color)
                }
                if ok == 0 && rc == 0 {
                    Text("\(edge.count)")
                }
            }
            .font(.caption2.monospacedDigit().weight(.semibold))
        } else {
            Text("\(edge.count)")
                .font(.caption2.monospacedDigit().weight(.semibold))
        }
    }
}
