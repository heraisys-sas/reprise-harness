import SwiftUI

// « Parler à Reprise » (#314 L1), after docs/design/apple-intelligence-mockup.html:
// one banner, voice row, transcript, context gauge, editable card with routing,
// byte gauge, capabilities footer, confirmation overlay.

struct ComposerView: View {
    @Bindable var model: RequestComposerModel
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider().opacity(0.5)
            VStack(alignment: .leading, spacing: 12) {
                if let issue = model.issue, ![.confirming, .depositing].contains(model.phase) { IssueBanner(issue: issue, model: model) }
                if case .deposited(let id) = model.phase {
                    DepositedView(id: id, project: model.project)
                } else {
                    voiceRow
                    transcriptArea
                    if model.phase.hasTranscript || model.listeningNow { ContextGauge(tokens: model.tokens, limit: model.contextLimit) }
                    if [.card, .confirming, .depositing].contains(model.phase), !model.plainMode { CardEditor(model: model) }
                }
            }
            .padding(.horizontal, 16).padding(.vertical, 14)
            Divider().opacity(0.5)
            footer
        }
        .frame(width: 560)
        .overlay { if [.confirming, .depositing].contains(model.phase) { ConfirmOverlay(model: model) } }
        .glassEffect(.regular, in: .rect(cornerRadius: Layout.cardRadius))
        .overlay(RoundedRectangle(cornerRadius: Layout.cardRadius).strokeBorder(.primary.opacity(0.08)))
        .task { await model.refreshCapabilities() }
        .onExitCommand { model.close() }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Parler à Reprise")
    }

    private var header: some View {
        HStack(spacing: 10) {
            Image(systemName: "waveform").foregroundStyle(.secondary).accessibilityHidden(true)
            Text("Parler à Reprise").font(.headline)
            Spacer()
            if !model.projects.isEmpty {
                Picker("Projet cible", selection: $model.project) {
                    Text("Aucun projet").tag("")
                    ForEach(model.projects, id: \.self) { Text($0).tag($0) }
                }
                .labelsHidden().fixedSize().controlSize(.small)
                .accessibilityLabel("Projet cible")
            }
            Button { model.close() } label: { Image(systemName: "xmark").font(.caption.weight(.semibold)) }
                .buttonStyle(.borderless).help("Fermer (Échap) · brouillon conservé")
                .accessibilityLabel("Fermer, le brouillon est conservé")
        }
        .padding(.horizontal, 14).padding(.vertical, 11)
    }

    private var voiceRow: some View {
        HStack(spacing: 12) {
            micButton
            Group {
                if reduceMotion { LevelMeter(level: model.levels.last ?? 0) } else { Waveform(levels: model.levels, active: model.listeningNow) }
            }
            .frame(height: 36).frame(maxWidth: .infinity)
            .accessibilityHidden(true)
            Clock(start: model.listeningNow ? model.startedAt : nil)
        }
    }

    @ViewBuilder private var micButton: some View {
        let button = Button { model.toggleDictation() } label: {
            Image(systemName: model.listeningNow ? "stop.fill" : "mic.fill")
                .font(.system(size: 17, weight: .semibold))
                .frame(width: 44, height: 44)
                .foregroundStyle(model.listeningNow ? Color.white : Color.primary)
                .background(model.listeningNow ? Color.accentColor : Color.primary.opacity(0.07), in: Circle())
        }
        .buttonStyle(.plain)
        .disabled(![.idle, .listening, .transcribed].contains(model.phase))
        .help(model.listeningNow ? "Terminer (Espace)" : "Commencer la dictée (Espace)")
        .accessibilityLabel(model.listeningNow ? "Terminer la dictée" : "Commencer la dictée")
        // Space only while no editor is on screen, so typing is never stolen.
        if [.idle, .listening].contains(model.phase) { button.keyboardShortcut(.space, modifiers: []) } else { button }
    }

    @ViewBuilder private var transcriptArea: some View {
        if model.phase == .listening || model.phase == .idle {
            ScrollView {
                Group {
                    if model.finalText.isEmpty && model.volatileText.isEmpty {
                        Text(model.phase == .idle ? "Appuyez sur Espace et parlez. Le texte en gris est provisoire." : "J’écoute…")
                            .foregroundStyle(.secondary)
                    } else {
                        Text("\(Text(model.finalText).foregroundStyle(.primary))\(Text(model.volatileText).foregroundStyle(.secondary))")
                    }
                }
                .font(.body).frame(maxWidth: .infinity, alignment: .leading)
                .animation(reduceMotion ? nil : .easeOut(duration: 0.12), value: model.finalText)
            }
            .defaultScrollAnchor(.bottom)
            .frame(minHeight: 84, maxHeight: 150)
            .padding(10)
            .background(.background.opacity(0.5), in: RoundedRectangle(cornerRadius: Layout.insetRadius))
            .overlay(RoundedRectangle(cornerRadius: Layout.insetRadius).strokeBorder(.primary.opacity(0.08)))
            // Only finalized text is exposed: volatile words are never read out.
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Transcription")
            .accessibilityValue(model.finalText.isEmpty ? "vide" : model.finalText)
        } else {
            VStack(alignment: .leading, spacing: 6) {
                TextEditor(text: $model.transcript)
                    .font(.body).scrollContentBackground(.hidden)
                    .frame(minHeight: 84, maxHeight: model.phase == .card ? 90 : 150)
                    .padding(6)
                    .background(.background.opacity(0.5), in: RoundedRectangle(cornerRadius: Layout.insetRadius))
                    .overlay(RoundedRectangle(cornerRadius: Layout.insetRadius).strokeBorder(.primary.opacity(0.08)))
                    .accessibilityLabel("Transcription modifiable")
                if model.structuredTail && model.phase == .card {
                    Label("Seule la fin de la transcription a été structurée ; le texte complet reste ici.", systemImage: "scissors")
                        .font(.caption).foregroundStyle(.orange)
                }
            }
        }
    }

    private var footer: some View {
        HStack(spacing: 8) {
            HStack(spacing: 4) {
                StatusBadge(label: model.modelState.label, tone: model.modelState == .ready ? .ok : .attention, context: "Apple sur ce Mac")
                StatusBadge(label: model.dictationState.label, tone: model.dictationState.tone, context: "Apple sur ce Mac")
            }
            Spacer()
            actions
        }
        .padding(.horizontal, 14).padding(.vertical, 10)
    }

    @ViewBuilder private var actions: some View {
        switch model.phase {
        case .transcribed:
            Button("Déposer le texte seul") { model.preparePlainDeposit() }
                .disabled(model.transcript.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            Button("Structurer") { model.structure() }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.return, modifiers: .command)
                .disabled(model.transcript.isEmpty || model.modelState != .ready)
        case .structuring:
            ProgressView().controlSize(.small)
            Text("Structuration locale…").font(.callout).foregroundStyle(.secondary)
        case .card:
            Button("Restructurer") { model.structure() }
            Button("Déposer…") { model.confirm() }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.return, modifiers: .command)
        default:
            EmptyView()
        }
    }
}

