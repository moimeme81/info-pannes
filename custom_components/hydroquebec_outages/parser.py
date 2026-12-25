"""Lecture et analyse des données d'Hydro-Québec (sans dépendance à Home Assistant)."""
from __future__ import annotations

import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from .const import FALLBACK_DEGREES

HQ_TZ = ZoneInfo("America/Toronto")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")

STATUS_MAP = {
    "A": "Travaux assignés",
    "L": "Équipe au travail",
    "R": "Équipe en route",
    "E": "En évaluation",
    "N": "Non assigné",
}
TYPE_MAP = {"P": "Panne", "I": "Interruption planifiée"}
CAUSES = {
    "Bris d'équipement": ("11", "12", "13", "14", "15", "58", "70", "72", "73", "74", "79", "defaut"),
    "Conditions météorologiques": ("21", "22", "24", "25", "26"),
    "Accident ou incident": ("31", "32", "33", "34", "41", "42", "43", "44", "54", "55", "56", "57"),
    "Dommages dus à la végétation": ("51",),
    "Dommages dus à un animal": ("52", "53"),
}
CAUSE_MAP = {code: label for label, codes in CAUSES.items() for code in codes}

# Un anneau est une liste de (lon, lat) ; un polygone est (contour, [trous])
Ring = list
Polygon = tuple


@dataclass(frozen=True)
class Marker:
    lon: float
    lat: float
    clients: int
    start: datetime | None
    end: datetime | None
    type: str | None = None
    status: str | None = None
    cause: str | None = None


def decode_cause(code) -> str:
    """Traduit le code numérique en texte lisible."""
    code = str(code).strip()
    if not code:
        return "Indéterminée"
    return CAUSE_MAP.get(code, f"Cause inconnue (code {code})")


def parse_date(value) -> datetime | None:
    """Date d'Hydro-Québec (heure locale) ; None si vide ou invalide."""
    if not isinstance(value, str) or not DATE_RE.match(value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=HQ_TZ)
    except ValueError:
        return None


def _point(value) -> tuple[float, float] | None:
    if not isinstance(value, str) or not value.startswith("["):
        return None
    try:
        lon, lat = json.loads(value)
        return float(lon), float(lat)
    except (ValueError, TypeError):
        return None


def _rows(data) -> list:
    if isinstance(data, dict):
        for key in ("pannes", "interruptions"):
            if isinstance(data.get(key), list):
                return data[key]
        raise ValueError(f"Format inattendu, clés reçues : {list(data)}")
    raise ValueError("Format inattendu")


def parse_outages(data) -> list[Marker]:
    """Fichier bismarkers : [clients, début, fin, type, "[lon, lat]", statut, ?, cause, ...]."""
    markers = []
    for row in _rows(data):
        try:
            point = _point(row[4])
            if point is None:
                continue
            markers.append(
                Marker(
                    *point,
                    clients=int(row[0]),
                    start=parse_date(row[1]),
                    end=parse_date(row[2]),
                    type=TYPE_MAP.get(row[3], "Inconnu"),
                    status=STATUS_MAP.get(row[5], "Non assigné") if len(row) > 5 else "Non assigné",
                    cause=decode_cause(row[7]) if len(row) > 7 else "Indéterminée",
                )
            )
        except (IndexError, ValueError, TypeError):
            continue
    return markers


def _window(row) -> tuple[datetime, datetime | None] | None:
    """Plage en vigueur : décalée, sinon réelle, sinon prévue.

    Les dates reportées (indices 6 et 7) ne sont pas utilisées : une plage
    reportée en vigueur est déjà répétée dans les dates réelles.
    """
    for index in (8, 4, 2):
        start = parse_date(row[index])
        if start:
            return start, parse_date(row[index + 1])
    return None


