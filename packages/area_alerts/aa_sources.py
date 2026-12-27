"""Area alerts: the sources.  Each answers 'what is in force around this place now?' as a list of Alert(id, kind, text, source):
id is stable (the same alert is not sent twice), text is ready for the mesh (short, no links).

  disasters  GDACS (UN / EU Joint Research Centre): earthquakes, tropical cyclones, floods, volcanoes, droughts, wildfires - worldwide
  quakes     USGS earthquakes - worldwide
  tsunami    NOAA tsunami warning centres (US NTWC, Pacific PTWC) - their bulletins that name the area's country or region
  weather    official weather warnings: Environment Canada, the US National Weather Service, MeteoAlarm (38 European countries)
  emergency  public emergency alerts - US: FEMA IPAWS (matched on the area's county), Canada: Alert Ready / NAAD (matched on the alert's
             outline): evacuations, civil emergencies, shelter in place, Amber alerts, earthquake early warnings ... from the authorities;
             the weather services' own alerts are left to 'weather' (NWS, Environment Canada), tests left out

All are free and need no key."""
import datetime
import html
import math
import re
import time
import unicodedata
from collections import namedtuple

import requests

Alert = namedtuple("Alert", "id kind text source")
UA = {"User-Agent": "mcIRC area alerts (github.com/bclml/mcIRC)"}
GDACS_URL = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"
USGS_URL = "https://earthquake.usgs.gov/fdsnws/event/1/query"
NWS_URL = "https://api.weather.gov/alerts/active"
METEOALARM_URL = "https://feeds.meteoalarm.org/api/v1/warnings/feeds-{country}"
IPAWS_URL = "https://apps.fema.gov/IPAWSOPEN_EAS_SERVICE/rest/public/recent/{since}"
FCC_AREA_URL = "https://geo.fcc.gov/api/census/area"           # US county of a point (its FIPS code - what IPAWS alerts name)
IPAWS_TESTS = {"RWT", "RMT", "DMO", "NPT", "NMN", "ADR"}       # weekly / monthly tests, demos, national tests, network and admin messages
CAP = "{urn:oasis:names:tc:emergency:cap:1.2}"
NAAD_FEEDS = ("http://rss1.naad-adna.pelmorex.com/", "http://rss2.naad-adna.pelmorex.com/")   # Alert Ready (Pelmorex): every alert of the last 48 h
ATOM, GEORSS = "{http://www.w3.org/2005/Atom}", "{http://www.georss.org/georss}"
TSUNAMI_FEEDS = ("https://www.tsunami.gov/events/xml/PAAQAtom.xml", "https://www.tsunami.gov/events/xml/PHEBAtom.xml")
# MeteoAlarm's feed names for the countries it covers (ISO code -> feed)
METEOALARM = {"AT": "austria", "BE": "belgium", "BA": "bosnia-herzegovina", "BG": "bulgaria", "HR": "croatia", "CY": "cyprus", "CZ": "czechia",
              "DK": "denmark", "EE": "estonia", "FI": "finland", "FR": "france", "DE": "germany", "GR": "greece", "HU": "hungary", "IS": "iceland",
              "IE": "ireland", "IL": "israel", "IT": "italy", "LV": "latvia", "LT": "lithuania", "LU": "luxembourg", "MT": "malta", "MD": "moldova",
              "ME": "montenegro", "NL": "netherlands", "MK": "republic-of-north-macedonia", "NO": "norway", "PL": "poland", "PT": "portugal",
              "RO": "romania", "RS": "serbia", "SK": "slovakia", "SI": "slovenia", "ES": "spain", "SE": "sweden", "CH": "switzerland", "UA": "ukraine",
              "GB": "united-kingdom"}
GDACS_KINDS = {"EQ": "earthquake", "TC": "tropical cyclone", "FL": "flood", "VO": "volcano", "DR": "drought", "WF": "wildfire"}
GDACS_RADIUS_KM = {"EQ": 400, "TC": 600, "FL": 250, "VO": 150, "WF": 80, "DR": 400}       # how near an event must be to concern the area
LEVELS = ["green", "orange", "red"]


