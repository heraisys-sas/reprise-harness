import AppKit
import SwiftUI

/// #874 / #877 : page « Historique » (titre « Délégations et revues »), 100 % locale et lecture seule.
/// Intègre les améliorations P0/P1/P2 : `reloadSeq`/`detailSeq` anti-course, une seule barre de filtres,
/// `wideLayout >= 1060`, `Sendable`, debounce recherche + `Cmd+F`/`Esc`, `contextMenu`, tri `Table`,
/// popover amélioré (`req.`/`sub.`, auto-dépliage inféré, coche active, `repo=__none__`), détail en français
/// (`LabeledContent`, `Métadonnées techniques` repliées, chaîne DFS cliquable), VoiceOver `Announcement`.
struct HistoryRow: Identifiable, Hashable, Sendable {
    let id: String
    let kind: String
    let ts: Double?
    let repo: String?
    let number: Int?
    let issue: Int?
    let subjectKind: String?
    let from: String?
    let to: String?
    let parentTo: String?
    let state: String
    let linkSource: String
    let linkBasis: String
    let requestKey: String?

    var isSelfReview: Bool { kind == "review" && from != nil && from == to }

    var sortDate: Double { ts ?? -1 }
    var sortState: String { HistoryDisplay.stateInfo(state, kind: kind).label }
    var sortKind: String { HistoryDisplay.kindLabel(kind) }

    var subjectLabel: String {
        guard let number else { return "—" }
        guard let repo, !repo.isEmpty else {
            let prefix = subjectKind == "issue" ? "issue" : "PR"
            return "\(prefix) #\(number)"
        }
        let shortRepo = repo.split(separator: "/").last.map(String.init) ?? repo
        let base = "\(shortRepo)#\(number)"
        if let issue, issue != number { return "\(base) (i#\(issue))" }
        return base
    }

    var fullSubjectLabel: String {
        guard let number else { return "—" }
        let base = repo.map { "\($0)#\(number)" } ?? "issue #\(number) (dépôt non précisé)"
        if let issue, issue != number { return "\(base) · issue #\(issue)" }
        return base
    }

    var relationLabel: String {
        let src = (kind == "delegation" && parentTo != nil && from == nil) ? parentTo : from
        let srcKind = (kind == "delegation" && parentTo != nil && from == nil) ? "chains" : kind
        return "\(HistoryDisplay.harnessLabel(src, role: "from", kind: srcKind)) → \(HistoryDisplay.harnessLabel(to, role: "to", kind: kind))"
    }

    static func parse(_ dict: [String: Any]) -> HistoryRow? {
        guard let id = dict["id"] as? String else { return nil }
        return HistoryRow(
            id: id,
            kind: dict["kind"] as? String ?? "",
            ts: dict["ts"] as? Double,
            repo: dict["repo"] as? String,
            number: dict["number"] as? Int,
            issue: dict["issue"] as? Int,
            subjectKind: dict["subject_kind"] as? String,
            from: dict["from"] as? String,
            to: dict["to"] as? String,
            parentTo: dict["parent_to"] as? String,
            state: dict["state"] as? String ?? "",
            linkSource: dict["link_source"] as? String ?? "none",
            linkBasis: dict["link_basis"] as? String ?? "none",
            requestKey: dict["request_key"] as? String
        )
    }
}

struct HistoryDetail: Sendable {
    let id: String
    let kind: String
    let state: String
    let from: String?
    let to: String?
    let rawFrom: String?
    let rawTo: String?
    let repo: String?
    let number: Int?
    let subjectKind: String?
    let linkSource: String
    let linkBasis: String
    let authorBasis: String?
    let ts: Double?
    let tsSource: String
    let requestKey: String?
    let threadID: String?
    let headSHA: String?
    let mergeSHA: String?
    let mergeCIState: String?
    let mergedHeadMatch: Bool?
    let turnCompleted: Bool?
    let terminalEvidence: String?
    let durationS: Double?
    let resultSHA256: String?
    let requestedRoute: String?
    let servedRoute: String?
    let reason: String?
    let overrideReason: String?
    let chain: [HistoryChainNode]

    var isSelfReview: Bool { kind == "review" && from != nil && from == to }

