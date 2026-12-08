
import logging

import numpy as np
import metpy.calc as mpcalc
from metpy.units import units

from core import units as display_units
from core.sounding import Sounding
from ui.sounding.theme import _MUTED

log = logging.getLogger(__name__)


_THRESHOLDS: dict[str, list] = {
    "sbcape":    [(0, _MUTED), (500, "#f9ca24"), (1500, "#f0932b"), (3000, "#eb4d4b")],
    "mlcape":    [(0, _MUTED), (500, "#f9ca24"), (1500, "#f0932b"), (3000, "#eb4d4b")],
    "mucape":    [(0, _MUTED), (500, "#f9ca24"), (1500, "#f0932b"), (3000, "#eb4d4b")],
    "sbcin":     [(-250, "#eb4d4b"), (-150, "#f0932b"), (-75, "#f9ca24"), (-25, _MUTED)],
    "mlcin":     [(-250, "#eb4d4b"), (-150, "#f0932b"), (-75, "#f9ca24"), (-25, _MUTED)],
    "mucin":     [(-250, "#eb4d4b"), (-150, "#f0932b"), (-75, "#f9ca24"), (-25, _MUTED)],
    "srh_500":   [(0, _MUTED), (50,  "#f9ca24"), (100, "#f0932b"), (200, "#eb4d4b")],
    "srh01":     [(0, _MUTED), (100, "#f9ca24"), (200, "#f0932b"), (400, "#eb4d4b")],
    "srh03":     [(0, _MUTED), (150, "#f9ca24"), (300, "#f0932b"), (500, "#eb4d4b")],
    "shear_500": [(0, _MUTED), (10,  "#f9ca24"), (20,  "#f0932b"), (30,  "#eb4d4b")],
    "shear01":   [(0, _MUTED), (15,  "#f9ca24"), (25,  "#f0932b"), (35,  "#eb4d4b")],
    "shear03":   [(0, _MUTED), (20,  "#f9ca24"), (30,  "#f0932b"), (45,  "#eb4d4b")],
    "shear06":   [(0, _MUTED), (30,  "#f9ca24"), (40,  "#f0932b"), (50,  "#eb4d4b")],
    "srw_500":   [(0, _MUTED), (10,  "#f9ca24"), (20,  "#f0932b"), (30,  "#eb4d4b")],
    "srw01":     [(0, _MUTED), (15,  "#f9ca24"), (25,  "#f0932b"), (35,  "#eb4d4b")],
    "srw03":     [(0, _MUTED), (15,  "#f9ca24"), (25,  "#f0932b"), (35,  "#eb4d4b")],
    "srw06":     [(0, _MUTED), (15,  "#f9ca24"), (25,  "#f0932b"), (35,  "#eb4d4b")],
    "stp":       [(0, _MUTED), (1,   "#f9ca24"), (3,   "#f0932b"), (5,   "#eb4d4b"),
                  (8, "#c0392b")],
    "scp":       [(0, _MUTED), (2,   "#f9ca24"), (4,   "#f0932b"), (8,   "#eb4d4b")],
    "ehi":       [(0, _MUTED), (1,   "#f9ca24"), (2,   "#f0932b"), (3,   "#eb4d4b")],
    "cape3km":   [(0, _MUTED), (50,  "#f9ca24"), (100, "#f0932b"), (200, "#eb4d4b")],
    "lr75":      [(0, _MUTED), (7.0, "#f9ca24"), (8.0, "#f0932b"), (9.0, "#eb4d4b")],
    "lr03":      [(5, _MUTED), (7.0, "#f9ca24"), (8.0, "#f0932b"), (9.0, "#eb4d4b")],
    "sfc_the":   [(320, _MUTED), (335, "#f9ca24"), (350, "#f0932b"), (365, "#eb4d4b")],
    "pw":        [(0, _MUTED), (25,  "#f9ca24"), (38,  "#4fc3f7"), (50,  "#74b9ff")],
}


def _finite_float(value) -> float | None:
    try:
        out = float(value)
    except Exception:
        return None
    return out if np.isfinite(out) else None


def _convective_temperature_c(pres, temp, dewp, hgt=None) -> float | None:
    """Convective temperature in °C for MetPy API variants."""
    try:
        if hasattr(mpcalc, "ccl"):
            if hgt is None:
                _, _, conv_t = mpcalc.ccl(pres, temp, dewp)
            else:
                _, _, conv_t = mpcalc.ccl(pres, temp, dewp, height=hgt)
            return _finite_float(conv_t.to("degC").m)

        ccl_p, ccl_t = mpcalc.convective_condensation_level(pres, temp, dewp)
        conv_t_k = float(ccl_t.to("K").m) * (
            float(pres[0].to("hPa").m) / float(ccl_p.to("hPa").m)
        ) ** 0.2854
        return _finite_float(conv_t_k - 273.15)
    except Exception:
        return None


