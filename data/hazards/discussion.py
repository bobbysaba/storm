"""The text behind a clicked hazard: which products, and fetching them.

Sources:
  SPC outlooks, watches: IEM Mesonet AFOS API (PIL: SWODY1/SWODY2/SWODY3/SWOD48, SEL{n})
  MDs:                   SPC direct .txt URL (https://www.spc.noaa.gov/products/md/md{nnnn}.txt)
  NWS warnings:          the warning's own URL; IEM's VTEC API in ARCHIVE

IEM rejects the SPCMCD{nnnn} PIL as too long, so MDs are fetched
directly from SPC's own text product archive instead.
"""
import json
import re
import time
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

from data import endpoints

HEADERS = {
    "User-Agent": "STORM/1.0 (contact: support)",
    "Accept": "application/geo+json, application/ld+json, application/json, text/plain",
}


def targets(raw, spc_day: int, archive_ts: str | None = None) -> list[tuple[str, str, str | None]]:
    """(title, kind, identifier) for each clicked feature that has text.

    ``raw`` is what the map sends: every unique feature under the click.
    ``spc_day`` is for outlook features that don't name their own.
    ``archive_ts`` goes into the identifier so fetch_text asks for that date.
    """
    items = raw if isinstance(raw, list) else [raw]

    found: list[tuple[str, str, str | None]] = []  # (title, kind, identifier)
    for data in items:
        source = data.get("source", "")
        props = data.get("properties", {})

        if source in ("spc-cat", "spc-tor", "spc-wind", "spc-hail", "spc-prob", "spc-sig"):
            day = int(props.get("spc_day") or spc_day)
            title = "DAY 4-8 CONVECTIVE OUTLOOK" if day >= 4 else f"DAY {day} CONVECTIVE OUTLOOK"
            ident = f"{day}|{archive_ts}" if archive_ts else str(day)
            found.append((title, "swo", ident))
        elif source == "spc-mds":
            name = str(props.get("name", "")).strip()
            _m = re.search(r'\d+', name)
            num = _m.group().zfill(4) if _m else "0000"
            found.append((f"MESOSCALE DISCUSSION {num}", "mcd", num))
        elif source == "spc-watches":
            watch_num = str(props.get("watch_num", "")).strip()
            if not watch_num:
                continue
            event_label = str(props.get("event", "Watch")).upper()
            # append archive timestamp so text fetch targets the correct date.
            ident = f"{watch_num}|{archive_ts}" if archive_ts else watch_num
            found.append((f"{event_label} {watch_num}", "watch", ident))
        elif source == "nws-warnings":
            warning_url = str(props.get("warning_url", "")).strip()
            if not warning_url:
                continue
            prod_type = str(props.get("prod_type", "Warning")).title()
            wfo = str(props.get("wfo", "")).strip()
            title = f"{prod_type} — {wfo}" if wfo else prod_type
            found.append((title, "warning", warning_url))
    return found


def reflow(text: str) -> str:
    """Reflow pre-formatted NWS/SPC text for display at arbitrary width.

    Processes line by line:
    - Blank lines flush the current prose buffer as a paragraph.
    - Indented lines and NWS structural tokens (lines starting with . / &&)
      are emitted as-is after flushing any buffered prose.
    - All other lines are accumulated and joined with spaces so the widget
      can word-wrap at its own width without double-wrapping.
    """
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    out: list[str] = []
    buf: list[str] = []

    def flush():
        if buf:
            out.append(' '.join(buf))
            buf.clear()

    for line in text.split('\n'):
        stripped = line.strip()
        if not stripped:
            flush()
            out.append('')
        elif line[:1] in (' ', '\t') or stripped.startswith(('.', '/')) or stripped == '&&':
            flush()
            out.append(line.rstrip())
        else:
            buf.append(stripped)

    flush()

    # collapse runs of more than one blank line
    result = re.sub(r'\n{3,}', '\n\n', '\n'.join(out))
    return result.strip()


def short_title(title: str) -> str:
    """A product's tab label, when more than one was clicked."""
    t = title.upper()
    if t.startswith("DAY ") and "CONVECTIVE OUTLOOK" in t:
        return "Day " + title.split()[1]
    if "MESOSCALE DISCUSSION" in t:
        return "MD " + title.split()[-1]
    if "TORNADO WATCH" in t:
        return "Tor Watch " + title.split()[-1]
    if "SEVERE THUNDERSTORM WATCH" in t:
        return "SVR Watch " + title.split()[-1]
    if "WARNING" in t:
        dash = title.find("—")
        if dash != -1:
            return title[dash + 1:].strip()
        return title[:14]
    if t.startswith("NWS ") and "COUNTY WARNING AREA" not in t:
        # e.g. "NWS OUN" → "NWS OUN"
        return title[:10]
    return title[:14]