    static func parse(_ dict: [String: Any]) -> HistoryDetail? {
        guard let id = dict["id"] as? String else { return nil }
        let rawChain = dict["chain"] as? [[String: Any]] ?? []
        return HistoryDetail(
            id: id,
            kind: dict["kind"] as? String ?? "",
            state: dict["state"] as? String ?? "",
            from: dict["from"] as? String,
            to: dict["to"] as? String,
            rawFrom: dict["raw_from"] as? String,
            rawTo: dict["raw_to"] as? String,
            repo: dict["repo"] as? String,
            number: dict["number"] as? Int,
            subjectKind: dict["subject_kind"] as? String,
            linkSource: dict["link_source"] as? String ?? "none",
            linkBasis: dict["link_basis"] as? String ?? "none",
            authorBasis: dict["author_basis"] as? String,
            ts: dict["ts"] as? Double,
            tsSource: dict["ts_source"] as? String ?? "none",
            requestKey: dict["request_key"] as? String,
            threadID: dict["thread_id"] as? String,
            headSHA: dict["head_sha"] as? String,
            mergeSHA: dict["merge_sha"] as? String,
            mergeCIState: dict["merge_ci_state"] as? String,
            mergedHeadMatch: dict["merged_head_match"] as? Bool,
            turnCompleted: dict["turn_completed"] as? Bool,
            terminalEvidence: dict["terminal_evidence"] as? String,
            durationS: dict["duration_s"] as? Double,
            resultSHA256: dict["result_sha256"] as? String,
            requestedRoute: dict["requested_route"] as? String,
            servedRoute: dict["served_route"] as? String,
            reason: dict["reason"] as? String,
            overrideReason: dict["override_reason"] as? String,
            chain: rawChain.compactMap(HistoryChainNode.parse)
        )
    }
}

struct HistoryPage: View {
    @ObservedObject var app: App

    @State private var kind = "all"
    @State private var previousKindBeforeEdge: String?
    @State private var layer = "reviews"
    @State private var days = 0
    @State private var searchText = ""
    @State private var searchDebounce: Task<Void, Never>?
    @FocusState private var searchFocused: Bool

    @State private var linkFilter = "all"
    @State private var selectedSubject: (repo: String?, number: Int)?
    @State private var selectedEdge: (from: String, to: String)?
    @State private var selectedNode: (side: String, key: String)?
    @State private var showSubjectPopover = false
    @State private var subjectQuery = ""
    @State private var showInferredSubjects = false
    @State private var showRelations = true
    @State private var showTechnicalMeta = false
    @State private var showChain = false

    @State private var busy = false
    @State private var reloadSeq = 0
    @State private var detailSeq = 0
    @State private var loadError: String?
    @State private var status = "ok"
    @State private var cursorExpired = false
    @State private var sources: [HistorySourceStatus] = []
    @State private var totalsFiltered: [String: Int] = [:]
    @State private var totalsGlobal: [String: Int] = [:]
    @State private var subjects: [HistorySubject] = []
    @State private var edges: [HistoryEdge] = []
    @State private var items: [HistoryRow] = []
    @State private var nextCursor: String?
    @State private var sortOrder: [KeyPathComparator<HistoryRow>] = [
        .init(\.sortDate, order: .reverse)
    ]

    @State private var selectedID: HistoryRow.ID?
    @State private var detailItem: HistoryDetail?
    @State private var detailBusy = false
    @State private var showDetailSheet = false
    @State private var pageSize: CGSize = CGSize(width: 1200, height: 850)
    @State private var copiedKey: String?
    @State private var copyResetTask: Task<Void, Never>?

    private var wideLayout: Bool { pageSize.width >= 1060 }
    private var compactBar: Bool { pageSize.width < 760 }
    private var shortWindow: Bool { pageSize.height < 760 }

    private var sortedItems: [HistoryRow] {
        items.sorted(using: sortOrder)
    }

    private var hasActiveFilters: Bool {
        selectedSubject != nil || linkFilter != "all" || !searchText.isEmpty
            || selectedEdge != nil || selectedNode != nil || days > 0 || kind != "all"
    }

    private var subjectButtonLabel: String {
        if let s = selectedSubject {
            if let r = s.repo, !r.isEmpty {
                let short = r.split(separator: "/").last.map(String.init) ?? r
                return "\(short)#\(s.number)"
            }
            return "issue #\(s.number)"
        }
        if linkFilter == "none" { return "Non liées" }
        return "Tous les sujets"
    }

