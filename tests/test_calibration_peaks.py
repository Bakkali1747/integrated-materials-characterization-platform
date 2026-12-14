"""标定逐峰复核的网格、数值与持久化边界。"""

import csv

import numpy as np
import pytest

from core.calibration_peaks import attach_reviews, peak_review


def _profile(observed, calculated=None, background=0):
    obs = np.asarray(observed, dtype=float)
    calc = np.asarray(calculated, dtype=float) if calculated is not None else obs.copy()
    x = 10 + np.arange(len(obs)) / 32
    return np.column_stack((x, obs, calc, obs - calc, np.full_like(obs, background)))


def test_background_corrected_envelopes_signed_residual_and_zero_weight():
    profile = _profile([0, 2, 8, 10, 8, 2, 2, 2, 2], [2, 2, 2, 9, 16, 9, 2, 2, 2], background=2)
    x = profile[:, 0]
    row, = peak_review(profile, [x[3]])
    assert (row["points"], row["weighted_points"]) == (9, 8)
    # 首点残差为 -2，计数为零，分子与分母均不包含该点。
    assert row["rwp"] == pytest.approx(100 * np.sqrt((36/8 + 1/10 + 64/8 + 49/2) / 36))
    assert (row["observed_deg"], row["calculated_deg"], row["shift_deg"]) == (x[3], x[4], -1/32)
    assert row["observed_fwhm_deg"] == pytest.approx((2 + 2/3) / 32)
    assert row["calculated_fwhm_deg"] == pytest.approx(2/32)
    assert row["width_delta_deg"] == pytest.approx(2/3 / 32)
    assert row["instrument_fwhm_deg"] is None
    assert (row["max_residual"], row["max_residual_deg"], row["residual_pct"]) == (-8, x[4], 100.)
    assert "采样间隔" in str(row["warnings"])


def test_zero_count_region_has_no_rwp_or_height_normalization():
    row, = peak_review(_profile([0] * 5, [0, 2, 6, 2, 0]), [10.0625])
    assert row["weighted_points"] == 0
    assert row["rwp"] is row["residual_pct"] is row["observed_deg"] is row["shift_deg"] is None
    assert row["max_residual"] == -6
    assert "缺少正计数" in str(row["warnings"])


def test_nearby_reflections_share_a_reference_window_without_double_counting():
    profile = _profile(np.ones(81))
    x = profile[:, 0]
    anchors = [x[32], x[48]]
    # 使用参考方案的中心固定各方案的窗口；中点归右侧峰。
    a, b = peak_review(profile, [x[49], x[33]], reference=anchors)
    assert (a["bragg_deg"], b["bragg_deg"]) == (x[33], x[49])
    assert (a["left_deg"], a["right_deg"]) == (x[16], x[39])
    assert (b["left_deg"], b["right_deg"]) == (x[40], x[64])
    assert a["points"] + b["points"] == 49
    assert all("中点" in str(row["warnings"]) for row in (a, b))
    # 位置偏差过大时回到本方案的窗口。
    shifted = [x[24], x[56]]
    assert peak_review(profile, shifted, reference=anchors) == peak_review(profile, shifted)


def test_split_peak_uses_nearest_half_height_crossings():
    row, = peak_review(_profile([0, 5, 10, 5, 1, 7, 8, 7, 0]), [10.0625])
    assert row["observed_fwhm_deg"] == pytest.approx(2/32)
    assert "多段" in str(row["warnings"])


@pytest.mark.parametrize("observed,center", [
    ([9, 10, 4, 1, 0], 10 + 1/32), ([0, 1, 4, 10, 9], 10 + 3/32),
    ([10, 5, 2, 1, 0], None), ([0, 1, 2, 5, 10], None),
])
def test_clipped_peak_has_no_extrapolated_width(observed, center):
    row, = peak_review(_profile(observed), [10.0625])
    assert row["observed_deg"] == center
    assert row["observed_fwhm_deg"] is row["width_delta_deg"] is None
    assert "扫描边界" in str(row["warnings"])
    assert ("窗口边界" if center is None else "半高交点") in str(row["warnings"])


def test_instrument_curve_interpolates_at_bragg_angle_including_scan_endpoints():
    profile = _profile([0, 4, 8, 4, 0])
    x = profile[:, 0]
    curve = np.column_stack((x, [.03, .06, .10, .12, .13]))
    for position, expected in [(x[0], .03), ((x[1]+x[2])/2, .08), (x[-1], .13)]:
        row, = peak_review(profile, [position], curve=curve)
        assert row["instrument_fwhm_deg"] == pytest.approx(expected)


@pytest.mark.parametrize("column,index,value", [(0, 1, 10.), (1, 2, np.nan), (2, 3, np.inf), (3, 1, 2.)])
def test_bad_profile_is_rejected(column, index, value):
    profile = _profile([0, 4, 8, 4, 0])
    profile[index, column] = value
    with pytest.raises(ValueError):
        peak_review(profile, [10.0625])


@pytest.mark.parametrize("positions", [[np.nan], [10., 10.], [9.999], [10.126]])
def test_invalid_reflections_are_rejected(positions):
    with pytest.raises(ValueError):
        peak_review(_profile([0, 4, 8, 4, 0]), positions)


@pytest.mark.parametrize("column,value", [(0, 10.0626), (1, np.nan), (1, 0.), (1, -.01)])
def test_invalid_instrument_curve_is_rejected(column, value):
    profile = _profile([0, 4, 8, 4, 0])
    curve = np.column_stack((profile[:, 0], [.1] * 5))
    curve[2, column] = value
    with pytest.raises(ValueError, match="仪器峰宽"):
        peak_review(profile, [10.0625], curve=curve)


def test_attach_reviews_read_only_legacy_and_new_csv(tmp_path):
    profile = _profile([0, 4, 10, 4, 0], [0, 3, 7, 3, 0])
    np.savetxt(tmp_path / "run.csv", profile, delimiter=",", header="x,obs,calc,diff,bg")
    np.savetxt(tmp_path / "fw.csv", np.column_stack((profile[:, 0], [.1] * 5)), delimiter=",", header="x,fw")
    item = dict(id="08_fixed_w", status="success", matched_deg=[10.0625], profile="run.csv",
                fwhm_file="fw.csv", instrument_file="trial.instprm")
    failed = dict(id="failed", status="failed", matched_deg=[10.0625])
    empty = dict(id="empty", status="success", matched_deg=[])
    before = {file: file.read_bytes() for file in tmp_path.iterdir()}
    attach_reviews(tmp_path, [item, failed, empty])
    assert "peak_review_file" not in item
    assert "peak_review" not in failed and "peak_review" not in empty
    assert before == {file: file.read_bytes() for file in tmp_path.iterdir()}
    legacy = item["peak_review"]
    attach_reviews(tmp_path, [item], save=True)
    assert item["peak_review"] == legacy
    assert item["peak_review_file"] == "run_peaks.csv"
    path = tmp_path / item["peak_review_file"]
    with path.open(encoding="utf-8-sig", newline="") as handle:
        row, = csv.DictReader(handle)
    assert float(row["bragg_deg"]) == 10.0625 and float(row["instrument_fwhm_deg"]) == .1
    assert float(row["max_residual"]) == 3
    assert row["warnings"] == " | ".join(legacy[0]["warnings"])
    content = path.read_bytes()
    with pytest.raises(FileExistsError):
        attach_reviews(tmp_path, [item], save=True)
    assert path.read_bytes() == content
