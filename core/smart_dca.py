"""
core/smart_dca.py

Motor de Smart RSI + Drawdown Tilt (0% Cash Drag), segun SPEC_SMART_DCA.md.

Principios clave:
  1. Todas las senales tecnicas (RSI Wilder 14, DD 60d, SMA 50/200 y
     divergencia alcista RSI zero look-ahead) se calculan sobre velas 1D
     ajustadas del subyacente en USD, nunca sobre el CEDEAR ".BA" en ARS
     (para aislar el ruido del dolar CCL).
  2. La ejecucion de ordenes (precio, comision est., nominales enteros y
     vuelto en ARS) usa los precios de ejecucion reales de `holdings_df`.
  3. 0% cash drag: el 100% del presupuesto mensual se asigna en el momento.
     Los activos marcados `core_fijo` reciben su peso exacto; los
     marcados `smart_tilt` redistribuyen el bloque restante segun su
     multiplicador tecnico normalizado.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from core.config_manager import (
    get_modo_dca,
    get_smart_dca_params,
    load_config,
)
from core.rebalancer import (
    COMISION_PCT_APROX,
    RebalancerError,
    _aplica_comision_cocos,
    _preparar_objetivos_y_precios,
    _resolver_ejecucion,
    reasignar_vuelto_enteros,
)
from core.subyacentes import descargar_ohlcv_usd, resolver_subyacente_usd

ZONA_CORE_FIJO = "Core fijo"
ZONA_GANGA = "Ganga"
ZONA_DESCUENTO = "Descuento"
ZONA_EUFORIA = "Euforia"
ZONA_CALIENTE = "Caliente"
ZONA_NEUTRAL = "Neutral"

COLUMNAS_SMART_DCA = [
    "Ticker",
    "Ticker Ejecucion",
    "Categoria",
    "Modo DCA",
    "Subyacente",
    "Nominales a Comprar",
    "Precio Actual",
    "Moneda",
    "Precio ARS",
    "RSI 14",
    "DD 60d",
    "Div Alcista",
    "Ultima Div",
    "Zona",
    "Multiplicador",
    "Anti-Drift",
    "% Objetivo",
    "% Actual",
    "Desviacion pp",
    "DCA Fijo ARS",
    "Asignacion ARS",
    "Diferencia ARS",
    "DCA Fijo USD",
    "Asignacion USD",
    "Diferencia USD",
    "Monto a Invertir ARS",
    "Comision Estimada ARS",
    "Costo Total Estimado ARS",
    "Equivalente USD",
    "Vuelto ARS",
    "Pendiente Previo USD",
    "Pendiente Nuevo USD",
]


@dataclass
class SenalTecnica:
    ticker: str
    subyacente: Optional[str]
    modo_dca: str
    precio_usd: Optional[float]
    fecha_datos: Optional[str]
    velas: int
    rsi_14: Optional[float]
    dd_60d_pct: Optional[float]
    sma_50: Optional[float]
    dist_sma_50_pct: Optional[float]
    sma_200: Optional[float]
    dist_sma_200_pct: Optional[float]
    div_alcista_activa: bool
    ultima_div_fecha: Optional[str]
    dias_desde_div: Optional[int]
    zona: str
    multiplicador: float
    advertencia: Optional[str] = None


@dataclass
class ResultadoSenales:
    senales: Dict[str, SenalTecnica]
    advertencias: List[str] = field(default_factory=list)
    actualizado: str = ""


@dataclass
class ResultadoSmartDCA:
    ordenes: pd.DataFrame
    monto_ars: float
    monto_usd: Optional[float]
    moneda_entrada: str
    modo_unidades: str
    usar_divergencia: bool
    anti_drift: bool
    anti_drift_pp: float
    reasignar_vuelto: bool
    monto_total_asignado: float
    comision_total_estimada: float
    costo_total_estimado: float
    vuelto_total: float
    dolar_ccl: Optional[float] = None
    advertencias: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Indicadores tecnicos exactos (SPEC_SMART_DCA.md §3.2)
# ---------------------------------------------------------------------------
def calcular_rsi_wilder(close: pd.Series, periodo: int = 14) -> pd.Series:
    """
    RSI(14) de Wilder (exacto a TradingView `ta.rsi(close, 14)`).
    Usa RMA (suavizado exponencial de Wilder con alpha = 1 / periodo).
    """
    if periodo < 2:
        raise ValueError("El periodo de RSI debe ser >= 2.")
    serie = pd.to_numeric(close, errors="coerce").dropna().astype(float)
    out = pd.Series(np.nan, index=close.index, dtype=float)
    n = len(serie)
    if n <= periodo:
        return out

    vals = serie.values
    deltas = np.diff(vals)
    gains = np.where(deltas > 0.0, deltas, 0.0)
    losses = np.where(deltas < 0.0, -deltas, 0.0)

    rsi_vals = np.full(n, np.nan, dtype=float)
    avg_gain = float(np.mean(gains[:periodo]))
    avg_loss = float(np.mean(losses[:periodo]))

    def _rsi_de(ag: float, al: float) -> float:
        if al == 0.0:
            return 100.0 if ag > 0.0 else 50.0
        rs = ag / al
        return 100.0 - (100.0 / (1.0 + rs))

    rsi_vals[periodo] = _rsi_de(avg_gain, avg_loss)
    factor = float(periodo - 1)
    for i in range(periodo + 1, n):
        avg_gain = (avg_gain * factor + float(gains[i - 1])) / periodo
        avg_loss = (avg_loss * factor + float(losses[i - 1])) / periodo
        rsi_vals[i] = _rsi_de(avg_gain, avg_loss)

    out.loc[serie.index] = rsi_vals
    return out


def calcular_dd_60d(
    high: pd.Series,
    close: pd.Series,
    ventana: int = 60,
    min_periods: int = 10,
) -> pd.Series:
    """
    Drawdown porcentual respecto al maximo de High en la ventana movil
    de `ventana` velas diarias (`<= 0.0`).
    """
    h = pd.to_numeric(high, errors="coerce").astype(float)
    c = pd.to_numeric(close, errors="coerce").astype(float)
    high_max = h.rolling(window=ventana, min_periods=min_periods).max()
    dd = ((c / high_max) - 1.0) * 100.0
    return dd.clip(upper=0.0)


def calcular_medias_contexto(close: pd.Series) -> Dict[str, Optional[float]]:
    """SMA 50, SMA 200 y distancia porcentual del ultimo cierre a cada una."""
    c = pd.to_numeric(close, errors="coerce").dropna().astype(float)
    if c.empty:
        return {"sma_50": None, "dist_sma_50_pct": None, "sma_200": None, "dist_sma_200_pct": None}
    ultimo = float(c.iloc[-1])

    def _sma(n: int) -> Tuple[Optional[float], Optional[float]]:
        if len(c) < n:
            return None, None
        m = float(c.iloc[-n:].mean())
        if m <= 0:
            return None, None
        return round(m, 4), round((ultimo / m - 1.0) * 100.0, 2)

    sma50, d50 = _sma(50)
    sma200, d200 = _sma(200)
    return {"sma_50": sma50, "dist_sma_50_pct": d50, "sma_200": sma200, "dist_sma_200_pct": d200}


def detectar_divergencia_alcista_rsi(
    low: pd.Series,
    close: pd.Series,
    rsi: pd.Series,
    lb_left: int = 5,
    lb_right: int = 5,
    ventana_reciente: int = 10,
    separacion_min: int = 5,
    separacion_max: int = 60,
    tolerancia_ruptura: float = 0.97,
) -> Dict[str, Any]:
    """
    Detecta divergencias alcistas regulares en RSI(14) sin sesgo de futuro
    (zero look-ahead): un pivote minimo en `p2` recien se confirma en
    `confirm_idx = p2 + lb_right`.
    """
    df = pd.DataFrame({"low": low, "close": close, "rsi": rsi}).dropna()
    n = len(df)
    vacio = {
        "activa": False,
        "ultima_fecha": None,
        "dias_desde_confirmacion": None,
        "precio_pivote": None,
        "rsi_pivote": None,
    }
    if n < lb_left + lb_right + separacion_min + 1:
        return vacio

    low_arr = df["low"].values.astype(float)
    close_arr = df["close"].values.astype(float)
    rsi_arr = df["rsi"].values.astype(float)
    fechas = df.index

    pivotes: List[int] = []
    for i in range(lb_left, n - lb_right):
        izq = rsi_arr[i - lb_left : i]
        der = rsi_arr[i + 1 : i + lb_right + 1]
        if len(izq) == 0 or len(der) == 0:
            continue
        if rsi_arr[i] <= float(np.min(izq)) and rsi_arr[i] < float(np.min(der)):
            pivotes.append(i)

    if len(pivotes) < 2:
        return vacio

    ultima_div = None
    for idx in range(1, len(pivotes)):
        p1 = pivotes[idx - 1]
        p2 = pivotes[idx]
        dist = p2 - p1
        if dist < separacion_min or dist > separacion_max:
            continue
        if low_arr[p2] < low_arr[p1] and rsi_arr[p2] > rsi_arr[p1]:
            confirm_idx = p2 + lb_right
            if confirm_idx < n:
                ultima_div = (p2, confirm_idx)

    if ultima_div is None:
        return vacio

    p2, confirm_idx = ultima_div
    dias_desde = (n - 1) - confirm_idx
    precio_piv = float(low_arr[p2])
    close_actual = float(close_arr[-1])
    ultima_fecha = (
        pd.Timestamp(fechas[confirm_idx]).strftime("%Y-%m-%d")
        if hasattr(fechas[confirm_idx], "strftime")
        else str(fechas[confirm_idx])
    )
    activa = (dias_desde <= ventana_reciente) and (close_actual >= precio_piv * tolerancia_ruptura)

    return {
        "activa": bool(activa),
        "ultima_fecha": ultima_fecha,
        "dias_desde_confirmacion": int(dias_desde),
        "precio_pivote": round(precio_piv, 4),
        "rsi_pivote": round(float(rsi_arr[p2]), 2),
    }


# ---------------------------------------------------------------------------
# Evaluacion de zona y multiplicador (SPEC_SMART_DCA.md §3.3)
# ---------------------------------------------------------------------------
def _es_valido(x: Optional[float]) -> bool:
    return x is not None and not (isinstance(x, float) and (math.isnan(x) or math.isinf(x)))


def evaluar_zona_tilt(
    rsi: Optional[float],
    dd_60d: Optional[float],
    div_alcista_activa: bool,
    params: Optional[Dict[str, Any]] = None,
    usar_divergencia: Optional[bool] = None,
) -> Tuple[str, float]:
    """
    Evalua las zonas en orden estricto de prioridad:
      1. Ganga      (2.0x): RSI < 35 o DD_60d <= -18% o Div. Alcista reciente
      2. Descuento  (1.4x): RSI < 45 o DD_60d <= -10%
      3. Euforia    (0.4x): RSI > 70
      4. Caliente   (0.7x): RSI >= 60
      5. Neutral    (1.0x): resto o si faltan datos
    """
    p = get_smart_dca_params({"meta": {"smart_dca": params or {}}})
    activar_div = p["usar_divergencia"] if usar_divergencia is None else bool(usar_divergencia)

    rsi_ok = _es_valido(rsi)
    dd_ok = _es_valido(dd_60d)

    if (
        (rsi_ok and float(rsi) < p["umbral_rsi_ganga"])
        or (dd_ok and float(dd_60d) <= p["umbral_dd_ganga"])
        or (activar_div and bool(div_alcista_activa))
    ):
        return ZONA_GANGA, float(p["mult_ganga"])

    if (rsi_ok and float(rsi) < p["umbral_rsi_descuento"]) or (dd_ok and float(dd_60d) <= p["umbral_dd_descuento"]):
        return ZONA_DESCUENTO, float(p["mult_descuento"])

    if rsi_ok and float(rsi) > p["umbral_rsi_euforia"]:
        return ZONA_EUFORIA, float(p["mult_euforia"])

    if rsi_ok and float(rsi) >= p["umbral_rsi_caliente"]:
        return ZONA_CALIENTE, float(p["mult_caliente"])

    return ZONA_NEUTRAL, float(p["mult_neutral"])


# ---------------------------------------------------------------------------
# Calculo de senales sobre el portfolio configurado
# ---------------------------------------------------------------------------
def analizar_ohlcv_activo(
    ticker: str,
    subyacente: Optional[str],
    modo_dca: str,
    df_ohlcv: Optional[pd.DataFrame],
    params: Dict[str, Any],
) -> SenalTecnica:
    """Calcula la SenalTecnica de un activo a partir de su DataFrame OHLCV en USD."""
    if subyacente is None or df_ohlcv is None or df_ohlcv.empty:
        adv = (
            "Sin subyacente USD configurado: se usa multiplicador neutro (1.0x)."
            if subyacente is None
            else f"Sin velas USD disponibles para {subyacente}: se usa multiplicador neutro (1.0x)."
        )
        return SenalTecnica(
            ticker=ticker,
            subyacente=subyacente,
            modo_dca=modo_dca,
            precio_usd=None,
            fecha_datos=None,
            velas=0,
            rsi_14=None,
            dd_60d_pct=None,
            sma_50=None,
            dist_sma_50_pct=None,
            sma_200=None,
            dist_sma_200_pct=None,
            div_alcista_activa=False,
            ultima_div_fecha=None,
            dias_desde_div=None,
            zona=ZONA_CORE_FIJO if modo_dca == "core_fijo" else ZONA_NEUTRAL,
            multiplicador=1.0 if modo_dca == "core_fijo" else float(params["mult_neutral"]),
            advertencia=adv if modo_dca != "core_fijo" else None,
        )

    velas = len(df_ohlcv)
    close = df_ohlcv["Close"]
    high = df_ohlcv["High"]
    low = df_ohlcv["Low"]

    rsi_serie = calcular_rsi_wilder(close, periodo=int(params["rsi_periodo"]))
    dd_serie = calcular_dd_60d(
        high,
        close,
        ventana=int(params["dd_ventana"]),
        min_periods=int(params["dd_min_periods"]),
    )
    medias = calcular_medias_contexto(close)
    div = detectar_divergencia_alcista_rsi(
        low,
        close,
        rsi_serie,
        lb_left=int(params["div_lb_left"]),
        lb_right=int(params["div_lb_right"]),
        ventana_reciente=int(params["div_ventana_dias"]),
    )

    ultimo_rsi = float(rsi_serie.iloc[-1]) if pd.notna(rsi_serie.iloc[-1]) else None
    ultimo_dd = float(dd_serie.iloc[-1]) if pd.notna(dd_serie.iloc[-1]) else None
    precio_usd = float(close.iloc[-1]) if pd.notna(close.iloc[-1]) else None
    ultima_fecha = (
        pd.Timestamp(df_ohlcv.index[-1]).strftime("%Y-%m-%d")
        if hasattr(df_ohlcv.index[-1], "strftime")
        else str(df_ohlcv.index[-1])
    )

    adv_list: List[str] = []
    if modo_dca == "core_fijo":
        zona, mult = ZONA_CORE_FIJO, 1.0
    else:
        zona, mult = evaluar_zona_tilt(
            ultimo_rsi,
            ultimo_dd,
            bool(div["activa"]),
            params=params,
        )
        if ultimo_rsi is None or ultimo_dd is None:
            adv_list.append(
                f"{ticker} ({subyacente}) tiene solo {velas} velas USD: indicadores parciales."
            )

    return SenalTecnica(
        ticker=ticker,
        subyacente=subyacente,
        modo_dca=modo_dca,
        precio_usd=round(precio_usd, 4) if precio_usd is not None else None,
        fecha_datos=ultima_fecha,
        velas=velas,
        rsi_14=round(ultimo_rsi, 2) if ultimo_rsi is not None else None,
        dd_60d_pct=round(ultimo_dd, 2) if ultimo_dd is not None else None,
        sma_50=medias["sma_50"],
        dist_sma_50_pct=medias["dist_sma_50_pct"],
        sma_200=medias["sma_200"],
        dist_sma_200_pct=medias["dist_sma_200_pct"],
        div_alcista_activa=bool(div["activa"]),
        ultima_div_fecha=div["ultima_fecha"],
        dias_desde_div=div["dias_desde_confirmacion"],
        zona=zona,
        multiplicador=mult,
        advertencia=" ".join(adv_list) if adv_list else None,
    )


def obtener_senales_tecnicas(
    config: Optional[dict] = None,
    ohlcv_por_simbolo: Optional[Dict[str, pd.DataFrame]] = None,
    params: Optional[Dict[str, Any]] = None,
    forzar_refresh: bool = False,
) -> ResultadoSenales:
    """
    Descarga (o usa los provistos) los OHLCV diarios en USD de todos los
    activos configurados y calcula las senales tecnicas de Smart DCA.
    """
    config = config or load_config()
    p = get_smart_dca_params({"meta": {"smart_dca": {**get_smart_dca_params(config), **(params or {})}}})

    mapa_subyacente: Dict[str, Optional[str]] = {
        t: resolver_subyacente_usd(t, config) for t in config.get("activos", {})
    }
    simbolos_a_pedir = sorted({s for s in mapa_subyacente.values() if s})

    advertencias: List[str] = []
    if ohlcv_por_simbolo is None:
        ohlcv_por_simbolo, adv_descarga = descargar_ohlcv_usd(
            simbolos_a_pedir,
            periodo="18mo",
            forzar_refresh=forzar_refresh,
        )
        advertencias.extend(adv_descarga)

    senales: Dict[str, SenalTecnica] = {}
    for ticker in config.get("activos", {}):
        sub = mapa_subyacente.get(ticker)
        modo = get_modo_dca(ticker, config)
        df_sym = ohlcv_por_simbolo.get(sub) if sub else None
        senal = analizar_ohlcv_activo(ticker, sub, modo, df_sym, p)
        senales[ticker] = senal
        if senal.advertencia:
            advertencias.append(senal.advertencia)

    return ResultadoSenales(
        senales=senales,
        advertencias=advertencias,
        actualizado=datetime.now().isoformat(timespec="seconds"),
    )


# ---------------------------------------------------------------------------
# Motor de asignacion Smart RSI + Drawdown Tilt (0% Cash Drag)
# ---------------------------------------------------------------------------
def calcular_smart_dca(
    holdings_df: pd.DataFrame,
    config: dict,
    monto: float,
    senales: Optional[Dict[str, SenalTecnica]] = None,
    dolar_ccl: Optional[float] = None,
    moneda_entrada: str = "ARS",
    usar_divergencia: Optional[bool] = None,
    anti_drift: Optional[bool] = None,
    anti_drift_pp: Optional[float] = None,
    modo_unidades: str = "enteras",
    reasignar_vuelto: bool = True,
    params: Optional[Dict[str, Any]] = None,
    pendientes_usd: Optional[Dict[str, float]] = None,
) -> ResultadoSmartDCA:
    """
    Calcula la distribucion mensual con Smart RSI + Drawdown Tilt (0% Cash Drag).

    - Bloque `core_fijo`: asignacion fija exacta = `monto_ars * (pct_obj / 100)`.
    - Bloque `smart_tilt`: reparte `B_sat = monto_ars * sum(w_sat)` proporcional
      a `w_j * mult_j`, normalizado al 100% de `B_sat`.
    - `pendientes_usd` (ver core/dca_pendientes.py): lo que cada activo quedo
      debiendo o de mas por comprar CEDEARs enteros en meses anteriores. Solo
      ajusta cuantas unidades se compran; "Asignacion ARS" no cambia.
    """
    if monto is None or monto <= 0:
        raise RebalancerError("El monto a invertir debe ser mayor a 0.")

    moneda_norm = str(moneda_entrada or "ARS").strip().upper()
    if moneda_norm not in ("ARS", "USD"):
        raise RebalancerError("La moneda de entrada debe ser 'ARS' o 'USD'.")

    if moneda_norm == "USD":
        if not dolar_ccl or dolar_ccl <= 0:
            raise RebalancerError("Hace falta el dolar CCL para ingresar el aporte en USD.")
        monto_usd = float(monto)
        monto_ars = round(monto_usd * float(dolar_ccl), 2)
    else:
        monto_ars = float(monto)
        monto_usd = round(monto_ars / float(dolar_ccl), 2) if dolar_ccl and dolar_ccl > 0 else None

    modo_uni = str(modo_unidades or "enteras").strip().lower()
    if modo_uni not in ("enteras", "fracciones"):
        raise RebalancerError("modo_unidades debe ser 'enteras' o 'fracciones'.")

    p = get_smart_dca_params({"meta": {"smart_dca": {**get_smart_dca_params(config), **(params or {})}}})
    usar_div = p["usar_divergencia"] if usar_divergencia is None else bool(usar_divergencia)
    activar_anti_drift = p["anti_drift_activo"] if anti_drift is None else bool(anti_drift)
    umbral_anti_drift = p["anti_drift_umbral_pp"] if anti_drift_pp is None else float(anti_drift_pp)

    holdings, objetivos, advertencias = _preparar_objetivos_y_precios(holdings_df, config)
    valor_cartera_actual = float(holdings["Valor ARS"].fillna(0).sum())
    senales = senales or {}

    filas_base: List[Dict[str, Any]] = []
    anti_drift_activos: List[str] = []

    for ticker, pct_objetivo in objetivos.items():
        if pct_objetivo <= 0 or ticker not in holdings.index:
            continue
        fila = holdings.loc[ticker]
        valor_actual_raw = fila["Valor ARS"]
        valor_actual = 0.0 if pd.isna(valor_actual_raw) else float(valor_actual_raw)
        pct_actual = (valor_actual / valor_cartera_actual * 100.0) if valor_cartera_actual > 0 else 0.0
        desviacion_pp = pct_actual - pct_objetivo

        ejecucion = _resolver_ejecucion(ticker, fila, config)
        modo_dca = get_modo_dca(ticker, config)
        senal = senales.get(ticker)

        rsi_val = senal.rsi_14 if senal else None
        dd_val = senal.dd_60d_pct if senal else None
        div_activa = bool(senal.div_alcista_activa) if senal else False
        ultima_div = senal.ultima_div_fecha if senal else None
        subyacente = senal.subyacente if senal else resolver_subyacente_usd(ticker, config)

        anti_drift_aplicado = False
        if modo_dca == "core_fijo":
            zona = ZONA_CORE_FIJO
            mult = 1.0
        else:
            zona, mult = evaluar_zona_tilt(
                rsi_val,
                dd_val,
                div_activa,
                params=p,
                usar_divergencia=usar_div,
            )
            if activar_anti_drift and desviacion_pp > umbral_anti_drift and mult > 1.0:
                mult = 1.0
                anti_drift_aplicado = True
                anti_drift_activos.append(f"{ticker} (+{desviacion_pp:.1f} pp)")

        filas_base.append(
            {
                "Ticker": ticker,
                "Ticker Ejecucion": ejecucion["Ticker Ejecucion"],
                "Categoria": fila["Categoria"],
                "Modo DCA": modo_dca,
                "Subyacente": subyacente,
                "Precio Actual": ejecucion["Precio Actual"],
                "Moneda": ejecucion["Moneda"],
                "Precio ARS": ejecucion["Precio ARS"],
                "RSI 14": rsi_val,
                "DD 60d": dd_val,
                "Div Alcista": bool(div_activa and usar_div) if modo_dca != "core_fijo" else False,
                "Ultima Div": ultima_div,
                "Zona": zona,
                "Multiplicador": round(float(mult), 2),
                "Anti-Drift": anti_drift_aplicado,
                "% Objetivo": round(float(pct_objetivo), 2),
                "% Actual": round(float(pct_actual), 2),
                "Desviacion pp": round(float(desviacion_pp), 2),
                "_w": float(pct_objetivo) / 100.0,
            }
        )

    if not filas_base:
        raise RebalancerError("No hay activos con % Objetivo > 0 para calcular Smart DCA.")

    if anti_drift_activos:
        advertencias.append(
            f"Tope Anti-Drift activo (>+{umbral_anti_drift:.1f} pp): se limito a 1.0x el multiplicador de {', '.join(anti_drift_activos)}."
        )

    tabla = pd.DataFrame(filas_base)
    suma_w_total = float(tabla["_w"].sum()) or 1.0
    tabla["DCA Fijo ARS"] = (monto_ars * (tabla["_w"] / suma_w_total)).round(2)

    es_core = tabla["Modo DCA"] == "core_fijo"
    w_sat = float(tabla.loc[~es_core, "_w"].sum())
    b_sat = monto_ars * (w_sat / suma_w_total)

    asignaciones = np.zeros(len(tabla), dtype=float)
    scores = np.zeros(len(tabla), dtype=float)

    for i, row in tabla.iterrows():
        if row["Modo DCA"] == "core_fijo":
            asignaciones[i] = monto_ars * (row["_w"] / suma_w_total)
            scores[i] = row["_w"]
        else:
            scores[i] = row["_w"] * float(row["Multiplicador"])

    suma_scores_sat = float(scores[~es_core.values].sum())
    if (~es_core).any():
        if suma_scores_sat > 0:
            for i in tabla.index[~es_core]:
                asignaciones[i] = b_sat * (scores[i] / suma_scores_sat)
        else:
            for i in tabla.index[~es_core]:
                asignaciones[i] = b_sat * (tabla.loc[i, "_w"] / w_sat) if w_sat > 0 else 0.0

    tabla["Asignacion ARS"] = np.round(asignaciones, 2)
    # Ajuste de redondeo de centavos para que la suma de Asignacion ARS cierre exacta en monto_ars
    # (preferimos ajustar sobre el mayor smart_tilt para no mover el centavo de core_fijo).
    diff_centavos = round(monto_ars - float(tabla["Asignacion ARS"].sum()), 2)
    if abs(diff_centavos) > 0 and not tabla.empty:
        cand = tabla.loc[~es_core, "Asignacion ARS"] if (~es_core).any() else tabla["Asignacion ARS"]
        idx_mayor = int(cand.idxmax())
        tabla.at[idx_mayor, "Asignacion ARS"] = round(float(tabla.at[idx_mayor, "Asignacion ARS"]) + diff_centavos, 2)

    tabla["Diferencia ARS"] = (tabla["Asignacion ARS"] - tabla["DCA Fijo ARS"]).round(2)

    if dolar_ccl and dolar_ccl > 0:
        tabla["DCA Fijo USD"] = (tabla["DCA Fijo ARS"] / dolar_ccl).round(2)
        tabla["Asignacion USD"] = (tabla["Asignacion ARS"] / dolar_ccl).round(2)
        tabla["Diferencia USD"] = (tabla["Diferencia ARS"] / dolar_ccl).round(2)
    else:
        tabla["DCA Fijo USD"] = None
        tabla["Asignacion USD"] = None
        tabla["Diferencia USD"] = None

    # --- Pendientes de meses anteriores (solo con CEDEARs enteros) ---
    con_ccl = bool(dolar_ccl and dolar_ccl > 0)
    previo = pd.Series(0.0, index=tabla.index)
    if modo_uni == "enteras" and con_ccl and pendientes_usd:
        previo = tabla["Ticker"].map(lambda t: float(pendientes_usd.get(t, 0.0))).astype(float)
    tabla["Pendiente Previo USD"] = previo.round(2)
    con_pendiente = tabla["Asignacion ARS"] + (previo * float(dolar_ccl) if con_ccl else 0.0)
    if previo.abs().gt(0).any() and con_pendiente.clip(lower=0.0).sum() > 0:
        # Siempre suma `monto`: lo que recupera un activo lo cede el que compro de mas.
        objetivo = con_pendiente.clip(lower=0.0)
        tabla["_objetivo"] = np.floor(objetivo * (monto_ars / objetivo.sum()) * 100) / 100
    else:
        tabla["_objetivo"] = tabla["Asignacion ARS"]

    # --- Calculo de unidades ---
    def _nominales(row) -> float:
        precio_ars = row["Precio ARS"]
        if pd.isna(precio_ars) or precio_ars <= 0:
            return 0.0
        disp = float(row["_objetivo"])
        if _aplica_comision_cocos(row["Ticker"], config):
            disp = disp / (1.0 + COMISION_PCT_APROX / 100.0)
        cant = disp / float(precio_ars)
        if modo_uni == "fracciones":
            return round(cant, 4)
        return float(math.floor(cant))

    tabla["Nominales a Comprar"] = tabla.apply(_nominales, axis=1)

    if modo_uni == "enteras" and reasignar_vuelto:
        precios_map = {
            r["Ticker"]: float(r["Precio ARS"])
            for _, r in tabla.iterrows()
            if pd.notna(r["Precio ARS"]) and r["Precio ARS"] > 0
        }
        com_map = {
            r["Ticker"]: (COMISION_PCT_APROX if _aplica_comision_cocos(r["Ticker"], config) else 0.0)
            for _, r in tabla.iterrows()
        }
        nom_map = {r["Ticker"]: float(r["Nominales a Comprar"]) for _, r in tabla.iterrows()}
        obj_map = {r["Ticker"]: float(r["_objetivo"]) for _, r in tabla.iterrows()}
        prio_map = {
            r["Ticker"]: float(scores[idx])
            for idx, r in tabla.iterrows()
            if r["Asignacion ARS"] > 0
        }
        nuevos_nom = reasignar_vuelto_enteros(
            precios_ars=precios_map,
            comision_pct_por_ticker=com_map,
            nominales_actuales=nom_map,
            objetivo_ars_por_ticker=obj_map,
            prioridad_por_ticker=prio_map,
            monto_total_disponible=monto_ars,
        )
        tabla["Nominales a Comprar"] = tabla["Ticker"].map(nuevos_nom).astype(float)

    tabla["Monto a Invertir ARS"] = (tabla["Nominales a Comprar"] * tabla["Precio ARS"]).round(2)
    tabla["Comision Estimada ARS"] = tabla.apply(
        lambda row: round(float(row["Monto a Invertir ARS"]) * COMISION_PCT_APROX / 100.0, 2)
        if _aplica_comision_cocos(row["Ticker"], config)
        else 0.0,
        axis=1,
    )
    tabla["Costo Total Estimado ARS"] = (tabla["Monto a Invertir ARS"] + tabla["Comision Estimada ARS"]).round(2)
    tabla["Vuelto ARS"] = (tabla["Asignacion ARS"] - tabla["Costo Total Estimado ARS"]).round(2).clip(lower=0.0)

    if modo_uni == "enteras" and con_ccl:
        # Lo que cada activo queda debiendo (+) o de mas (-). El vuelto se descuenta en
        # proporcion a la asignacion: es plata que no se invirtio, no deuda de un activo.
        sobrante = monto_ars - float(tabla["Costo Total Estimado ARS"].sum())
        tabla["Pendiente Nuevo USD"] = (
            (con_pendiente - tabla["Costo Total Estimado ARS"] - sobrante * tabla["Asignacion ARS"] / monto_ars) / float(dolar_ccl)
        ).round(4)
    else:
        tabla["Pendiente Nuevo USD"] = None

    if dolar_ccl and dolar_ccl > 0:
        tabla["Equivalente USD"] = (tabla["Monto a Invertir ARS"] / dolar_ccl).round(2)
    else:
        tabla["Equivalente USD"] = None

    tabla = tabla.sort_values("Asignacion ARS", ascending=False).reset_index(drop=True)
    tabla = tabla[COLUMNAS_SMART_DCA]

    monto_total_asignado = round(float(tabla["Monto a Invertir ARS"].sum()), 2)
    comision_total_estimada = round(float(tabla["Comision Estimada ARS"].sum()), 2)
    costo_total_estimado = round(monto_total_asignado + comision_total_estimada, 2)
    vuelto_total = round(max(monto_ars - costo_total_estimado, 0.0), 2)

    return ResultadoSmartDCA(
        ordenes=tabla,
        monto_ars=monto_ars,
        monto_usd=monto_usd,
        moneda_entrada=moneda_norm,
        modo_unidades=modo_uni,
        usar_divergencia=usar_div,
        anti_drift=activar_anti_drift,
        anti_drift_pp=umbral_anti_drift,
        reasignar_vuelto=bool(reasignar_vuelto),
        monto_total_asignado=monto_total_asignado,
        comision_total_estimada=comision_total_estimada,
        costo_total_estimado=costo_total_estimado,
        vuelto_total=vuelto_total,
        dolar_ccl=dolar_ccl,
        advertencias=advertencias,
    )
