import AppKit
import SwiftUI

/// #874 : page « Historique » (titre « Délégations et revues »), 100 % locale et lecture seule.
/// Décisions opérateur du 01/01/2027 : `request_changes` en orange, ouverture par défaut sur « Tout »,
/// liens probables (`inferred`) dans un groupe replié et comptés séparément.
struct HistoryRow: Identifiable {
    let id: String
    let raw: [String: Any]
    var kind: String { raw["kind"] as? String ?? "" }
    var ts: Double? { raw["ts"] as? Double }
    var repo: String? { raw["repo"] as? String }
    var number: Int? { raw["number"] as? Int }
    var issue: Int? { raw["issue"] as? Int }
    var from: String? { raw["from"] as? String }
    var to: String? { raw["to"] as? String }
    var state: String { raw["state"] as? String ?? "" }
    var linkSource: String { raw["link_source"] as? String ?? "none" }
    var linkBasis: String { raw["link_basis"] as? String ?? "none" }

    var subjectLabel: String {
        guard let number else { return "—" }
        let prefix = (raw["subject_kind"] as? String == "issue") ? "issue" : "PR"
        let base = repo.map { "\($0)#\(number)" } ?? "\(prefix) #\(number)"
        if let issue, issue != number { return "\(base) (issue #\(issue))" }
        return base
    }

    var relationLabel: String {
        "\(HistoryDisplay.harnessLabel(from)) → \(HistoryDisplay.harnessLabel(to))"
    }
}

struct HistoryPage: View {
    @ObservedObject var app: App

    @State private var kind = "all"
    @State private var layer = "reviews"
    @State private var days = 0
    @State private var searchText = ""
    @State private var linkFilter = "all"
    @State private var selectedSubject: (repo: String?, number: Int)?
    @State private var selectedEdge: (from: String, to: String)?
    @State private var selectedNode: (side: String, key: String)?
    @State private var suppressKindReset = false
    @State private var showSubjectPopover = false
    @State private var subjectQuery = ""
    @State private var showInferredSubjects = false

    @State private var busy = false
    @State private var loadError: String?
    @State private var status = "ok"
    @State private var sources: [[String: Any]] = []
    @State private var totals: [String: Int] = [:]
    @State private var subjects: [[String: Any]] = []
    @State private var edges: [[String: Any]] = []
    @State private var items: [HistoryRow] = []
    @State private var nextCursor: String?

    @State private var selectedID: HistoryRow.ID?
    @State private var detailItem: [String: Any]?
    @State private var detailBusy = false
    @State private var showDetailSheet = false
    @State private var pageWidth: CGFloat = 1000
    @State private var copiedKey: String?

    private var wideLayout: Bool { pageWidth >= 900 }

