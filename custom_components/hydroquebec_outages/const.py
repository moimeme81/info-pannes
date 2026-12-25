"""Constantes pour l'intégration Pannes Hydro-Québec."""
from datetime import timedelta

# Le DOMAIN doit correspondre exactement au nom du dossier
DOMAIN = "hydroquebec_outages"

CONF_ADDRESS = "address"
CONF_LAT = "lat"
CONF_LON = "lon"

BASE_URL = "https://pannes.hydroquebec.com/pannes/donnees/v3_0"
# "bis" = pannes et interruptions en cours, "aip" = interruptions planifiées à venir
URL_VERSION = BASE_URL + "/{kind}version.json"
URL_MARKERS = BASE_URL + "/{kind}markers{version}.json"
URL_KMZ = BASE_URL + "/{kind}poly{version}.kmz"

SCAN_INTERVAL = timedelta(minutes=15)
REQUEST_TIMEOUT = 30

# Rayon approximatif (en degrés) utilisé seulement si les polygones sont indisponibles
FALLBACK_DEGREES = 0.01
