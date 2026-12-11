"""Check the recording's probe geometry against probeinterface's catalog, and correct it.

The probe in the zarr is the probe.json written by the acquisition software. It can be
wrong: OpenEphys.Onix1 (the ONIX Bonsai package) writes the 4-shank Neuropixels 2.0 with

- up to v0.6.0: shanks 320 µm apart instead of 250 µm (shank k shifted by 70*k µm);
- v0.7.0 to v0.8.0: pitch fixed, but its own origin (first site at x = 219, y = 170 µm)
  and an outline 8 µm off (columns centred on the shank, tip 170 µm below the first
  row instead of 217 µm).

correct_probe_geometry():

1. Identifies the probe model from the probe's annotations: its part number
   ("model_name") when there is one, else its name, through PROBE_NAMES.
2. Takes the ground truth from probeinterface: for Neuropixels (imec), built offline from
   the specifications bundled with probeinterface (pinned in the environment); for other
   makers, from probeinterface's probe library (downloaded).
3. Matches each recorded electrode to the catalog's by contact id, and requires the
   positions to be the catalog's shifted by one constant on each shank.
4. When they are shifted, replaces the positions and the outline by the catalog's. Each
   electrode gets its catalog position, so any bank selection works. Channel ids, their
   order, groups, device channel indices, contact ids, shank ids and the probe's
   annotations stay as they are.

A probe that is already the catalog's, that isn't identified, or whose positions differ in
any other way is left as it is, and the record says why.

To support another probe: add its name to PROBE_NAMES (or rely on its model_name), and check
how its acquisition software numbers the contacts (catalog_ids()).
"""

from __future__ import annotations

import re

import numpy as np
import probeinterface as pi
from probeinterface.neuropixels_tools import build_neuropixels_probe

# Probe names (as in probe.json, compared without case, spaces, "-", "_" or brackets) of
# files without a part number, and the catalog model they are. All the words must appear.
PROBE_NAMES = [
    # OpenEphys.Onix1 up to v0.8.0. NP2010, NP2013, NP2014 and PRB2_4_2_0640_0 share
    # this layout.
    (("neuropixels2.0", "multishank"), "imec", "NP2013"),
]

TOLERANCE_UM = 1e-3

# Shifts (file minus catalog) of the Onix1 4-shank layouts, for the record
_ONIX1_ORIGIN = (219.0, 170.0)
_ONIX1_OLD_SHANK_STEP_X = 70.0


def _compact(text) -> str:
    return re.sub(r"[\s_\-()]", "", str(text or "").lower())


def identify_probe(probe: pi.Probe) -> tuple[str, str] | None:
    """(manufacturer, catalog model) of the probe, or None if it isn't identified."""
    annotations = probe.annotations or {}
    manufacturer = _compact(annotations.get("manufacturer") or getattr(probe, "manufacturer", ""))
    model = str(annotations.get("model_name") or getattr(probe, "model_name", "") or "").strip()
    if model:
        return manufacturer or "imec", model
    name = _compact(annotations.get("name") or getattr(probe, "name", ""))
    for words, maker, catalog_model in PROBE_NAMES:
        if all(word in name for word in words):
            return maker, catalog_model
    return None


def ground_truth(manufacturer: str, model: str) -> tuple[pi.Probe, str]:
    """The catalog probe and where it came from."""
    if manufacturer == "imec":
        source = f"probeinterface {pi.__version__} Neuropixels specifications (build_neuropixels_probe)"
        return build_neuropixels_probe(model), source
    source = f"probeinterface {pi.__version__} probe library (get_probe, downloaded)"
    return pi.get_probe(manufacturer, model), source


def _shank_of(catalog: pi.Probe) -> np.ndarray:
    shank_ids = catalog.shank_ids
    if shank_ids is None or not len(shank_ids) or all(str(s) == "" for s in shank_ids):
        return np.zeros(catalog.get_contact_count(), dtype=int)
    return np.array([int(s) for s in shank_ids])