def parse_planned(data) -> list[Marker]:
    """Fichier aipmarkers : une liste de lignes.

    [clients, no d'avis, début/fin prévus, début/fin réels, début/fin reportés,
    début/fin décalés, cause, ?, remarque, municipalité, ?, "[lon, lat]"]
    """
    rows = data if isinstance(data, list) else _rows(data)
    markers = []
    for row in rows:
        try:
            point = _point(row[-1])
            window = _window(row)
            if point is None or window is None:
                continue
            markers.append(Marker(*point, clients=int(row[0]), start=window[0], end=window[1]))
        except (IndexError, ValueError, TypeError):
            continue
    if rows and not markers:
        raise ValueError("Aucune interruption planifiée lisible : le format a peut-être changé")
    return markers


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _ring(element) -> Ring:
    ring = []
    for node in element.iter():
        if _local(node.tag) == "coordinates" and node.text:
            for item in node.text.split():
                lon, lat = item.split(",")[:2]
                ring.append((float(lon), float(lat)))
    return ring


def parse_kmz(content: bytes) -> list[list[Polygon]]:
    """Retourne, pour chaque Placemark, la liste de ses polygones."""
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        name = next((n for n in archive.namelist() if n.endswith(".kml")), None)
        if name is None:
            raise ValueError("Aucun fichier KML dans le KMZ")
        root = ET.fromstring(archive.read(name))

    zones = []
    for placemark in root.iter():
        if _local(placemark.tag) != "Placemark":
            continue
        polygons = []
        for polygon in placemark.iter():
            if _local(polygon.tag) != "Polygon":
                continue
            outer, holes = [], []
            for boundary in polygon:
                kind = _local(boundary.tag)
                if kind == "outerBoundaryIs":
                    outer = _ring(boundary)
                elif kind == "innerBoundaryIs":
                    holes.extend(
                        r for child in boundary if len(r := _ring(child)) >= 3
                    )
            if len(outer) >= 3:
                polygons.append((outer, holes))
        if polygons:
            zones.append(polygons)
    return zones


def _in_ring(lon: float, lat: float, ring: Ring) -> bool:
    inside = False
    x1, y1 = ring[-1]
    for x2, y2 in ring:
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            inside = not inside
        x1, y1 = x2, y2
    return inside


def in_zone(lon: float, lat: float, zone: list[Polygon]) -> bool:
    return any(
        _in_ring(lon, lat, outer) and not any(_in_ring(lon, lat, h) for h in holes)
        for outer, holes in zone
    )


def _distance(marker: Marker, lon: float, lat: float) -> float:
    return (marker.lon - lon) ** 2 + (marker.lat - lat) ** 2


def _is_near(marker: Marker, lon: float, lat: float) -> bool:
    return abs(marker.lat - lat) < FALLBACK_DEGREES and abs(marker.lon - lon) < FALLBACK_DEGREES


def locate(
    markers: list[Marker], zones: list | None, lon: float, lat: float
) -> tuple[list[Marker], list[Polygon], bool]:
    """Trouve ce qui touche le point : (marqueurs, polygones, touché).

    La distance au marqueur ne sert que pour ceux sans polygone : tous si
    zones=None, sinon ceux qu'aucune zone ne couvre.
    """
    hits = [zone for zone in zones or [] if in_zone(lon, lat, zone)]
    matched = [
        m for m in markers
        if any(in_zone(m.lon, m.lat, z) for z in hits)
        or (
            _is_near(m, lon, lat)
            and not any(in_zone(m.lon, m.lat, z) for z in zones or [])
        )
    ]
    matched.sort(key=lambda m: _distance(m, lon, lat))
    return matched, [p for zone in hits for p in zone], bool(hits or matched)


def to_geojson(polygons: list[Polygon]) -> dict | None:
    if not polygons:
        return None
    coords = [[outer, *holes] for outer, holes in polygons]
    if len(coords) == 1:
        return {"type": "Polygon", "coordinates": coords[0]}
    return {"type": "MultiPolygon", "coordinates": coords}
