"""Tests for code/probe_geometry.py on synthetic recordings (no S3 access).

Run from the repository root: python -m pytest tests
Needs the capsule's versions: SpikeInterface 0.105 (set_probe in place, recording dicts
carry the probe) and probeinterface 0.5.0.
"""

import json
import sys
from pathlib import Path

import numpy as np
import probeinterface as pi
import pytest
import spikeinterface as si
from probeinterface.neuropixels_tools import build_neuropixels_probe
from spikeinterface.core.core_tools import SIJsonEncoder

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))

from probe_geometry import check_serialized, correct_probe_geometry  # noqa: E402

CATALOG = build_neuropixels_probe("NP2013")
CATALOG_INDEX = {str(c): i for i, c in enumerate(CATALOG.contact_ids)}
PER_SHANK = 1280
BANK0 = {shank: list(range(96)) for shank in range(4)}  # 96 sites per shank, as recorded
ONIX1_ANNOTATIONS = {"name": "Neuropixels 2.0 - multishank", "manufacturer": "IMEC"}


def catalog_xy(shank, electrode, catalog=CATALOG, index=CATALOG_INDEX, prefix=True):
    key = f"s{shank}e{electrode}" if prefix else f"e{electrode}"
    return catalog.contact_positions[index[key], :2]


def onix_probe(electrodes, shank_step_x=0.0, origin=(219.0, 170.0), catalog_ids=False, shuffle=False, annotations=ONIX1_ANNOTATIONS):
    """A probe as Onix1 writes it: the catalog layout, shank k shifted by origin + (shank_step_x * k, 0)."""
    keys = [(shank, e) for shank in sorted(electrodes) for e in electrodes[shank]]
    positions = np.array(
        [catalog_xy(s, e) + (origin[0] + shank_step_x * s, origin[1]) for s, e in keys], dtype=float
    )
    probe = pi.Probe(ndim=2, si_units="um")
    probe.set_contacts(
        positions=positions,
        shapes="square",
        shape_params={"width": 12},
        shank_ids=[str(s) for s, _ in keys],
    )
    probe.set_contact_ids([f"s{s}e{e}" if catalog_ids else str(s * PER_SHANK + e) for s, e in keys])
    channels = np.arange(len(keys))
    if shuffle:
        channels = np.random.default_rng(0).permutation(channels)
    probe.set_device_channel_indices(channels)
    probe.create_auto_shape()
    probe.annotate(**annotations)
    return probe, keys, channels


def recording_with(probe):
    n = probe.get_contact_count()
    recording = si.NumpyRecording([np.zeros((300, n), dtype="int16")], sampling_frequency=30000.0)
    recording.set_probe(probe)
    return recording


def expected_locations(keys, channels):
    """Catalog position of the electrode each channel reads (channel i: device channel index i)."""
    out = np.zeros((len(keys), 2))
    for (s, e), channel in zip(keys, channels):
        out[channel] = catalog_xy(s, e)
    return out


@pytest.mark.parametrize(
    "shank_step_x, layout",
    [(70.0, "v0.6.0 or earlier"), (0.0, "v0.7.0-v0.8.0")],
)
def test_onix1_layouts_corrected(shank_step_x, layout):
    probe, keys, channels = onix_probe(BANK0, shank_step_x=shank_step_x)
    recording = recording_with(probe)
    channel_ids, groups = recording.get_channel_ids().copy(), recording.get_channel_groups().copy()

    record, positions = correct_probe_geometry(recording)

    assert record["status"] == "corrected"
    assert (record["manufacturer"], record["model"]) == ("imec", "NP2013")
    assert "probeinterface" in record["ground_truth"]
    assert layout in record["source_layout"]
    assert record["shift_um"] == {str(s): [219.0 + shank_step_x * s, 170.0] for s in range(4)}
    np.testing.assert_allclose(recording.get_channel_locations(), expected_locations(keys, channels))
    assert np.array_equal(recording.get_channel_ids(), channel_ids)
    assert np.array_equal(recording.get_channel_groups(), groups)
    corrected = recording.get_probe()
    np.testing.assert_allclose(np.asarray(corrected.probe_planar_contour), np.asarray(CATALOG.probe_planar_contour))
    assert [str(c) for c in corrected.contact_ids] == [str(c) for c in np.asarray(probe.contact_ids)[np.argsort(channels)]]
    assert {k: corrected.annotations.get(k) for k in ONIX1_ANNOTATIONS} == ONIX1_ANNOTATIONS
    assert "shank_tips" not in corrected.annotations and "geometry_source" not in corrected.annotations
    assert len(positions) == len(keys)


def test_shank_pitch_after_correction():
    probe, _, _ = onix_probe(BANK0, shank_step_x=70.0)
    recording = recording_with(probe)
    correct_probe_geometry(recording)
    xy, groups = recording.get_channel_locations(), recording.get_channel_groups()
    left_columns = [xy[groups == g, 0].min() for g in np.unique(groups)]
    assert np.diff(left_columns).tolist() == [250.0, 250.0, 250.0]
    assert xy[:, 1].min() == 0.0


