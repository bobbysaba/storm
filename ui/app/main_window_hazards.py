"""SPC outlooks, watches, MDs, NWS warnings, the legend and outlook text."""

import json
import threading
from PyQt6.QtCore import QSettings
from data.fetchers.hazard_fetcher import HazardFetcher
from data.hazards import discussion


class MainWindowHazardsMixin:

    def _init_hazards(self):
        self._hazard_fetcher = HazardFetcher(parent=self)
        self._hazard_feed = self._hazard_fetcher.feed
        self.hazard_controls.spc_day_changed.connect(self._on_spc_day_changed)
        self.hazard_controls.spc_mode_changed.connect(self._on_spc_mode_changed)
        self.hazard_controls.spc_watches_toggled.connect(self._on_spc_watches_toggled)
        self.hazard_controls.spc_mds_toggled.connect(self._on_spc_mds_toggled)
        self.hazard_controls.nws_warnings_toggled.connect(self._on_nws_warnings_toggled)
        self.hazard_controls.nws_filter_changed.connect(self._on_nws_filter_changed)
        self.hazard_controls.cwa_toggled.connect(self._on_cwa_toggled)
        self.hazard_controls.fetch_requested.connect(self._on_hazard_fetch_requested)

        self._hazard_fetcher.spc_received.connect(self._on_spc_received)
        self._hazard_fetcher.nws_received.connect(self._on_nws_received)
        self._hazard_fetcher.nws_raw_phenoms_received.connect(self._on_nws_raw_phenoms)
        self._hazard_fetcher.spc_watches_received.connect(self._on_spc_watches_received)
        self._hazard_fetcher.spc_mds_received.connect(self._on_spc_mds_received)
        self._hazard_fetcher.fetch_error.connect(self._on_hazard_error)
        self._hazard_fetcher.connectivity_changed.connect(self._on_hazard_connectivity)

        self.map_widget.feature_clicked.connect(self._on_spc_feature_clicked)

        # load persisted NWS filter selections from QSettings and apply.
        try:
            s = QSettings()
            stored = s.value("nws/filters", None, type=str)
            # stored is comma-separated string or None
            if stored:
                codes = {c.strip().upper() for c in stored.split(",") if c.strip()}
            else:
                codes = None
            # programmatically set controls and emit handler so fetcher/font updates.
            self.hazard_controls.set_nws_filter_selected(codes, emit=True)
        except Exception:
            pass

        self._hazard_feed.start()

    def _on_hazard_error(self, msg: str):
        self._layer_status["hazards"].mark_error(msg)

    def _on_hazard_connectivity(self, online: bool):
        self.hazard_indicator.setVisible(not online)
        self._layout_overlays()

    def _on_spc_received(
        self,
        cat_str: str,
        wind_str: str,
        hail_str: str,
        tor_str: str,
        prob_str: str = '{"type":"FeatureCollection","features":[]}',
        sig_str: str = '{"type":"FeatureCollection","features":[]}',
    ):
        self._on_hazard_data_received()
        self.map_widget.set_spc_geojson(cat_str, wind_str, hail_str, tor_str, prob_str, sig_str)

    def _on_nws_raw_phenoms(self, phenoms: set):
        """Update the legend phenom set from the raw (unfiltered) NWS data.

        Keeping this separate from _on_nws_received ensures that toggling a
        phenom off in the legend doesn't remove its button — the user needs
        the button to be able to re-enable it.
        """
        self._nws_active_phenoms = phenoms or set()
        self._update_hazard_legend()

    def _on_nws_received(self, warnings_str: str):
        self._on_hazard_data_received()
        self.map_widget.set_nws_warnings_geojson(warnings_str)

    def _on_spc_watches_received(self, watches_str: str):
        self._on_hazard_data_received()
        self.map_widget.set_spc_watches_geojson(watches_str)

    def _on_spc_mds_received(self, mds_str: str):
        self._on_hazard_data_received()
        self.map_widget.set_spc_mds_geojson(mds_str)

    def _on_hazard_data_received(self):
        self._layer_status["hazards"].mark_success()
        txt = self.status_msg_label.text()
        if txt.startswith("Fetching ") or txt.startswith("Refreshing "):
            self.status_msg_label.setText("")
            self._layout_overlays()

    def _on_hazard_fetch_requested(self):
        self.status_msg_label.setText("Refreshing hazards…")
        self._layout_overlays()
        self._hazard_feed.fetch_now()

    def _on_nws_filter_changed(self, codes: set[str] | None):
        """Apply user-selected NWS phenom filter (codes: set of uppercase phenom strings).

        Also persist selection to QSettings so it survives restarts.
        """
        if not hasattr(self, "_hazard_feed"):
            return
        # none or empty set => no filter (show all)
        self._hazard_feed.set_nws_filter(codes if codes else None)
        # persist to settings as comma-separated string (or empty to clear)
        try:
            s = QSettings()
            if codes:
                s.setValue("nws/filters", ",".join(sorted(codes)))
            else:
                s.remove("nws/filters")
        except Exception:
            pass
        # re-emit or fetch to update the map immediately.
        if self._hazard_feed.is_nws_fresh():
            self._hazard_feed.emit_cached_nws()
        else:
            self._hazard_feed.fetch_now()

    def _on_spc_mds_toggled(self, enabled: bool):
        self._set_layer_active("spc_mds", enabled)
        self._hazard_feed.set_spc_mds_enabled(enabled)
        self.map_widget.set_spc_mds_visible(enabled)
        if enabled:
            if self._hazard_feed.is_mds_fresh():
                self._hazard_feed.emit_cached_mds()
            else:
                self.status_msg_label.setText("Fetching SPC MDs…")
                self._layout_overlays()
                self._hazard_feed.fetch_now()
        self._update_hazard_legend()

    def _update_hazard_legend(self):
        """Recompute which hazard layers are active and update the pill legend."""
        if not hasattr(self, "_hazard_feed"):
            # archive mode: derive active layers from hazard_controls button states.
            hc = self.hazard_controls
            active = []
            if hc._btn_outlook.isChecked():
                active.append("spc-cat")
            for k in ("tor", "wind", "hail", "prob", "sig"):
                btn = getattr(hc, f"_btn_{k}")
                if btn.isChecked():
                    active.append(f"spc-{k}")
            if hc._btn_watches.isChecked():
                active.append("spc-watches")
            if hc._btn_nws_warnings.isChecked():
                active.append("nws-warnings")
            hc.update_legend(active, nws_phenoms=self._nws_active_phenoms)
            self._request_layout()
            return
        active = self._hazard_feed.active_layers()
        self.hazard_controls.update_legend(active, nws_phenoms=self._nws_active_phenoms)
        self._request_layout()

    def _on_spc_feature_clicked(self, payload: str):
        """Handle a click on one or more overlapping hazard polygons."""
        try:
            raw = json.loads(payload)
        except (json.JSONDecodeError, ValueError):
            return

        # in ARCHIVE the text has to come from the archive time, not now
        archive_ts = (
            self._time_ctrl.current_time.strftime("%Y-%m-%dT%H:%M:%SZ")
            if self._archive and hasattr(self, "_time_ctrl") else None
        )
        fetch_targets = discussion.targets(raw, self.hazard_controls.current_spc_day(), archive_ts)
        if not fetch_targets:
            return

        self._fetch_generation += 1
        gen = self._fetch_generation
        self.outlook_panel.show_loading([t[0] for t in fetch_targets])
        self._layout_overlays()
        for title, kind, identifier in fetch_targets:
            threading.Thread(
                target=self._fetch_outlook_text,
                args=(gen, title, kind, identifier),
                daemon=True,
            ).start()

    def _fetch_outlook_text(self, generation: int, title: str, kind: str, identifier: str | None):
        """Runs in a background thread; the text reaches the panel by signal."""
        text = discussion.fetch_text(kind, identifier, archive=self._archive)
        self._panel_text_ready.emit(generation, title, text)

    def _on_panel_text_ready(self, generation: int, title: str, text: str):
        if generation == self._fetch_generation:
            self.outlook_panel.show_text(title, text)

    def _on_spc_day_changed(self, day: int):
        self._hazard_feed.set_spc_day(day)

    def _on_spc_mode_changed(self, mode: str):
        self._set_layer_active("spc_outlook", mode == "outlook")
        self._set_layer_active("spc_tor",     mode == "tor")
        self._set_layer_active("spc_wind",    mode == "wind")
        self._set_layer_active("spc_hail",    mode == "hail")
        self._set_layer_active("spc_prob",    mode == "prob")
        self._set_layer_active("spc_sig",     mode == "sig")
        outlook_on = mode == "outlook"
        for key in ("MRGL", "SLGHT", "ENH", "MDT", "HIGH"):
            self._hazard_feed.set_spc_category_enabled(key, outlook_on)
            self.map_widget.set_spc_category_visible(key, outlook_on)

        for key in ("tor", "wind", "hail", "prob", "sig"):
            on = mode == key
            self._hazard_feed.set_spc_product_enabled(key, on)
            self.map_widget.set_spc_product_visible(key, on)

        if mode:
            _spc_labels = {
                "outlook": "SPC outlook", "tor": "SPC tornado",
                "wind": "SPC wind", "hail": "SPC hail",
                "prob": "SPC probability", "sig": "SPC significant",
            }
            _fetch_label = f"Fetching {_spc_labels.get(mode, 'SPC')}…"
            needs_refresh = False
            if mode == "outlook":
                needs_refresh = not self._hazard_feed.spc_category_cached()
            elif mode in ("tor", "wind", "hail", "prob", "sig"):
                needs_refresh = not self._hazard_feed.spc_product_cached(mode)
            if needs_refresh:
                self._hazard_feed.force_spc_refresh()
                self.status_msg_label.setText(_fetch_label)
                self._layout_overlays()
                self._hazard_feed.fetch_now()
            elif self._hazard_feed.is_spc_fresh():
                self._hazard_feed.emit_cached_spc()
            else:
                self.status_msg_label.setText(_fetch_label)
                self._layout_overlays()
                self._hazard_feed.fetch_now()
        self._update_hazard_legend()

    def _on_spc_watches_toggled(self, enabled: bool):
        self._set_layer_active("spc_watches", enabled)
        self._hazard_feed.set_spc_watches_enabled(enabled)
        self.map_widget.set_spc_watches_visible(enabled)
        if enabled:
            if self._hazard_feed.is_watches_fresh():
                self._hazard_feed.emit_cached_watches()
            else:
                self.status_msg_label.setText("Fetching SPC watches…")
                self._layout_overlays()
                self._hazard_feed.fetch_now()
        self._update_hazard_legend()

    def _on_nws_warnings_toggled(self, enabled: bool):
        self._set_layer_active("nws_warnings", enabled)
        self._hazard_feed.set_nws_enabled(enabled)
        self.map_widget.set_nws_warnings_visible(enabled)
        if enabled:
            if self._hazard_feed.is_nws_fresh():
                self._hazard_feed.emit_cached_nws()
            else:
                self.status_msg_label.setText("Fetching NWS warnings…")
                self._layout_overlays()
                self._hazard_feed.fetch_now()
        self._update_hazard_legend()

    def _on_cwa_toggled(self, enabled: bool):
        """Toggle the CWA overlay; the map loads the static GeoJSON on first show."""
        self._set_layer_active("cwa", enabled)
        self.map_widget.set_cwa_visible(enabled)