    private var subjectButtonLabel: String {
        if let s = selectedSubject {
            return s.repo.map { "\($0.split(separator: "/").last.map(String.init) ?? $0)#\(s.number)" } ?? "#\(s.number)"
        }
        if linkFilter == "none" { return "Non liées" }
        return "Tous les sujets"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            topHeader
            if !sources.isEmpty && status != "ok" {
                let bad = sources.filter { ($0["status"] as? String) != "ok" }
                    .map { "\($0["id"] as? String ?? "?") : \($0["status"] as? String ?? "erreur")" }
                    .joined(separator: ", ")
                FailureNote(message: "Lecture partielle (\(bad)). Les autres sources restent affichées.", retry: { reload(append: false) })
            }
            if let loadError {
                FailureNote(message: loadError, retry: { reload(append: false) })
            }
            filterBar
            summaryLine
            HistoryRelationsCard(
                layer: layer,
                edges: edges,
                selectedEdge: selectedEdge,
                selectedNode: selectedNode,
                onSelectLayer: { newLayer in
                    layer = newLayer
                    selectedEdge = nil
                    selectedNode = nil
                    reload(append: false)
                },
                onSelectEdge: { from, to in
                    if selectedEdge?.from == from && selectedEdge?.to == to {
                        selectedEdge = nil
                    } else {
                        selectedEdge = (from, to)
                        selectedNode = nil
                        if kind != layer {
                            suppressKindReset = true
                            kind = layer
                        }
                    }
                    reload(append: false)
                },
                onSelectNode: { side, key in
                    if selectedNode?.side == side && selectedNode?.key == key {
                        selectedNode = nil
                    } else {
                        selectedNode = (side, key)
                        selectedEdge = nil
                        if kind != layer {
                            suppressKindReset = true
                            kind = layer
                        }
                    }
                    reload(append: false)
                },
                onClearSelection: {
                    selectedEdge = nil
                    selectedNode = nil
                    if kind != "all" {
                        suppressKindReset = true
                        kind = "all"
                    }
                    reload(append: false)
                }
            )
            tableAndDetail
        }
        .padding(Layout.pagePadding)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(GeometryReader { geo in
            Color.clear
                .onAppear { pageWidth = geo.size.width }
                .onChange(of: geo.size.width) { _, newValue in pageWidth = newValue }
        })
        .onAppear {
            if items.isEmpty && !busy { reload(append: false) }
        }
        .onChange(of: selectedID) { _, newID in
            guard let newID else { detailItem = nil; return }
            loadDetail(newID)
            if !wideLayout { showDetailSheet = true }
        }
        .sheet(isPresented: $showDetailSheet) {
            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    Text("Détail").font(.headline)
                    Spacer()
                    Button("Fermer") { showDetailSheet = false }
                }
                detailContent
            }
            .padding(20)
            .frame(minWidth: 420, minHeight: 380)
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
            Button("Actualiser") { reload(append: false) }
                .disabled(busy || !app.stateReady)
        }
    }

    private var filterBar: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                Picker("Type", selection: $kind) {
                    Text("Tout").tag("all")
                    Text("Revues").tag("reviews")
                    Text("Délégations").tag("delegations")
                    Text("Demandes").tag("requests")
                    Text("Chaînes").tag("chains")
                    Text("Substitutions").tag("substitutions")
                }
                .pickerStyle(.segmented)
                .onChange(of: kind) { _, newKind in
                    if suppressKindReset {
                        suppressKindReset = false
                        return
                    }
                    if ["reviews", "requests", "chains", "substitutions"].contains(newKind) {
                        layer = newKind
                    }
                    selectedEdge = nil
                    selectedNode = nil
                    reload(append: false)
                }
                .accessibilityLabel("Filtrer par type d'événement")

                Spacer(minLength: 8)

                Button {
                    showSubjectPopover.toggle()
                } label: {
                    Label(subjectButtonLabel, systemImage: "line.3.horizontal.decrease.circle")
                }
                .popover(isPresented: $showSubjectPopover, arrowEdge: .bottom) {
                    subjectPopover
                }
                .accessibilityLabel("Filtrer par issue ou PR")

                Picker("Période", selection: $days) {
                    Text("Tout").tag(0)
                    Text("7 j").tag(7)
                    Text("30 j").tag(30)
                    Text("90 j").tag(90)
                }
                .frame(width: 112)
                .onChange(of: days) { _, _ in reload(append: false) }
                .accessibilityLabel("Filtrer par période")
            }

            HStack(spacing: 8) {
                TextField("Rechercher (numéro, request_key, harness, motif)…", text: $searchText)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit { reload(append: false) }
                Button("Filtrer") { reload(append: false) }
                    .disabled(busy)
                if selectedSubject != nil || linkFilter != "all" || !searchText.isEmpty || selectedEdge != nil || selectedNode != nil {
                    Button("Réinitialiser") {
                        selectedSubject = nil
                        linkFilter = "all"
                        searchText = ""
                        selectedEdge = nil
                        selectedNode = nil
                        kind = "all"
                        reload(append: false)
                    }
                    .buttonStyle(.borderless)
                    .font(.caption)
                }
            }
        }
    }

    private var summaryLine: some View {
        let matched = totals["matched"] ?? 0
        let reviews = totals["reviews"] ?? 0
        let delegations = totals["delegations"] ?? 0
        let undated = totals["undated"] ?? 0
        let unknownAuth = totals["unknown_author_reviews"] ?? 0
        let inferred = totals["inferred"] ?? 0
        return HStack(spacing: 12) {
            Text("\(matched) affichés").fontWeight(.semibold)
            Text("· \(reviews) revues")
            Text("· \(delegations) délégations")
            if inferred > 0 { Text("· +\(inferred) probables").foregroundStyle(.secondary) }
            if undated > 0 { Text("· \(undated) sans date").foregroundStyle(.secondary) }
            if unknownAuth > 0 { Text("· \(unknownAuth) revues sans auteur connu").foregroundStyle(.secondary) }
            Spacer()
        }
        .font(.caption.monospacedDigit())
        .foregroundStyle(.secondary)
    }

    private var subjectPopover: some View {
        let q = subjectQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let filtered = subjects.filter { s in
            guard !q.isEmpty else { return true }
            let hay = "\(s["repo"] as? String ?? "") #\(s["number"] as? Int ?? 0) #\(s["issue"] as? Int ?? 0)".lowercased()
            return hay.contains(q)
        }
        let exact = filtered.filter { ($0["link_source"] as? String) == "exact" }
        let inferred = filtered.filter { ($0["link_source"] as? String) == "inferred" }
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
                        }
                    }.buttonStyle(.plain)

                    Divider()
                    Text("LIEN EXACT (\(exact.count))").font(.caption2.weight(.semibold)).foregroundStyle(.secondary)
                    ForEach(exact.indices, id: \.self) { idx in
                        subjectRow(exact[idx], probable: false)
                    }

                    if !inferred.isEmpty {
                        Divider()
                        // Décision opérateur 3 : liens probables repliés et comptés à part.
                        DisclosureGroup("Lien probable (\(inferred.count))", isExpanded: $showInferredSubjects) {
                            VStack(alignment: .leading, spacing: 4) {
                                ForEach(inferred.indices, id: \.self) { idx in
                                    subjectRow(inferred[idx], probable: true)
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
                            Text("\(totals["unlinked"] ?? 0)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                        }
                    }.buttonStyle(.plain)
                }
            }
            .frame(maxHeight: 320)
        }
        .padding(14)
        .frame(width: 340)
    }

    private func subjectRow(_ s: [String: Any], probable: Bool) -> some View {
        let repo = s["repo"] as? String
        let number = s["number"] as? Int ?? 0
        let issue = s["issue"] as? Int
        let counts = s["counts"] as? [String: Int] ?? [:]
        let rev = counts["reviews"] ?? 0
        let exDel = counts["exact_delegations"] ?? 0
        let infDel = counts["inferred_delegations"] ?? 0
        let shortRepo = repo?.split(separator: "/").last.map(String.init) ?? "dépôt non précisé"
        return Button {
            selectedSubject = (repo, number)
            linkFilter = "all"
            showSubjectPopover = false
            reload(append: false)
        } label: {
            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("\(shortRepo)#\(number)" + (issue.map { $0 != number ? " · issue #\($0)" : "" } ?? ""))
                        .font(.callout)
                    HStack(spacing: 6) {
                        if rev > 0 { Text("\(rev) rev.") }
                        if exDel > 0 { Text("\(exDel) dél.") }
                        if infDel > 0 { Text("+\(infDel) prob.") }
                    }
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(.secondary)
                }
                Spacer()
                if probable {
                    StatusBadge(label: "probable", tone: .neutral, showsSymbol: false)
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
                    Table(items, selection: $selectedID) {
                        TableColumn("Date") { row in
                            Text(HistoryDisplay.formatDate(row.ts))
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(row.ts == nil ? .secondary : .primary)
                        }
                        .width(min: 112, ideal: 126)

                        TableColumn("Type") { row in
                            Text(HistoryDisplay.kindLabel(row.kind)).font(.caption)
                        }
                        .width(min: 74, ideal: 88)

                        TableColumn("Sujet") { row in
                            Text(row.subjectLabel).font(.caption.monospacedDigit()).lineLimit(1)
                        }
                        .width(min: 100, ideal: 160)

                        TableColumn("Relation") { row in
                            Text(row.relationLabel).font(.caption).lineLimit(1)
                        }
                        .width(min: 130, ideal: 190)

                        TableColumn("État") { row in
                            let info = HistoryDisplay.stateInfo(row.state, kind: row.kind)
                            StatusBadge(label: info.label, tone: info.tone)
                        }
                        .width(min: 116, ideal: 136)

                        TableColumn("Lien") { row in
                            let info = HistoryDisplay.linkLabel(row.linkSource)
                            Text(info.label)
                                .font(.caption)
                                .foregroundStyle(info.tone == .ok ? StatusTone.ok.color : .secondary)
                        }
                        .width(min: 64, ideal: 76)
                    }
                    .frame(minHeight: 240, maxHeight: .infinity)
                }

                HStack {
                    Text("\(items.count) / \(totals["matched"] ?? items.count)")
                        .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                    Spacer()
                    if nextCursor != nil {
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
                .frame(width: 330)
            }
        }
        .frame(maxHeight: .infinity)
    }

    @ViewBuilder private var detailContent: some View {
        if detailBusy {
            InlineStatus(busy: true, message: "Lecture du détail…")
        } else if let item = detailItem {
            let kindVal = item["kind"] as? String ?? ""
            let stateVal = item["state"] as? String ?? ""
            let stateInfo = HistoryDisplay.stateInfo(stateVal, kind: kindVal)
            let linkInfo = HistoryDisplay.linkLabel(item["link_source"] as? String ?? "none")
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 8) {
                    Text(HistoryDisplay.kindLabel(kindVal)).font(.headline)
                    Spacer()
                    StatusBadge(label: stateInfo.label, tone: stateInfo.tone)
                }
                detailField("Relation", "\(HistoryDisplay.harnessLabel(item["from"] as? String)) → \(HistoryDisplay.harnessLabel(item["to"] as? String))")
                if let num = item["number"] as? Int {
                    let repo = item["repo"] as? String ?? "dépôt non précisé"
                    detailField("Sujet", "\(repo)#\(num)")
                }
                detailField("Lien", "\(linkInfo.label) (\(item["link_basis"] as? String ?? "none"))")
                detailField("Date", "\(HistoryDisplay.formatDate(item["ts"] as? Double)) · \(item["ts_source"] as? String ?? "none")")
                if let rk = item["request_key"] as? String, !rk.isEmpty {
                    copyableField("Clé", value: rk)
                }
                if let tid = item["thread_id"] as? String, !tid.isEmpty {
                    copyableField("Fil", value: tid)
                }
                if let sha = item["head_sha"] as? String, !sha.isEmpty {
                    copyableField("Commit relu", value: sha)
                }
                if let match = item["merged_head_match"] as? Bool {
                    detailField("Fusion", match ? "Commit fusionné relu" : "Autre commit relu")
                }
                if let completed = item["turn_completed"] as? Bool {
                    detailField("Tour terminé", completed ? "Oui (prouvé)" : "Non")
                } else if kindVal == "delegation" {
                    detailField("Tour terminé", "Non prouvé")
                }
                if let dur = item["duration_s"] as? Double {
                    detailField("Durée", String(format: "%.1f s", dur))
                }
                if let sha = item["result_sha256"] as? String, !sha.isEmpty {
                    copyableField("Empreinte résultat", value: sha)
                    Text("SHA-256 du résultat stocké (pas un reçu signé).")
                        .font(.caption2).foregroundStyle(.secondary)
                }
                if let reason = item["reason"] as? String, !reason.isEmpty {
                    detailField("Motif", reason)
                }
                if let ov = item["override_reason"] as? String, !ov.isEmpty {
                    detailField("Contournement", ov)
                }
                if let chain = item["chain"] as? [[String: Any]], !chain.isEmpty {
                    Divider()
                    DisclosureGroup("Chaîne parent → enfant (\(chain.count))") {
                        VStack(alignment: .leading, spacing: 5) {
                            ForEach(chain.indices, id: \.self) { idx in
                                let node = chain[idx]
                                let depth = node["depth"] as? Int ?? 0
                                let absent = node["absent"] as? Bool == true
                                let selected = node["selected"] as? Bool == true
                                let indent = String(repeating: "  ", count: min(depth, 5)) + (depth > 0 ? "└ " : "")
                                let nInfo = HistoryDisplay.stateInfo(node["state"] as? String ?? "")
                                HStack(spacing: 4) {
                                    Text("\(indent)\(HistoryDisplay.harnessLabel(node["to"] as? String)) · \(absent ? "parent absent du registre" : nInfo.label)")
                                        .font(.caption.weight(selected ? .semibold : .regular))
                                        .foregroundStyle(absent ? .secondary : .primary)
                                    if selected { Text("←").font(.caption2).foregroundStyle(.secondary) }
                                }
                            }
                        }
                        .padding(.top, 4)
                    }
                    .font(.callout)
                }
            }
        } else {
            Text("Sélectionnez une ligne pour afficher ses métadonnées et sa chaîne parent → enfant.")
                .font(.callout).foregroundStyle(.secondary)
        }
    }

    private func detailField(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label).font(.caption2.weight(.semibold)).foregroundStyle(.secondary)
            Text(value).font(.caption).textSelection(.enabled)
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
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(value, forType: .string)
                    copiedKey = label
                }
                .controlSize(.mini)
            }
        }
    }

    private func reload(append: Bool) {
        guard app.stateReady, !busy else { return }
        busy = true
        loadError = nil
        var args = ["delegation-history", "--json", "--kind", kind, "--layer", layer, "--limit", "50"]
        if days > 0 { args += ["--days", String(days)] }
        if linkFilter != "all" { args += ["--link", linkFilter] }
        if let s = selectedSubject {
            if let r = s.repo, !r.isEmpty { args += ["--repo", r] }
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
            DispatchQueue.main.async {
                busy = false
                guard let result else {
                    loadError = "Impossible de lire l’historique local."
                    return
                }
                status = result["status"] as? String ?? "error"
                sources = result["sources"] as? [[String: Any]] ?? []
                totals = result["totals"] as? [String: Int] ?? [:]
                subjects = result["subjects"] as? [[String: Any]] ?? []
                edges = result["edges"] as? [[String: Any]] ?? []
                let rows = (result["items"] as? [[String: Any]] ?? []).compactMap { dict -> HistoryRow? in
                    guard let id = dict["id"] as? String else { return nil }
                    return HistoryRow(id: id, raw: dict)
                }
                items = append ? items + rows : rows
                nextCursor = result["next_cursor"] as? String
            }
        }
    }

    private func loadDetail(_ id: String) {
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
            DispatchQueue.main.async {
                detailBusy = false
                detailItem = result?["item"] as? [String: Any]
            }
        }
    }
}
