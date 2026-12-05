"""VAD time-height grid tests."""
from datetime import datetime, timedelta, timezone

import numpy as np

from core.vad import VADProfile, VADSet, time_height_grid

T0 = datetime(2026, 5, 17, 19, 0, tzinfo=timezone.utc)


def _profile(minutes, heights=(300.0, 600.0, 900.0), speed=20.0, direction=180.0):
    n = len(heights)
    return VADProfile(T0 + timedelta(minutes=minutes), "TLX", np.array(heights, float),
                      np.full(n, direction), np.full(n, speed))


def test_profiles_share_one_height_grid_without_extrapolation():
    vs = VADSet([_profile(0, (300, 600, 900)), _profile(5, (300, 600))])
    grid = time_height_grid(vs, dz_m=150.0)
    assert grid.u_kt.shape == (len(grid.heights_m), 2)
    top = np.argmin(np.abs(grid.heights_m - 900.0))
    assert np.isfinite(grid.speed_kt[top, 0]) and np.isnan(grid.speed_kt[top, 1])   # 2nd stops at 600 m
    assert np.allclose(grid.speed_kt[np.isfinite(grid.speed_kt)], 20.0)
    assert np.allclose(grid.v_kt[np.isfinite(grid.v_kt)], 20.0)       # from the south: v positive


def test_a_lone_profile_beside_a_gap_stays_narrow():
    # NEXRAD VADs every ~5 min, then a missing hour
    vs = VADSet([_profile(0), _profile(5), _profile(10), _profile(70), _profile(75)])
    edges, column = time_height_grid(vs).column_edges()
    assert list(column) == [0, 1, 2, -1, 3, 4]                          # the gap is its own empty column
    widths = np.diff(edges)
    assert widths[column == 2][0] <= 5 * 60 + 1e-6                      # at most one spacing wide
    assert widths[column == -1][0] > 30 * 60                            # the gap stays empty


def test_no_usable_profiles_gives_no_grid():
    assert time_height_grid(VADSet([_profile(0, heights=(300.0,))])) is None
