"""
core/splits.py

Splits y cambios de ratio de los activos operados (ej. YPFD 10:1 el
03/08/2026, CEDEAR de SNDK 8:1 el 20/11/2026).

Por que hace falta: el CSV del broker registra cada operacion con los
nominales y el precio DE ESE DIA y no informa el split como movimiento. Sin
ajustar, una tenencia previa al split queda con menos nominales de los
reales, el costo promedio queda en otra escala y la ganancia sale mal.

Que se hace: las operaciones ANTERIORES a cada split se llevan a nominales de
hoy (cantidad x factor, precio / factor). La plata de la operacion (`total`)
no cambia: un split no es una ganancia ni una perdida.
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import time
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import yfinance as yf

from core.market_data import HTTP_TIMEOUT, en_cooldown_rate_limit, get_yf_session
from core.rutas import CACHE_DIR

TIPOS_CON_NOMINALES = {"COMPRA", "VENTA", "DIVIDENDO_ESPECIE"}
CACHE_SPLITS = CACHE_DIR / "splits.json"
TTL_SEG = 12 * 3600

# {ticker: {"splits": [(fecha ISO, factor)], "cierres": {fecha ISO: cierre ajustado por splits}}}
DatosSplits = Dict[str, Dict[str, Any]]


def _operaciones(movimientos: pd.DataFrame) -> pd.DataFrame:
    return movimientos[
        movimientos["tipo_operacion_norm"].isin(TIPOS_CON_NOMINALES)
        & movimientos["ticker"].notna()
        & movimientos["fechaEjecucion"].notna()
    ]


def obtener_splits(movimientos: pd.DataFrame) -> Tuple[DatosSplits, List[str]]:
    """Splits en BYMA (`<ticker>.BA`) de los activos operados, desde la primera
    operacion. Con copia en disco: si Yahoo no responde se usa la ultima."""
    ops = _operaciones(movimientos)
    tickers = sorted({str(t) for t in ops["ticker"]})
    if not tickers:
        return {}, []

    guardado: dict = {}
    try:
        guardado = json.loads(CACHE_SPLITS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    datos_guardados: DatosSplits = guardado.get("datos") or {}
    al_dia = time.time() - float(guardado.get("hora") or 0) < TTL_SEG
    if al_dia and set(tickers) <= set(guardado.get("tickers") or []):
        return datos_guardados, []

    bajada = None
    if not en_cooldown_rate_limit():
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                bajada = yf.download(
                    [f"{t}.BA" for t in tickers],
                    start=ops["fechaEjecucion"].min().normalize() - pd.Timedelta(days=7),
                    actions=True,
                    auto_adjust=False,
                    group_by="ticker",
                    progress=False,
                    threads=True,
                    timeout=HTTP_TIMEOUT,
                    session=get_yf_session(),
                )
        except Exception as e:
            print(f"[splits] Error consultando splits: {e}")
    if bajada is None or bajada.empty:
        return datos_guardados, [
            "No se pudieron consultar los splits en Yahoo Finance; "
            + ("se usa la ultima copia guardada." if datos_guardados else "si un activo tuvo un split, su cantidad y su ganancia pueden estar mal.")
        ]

    datos: DatosSplits = {}
    for t in tickers:
        try:
            sub = bajada[f"{t}.BA"]
            factores = sub["Stock Splits"].dropna()
            cierres = sub["Close"].dropna()
        except KeyError:
            continue
        factores = factores[(factores > 0) & (factores != 1)]
        if factores.empty:
            # Si antes habia un split y ahora Yahoo no trajo NADA del ticker, no se pierde.
            if cierres.empty and t in datos_guardados:
                datos[t] = datos_guardados[t]
            continue
        datos[t] = {
            "splits": [[pd.Timestamp(f).strftime("%Y-%m-%d"), float(x)] for f, x in factores.items()],
            "cierres": {pd.Timestamp(f).strftime("%Y-%m-%d"): float(x) for f, x in cierres.items()},
        }
    try:
        CACHE_SPLITS.parent.mkdir(parents=True, exist_ok=True)
        CACHE_SPLITS.write_text(json.dumps({"hora": time.time(), "tickers": tickers, "datos": datos}), encoding="utf-8")
    except OSError:
        pass
    return datos, []


def _factor_de_operacion(fecha: pd.Timestamp, precio: Optional[float], info: Dict[str, Any]) -> float:
    """Por cuanto multiplicar los nominales de una operacion de `fecha`."""
    factor = 1.0
    for f, x in info["splits"]:
        if fecha < pd.Timestamp(f):
            factor *= float(x)
    if factor == 1.0 or precio is None or pd.isna(precio) or precio <= 0:
        return factor
    # Control: el cierre de Yahoo ya viene ajustado. Si el precio operado se
    # parece mas al cierre ajustado que al original, el CSV ya estaba ajustado.
    previos = [f for f in info.get("cierres", {}) if f <= fecha.strftime("%Y-%m-%d")]
    if previos:
        ratio = float(precio) / float(info["cierres"][max(previos)])
        if ratio > 0 and abs(math.log(ratio)) < abs(math.log(ratio / factor)):
            return 1.0
    return factor


def ajustar_por_splits(movimientos: pd.DataFrame, datos: DatosSplits) -> Tuple[pd.DataFrame, Dict[str, float], List[str]]:
    """
    Devuelve (movimientos ajustados, nominales que agrego el split a la
    tenencia actual por ticker, avisos). No modifica el original.
    """
    if not datos:
        return movimientos, {}, []
    ops = _operaciones(movimientos)
    ops = ops[ops["ticker"].isin(datos)]
    factores = pd.Series(
        [_factor_de_operacion(f.fechaEjecucion.normalize(), f.precio, datos[f.ticker]) for f in ops.itertuples()],
        index=ops.index,
        dtype=float,
    )
    factores = factores[factores != 1.0]
    if factores.empty:
        return movimientos, {}, []

    out = movimientos.copy()
    out["cantidad"] = out["cantidad"].astype(float)
    out["precio"] = out["precio"].astype(float)
    out.loc[factores.index, "cantidad"] *= factores
    out.loc[factores.index, "precio"] /= factores
    dif = (out["cantidad"] - movimientos["cantidad"]).loc[factores.index]
    agregados = {str(t): round(float(v), 8) for t, v in dif.groupby(movimientos.loc[factores.index, "ticker"]).sum().items() if abs(v) > 1e-9}
    avisos = []
    for t in sorted(set(movimientos.loc[factores.index, "ticker"])):
        detalle = ", ".join(f"x{x:g} el {pd.Timestamp(f):%d/%m/%Y}" for f, x in datos[t]["splits"])
        avisos.append(f"{t} tuvo un split ({detalle}): tus operaciones anteriores se pasaron a nominales de hoy.")
    return out, agregados, avisos


def descontar_manuales_de_split(manuales: List[Dict[str, Any]], agregados: Dict[str, float]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    Si cargaste a mano los nominales que te dio un split (porque la app no los
    detectaba), ahora se contarian dos veces. Se ignora SOLO la carga manual que
    coincide exactamente con lo que agrego el split. No borra nada del archivo.
    """
    total: Dict[str, float] = {}
    for m in manuales:
        t = str(m.get("ticker", "")).strip().upper()
        total[t] = total.get(t, 0.0) + float(m.get("cantidad") or 0.0)
    repetidos = {t for t, q in total.items() if t in agregados and q > 0 and abs(q - agregados[t]) < 1e-6}
    if not repetidos:
        return manuales, []
    avisos = [
        f"{t}: tu carga manual de {total[t]:g} nominales es la misma cantidad que agrego el split y no se cuenta dos veces. "
        "Podes borrarla en Configuracion."
        for t in sorted(repetidos)
    ]
    return [m for m in manuales if str(m.get("ticker", "")).strip().upper() not in repetidos], avisos
