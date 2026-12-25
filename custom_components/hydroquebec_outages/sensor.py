"""Capteurs Pannes Hydro-Québec."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN


@dataclass(frozen=True, kw_only=True)
class HQSensorDescription(SensorEntityDescription):
    value: Callable[[dict], object]
    attributes: Callable[[dict], dict] | None = None


def _outage(field: str, none: str):
    """Valeur de la panne locale ; `none` s'il n'y en a pas."""

    def value(data):
        if data["outage"]:
            return getattr(data["outage"], field)
        return "Inconnu" if data["affected"] else none

    return value


def _planned_attributes(data):
    planned = data["planned"]
    if not planned:
        return {}
    return {"fin_prevue": planned.end, "clients": planned.clients}


# Les clés servent aux unique_id : ne pas les changer
SENSORS = (
    HQSensorDescription(
        key="status",
        name="Statut",
        value=lambda d: "Panne" if d["affected"] else "En service",
    ),
    HQSensorDescription(
        key="total_pannes",
        name="Total pannes (QC)",
        native_unit_of_measurement="pannes",
        icon="mdi:flash-alert",
        value=lambda d: d["total_pannes"],
    ),
    HQSensorDescription(
        key="total_clients",
        name="Clients affectés (QC)",
        native_unit_of_measurement="clients",
        icon="mdi:account-group",
        value=lambda d: d["total_clients"],
    ),
    HQSensorDescription(
        key="local_clients",
        name="Clients affectés (Local)",
        native_unit_of_measurement="clients",
        value=lambda d: d["outage"].clients if d["outage"] else (None if d["affected"] else 0),
    ),
    HQSensorDescription(
        key="type",
        name="Type de panne",
        icon="mdi:alert-decagram-outline",
        value=_outage("type", "Aucune"),
    ),
    HQSensorDescription(
        key="cause",
        name="Cause de la panne",
        icon="mdi:information-outline",
        value=_outage("cause", "Aucune"),
    ),
    HQSensorDescription(
        key="work_status",
        name="Statut des travaux",
        value=_outage("status", "Aucune panne"),
    ),
    HQSensorDescription(
        key="restauration",
        name="Rétablissement prévu",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:clock-outline",
        value=lambda d: d["outage"].end if d["outage"] else None,
    ),
    HQSensorDescription(
        key="planned",
        name="Prochaine interruption planifiée",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:calendar-clock",
        value=lambda d: d["planned"].start if d["planned"] else None,
        attributes=_planned_attributes,
    ),
)


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(
        HQSensor(entry.runtime_data, entry, description) for description in SENSORS
    )


class HQSensor(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True
    entity_description: HQSensorDescription

    def __init__(self, coordinator, entry, description: HQSensorDescription) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{DOMAIN}_{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Hydro-Québec",
            model="Surveillance réseau",
        )

    @property
    def available(self) -> bool:
        if self.entity_description.key == "planned":
            return super().available and self.coordinator.data["planned_available"]
        return super().available

    @property
    def native_value(self):
        return self.entity_description.value(self.coordinator.data)

    @property
    def icon(self):
        key = self.entity_description.key
        value = self.native_value
        if key == "status":
            return "mdi:home-lightning-bolt" if value == "En service" else "mdi:power-plug-off"
        if key == "local_clients":
            return "mdi:account-check" if value == 0 else "mdi:account-alert"
        if key == "work_status":
            return {"Équipe en route": "mdi:truck-fast", "Équipe au travail": "mdi:hard-hat"}.get(
                value, "mdi:tools"
            )
        return self.entity_description.icon

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data
        if self.entity_description.attributes:
            return self.entity_description.attributes(data)
        if self.entity_description.key != "status":
            return None
        attributes = {
            "latitude": self.coordinator.lat,
            "longitude": self.coordinator.lon,
            "derniere_mise_a_jour": data["version"],
        }
        if data["polygon"]:
            attributes["zone_geographique"] = data["polygon"]
        return attributes
