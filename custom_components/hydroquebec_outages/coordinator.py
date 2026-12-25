"""Téléchargement partagé des données et calcul par adresse."""
from __future__ import annotations

import asyncio
import json
import logging
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass

from aiohttp import ClientError

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import parser
from .const import (
    CONF_LAT,
    CONF_LON,
    DOMAIN,
    REQUEST_TIMEOUT,
    SCAN_INTERVAL,
    URL_KMZ,
    URL_MARKERS,
    URL_VERSION,
)

_LOGGER = logging.getLogger(__name__)
# Erreurs attendues : réseau, délai, JSON/KMZ invalide
FETCH_ERRORS = (ClientError, TimeoutError, ValueError, KeyError, zipfile.BadZipFile, ET.ParseError)


@dataclass
class Snapshot:
    version: str
    markers: list[parser.Marker]
    zones: list | None


class HQFeed:
    """Un flux (bis ou aip), partagé entre les adresses et gardé en cache par version."""

    def __init__(self, hass: HomeAssistant, kind: str, parse) -> None:
        self.hass = hass
        self.kind = kind
        self.parse = parse
        self.snapshot: Snapshot | None = None
        self._lock = asyncio.Lock()

    async def _get(self, url: str) -> bytes:
        session = async_get_clientsession(self.hass)
        async with asyncio.timeout(REQUEST_TIMEOUT):
            async with session.get(url) as response:
                response.raise_for_status()
                return await response.read()

    async def _parse(self, func, content: bytes):
        return await self.hass.async_add_executor_job(func, content)

    async def async_get(self) -> Snapshot:
        async with self._lock:
            version = str(json.loads(await self._get(URL_VERSION.format(kind=self.kind))))
            cached = self.snapshot
            if cached and cached.version == version and cached.zones is not None:
                return cached

            content = await self._get(URL_MARKERS.format(kind=self.kind, version=version))
            markers = await self._parse(lambda c: self.parse(json.loads(c)), content)

            try:
                content = await self._get(URL_KMZ.format(kind=self.kind, version=version))
                zones = await self._parse(parser.parse_kmz, content)
                # Des marqueurs sans aucun polygone : format non reconnu
                if markers and not zones:
                    raise ValueError("Aucun polygone lisible")
            except FETCH_ERRORS as err:
                _LOGGER.warning("Polygones %s indisponibles : %s", self.kind, err)
                zones = None

            self.snapshot = Snapshot(version, markers, zones)
            return self.snapshot


def get_feeds(hass: HomeAssistant) -> tuple[HQFeed, HQFeed]:
    if DOMAIN not in hass.data:
        hass.data[DOMAIN] = (
            HQFeed(hass, "bis", parser.parse_outages),
            HQFeed(hass, "aip", parser.parse_planned),
        )
    return hass.data[DOMAIN]


class HQDataUpdateCoordinator(DataUpdateCoordinator[dict]):
    """État d'une adresse."""

    def __init__(self, hass: HomeAssistant, entry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"HQ_{entry.title}",
            update_interval=SCAN_INTERVAL,
        )
        self.lat = entry.data[CONF_LAT]
        self.lon = entry.data[CONF_LON]

    async def _async_update_data(self) -> dict:
        outages, planned = get_feeds(self.hass)
        try:
            current = await outages.async_get()
        except FETCH_ERRORS as err:
            raise UpdateFailed(f"Données d'Hydro-Québec indisponibles : {err}") from err

        # Les interruptions à venir ne doivent pas bloquer les pannes en cours
        try:
            upcoming = await planned.async_get()
        except FETCH_ERRORS as err:
            _LOGGER.warning("Interruptions planifiées indisponibles : %s", err)
            upcoming = None

        return await self.hass.async_add_executor_job(self._compute, current, upcoming)

    def _compute(self, current: Snapshot, upcoming: Snapshot | None) -> dict:
        matched, polygons, affected = parser.locate(
            current.markers, current.zones, self.lon, self.lat
        )
        next_planned = None
        if upcoming is not None:
            now = dt_util.utcnow()
            found, _, _ = parser.locate(upcoming.markers, upcoming.zones, self.lon, self.lat)
            future = [m for m in found if (m.end or m.start) >= now]
            next_planned = min(future, key=lambda m: m.start, default=None)

        return {
            "affected": affected,
            # La panne la plus proche parmi celles dont la zone couvre l'adresse
            "outage": matched[0] if matched else None,
            "polygon": parser.to_geojson(polygons),
            "total_pannes": len(current.markers),
            "total_clients": sum(m.clients for m in current.markers),
            "version": current.version,
            "planned_available": upcoming is not None,
            "planned": next_planned,
        }
