"""SoundingSession: modes, what a click fetches, comparison pills, refetching."""
from datetime import datetime, timezone
from types import SimpleNamespace

from core.events import Event
from core.sounding import SoundingSet
from session import sounding
from session.sounding import SoundingSession, source_id

T0 = datetime(2024, 4, 27, 20, 0, tzinfo=timezone.utc)


class Feed:
    """A fetcher: records what it was asked, and its two events."""

    def __init__(self, **extra):
        self.sounding_ready, self.fetch_error = Event(), Event()
        self.calls = []
        self.__dict__.update(extra)

    def fetch(self, *args):
        self.calls.append(args)


class Sources(Feed):
    def __init__(self, **sources):
        super().__init__()
        self.sources = sources


def sset(source="hrrr", lat=35.0, lon=-97.0):
    return SoundingSet(lat=lat, lon=lon, elevation=300.0, fetch_time=T0, soundings=[], source=source)


class Later:
    def __init__(self):
        self.calls = []

    def __call__(self, delay_s, callback):
        self.calls.append((delay_s, callback))

    def run(self):
        calls, self.calls = self.calls, []
        for _delay, callback in calls:
            callback()


def make(archive=False, shown=lambda: None, **feeds):
    feeds.setdefault("hrrr", Feed())
    feeds.setdefault("obs", Feed())
    later = Later()
    session = SoundingSession(archive=archive, shown=shown, provider_label=lambda: "NSSL",
                              schedule=later, **feeds)
    got = []
    for name in SoundingSession.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    return session, got, later


def kinds(got, name):
    return [g[1:] for g in got if g[0] == name]


def test_live_modes_set_the_map_and_prompt():
    session, got, _ = make(provider=Feed())
    session.set_mode("hrrr")                 # not active yet: ignored
    assert got == []
    session.activate("hrrr")
    assert kinds(got, "map_mode") == [("hrrr",)] and kinds(got, "prompt") == [("HRRR sounding — click map",)]
    session.set_mode("obs")
    assert kinds(got, "map_mode")[-1] == ("obs",)
    session.deactivate()
    assert kinds(got, "map_mode")[-1] == ("off",)
    session.set_mode("hrrr")                 # closed again: ignored
    assert kinds(got, "map_mode")[-1] == ("off",)


def test_provider_mode_fetches_the_providers_soundings():
    provider = Feed()
    session, got, _ = make(provider=provider)
    session.activate("provider")
    assert kinds(got, "map_mode") == [("off",)] and provider.calls == [()]
    assert kinds(got, "notice") == [("Fetching NSSL soundings…",)]


def test_source_mode_fetches_that_source():
    sources = Sources(a=SimpleNamespace(id="a", name="Mesonet A", refresh_min=10))
    session, got, _ = make()
    session.attach_sources(sources, Sources())
    session.activate("source:a")
    assert sources.calls == [("a",)] and kinds(got, "notice") == [("Fetching Mesonet A…",)]
    session.fetch_source("source:missing")   # unknown: nothing
    assert sources.calls == [("a",)]


def test_a_click_fetches_that_point_or_station():
    session, got, _ = make()
    session.click_map(35.5, -97.5)
    session.click_station("OUN", "Norman", 35.2, -97.4, 357.0)
    assert session._hrrr.calls == [(35.5, -97.5)]
    assert session._obs.calls == [("OUN", "Norman", 35.2, -97.4, 357.0)]
    assert kinds(got, "notice") == [("Fetching HRRR sounding…",), ("Fetching OBS sounding OUN…",)]


def test_archive_station_click_uses_the_archive_clock_fetcher():
    class Archive(Feed):
        uas_name = ""

        def fetch_obs_sounding(self, *args):
            self.calls.append(args)

        def fetch_provider_sounding(self):
            self.calls.append("provider")

        def fetch_uas(self):
            self.calls.append("uas")

    archive = Archive()
    session, got, _ = make(archive=True, hrrr=None, obs=None)
    session.attach_archive(archive)
    session.click_station("OUN", "Norman", 35.2, -97.4, 357.0)
    assert archive.calls == [("OUN", 35.2, -97.4, 357.0)]
    session.activate("provider")
    assert archive.calls[-1] == "provider" and kinds(got, "notice")[-1] == ("Fetching NSSL soundings…",)
    session.activate("obs")
    assert kinds(got, "map_mode")[-1] == ("obs",)
    session.activate("uas")
    assert kinds(got, "prompt")[-1] == ("UAS profiles",) and archive.calls[-1] == "uas"


