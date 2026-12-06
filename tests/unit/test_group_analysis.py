import unittest

import numpy as np

from eemlab.chemometrics.indices import _peak, _ratio
from eemlab.chemometrics.parafac import _halves, fit
from eemlab.chemometrics.quantitative import _residual_regions
from eemlab.core.models import EEM


class WaterIndexTests(unittest.TestCase):
    def test_exact_ratio_and_mask(self):
        ex = np.array([250.0, 260.0, 310.0, 370.0])
        em = np.arange(290.0, 531.0)
        values = np.ones((len(em), len(ex)))
        valid = np.ones_like(values, dtype=bool)
        values[em == 470, 3] = 4
        values[em == 520, 3] = 2
        values[em == 380, 2] = 4
        data = EEM(ex, em, values, valid, "о.е.")
        self.assertAlmostEqual(_ratio(data, "FI").value, 2)
        self.assertAlmostEqual(_ratio(data, "BIX").value, 4)
        self.assertAlmostEqual(_ratio(data, "HIX").value, 0.5)
        self.assertEqual(_peak(data, (310, 310, 370, 420)).em, 380)
        valid[em == 455, 1] = False
        self.assertIn("Маска", _ratio(data, "HIX").status)
        self.assertIsNone(_ratio(data, "HIX").value)


class ResidualRegionTests(unittest.TestCase):
    def test_mask_breaks_connected_positive_region(self):
        residual = np.array([[6.0, 6.0, 8.0], [7.0, -10.0, 9.0]])
        valid = np.array([[True, False, True], [True, True, True]])
        regions = _residual_regions(
            np.array([250, 260, 270]), np.array([400, 401]), residual, np.ones_like(residual), valid
        )
        self.assertEqual(len(regions), 2)
        self.assertEqual(regions[0], {"ex_nm": [270, 270], "em_nm": [400, 401], "points": 2, "peak_snr": 9})


class ParafacTests(unittest.TestCase):
    def test_masked_cells_do_not_affect_fit(self):
        weights = np.array([[1.0, 0.1], [1.0, 1.0], [0.1, 1.0], [0.7, 0.4], [0.4, 0.8], [0.8, 0.2]])
        em = np.array([[1.0, 0.01], [0.8, 0.01], [0.5, 0.1], [0.02, 0.7], [0.01, 1.0], [0.01, 0.8]])
        ex = np.array([[1.0, 0.01], [0.8, 0.2], [0.1, 1.0], [0.05, 0.9]])
        values = np.einsum("sr,er,xr->sex", weights, em, ex)
        mask = np.random.default_rng(42).random(values.shape) > 0.15
        ruined = np.where(mask, values, np.nan)
        fitted = fit(ruined, mask, 2)
        reconstructed = np.einsum("sr,er,xr->sex", fitted.weights, fitted.emission, fitted.excitation)
        self.assertLess(fitted.relative_error, 0.02)
        np.testing.assert_allclose(reconstructed[mask], values[mask], atol=0.05)
        np.testing.assert_allclose(fit(np.where(mask, values, 1e6), mask, 2).weights, fitted.weights)

    def test_split_keeps_repeat_measurements_together(self):
        preparations = ("a", "a", "b", "c", "d", "e", "f")
        left, right = _halves(preparations, min_groups=3)
        self.assertTrue(np.all(left ^ right))
        self.assertEqual(left[0], left[1])
        self.assertIsNone(_halves(("a", "a", "b", "c", "d", "e", None), min_groups=3))


if __name__ == "__main__":
    unittest.main()
