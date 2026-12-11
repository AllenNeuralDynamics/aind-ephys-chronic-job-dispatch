# Dispatch jobs for chronic AIND ephys pipeline
## aind-ephys-chronic job-dispatch


### Description

This simple capsule is designed to dispatch jobs for the AIND pipeline of chronic recordings. 

It points to an s3 location where the session is and creates JSON files, optionally with chunking and start/end time.

### Probe geometry check and correction

The probe in the zarr is the probe.json written by the acquisition software, and it can be wrong. The
4-shank Neuropixels 2.0 probe that OpenEphys.Onix1 (the ONIX Bonsai package) writes has the right
positions within each shank, but:

| Onix1 version | Shank pitch | Origin | Outline |
|---|---|---|---|
| v0.6.0 and earlier | 320 µm (should be 250 µm) | first site at x = 219, y = 170 µm | columns centred on the shank; tip 170 µm below the first row |
| v0.7.0 to v0.8.0 | 250 µm | first site at x = 219, y = 170 µm | same |
| next release (on Onix1's main branch) | 250 µm | catalog | catalog |

Right after the zarr is loaded, the dispatch checks the probe against probeinterface's catalog
(`code/probe_geometry.py`):

1. **Which probe.** Its part number (`model_name` in probe.json) when there is one; otherwise its
   name, through `PROBE_NAMES` (for now "Neuropixels 2.0 - multishank" → NP2013, the layout NP2010,
   NP2013, NP2014 and PRB2_4_2_0640_0 share). A probe that isn't identified is left alone.
2. **Ground truth.** For Neuropixels, probeinterface builds the probe offline from the specifications
   bundled with it (`build_neuropixels_probe`); probeinterface is pinned (0.5.0), so the reference
   can't change with an environment rebuild. Other makers' probes would come from probeinterface's
   probe library (downloaded).
3. **Match.** Each recorded electrode is matched to its catalog electrode by contact id: the
   catalog's own id (`s<shank>e<electrode>`), or an electrode number across shanks as Onix1 up to
   v0.8.0 writes (`0`..`5119`: shank = id // 1280). For your bank (sites 0-95 on every shank),
   shank k's ids `k*1280 + 0..95` are catalog electrodes `s<k>e0..e95`.
4. **Compare.** For each shank, the file's positions minus the catalog's must be one constant:
   - all zero: already the catalog's, nothing changes;
   - one shift per shank: the positions and the outline are replaced by the catalog's (new = old -
     shift). Channel ids, their order, groups, device channel indices, contact and shank ids and the
     probe's annotations stay as they are; only values change;
   - anything else (e.g. swapped columns): left as uploaded, with a warning.
5. **Check every job** as written: every recording in it must carry the corrected probe
   (SpikeInterface >= 0.105 stores the probe in the recording dict and restores it on load). The
   dispatch stops if one doesn't.

Each job json gets `probe_correction`: `status` (`corrected`, `already_catalog`, `mismatch`,
`unknown_probe`, `no_probe` or `off`), the model identified, the ground truth (with the probeinterface
version), the shift per shank (file minus catalog, µm) and the layout recognized.

The correction moves whole shanks, so spike sorting (each shank sorted on its own) is unaffected; nothing
else in the job changes (traces, chunks, `time_concat_info`, channels). Depths come out 170 µm lower than
with the uploaded probe, and for Onix1 v0.6.0 and earlier sessions the distances between shanks are
corrected (70 µm per gap).

To support another probe: add its name to `PROBE_NAMES` if its probe.json has no part number, and check
how its acquisition software numbers the contacts (`catalog_ids()`).

Parameter `probe correction` (`--probe-correction true|false`, default `true`, last positional
argument): `false` keeps the uploaded probe.

Tests (synthetic probes, no S3): `python -m pytest tests`, with SpikeInterface 0.105.2 and
probeinterface 0.5.0.