def catalog_ids(probe: pi.Probe, catalog: pi.Probe) -> list[int] | None:
    """Index in the catalog of each of the probe's contacts, or None if one can't be matched.

    A contact id is matched as it is (the catalog's own ids, e.g. s<shank>e<electrode>, as
    Onix1 writes from its next release), or as an electrode number across shanks (Onix1 up
    to v0.8.0: 0..N-1, shank = n // electrodes per shank). The contact's shank id, when the
    file gives one, must be the catalog's.
    """
    index = {str(c): i for i, c in enumerate(catalog.contact_ids)}
    catalog_shank = _shank_of(catalog)
    num_shanks = len(np.unique(catalog_shank))
    per_shank = catalog.get_contact_count() // num_shanks
    shank_ids = probe.shank_ids
    out = []
    for i, contact_id in enumerate(str(c) for c in probe.contact_ids):
        j = index.get(contact_id)
        if j is None and contact_id.isdigit():
            shank, electrode = divmod(int(contact_id), per_shank)
            j = index.get(f"s{shank}e{electrode}" if num_shanks > 1 else f"e{electrode}")
        if j is None:
            return None
        if shank_ids is not None and len(shank_ids) and str(shank_ids[i]).isdigit():
            if int(shank_ids[i]) != catalog_shank[j]:
                return None
        out.append(j)
    return out


def _layout(model: str, shifts: dict[str, list[float]]) -> str:
    """Which known layout the per-shank shifts match."""
    x0, y0 = _ONIX1_ORIGIN
    if model in ("NP2010", "NP2013", "NP2014", "PRB2_4_2_0640_0") and len(shifts) > 1:
        if all(np.allclose(s, (x0, y0)) for s in shifts.values()):
            return "OpenEphys.Onix1 v0.7.0-v0.8.0 (250 µm pitch, first site at x = 219, y = 170 µm)"
        if all(np.allclose(s, (x0 + _ONIX1_OLD_SHANK_STEP_X * int(k), y0)) for k, s in shifts.items()):
            return "OpenEphys.Onix1 v0.6.0 or earlier (320 µm shank pitch)"
    if len({tuple(s) for s in shifts.values()}) == 1:
        return "catalog layout with another origin"
    return "catalog layout with shanks shifted differently"