struct IssueBanner: View {
    var issue: ComposerIssue
    var model: RequestComposerModel
    private var tone: StatusTone {
        switch issue.tone { case .problem: .problem; case .attention: .attention; case .neutral: .neutral }
    }
    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Image(systemName: tone.symbol).foregroundStyle(tone.color).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 6) {
                Text(issue.title).font(.callout.weight(.semibold))
                if case .dictationAsset = issue, let progress = model.installProgress {
                    ProgressView(value: progress).accessibilityLabel("Téléchargement de la dictée française")
                }
                if !issue.actions.isEmpty {
                    HStack(spacing: 6) { ForEach(issue.actions, id: \.self) { action in button(action) } }
                        .controlSize(.small)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(10)
        .background(tone.color.opacity(0.12), in: RoundedRectangle(cornerRadius: Layout.insetRadius))
        .accessibilityElement(children: .contain)
        .accessibilityAddTraits(.isStaticText)
    }

    @ViewBuilder private func button(_ action: ComposerIssue.Action) -> some View {
        switch action {
        case .openPrivacy: Button("Ouvrir Réglages › Confidentialité") { model.openPrivacySettings() }
        case .typeInstead: Button("Écrire la demande") { model.typeInstead() }
        case .installDictation: Button("Télécharger") { model.installDictation() }.disabled(model.installProgress != nil)
        case .plainDeposit: Button("Déposer le texte seul") { model.preparePlainDeposit() }
        case .retry: Button("Réessayer") { model.phase == .confirming ? model.deposit() : model.structure() }
        case .structureTail: Button("Structurer la fin") { model.structure(tail: true) }
        case .edit: Button("Modifier") { model.issue = nil; if model.phase == .confirming { model.backToEdit() } }
        }
    }
}