def test_bank_selection_and_channel_order():
    electrodes = {0: range(384, 480), 1: range(900, 996), 2: list(range(0, 48)) + list(range(1232, 1280)), 3: range(600, 696)}
    probe, keys, channels = onix_probe(electrodes, shank_step_x=70.0, shuffle=True)
    recording = recording_with(probe)
    record, _ = correct_probe_geometry(recording)
    assert record["status"] == "corrected"
    np.testing.assert_allclose(recording.get_channel_locations(), expected_locations(keys, channels))


def test_part_number_identifies_the_probe():
    """A probe.json with a part number (Onix1's next release) uses it, whatever its name."""
    annotations = {"model_name": "NP2014", "manufacturer": "imec", "name": "anything"}
    probe, keys, channels = onix_probe(BANK0, origin=(10.0, -5.0), catalog_ids=True, annotations=annotations)
    recording = recording_with(probe)
    record, _ = correct_probe_geometry(recording)
    assert record["status"] == "corrected"
    assert record["model"] == "NP2014"
    assert record["source_layout"] == "catalog layout with another origin"
    np.testing.assert_allclose(recording.get_channel_locations(), expected_locations(keys, channels))


def test_single_shank_probe():
    catalog = build_neuropixels_probe("NP2003")
    index = {str(c): i for i, c in enumerate(catalog.contact_ids)}
    electrodes = list(range(100, 196))
    positions = np.array([catalog_xy(0, e, catalog, index, prefix=False) + (11.0, 170.0) for e in electrodes])
    probe = pi.Probe(ndim=2, si_units="um")
    probe.set_contacts(positions=positions, shapes="square", shape_params={"width": 12})
    probe.set_contact_ids([str(e) for e in electrodes])
    probe.set_device_channel_indices(np.arange(len(electrodes)))
    probe.annotate(model_name="NP2003", manufacturer="IMEC")
    recording = recording_with(probe)
    record, _ = correct_probe_geometry(recording)
    assert record["status"] == "corrected"
    assert record["shift_um"] == {"0": [11.0, 170.0]}
    np.testing.assert_allclose(recording.get_channel_locations(), positions - (11.0, 170.0))


def test_catalog_probe_left_alone():
    probe, _, _ = onix_probe(BANK0, origin=(0.0, 0.0), catalog_ids=True)
    recording = recording_with(probe)
    before = recording.get_channel_locations().copy()
    record, positions = correct_probe_geometry(recording)
    assert record["status"] == "already_catalog"
    assert positions is None
    np.testing.assert_array_equal(recording.get_channel_locations(), before)


def test_swapped_columns_are_a_mismatch():
    probe, _, _ = onix_probe(BANK0)
    positions = probe.contact_positions.copy()
    shank0 = np.array([s == "0" for s in probe.shank_ids])
    columns = np.unique(positions[shank0, 0])
    positions[shank0, 0] = np.where(positions[shank0, 0] == columns[0], columns[1], columns[0])
    probe._contact_positions = positions
    recording = recording_with(probe)
    before = recording.get_channel_locations().copy()
    record, positions = correct_probe_geometry(recording)
    assert record["status"] == "mismatch"
    assert "shank 0" in record["reason"]
    assert positions is None
    np.testing.assert_array_equal(recording.get_channel_locations(), before)


def test_unknown_probes_left_alone():
    probe = pi.generate_linear_probe(num_elec=16)
    probe.set_device_channel_indices(np.arange(16))
    recording = recording_with(probe)
    record, positions = correct_probe_geometry(recording)
    assert record["status"] == "unknown_probe"
    assert positions is None

    probe, _, _ = onix_probe(BANK0, annotations={"model_name": "NOT_A_PROBE", "manufacturer": "imec"})
    assert correct_probe_geometry(recording_with(probe))[0]["status"] == "unknown_probe"

    bare = si.NumpyRecording([np.zeros((300, 4), dtype="int16")], sampling_frequency=30000.0)
    assert correct_probe_geometry(bare)[0]["status"] == "no_probe"


def test_correction_carried_into_job_dicts():
    """The dispatch's chain (invert, chunks, concatenation, split by shank) keeps the corrected probe."""
    import spikeinterface.preprocessing as spre

    probe, _, _ = onix_probe(BANK0, shank_step_x=70.0)
    recording = recording_with(probe)
    _, positions = correct_probe_geometry(recording)

    chained = spre.scale(recording, gain=-1)
    chunks = [chained.frame_slice(0, 100), chained.frame_slice(150, 300)]
    concatenated = si.concatenate_recordings(chunks)
    for _, group in concatenated.split_by("group").items():
        serialized = json.loads(json.dumps(group.to_dict(recursive=True), cls=SIJsonEncoder))
        assert check_serialized(serialized, positions) >= 4
        reloaded = si.load(serialized)
        np.testing.assert_allclose(reloaded.get_channel_locations(), group.get_channel_locations())
        assert np.array_equal(reloaded.get_channel_groups(), group.get_channel_groups())

        # A probe that wasn't corrected is caught, and so is a job without one
        serialized["probegroup"]["probes"][0]["contact_positions"][0][0] += 70.0
        with pytest.raises(RuntimeError, match="not carried"):
            check_serialized(serialized, positions)
        del serialized["probegroup"]
        with pytest.raises(RuntimeError, match="no probe"):
            check_serialized(serialized, positions)