def correct_probe_geometry(recording) -> tuple[dict, dict | None]:
    """Replace the recording's probe geometry by the catalog's when it is that geometry shifted per shank.

    Changes the recording in place (SpikeInterface >= 0.105: set_probe is in place).

    Returns (record, positions): record says what was found and done (json-ready);
    positions maps each contact id to its corrected (x, y) when the geometry was replaced,
    else None.
    """
    record = {"status": None}

    def done(status, reason=None):
        record["status"] = status
        if reason:
            record["reason"] = reason
        return record, None

    if not recording.has_probe():
        return done("no_probe", "the recording has no probe attached")
    probegroup = recording.get_probegroup()
    if len(probegroup.probes) != 1:
        return done("unknown_probe", f"{len(probegroup.probes)} probes attached; expected one")
    probe = probegroup.probes[0]
    annotations = dict(probe.annotations or {})
    record["probe_name"] = annotations.get("model_name") or annotations.get("name")

    identified = identify_probe(probe)
    if identified is None:
        return done("unknown_probe", "the probe's annotations name no known catalog model (PROBE_NAMES)")
    manufacturer, model = identified
    record.update(manufacturer=manufacturer, model=model)
    try:
        catalog, source = ground_truth(manufacturer, model)
    except Exception as error:
        return done("unknown_probe", f"no catalog probe {manufacturer} {model}: {error}")
    record["ground_truth"] = source

    selection = catalog_ids(probe, catalog)
    if selection is None:
        return done("mismatch", "contact ids can't be matched to catalog electrodes (or disagree with the shank ids)")
    selection = np.array(selection)
    file_xy = np.asarray(probe.contact_positions, dtype=float)[:, :2]
    catalog_xy = np.asarray(catalog.contact_positions, dtype=float)[selection, :2]
    difference = file_xy - catalog_xy
    shank_of = _shank_of(catalog)[selection]

    shifts = {}
    for shank in np.unique(shank_of):
        d = difference[shank_of == shank]
        spread = np.ptp(d, axis=0)
        if spread.max() > TOLERANCE_UM:
            return done(
                "mismatch",
                f"shank {shank}: the positions differ from the catalog's by more than one shift "
                f"(spread x {spread[0]:g} µm, y {spread[1]:g} µm)",
            )
        shifts[str(int(shank))] = [round(float(v), 3) for v in d[0]]
    record["shift_um"] = shifts  # file minus catalog, per shank
    if all(max(abs(v) for v in s) <= TOLERANCE_UM for s in shifts.values()):
        return done("already_catalog")
    record["source_layout"] = _layout(model, shifts)

    # Channel order: channel i is the contact with device channel index i
    device_channel_indices = np.asarray(probe.device_channel_indices)
    order = np.argsort(device_channel_indices)
    before = recording.get_channel_locations()
    if before.shape != (len(order), 2) or not np.allclose(before, file_xy[order], atol=TOLERANCE_UM):
        return done("mismatch", "the channel locations don't follow the probe's device channel indices")

    # The catalog's positions, contact shapes and outline; the file's ids, wiring and annotations
    corrected = catalog.get_slice(selection)
    corrected.set_contact_ids(np.asarray(probe.contact_ids))
    if probe.shank_ids is not None and len(probe.shank_ids):
        corrected.set_shank_ids(np.asarray(probe.shank_ids))
    corrected.set_device_channel_indices(device_channel_indices)
    corrected.annotations = annotations

    channel_ids = recording.get_channel_ids().copy()
    groups = recording.get_channel_groups().copy()
    recording.set_probe(corrected)
    recording.set_property("group", groups)  # groups stay as they were

    if not np.array_equal(recording.get_channel_ids(), channel_ids):
        raise RuntimeError("Probe correction changed the channel ids")
    if not np.allclose(recording.get_channel_locations(), catalog_xy[order], atol=TOLERANCE_UM):
        raise RuntimeError(
            "Probe correction did not take effect: the channel locations are not the catalog's "
            "(set_probe must change the recording in place: SpikeInterface >= 0.105)"
        )
    record["status"] = "corrected"
    positions = {str(c): tuple(float(v) for v in xy) for c, xy in zip(probe.contact_ids, catalog_xy)}
    return record, positions


def check_serialized(recording_dict: dict, positions: dict) -> int:
    """Check that every probe in a recording dict has the corrected positions.

    SpikeInterface >= 0.105 writes each recording's probe into its dict ("probegroup")
    and restores it on load, so this checks what downstream capsules will get. Returns
    the number of probes checked; raises if one is wrong or the outermost recording
    has none.
    """
    if "probegroup" not in recording_dict:
        raise RuntimeError("The job's recording has no probe in its dict: the corrected probe would be lost")
    checked = 0

    def visit(node):
        nonlocal checked
        if isinstance(node, dict):
            if "probegroup" in node and "kwargs" in node:
                for probe in pi.ProbeGroup.from_dict(node["probegroup"]).probes:
                    xy = np.asarray(probe.contact_positions, dtype=float)[:, :2]
                    for contact_id, (x, y) in zip(probe.contact_ids, xy):
                        expected = positions.get(str(contact_id))
                        if expected is None or abs(x - expected[0]) > TOLERANCE_UM or abs(y - expected[1]) > TOLERANCE_UM:
                            raise RuntimeError(
                                f"{node.get('class', '?')}: contact {contact_id} at ({x:g}, {y:g}) µm, "
                                f"expected {expected}: the corrected probe was not carried into the job"
                            )
                    checked += 1
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(recording_dict)
    return checked