def km(lat1, lon1, lat2, lon2):
    """Distance in km between two points."""
    p = math.pi / 180
    a = 0.5 - math.cos((lat2 - lat1) * p) / 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * (1 - math.cos((lon2 - lon1) * p)) / 2
    return 12742 * math.asin(math.sqrt(a))


def _get(url, params=None, timeout=20, json=True):
    r = requests.get(url, params=params, timeout=timeout, headers=UA)
    r.raise_for_status()
    return r.json() if json else r.text


def short(text, n=110):
    """One line of at most about n bytes: the radio counts bytes, and accents (a French warning, say) take two each."""
    text = re.sub(r"\s+", " ", text or "").strip()
    raw = text.encode("utf-8")
    return text if len(raw) <= n else raw[:n - 1].decode("utf-8", "ignore").rstrip() + "..."


# ---- natural disasters ----
def gdacs(area, min_level="orange", get=None):
    """GDACS events near the area at or above min_level (green / orange / red)."""
    data = (get or _get)(GDACS_URL, {"alertlevel": ";".join(l.capitalize() for l in LEVELS[LEVELS.index(min_level):]),
                                      "eventlist": ";".join(GDACS_KINDS), "limit": 100})
    out = []
    for f in data.get("features", []):
        p = f.get("properties", {})
        kind = p.get("eventtype", "")
        if kind not in GDACS_KINDS or (p.get("alertlevel") or "").lower() not in LEVELS[LEVELS.index(min_level):]: continue
        lon, lat = (f.get("geometry", {}).get("coordinates") or [None, None])[:2]
        if lat is None: continue
        d = km(area["lat"], area["lon"], lat, lon)
        if d > GDACS_RADIUS_KM[kind]: continue
        name = p.get("name") or GDACS_KINDS[kind]
        text = short(f"{p.get('alertlevel', '').upper()} {GDACS_KINDS[kind]} alert: {name}, {int(d)} km from {area['name']}")
        out.append(Alert(f"gdacs:{kind}:{p.get('eventid')}:{p.get('alertlevel')}", "disasters", text, "GDACS"))
    return out


QUAKES_SEEN = {}          # USGS id -> (lat, lon, magnitude, place): the map's 'Earthquakes' layer


def usgs(area, min_mag=5.0, radius_km=300, hours=24, get=None, now=None):
    """Earthquakes of min_mag or more within radius_km of the area in the last `hours`."""
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime((now or time.time()) - hours * 3600))
    data = (get or _get)(USGS_URL, {"format": "geojson", "latitude": area["lat"], "longitude": area["lon"], "maxradiuskm": radius_km,
                                     "minmagnitude": min_mag, "starttime": since, "orderby": "time"})
    out = []
    for f in data.get("features", []):
        p = f.get("properties") or {}
        coords = (f.get("geometry") or {}).get("coordinates") or []
        if p.get("mag") is None or len(coords) < 2 or coords[0] is None or coords[1] is None: continue     # incomplete: skipped, not the area
        d = int(km(area["lat"], area["lon"], coords[1], coords[0]))
        QUAKES_SEEN[f.get("id")] = (coords[1], coords[0], p["mag"], p.get("place") or "")
        out.append(Alert(f"usgs:{f.get('id')}", "quakes", short(f"Earthquake M{p['mag']:.1f}: {p.get('place') or 'unknown place'} ({d} km from {area['name']})"), "USGS"))
    return out


TSUNAMI_CATEGORIES = ("warning", "advisory", "watch", "threat")
_NO_DANGER = re.compile(r"no tsunami (?:danger|threat)|no (?:danger|threat)|not expected to generate|does not pose|^\s*definition", re.I)


