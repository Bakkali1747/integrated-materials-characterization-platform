"""XRD 解析、峰检测、Scherrer 尺寸、背景扣除、参考匹配与运行产物。"""

import math

import numpy as np
import pandas as pd
import pytest

from core.xrd import (
    PROFILE_ASCII_PARSER,
    analyze_xrd,
    inspect_xrd_table,
    read_instrument_broadening,
    read_xrd,
    read_xrd_reference,
    suggest_xrd_columns,
)
from core.xrd_fit import fit_pseudo_voigt, pseudo_voigt
from core.xrd_service import XRDConfig, execute, load_completed_xrd_run
from export.xrd_report import export_xrd_report
from plotting.style import plt
from plotting.xrd_plot import make_xrd_figure


def pattern_rows(*, peaks=((20.0, 500.0, .08), (30.0, 300.0, .10), (40.0, 200.0, .12)),
                 base=100.0, slope=.5, low=10.0, high=80.0, step=.02):
    x = np.arange(low, high + step / 2, step)
    y = base + slope * x
    for position, amplitude, sigma in peaks:
        y = y + amplitude * np.exp(-((x - position) / sigma) ** 2)
    return x, y


def write_csv(path, **values):
    x, y = pattern_rows(**values)
    path.write_text("two_theta_deg,intensity\n" + "\n".join(f"{a:.4f},{b:.6f}" for a, b in zip(x, y)),
                    encoding="utf-8")
    return path


def write_raw4_text(path, *, sample="RAW Sample", points=20, start=20.0, step=.02,
                    wavelength=1.5418):
    lines = [";RAW4.00", "[RawHeader]", "Date=08/03/2026", "Time=20:23:19", "",
             "[HardwareConfiguration]", "Alpha1=1.5406", "Alpha2=1.54439",
             f"AlphaAverage={wavelength}", "", "[RangeHeader]", f"Start={start}",
             f"Increment={step}", f"ActuallyUsedLambda={wavelength}",
             f"NumberOfMeasuredData={points}", "", "[VarInfo]", "Type=SAMPLEID", "Flags=0",
             f"Value={sample}", "", "[Data]", "Angle, PSD,"]
    lines += [f"{start + index * step:.4f}, {10 + index}," for index in range(points)]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def test_read_bruker_raw4_text(tmp_path):
    path = write_raw4_text(tmp_path / "A.txt", points=40)
    data = read_xrd(path)

    assert data.metadata["parser"] == "bruker-raw4-text-v1"
    assert data.metadata["wavelength_angstrom"] == pytest.approx(1.5418)
    assert data.metadata["wavelength_source"] == "ActuallyUsedLambda"
    assert data.metadata["column_map"] == {"two_theta": "Angle", "intensity": "PSD"}
    assert data.metadata["raw4_sample_id"] == "RAW Sample"
    assert len(data.frame) == 40
    assert data.frame["two_theta_deg"].iloc[0] == pytest.approx(20.0)
    assert data.frame["intensity"].iloc[-1] == 49


def write_raw4_binary(path, *, points=100, start=10.0, step=.02, wavelength=1.5406,
                      counts=None):
    """构造一个已观察结构的 RAW4 二进制：几何签名 + 末尾 float32 计数。"""
    import struct

    counts = list(range(10, 10 + points)) if counts is None else list(counts)
    header = bytearray(200)
    struct.pack_into("<2d", header, 100, start, step)
    struct.pack_into("<i", header, 116, points)
    struct.pack_into("<d", header, 140, wavelength)
    path.write_bytes(bytes(header) + struct.pack(f"<{points}f", *counts))
    return path


