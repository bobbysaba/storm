"""Tests for ui.sounding.params._key_params — the sounding window's values."""

from datetime import datetime, timezone

import numpy as np
import pytest

from core.sounding import Sounding
from core.storm_motion import StormMotion
from ui.sounding.params import _key_params


def _profile():
    """A 6.5 °C/km atmosphere with veering, strengthening wind."""
    height = np.linspace(300, 16000, 60)
    temperature = 30 - 6.5 * (height - 300) / 1000
    return Sounding(
        lat=35.22, lon=-97.44, valid_time=datetime(2026, 6, 21, 0, tzinfo=timezone.utc),
        slot_offset=0, label="F0",
        pressure=np.linspace(1000, 100, 60), temperature=temperature,
        dewpoint=temperature - np.linspace(5, 40, 60),
        u_wind=np.linspace(5, 30, 60), v_wind=np.linspace(10, 5, 60), height=height,
    )


def test_scalar_row():
    params = _key_params(_profile())
    assert params["lr75"] == pytest.approx(6.5, abs=0.05)
    assert params["lr03"] == pytest.approx(6.5, abs=0.05)
    for key in ("sfc_the", "pw", "conv_t", "ehi", "cape3km"):
        assert params[key] is not None and np.isfinite(params[key])
    # the Bunkers values are still there beside the new ones
    assert params["srh01"] is not None and params["scp"] is not None


def test_observed_motion_srh_only_with_a_track():
    assert "srh01_obs" not in _key_params(_profile())
    params = _key_params(_profile(), StormMotion(10.0, 5.0))
    assert {"srh_500_obs", "srh01_obs", "srh03_obs"} <= params.keys()
    assert params["srh01_obs"] != params["srh01"]
