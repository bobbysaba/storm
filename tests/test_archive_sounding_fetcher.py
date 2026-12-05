"""Archive soundings have no HRRR source (Open-Meteo's historical HRRR was dropped)."""
from datetime import datetime, timezone

import pytest

from archive.fetchers.sounding_archive_fetcher import ArchiveSoundingFeed as ArchiveSoundingFetcher
from core.sounding import SoundingSet
from session.sounding import SoundingSession


def test_archive_fetcher_has_no_model_sounding():
    assert not hasattr(ArchiveSoundingFetcher, "fetch_model_sounding")


@pytest.mark.parametrize("archive, expect_hrrr", [(True, False), (False, True)])
def test_obs_sounding_offers_hrrr_comparison_only_live(archive, expect_hrrr):
    session = SoundingSession(archive=archive)
    sset = SoundingSet(lat=35.2, lon=-97.4, elevation=357.0,
                       fetch_time=datetime(2019, 6, 8, 0, tzinfo=timezone.utc),
                       soundings=[], source="obs")
    assert ("hrrr" in session.available_sources(sset)) is expect_hrrr