    var body: some View {
        Group {
            if shortWindow {
                ScrollView(.vertical, showsIndicators: true) {
                    pageBody
                }
            } else {
                pageBody
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(
            Color.clear
                .frame(height: 0)
                .onGeometryChange(for: CGSize.self, of: { $0.size }) { newSize in
                    if abs(newSize.width - pageSize.width) > 0.5 || abs(newSize.height - pageSize.height) > 0.5 {
                        pageSize = newSize
                    }
                }
        )
        .id("cfg-history")
        .onAppear {
            if items.isEmpty && !busy { reload(append: false) }
        }
        .onChange(of: selectedID) { _, newID in
            guard let newID else { detailItem = nil; return }
            loadDetail(newID)
            if !wideLayout { showDetailSheet = true }
        }
        .onChange(of: searchText) { _, _ in
            searchDebounce?.cancel()
            searchDebounce = Task {
                try? await Task.sleep(for: .milliseconds(220))
                if !Task.isCancelled {
                    reload(append: false)
                }
            }
        }
        .onChange(of: kind) { _, newKind in
            if ["reviews", "requests", "chains", "substitutions"].contains(newKind) {
                layer = newKind
            }
            showChain = (newKind == "chains")
            if previousKindBeforeEdge == nil {
                selectedEdge = nil
                selectedNode = nil
            }
            reload(append: false)
        }
        .onChange(of: days) { _, _ in reload(append: false) }
        .sheet(isPresented: $showDetailSheet) {
            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    Text("Détail").font(.headline)
                    Spacer()
                    Button("Fermer") { showDetailSheet = false }
                        .keyboardShortcut(.cancelAction)
                }
                ScrollView {
                    detailContent
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            .padding(20)
            .frame(minWidth: 420, minHeight: 380)
        }
    }

    private var pageBody: some View {
        VStack(alignment: .leading, spacing: 12) {
            topHeader
            if status == "unavailable" || (status == "error" && sources.isEmpty) {
                FailureNote(message: "Bases locales d’historique indisponibles.", retry: { reload(append: false) })
            } else if !sources.isEmpty && status != "ok" && status != "not_found" {
                let bad = sources.filter { $0.status != "ok" }
                    .map { "\($0.id) : \($0.status)" }
                    .joined(separator: ", ")
                FailureNote(message: "Lecture partielle (\(bad)). Les autres sources restent affichées.", retry: { reload(append: false) })
            }
            if cursorExpired {
                InlineStatus(busy: false, message: "La liste a changé : actualisez pour reprendre la pagination.")
            }
            if let loadError {
                FailureNote(message: loadError, retry: { reload(append: false) })
            }
            filterBar
            summaryLine
            HistoryRelationsCard(
                layer: layer,
                activeKind: kind,
                edges: edges,
                selectedEdge: selectedEdge,
                selectedNode: selectedNode,
                isExpanded: $showRelations,
                onSelectLayer: { newLayer in
                    layer = newLayer
                    selectedEdge = nil
                    selectedNode = nil
                    previousKindBeforeEdge = nil
                    reload(append: false)
                },
                onSelectEdge: { from, to in
                    if selectedEdge?.from == from && selectedEdge?.to == to {
                        clearEdgeSelection()
                    } else {
                        if previousKindBeforeEdge == nil { previousKindBeforeEdge = kind }
                        selectedEdge = (from, to)
                        selectedNode = nil
                        if kind != layer {
                            kind = layer
                        } else {
                            reload(append: false)
                        }
                    }
                },
                onSelectNode: { side, key in
                    if selectedNode?.side == side && selectedNode?.key == key {
                        clearEdgeSelection()
                    } else {
                        if previousKindBeforeEdge == nil { previousKindBeforeEdge = kind }
                        selectedNode = (side, key)
                        selectedEdge = nil
                        if kind != layer {
                            kind = layer
                        } else {
                            reload(append: false)
                        }
                    }
                },
                onClearSelection: clearEdgeSelection
            )
            tableAndDetail
        }
        .padding(Layout.pagePadding)
        .frame(maxWidth: .infinity, maxHeight: shortWindow ? nil : .infinity, alignment: .topLeading)
    }

    private func clearEdgeSelection() {
        selectedEdge = nil
        selectedNode = nil
        if let prev = previousKindBeforeEdge {
            previousKindBeforeEdge = nil
            if kind != prev {
                kind = prev
                return
            }
        }
        reload(append: false)
    }

    private func resetAllFilters() {
        previousKindBeforeEdge = nil
        selectedSubject = nil
        subjectQuery = ""
        linkFilter = "all"
        searchText = ""
        selectedEdge = nil
        selectedNode = nil
        days = 0
        if kind != "all" {
            kind = "all"
        } else {
            reload(append: false)
        }
    }

    private var topHeader: some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Délégations et revues").font(.largeTitle.weight(.bold))
                Text("Historique local en lecture seule des délégations, revues et relations entre harness.")
                    .foregroundStyle(.secondary)
            }
            Spacer()
            if busy { ProgressView().controlSize(.small) }
            Button {
                reload(append: false)
            } label: {
                Label("Actualiser", systemImage: "arrow.clockwise")
            }
            .disabled(!app.stateReady)
            .keyboardShortcut("r", modifiers: .command)
        }
    }

    private var filterBar: some View {
        Group {
            if compactBar {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 8) {
                        kindPicker
                        subjectButton
                        periodPicker
                    }
                    searchFieldRow
                }
            } else {
                HStack(spacing: 8) {
                    kindPicker
                    subjectButton
                    periodPicker
                    searchFieldRow
                }
            }
        }
    }

    private var kindPicker: some View {
        Picker("Type", selection: $kind) {
            Text("Tout (\(totalsGlobal["all"] ?? 0))").tag("all")
            Text("Revues (\(totalsGlobal["reviews"] ?? 0))").tag("reviews")
            Text("Délégations (\(totalsGlobal["delegations"] ?? 0))").tag("delegations")
            Text("Demandes (\(totalsGlobal["requests"] ?? 0))").tag("requests")
            Text("Chaînes (\(totalsGlobal["chains"] ?? 0))").tag("chains")
            Text("Substitutions (\(totalsGlobal["substitutions"] ?? 0))").tag("substitutions")
        }
        .pickerStyle(.menu)
        .labelsHidden()
        .frame(minWidth: 145, maxWidth: 175)
        .accessibilityLabel("Filtrer par type d’événement")
    }

    private var subjectButton: some View {
        Button {
            showSubjectPopover.toggle()
        } label: {
            Label(subjectButtonLabel, systemImage: "line.3.horizontal.decrease.circle")
                .lineLimit(1)
        }
        .popover(isPresented: $showSubjectPopover, arrowEdge: .bottom) {
            subjectPopover
        }
        .accessibilityLabel("Filtrer par issue ou PR")
    }

    private var periodPicker: some View {
        Picker("Période", selection: $days) {
            Text("Tout").tag(0)
            Text("7 j").tag(7)
            Text("30 j").tag(30)
            Text("90 j").tag(90)
        }
        .pickerStyle(.menu)
        .labelsHidden()
        .frame(width: 82)
        .accessibilityLabel("Filtrer par période")
    }

    private var searchFieldRow: some View {
        HStack(spacing: 6) {
            HStack(spacing: 4) {
                Image(systemName: "magnifyingglass").foregroundStyle(.secondary).font(.caption)
                TextField("Rechercher (numéro, clé, fr/en, sha, fil)…", text: $searchText)
                    .textFieldStyle(.plain)
                    .focused($searchFocused)
                    .onSubmit {
                        searchDebounce?.cancel()
                        reload(append: false)
                    }
                    .onKeyPress(.escape) {
                        if !searchText.isEmpty {
                            searchText = ""
                            return .handled
                        }
                        if selectedEdge != nil || selectedNode != nil {
                            clearEdgeSelection()
                            return .handled
                        }
                        if selectedID != nil {
                            selectedID = nil
                            return .handled
                        }
                        return .ignored
                    }
                if !searchText.isEmpty {
                    Button {
                        searchText = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Effacer la recherche")
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 5)
            .background(RoundedRectangle(cornerRadius: 6).fill(Color(nsColor: .textBackgroundColor)))
            .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(Color.secondary.opacity(0.3)))
            .frame(minWidth: 160, maxWidth: .infinity)

            if hasActiveFilters {
                Button("Réinitialiser", action: resetAllFilters)
                    .buttonStyle(.borderless)
                    .font(.caption)
            }
            Button("") { searchFocused = true }
                .keyboardShortcut("f", modifiers: [.command, .option])
                .frame(width: 0, height: 0)
                .opacity(0)
                .accessibilityHidden(true)
        }
    }

    private var summaryLine: some View {
        let matched = totalsFiltered["matched"] ?? 0
        let undated = totalsFiltered["undated"] ?? 0
        let undatedExcluded = totalsFiltered["undated_excluded"] ?? 0
        let inferred = totalsFiltered["inferred"] ?? 0
        let revG = totalsGlobal["reviews"] ?? 0
        let reqG = totalsGlobal["requests"] ?? 0
        let delG = totalsGlobal["delegations"] ?? 0
        let subG = totalsGlobal["substitutions"] ?? 0
        let unknownAuth = totalsGlobal["unknown_author_reviews"] ?? 0
        return HStack(spacing: 10) {
            Text("\(items.count)/\(matched) correspondants").fontWeight(.semibold)
            if inferred > 0 { Text("· +\(inferred) probables") }
            if undatedExcluded > 0 {
                Text("· \(undatedExcluded) sans date exclues").foregroundStyle(StatusTone.attention.color)
            } else if undated > 0 {
                Text("· \(undated) sans date")
            }
            Text("—")
            Text("\(revG) rev. · \(reqG) dem. · \(delG) dél. · \(subG) sub.")
            if kind == "reviews" && unknownAuth > 0 {
                Text("· \(unknownAuth) sans auteur connu")
            }
            Spacer()
        }
        .font(.caption.monospacedDigit())
        .foregroundStyle(.secondary)
        .lineLimit(1)
    }

    private var subjectPopover: some View {
        let q = subjectQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let filtered = subjects.filter { s in
            guard !q.isEmpty else { return true }
            let hay = "\(s.repo ?? "") #\(s.number) #\(s.issue ?? 0) \(s.displayLabel)".lowercased()
            return hay.contains(q)
        }
        let exact = filtered.filter { $0.linkSource == "exact" }
        let inferred = filtered.filter { $0.linkSource == "inferred" }
        let autoExpandInferred = showInferredSubjects || (!q.isEmpty && exact.isEmpty && !inferred.isEmpty)
        return VStack(alignment: .leading, spacing: 10) {
            TextField("Rechercher un numéro ou un dépôt…", text: $subjectQuery)
                .textFieldStyle(.roundedBorder)
            ScrollView {
                VStack(alignment: .leading, spacing: 6) {
                    Button {
                        selectedSubject = nil
                        linkFilter = "all"
                        showSubjectPopover = false
                        reload(append: false)
                    } label: {
                        HStack {
                            Text("Tous les sujets").fontWeight(selectedSubject == nil && linkFilter == "all" ? .semibold : .regular)
                            Spacer()
                            if selectedSubject == nil && linkFilter == "all" {
                                Image(systemName: "checkmark").foregroundStyle(Color.accentColor)
                            }
                        }
                    }
                    .buttonStyle(.plain)

                    Divider()
                    Text("LIEN EXACT (\(exact.count))").font(.caption2.weight(.semibold)).foregroundStyle(.secondary)
                    ForEach(exact) { subject in
                        subjectRow(subject, probable: false)
                    }

                    if !inferred.isEmpty {
                        Divider()
                        DisclosureGroup(
                            "Lien probable (\(inferred.count))",
                            isExpanded: Binding(
                                get: { autoExpandInferred },
                                set: { showInferredSubjects = $0 }
                            )
                        ) {
                            VStack(alignment: .leading, spacing: 4) {
                                ForEach(inferred) { subject in
                                    subjectRow(subject, probable: true)
                                }
                            }
                            .padding(.top, 4)
                        }
                        .font(.caption.weight(.semibold))
                    }

                    Divider()
                    Button {
                        selectedSubject = nil
                        linkFilter = "none"
                        showSubjectPopover = false
                        reload(append: false)
                    } label: {
                        HStack {
                            Text("Non liées").foregroundStyle(.secondary)
                            Spacer()
                            Text("\(totalsGlobal["unlinked"] ?? 0)")
                                .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                            if linkFilter == "none" {
                                Image(systemName: "checkmark").foregroundStyle(Color.accentColor)
                            }
                        }
                    }
                    .buttonStyle(.plain)
                }
            }
            .frame(maxHeight: 320)
        }
        .padding(14)
        .frame(width: 360)
    }

    private func subjectRow(_ s: HistorySubject, probable: Bool) -> some View {
        let isActive = selectedSubject?.number == s.number && (selectedSubject?.repo ?? "") == (s.repo ?? "")
        return Button {
            selectedSubject = (s.repo, s.number)
            linkFilter = "all"
            showSubjectPopover = false
            reload(append: false)
        } label: {
            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(s.displayLabel).font(.callout).lineLimit(1)
                    HStack(spacing: 6) {
                        if s.reviews > 0 { Text("\(s.reviews) rev.") }
                        if s.requests > 0 { Text("\(s.requests) dem.") }
                        if s.exactDelegations > 0 { Text("\(s.exactDelegations) dél.") }
                        if s.inferredDelegations > 0 { Text("+\(s.inferredDelegations) prob.") }
                        if s.substitutions > 0 { Text("\(s.substitutions) sub.") }
                    }
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(.secondary)
                }
                Spacer()
                if probable {
                    StatusBadge(label: "probable", tone: .neutral, showsSymbol: false)
                }
                if isActive {
                    Image(systemName: "checkmark").foregroundStyle(Color.accentColor)
                }
            }
            .padding(.vertical, 2)
        }
        .buttonStyle(.plain)
    }

    private var tableAndDetail: some View {
        HStack(alignment: .top, spacing: 14) {
            VStack(alignment: .leading, spacing: 8) {
                if items.isEmpty && !busy {
                    Surface {
                        Text("Aucun événement ne correspond à ce filtre.")
                            .font(.callout).foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                } else {
                    Table(sortedItems, selection: $selectedID, sortOrder: $sortOrder) {
                        TableColumn("Date", value: \.sortDate) { row in
                            Text(HistoryDisplay.formatDate(row.ts))
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(row.ts == nil ? .secondary : .primary)
                                .lineLimit(1)
                        }
                        .width(min: 128, ideal: 140)

                        TableColumn("Type", value: \.sortKind) { row in
                            Text(HistoryDisplay.kindLabel(row.kind)).font(.caption).lineLimit(1)
                        }
                        .width(min: 88, ideal: 96)

                        TableColumn("Sujet") { row in
                            Text(row.subjectLabel)
                                .font(.caption.monospacedDigit())
                                .lineLimit(1)
                                .truncationMode(.middle)
                                .help(row.fullSubjectLabel)
                        }
                        .width(min: 120, ideal: 175)

                        TableColumn("Relation") { row in
                            HStack(spacing: 4) {
                                Text(row.relationLabel).font(.caption).lineLimit(1)
                                if row.isSelfReview {
                                    Text("auto")
                                        .font(.system(size: 9, weight: .semibold))
                                        .padding(.horizontal, 4)
                                        .padding(.vertical, 1)
                                        .background(Capsule().fill(StatusTone.attention.color.opacity(0.18)))
                                        .foregroundStyle(StatusTone.attention.color)
                                        .help("Auto-revue : auteur et relecteur appartiennent au même harness")
                                }
                            }
                        }
                        .width(min: 140, ideal: 210)

                        TableColumn("État", value: \.sortState) { row in
                            let info = HistoryDisplay.stateInfo(row.state, kind: row.kind)
                            StatusBadge(label: info.label, tone: info.tone)
                        }
                        .width(min: 144, ideal: 154)

                        TableColumn("Lien") { row in
                            let info = HistoryDisplay.linkLabel(row.linkSource)
                            Text(info.label)
                                .font(.caption)
                                .foregroundStyle(info.tone == .ok ? StatusTone.ok.color : .secondary)
                        }
                        .width(min: 62, ideal: 72)
                    }
                    .contextMenu(forSelectionType: HistoryRow.ID.self) { ids in
                        if let first = ids.first, let row = items.first(where: { $0.id == first }) {
                            if let rk = row.requestKey {
                                Button("Copier la clé") { copyValue(rk, label: "Clé") }
                            }
                            if let num = row.number {
                                Button("Filtrer sur \(row.subjectLabel)") {
                                    selectedSubject = (row.repo, num)
                                    linkFilter = "all"
                                    reload(append: false)
                                }
                            }
                            Button("Ouvrir le détail") {
                                selectedID = first
                                if !wideLayout { showDetailSheet = true }
                            }
                        }
                    }
                    .frame(minHeight: 180, maxHeight: shortWindow ? 360 : .infinity)
                }

                HStack {
                    Text("\(items.count) / \(totalsFiltered["matched"] ?? items.count) chargés")
                        .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                    Spacer()
                    if nextCursor != nil && !cursorExpired {
                        Button("Charger la suite") { reload(append: true) }
                            .disabled(busy)
                    }
                }
            }
            if wideLayout {
                Surface {
                    ScrollView {
                        detailContent
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                .frame(width: 310)
            }
        }
        .frame(maxHeight: shortWindow ? nil : .infinity)
    }

    @ViewBuilder private var detailContent: some View {
        if detailBusy {
            InlineStatus(busy: true, message: "Lecture du détail…")
        } else if let item = detailItem {
            let stateInfo = HistoryDisplay.stateInfo(item.state, kind: item.kind)
            let linkInfo = HistoryDisplay.linkLabel(item.linkSource)
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 8) {
                    Text(HistoryDisplay.kindLabel(item.kind)).font(.headline)
                    if item.isSelfReview {
                        StatusBadge(label: "auto-revue", tone: .attention, showsSymbol: false)
                    }
                    Spacer()
                    StatusBadge(label: stateInfo.label, tone: stateInfo.tone)
                }
                if let ov = item.overrideReason, !ov.isEmpty {
                    StatusBadge(label: "Fusion avec contournement", tone: .attention)
                    Text(ov).font(.caption).foregroundStyle(.secondary)
                }
                LabeledContent("Relation") {
                    Text("\(HistoryDisplay.harnessLabel(item.from, role: "from", kind: item.kind)) → \(HistoryDisplay.harnessLabel(item.to, role: "to", kind: item.kind))")
                        .font(.caption)
                }
                if let num = item.number {
                    let repo = item.repo ?? "dépôt non précisé"
                    let prefix = item.subjectKind == "issue" ? "issue" : "PR"
                    LabeledContent("Sujet") {
                        Text(item.repo != nil ? "\(repo)#\(num)" : "\(prefix) #\(num) (\(repo))")
                            .font(.caption.monospacedDigit())
                            .textSelection(.enabled)
                    }
                }
                LabeledContent("Lien") {
                    Text("\(linkInfo.label) · \(HistoryDisplay.linkBasisFrench(item.linkBasis))")
                        .font(.caption)
                }
                LabeledContent("Date") {
                    Text(HistoryDisplay.formatDate(item.ts))
                        .font(.caption.monospacedDigit())
                }
                if let req = item.requestedRoute, let srv = item.servedRoute, req != srv {
                    LabeledContent("Routage") {
                        Text("\(req) → \(srv)").font(.caption)
                    }
                } else if let srv = item.servedRoute ?? item.rawTo {
                    LabeledContent("Modèle / route") {
                        Text(srv).font(.caption)
                    }
                }
                if let match = item.mergedHeadMatch {
                    LabeledContent("Fusion") {
                        Text(match ? "Commit fusionné relu" : "Commit différent du commit fusionné")
                            .font(.caption)
                            .foregroundStyle(match ? StatusTone.ok.color : StatusTone.attention.color)
                    }
                }
                if let completed = item.turnCompleted {
                    LabeledContent("Tour terminé") {
                        Text(completed ? "Oui (prouvé)" : "Non").font(.caption)
                    }
                } else if item.kind == "delegation" {
                    LabeledContent("Tour terminé") {
                        Text("Non prouvé").font(.caption).foregroundStyle(.secondary)
                    }
                }
                if let dur = item.durationS {
                    LabeledContent("Durée") {
                        Text(String(format: "%.1f s", dur)).font(.caption.monospacedDigit())
                    }
                }
                if let reason = item.reason, !reason.isEmpty {
                    LabeledContent("Motif") {
                        Text(reason).font(.caption).textSelection(.enabled)
                    }
                }

                Divider()
                DisclosureGroup("Métadonnées techniques", isExpanded: $showTechnicalMeta) {
                    VStack(alignment: .leading, spacing: 6) {
                        if let rk = item.requestKey, !rk.isEmpty {
                            copyableField("Clé", value: rk)
                        }
                        if let tid = item.threadID, !tid.isEmpty {
                            copyableField("Fil", value: tid)
                        }
                        if let sha = item.headSHA, !sha.isEmpty {
                            copyableField("Commit relu", value: sha)
                        }
                        if let msha = item.mergeSHA, !msha.isEmpty {
                            copyableField("Commit fusion", value: msha)
                        }
                        if let ci = item.mergeCIState, !ci.isEmpty {
                            LabeledContent("CI fusion") { Text(ci).font(.caption) }
                        }
                        if let ab = item.authorBasis {
                            LabeledContent("Auteur") { Text(HistoryDisplay.authorBasisFrench(ab)).font(.caption) }
                        }
                        LabeledContent("Source date") {
                            Text(HistoryDisplay.tsSourceFrench(item.tsSource)).font(.caption)
                        }
                        if let sha = item.resultSHA256, !sha.isEmpty {
                            copyableField("Empreinte résultat", value: sha)
                            Text("SHA-256 du résultat stocké (pas un reçu signé).")
                                .font(.caption2).foregroundStyle(.secondary)
                        }
                    }
                    .padding(.top, 4)
                }
                .font(.caption.weight(.semibold))

                if !item.chain.isEmpty {
                    Divider()
                    DisclosureGroup("Chaîne parent → enfant (\(item.chain.count))", isExpanded: $showChain) {
                        VStack(alignment: .leading, spacing: 5) {
                            ForEach(item.chain) { node in
                                let nInfo = HistoryDisplay.stateInfo(node.state)
                                let rowContent = HStack(spacing: 5) {
                                    if node.depth > 0 {
                                        Rectangle()
                                            .fill(Color.secondary.opacity(0.35))
                                            .frame(width: 1.5, height: 14)
                                            .padding(.leading, CGFloat(node.depth) * 10)
                                    }
                                    VStack(alignment: .leading, spacing: 1) {
                                        Text("\(HistoryDisplay.harnessLabel(node.to, role: "to", kind: "delegation")) · \(node.absent ? "parent absent du registre" : nInfo.label)")
                                            .font(.caption.weight(node.selected ? .semibold : .regular))
                                            .foregroundStyle(node.absent ? .secondary : .primary)
                                        Text(HistoryDisplay.shortSHA(node.requestKey, length: 22))
                                            .font(.caption2.monospaced())
                                            .foregroundStyle(.secondary)
                                    }
                                    Spacer()
                                    if node.selected { Text("←").font(.caption2).foregroundStyle(.secondary) }
                                }
                                if let targetID = node.nodeID, !node.absent, !node.selected {
                                    Button {
                                        selectedID = targetID
                                    } label: {
                                        rowContent
                                    }
                                    .buttonStyle(.plain)
                                } else {
                                    rowContent
                                }
                            }
                        }
                        .padding(.top, 4)
                    }
                    .font(.caption.weight(.semibold))
                }
            }
        } else {
            Text("Sélectionnez une ligne pour afficher ses métadonnées et sa chaîne parent → enfant.")
                .font(.callout).foregroundStyle(.secondary)
        }
    }

    private func copyableField(_ label: String, value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label).font(.caption2.weight(.semibold)).foregroundStyle(.secondary)
            HStack(spacing: 6) {
                Text(HistoryDisplay.shortSHA(value, length: 18))
                    .font(.caption.monospaced())
                    .lineLimit(1)
                Spacer()
                Button(copiedKey == label ? "Copié" : "Copier") {
                    copyValue(value, label: label)
                }
                .controlSize(.mini)
            }
        }
    }

    private func copyValue(_ value: String, label: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(value, forType: .string)
        copiedKey = label
        AccessibilityNotification.Announcement("\(label) copié dans le presse-papiers").post()
        copyResetTask?.cancel()
        copyResetTask = Task {
            try? await Task.sleep(for: .seconds(2))
            if !Task.isCancelled && copiedKey == label {
                copiedKey = nil
            }
        }
    }

    private func reload(append: Bool) {
        guard app.stateReady else { return }
        if append && nextCursor == nil { return }
        reloadSeq += 1
        let mySeq = reloadSeq
        busy = true
        loadError = nil
        if !append { cursorExpired = false }

        var args = ["delegation-history", "--json", "--kind", kind, "--layer", layer, "--limit", "50"]
        if append { args += ["--no-facets"] }
        if days > 0 { args += ["--days", String(days)] }
        if linkFilter != "all" { args += ["--link", linkFilter] }
        if let s = selectedSubject {
            args += ["--repo", (s.repo?.isEmpty == false ? s.repo! : HistoryDisplay.noRepoKey)]
            args += ["--number", String(s.number)]
        }
        if let e = selectedEdge {
            args += ["--from", e.from, "--to", e.to]
        } else if let n = selectedNode {
            args += [n.side == "from" ? "--from" : "--to", n.key]
        }
        let q = searchText.trimmingCharacters(in: .whitespacesAndNewlines)
        if !q.isEmpty { args += ["--search", q] }
        if append, let c = nextCursor { args += ["--cursor", c] }

        let python = app.python
        let script = app.root.appendingPathComponent("reprise")
        let bundled = app.usesBundledRuntime
        DispatchQueue.global(qos: .userInitiated).async {
            let result = RepriseProcess.runJSON(python: python, script: script, bundled: bundled, args: args, timeout: 45)
            let parsedStatus = result?["status"] as? String ?? "error"
            let parsedExpired = result?["cursor_expired"] as? Bool == true
            let parsedSources = (result?["sources"] as? [[String: Any]] ?? []).compactMap { dict -> HistorySourceStatus? in
                guard let id = dict["id"] as? String else { return nil }
                return HistorySourceStatus(id: id, status: dict["status"] as? String ?? "error")
            }
            let parsedFiltered = result?["totals_filtered"] as? [String: Int] ?? result?["totals"] as? [String: Int] ?? [:]
            let parsedGlobal = result?["totals_global"] as? [String: Int] ?? result?["totals"] as? [String: Int] ?? [:]
            let parsedSubjects = (result?["subjects"] as? [[String: Any]] ?? []).compactMap(HistorySubject.parse)
            let parsedEdges = (result?["edges"] as? [[String: Any]] ?? []).compactMap(HistoryEdge.parse)
            let parsedRows = (result?["items"] as? [[String: Any]] ?? []).compactMap(HistoryRow.parse)
            let parsedCursor = result?["next_cursor"] as? String

            DispatchQueue.main.async {
                guard mySeq == reloadSeq else { return }
                busy = false
                guard result != nil else {
                    loadError = "Impossible de lire l’historique local."
                    return
                }
                status = parsedStatus
                cursorExpired = parsedExpired
                sources = parsedSources
                totalsFiltered = parsedFiltered
                totalsGlobal = parsedGlobal
                if !append {
                    subjects = parsedSubjects
                    edges = parsedEdges
                }
                if parsedExpired {
                    nextCursor = nil
                } else if append {
                    var seen = Set(items.map(\.id))
                    let uniqueNew = parsedRows.filter { seen.insert($0.id).inserted }
                    items.append(contentsOf: uniqueNew)
                    nextCursor = parsedCursor
                } else {
                    items = parsedRows
                    nextCursor = parsedCursor
                    if let cur = selectedID, !items.contains(where: { $0.id == cur }) {
                        selectedID = nil
                        detailItem = nil
                    }
                }
            }
        }
    }

    private func loadDetail(_ id: String) {
        detailSeq += 1
        let mySeq = detailSeq
        detailBusy = true
        copiedKey = nil
        let python = app.python
        let script = app.root.appendingPathComponent("reprise")
        let bundled = app.usesBundledRuntime
        DispatchQueue.global(qos: .userInitiated).async {
            let result = RepriseProcess.runJSON(
                python: python,
                script: script,
                bundled: bundled,
                args: ["delegation-history", "--json", "--detail", id],
                timeout: 30
            )
            let parsed = (result?["item"] as? [String: Any]).flatMap(HistoryDetail.parse)
            DispatchQueue.main.async {
                guard mySeq == detailSeq else { return }
                detailBusy = false
                detailItem = parsed
            }
        }
    }
}
