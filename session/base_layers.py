"""The optional base layers: NLCD land cover and the satellite basemap."""
from core.events import Event


class BaseLayersSession:
    """
    Events (on the thread of the command):
      layer_active(key, on): the layer pill's entry for a layer ("nlcd" or
          "satellite_basemap")
      nlcd_visible(on), nlcd_opacity(value): the land cover on the map
      basemap_visible(on): the satellite basemap on the map
    """

    EVENTS = ("layer_active", "nlcd_visible", "nlcd_opacity", "basemap_visible")

    def __init__(self):
        for name in self.EVENTS:
            setattr(self, name, Event())

    def nlcd_toggled(self, on: bool, opacity: float | None = None) -> None:
        """``opacity`` is the drawer's current setting, applied before it shows."""
        self.layer_active.emit("nlcd", on)
        if opacity is not None:
            self.nlcd_opacity.emit(opacity)
        self.nlcd_visible.emit(on)

    def nlcd_opacity_changed(self, opacity: float) -> None:
        self.nlcd_opacity.emit(opacity)

    def basemap_toggled(self, on: bool) -> None:
        self.layer_active.emit("satellite_basemap", on)
        self.basemap_visible.emit(on)
