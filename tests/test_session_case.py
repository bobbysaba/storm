"""CaseSession and the case-package helpers: exporting, and what opening a package does."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from core import case_package, package_sources, provenance
from core.storm_track import StormTrack, TrackPoint, track_csv_text
from session.case import (
    CaseSession, ExportJob, SessionRestart, default_frame, export_filename, export_result,
    iso, parse_iso,
)

UTC = timezone.utc
T0 = datetime(2024, 4, 27, 20, 0, tzinfo=UTC)
WINDOW = (datetime(2024, 4, 27, 0, tzinfo=UTC), datetime(2024, 4, 28, 3, tzinfo=UTC))


@pytest.fixture(autouse=True)
def clean():
    provenance.reset(active=True)
    package_sources.deactivate()
    yield
    package_sources.deactivate()
    provenance.reset(active=False)


def test_times_round_trip():
    assert iso(T0) == "2024-04-27T20:00:00Z"
    assert parse_iso("2024-04-27T20:00:00Z") == T0


def test_the_default_frame_follows_the_track_or_the_clock():
    assert default_frame(WINDOW, [], T0) == (T0 - timedelta(hours=1), T0 + timedelta(hours=1))
    track = [T0 + timedelta(hours=8), T0 + timedelta(hours=6)]
    # 02:00-04:00Z plus 30 min either side, cut at the window's 03Z end
    assert default_frame(WINDOW, track, T0) == (T0 + timedelta(hours=5, minutes=30), WINDOW[1])


def test_a_frame_with_no_room_is_the_whole_session():
    late = [WINDOW[1] + timedelta(hours=5)]
    assert default_frame(WINDOW, late, T0) == WINDOW


def test_the_export_is_named_for_the_day_radar_and_clock():
    case = {"radar_station": "KTLX", "clock_time": "2024-04-27T21:15:00Z"}
    assert export_filename(date(2024, 4, 27), case) == "STORM_case_20240427_KTLX_2115Z.zip"
    assert "noradar" in export_filename(date(2024, 4, 27), {**case, "radar_station": None})


def _make_package(tmp_path, case_overrides=None, track_points=None, data=None):
    case = {"session_date": "2024-04-27", "archive_time": "2024-04-27T20:00:00Z",
            "clock_time": "2024-04-27T21:15:00Z", "radar_station": "KTLX",
            "radar_product": "velocity", "radar_tilt_index": 1, "velocity": {"dealias": True}}
    case.update(case_overrides or {})
    tracks = []
    if track_points:
        track = tmp_path / "storm_20240427_track.csv"
        track.write_text(track_csv_text(track_points))
        tracks = [track]
    sources, kinds = [], set()
    if data:
        for url, payload in data.items():
            provenance.record("radar", url, payload)
        sources, kinds = provenance.snapshot(), {"radar"}
    return case_package.build(tmp_path / "case.zip", case=case, tracks=tracks, sources=sources,
                              include_kinds=kinds, fetch=provenance.kept_bytes)


class Host:
    def __init__(self, answers=(True,), track=None):
        self.answers, self.asked = list(answers), []
        self.track = track if track is not None else StormTrack()
        self.changed = 0
        self.session = CaseSession(
            session_day=lambda: T0.date(), ask=self._ask, track=lambda: self.track,
            track_changed=lambda: setattr(self, "changed", self.changed + 1))
        self.got = []
        for name in CaseSession.EVENTS:
            getattr(self.session, name).connect(lambda *a, _n=name: self.got.append((_n, *a)))

    def _ask(self, title, text, default_yes, cancel):
        self.asked.append((title, text, default_yes, cancel))
        return self.answers.pop(0)

    def events(self, name):
        return [g[1:] for g in self.got if g[0] == name]


def test_opening_restores_track_radar_clock_and_data(tmp_path):
    points = [TrackPoint(1, T0, 35.0, -98.0), TrackPoint(2, T0 + timedelta(minutes=30), 35.2, -97.6)]
    path = _make_package(tmp_path, track_points=points, data={"https://s3/a": b"A"})
    provenance.reset(active=True)
    h = Host()
    h.session.open_package(path)
    assert [(p.lat, p.lon) for p in h.track.points] == [(35.0, -98.0), (35.2, -97.6)] and h.changed == 1
    (case,), = h.events("radar")
    assert case["radar_station"] == "KTLX" and case["velocity"] == {"dealias": True}
    assert h.events("clock_to") == [(datetime(2024, 4, 27, 21, 15, tzinfo=UTC), 0)]
    assert package_sources.get("https://s3/a") == b"A"
    (text,), = h.events("message")
    assert text.startswith("Opened case package case.zip · track: 2 points · 1 data files")


def test_a_package_given_at_launch_moves_the_clock_after_startup_and_is_already_served(tmp_path):
    path = _make_package(tmp_path, data={"https://s3/a": b"A"})
    h = Host()
    h.session.open_package(path, at_start=True)
    assert h.events("clock_to")[0][1] == 400
    assert package_sources.active_package() is None            # the window served it before startup


def test_a_package_for_another_date_is_asked_about_and_not_opened_when_refused(tmp_path):
    path = _make_package(tmp_path, {"session_date": "2024-05-06"}, data={"https://s3/a": b"A"})
    h = Host(answers=[False])
    h.session.open_package(path)
    (title, text, default_yes, cancel), = h.asked
    assert "2024-05-06" in text and default_yes and cancel
    assert h.events("restart") == [] and package_sources.active_package() is None
    assert h.events("radar") == []


def test_a_package_for_another_date_reopens_storm_on_that_date(tmp_path):
    path = _make_package(tmp_path, {"session_date": "2024-05-06", "archive_time": "2024-05-06T21:30:00Z"})
    h = Host(answers=[True])
    h.session.open_package(path)
    assert h.events("restart") == [(SessionRestart(
        datetime(2024, 5, 6, 21, 30, tzinfo=UTC), str(path), launch_window=False),)]


def test_a_package_with_no_usable_date_is_a_warning(tmp_path):
    path = _make_package(tmp_path, {"session_date": "2024-05-06", "archive_time": "later"})
    h = Host()
    h.session.open_package(path)
    (title, text), = h.events("warn")
    assert title == "Open Case Package" and path.name in text and h.asked == []


def test_a_file_that_is_not_a_package_is_a_warning(tmp_path):
    bad = tmp_path / "x.zip"
    bad.write_bytes(b"nope")
    h = Host()
    h.session.open_package(bad)
    assert h.events("warn") and h.events("message") == []


def test_a_different_local_track_is_replaced_only_when_asked(tmp_path):
    path = _make_package(tmp_path, track_points=[TrackPoint(1, T0, 35.0, -98.0)])
    track = StormTrack()
    track.load([TrackPoint(1, T0, 36.0, -99.0), TrackPoint(2, T0 + timedelta(minutes=5), 36.1, -99.0)])
    h = Host(answers=[False, True], track=track)
    h.session.open_package(path)
    assert len(track) == 2 and h.changed == 0
    (_, text, default_yes, cancel), = h.asked
    assert "2 points" in text and "1 points" in text and not default_yes and not cancel
    h.session.open_package(path)
    assert [(p.lat, p.lon) for p in track.points] == [(35.0, -98.0)] and h.changed == 1
    assert track.can_undo()


def test_the_same_track_is_left_alone(tmp_path):
    points = [TrackPoint(1, T0, 35.0, -98.0)]
    path = _make_package(tmp_path, track_points=points)
    track = StormTrack()
    track.load(points)
    h = Host(answers=[], track=track)
    h.session.open_package(path)
    assert h.asked == [] and h.changed == 0 and not track.can_undo()


def test_without_a_track_the_package_track_is_not_imported(tmp_path):
    path = _make_package(tmp_path, track_points=[TrackPoint(1, T0, 35.0, -98.0)])
    h = Host()
    h.session._track = lambda: None
    assert h.session.import_track({"a.csv": b"x"}) == 0


def test_an_unreadable_track_is_skipped():
    h = Host()
    assert h.session.import_track({"a.csv": b"not,a,track"}) == 0
    assert h.session.import_track({}) == 0


def test_export_results_are_named():
    path = None
    job = ExportJob(path, {})
    job.path = SimpleNamespace(name="c.zip", __str__=lambda s: "c.zip")
    job.error = InterruptedError("export canceled")
    assert export_result(job) == ("canceled", "Case package export canceled")
    job.error = OSError("disk full")
    outcome, text = export_result(job)
    assert outcome == "failed" and "c.zip" in text and "disk full" in text


def test_an_export_runs_on_a_thread_and_reports_progress(tmp_path):
    provenance.record("radar", "https://s3/a", b"A")
    kwargs = dict(case={"session_date": "2024-04-27", "archive_time": "2024-04-27T20:00:00Z",
                        "clock_time": "2024-04-27T21:15:00Z"},
                  tracks=[], sources=provenance.snapshot(), include_kinds={"radar"}, time_frame=None)
    job = ExportJob(tmp_path / "out.zip", kwargs)
    job.start()
    job._thread.join(10)
    assert job.finished and job.error is None
    outcome, text = export_result(job)
    assert outcome == "saved" and "1 data file" in text and "out.zip" in text
