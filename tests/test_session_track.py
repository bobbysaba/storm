"""TrackSession: the storm track, its marker, and its saved file."""
from datetime import date, datetime, timedelta, timezone

import pytest

from core.storm_track import TrackPoint, read_track_csv, write_track_csv
from session.track import TrackSession

T0 = datetime(2024, 4, 27, 20, 0, tzinfo=timezone.utc)
DAY = date(2024, 4, 27)


@pytest.fixture
def tracks(tmp_path, monkeypatch):
    monkeypatch.setattr("core.workspace.TRACKS_ROOT", tmp_path / "storm_tracks")
    return tmp_path / "storm_tracks"


def make(clock=None, editing=True):
    clock = clock if clock is not None else [T0]
    session = TrackSession(lambda: DAY, lambda: clock[0],
                           lambda: {"radar_site": "KTLX", "product": "reflectivity"})
    session.editing = editing
    got = []
    for name in TrackSession.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    return session, got, clock


def names(got):
    return [g[0] for g in got]


def text(got):
    return [g[1] for g in got if g[0] == "notice"]


def test_edits_do_nothing_while_track_is_closed(tracks):
    session, got, _ = make(editing=False)
    session.add_point(35.0, -97.0)
    session.add_point_at_marker()
    session.undo()
    assert len(session) == 0 and got == [] and not tracks.exists()


def test_a_point_is_taken_at_the_clock_with_the_radar_on_screen_and_saved(tracks):
    session, got, _ = make()
    session.add_point(35.0, -97.0)
    (point,) = session.points
    assert (point.time, point.radar_site) == (T0, "KTLX")
    assert [p.lat for p in read_track_csv(tracks / "storm_20240427_track.csv")] == [35.0]
    assert names(got) == ["notice", "changed"] and "Track saved to" in text(got)[0]
    assert session.saved


def test_a_point_at_the_same_frame_is_moved_and_says_so(tracks):
    session, got, _ = make()
    session.add_point(35.0, -97.0)
    got.clear()
    session.add_point(35.5, -97.5)
    assert len(session) == 1 and session.points[0].lat == 35.5
    assert "moved point 1" in text(got)[0]


def test_a_drag_retimes_unless_alt_keeps_the_time(tracks):
    session, _, clock = make()
    session.add_point(35.0, -97.0)
    clock[0] = T0 + timedelta(minutes=5)
    session.move_point(1, 35.1, -97.1, keep_time=True)
    assert session.points[0].time == T0
    session.move_point(1, 35.2, -97.2, keep_time=False)
    assert session.points[0].time == clock[0]


def test_undo_redo_and_clear_are_one_step_each(tracks):
    session, got, clock = make()
    session.add_point(35.0, -97.0)
    clock[0] = T0 + timedelta(minutes=5)
    session.add_point(35.1, -97.1)
    session.undo()
    assert len(session) == 1
    session.redo()
    assert len(session) == 2
    got.clear()
    session.clear()
    assert len(session) == 0 and "Ctrl+Z" in text(got)[0]
    session.undo()
    assert len(session) == 2


def test_selection_ignores_a_point_that_is_not_there_and_delete_removes_the_selected(tracks):
    session, got, _ = make()
    session.add_point(35.0, -97.0)
    got.clear()
    session.select(99)
    assert session.selected_id is None and got == [("selection", None)]
    session.select(1)
    session.delete_selected()
    assert len(session) == 0


def test_the_marker_is_one_per_session_and_keeps_its_label(tracks):
    session, got, _ = make()
    session.add_marker(35.3, -97.3)
    session.rename_marker("  hook  ")
    session.add_marker(35.4, -97.4)
    assert session.marker_pos == {"lat": 35.4, "lon": -97.4, "label": "hook"}
    session.rename_marker("  ")
    assert session.marker_pos["label"] == "M1"
    session.remove_marker()
    assert session.marker_pos is None and got[-1] == ("marker", None)


def test_a_point_at_the_marker_needs_a_marker(tracks):
    session, got, _ = make()
    session.add_point_at_marker()
    assert "no marker" in text(got)[0] and len(session) == 0
    session.add_marker(35.3, -97.3)
    session.add_point_at_marker()
    assert (session.points[0].lat, session.points[0].lon) == (35.3, -97.3)


def test_the_session_opens_the_dates_saved_track_without_an_undo_step(tracks):
    write_track_csv([TrackPoint(1, T0, 35.0, -97.0), TrackPoint(2, T0 + timedelta(minutes=10), 35.1, -96.9)],
                    tracks / "storm_20240427_track.csv")
    session, got, _ = make()
    session.open_session_track()
    assert len(session) == 2 and not session.track.can_undo() and session.saved
    assert session.mean_motion() is not None
    assert "Storm track loaded (2 points" in text(got)[0] and names(got)[-1] == "changed"


def test_an_unreadable_file_is_kept_and_edits_save_beside_it(tracks):
    tracks.mkdir()
    bad = tracks / "storm_20240427_track.csv"
    bad.write_text("nothing,useful\n1,2\n")
    session, _, _ = make()
    session.open_session_track()
    session.add_point(35.0, -97.0)
    assert bad.read_text() == "nothing,useful\n1,2\n"
    assert len(read_track_csv(tracks / "storm_20240427_track_2.csv")) == 1
    assert session.file().name == "storm_20240427_track_2.csv"


def test_import_replaces_the_track_as_one_undoable_edit(tracks, tmp_path):
    session, got, _ = make()
    session.add_point(35.0, -97.0)
    other = tmp_path / "mesoview.csv"
    other.write_text("point_id,time,lat,lon,case_id\n1,2024-04-27 20:30:00,36,-96,T1\n"
                     "2,2024-04-27 20:40:00,36.1,-95.9,T1\n")
    session.import_path(other)
    assert [p.lat for p in session.points] == [36.0, 36.1]
    session.undo()
    assert [p.lat for p in session.points] == [35.0]
    got.clear()
    session.import_path(tmp_path / "missing.csv")
    assert "import failed" in text(got)[0] and len(session) == 1


def test_export_writes_a_copy_and_reports_a_failure(tracks, tmp_path):
    session, got, _ = make()
    session.add_point(35.0, -97.0)
    out = tmp_path / "out.csv"
    session.export(out)
    assert len(read_track_csv(out)) == 1
    got.clear()
    session.export(tmp_path)                  # a folder: can't be written as a file
    assert "export failed" in text(got)[0]


def test_the_tables_edits_apply_once_and_an_unchanged_table_does_nothing(tracks):
    session, got, _ = make()
    session.add_point(35.0, -97.0)
    got.clear()
    session.apply_points(list(session.points))
    assert got == []
    session.apply_points([TrackPoint(1, T0, 35.5, -97.0)])
    assert session.points[0].lat == 35.5 and "table edits applied (1 points)" in text(got)[0]


def test_commit_saves_points_replaced_from_outside(tracks):
    session, got, _ = make()
    session.track.load([TrackPoint(1, T0, 35.0, -97.0), TrackPoint(2, T0 + timedelta(minutes=5), 35.1, -97.0)])
    session.commit()
    assert len(read_track_csv(tracks / "storm_20240427_track.csv")) == 2 and "changed" in names(got)
