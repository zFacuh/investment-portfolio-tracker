"""
core/dca_pendientes.py

Saldo que arrastra el Smart DCA entre meses. Con CEDEARs enteros, un activo
caro puede recibir menos de lo que le tocaba (o nada). Al registrar una compra
se guarda cuanto quedo debiendo o de mas cada activo, y el calculo del mes
siguiente lo compensa. No cambia senales ni multiplicadores.

Se guarda en USD para que la inflacion no licue lo pendiente. Cada registro
tiene el saldo ya acumulado: el vigente es el ultimo, y deshacer es sacarlo.
"""

from __future__ import annotations

import json
import math
from datetime import datetime
from typing import Dict, List

from core.rutas import DATA_DIR

PENDIENTES_PATH = DATA_DIR / "dca_pendientes.json"


class PendientesError(Exception):
    """El archivo de pendientes no se pudo leer o escribir."""


def cargar_compras() -> List[dict]:
    if not PENDIENTES_PATH.exists():
        return []
    try:
        datos = json.loads(PENDIENTES_PATH.read_text(encoding="utf-8"))
        compras = datos["compras"]
        if not isinstance(compras, list):
            raise ValueError("formato inesperado")
        return compras
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise PendientesError(f"No se pudieron leer los pendientes del DCA: {e}")


def _guardar(compras: List[dict]) -> None:
    try:
        PENDIENTES_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = PENDIENTES_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"compras": compras}, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(PENDIENTES_PATH)
    except OSError as e:
        raise PendientesError(f"No se pudieron guardar los pendientes del DCA: {e}")


def saldos_vigentes() -> Dict[str, float]:
    compras = cargar_compras()
    return {str(t): float(v) for t, v in compras[-1]["saldos_usd"].items()} if compras else {}


def registrar_compra(monto_ars: float, saldos_usd: Dict[str, float]) -> None:
    limpio = {str(t).strip().upper(): round(float(v), 4) for t, v in saldos_usd.items()}
    if any(not math.isfinite(v) for v in limpio.values()):
        raise PendientesError("Los pendientes tienen un valor invalido.")
    compras = cargar_compras()
    compras.append({"fecha": datetime.now().isoformat(timespec="seconds"), "monto_ars": round(float(monto_ars), 2), "saldos_usd": limpio})
    _guardar(compras)


def deshacer_ultima() -> None:
    compras = cargar_compras()
    if compras:
        _guardar(compras[:-1])
