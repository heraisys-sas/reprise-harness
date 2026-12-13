"""#336 V1.1 : libellés de « À trancher » et de « Résoudre » (lecture des sources Swift)."""
from pathlib import Path
import unittest

SWIFT = Path(__file__).resolve().parents[1] / 'swift'


class ToDecideLabelsTests(unittest.TestCase):
    def setUp(self):
        self.dashboard = (SWIFT / 'Dashboard.swift').read_text(encoding='utf-8')
        self.native = (SWIFT / 'Native.swift').read_text(encoding='utf-8')

    def test_themes_replace_the_policy_line(self):
        self.assertNotIn('règles de politique sans source', self.dashboard)
        for label in ('Je confirme ces principes', 'Voir le détail', '"--theme", key, "--decision", "confirm_theme"'):
            self.assertIn(label, self.dashboard)
        self.assertIn('static let shown: Set<DecisionKind> = [.sansSource, .vousDepot]', self.dashboard)
        self.assertIn('decisionItems.count + decisionThemes.count', self.dashboard)
        self.assertIn('case "overview": return app.provenanceLoaded ? app.toDecideCount : nil', self.dashboard)

    def test_vous_depot_two_columns_and_gestures(self):
        for label in ('Vous avez dit', 'Le dépôt dit', 'Garder ma décision', 'Garder le dépôt', 'Plus tard',
                      'Citation à confirmer.', 'decide("keep_decision")', 'decide("keep_repo")'):
            self.assertIn(label, self.dashboard)

    def test_health_resolve_labels(self):
        for label in ('Button("Résoudre")', 'Button("Ouvrir")', 'Button("Démarrer")', 'Button("Annuler", role: .cancel)',
                      'Échec du démarrage.', 'Créer la tâche', 'Copier la tâche',
                      'Signatures de journaux : en attente d’activité.'):
            self.assertIn(label, self.dashboard)
        self.assertIn('"health-task", "--id", id', self.native)
        self.assertIn('let healthCount = self.healthIssueCount', self.native)
        self.assertIn('healthIssues.map { $0.label }', self.dashboard)

    def test_main_view_labels_stay_short(self):
        # Principes de #336 : 12 mots au plus, ni numéro d'issue ni nom de daemon.
        for label in ('Je confirme ces principes', 'Signatures de journaux : en attente d’activité.',
                      'Socket Quick Apply arrêté', 'Démarrer le socket Quick Apply ?'):
            self.assertLessEqual(len(label.split()), 12)
            self.assertNotIn('#', label)


if __name__ == '__main__':
    unittest.main()