struct CardEditor: View {
    @Bindable var model: RequestComposerModel
    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            CardField(label: "Titre", proposed: model.card.proposed.contains(.title)) {
                TextField("Titre", text: $model.card.title).onChange(of: model.card.title) { model.edited(.title) }
            }
            CardField(label: "Objectif", proposed: model.card.proposed.contains(.goal)) {
                TextField("Objectif", text: $model.card.goal, axis: .vertical).lineLimit(1...3)
                    .onChange(of: model.card.goal) { model.edited(.goal) }
            }
            ListField(label: "Critères", items: $model.card.criteria, limit: 5, proposed: model.card.proposed.contains(.criteria)) { model.edited(.criteria) }
            ListField(label: "Contraintes", items: $model.card.constraints, limit: 5, proposed: model.card.proposed.contains(.constraints)) { model.edited(.constraints) }
            ListField(label: "Questions", items: $model.card.questions, limit: 3, proposed: model.card.proposed.contains(.questions), empty: "Aucune : la demande suffit.") { model.edited(.questions) }
            RoutingRow(model: model).padding(.top, 8)
            ByteGauge(bytes: model.depositBytes).padding(.top, 6)
        }
        .textFieldStyle(.plain)
        .padding(12)
        .background(.background.opacity(0.6), in: RoundedRectangle(cornerRadius: Layout.insetRadius))
        .overlay(RoundedRectangle(cornerRadius: Layout.insetRadius).strokeBorder(.primary.opacity(0.08)))
    }
}

/// A field proposed by the model keeps an accent edge until edited.
struct CardField<Content: View>: View {
    var label: String
    var proposed: Bool
    @ViewBuilder var content: Content
    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(label).font(.caption).foregroundStyle(.secondary).frame(width: 84, alignment: .leading)
            content
                .padding(.leading, 6).padding(.vertical, 3)
                .overlay(alignment: .leading) {
                    if proposed { Rectangle().fill(Color.accentColor.opacity(0.55)).frame(width: 2) }
                }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(label + (proposed ? ", proposé" : ""))
    }
}

struct ListField: View {
    var label: String
    @Binding var items: [String]
    var limit: Int
    var proposed: Bool
    var empty: String = "Aucun"
    var onEdit: () -> Void
    var body: some View {
        CardField(label: label, proposed: proposed) {
            VStack(alignment: .leading, spacing: 3) {
                if items.isEmpty { Text(empty).font(.callout).foregroundStyle(.secondary) }
                ForEach(items.indices, id: \.self) { index in
                    HStack(spacing: 4) {
                        Text("•").foregroundStyle(.secondary).accessibilityHidden(true)
                        TextField(label, text: Binding(get: { items.indices.contains(index) ? items[index] : "" },
                                                       set: { if items.indices.contains(index) { items[index] = $0; onEdit() } }))
                        Button { items.remove(at: index); onEdit() } label: { Image(systemName: "minus.circle") }
                            .buttonStyle(.borderless).foregroundStyle(.secondary).accessibilityLabel("Retirer")
                    }
                }
                if items.count < limit {
                    Button("Ajouter") { items.append(""); onEdit() }.buttonStyle(.borderless).font(.caption)
                }
            }
        }
    }
}

