import sqlite3

import ui.map.html as html


def _tiles(path):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
    conn.execute("INSERT INTO tiles VALUES (0, 0, 0, x'01')")
    conn.commit()
    conn.close()


def test_local_tiles_are_served_from_the_base(tmp_path, monkeypatch):
    path = tmp_path / "storm.mbtiles"
    _tiles(path)
    monkeypatch.setattr(html, "TILES_PATH", str(path))
    assert html.basemap_source() == "local"
    page = html.build_map_html("http://localhost", "")
    assert 'tiles: ["http://localhost/tiles/{z}/{x}/{y}.pbf"],' in page
    assert html.ONLINE_TILEJSON not in page
    assert "__TILE_URL__" not in page


def test_missing_tiles_use_the_online_base_map(tmp_path, monkeypatch):
    path = tmp_path / "storm.mbtiles"
    monkeypatch.setattr(html, "TILES_PATH", str(path))
    assert html.basemap_source() == "online"
    page = html.build_map_html("http://localhost", "")
    assert f'url: "{html.ONLINE_TILEJSON}",' in page
    assert "__TILE_URL__" not in page
    assert not path.exists()            # checking never creates the file


def test_empty_tiles_file_counts_as_missing(tmp_path, monkeypatch):
    path = tmp_path / "storm.mbtiles"
    path.write_bytes(b"")
    monkeypatch.setattr(html, "TILES_PATH", str(path))
    assert html.basemap_source() == "online"


def test_server_uses_its_own_tiles_directory(tmp_path, monkeypatch):
    tiles_dir = tmp_path / "app_tiles"
    tiles_dir.mkdir()
    _tiles(tiles_dir / "storm.mbtiles")
    monkeypatch.setattr(html, "TILES_PATH", str(tmp_path / "missing.mbtiles"))
    page = html.build_map_html("http://localhost", "", tiles_dir=tiles_dir)
    assert 'tiles: ["http://localhost/tiles/{z}/{x}/{y}.pbf"],' in page
    assert "Some local map tiles could not be loaded" in page


def test_unreadable_tiles_fall_back_online(tmp_path):
    path = tmp_path / "storm.mbtiles"
    path.write_bytes(b"not a database")
    page = html.build_map_html("http://localhost", "", tiles_dir=tmp_path)
    assert f'url: "{html.ONLINE_TILEJSON}",' in page
    assert "The online basemap could not be loaded" in page