def test_read_bruker_raw4_binary_direct(tmp_path):
    path = write_raw4_binary(tmp_path / "A.raw", points=120, counts=[5] * 120)
    data = read_xrd(path)

    assert data.metadata["parser"] == "bruker-raw4-binary-v1"
    assert data.metadata["raw_binary_direct"] is True
    assert data.metadata["wavelength_angstrom"] == pytest.approx(1.5406)
    assert len(data.frame) == 120
    assert data.frame["intensity"].tolist() == [5.0] * 120
    assert data.frame["two_theta_deg"].iloc[0] == pytest.approx(10.0)
    assert data.frame["two_theta_deg"].iloc[-1] == pytest.approx(10.0 + .02 * 119)
    assert not any("同名 TXT" in warning for warning in data.warnings)


def test_binary_raw_uses_same_stem_txt_companion(tmp_path):
    raw = tmp_path / "A.raw"
    raw.write_bytes(b"\x00\x01\x02binary-header" + b"\x00" * 64)
    write_raw4_text(tmp_path / "A.txt", points=30, sample="companion")

    data = read_xrd(raw)

    assert data.metadata["raw_binary"] is True
    assert data.metadata["parser"] == "bruker-raw4-text-v1"
    assert data.metadata["sha256"] == __import__("hashlib").sha256(raw.read_bytes()).hexdigest()
    assert data.metadata["companion_path"].endswith("A.txt")
    assert data.metadata["companion_sha256"]
    assert any("同名 TXT" in warning for warning in data.warnings)
    assert len(data.frame) == 30


def test_binary_raw_without_companion_is_rejected(tmp_path):
    raw = tmp_path / "B.raw"
    raw.write_bytes(b"\x00\x01binary" + b"\x00" * 32)
    with pytest.raises(ValueError, match="同名 .txt"):
        read_xrd(raw)


def test_inspect_bruker_raw4_exposes_wavelength(tmp_path):
    path = write_raw4_text(tmp_path / "A.raw", points=10)
    preview = inspect_xrd_table(path)
    assert preview["metadata"]["wavelength_angstrom"] == pytest.approx(1.5418)
    assert preview["metadata"]["parser"] == "bruker-raw4-text-v1"
    assert "Angle" in preview["columns"] and "PSD" in preview["columns"]


def test_pseudo_voigt_fit_recovers_parameters():
    x = np.arange(18.0, 22.0, .002)
    y = 100.0 + pseudo_voigt(x, 20.0, .2, .4, 500.0, 0.0, 0.0)

    result = fit_pseudo_voigt(x, y, 20.0, .2, .002)

    assert result["converged"] is True
    assert result["center_deg"] == pytest.approx(20.0, abs=.002)
    assert result["fwhm_deg"] == pytest.approx(.2, rel=.02)
    assert result["eta"] == pytest.approx(.4, abs=.05)
    assert result["r_squared"] > .999


def _gaussian_pattern(path, center=20.0, fwhm=.3, amplitude=500.0, low=18.0, high=22.0, step=.005):
    x = np.arange(low, high + step / 2, step)
    z = (x - center) / fwhm
    y = 100.0 + amplitude * np.exp(-4.0 * math.log(2.0) * z * z)
    path.write_text("two_theta_deg,intensity\n" + "\n".join(f"{a:.5f},{b:.6f}" for a, b in zip(x, y)),
                    encoding="utf-8")
    return path


def test_instrument_constant_corrects_scherrer(tmp_path):
    path = _gaussian_pattern(tmp_path / "peak.csv")
    data = read_xrd(path)
    result = analyze_xrd(data, smoothing_points=1, fit_peaks=True, min_prominence_relative=.01,
                         instrument_broadening={"mode": "constant", "fwhm_deg": .2})

    peak = result["peaks"][0]
    assert peak["fwhm_deg"] == pytest.approx(.3, rel=.03)
    assert peak["fwhm_fit_deg"] == pytest.approx(.3, rel=.03)
    assert peak["instrument_fwhm_deg"] == pytest.approx(.2)
    assert peak["corrected_fwhm_deg"] == pytest.approx(math.sqrt(.3 ** 2 - .2 ** 2), rel=.08)
    assert peak["crystallite_size_nm"] > peak["crystallite_size_apparent_nm"]