def tsunami(area, get=None):
    """Tsunami warnings / advisories / watches whose bulletin names the area's country or region (whole words).  The NOAA entries' title is
    only the region ('in Panama'); the category is in the summary ('Category: Warning').  Sentences saying there is no danger somewhere
    ('There is no tsunami danger for the U.S. West Coast, British Columbia, or Alaska') don't count as naming a place."""
    out, wanted = [], {_plain(n) for n in (area.get("country_name"), area.get("region")) if n} - {""}
    for url in TSUNAMI_FEEDS:
        try: xml = (get or _get)(url, json=False)
        except Exception: continue
        for entry in re.findall(r"<entry\b.*?</entry>", xml, re.S):
            text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(entry)))).strip()
            cat = re.search(r"Category:\s*([A-Za-z]+)", text)
            category = cat.group(1).lower() if cat else ""
            if category not in TSUNAMI_CATEGORIES: continue
            parts = [x for x in re.split(r"(?<=[a-z]{2}[.!?])\s+(?=[A-Z])|\s\*\s|Definition:", text) if x.strip() and not _NO_DANGER.search(x)]
            if not any(_names_match(wanted, x) for x in parts): continue
            title = re.sub(r"<[^>]+>", "", (re.search(r"<title[^>]*>(.*?)</title>", entry, re.S) or [None, ""])[1]).strip()
            region = re.search(r"Affected Region:\s*(.+?)(?:\s+Note:|\s+Definition:|$)", text)
            eid = (re.search(r"<id>(.*?)</id>", entry) or [None, title])[1]
            where = (region.group(1) if region else title).strip()
            out.append(Alert(f"tsunami:{eid}:{category}", "tsunami", short(f"TSUNAMI {category.upper()}: {where}"), "NOAA"))
    return out


# ---- weather warnings ----
def weather(area, get=None):
    """Official weather warnings for the area, from its country's service (Canada, US, MeteoAlarm Europe); [] elsewhere."""
    cc = area.get("country")
    if cc == "CA": return _canada(area)
    if cc == "US": return _nws(area, get)
    if cc in METEOALARM: return _meteoalarm(area, get)
    return []


def _canada(area):
    import ec_areas                     # Environment Canada (shared with the Traffic, transit and weather addon)
    return [Alert(f"ec:{area['name']}:{k}", "weather", short(f"{k} - {area['name']} (Environment Canada)"), "Environment Canada")
            for k in sorted(ec_areas.alerts_near(area["lat"], area["lon"]))]


def _nws(area, get=None):
    data = (get or _get)(NWS_URL, {"point": f"{area['lat']:.4f},{area['lon']:.4f}", "status": "actual"})
    out, now = [], time.time()
    for f in data.get("features", []):
        p = f.get("properties", {})
        if (p.get("status") or "Actual") != "Actual" or p.get("messageType") == "Cancel": continue          # test messages, cancellations
        if _past(p.get("ends") or p.get("expires"), now): continue
        vtec = ((p.get("parameters") or {}).get("VTEC") or [""])[0]
        m = re.match(r"/\w\.\w+\.(\w+)\.(\w+)\.(\w)\.(\d+)\.", vtec)        # office, phenomenon, significance, event number
        key = ".".join(m.groups()) if m else f"{p.get('event')}:{(p.get('onset') or p.get('sent') or '')[:10]}"
        out.append(Alert(f"nws:{key}", "weather", short(f"{p.get('event', 'Weather alert')} - {area['name']} ({p.get('severity', '')}, NWS)"), "NWS"))
    return out


def _past(stamp, now):
    """An ISO time ('2026-10-10T18:00:00-04:00') that has gone by."""
    if not stamp: return False
    try: return datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() < now
    except ValueError: return False


# words that only say what kind of district it is ('Kreis Biberach', 'Regierungsbezirk Stuttgart', 'Province of Rome')
_GENERIC = {"kreis", "landkreis", "stadtkreis", "stadt", "regierungsbezirk", "region", "province", "provincia", "of", "di", "de", "du", "la",
            "le", "county", "district", "municipality", "kommune", "city", "and", "und", "metropolitan", "departement", "okres", "powiat"}


def _plain(text):
    """Lower case, no accents, words only: 'Rhône' -> 'rhone'."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _core(name):
    words = [w for w in _plain(name).split() if w not in _GENERIC]
    return " ".join(words) if words and len(" ".join(words)) > 2 else ""


def _names_match(wanted, desc):
    """A wanted name (town, district, region) appears as whole words in MeteoAlarm's area description."""
    d = f" {_plain(desc)} "
    return any(w and f" {w} " in d for w in wanted)