_SCALAR_PARAMS = [
    ("lr75",    "LR 700-500", "°C/km", _MUTED),
    ("lr03",    "LR 0-3 km",  "°C/km", _MUTED),
    ("sfc_the", "SFC θe",     "K",     "#ff9f43"),
    ("pw",      "PW",         "mm",    "#4ecdc4"),
    ("conv_t",  "Conv Temp",  display_units.temp_label(), "#ff9f43"),
    ("stp",     "STP",        "",      "#fd79a8"),
    ("scp",     "SCP",        "",      "#b39ddb"),
    ("ehi",     "EHI",        "",      "#fd79a8"),
    ("cape3km", "0-3km CAPE", "J/kg",  "#e17055"),
]

# pressure levels used for wind barbs and hodograph thinning.
_MANDATORY_PRES = np.array(
    [1000, 975, 950, 925, 900, 875, 850, 825, 800, 750, 700,
     650, 600, 550, 500, 450, 400, 350, 300, 250, 200, 150, 100],
    dtype=float
)

def _thin_to_mandatory(pres_arr: np.ndarray, tol: float = 15.0) -> np.ndarray:
    """Return sorted indices of levels closest to each mandatory pressure level.

    Skips a mandatory level if no data point falls within *tol* hPa of it.
    Each data index is included at most once.
    """
    indices: list[int] = []
    seen: set[int] = set()
    for mp in _MANDATORY_PRES:
        if mp > pres_arr[0] + tol or mp < pres_arr[-1] - tol:
            continue  # outside the sounding's pressure range
        i = int(np.argmin(np.abs(pres_arr - mp)))
        if np.abs(pres_arr[i] - mp) <= tol and i not in seen:
            seen.add(i)
            indices.append(i)
    return np.array(sorted(indices), dtype=int)


def _p_at_t(snd: Sounding, target_c: float) -> float | None:
    """Pressure (hPa) where temperature first crosses target_c °C from surface up."""
    for i in range(len(snd.temperature) - 1):
        t0, t1 = snd.temperature[i], snd.temperature[i + 1]
        if (t0 >= target_c >= t1) or (t0 <= target_c <= t1):
            frac = (target_c - t0) / (t1 - t0) if t1 != t0 else 0.0
            return float(snd.pressure[i] + frac * (snd.pressure[i + 1] - snd.pressure[i]))
    return None


def _vt_cape_cin(pres, temp, dewp, parcel_profile, init_pres, init_temp, init_dewp):
    """Compute CAPE/CIN with virtual-temperature correction.

    Converts both the environment sounding and the parcel profile to virtual
    temperature before integrating buoyancy.  Below the LCL the parcel mixing
    ratio is held constant at the surface value; above the LCL it equals the
    saturation mixing ratio at the parcel temperature.

    Falls back to standard (non-virtual) cape_cin if the correction fails.
    """
    try:
        # environment virtual temperature
        _mr_env = mpcalc.saturation_mixing_ratio(pres, dewp)
        _tv_env = mpcalc.virtual_temperature(temp, _mr_env).to("degC")

        # parcel virtual temperature
        _r0     = mpcalc.saturation_mixing_ratio(init_pres.reshape(1)
                      if hasattr(init_pres, "reshape") and init_pres.shape == ()
                      else init_pres[0:1],
                  init_dewp.reshape(1)
                      if hasattr(init_dewp, "reshape") and init_dewp.shape == ()
                      else init_dewp[0:1])
        _r_sat  = mpcalc.saturation_mixing_ratio(pres, parcel_profile.to("degC"))
        _lcl_p, _ = mpcalc.lcl(init_pres if init_pres.shape != () else init_pres[0],
                                init_temp  if init_temp.shape  != () else init_temp[0],
                                init_dewp  if init_dewp.shape  != () else init_dewp[0])
        _below  = pres.m >= float(_lcl_p.to("hPa").m)
        _r_prc  = np.where(_below, float(_r0.to("kg/kg").m),
                           _r_sat.to("kg/kg").m) * units("kg/kg")
        _tv_prc = mpcalc.virtual_temperature(parcel_profile, _r_prc).to("degC")

        cape, cin = mpcalc.cape_cin(pres, _tv_env, dewp, _tv_prc)
        return float(cape.to("J/kg").m), float(cin.to("J/kg").m)
    except Exception:
        cape, cin = mpcalc.cape_cin(pres, temp, dewp, parcel_profile)
        return float(cape.to("J/kg").m), float(cin.to("J/kg").m)