def test_instrument_csv_interpolation_and_out_of_range(tmp_path):
    curve = tmp_path / "instrument.csv"
    curve.write_text("two_theta_deg,fwhm\n10,0.10\n20,0.20\n", encoding="utf-8")
    broadening = read_instrument_broadening(curve)
    assert broadening["points"] == [[10.0, .1], [20.0, .2]]

    path = write_csv(tmp_path / "pattern.csv")
    data = read_xrd(path)
    result = analyze_xrd(data, smoothing_points=1, fit_peaks=True, min_prominence_relative=.01,
                         instrument_broadening=broadening)

    assert any("超出仪器展宽曲线范围" in warning for warning in result["warnings"])
    assert any(peak["corrected_fwhm_deg"] is None for peak in result["peaks"])


def test_execute_records_fit_and_instrument_fields(tmp_path):
    path = _gaussian_pattern(tmp_path / "peak.csv")
    result = execute(XRDConfig(path=path, name="fit", output=tmp_path / "out", dpi=40,
                               wavelength_angstrom=1.5406, min_prominence_relative=.01,
                               smoothing_points=1, fit_peaks=True,
                               instrument_mode="constant", instrument_fwhm_deg=.1))
    frame = pd.read_csv(result.directory / "xrd_peaks.csv")
    for column in ("center_deg", "fwhm_fit_deg", "eta", "fit_r_squared", "corrected_fwhm_deg",
                   "crystallite_size_apparent_nm", "crystallite_size_nm"):
        assert column in frame.columns
    assert result.record["quality"]["instrument_broadening"]["mode"] == "constant"
    assert result.record["configuration"]["fit_peaks"] is True


def test_compact_pattern_fills_canvas_and_limits_ticks():
    x = np.arange(10.0, 90.0, .02)
    y = 10.0 + 170.0 * np.exp(-((x - 45.0) / .2) ** 2)
    table = pd.DataFrame({"two_theta_deg": x, "intensity": y})
    peaks = [{"two_theta_deg": 45.0, "intensity": 180.0, "d_angstrom": 2.0,
              "relative_intensity_pct": 100.0}]
    figure = make_xrd_figure(table, {"peaks": peaks, "background": {"mode": "none"}},
                             "xrd_pattern", 100, compact=True)
    axes = figure.axes[0]
    assert axes.get_ylim()[0] == 0
    assert len(axes.get_yticks()) <= 5
    assert axes.get_title() == ""
    assert axes.get_position().height > .55
    plt.close(figure)


def test_read_xrd_csv_and_headerless_xy(tmp_path):
    csv_path = write_csv(tmp_path / "pattern.csv")
    data = read_xrd(csv_path)
    assert data.metadata["column_map"] == {"two_theta": "two_theta_deg", "intensity": "intensity"}
    assert len(data.frame) == len(pattern_rows()[0])

    x, y = pattern_rows()
    xy_path = tmp_path / "pattern.xy"
    xy_path.write_text("# synthetic\n" + "\n".join(f"{a:.4f} {b:.6f}" for a, b in zip(x[:100], y[:100])),
                       encoding="utf-8")
    xy = read_xrd(xy_path)
    assert list(xy.frame.columns) == ["source_row", "two_theta_deg", "intensity"]
    assert xy.metadata["has_header"] is False


@pytest.fixture
def profile_ascii_file(tmp_path):
    path = tmp_path / "profile.txt"
    lines = ["////////////////", "/// Profile Data Ascii Dump (XRD) ///", "////////////////",
             "Group : 合成测试", "target = Cu", "# Data [ Total No. = 5 ]", "<2Theta> <   I   >",
             "10.0000 0", "10.0200 5", "10.0400 20", "10.0600 6", "10.0800 2"]
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("gbk"))
    return path