def _meteoalarm(area, get=None):
    """MeteoAlarm areas carry names only (no shapes): matched on the area's town, district and region names, accents ignored.
    'Green' (no warning) entries are skipped."""
    data = (get or _get)(METEOALARM_URL.format(country=METEOALARM[area["country"]]), timeout=40)
    wanted = {_core(n) for n in (area["name"], area.get("district", ""), area.get("region", ""))} - {""}
    out, now = [], time.time()
    for w in data.get("warnings", []):
        a = w.get("alert", {})
        infos = a.get("info", [])
        info = next((i for i in infos if (i.get("language") or "").lower().startswith("en")), infos[0] if infos else {})
        if not any(_names_match(wanted, ar.get("areaDesc", "")) for i in infos for ar in i.get("area", [])): continue
        level = next((p.get("value", "") for p in info.get("parameter", []) if p.get("valueName") == "awareness_level"), "")
        colour = level.split(";")[1].strip().upper() if level.count(";") >= 1 else ""
        if colour == "GREEN" or a.get("msgType") == "Cancel" or _past(info.get("expires"), now): continue        # no warning / over
        out.append(Alert(f"meteoalarm:{a.get('identifier')}", "weather",
                         short(f"{colour + ' ' if colour else ''}{info.get('event', 'weather warning')} - {area['name']} (MeteoAlarm)"), "MeteoAlarm"))
    return out


# ---- US public emergency alerts (FEMA IPAWS) ----
_fips, _ipaws_feed = {}, [0.0, None]      # county of each area (it doesn't move); the feed, shared by all areas for a few minutes


def county_fips(area, get=None):
    """'53033' - the US county the area is in (FCC census lookup), '' outside the US."""
    key = (round(area["lat"], 3), round(area["lon"], 3))
    if key not in _fips or get is not None:
        res = ((get or _get)(FCC_AREA_URL, {"lat": area["lat"], "lon": area["lon"], "format": "json"}).get("results") or [{}])[0]
        _fips[key] = res.get("county_fips") or ""
    return _fips[key]


def _inside(lat, lon, polygon):
    """Is the point inside a CAP polygon ('lat,lon lat,lon ...')?"""
    pts = [tuple(map(float, p.split(","))) for p in polygon.split() if "," in p]
    inside, j = False, len(pts) - 1
    for i in range(len(pts)):
        (ya, xa), (yb, xb) = pts[i], pts[j]
        if (ya > lat) != (yb > lat) and lon < (xb - xa) * (lat - ya) / (yb - ya) + xa: inside = not inside
        j = i
    return inside


def _same_hit(code, fips):
    """A SAME area code ('053033': part, state, county; county 000 = the whole state) that covers the county."""
    code = (code or "").strip()
    return len(code) == 6 and len(fips) == 5 and (code[1:] == fips or (code[3:] == "000" and code[1:3] == fips[:2]))


