"""Tests avec des données simulées."""
import io
import json
import zipfile

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hydroquebec_outages import parser
from custom_components.hydroquebec_outages.const import BASE_URL, DOMAIN

HOME = (-73.6, 45.5)


@pytest.fixture(autouse=True)
def _enable(enable_custom_integrations):
    yield


def square(lon, lat, size):
    pts = [(-1, -1), (1, -1), (1, 1), (-1, 1), (-1, -1)]
    return " ".join(f"{lon + x * size},{lat + y * size},0" for x, y in pts)


def kmz(outer=None, hole=None):
    body = ""
    if outer:
        inner = (
            f"<innerBoundaryIs><LinearRing><coordinates>{hole}</coordinates></LinearRing></innerBoundaryIs>"
            if hole else ""
        )
        body = (
            "<Placemark><MultiGeometry><Polygon><outerBoundaryIs><LinearRing>"
            f"<coordinates>{outer}</coordinates></LinearRing></outerBoundaryIs>{inner}"
            "</Polygon></MultiGeometry></Placemark>"
        )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("doc.kml", f'<kml xmlns="http://www.opengis.net/kml/2.2"><Document>{body}</Document></kml>')
    return buf.getvalue()


def row(lon, lat, cause="", end="2030-01-01 16:15:00"):
    return [63, "2029-12-31 14:00:00", end, "P", json.dumps([lon, lat]), "L", "", cause, "8173", ""]


def mock_feeds(aioclient_mock, outages, outage_kmz, planned=()):
    for kind, rows, poly in (
        ("bis", outages, outage_kmz),
        ("aip", list(planned), kmz(square(*HOME, 0.01)) if planned else kmz()),
    ):
        aioclient_mock.get(f"{BASE_URL}/{kind}version.json", text='"1"')
        body = {"pannes": rows} if kind == "bis" else rows
        aioclient_mock.get(f"{BASE_URL}/{kind}markers1.json", json=body)
        if poly is None:
            aioclient_mock.get(f"{BASE_URL}/{kind}poly1.kmz", status=404)
        else:
            aioclient_mock.get(f"{BASE_URL}/{kind}poly1.kmz", content=poly)


async def setup(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, title="Maison", data={"address": "Maison", "lon": HOME[0], "lat": HOME[1]}
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def state(hass, name):
    return hass.states.get(f"sensor.maison_{name}").state


async def test_large_outage_with_distant_center(hass, aioclient_mock):
    far = row(HOME[0] + 0.05, HOME[1], cause="51")
    mock_feeds(aioclient_mock, [far], kmz(square(*HOME, 0.1)))
    await setup(hass)
    assert state(hass, "statut") == "Panne"
    assert state(hass, "cause_de_la_panne") == "Dommages dus à la végétation"
    assert state(hass, "retablissement_prevu") == "2030-01-01T21:15:00+00:00"


async def test_nearby_outage_outside_polygon(hass, aioclient_mock):
    near = row(HOME[0] + 0.005, HOME[1])
    mock_feeds(aioclient_mock, [near], kmz(square(HOME[0] + 0.005, HOME[1], 0.001)))
    await setup(hass)
    assert state(hass, "statut") == "En service"
    assert state(hass, "clients_affectes_local") == "0"


async def test_hole(hass, aioclient_mock):
    mock_feeds(
        aioclient_mock,
        [row(HOME[0] + 0.05, HOME[1])],
        kmz(square(*HOME, 0.1), square(*HOME, 0.01)),
    )
    await setup(hass)
    assert state(hass, "statut") == "En service"


async def test_kmz_unavailable_uses_distance(hass, aioclient_mock):
    mock_feeds(aioclient_mock, [row(*HOME, end="")], None)
    await setup(hass)
    assert state(hass, "statut") == "Panne"
    assert state(hass, "cause_de_la_panne") == "Indéterminée"
    assert state(hass, "retablissement_prevu") == "unknown"


async def test_planned(hass, aioclient_mock):
    dates = ["2030-02-01 09:00:00", "2030-02-01 12:00:00"]
    planned = [5, "1", *dates, *dates, "", "", "", "", "61", "40", "", "66023", "N", json.dumps(list(HOME))]
    mock_feeds(aioclient_mock, [], kmz(), [planned])
    await setup(hass)
    assert state(hass, "prochaine_interruption_planifiee") == "2030-02-01T14:00:00+00:00"


async def test_feed_down(hass, aioclient_mock):
    aioclient_mock.get(f"{BASE_URL}/bisversion.json", status=500)
    entry = await setup(hass)
    assert entry.state.name == "SETUP_RETRY"


async def test_failure_after_setup_is_unavailable(hass, aioclient_mock):
    mock_feeds(aioclient_mock, [], kmz())
    entry = await setup(hass)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE_URL}/bisversion.json", status=500)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert state(hass, "total_pannes_qc") == "unavailable"


def test_unknown_cause():
    assert parser.decode_cause("62") == "Cause inconnue (code 62)"


def test_unreadable_planned_rows():
    with pytest.raises(ValueError):
        parser.parse_planned([["x"]])


def test_postponed_and_reserve_dates():
    point = "[-73.6, 45.5]"
    postponed = [
        2, "191780", "2026-12-16 08:30:00", "2026-12-16 13:30:00",
        "2027-01-06 08:30:00", "2027-01-06 13:30:00", "2027-01-06 08:30:00", "2027-01-06 13:30:00",
        "", "", "61", "40", "52", "88065", "R", point,
    ]
    with_reserve = [
        1, "59168", "2027-01-09 09:00:00", "2027-01-10 16:00:00",
        "2027-01-09 09:00:00", "2027-01-10 16:00:00", "2027-01-16 09:00:00", "2027-01-17 16:00:00",
        "", "", "61", "71", "", "12005", "N", point,
    ]
    first, second = parser.parse_planned([postponed, with_reserve])
    assert first.start.isoformat() == "2027-01-06T08:30:00-05:00"
    assert second.start.isoformat() == "2027-01-09T09:00:00-05:00"
    assert second.end.isoformat() == "2027-01-10T16:00:00-05:00"


def test_marker_without_polygon_uses_distance():
    lon, lat = HOME
    elsewhere = [([(10, 10), (11, 10), (11, 11)], [])]
    near = parser.Marker(lon + 0.001, lat, 5, None, None)
    far = parser.Marker(lon + 0.05, lat, 5, None, None)
    matched, polygons, affected = parser.locate([near, far], [elsewhere], lon, lat)
    assert matched == [near]
    assert affected and not polygons
