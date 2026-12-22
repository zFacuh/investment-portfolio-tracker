"""
core/backtest_dca.py

Backtest personal sin sesgo de futuro (zero look-ahead bias):
compara DCA Fijo vs. Smart RSI + Drawdown Tilt usando las FECHAS y MONTOS
reales de tus aportes en Cocos Capital (convertidos a USD con el CCL
historico de cada dia), sobre velas diarias USD de tus activos objetivo.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from core.config_manager import (
    get_modo_dca,
    get_smart_dca_params,
    get_target_by_ticker,
    load_config,
)
from core.performance import (
    PerformanceError,
    estadisticas_drawdown,
    resumen_rendimiento,
    valores_en_fechas,
)
from core.smart_dca import (
    ZONA_CALIENTE,
    ZONA_CORE_FIJO,
    ZONA_DESCUENTO,
    ZONA_EUFORIA,
    ZONA_GANGA,
    ZONA_NEUTRAL,
    calcular_dd_60d,
    calcular_rsi_wilder,
    evaluar_zona_tilt,
)
from core.subyacentes import descargar_ohlcv_usd, resolver_subyacente_usd


class BacktestError(Exception):
    """Error o falta de datos para simular el backtest historico."""


@dataclass
class ResumenEstrategia:
    nombre: str
    valor_final_usd: float
    capital_aportado_usd: float
    ganancia_usd: float
    ganancia_pct: float
    twr_total: Optional[float]
    twr_anual: Optional[float]
    tir_anual: Optional[float]
    max_drawdown: Optional[float]


@dataclass
class ResultadoBacktestSmart:
    fechas: List[str]
    capital_usd: List[float]
    valor_fijo_usd: List[float]
    valor_smart_usd: List[float]
    valor_real_usd: Optional[List[Optional[float]]]
    fijo: ResumenEstrategia
    smart: ResumenEstrategia
    ventaja_usd: float
    ventaja_pct: float
    por_activo: List[Dict[str, Any]]
    eventos: List[Dict[str, Any]]
    usar_divergencia: bool
    anti_drift: bool
    anti_drift_pp: float
    advertencias: List[str] = field(default_factory=list)


def extraer_aportes_reales_usd(
    movimientos: pd.DataFrame,
    ccl_hist: pd.Series,
) -> pd.DataFrame:
    """
    Agrupa los flujos netos diarios de COMPRA/VENTA del CSV de Cocos
    (`-sum(total)` en ARS) y los convierte a USD usando el CCL vigente de
    cada dia. Positivo = compra neta, negativo = venta neta.
    """
    if movimientos is None or movimientos.empty:
        raise BacktestError("No hay movimientos registrados para simular.")
    if ccl_hist is None or ccl_hist.empty:
        raise BacktestError("Hace falta el dolar CCL historico para convertir tus aportes a USD.")

    ops = movimientos[
        movimientos["tipo_operacion_norm"].isin({"COMPRA", "VENTA"})
        & movimientos["ticker"].notna()
        & movimientos["fechaEjecucion"].notna()
    ].copy()
    if ops.empty:
        raise BacktestError("No hay operaciones de compra o venta en el historial.")

    if "total" in ops.columns and ops["total"].notna().any():
        flujo_fila = -pd.to_numeric(ops["total"], errors="coerce").fillna(0.0)
    else:
        flujo_fila = pd.to_numeric(ops.get("cantidad", 0.0), errors="coerce").fillna(0.0) * pd.to_numeric(
            ops.get("precio", 0.0), errors="coerce"
        ).fillna(0.0)

    ops["_flujo_ars"] = flujo_fila
    ops["_fecha"] = pd.to_datetime(ops["fechaEjecucion"]).dt.normalize()
    diario = ops.groupby("_fecha", as_index=False)["_flujo_ars"].sum().sort_values("_fecha")
    diario = diario.rename(columns={"_fecha": "fecha", "_flujo_ars": "flujo_ars"})

    ccl_vals = valores_en_fechas(ccl_hist, diario["fecha"])
    diario["flujo_usd"] = diario["flujo_ars"].values / ccl_vals
    diario = diario[diario["flujo_usd"].abs() > 1e-6].reset_index(drop=True)

    if diario.empty or not (diario["flujo_usd"] > 0).any():
        raise BacktestError("No hay compras netas positivas para simular.")
    return diario


def _precomputar_senales_causales(
    df_ohlcv: pd.DataFrame,
    params: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Precomputa series estrictamente causales de Close, RSI(14), DD_60d y
    la lista ordenada de divergencias alcistas confirmadas `(confirm_pos, low_p2)`.
    """
    close = pd.to_numeric(df_ohlcv["Close"], errors="coerce").astype(float)
    high = pd.to_numeric(df_ohlcv["High"], errors="coerce").astype(float)
    low = pd.to_numeric(df_ohlcv["Low"], errors="coerce").astype(float)

    rsi = calcular_rsi_wilder(close, periodo=int(params["rsi_periodo"]))
    dd = calcular_dd_60d(
        high,
        close,
        ventana=int(params["dd_ventana"]),
        min_periods=int(params["dd_min_periods"]),
    )

    df_div = pd.DataFrame({"low": low, "close": close, "rsi": rsi}).dropna()
    lb_l = int(params["div_lb_left"])
    lb_r = int(params["div_lb_right"])
    divergencias: List[Tuple[int, float]] = []

    if len(df_div) >= lb_l + lb_r + 6:
        low_arr = df_div["low"].values.astype(float)
        rsi_arr = df_div["rsi"].values.astype(float)
        idx_div = df_div.index

        pivotes: List[int] = []
        for i in range(lb_l, len(df_div) - lb_r):
            izq = rsi_arr[i - lb_l : i]
            der = rsi_arr[i + 1 : i + lb_r + 1]
            if len(izq) and len(der) and rsi_arr[i] <= float(np.min(izq)) and rsi_arr[i] < float(np.min(der)):
                pivotes.append(i)

        # Mapeamos la fecha de confirmacion a la posicion dentro de `df_ohlcv.index`
        pos_map = {ts: k for k, ts in enumerate(df_ohlcv.index)}
        for k in range(1, len(pivotes)):
            p1, p2 = pivotes[k - 1], pivotes[k]
            dist = p2 - p1
            if 5 <= dist <= 60 and low_arr[p2] < low_arr[p1] and rsi_arr[p2] > rsi_arr[p1]:
                confirm_ts = idx_div[p2 + lb_r]
                c_pos = pos_map.get(confirm_ts)
                if c_pos is not None:
                    divergencias.append((int(c_pos), float(low_arr[p2])))

    return {
        "index": df_ohlcv.index,
        "close": close,
        "rsi": rsi,
        "dd": dd,
        "divergencias": divergencias,
        "div_ventana_dias": int(params["div_ventana_dias"]),
    }


