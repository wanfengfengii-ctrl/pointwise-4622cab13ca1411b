import unittest

from lab import load_example
from recall_fixture import RecallLab, cancelled_separator_refusal, listened, prepare, spaced_recall


class RecallPolicyTests(unittest.TestCase):
    def setUp(self):
        self.sample = load_example()

    def test_fixed_policy(self):
        spaced_recall(self.sample, 'fixed', designated='C', cancelled='B', kept='C')
        spaced_recall(self.sample, 'fixed', designated='B', cancelled='C', kept='B')

    def test_first_played_policy(self):
        spaced_recall(self.sample, 'first_played', cancelled='B', kept='C')
        spaced_recall(self.sample, 'first_played', cancelled='C', kept='B')

    def test_cancelled_separator_refusal(self):
        self.assertEqual(cancelled_separator_refusal(self.sample), ['H', 'C'])

    def test_first_played_without_cancellation(self):
        with RecallLab(self.sample['seats']) as lab:
            application = prepare(lab, self.sample)
            applied = lab.teacher('/spaced-recalls', application, expect=202)
            self.assertTrue(applied['installed'])
            lab.control('A', hold_play=False)
            lab.step('A')
            self.assertEqual(listened(lab), ['H', 'B', 'RPT', 'C'])
            lab.teacher('/collect', {})
            done = lab.teacher('/spaced-recalls', query={'recall_id': 'RPT'})
            self.assertEqual(done['status'], 'played')
            self.assertEqual(done['separator_request_id'], 'B')
            sealed = lab.seal()
            self.assertEqual(
                [play['request_id'] for play in sealed['seats']['A']['played']],
                ['H', 'B', 'RPT', 'C'],
            )
            self.assertEqual(sealed['seats']['A']['covered'], ['M1', 'M2', 'M3'])

    def test_restart_preserves_installed_recall(self):
        with RecallLab(self.sample['seats']) as lab:
            application = prepare(lab, self.sample)
            self.assertTrue(lab.teacher('/spaced-recalls', application, expect=202)['installed'])
            lab.restart()
            self.assertEqual(lab.cancel('B')['status'], 'cancelled')
            protected = lab.teacher('/cancel', {'request_id': 'C'}, expect=409)
            self.assertEqual(protected['error'], 'separator_protected')
            continued = lab.teacher('/spaced-recalls', application, expect=202)
            self.assertTrue(continued['installed'])
            lab.control('A', hold_play=False)
            lab.step('A')
            self.assertEqual(listened(lab), ['H', 'C', 'RPT'])

    def test_policy_effective_before_install_reply_verified(self):
        with RecallLab(self.sample['seats']) as lab:
            application = prepare(lab, self.sample)
            with lab.lose_device_replies():
                view = lab.teacher('/spaced-recalls', application, expect=202)
            self.assertFalse(view['installed'])
            self.assertEqual(lab.cancel('B')['status'], 'cancelled')
            protected = lab.teacher('/cancel', {'request_id': 'C'}, expect=409)
            self.assertEqual(protected['error'], 'separator_protected')
            continued = lab.teacher('/spaced-recalls', application, expect=202)
            self.assertTrue(continued['installed'])
            self.assertEqual(continued['policy'], 'first_played')

    def test_install_waits_for_anchor_receipt(self):
        with RecallLab(self.sample['seats']) as lab:
            for card in (*self.sample['materials'], self.sample['later_material']):
                lab.register(card)
            lab.freeze({'edition_id': 'R1', 'seats': {'A': ['M1', 'M2', 'M3'], 'B': ['C1', 'C2']}})
            lab.control('A', hold_reply=True)
            self.assertEqual(lab.send('H', 'M1')['status'], 'pending')
            lab.control('A', hold_play=True)
            lab.send('B', 'M2')
            lab.send('C', 'M3')
            application = {
                'recall_id': 'RPT', 'edition_id': 'R1', 'seat': 'A',
                'anchor_request_id': 'H', 'separator_request_ids': ['B', 'C'],
            }
            view = lab.teacher('/spaced-recalls', application, expect=202)
            self.assertFalse(view['installed'])
            self.assertIsNone(view['receipts']['anchor'])
            queried = lab.teacher('/spaced-recalls', query={'recall_id': 'RPT'}, expect=202)
            self.assertFalse(queried['installed'])
            lab.device('/release-report', {'request_id': 'H'})
            lab.teacher('/collect', {})
            continued = lab.teacher('/spaced-recalls', application, expect=202)
            self.assertTrue(continued['installed'])
            self.assertEqual(continued['receipts']['anchor']['request_id'], 'H')

    def test_install_waits_for_enqueued_separators(self):
        with RecallLab(self.sample['seats']) as lab:
            for card in (*self.sample['materials'], self.sample['later_material']):
                lab.register(card)
            lab.freeze({'edition_id': 'R1', 'seats': {'A': ['M1', 'M2', 'M3'], 'B': ['C1', 'C2']}})
            self.assertEqual(lab.send('H', 'M1')['status'], 'played')
            lab.control('A', hold_ingress=True)
            lab.send('B', 'M2')
            lab.send('C', 'M3')
            application = {
                'recall_id': 'RPT', 'edition_id': 'R1', 'seat': 'A',
                'anchor_request_id': 'H', 'separator_request_ids': ['B', 'C'],
            }
            view = lab.teacher('/spaced-recalls', application, expect=202)
            self.assertFalse(view['installed'])
            lab.control('A', hold_ingress=False, hold_play=True)
            lab.step('A')
            continued = lab.teacher('/spaced-recalls', application, expect=202)
            self.assertTrue(continued['installed'])
            lab.control('A', hold_play=False)
            lab.step('A')
            self.assertEqual(listened(lab), ['H', 'B', 'RPT', 'C'])

    def test_non_roster_same_text_is_not_separator(self):
        with RecallLab(self.sample['seats']) as lab:
            for card in (*self.sample['materials'], self.sample['later_material']):
                lab.register(card)
            lab.freeze({'edition_id': 'R1', 'seats': {'A': ['M1', 'M2', 'M3'], 'B': ['C1', 'C2']}})
            self.assertEqual(lab.send('H', 'M1')['status'], 'played')
            lab.control('A', hold_play=True)
            lab.send('D', 'M2')
            lab.send('B', 'M2')
            lab.send('C', 'M3')
            application = {
                'recall_id': 'RPT', 'edition_id': 'R1', 'seat': 'A',
                'anchor_request_id': 'H', 'separator_request_ids': ['B', 'C'],
            }
            self.assertTrue(lab.teacher('/spaced-recalls', application, expect=202)['installed'])
            lab.control('A', hold_play=False)
            lab.step('A')
            self.assertEqual(listened(lab), ['H', 'D', 'B', 'RPT', 'C'])


