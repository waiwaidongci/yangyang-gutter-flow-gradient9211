"""Synthetic ground-level outlet checks for fall maintenance."""

import numpy as np


def sample_rows():
    rng = np.random.default_rng(4235)
    rows = []
    for i in range(180):
        fill = float(rng.integers(0, 92))
        canopy = float(rng.integers(10, 86))
        bend = int(rng.integers(0, 5))
        slope = round(float(rng.uniform(0.7, 6.0)), 2)
        flush = float(rng.integers(16, 31))
        flow = (0.75 * flush + 0.62 * slope - 0.055 * fill - 0.009 * canopy
                - 1.1 * bend - 6.0 * (fill > 58) + rng.normal(0, .85))
        observed = i < 146
        if i in (153, 177):
            fill = 98.0
        rows.append({
            "id": f"outlet-{i + 1:03d}", "zone": ("courtyard", "library-side", "maple-walk")[i % 3],
            "basket_fill_pct": fill, "canopy_cover_pct": canopy, "bend_count": bend,
            "slope_pct": slope, "flush_rate_lpm": flush, "walk_minutes": float(rng.integers(2, 28)),
            "flow_lpm": round(float(max(0.0, flow)), 2) if observed else 0.0,
            "observed": int(observed),
        })
    return rows