def _fetch(url: str) -> str:
    last_exc = None
    for attempt in range(3):
        if attempt:
            time.sleep(0.8)
        try:
            req = Request(url, headers=HEADERS)
            with urlopen(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            return raw.strip("\x01\x02\x03\r\n").strip()
        except Exception as exc:
            last_exc = exc
    raise last_exc


def fetch_text(kind: str, identifier: str | None, archive: bool = False) -> str:
    """Blocking; a failure comes back as the text to show."""
    try:
        if kind == "swo":
            day = 1
            archive_identifier = None
            if identifier:
                parts = str(identifier).split("|", 1)
                try:
                    day = int(parts[0])
                except (TypeError, ValueError):
                    day = 1
                archive_identifier = parts[1] if len(parts) > 1 else None
            pil = "SWOD48" if day >= 4 else f"SWODY{max(1, min(3, day))}"
            # archive_identifier is an ISO archive timestamp in archive mode.
            if archive_identifier:
                ts = datetime.strptime(archive_identifier, "%Y-%m-%dT%H:%M:%SZ")
                # iem AFOS ignores after/before in ISO format; sdate/edate (date-only)
                sdate = ts.strftime("%Y-%m-%d")
                edate = (ts + timedelta(days=1)).strftime("%Y-%m-%d")
                url = (
                    f"{endpoints.IEM_AFOS}"
                    f"?pil={pil}&limit=1&fmt=text&sdate={sdate}&edate={edate}"
                )
            else:
                url = f"{endpoints.IEM_AFOS}?pil={pil}&limit=1&fmt=text"
            text = _fetch(url)
        elif kind == "mcd":
            url = endpoints.spc_md_text(identifier)
            text = _fetch(url)
        elif kind == "watch":
            # identifier is "NNNN" in live mode or "NNNN|ISO_TS" in archive mode.
            watch_num = identifier
            archive_ts = None
            if identifier and "|" in identifier:
                watch_num, archive_ts = identifier.split("|", 1)
            sel_digit = str(int(watch_num) % 10)
            if archive_ts:
                ts = datetime.strptime(archive_ts, "%Y-%m-%dT%H:%M:%SZ")
                sdate = (ts - timedelta(days=1)).strftime("%Y-%m-%d")
                edate = (ts + timedelta(days=1)).strftime("%Y-%m-%d")
                url = (
                    f"{endpoints.IEM_AFOS}"
                    f"?pil=SEL{sel_digit}&limit=1&fmt=text&sdate={sdate}&edate={edate}"
                )
            else:
                url = f"{endpoints.IEM_AFOS}?pil=SEL{sel_digit}&limit=1&fmt=text"
            text = _fetch(url)
        elif kind == "warning":
            if not identifier:
                text = "(No warning URL available)"
            elif archive:
                # archive mode: identifier is the IEM VTEC viewer URL with query params:
                _p = urlparse(identifier)
                _q = parse_qs(_p.query)
                year     = (_q.get("year",         [None])[0])
                wfo      = (_q.get("wfo",           [None])[0])
                phenom   = (_q.get("phenomena",     [None])[0])
                sig      = (_q.get("significance",  [None])[0])
                etn_raw  = (_q.get("eventid",       [None])[0])
                if year and wfo and phenom and sig and etn_raw:
                    etn_int = int(etn_raw.lstrip("0") or "0")
                    api_url = (
                        f"{endpoints.IEM_VTEC_EVENT}"
                        f"?wfo={wfo}&year={year}&phenomena={phenom}"
                        f"&significance={sig}&etn={etn_int}"
                    )
                    raw = _fetch(api_url)
                    data = json.loads(raw)
                    if data.get("event_exists"):
                        text = (data.get("report") or {}).get("text", "") or "(No text in archive)"
                    else:
                        text = "(Warning event not found in IEM archive)"
                else:
                    text = "(Could not parse VTEC parameters from warning URL)"
            else:
                raw = _fetch(identifier)
                try:
                    raw_json = json.loads(raw)
                    wp = raw_json.get("properties", {})
                    headline = wp.get("headline", "")
                    description = wp.get("description", "")
                    instruction = wp.get("instruction", "")
                    text = "\n\n".join(x for x in [headline, description, instruction] if x)
                except json.JSONDecodeError:
                    text = "(Warning text unavailable)"
        else:
            text = ""
        if not text:
            text = "(No discussion text found)"
    except Exception as exc:
        text = f"Failed to load discussion:\n{exc}"
    return text
