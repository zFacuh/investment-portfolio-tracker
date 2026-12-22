"""
desktop/backend/aportes.py

Datos de la pestana "Aportes y dividendos". Misma logica que ui/tab_aportes.py
(Streamlit), devolviendo JSON. Todo el calculo sale de core/performance.py.
"""

from __future__ import annotations

import math
from typing import Any, Optional

import pandas as pd

from core.backtest_dca import BacktestError, simular_backtest_smart_dca
from core.macro_data import ccl_diario
from core.performance import (
    TIPO_RENTA,
    PerformanceError,
    analisis_timing,
    historial_aportes,
    historial_dividendos,
    operaciones_de_ticker,
    valores_en_fechas,
)


def _n(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def aportes(movimientos: pd.DataFrame, ccl_hist: Optional[pd.Series]) -> dict:
    h = historial_aportes(movimientos, ccl=ccl_hist)
    m = h.mensual
    tiene_usd = "Neto USD" in m.columns and ccl_hist is not None
    return {
        "en_usd": tiene_usd,
        "neto": _n(h.neto),
        "neto_usd": _n(h.neto_usd),
        "depositado": _n(h.total_depositado),
        "retirado": _n(h.total_retirado),
        "promedio_6m": _n(h.promedio_mensual_6m),
        "promedio_6m_usd": _n(h.promedio_mensual_6m_usd),
        "racha": int(h.racha_actual),
        "meses_con_aporte": int(h.meses_con_aporte),
        "meses_totales": int(h.meses_totales),
        "mensual": [
            {
                "mes": d.strftime("%Y-%m"),
                "depositos": _n(f.get("Depositos")),
                "retiros": _n(f.get("Retiros")),
                "neto": _n(f.get("Neto")),
                "neto_usd": _n(f.get("Neto USD")) if tiene_usd else None,
                "acumulado": _n(f.get("Acumulado")),
                "acumulado_usd": _n(f.get("Acumulado USD")) if tiene_usd else None,
            }
            for d, f in m.iterrows()
        ],
    }


def dividendos(movimientos: pd.DataFrame, ccl_hist: Optional[pd.Series], capital: Optional[float]) -> dict:
    if ccl_hist is None:
        return {"error": "Hace falta el dólar CCL histórico para valuar los dividendos en dólares."}
    d = historial_dividendos(movimientos, ccl_hist)
    especie = [
        {"ticker": str(r["Ticker"]), "nominales": _n(r["Nominales recibidos"])} for _, r in d.en_especie.iterrows()
    ] if not d.en_especie.empty else []
    return {
        "ultimos_12m_ars": _n(d.ultimos_12m_ars),
        "ultimos_12m_usd": _n(d.ultimos_12m_usd),
        "total_ars": _n(d.total_ars),
        "total_usd": _n(d.total_usd),
        "rendimiento": _n(d.ultimos_12m_ars / capital) if capital else None,
        "meses": [x.strftime("%Y-%m") for x in d.mensual_ars.index],
        "por_tipo": {str(t): [_n(v) for v in d.mensual_ars[t].values] for t in d.mensual_ars.columns},
        "tiene_renta": TIPO_RENTA in d.mensual_ars.columns,
        "en_especie": especie,
    }


def tickers_operados(movimientos: pd.DataFrame, curva) -> list:
    """Activos con operaciones y precio historico, los de mayor monto operado primero."""
    if curva is None or curva.precios_diarios is None:
        return []
    ops = movimientos[movimientos["tipo_operacion_norm"].isin(["COMPRA", "VENTA"])]
    monto = ops.groupby("ticker")["total"].apply(lambda s: s.abs().sum())
    return [str(tk) for tk in monto.sort_values(ascending=False).index if tk in curva.precios_diarios.columns]


def compras(movimientos: pd.DataFrame, curva, ccl_hist: Optional[pd.Series], ticker: str, unidad: str) -> dict:
    precios = curva.precios_diarios
    usd = unidad == "usd" and ccl_hist is not None
    ops = operaciones_de_ticker(movimientos, ticker)
    serie = precios[ticker].dropna()
    serie = serie[ops["Fecha"].min() - pd.Timedelta(days=20):]
    if usd:
        serie = serie / ccl_diario(ccl_hist, serie.index)
        ops = ops.copy()
        ops["Precio"] = ops["Precio"].values / valores_en_fechas(ccl_hist, ops["Fecha"])
    try:
        t = analisis_timing(precios[ticker], operaciones_de_ticker(movimientos, ticker), factor=ccl_hist if usd else None)
        timing = {
            "promedio_compra": _n(t.precio_promedio_compra),
            "promedio_periodo": _n(t.precio_promedio_periodo),
            "referencia_dca": _n(t.precio_referencia_dca),
            "ventaja_pct": _n(t.ventaja_pct),
            "bajo_precio_actual": _n(t.pct_compras_bajo_precio_actual),
            "precio_actual": _n(t.precio_actual),
            "n_compras": int(t.n_compras),
            "n_ventas": int(t.n_ventas),
        }
    except PerformanceError:
        timing = None
    return {
        "ticker": ticker,
        "unidad": "usd" if usd else "ars",
        "precio": {"fechas": [d.strftime("%Y-%m-%d") for d in serie.index], "valores": [_n(v) for v in serie.values]},
        "operaciones": [
            {"fecha": f["Fecha"].strftime("%Y-%m-%d"), "tipo": str(f["Tipo"]), "cantidad": _n(f["Cantidad"]), "precio": _n(f["Precio"])}
            for _, f in ops.iterrows()
        ],
        "timing": timing,
    }


def _serializar_resumen_bt(r) -> dict:
    return {
        "nombre": r.nombre,
        "valor_final_usd": _n(r.valor_final_usd),
        "capital_aportado_usd": _n(r.capital_aportado_usd),
        "ganancia_usd": _n(r.ganancia_usd),
        "ganancia_pct": _n(r.ganancia_pct),
        "twr_total": _n(r.twr_total),
        "twr_anual": _n(r.twr_anual),
        "tir_anual": _n(r.tir_anual),
        "max_drawdown": _n(r.max_drawdown),
    }


def backtest_smart(
    movimientos: pd.DataFrame,
    config: dict,
    ccl_hist: Optional[pd.Series],
    curva,
    usar_divergencia: Optional[bool] = None,
    anti_drift: Optional[bool] = None,
    anti_drift_pp: Optional[float] = None,
) -> dict:
    if ccl_hist is None or ccl_hist.empty:
        raise BacktestError("Hace falta el dólar CCL histórico para simular el backtest en dólares.")

    curva_real_usd = None
    if curva is not None and getattr(curva, "valor_ars", None) is not None and len(curva.valor_ars):
        curva_real_usd = curva.valor_ars / ccl_diario(ccl_hist, curva.valor_ars.index)

    res = simular_backtest_smart_dca(
        movimientos=movimientos,
        config=config,
        ccl_hist=ccl_hist,
        curva_real_usd=curva_real_usd,
        usar_divergencia=usar_divergencia,
        anti_drift=anti_drift,
        anti_drift_pp=anti_drift_pp,
    )
    return {
        "fechas": res.fechas,
        "capital_usd": [_n(x) for x in res.capital_usd],
        "valor_fijo_usd": [_n(x) for x in res.valor_fijo_usd],
        "valor_smart_usd": [_n(x) for x in res.valor_smart_usd],
        "valor_real_usd": ([_n(x) for x in res.valor_real_usd] if res.valor_real_usd is not None else None),
        "fijo": _serializar_resumen_bt(res.fijo),
        "smart": _serializar_resumen_bt(res.smart),
        "ventaja_usd": _n(res.ventaja_usd),
        "ventaja_pct": _n(res.ventaja_pct),
        "por_activo": [
            {
                **row,
                "peso_obj_pct": _n(row.get("peso_obj_pct")),
                "precio_prom_fijo": _n(row.get("precio_prom_fijo")),
                "precio_prom_smart": _n(row.get("precio_prom_smart")),
                "mejora_costo_pct": _n(row.get("mejora_costo_pct")),
                "aportado_fijo_usd": _n(row.get("aportado_fijo_usd")),
                "aportado_smart_usd": _n(row.get("aportado_smart_usd")),
                "unidades_fijo": _n(row.get("unidades_fijo")),
                "unidades_smart": _n(row.get("unidades_smart")),
            }
            for row in res.por_activo
        ],
        "eventos": [
            {
                "fecha": e["fecha"],
                "aporte_usd": _n(e.get("aporte_usd")),
                "reasignado_usd": _n(e.get("reasignado_usd")),
                "zonas": e["zonas"],
            }
            for e in res.eventos
        ],
        "usar_divergencia": res.usar_divergencia,
        "anti_drift": res.anti_drift,
        "anti_drift_pp": _n(res.anti_drift_pp),
        "advertencias": res.advertencias,
    }
