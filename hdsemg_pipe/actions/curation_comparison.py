"""Before/after comparison for the manual curation step.

Compares a decomposition file before manual editing with the edited result,
on three levels: the whole file, each grid/muscle (port), each motor unit.

Metrics per level: number of MUs, SIL, PNR, CoVISI (all from
DecompositionFile.compute_reliability, so they use the backend chosen in
Settings) and r(CST, GA): the Pearson correlation between the smoothed
cumulative spike train and the global amplitude of the grid's EMG
(hdsemg_shared.global_parameters.global_amplitude). Per MU the same
correlation is taken with that MU's own smoothed spike train.

EMG only ever comes from the *before* file; editing does not change it.
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Optional

import numpy as np

from hdsemg_pipe._log.log_config import logger
from hdsemg_pipe.actions.decomposition_file import (
    DecompositionFile,
    ReliabilityThresholds,
    _extract_raw_signal_for_port,
    _mat_to_emgfile_dict,
)

MATCH_TOL_S = 0.002  # discharges within 2 ms count as the same discharge
MATCH_MIN = 0.3      # share of common discharges to call two MUs the same
SMOOTH_S = 0.4       # Hann window for CST and per-MU rate (common choice in CST literature)


# -- small numeric helpers ---------------------------------------------------

def _smoothed_train(spikes, n_samples: int, fs: float) -> np.ndarray:
    train = np.zeros(n_samples)
    s = np.asarray(spikes, dtype=np.int64).ravel()
    s = s[(s >= 0) & (s < n_samples)]
    np.add.at(train, s, 1.0)
    win = np.hanning(max(int(SMOOTH_S * fs), 3))
    return np.convolve(train, win / win.sum(), mode="same")


def _corr(a: np.ndarray, b: Optional[np.ndarray]) -> float:
    if b is None:
        return math.nan
    n = min(len(a), len(b))
    if n < 3 or np.std(a[:n]) == 0 or np.std(b[:n]) == 0:
        return math.nan
    return float(np.corrcoef(a[:n], b[:n])[0, 1])


def _nanmean(values) -> float:
    arr = np.asarray([v for v in values if v is not None], dtype=float)
    arr = arr[~np.isnan(arr)]
    return float(arr.mean()) if arr.size else math.nan


def _overlap(a: np.ndarray, b: np.ndarray, tol: int) -> float:
    """Share of discharges two spike trains have in common (0..1)."""
    if len(a) == 0 or len(b) == 0:
        return 0.0
    b = np.sort(b)
    idx = np.clip(np.searchsorted(b, a), 1, len(b) - 1)
    near = np.minimum(np.abs(a - b[idx - 1]), np.abs(a - b[idx]))
    return float(np.sum(near <= tol)) / max(len(a), len(b))


# -- loading -----------------------------------------------------------------

def _load_spikes(dec: DecompositionFile) -> list[list[np.ndarray]]:
    """Discharge sample indices per port, per MU."""
    if dec.is_pkl:
        return [[np.asarray(d, dtype=np.int64).ravel() for d in port]
                for port in dec._pkl.get("discharge_times", [])]
    ef = _mat_to_emgfile_dict(dec.path, dec._mat_subtype) or {}
    return [[np.asarray(p, dtype=np.int64).ravel() for p in ef.get("MUPULSES", [])]]


def _mat_port_name(path: Path) -> str:
    """'..._8mm_5x13_2_VastusMedialisRight_muedit.mat' -> '8mm_5x13_2_VastusMedialisRight'."""
    m = re.search(r"(\d+mm_\d+x\d+(?:_\d+)?_[A-Za-z]+)_muedit", path.name)
    return m.group(1) if m else path.stem


def _load_emg(before: DecompositionFile) -> tuple[list[str], list[Optional[np.ndarray]], float]:
    """(port names, EMG per port as channels x samples, fs) from the before file."""
    if before.is_pkl:
        pkl = before._pkl
        names = [str(p) for p in pkl.get("ports", [])]
        n_ports = len(pkl.get("discharge_times", []))
        names += [f"Port {i + 1}" for i in range(len(names), n_ports)]
        emg = []
        for i in range(n_ports):
            df = _extract_raw_signal_for_port(pkl, i)
            emg.append(df.values.T if not df.empty else None)
        return names, emg, before.get_sampling_rate()

    import scipy.io as sio
    try:
        sig = sio.loadmat(str(before.path), squeeze_me=True, struct_as_record=False)["signal"]
        return [_mat_port_name(before.path)], [np.asarray(sig.data, dtype=float)], float(sig.fsamp)
    except Exception as exc:  # v7.3 or foreign MAT: metrics still work, GA does not
        logger.warning("Curation compare: no EMG in %s (%s)", before.path.name, exc)
        ef = _mat_to_emgfile_dict(before.path, before._mat_subtype) or {}
        return [_mat_port_name(before.path)], [None], float(ef.get("FSAMP", 2048.0))


def _global_amplitude(emg: Optional[np.ndarray], fs: float) -> Optional[np.ndarray]:
    if emg is None or emg.size == 0:
        return None
    try:
        from hdsemg_shared.global_parameters import global_amplitude
        # ponytail: monopolar over every channel the earlier steps kept; a real
        # electrode map only matters for SD/DD, which this check does not use.
        return global_amplitude(emg, [list(range(emg.shape[0]))], fs).amplitude
    except Exception as exc:
        logger.warning("Curation compare: global amplitude failed (%s)", exc)
        return None


# -- snapshot + comparison ---------------------------------------------------

def _snapshot(dec: DecompositionFile, gas: list, fs: float) -> list[list[dict]]:
    """Per port, per MU: {sil, pnr, covisi, n, r_ga, spikes}."""
    rel = dec.compute_reliability(ReliabilityThresholds())
    spikes = _load_spikes(dec)
    ports = []
    for p, port_spikes in enumerate(spikes):
        ga = gas[p] if p < len(gas) else None
        n_samples = len(ga) if ga is not None else int(max(
            (s.max() + 1 for s in port_spikes if len(s)), default=0))
        mus = []
        for m, s in enumerate(port_spikes):
            row = rel[(rel["port_index"] == p) & (rel["mu_index"] == m)] if len(rel) else rel
            get = (lambda k: float(row.iloc[0][k])) if len(row) else (lambda k: math.nan)
            mus.append({
                "sil": get("sil"), "pnr": get("pnr"), "covisi": get("covisi"),
                "n": len(s), "spikes": s,
                "r_ga": _corr(_smoothed_train(s, n_samples, fs), ga) if n_samples else math.nan,
            })
        ports.append(mus)
    return ports


def _aggregate(mus: list[dict], r_ga: float) -> dict:
    return {
        "n": len(mus),
        "sil": _nanmean(m["sil"] for m in mus),
        "pnr": _nanmean(m["pnr"] for m in mus),
        "covisi": _nanmean(m["covisi"] for m in mus),
        "r_ga": r_ga,
    }


def _cst_r(mus: list[dict], ga: Optional[np.ndarray], fs: float) -> float:
    if ga is None or not mus:
        return math.nan
    return _corr(_smoothed_train(np.concatenate([m["spikes"] for m in mus]), len(ga), fs), ga)


def _match(before: list[dict], after: list[dict], tol: int) -> list[tuple]:
    """Pair MUs by shared discharges. Returns (before_idx|None, after_idx|None)."""
    pairs = sorted(
        ((_overlap(a["spikes"], b["spikes"], tol), i, j)
         for i, b in enumerate(before) for j, a in enumerate(after)),
        reverse=True,
    )
    used_b, used_a, out = set(), set(), []
    for score, i, j in pairs:
        if score < MATCH_MIN:
            break
        if i not in used_b and j not in used_a:
            used_b.add(i), used_a.add(j)
            out.append((i, j))
    out += [(i, None) for i in range(len(before)) if i not in used_b]
    out += [(None, j) for j in range(len(after)) if j not in used_a]
    return sorted(out, key=lambda p: (p[0] if p[0] is not None else 10**6, p[1] or 0))


def _status(b: Optional[dict], a: Optional[dict]) -> str:
    if a is None:
        return "removed"
    if b is None:
        return "added"
    return "unchanged" if np.array_equal(b["spikes"], a["spikes"]) else "edited"


def compare(before_path, after_path) -> dict:
    """Before/after metrics for the whole file, each port and each MU.

    Returns:
        {"global": {"before": agg, "after": agg},
         "ports": [{"name", "before": agg, "after": agg,
                    "mus": [{"label", "status", "before": mu|None, "after": mu|None}]}]}
        where agg = {n, sil, pnr, covisi, r_ga} and mu = {sil, pnr, covisi, n, r_ga}.
    """
    before = DecompositionFile.load(Path(before_path))
    after = DecompositionFile.load(Path(after_path))

    names, emg, fs = _load_emg(before)
    gas = [_global_amplitude(e, fs) for e in emg]
    snap_b, snap_a = _snapshot(before, gas, fs), _snapshot(after, gas, fs)
    tol = max(1, int(MATCH_TOL_S * fs))

    ports = []
    for p in range(max(len(snap_b), len(snap_a))):
        mus_b = snap_b[p] if p < len(snap_b) else []
        mus_a = snap_a[p] if p < len(snap_a) else []
        ga = gas[p] if p < len(gas) else None
        rows = []
        for i, j in _match(mus_b, mus_a, tol):
            b = mus_b[i] if i is not None else None
            a = mus_a[j] if j is not None else None
            label = f"MU {i + 1}" if i is not None else f"MU new {j + 1}"
            if i is not None and j is not None and i != j:
                label += f" (now {j + 1})"
            rows.append({"label": label, "status": _status(b, a), "before": b, "after": a})
        ports.append({
            "name": names[p] if p < len(names) else f"Port {p + 1}",
            "before": _aggregate(mus_b, _cst_r(mus_b, ga, fs)),
            "after": _aggregate(mus_a, _cst_r(mus_a, ga, fs)),
            "mus": rows,
        })

    def _global(side: str) -> dict:
        n = sum(p[side]["n"] for p in ports)
        # ponytail: unweighted mean over ports; weight by MU count if grids differ a lot
        return {"n": n, **{k: _nanmean(p[side][k] for p in ports)
                           for k in ("sil", "pnr", "covisi", "r_ga")}}

    return {"global": {"before": _global("before"), "after": _global("after")}, "ports": ports}


if __name__ == "__main__":  # self-check for the pure helpers
    fs = 2000.0
    a = np.arange(100, 20000, 200)
    assert _overlap(a, a + 2, 4) == 1.0 and _overlap(a, a + 50, 4) == 0.0
    mus_b = [{"spikes": a}, {"spikes": a + 100}]
    mus_a = [{"spikes": a + 100}]                       # MU 1 deleted, MU 2 kept
    assert _match(mus_b, mus_a, 4) == [(0, None), (1, 0)]
    assert _status(mus_b[1], mus_a[0]) == "unchanged" and _status(mus_b[0], None) == "removed"
    ga = _smoothed_train(a, 20000, fs)
    assert _corr(_smoothed_train(a, 20000, fs), ga) > 0.99
    print("curation_comparison self-check ok")