def ipaws(area, get=None, now=None):
    """IPAWS alerts in force for the area (US only): not the National Weather Service's (those come under 'weather'), never tests."""
    if area.get("country") != "US": return []
    import xml.etree.ElementTree as ET
    now = now or time.time()
    fips = county_fips(area, get)
    if get is not None or now - _ipaws_feed[0] > 240 or _ipaws_feed[1] is None:
        since = datetime.datetime.fromtimestamp(now - 48 * 3600, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        text = (get or _get)(IPAWS_URL.format(since=since), timeout=40, json=False)
        _ipaws_feed[:] = [now, text]
    out, seen = [], set()
    for a in ET.fromstring(_ipaws_feed[1]).iter(CAP + "alert"):
        t = lambda node, tag: (node.findtext(CAP + tag) or "").strip()
        sender = t(a, "sender").lower()
        if t(a, "status") != "Actual" or t(a, "scope") not in ("Public", "") or t(a, "msgType") == "Cancel" or "nws" in sender or "noaa.gov" in sender:
            continue
        infos = a.findall(CAP + "info")
        info = next((i for i in infos if t(i, "language").lower().startswith("en")), infos[0] if infos else None)
        if info is None: continue
        codes = {(c.findtext(CAP + "value") or "").strip().upper() for c in info.findall(CAP + "eventCode")}
        if codes & IPAWS_TESTS or re.search(r"\b(test|demo|exercise)\b", t(info, "event"), re.I) or _past(t(info, "expires"), now): continue
        hit = False
        for ar in info.findall(CAP + "area"):
            if any(_inside(area["lat"], area["lon"], p.text or "") for p in ar.findall(CAP + "polygon")): hit = True
            if any(_same_hit(g.findtext(CAP + "value"), fips) for g in ar.findall(CAP + "geocode") if (g.findtext(CAP + "valueName") or "") == "SAME"): hit = True
        if not hit: continue
        refs = t(a, "references").split()                   # an update keeps the first alert's id: not broadcast again as new
        first = refs[0].split(",")[1] if refs and refs[0].count(",") >= 2 else t(a, "identifier")
        if first in seen: continue
        seen.add(first)
        who = t(info, "senderName")
        who = "" if who.lower() in ("", "public alert system", "ipaws") else who
        out.append(Alert(f"ipaws:{first}", "emergency", short(f"{t(info, 'event') or 'Emergency alert'} - {area['name']} ({who + ', ' if who else ''}IPAWS)"), "IPAWS"))
    return out


# ---- Canada's public emergency alerts (Alert Ready, through Pelmorex's NAAD system) ----
_naad_feed = [0.0, None]


def _inside_pairs(lat, lon, polygon):
    """Is the point inside a GeoRSS polygon ('lat lon lat lon ...')?"""
    n = [float(x) for x in polygon.split()]
    return _inside(lat, lon, " ".join(f"{n[i]},{n[i + 1]}" for i in range(0, len(n) - 1, 2)))


def naad(area, get=None, now=None):
    """Alert Ready alerts in force for the area (Canada only): English, real (not tests), not Environment Canada's (those come under
    'weather'), the area inside the alert's outline."""
    if area.get("country") != "CA": return []
    import xml.etree.ElementTree as ET
    now = now or time.time()
    if get is not None or now - _naad_feed[0] > 240 or _naad_feed[1] is None:
        text, err = None, None
        for url in NAAD_FEEDS:                               # Oakville, then Montreal
            try: text = (get or _get)(url, timeout=40, json=False); break
            except Exception as e: err = e
        if text is None: raise err
        _naad_feed[:] = [now, text]
    out, seen = [], set()
    for e in ET.fromstring(_naad_feed[1]).iter(ATOM + "entry"):
        cats = dict(c.get("term", "").split("=", 1) for c in e.findall(ATOM + "category") if "=" in c.get("term", ""))
        who = (e.findtext(f"{ATOM}author/{ATOM}name") or "").strip()
        if cats.get("status") != "Actual" or cats.get("scope", "Public") != "Public" or cats.get("msgType") == "Cancel": continue
        if not cats.get("language", "en").lower().startswith("en") or who.lower().startswith(("environment canada", "environnement canada")): continue
        summary = e.findtext(ATOM + "summary") or ""
        m = re.search(r"Expires:\s*([0-9T:+-]+)", summary)
        if m and _past(m.group(1), now): continue
        if not any(_inside_pairs(area["lat"], area["lon"], p.text or "") for p in e.findall(GEORSS + "polygon")): continue
        m = re.search(r"Originated from CAP Alert:[^,]*,[^,]*,\s*([^<\s]+)", summary)
        ident = m.group(1) if m else (e.findtext(ATOM + "id") or "")
        if ident in seen: continue
        seen.add(ident)
        title = (e.findtext(ATOM + "title") or cats.get("event") or "Emergency alert").strip()
        if re.search(r"\b(?:ended|terminée?)\s*$", title, re.I): continue          # '... - ended': it's over, not a new alert
        out.append(Alert(f"naad:{ident}", "emergency", short(f"{title[:1].upper() + title[1:]} - {area['name']} ({who}, Alert Ready)"), "Alert Ready"))
    return out


def emergency(area, get=None):
    """Public emergency alerts for the area: Alert Ready in Canada, IPAWS in the US; none elsewhere (yet)."""
    if area.get("country") == "CA": return naad(area, get)
    if area.get("country") == "US": return ipaws(area, get)
    return []


SOURCES = {"disasters": gdacs, "quakes": usgs, "tsunami": tsunami, "weather": weather, "emergency": emergency}