struct RoleChip: View {
    var role: RepriseRole
    var strong: Bool
    var body: some View {
        Label(role.label, systemImage: role.symbol)
            .font(.caption.weight(strong ? .semibold : .regular))
            .foregroundStyle(strong ? Color.accentColor : Color.primary)
            .padding(.horizontal, 8).padding(.vertical, 3)
            .background(strong ? Color.accentColor.opacity(0.14) : Color.clear, in: RoundedRectangle(cornerRadius: 6))
            .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(strong ? Color.clear : Color.primary.opacity(0.12)))
    }
}

/// Rule first, model second; the only confidence shown is their agreement.
struct RoutingRow: View {
    @Bindable var model: RequestComposerModel
    private var decision: RoutingDecision { model.decision }
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Divider().opacity(0.5)
            HStack(spacing: 6) {
                if let role = decision.role, role != .refus {
                    RoleChip(role: role, strong: true)
                        .accessibilityLabel("Rôle proposé : \(role.label), \(decision.sourceLabel)")
                } else {
                    StatusBadge(label: "Refus · choisissez un rôle", tone: .attention, context: "Aiguillage")
                }
                if let alternative = decision.alternative, alternative != .refus {
                    Button { model.choose(alternative) } label: { RoleChip(role: alternative, strong: false) }
                        .buttonStyle(.plain).accessibilityLabel("Choisir plutôt \(alternative.label)")
                }
                Menu("Autre rôle…") {
                    ForEach(Array(RepriseRole.assignable.enumerated()), id: \.element) { index, role in
                        Button(role.label) { model.choose(role) }
                            .keyboardShortcut(KeyEquivalent(Character(String(index + 1))), modifiers: .command)
                    }
                }
                .menuStyle(.borderlessButton).fixedSize().font(.caption)
                Spacer(minLength: 0)
                agreementBadge
            }
            Text(([decision.sourceLabel] + [decision.reason].compactMap { $0 }).joined(separator: " · "))
                .font(.caption).foregroundStyle(.secondary).lineLimit(2)
        }
    }

    @ViewBuilder private var agreementBadge: some View {
        switch decision.agreement {
        case .agree: StatusBadge(label: "Règle et modèle d’accord", tone: .ok, context: "Aiguillage")
        case .modelOnly: StatusBadge(label: "Modèle seul", tone: .neutral, context: "Aiguillage")
        case .ruleOnly: StatusBadge(label: "Règle seule", tone: .neutral, context: "Aiguillage")
        case .disagree:
            StatusBadge(label: "Désaccord : règle → \(decision.rule?.role.label ?? "?"), modèle → \(decision.modelRole?.label ?? "?")", tone: .attention, context: "Aiguillage")
        case .none: EmptyView()
        }
    }
}

struct ContextGauge: View {
    var tokens: TokenEstimate?
    var limit: Int
    var body: some View {
        let used = tokens?.count ?? 0
        let zone = gaugeZone(used, of: limit)
        let color: Color = zone == .comfortable ? .green : (zone == .tight ? .orange : .red)
        let text = tokens.map { ($0.exact ? "" : "≈ ") + grouped($0.count) } ?? "…"
        HStack(spacing: 8) {
            Text("Contexte du modèle local").foregroundStyle(.secondary)
            ProgressView(value: min(1, Double(used) / Double(max(limit, 1)))).tint(color)
            Text("\(text) / \(grouped(limit))").monospacedDigit().foregroundStyle(zone == .over ? .red : .secondary)
        }
        .font(.caption)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Contexte du modèle local")
        .accessibilityValue("\(text) sur \(grouped(limit)) tokens")
    }
}

struct ByteGauge: View {
    var bytes: Int
    var body: some View {
        let over = bytes > RequestCard.maxBytes
        HStack(spacing: 8) {
            Text("Taille déposée").foregroundStyle(.secondary)
            ProgressView(value: min(1, Double(bytes) / Double(RequestCard.maxBytes))).tint(over ? .red : .accentColor)
            Text("\(grouped(bytes)) / 1 024 octets").monospacedDigit().foregroundStyle(over ? .red : .secondary)
        }
        .font(.caption)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Taille déposée")
        .accessibilityValue("\(bytes) sur 1024 octets" + (over ? ", trop long" : ""))
    }
}