def test_xrd_profile_ascii_gbk_preview_and_read_agree(profile_ascii_file):
    preview = inspect_xrd_table(profile_ascii_file)
    data = read_xrd(profile_ascii_file)

    assert preview["columns"] == ["two_theta_deg", "intensity"]
    assert preview["rows"] == data.metadata["declared_points"] == 5
    assert preview["source_rows"] == data.frame["source_row"].tolist() == [8, 9, 10, 11, 12]
    assert data.frame["two_theta_deg"].tolist() == [10.00, 10.02, 10.04, 10.06, 10.08]
    assert data.frame["intensity"].tolist() == [0, 5, 20, 6, 2]
    assert data.metadata["parser"] == preview["metadata"]["parser"] == PROFILE_ASCII_PARSER
    assert data.metadata["encoding"] == "gbk"
    assert data.metadata["xray_target"] == "Cu"
    assert "wavelength_angstrom" not in data.metadata


@pytest.mark.parametrize(("before", "after", "message"), [
    (b"Total No. = 5", b"Total No. = 6", "声明 6 点，实际读取 5 点"),
    (b"<   I   >", b"< cps >", "表头"),
    (b"10.0200 5", b"10.0200", "源行 9 应有两列"),
    (b"10.0200 5", b"10.0200 nan", r"非数值内容，源行 \[9\]"),
    (b"10.0200 5", b"10.0000 5", r"重复或递减出现在源行 \[9\]"),
])
def test_xrd_profile_ascii_rejects_malformed_data(profile_ascii_file, before, after, message):
    profile_ascii_file.write_bytes(profile_ascii_file.read_bytes().replace(before, after))
    with pytest.raises(ValueError, match=message):
        read_xrd(profile_ascii_file)


