"""Contract tests for the framework-free scoring rules (stdlib unittest)."""

from dataclasses import FrozenInstanceError, fields, replace
from decimal import Decimal
import unittest

from backend.app.rules import RulesConfig, interview_gate, jd_gate, readiness


class RulesConfigTests(unittest.TestCase):
    def test_defaults_and_frozen(self):
        cfg = RulesConfig()
        self.assertEqual(
            [getattr(cfg, field.name) for field in fields(cfg)],
            [90, 85, 30, 60, 1, 60, 80, .8, 7, 3,
             .15, .45, .40, 90, 1.5, 10, 80],
        )
        with self.assertRaises(FrozenInstanceError):
            cfg.jd_pass = 80

    def test_all_fields_reject_nonfinite_bool_and_nonnumeric(self):
        for field in fields(RulesConfig):
            for value in (True, False, float('nan'), float('inf'),
                          float('-inf'), '90', None):
                with self.subTest(field=field.name, value=value):
                    with self.assertRaises(ValueError):
                        RulesConfig(**{field.name: value})

    def test_invalid_ranges(self):
        invalid = [
            {name: value}
            for name in ('jd_pass', 'int_pass', 'ready_target', 'completion_pct')
            for value in (0, -1, 100.01)
        ] + [
            {'a_min': 0}, {'a_max': 29}, {'b_min': -1}, {'b_max': 59},
            {'a_factor': -1}, {'b_factor': -1}, {'cooloff_days': -1},
            {'max_cycles': 0}, {'max_cycles': 1.5},
            {'psych_weight': 0}, {'jd_weight': -.1},
            {'interview_weight': .5}, {'weekly_hours': 0},
            {'weekly_hours': -1}, {'hours_per_point': 0},
            {'hours_per_point': -1},
        ]
        for kwargs in invalid:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    RulesConfig(**kwargs)

    def test_valid_edge_config_and_integer_valued_float(self):
        cfg = RulesConfig(a_min=1., a_max=1, b_min=2, b_max=2.,
                          a_factor=0, b_factor=0., cooloff_days=0,
                          max_cycles=1., jd_pass=100, int_pass=.01,
                          ready_target=100, completion_pct=100,
                          psych_weight=.2, jd_weight=.3, interview_weight=.5)
        self.assertEqual(jd_gate(0, 0, cfg)['hours'], 1)
        self.assertEqual(interview_gate(0, 0, cfg)['hours'], 2)


class GateTests(unittest.TestCase):
    def test_exact_pass_and_fail_boundaries(self):
        for gate, threshold, success, failure in (
            (jd_gate, 90, 'INTERVIEW', 'LEARNING_A'),
            (interview_gate, 85, 'ROLE_FIT', 'LEARNING_B'),
        ):
            with self.subTest(gate=gate.__name__):
                self.assertEqual(gate(threshold, threshold), {
                    'avg': float(threshold), 'decision': success,
                    'threshold': float(threshold),
                })
                result = gate(threshold - .01, threshold - .01)
                self.assertEqual(result['decision'], failure)
                self.assertEqual(result['avg'], threshold - .01)
                self.assertIn('hours', result)
                self.assertNotIn('hours', gate(100, 100))

    def test_average_and_learning_formulas(self):
        self.assertEqual(jd_gate(82, 74), {
            'avg': 78., 'decision': 'LEARNING_A', 'threshold': 90., 'hours': 42.,
        })
        self.assertEqual(jd_gate(85, 85)['hours'], 35)
        self.assertEqual(jd_gate(0, 0)['hours'], 60)
        self.assertEqual(interview_gate(80, 80)['hours'], 64)
        self.assertEqual(interview_gate(0, 0)['hours'], 80)
        self.assertEqual(interview_gate(83, 88)['avg'], 85.5)

    def test_decimal_half_up_and_no_rounding_into_a_pass(self):
        self.assertEqual(jd_gate(80.00, 80.01)['avg'], 80.01)
        self.assertEqual(jd_gate(80.005, 80.005)['hours'], 40.00)
        for gate, score in ((jd_gate, 89.995), (interview_gate, 84.995)):
            self.assertIn('hours', gate(score, score))

    def test_configured_thresholds_bands_and_factors(self):
        cfg = RulesConfig(jd_pass=70, int_pass=60, a_min=10, a_max=20,
                          a_factor=2, b_min=15, b_max=25, b_factor=.5)
        self.assertEqual(jd_gate(70, 70, cfg)['decision'], 'INTERVIEW')
        self.assertEqual(jd_gate(68, 68, cfg)['hours'], 14)
        self.assertEqual(jd_gate(0, 0, cfg)['hours'], 20)
        self.assertEqual(interview_gate(60, 60, cfg)['decision'], 'ROLE_FIT')
        self.assertEqual(interview_gate(50, 50, cfg)['hours'], 20)
        self.assertEqual(interview_gate(0, 0, cfg)['hours'], 25)
        zero_factor = replace(cfg, a_factor=0, b_factor=0)
        self.assertEqual(jd_gate(0, 0, zero_factor)['hours'], 10)
        self.assertEqual(interview_gate(0, 0, zero_factor)['hours'], 15)

    def test_invalid_scores_in_either_position(self):
        for gate in (jd_gate, interview_gate):
            for bad in (-.01, 100.01, float('nan'), float('inf'),
                        float('-inf'), True, False, None, '80'):
                for pair in ((bad, 80), (80, bad)):
                    with self.subTest(gate=gate.__name__, pair=pair):
                        with self.assertRaises(ValueError):
                            gate(*pair)

    def test_decimal_inputs(self):
        self.assertEqual(jd_gate(Decimal('90'), 90.)['decision'], 'INTERVIEW')