struct Waveform: View {
    var levels: [Float]
    var active: Bool
    var body: some View {
        Canvas { context, size in
            let count = levels.count
            let gap: CGFloat = 3
            let width = max(2, (size.width - gap * CGFloat(count - 1)) / CGFloat(count))
            for (index, level) in levels.enumerated() {
                let height = max(4, CGFloat(level) * size.height)
                let rect = CGRect(x: CGFloat(index) * (width + gap), y: (size.height - height) / 2, width: width, height: height)
                context.fill(Path(roundedRect: rect, cornerRadius: width / 2),
                             with: .color(active ? Color.accentColor.opacity(0.85) : Color.secondary.opacity(0.35)))
            }
        }
        .animation(.linear(duration: 0.09), value: levels)
    }
}

struct LevelMeter: View {
    var level: Float
    var body: some View {
        ProgressView(value: Double(level)).frame(maxHeight: .infinity)
    }
}

struct Clock: View {
    var start: Date?
    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { context in
            let seconds = start.map { Int(context.date.timeIntervalSince($0)) } ?? 0
            Text(String(format: "%d:%02d", seconds / 60, seconds % 60))
                .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
        }
        .accessibilityLabel("Durée")
    }
}

struct ConfirmOverlay: View {
    @Bindable var model: RequestComposerModel
    var body: some View {
        ZStack {
            Rectangle().fill(.background.opacity(0.55))
            VStack(alignment: .leading, spacing: 8) {
                Text("Déposer dans l’inbox" + (model.project.isEmpty ? " ?" : " de \(model.project) ?")).font(.headline)
                Text("Aucune délégation n’est lancée. Vous choisirez plus tard qui la traite.")
                    .font(.callout).foregroundStyle(.secondary)
                if let role = model.decision.role, role != .refus {
                    Text("[\(role.label) · \(model.decision.sourceLabel)]").font(.caption.monospaced()).foregroundStyle(.secondary)
                }
                ScrollView {
                    Text(model.depositText).font(.caption.monospaced()).frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
                }
                .frame(maxHeight: 150).padding(10)
                .background(.background.opacity(0.7), in: RoundedRectangle(cornerRadius: Layout.insetRadius))
                .overlay(RoundedRectangle(cornerRadius: Layout.insetRadius).strokeBorder(.primary.opacity(0.08)))
                // Plain deposit: the rule verdict stays visible and a refusal needs a role.
                if model.plainMode, model.decision.rule != nil { RoutingRow(model: model) }
                ByteGauge(bytes: model.depositBytes)
                if let issue = model.issue { IssueBanner(issue: issue, model: model) }
                HStack {
                    Spacer()
                    Button("Modifier") { model.issue = nil; model.backToEdit() }
                    Button {
                        model.deposit()
                    } label: {
                        if model.phase == .depositing { ProgressView().controlSize(.small) } else { Text("Déposer") }
                    }
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.return, modifiers: .command)
                    .disabled(model.phase == .depositing || !model.canDeposit || (model.issue != nil && model.issue != .writeUncertain))
                }
            }
            .padding(16)
            .frame(width: 440)
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: Layout.cardRadius))
            .shadow(radius: 18, y: 8)
            .accessibilityElement(children: .contain)
            .accessibilityAddTraits(.isModal)
        }
    }
}

struct DepositedView: View {
    var id: String
    var project: String
    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "checkmark.circle.fill").font(.title2).foregroundStyle(.green).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text("Déposé dans l’inbox").font(.headline)
                Text([String(id.prefix(4)) + "…", project, "aucune délégation lancée"].filter { !$0.isEmpty }.joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        .frame(maxWidth: .infinity).padding(.vertical, 24)
        .accessibilityElement(children: .combine)
    }
}
