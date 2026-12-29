"""Fuente única de los niveles de calidad adaptativos de OngakuDownloader."""
from __future__ import annotations

QUALITY_RATIOS = {
    "max": 1.0,
    "medium_high": 0.75,
    "medium": 0.5,
    "medium_low": 0.375,
    "low": 0.25,
}

QUALITY_LEVELS = tuple(QUALITY_RATIOS)
DEFAULT_QUALITY = "max"

QUALITY_LABELS = {
    "max": "Máxima · la mejor disponible por canción",
    "medium_high": "Media alta · ~75 % de la calidad",
    "medium": "Media · ~50 % (la mitad)",
    "medium_low": "Media baja · ~37 % de la calidad",
    "low": "Baja · ~25 % (archivos pequeños)",
}

QUALITY_OPTIONS = tuple((tier, QUALITY_LABELS[tier]) for tier in QUALITY_LEVELS)

# Bitrates conservadores de respaldo si la sonda adaptativa falla.
QUALITY_FALLBACK_BITRATES = {
    "max": "160",
    "medium_high": "128",
    "medium": "96",
    "medium_low": "64",
    "low": "48",
}


def normalize_quality(value: object) -> str:
    quality = str(value or DEFAULT_QUALITY).lower()
    return quality if quality in QUALITY_RATIOS else DEFAULT_QUALITY