def _estado_causal_en_fecha(
    precomp: Dict[str, Any],
    fecha: pd.Timestamp,
) -> Optional[Dict[str, Any]]:
    """
    Devuelve `{precio, rsi, dd, div_activa}` mirando UNICAMENTE barras con
    fecha <= `fecha` (zero look-ahead). Devuelve None si `fecha` es anterior
    a la primera vela del activo.
    """
    idx: pd.DatetimeIndex = precomp["index"]
    pos = int(idx.searchsorted(fecha, side="right")) - 1
    if pos < 0:
        return None

    precio = float(precomp["close"].iloc[pos])
    rsi_val = precomp["rsi"].iloc[pos]
    dd_val = precomp["dd"].iloc[pos]

    div_activa = False
    ventana = precomp["div_ventana_dias"]
    for c_pos, low_p2 in reversed(precomp["divergencias"]):
        if c_pos > pos:
            continue
        if (pos - c_pos) <= ventana and precio >= low_p2 * 0.97:
            div_activa = True
        break

    return {
        "precio": precio,
        "rsi": float(rsi_val) if pd.notna(rsi_val) else None,
        "dd": float(dd_val) if pd.notna(dd_val) else None,
        "div_activa": div_activa,
    }


def _periodo_para_historia(primera_fecha: pd.Timestamp) -> str:
    dias = (pd.Timestamp.today().normalize() - primera_fecha.normalize()).days
    if dias <= 180:
        return "18mo"
    if dias <= 1400:
        return "5y"
    return "max"