class ReadinessTests(unittest.TestCase):
    def test_full_weighted_result(self):
        self.assertEqual(readiness(80, 90, 85), {
            'ri': 86.5, 'band': 'Almost Ready', 'provisional': False,
            'gap_points': 3.5, 'gap_hours': 5.25, 'eta_days': 4,
        })

    def test_all_missing_and_zero_is_available(self):
        self.assertEqual(readiness(None, None, None), {
            'ri': 0., 'band': 'Foundation', 'provisional': True,
            'gap_points': 90., 'gap_hours': 135., 'eta_days': 95,
        })
        self.assertEqual(readiness(0, 0, 0)['ri'], 0)
        self.assertFalse(readiness(0, 0, 0)['provisional'])
        self.assertEqual(readiness(0, 100, None)['ri'], 75)

    def test_every_missing_component_combination(self):
        for scores, expected in (
            ((86, 78, None), 80),
            ((None, 80, 90), 84.71),
            ((80, None, 90), 87.27),
            ((80, None, None), 80),
            ((None, 80, None), 80),
            ((None, None, 80), 80),
        ):
            with self.subTest(scores=scores):
                result = readiness(*scores)
                self.assertEqual(result['ri'], expected)
                self.assertTrue(result['provisional'])

    def test_all_band_boundaries_and_certification_override(self):
        for score, band in (
            (0, 'Foundation'), (54.99, 'Foundation'), (55, 'Developing'),
            (74.99, 'Developing'), (75, 'Almost Ready'),
            (89.99, 'Almost Ready'), (90, 'Almost Ready'),
            (100, 'Almost Ready'),
        ):
            with self.subTest(score=score):
                result = readiness(score, score, score)
                self.assertEqual(result['band'], band)
                certified = readiness(score, score, score, role_fit=True)
                self.assertEqual(certified['band'], 'Job Ready')
                self.assertEqual(certified['gap_points'], result['gap_points'])
        self.assertEqual(readiness(80, 80, 80, role_fit=True)['gap_points'], 10)
        self.assertEqual(readiness(None, None, None, role_fit=True)['band'],
                         'Job Ready')

    def test_configured_weights_target_and_learning_rate(self):
        cfg = RulesConfig(psych_weight=.2, jd_weight=.3, interview_weight=.5,
                          ready_target=95, hours_per_point=2, weekly_hours=14)
        self.assertEqual(readiness(60, 80, 100, cfg), {
            'ri': 86., 'band': 'Almost Ready', 'provisional': False,
            'gap_points': 9., 'gap_hours': 18., 'eta_days': 9,
        })
        self.assertEqual(readiness(60, 80, None, cfg)['ri'], 72)
        self.assertEqual(readiness(100, 100, 100, cfg)['gap_hours'], 0)
        self.assertEqual(readiness(100, 100, 100, cfg)['eta_days'], 0)

    def test_half_up_rounding(self):
        result = readiness(80.005, None, None)
        self.assertEqual(result['ri'], 80.01)
        self.assertEqual(result['gap_points'], 9.99)
        self.assertEqual(result['gap_hours'], 14.99)

    def test_invalid_scores_in_every_component(self):
        for bad in (-1, 101, True, False, float('nan'), float('inf'),
                    float('-inf'), '80'):
            for index in range(3):
                scores = [80, 80, 80]
                scores[index] = bad
                with self.subTest(scores=scores):
                    with self.assertRaises(ValueError):
                        readiness(*scores)
        with self.assertRaises(ValueError):
            readiness(80, 80, 80, role_fit=1)


if __name__ == '__main__':
    unittest.main()