def test_arrival_clears_the_notice_and_offers_comparisons(monkeypatch):
    monkeypatch.setattr(sounding, "nearest_obs_station", lambda lat, lon: {"station_id": "OUN"})
    session, got, _ = make()
    feed = session._hrrr
    feed.sounding_ready.emit(sset("hrrr"))
    assert kinds(got, "notice") == [("",)]
    loaded = kinds(got, "loaded")[0]
    assert loaded[1] == {"obs": {"station_id": "OUN"}}


def test_errors_name_the_mode():
    session, got, _ = make()
    session._hrrr.fetch_error.emit("timeout")
    archive, got_archive, _ = make(archive=True)
    archive.report_error("No archive time set")
    assert kinds(got, "notice") == [("Sounding error: timeout",)]
    assert kinds(got_archive, "notice") == [("Sounding: No archive time set",)]


def test_provider_sets_are_remembered_and_offered_when_near():
    session, got, _ = make()
    session.receive(sset("provider", lat=35.0, lon=-97.0))
    assert session.last_provider is not None
    session.receive(sset("hrrr", lat=35.01, lon=-97.01))
    assert "provider" in kinds(got, "loaded")[-1][1]
    session.receive(sset("hrrr", lat=45.0, lon=-80.0))       # far away
    assert "provider" not in kinds(got, "loaded")[-1][1]


def test_source_sets_are_offered_to_nearby_sounding():
    sources = Sources(a=SimpleNamespace(id="a", name="A", refresh_min=1))
    session, got, _ = make()
    session.attach_sources(sources, Sources())
    session.receive(sset("source:a", lat=35.0, lon=-97.0))
    session.receive(sset("hrrr", lat=35.0, lon=-97.0))
    assert "source:a" in kinds(got, "loaded")[-1][1]


def test_comparison_requests():
    comp_hrrr, comp_obs, comp_provider = Feed(), Feed(), Feed()
    session, got, _ = make(comp_hrrr=comp_hrrr, comp_obs=comp_obs, comp_provider=comp_provider)
    session.request_comparison("hrrr", {"lat": 0.0, "lon": 0.0})        # no place: nothing
    session.request_comparison("hrrr", {"lat": 35.0, "lon": -97.0})
    session.request_comparison("obs", {})                                # no station: nothing
    session.request_comparison("obs", {"station_id": "OUN", "name": "Norman", "lat": 35.2,
                                       "lon": -97.4, "elev": 357.0})
    session.request_comparison("provider", {})
    assert comp_hrrr.calls == [(35.0, -97.0)]
    assert comp_obs.calls == [("OUN", "Norman", 35.2, -97.4, 357.0)]
    assert comp_provider.calls == [()]
    assert kinds(got, "notice") == [("Fetching HRRR comparison sounding…",),
                                    ("Fetching OBS comparison sounding OUN…",),
                                    ("Fetching NSSL comparison sounding…",)]


def test_a_comparison_arrives_as_compared():
    comp = Feed()
    session, got, _ = make(comp_hrrr=comp)
    arrived = sset("hrrr")
    comp.sounding_ready.emit(arrived)
    assert kinds(got, "compared") == [(arrived,)] and kinds(got, "loaded") == []


def test_provider_set_refetches_while_the_viewer_shows_it():
    provider = Feed()
    showing = [None]
    session, got, later = make(provider=provider, shown=lambda: showing[0])
    arrived = sset("provider")
    session.receive(arrived)
    assert len(later.calls) == 1 and later.calls[0][0] == 300
    showing[0] = arrived
    later.run()
    assert provider.calls == [()] and len(later.calls) == 1            # fetched, and armed again
    showing[0] = None                                                   # viewer closed
    later.run()
    assert provider.calls == [()] and not later.calls


def test_a_newer_set_replaces_the_pending_refetch():
    provider = Feed()
    arrived = sset("provider")
    session, _, later = make(provider=provider, shown=lambda: arrived)
    session.receive(arrived)
    session.receive(arrived)
    later.run()                                  # the first timer is stale; only one refetch
    assert provider.calls == [()]


def test_archive_never_refetches_and_stop_drops_pending():
    session, _, later = make(archive=True, provider=Feed())
    session.receive(sset("provider"))
    assert not later.calls
    live, _, later = make(provider=Feed(), shown=lambda: sset("provider"))
    live.receive(sset("provider"))
    live.stop()
    later.run()
    assert live._provider.calls == []


def test_source_set_refetches_every_refresh_min():
    sources = Sources(a=SimpleNamespace(id="a", name="A", refresh_min=10))
    arrived = sset("source:a")
    session, _, later = make(shown=lambda: arrived)
    session.attach_sources(sources, Sources())
    session.receive(arrived)
    assert later.calls[0][0] == 600
    later.run()
    assert sources.calls == [("a",)]


def test_source_id():
    assert source_id("source:abc") == "abc" and source_id("hrrr") == ""