def simular_backtest_smart_dca(
    movimientos: pd.DataFrame,
    config: Optional[dict],
    ccl_hist: pd.Series,
    ohlcv_por_simbolo: Optional[Dict[str, pd.DataFrame]] = None,
    curva_real_usd: Optional[pd.Series] = None,
    usar_divergencia: Optional[bool] = None,
    anti_drift: Optional[bool] = None,
    anti_drift_pp: Optional[float] = None,
    params: Optional[Dict[str, Any]] = None,
) -> ResultadoBacktestSmart:
    """
    Simula DCA Fijo vs. Smart Tilt sobre las fechas y montos reales en USD
    de `movimientos`, sin sesgo de futuro.
    """
    config = config or load_config()
    p = get_smart_dca_params({"meta": {"smart_dca": {**get_smart_dca_params(config), **(params or {})}}})
    usar_div = p["usar_divergencia"] if usar_divergencia is None else bool(usar_divergencia)
    activar_anti_drift = p["anti_drift_activo"] if anti_drift is None else bool(anti_drift)
    umbral_anti_drift = p["anti_drift_umbral_pp"] if anti_drift_pp is None else float(anti_drift_pp)

    aportes = extraer_aportes_reales_usd(movimientos, ccl_hist)
    objetivos_all = get_target_by_ticker(config)
    activos_obj = {t: w for t, w in objetivos_all.items() if w > 0}
    if not activos_obj:
        raise BacktestError("No hay activos con peso objetivo > 0 en la configuracion.")

    mapa_sub = {t: resolver_subyacente_usd(t, config) for t in activos_obj}
    simbolos = sorted({s for s in mapa_sub.values() if s})

    advertencias: List[str] = []
    if ohlcv_por_simbolo is None:
        periodo = _periodo_para_historia(pd.Timestamp(aportes["fecha"].iloc[0]))
        ohlcv_por_simbolo, adv_desc = descargar_ohlcv_usd(simbolos, periodo=periodo)
        advertencias.extend(adv_desc)

    precomp_por_ticker: Dict[str, Dict[str, Any]] = {}
    sin_datos: List[str] = []
    for t in activos_obj:
        sub = mapa_sub.get(t)
        df_sym = ohlcv_por_simbolo.get(sub) if sub else None
        if df_sym is None or df_sym.empty:
            sin_datos.append(t)
        else:
            precomp_por_ticker[t] = _precomputar_senales_causales(df_sym, p)

    if not precomp_por_ticker:
        raise BacktestError("No se encontraron velas historicas en USD para ningun activo de la cartera.")
    if sin_datos:
        advertencias.append(
            f"Sin velas USD para {', '.join(sin_datos)}: el backtest renormaliza los pesos entre el resto de los activos."
        )

    tickers = list(precomp_por_ticker.keys())
    modos = {t: get_modo_dca(t, config) for t in tickers}

    unidades_fijo = {t: 0.0 for t in tickers}
    unidades_smart = {t: 0.0 for t in tickers}
    aportado_fijo = {t: 0.0 for t in tickers}
    aportado_smart = {t: 0.0 for t in tickers}
    comprado_u_fijo = {t: 0.0 for t in tickers}
    comprado_u_smart = {t: 0.0 for t in tickers}
    zonas_count = {t: {"ganga": 0, "descuento": 0, "neutral": 0, "caliente_euforia": 0} for t in tickers}

    # Historial diario de unidades y flujos para reconstruir la curva USD
    primera_fecha = pd.Timestamp(aportes["fecha"].iloc[0])
    ultima_vela = max(precomp_por_ticker[t]["index"].max() for t in tickers)
    ultima_fecha = max(ultima_vela, pd.Timestamp(aportes["fecha"].iloc[-1]))
    rango = pd.date_range(start=primera_fecha, end=ultima_fecha, freq="D")

    precios_diarios = pd.DataFrame(
        {
            t: precomp_por_ticker[t]["close"].reindex(rango).ffill().fillna(0.0)
            for t in tickers
        },
        index=rango,
    )

    deltas_u_fijo = pd.DataFrame(0.0, index=rango, columns=tickers)
    deltas_u_smart = pd.DataFrame(0.0, index=rango, columns=tickers)
    flujos_serie = pd.Series(0.0, index=rango, dtype=float)

    activos_sin_historia_en_algun_aporte: set[str] = set()
    eventos: List[Dict[str, Any]] = []

    for _, fila in aportes.iterrows():
        fecha_d = pd.Timestamp(fila["fecha"])
        flujo = float(fila["flujo_usd"])

        estados = {t: _estado_causal_en_fecha(precomp_por_ticker[t], fecha_d) for t in tickers}
        disponibles = [t for t, st in estados.items() if st is not None and st["precio"] > 0]
        no_disp = [t for t in tickers if t not in disponibles]
        if no_disp:
            activos_sin_historia_en_algun_aporte.update(no_disp)
        if not disponibles:
            continue

        flujos_serie.loc[fecha_d] += flujo

        if flujo < 0:
            # Venta neta: retiro proporcional de ambas carteras para conservar comparacion justa
            retiro = abs(flujo)
            val_fijo = sum(unidades_fijo[t] * estados[t]["precio"] for t in disponibles)
            if val_fijo > 1e-9:
                factor_f = max(0.0, 1.0 - min(retiro, val_fijo) / val_fijo)
                for t in tickers:
                    du = unidades_fijo[t] * (factor_f - 1.0)
                    unidades_fijo[t] *= factor_f
                    deltas_u_fijo.loc[fecha_d, t] += du

            val_smart = sum(unidades_smart[t] * estados[t]["precio"] for t in disponibles)
            if val_smart > 1e-9:
                factor_s = max(0.0, 1.0 - min(retiro, val_smart) / val_smart)
                for t in tickers:
                    du = unidades_smart[t] * (factor_s - 1.0)
                    unidades_smart[t] *= factor_s
                    deltas_u_smart.loc[fecha_d, t] += du
            continue

        # Compra neta (`flujo > 0`)
        suma_w_disp = sum(activos_obj[t] for t in disponibles) or 1.0
        w_norm = {t: activos_obj[t] / suma_w_disp for t in disponibles}

        # 1. DCA Fijo
        montos_fijo = {t: flujo * w_norm[t] for t in disponibles}
        for t in disponibles:
            du = montos_fijo[t] / estados[t]["precio"]
            unidades_fijo[t] += du
            deltas_u_fijo.loc[fecha_d, t] += du
            aportado_fijo[t] += montos_fijo[t]
            comprado_u_fijo[t] += du

        # 2. Smart Tilt
        val_total_smart = sum(unidades_smart[t] * estados[t]["precio"] for t in disponibles)
        core_disp = [t for t in disponibles if modos[t] == "core_fijo"]
        sat_disp = [t for t in disponibles if modos[t] != "core_fijo"]

        montos_smart: Dict[str, float] = {}
        for t in core_disp:
            montos_smart[t] = flujo * w_norm[t]

        zonas_evento: List[str] = []
        if sat_disp:
            b_sat = flujo * sum(w_norm[t] for t in sat_disp)
            scores_sat: Dict[str, float] = {}
            for t in sat_disp:
                st = estados[t]
                zona, mult = evaluar_zona_tilt(
                    st["rsi"],
                    st["dd"],
                    st["div_activa"],
                    params=p,
                    usar_divergencia=usar_div,
                )
                if zona == ZONA_GANGA:
                    zonas_count[t]["ganga"] += 1
                    zonas_evento.append(f"{t}: Ganga ({mult:.1f}x)")
                elif zona == ZONA_DESCUENTO:
                    zonas_count[t]["descuento"] += 1
                    zonas_evento.append(f"{t}: Desc ({mult:.1f}x)")
                elif zona in (ZONA_CALIENTE, ZONA_EUFORIA):
                    zonas_count[t]["caliente_euforia"] += 1
                    zonas_evento.append(f"{t}: {zona} ({mult:.1f}x)")
                else:
                    zonas_count[t]["neutral"] += 1

                if activar_anti_drift and val_total_smart > 0 and mult > 1.0:
                    peso_actual_pct = (unidades_smart[t] * st["precio"] / val_total_smart) * 100.0
                    peso_obj_pct = w_norm[t] * 100.0
                    if (peso_actual_pct - peso_obj_pct) > umbral_anti_drift:
                        mult = 1.0

                scores_sat[t] = w_norm[t] * mult

            suma_scores = sum(scores_sat.values())
            for t in sat_disp:
                if suma_scores > 0:
                    montos_smart[t] = b_sat * (scores_sat[t] / suma_scores)
                else:
                    w_sat_sum = sum(w_norm[k] for k in sat_disp) or 1.0
                    montos_smart[t] = b_sat * (w_norm[t] / w_sat_sum)

        for t in disponibles:
            du = montos_smart[t] / estados[t]["precio"]
            unidades_smart[t] += du
            deltas_u_smart.loc[fecha_d, t] += du
            aportado_smart[t] += montos_smart[t]
            comprado_u_smart[t] += du

        desvio_usd = 0.5 * sum(abs(montos_smart[t] - montos_fijo[t]) for t in disponibles)
        eventos.append(
            {
                "fecha": fecha_d.strftime("%Y-%m-%d"),
                "aporte_usd": round(flujo, 2),
                "reasignado_usd": round(desvio_usd, 2),
                "zonas": ", ".join(zonas_evento) if zonas_evento else "Todas neutrales",
            }
        )

    if activos_sin_historia_en_algun_aporte:
        advertencias.append(
            f"En fechas tempranas aun no cotizaban {', '.join(sorted(activos_sin_historia_en_algun_aporte))}: "
            "para esos aportes los pesos se renormalizaron sobre los activos ya listados."
        )

    inv_fijo = deltas_u_fijo.cumsum()
    inv_smart = deltas_u_smart.cumsum()

    serie_fijo = (inv_fijo * precios_diarios).sum(axis=1)
    serie_smart = (inv_smart * precios_diarios).sum(axis=1)
    capital_serie = flujos_serie.cumsum()

    def _resumir(nombre: str, serie_val: pd.Series) -> ResumenEstrategia:
        v_fin = float(serie_val.iloc[-1])
        cap = float(capital_serie.iloc[-1])
        gan = v_fin - cap
        gan_pct = (gan / cap * 100.0) if cap > 0 else 0.0
        try:
            rr = resumen_rendimiento(serie_val, capital_serie, factor=None, unidad="USD")
            dd = estadisticas_drawdown(rr.indice).max_drawdown  # ya viene en %
            twr_tot = rr.twr_total * 100.0
            twr_an = rr.twr_anual * 100.0 if rr.twr_anual is not None else None
            tir_an = rr.tir_anual * 100.0 if rr.tir_anual is not None else None
        except PerformanceError:
            twr_tot = twr_an = tir_an = dd = None
        return ResumenEstrategia(
            nombre=nombre,
            valor_final_usd=round(v_fin, 2),
            capital_aportado_usd=round(cap, 2),
            ganancia_usd=round(gan, 2),
            ganancia_pct=round(gan_pct, 2),
            twr_total=round(twr_tot, 2) if twr_tot is not None else None,
            twr_anual=round(twr_an, 2) if twr_an is not None else None,
            tir_anual=round(tir_an, 2) if tir_an is not None else None,
            max_drawdown=round(dd, 2) if dd is not None else None,
        )

    res_fijo = _resumir("DCA Fijo", serie_fijo)
    res_smart = _resumir("Smart Tilt", serie_smart)

    ventaja_usd = round(res_smart.valor_final_usd - res_fijo.valor_final_usd, 2)
    ventaja_pct = (
        round((res_smart.valor_final_usd / res_fijo.valor_final_usd - 1.0) * 100.0, 2)
        if res_fijo.valor_final_usd > 0
        else 0.0
    )

    por_activo: List[Dict[str, Any]] = []
    for t in tickers:
        af = aportado_fijo[t]
        asm = aportado_smart[t]
        uf = comprado_u_fijo[t]
        usm = comprado_u_smart[t]
        pf = (af / uf) if uf > 1e-12 else None
        psm = (asm / usm) if usm > 1e-12 else None
        mejora = ((psm / pf - 1.0) * 100.0) if (pf and psm) else None
        zc = zonas_count[t]
        por_activo.append(
            {
                "ticker": t,
                "modo_dca": modos[t],
                "peso_obj_pct": round(activos_obj[t], 2),
                "precio_prom_fijo": round(pf, 2) if pf is not None else None,
                "precio_prom_smart": round(psm, 2) if psm is not None else None,
                "mejora_costo_pct": round(mejora, 2) if mejora is not None else None,
                "aportado_fijo_usd": round(af, 2),
                "aportado_smart_usd": round(asm, 2),
                "unidades_fijo": round(uf, 4),
                "unidades_smart": round(usm, 4),
                "veces_ganga": zc["ganga"],
                "veces_descuento": zc["descuento"],
                "veces_neutral": zc["neutral"],
                "veces_caliente_euforia": zc["caliente_euforia"],
            }
        )

    real_alineada: Optional[List[Optional[float]]] = None
    if curva_real_usd is not None and not curva_real_usd.empty:
        alineada = curva_real_usd.reindex(rango).ffill()
        if alineada.notna().any():
            real_alineada = [round(float(x), 2) if pd.notna(x) else None for x in alineada.values]

    return ResultadoBacktestSmart(
        fechas=[d.strftime("%Y-%m-%d") for d in rango],
        capital_usd=[round(float(x), 2) for x in capital_serie.values],
        valor_fijo_usd=[round(float(x), 2) for x in serie_fijo.values],
        valor_smart_usd=[round(float(x), 2) for x in serie_smart.values],
        valor_real_usd=real_alineada,
        fijo=res_fijo,
        smart=res_smart,
        ventaja_usd=ventaja_usd,
        ventaja_pct=ventaja_pct,
        por_activo=por_activo,
        eventos=list(reversed(eventos)),  # mas reciente primero
        usar_divergencia=usar_div,
        anti_drift=activar_anti_drift,
        anti_drift_pp=umbral_anti_drift,
        advertencias=advertencias,
    )