class RecallValidationTests(unittest.TestCase):
    def setUp(self):
        self.sample = load_example()
        self.lab = self.enterContext(RecallLab(self.sample['seats']))
        self.application = prepare(self.lab, self.sample)

    def post(self, body, expect=202):
        return self.lab.teacher('/spaced-recalls', body, expect=expect)

    def test_invalid_fields(self):
        base = self.application
        bad_bodies = [
            {**base, 'recall_id': ' '},
            {**base, 'separator_request_ids': ['B']},
            {**base, 'separator_request_ids': ['B', 'B']},
            {**base, 'separator_request_ids': ['H', 'C']},
            {**base, 'separator_request_ids': ['B', 7]},
            {**base, 'policy': 'sometimes'},
            {**base, 'policy': 'fixed'},
            {**base, 'policy': 'first_played', 'separator_request_id': 'B'},
            {**base, 'separator_request_id': 'H'},
        ]
        for body in bad_bodies:
            with self.subTest(body=body):
                self.assertEqual(self.post(body, expect=400)['error'], 'invalid_input')

    def test_unknown_references(self):
        base = self.application
        self.assertEqual(self.post({**base, 'edition_id': 'RX'}, expect=404)['error'],
                         'edition_not_found')
        self.assertEqual(self.post({**base, 'anchor_request_id': 'X'}, expect=404)['error'],
                         'exercise_not_found')
        self.assertEqual(self.post({**base, 'separator_request_ids': ['B', 'X']}, expect=404)['error'],
                         'exercise_not_found')
        self.assertEqual(
            self.lab.teacher('/spaced-recalls', query={'recall_id': 'absent'}, expect=404)['error'],
            'recall_not_found',
        )

    def test_conflicts(self):
        self.assertTrue(self.post(self.application)['installed'])
        self.assertEqual(self.post({**self.application, 'seat': 'B'}, expect=409)['error'],
                         'recall_conflict')
        self.assertEqual(
            self.post({**self.application, 'separator_request_ids': ['C', 'B']}, expect=409)['error'],
            'recall_conflict',
        )
        second = {**self.application, 'recall_id': 'RP2'}
        self.assertEqual(self.post(second, expect=409)['error'], 'recall_conflict')
        self.assertEqual(self.lab.send('RPT', 'M1', expect=409)['error'], 'request_conflict')
        self.lab.send('X1', 'M1')
        taken = {**self.application, 'recall_id': 'X1'}
        self.assertEqual(self.post(taken, expect=409)['error'], 'recall_conflict')

    def test_designation_implies_fixed_policy(self):
        applied = self.post({**self.application, 'separator_request_id': 'C'})
        self.assertEqual(applied['policy'], 'fixed')
        self.assertEqual(applied['separator_request_id'], 'C')
        self.assertEqual(self.lab.cancel('B')['status'], 'cancelled')
        protected = self.lab.teacher('/cancel', {'request_id': 'C'}, expect=409)
        self.assertEqual(protected['error'], 'separator_protected')

    def test_same_text_separator_ineligible(self):
        self.lab.register({'phrase_id': 'M4', 'language': '普通话', 'segment': 4, 'text': '早安'})
        self.lab.freeze({'edition_id': 'R9', 'seats': {'A': ['M1', 'M4', 'M2']}})
        self.lab.control('A', hold_play=False)
        self.assertEqual(self.lab.send('H9', 'M1', edition_id='R9')['status'], 'played')
        self.lab.control('A', hold_play=True)
        self.lab.send('X', 'M4', edition_id='R9')
        self.lab.send('Y', 'M2', edition_id='R9')
        body = {
            'recall_id': 'RP9', 'edition_id': 'R9', 'seat': 'A',
            'anchor_request_id': 'H9', 'separator_request_ids': ['X', 'Y'],
        }
        self.assertEqual(self.post(body, expect=409)['error'], 'recall_ineligible')

    def test_refusal_frees_seat_slot(self):
        self.assertEqual(self.lab.cancel('B')['status'], 'cancelled')
        self.assertEqual(self.post(self.application, expect=409)['error'], 'recall_ineligible')
        self.assertEqual(
            self.lab.teacher('/spaced-recalls', query={'recall_id': 'RPT'}, expect=409)['error'],
            'recall_ineligible',
        )
        self.lab.send('D', 'M2')
        second = {**self.application, 'recall_id': 'RP2', 'separator_request_ids': ['C', 'D']}
        self.assertTrue(self.post(second)['installed'])
        self.lab.control('A', hold_play=False)
        self.lab.step('A')
        self.assertEqual(listened(self.lab), ['H', 'C', 'RP2', 'D'])
        self.lab.teacher('/collect', {})
        sealed = self.lab.seal()
        self.assertEqual(sealed['status'], 'sealed')
        self.assertEqual([recap['recall_id'] for recap in sealed['spaced_recalls']], ['RP2'])
        self.assertEqual(sealed['seats']['A']['covered'], ['M1', 'M2', 'M3'])


if __name__ == '__main__':
    unittest.main()