def _key_params(snd: Sounding, observed=None) -> dict:
    """The sounding window's parameters: parcels, kinematics, the
    _SCALAR_PARAMS row and, with the *observed* storm motion
    (core.storm_motion.StormMotion), SRH relative to it ("srh01_obs", ...)."""
    out: dict = {}
    try:
        pres = snd.pressure    * units.hPa
        temp = snd.temperature * units.degC
        dewp = snd.dewpoint    * units.degC
        wind_valid = (
            np.isfinite(snd.pressure) & np.isfinite(snd.height)
            & np.isfinite(snd.u_wind) & np.isfinite(snd.v_wind)
        )
        wind_pres    = snd.pressure[wind_valid] * units.hPa
        wind_u_ms    = snd.u_wind[wind_valid]   * units("m/s")
        wind_v_ms    = snd.v_wind[wind_valid]   * units("m/s")
        wind_hgt     = snd.height[wind_valid]   * units.m
        wind_hgt_agl = (snd.height[wind_valid] - snd.height[0]) * units.m

        # SB CAPE
        try:
            sb_p = mpcalc.parcel_profile(pres, temp[0], dewp[0])
            sb_cape, sb_cin = _vt_cape_cin(pres, temp, dewp, sb_p,
                                      pres[0:1], temp[0:1], dewp[0:1])
            out["sbcape"] = sb_cape
            out["sbcin"] = sb_cin
        except Exception:
            out["sbcape"] = None

        def parcel_heights(key, pressure, temperature, dewpoint, profile):
            height = snd.height[::-1]
            p = snd.pressure[::-1]
            lcl, _ = mpcalc.lcl(pressure, temperature, dewpoint)
            lfc, _ = mpcalc.lfc(pres, temp, dewp, parcel_temperature_profile=profile)
            el, _ = mpcalc.el(pres, temp, dewp, parcel_temperature_profile=profile)
            for suffix, level in (("lcl", lcl), ("lfc", lfc), ("el", el)):
                value = level.to("hPa").m
                if p[0] <= value <= p[-1]:
                    out[key + suffix] = float(np.interp(value, p, height) - height[-1])

        try:
            parcel_heights("sb", pres[0], temp[0], dewp[0], sb_p)
        except Exception:
            pass

        # ML CAPE
        try:
            ml_p2, ml_t2, ml_td2 = mpcalc.mixed_parcel(pres, temp, dewp,
                                                         depth=100 * units.hPa)
            ml_par = mpcalc.parcel_profile(pres, ml_t2, ml_td2)
            ml_cape, ml_cin = _vt_cape_cin(
                pres, temp, dewp, ml_par,
                ml_p2.reshape(1) if hasattr(ml_p2, "reshape") else ml_p2,
                ml_t2.reshape(1) if hasattr(ml_t2, "reshape") else ml_t2,
                ml_td2.reshape(1) if hasattr(ml_td2, "reshape") else ml_td2,
            )
            out["mlcape"] = ml_cape
            out["mlcin"] = ml_cin
        except Exception:
            out["mlcape"] = None
        else:
            try:
                parcel_heights("ml", ml_p2, ml_t2, ml_td2, ml_par)
            except Exception:
                pass

        # MU CAPE
        try:
            mu_res = mpcalc.most_unstable_parcel(pres, temp, dewp, depth=300 * units.hPa)
            mu_par = mpcalc.parcel_profile(pres, mu_res[1], mu_res[2])
            mu_cape, mu_cin = _vt_cape_cin(
                pres, temp, dewp, mu_par,
                mu_res[0].reshape(1) if hasattr(mu_res[0], "reshape") else mu_res[0],
                mu_res[1].reshape(1) if hasattr(mu_res[1], "reshape") else mu_res[1],
                mu_res[2].reshape(1) if hasattr(mu_res[2], "reshape") else mu_res[2],
            )
            out["mucape"] = mu_cape
            out["mucin"] = mu_cin
        except Exception:
            out["mucape"] = None
        else:
            try:
                parcel_heights("mu", *mu_res[:3], mu_par)
            except Exception:
                pass

        motion = None
        if wind_valid.sum() >= 4:
            try:
                motion, _, _ = mpcalc.bunkers_storm_motion(wind_pres, wind_u_ms, wind_v_ms, wind_hgt)
            except (ValueError, IndexError):
                pass
        for suffix, depth_m in (("_500", 500), ("01", 1000), ("03", 3000), ("06", 6000)):
            depth = depth_m * units.m
            if wind_valid.sum() >= 2:
                try:
                    us, vs = mpcalc.bulk_shear(wind_pres, wind_u_ms, wind_v_ms,
                                               height=wind_hgt_agl, depth=depth)
                    out["shear" + suffix] = float(np.hypot(us, vs).to("knots").m)
                except (ValueError, IndexError):
                    pass
            if motion is None:
                continue
            mask = wind_hgt_agl <= depth
            if mask.sum() >= 2:
                speed = np.hypot(wind_u_ms[mask] - motion[0], wind_v_ms[mask] - motion[1])
                out["srw" + suffix] = float(speed.mean().to("knots").m)
            if depth_m < 6000:
                try:
                    srh, _, _ = mpcalc.storm_relative_helicity(
                        wind_hgt_agl, wind_u_ms, wind_v_ms, depth=depth, storm_u=motion[0], storm_v=motion[1])
                    out["srh" + suffix] = float(srh.to("m**2/s**2").m)
                except (ValueError, IndexError):
                    pass

        if observed is not None and wind_valid.sum() >= 4:
            for suffix, depth_m in (("_500", 500), ("01", 1000), ("03", 3000)):
                try:
                    srh, _, _ = mpcalc.storm_relative_helicity(
                        wind_hgt_agl, wind_u_ms, wind_v_ms, depth=depth_m * units.m,
                        storm_u=observed.u_ms * units("m/s"), storm_v=observed.v_ms * units("m/s"))
                    out["srh" + suffix + "_obs"] = float(srh.to("m**2/s**2").m)
                except (ValueError, IndexError):
                    pass

        try:
            t700, t500 = np.interp([700, 500], snd.pressure[::-1], snd.temperature[::-1])
            z700, z500 = np.interp([700, 500], snd.pressure[::-1], snd.height[::-1])
            if z500 != z700:
                out["lr75"] = float((t700 - t500) / ((z500 - z700) / 1000.0))
        except Exception:
            pass
        try:
            t_3km = float(np.interp(snd.height[0] + 3000.0, snd.height, snd.temperature))
            out["lr03"] = float((snd.temperature[0] - t_3km) / 3.0)
        except Exception:
            pass
        try:
            out["sfc_the"] = float(mpcalc.equivalent_potential_temperature(
                pres[0], temp[0], dewp[0]).to("K").m)
        except Exception:
            pass
        try:
            out["pw"] = float(mpcalc.precipitable_water(pres, dewp).to("mm").m)
        except Exception:
            pass
        out["conv_t"] = display_units.temp(_convective_temperature_c(pres, temp, dewp, snd.height * units.m))
        if out.get("sbcape") is not None and out.get("srh01") is not None:
            out["ehi"] = out["sbcape"] * out["srh01"] / 160000.0
        try:
            low = snd.height <= snd.height[0] + 3000.0
            if low.sum() >= 2:
                cape3, _ = mpcalc.cape_cin(pres[low], temp[low], dewp[low], sb_p[low])
                out["cape3km"] = float(cape3.to("J/kg").m)
        except Exception:
            pass

        # STP
        try:
            ml_lcl_m = None
            if out.get("mlcape") is not None:
                ml_lcl_p, _ = mpcalc.lcl(
                    ml_p2.reshape(1)[0] if hasattr(ml_p2, "reshape") else ml_p2,
                    ml_t2.reshape(1)[0] if hasattr(ml_t2, "reshape") else ml_t2,
                    ml_td2.reshape(1)[0] if hasattr(ml_td2, "reshape") else ml_td2,
                )
                ml_lcl_m = float(np.interp(
                    ml_lcl_p.to("hPa").m, snd.pressure[::-1], snd.height[::-1]
                )) - snd.height[0]
            if (out.get("mlcape") and ml_lcl_m is not None
                    and out.get("srh01") and out.get("shear06")):
                lcl_term   = max(0.0, (2000.0 - ml_lcl_m) / 1000.0)
                shear_term = min(out["shear06"] / 20.0, 1.5)
                out["stp"] = max(0.0,
                    (out["mlcape"] / 1500.0) * lcl_term
                    * (out["srh01"] / 150.0) * shear_term)
        except Exception:
            out.setdefault("stp", None)

        # SCP
        try:
            if (out.get("mucape") and out.get("srh01") and out.get("shear06")):
                out["scp"] = max(0.0,
                    (out["mucape"] / 1000.0) * (out["srh01"] / 50.0)
                    * (out["shear06"] / 20.0))
        except Exception:
            out.setdefault("scp", None)

    except Exception as e:
        log.debug("_key_params failed: %s", e)

    return out