def test_read_xrd_rejects_non_increasing_angles(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text("2theta,intensity\n20,10\n19,12\n21,13\n22,14\n23,15\n", encoding="utf-8")
    with pytest.raises(ValueError, match="严格递增"):
        read_xrd(path)


def test_suggest_and_inspect_columns(tmp_path):
    path = write_csv(tmp_path / "pattern.csv")
    preview = inspect_xrd_table(path)
    assert preview["columns"] == ["two_theta_deg", "intensity"]
    assert suggest_xrd_columns(["2θ", "Intensity"]) == ("2θ", "Intensity")
    assert suggest_xrd_columns(["angle", "counts"]) == ("angle", "counts")


def test_detect_peaks_fwhm_scherrer(tmp_path):
    path = write_csv(tmp_path / "pattern.csv")
    data = read_xrd(path)
    result = analyze_xrd(data, wavelength_angstrom=1.5406, k_factor=.9, min_prominence_relative=.01, smoothing_points=1)

    assert result["status"] == "success"
    peaks = result["peaks"]
    assert [round(peak["two_theta_deg"], 2) for peak in peaks] == [20.0, 30.0, 40.0]
    first = peaks[0]
    assert first["fwhm_deg"] == pytest.approx(2 * math.sqrt(math.log(2)) * .08, abs=.01)
    theta = math.radians(first["two_theta_deg"] / 2)
    expected_d = 1.5406 / (2 * math.sin(theta))
    assert first["d_angstrom"] == pytest.approx(expected_d, rel=1e-6)
    expected_size = .9 * 1.5406 / (math.radians(first["fwhm_deg"]) * math.cos(theta)) / 10
    assert first["crystallite_size_nm"] == pytest.approx(expected_size, rel=1e-6)
    assert first["relative_intensity_pct"] == pytest.approx(100.0)
    assert result["quality"]["smoothing"] == "OFF" and result["quality"]["sorting"] == "preserved"


def test_linear_background_subtraction_recovers_peaks(tmp_path):
    path = write_csv(tmp_path / "pattern.csv")
    data = read_xrd(path)
    result = analyze_xrd(data, smoothing_points=1, background_mode="linear", background_left=(10.0, 15.0),
                         background_right=(75.0, 80.0), min_prominence_relative=.01)

    background = result["background"]
    assert background["mode"] == "linear"
    assert background["slope"] == pytest.approx(.5, rel=.05)
    assert [round(peak["two_theta_deg"], 2) for peak in result["peaks"]] == [20.0, 30.0, 40.0]
    assert result["peaks"][0]["corrected_intensity"] == pytest.approx(500.0, rel=.2)


def test_min_prominence_filters_weak_peak(tmp_path):
    path = write_csv(tmp_path / "pattern.csv", peaks=((20.0, 500.0, .08), (30.0, 5.0, .10)))
    data = read_xrd(path)
    result = analyze_xrd(data, min_prominence_relative=.02, smoothing_points=1)
    assert [round(peak["two_theta_deg"], 2) for peak in result["peaks"]] == [20.0]


def test_snip_background_recovers_weak_peak_on_curved_baseline(tmp_path):
    x, peaks = pattern_rows(base=0, slope=0, peaks=((20.0, 70.0, .08), (30.0, 20.0, .12)))
    baseline = 500 + .2 * (x - 25) ** 2
    path = tmp_path / "curved.csv"
    pd.DataFrame({"2theta": x, "intensity": baseline + peaks}).to_csv(path, index=False)
    source_bytes = path.read_bytes()
    data = read_xrd(path)
    uncorrected = analyze_xrd(data, smoothing_points=1, fit_peaks=False)
    assert [peak["two_theta_deg"] for peak in uncorrected["peaks"]] == pytest.approx([20])

    run = execute(XRDConfig(path, "curved", tmp_path / "out", wavelength_angstrom=1.5406,
                            background_mode="snip", snip_half_window=30, smoothing_points=1,
                            fit_peaks=False, auto_phase_match=False))
    saved = load_completed_xrd_run(run.directory)
    assert path.read_bytes() == source_bytes
    assert [peak["two_theta_deg"] for peak in saved["metrics"]["peaks"]] == pytest.approx([20, 30])
    assert saved["metrics"]["peaks"][1]["fwhm_deg"] == pytest.approx(2 * .12 * math.sqrt(math.log(2)), abs=.01)
    assert saved["record"]["configuration"]["snip_half_window"] == 30
    assert saved["metrics"]["background"]["half_window_deg"] == pytest.approx(.6)
    np.testing.assert_allclose(saved["table"]["intensity"], baseline + peaks)
    np.testing.assert_allclose(saved["table"]["background"], baseline, atol=.1, rtol=0)
    np.testing.assert_allclose(saved["table"]["corrected_intensity"], peaks, atol=.1, rtol=0)


def test_snip_requires_valid_window_and_nearly_uniform_sampling(tmp_path):
    path = write_csv(tmp_path / "short.csv", low=10, high=11)
    data = read_xrd(path)
    with pytest.raises(ValueError, match="整数"):
        analyze_xrd(data, background_mode="snip", snip_half_window=0)
    with pytest.raises(ValueError, match="至少需要 101"):
        analyze_xrd(data, background_mode="snip", snip_half_window=50)
    data.frame = data.frame.drop(index=10)
    with pytest.raises(ValueError, match="等间距"):
        analyze_xrd(data, background_mode="snip", snip_half_window=10)


@pytest.mark.parametrize("mode", ["none", "snip"])
def test_no_peaks_is_not_computable(tmp_path, mode):
    path = tmp_path / "flat.csv"
    x = np.arange(10, 80.01, .05)
    path.write_text("2theta,intensity\n" + "\n".join(f"{a:.4f},100" for a in x), encoding="utf-8")
    data = read_xrd(path)
    result = analyze_xrd(data, background_mode=mode)
    assert result["status"] == "not_computable"
    assert result["peaks"] == []


def test_reference_phase_matching(tmp_path):
    path = write_csv(tmp_path / "pattern.csv")
    reference = tmp_path / "reference.csv"
    reference.write_text("two_theta,intensity,phase\n20,100,alpha\n30,60,alpha\n40,40,alpha\n"
                         "35,100,beta\n", encoding="utf-8")
    data = read_xrd(path)
    records = read_xrd_reference(reference)
    result = analyze_xrd(data, reference=records, match_tolerance_deg=.2, min_prominence_relative=.01, smoothing_points=1)

    assert result["reference_matching"][0]["phase"] == "alpha"
    assert result["reference_matching"][0]["score"] == pytest.approx(1.0)
    assert result["reference_matching"][0]["matched_count"] == 3


def test_reference_d_spacing_cards(tmp_path):
    path = write_csv(tmp_path / "pattern.csv")
    wavelength = 1.5406
    rows = ["d_angstrom,intensity,phase,formula,card"]
    for angle, intensity in ((20, 100), (30, 60), (40, 40)):
        d_value = wavelength / (2 * math.sin(math.radians(angle / 2)))
        rows.append(f"{d_value:.8f},{intensity},alpha,Fe2O3,PDF-01")
    reference = tmp_path / "cards.csv"
    reference.write_text("\n".join(rows), encoding="utf-8")
    records = read_xrd_reference(reference)
    assert records[0]["two_theta_deg"] is None
    assert records[0]["d_angstrom"] is not None
    assert records[0]["formula"] == "Fe2O3"

    result = analyze_xrd(read_xrd(path), reference=records, match_tolerance_deg=.05,
                         min_prominence_relative=.01, smoothing_points=1)
    assert result["reference_matching"][0]["score"] == pytest.approx(1.0, abs=.02)
    assert result["reference_matching"][0]["matches"][0]["reference_d_angstrom"] is not None


def test_multi_phase_combination_coverage(tmp_path):
    path = write_csv(tmp_path / "pattern.csv")
    reference = tmp_path / "reference.csv"
    reference.write_text("two_theta,intensity,phase\n20,100,alpha\n30,60,alpha\n40,100,beta\n",
                         encoding="utf-8")
    result = analyze_xrd(read_xrd(path), reference=read_xrd_reference(reference),
                         match_tolerance_deg=.2, min_prominence_relative=.01, smoothing_points=1)

    assert result["phase_combinations"]
    best = result["phase_combinations"][0]
    assert best["phases"] == ["alpha", "beta"]
    assert best["observed_coverage"] == pytest.approx(1.0)
    assert best["matched_observed_count"] == 3
    assert best["unmatched_observed"] == []


def test_execute_writes_artifacts_and_reloads(tmp_path):
    path = write_csv(tmp_path / "pattern.csv")
    config = XRDConfig(path=path, name="synthetic", output=tmp_path / "out", dpi=40,
                       wavelength_angstrom=1.5406, min_prominence_relative=.01)
    result = execute(config)

    assert result.record["status"] == "success"
    assert result.record["analysis_kind"] == "xrd_peaks"
    for name in ("parsed_data.csv", "xrd_peaks.csv", "xrd_peaks.json", "analysis_record.txt"):
        assert (result.directory / name).is_file()
    saved = load_completed_xrd_run(result.directory)
    assert len(saved["metrics"]["peaks"]) == 3
    assert len(saved["table"]) == len(pattern_rows()[0])


def test_export_xrd_report(tmp_path):
    path = write_csv(tmp_path / "pattern.csv")
    result = execute(XRDConfig(path=path, name="synthetic", output=tmp_path / "out", dpi=40,
                               wavelength_angstrom=1.5406, min_prominence_relative=.01))
    files = export_xrd_report(result.directory, tmp_path / "report", formats=("docx", "pdf"), dpi=80)
    assert [item.suffix for item in files] == [".docx", ".pdf"]
    assert all(item.is_file() and item.stat().st_size > 0 for item in files)
