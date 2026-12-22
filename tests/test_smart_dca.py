"""
tests/test_smart_dca.py

Tests unitarios offline para core/smart_dca.py y core/subyacentes.py:
  - RSI(14) Wilder exacto
  - Drawdown 60d con min_periods
  - Divergencia alcista RSI zero look-ahead
  - Evaluacion de zonas y prioridades
  - Asignacion Smart DCA (0% cash drag, Core fijo + Smart tilt, IBIT en Core,
    Anti-Drift, enteras con reasignacion de vuelto vs fracciones, entrada USD)
  - Resolucion de subyacentes USD y cache en disco
"""

import numpy as np
import pandas as pd
import pytest

from core.config_manager import get_smart_dca_params
from core.smart_dca import (
    SenalTecnica,
    ZONA_CALIENTE,
    ZONA_CORE_FIJO,
    ZONA_DESCUENTO,
    ZONA_EUFORIA,
    ZONA_GANGA,
    ZONA_NEUTRAL,
    analizar_ohlcv_activo,
    calcular_dd_60d,
    calcular_rsi_wilder,
    calcular_smart_dca,
    detectar_divergencia_alcista_rsi,
    evaluar_zona_tilt,
)
from core.subyacentes import descargar_ohlcv_usd, resolver_subyacente_usd
from tests._helpers import build_config, build_holdings


def test_rsi_wilder_casos_borde_y_formula():
    idx = pd.bdate_range("2025-01-01", periods=30)
    sube = pd.Series(np.linspace(100.0, 150.0, 30), index=idx)
    rsi_sube = calcular_rsi_wilder(sube, periodo=14)
    assert np.isnan(rsi_sube.iloc[13])
    assert rsi_sube.iloc[14] == pytest.approx(100.0)
    assert rsi_sube.iloc[-1] == pytest.approx(100.0)

    baja = pd.Series(np.linspace(150.0, 100.0, 30), index=idx)
    rsi_baja = calcular_rsi_wilder(baja, periodo=14)
    assert rsi_baja.iloc[-1] == pytest.approx(0.0)

    # Verificacion paso a paso de la recurrencia RMA sobre una serie mixta
    vals = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08,
            45.89, 46.03, 45.61, 46.28, 46.28, 46.00, 46.03, 46.41]
    s = pd.Series(vals, index=pd.bdate_range("2025-01-01", periods=len(vals)))
    rsi_mix = calcular_rsi_wilder(s, periodo=14)
    # Valor clasico de libro (Wilder / TradingView) para el punto 15 (indice 14): ~70.46
    assert rsi_mix.iloc[14] == pytest.approx(70.464, abs=0.05)


def test_dd_60d_y_min_periods():
    idx = pd.bdate_range("2025-01-01", periods=15)
    high = pd.Series([100.0] * 15, index=idx)
    close = pd.Series([100.0] * 14 + [80.0], index=idx)
    dd = calcular_dd_60d(high, close, ventana=60, min_periods=10)
    assert np.isnan(dd.iloc[8])  # < min_periods=10
    assert dd.iloc[9] == pytest.approx(0.0)
    assert dd.iloc[-1] == pytest.approx(-20.0)

    # Activo recien listado con menos de 10 velas -> todo NaN sin crashear
    corta = pd.Series([100.0, 95.0, 90.0], index=idx[:3])
    dd_corta = calcular_dd_60d(corta, corta, ventana=60, min_periods=10)
    assert dd_corta.isna().all()


def test_divergencia_alcista_zero_lookahead():
    # Construimos una serie con dos minimos marcados:
    # p1 en i=12 (Low=80, RSI bajo), rebote, p2 en i=24 (Low=72 < 80, RSI mas alto que en p1).
    # Confirmacion recien en confirm_idx = 24 + 5 = 29.
    n = 35
    idx = pd.bdate_range("2025-01-01", periods=n)
    close_vals = np.array([
        100, 99, 98, 97, 96, 95, 93, 91, 89, 86, 84, 82, 80, 84, 88, 91, 93, 94, 92, 90,
        87, 84, 81, 77, 75, 79, 83, 86, 88, 90, 91, 92, 93, 94, 95,
    ], dtype=float)
    low_vals = close_vals.copy()
    low_vals[12] = 80.0
    low_vals[24] = 72.0
    rsi_vals = np.array([
        55, 54, 53, 52, 50, 48, 45, 42, 39, 36, 33, 29, 24, 31, 38, 44, 48, 50, 47, 45,
        42, 39, 36, 33, 30, 35, 40, 44, 47, 50, 52, 53, 54, 55, 56,
    ], dtype=float)

    low = pd.Series(low_vals, index=idx)
    close = pd.Series(close_vals, index=idx)
    rsi = pd.Series(rsi_vals, index=idx)

    # Antes de confirm_idx (hasta barra 28 = slice[:29]): NO puede haber divergencia confirmada (zero look-ahead)
    res_antes = detectar_divergencia_alcista_rsi(low.iloc[:29], close.iloc[:29], rsi.iloc[:29], lb_left=5, lb_right=5)
    assert res_antes["activa"] is False

    # En confirm_idx (barra 29 = slice[:30]): se confirma exactamente ahi
    res_confirm = detectar_divergencia_alcista_rsi(low.iloc[:30], close.iloc[:30], rsi.iloc[:30], lb_left=5, lb_right=5)
    assert res_confirm["activa"] is True
    assert res_confirm["dias_desde_confirmacion"] == 0
    assert res_confirm["ultima_fecha"] == idx[29].strftime("%Y-%m-%d")

    # Si el precio rompe fuerte debajo de Low[p2] (72 * 0.97 = 69.84), deja de estar activa
    close_roto = close.copy()
    close_roto.iloc[-1] = 65.0
    res_roto = detectar_divergencia_alcista_rsi(low, close_roto, rsi, lb_left=5, lb_right=5)
    assert res_roto["activa"] is False


def test_evaluar_zona_tilt_prioridad_exacta():
    assert evaluar_zona_tilt(48.0, -20.0, False) == (ZONA_GANGA, 2.0)
    assert evaluar_zona_tilt(32.0, -2.0, False) == (ZONA_GANGA, 2.0)
    assert evaluar_zona_tilt(52.0, -5.0, True, usar_divergencia=True) == (ZONA_GANGA, 2.0)
    assert evaluar_zona_tilt(52.0, -5.0, True, usar_divergencia=False) == (ZONA_NEUTRAL, 1.0)
    assert evaluar_zona_tilt(42.0, -3.0, False) == (ZONA_DESCUENTO, 1.4)
    assert evaluar_zona_tilt(55.0, -12.0, False) == (ZONA_DESCUENTO, 1.4)
    assert evaluar_zona_tilt(75.0, 0.0, False) == (ZONA_EUFORIA, 0.4)
    assert evaluar_zona_tilt(65.0, 0.0, False) == (ZONA_CALIENTE, 0.7)
    assert evaluar_zona_tilt(50.0, -4.0, False) == (ZONA_NEUTRAL, 1.0)
    assert evaluar_zona_tilt(None, None, False) == (ZONA_NEUTRAL, 1.0)


def _senal(ticker: str, modo: str, zona: str, mult: float, rsi=50.0, dd=-5.0, div=False) -> SenalTecnica:
    return SenalTecnica(
        ticker=ticker,
        subyacente=ticker,
        modo_dca=modo,
        precio_usd=100.0,
        fecha_datos="2026-12-01",
        velas=250,
        rsi_14=rsi,
        dd_60d_pct=dd,
        sma_50=100.0,
        dist_sma_50_pct=0.0,
        sma_200=95.0,
        dist_sma_200_pct=5.0,
        div_alcista_activa=div,
        ultima_div_fecha="2026-11-28" if div else None,
        dias_desde_div=1 if div else None,
        zona=zona,
        multiplicador=mult,
    )


def test_smart_dca_core_fijo_ibit_en_core_y_normalizacion_cero_cash_drag():
    # IBIT vive en Core (15% del total) pero con modo_dca="smart_tilt" (acuerdo con usuario).
    config = build_config(
        categorias={"Core": 80.0, "Satelite": 20.0},
        activos={
            "SPY": ("Core", 50.0),    # 40% total
            "QQQ": ("Core", 31.25),   # 25% total
            "IBIT": ("Core", 18.75),  # 15% total -> smart_tilt
            "PLTR": ("Satelite", 50.0),  # 10% total -> smart_tilt
            "TSLA": ("Satelite", 50.0),  # 10% total -> smart_tilt
        },
    )
    config["activos"]["SPY"]["modo_dca"] = "core_fijo"
    config["activos"]["QQQ"]["modo_dca"] = "core_fijo"
    config["activos"]["IBIT"]["modo_dca"] = "smart_tilt"
    config["activos"]["PLTR"]["modo_dca"] = "smart_tilt"
    config["activos"]["TSLA"]["modo_dca"] = "smart_tilt"

    holdings = build_holdings({
        "SPY": ("Core", 100.0, 40_000.0),
        "QQQ": ("Core", 100.0, 25_000.0),
        "IBIT": ("Core", 100.0, 15_000.0),
        "PLTR": ("Satelite", 100.0, 10_000.0),
        "TSLA": ("Satelite", 100.0, 10_000.0),
    })

    senales = {
        "SPY": _senal("SPY", "core_fijo", ZONA_CORE_FIJO, 1.0, rsi=25.0, dd=-25.0),
        "QQQ": _senal("QQQ", "core_fijo", ZONA_CORE_FIJO, 1.0, rsi=78.0, dd=0.0),
        "IBIT": _senal("IBIT", "smart_tilt", ZONA_GANGA, 2.0, rsi=30.0, dd=-20.0),
        "PLTR": _senal("PLTR", "smart_tilt", ZONA_EUFORIA, 0.4, rsi=75.0, dd=0.0),
        "TSLA": _senal("TSLA", "smart_tilt", ZONA_NEUTRAL, 1.0, rsi=50.0, dd=-5.0),
    }

    res = calcular_smart_dca(
        holdings,
        config,
        monto=100_000.0,
        senales=senales,
        dolar_ccl=1000.0,
        modo_unidades="fracciones",
        reasignar_vuelto=False,
    )
    df = res.ordenes.set_index("Ticker")

    # 100% del presupuesto asignado (0% cash drag)
    assert df["Asignacion ARS"].sum() == pytest.approx(100_000.0, abs=0.01)

    # SPY y QQQ reciben su peso exacto sin importar RSI/DD
    assert df.loc["SPY", "Asignacion ARS"] == pytest.approx(40_000.0, abs=0.01)
    assert df.loc["QQQ", "Asignacion ARS"] == pytest.approx(25_000.0, abs=0.01)
    assert df.loc["SPY", "Zona"] == ZONA_CORE_FIJO

    # Bloque Smart Tilt (35.000 ARS): scores = IBIT(0.15*2.0=0.30), PLTR(0.10*0.4=0.04), TSLA(0.10*1.0=0.10) => suma=0.44
    b_sat = 35_000.0
    assert df.loc["IBIT", "Asignacion ARS"] == pytest.approx(b_sat * 0.30 / 0.44, abs=0.1)
    assert df.loc["PLTR", "Asignacion ARS"] == pytest.approx(b_sat * 0.04 / 0.44, abs=0.1)
    assert df.loc["TSLA", "Asignacion ARS"] == pytest.approx(b_sat * 0.10 / 0.44, abs=0.1)


def test_smart_dca_todos_misma_zona_vuelven_a_pesos_base():
    config = build_config(
        categorias={"Core": 60.0, "Satelite": 40.0},
        activos={
            "SPY": ("Core", 100.0),
            "PLTR": ("Satelite", 50.0),
            "TSLA": ("Satelite", 50.0),
        },
    )
    holdings = build_holdings({
        "SPY": ("Core", 100.0, 60_000.0),
        "PLTR": ("Satelite", 100.0, 20_000.0),
        "TSLA": ("Satelite", 100.0, 20_000.0),
    })
    senales = {
        "SPY": _senal("SPY", "core_fijo", ZONA_CORE_FIJO, 1.0),
        "PLTR": _senal("PLTR", "smart_tilt", ZONA_GANGA, 2.0, rsi=28.0, dd=-22.0),
        "TSLA": _senal("TSLA", "smart_tilt", ZONA_GANGA, 2.0, rsi=30.0, dd=-19.0),
    }
    res = calcular_smart_dca(holdings, config, monto=10_000.0, senales=senales, modo_unidades="fracciones")
    df = res.ordenes.set_index("Ticker")
    assert df.loc["SPY", "Asignacion ARS"] == pytest.approx(6_000.0, abs=0.01)
    assert df.loc["PLTR", "Asignacion ARS"] == pytest.approx(2_000.0, abs=0.01)
    assert df.loc["TSLA", "Asignacion ARS"] == pytest.approx(2_000.0, abs=0.01)
    assert df.loc["PLTR", "Diferencia ARS"] == pytest.approx(0.0, abs=0.01)


def test_smart_dca_antidrift_reasignar_vuelto_y_entrada_usd():
    config = build_config(
        categorias={"Core": 50.0, "Satelite": 50.0},
        activos={
            "SPY": ("Core", 100.0),
            "PLTR": ("Satelite", 50.0),
            "TSLA": ("Satelite", 50.0),
        },
    )
    # PLTR pesa 50% vs 25% objetivo (+25 pp > +5 pp): Anti-Drift debe toparlo a 1.0x aunque este en Ganga
    holdings = build_holdings({
        "SPY": ("Core", 1_000.0, 40_000.0),
        "PLTR": ("Satelite", 1_000.0, 50_000.0),
        "TSLA": ("Satelite", 1_000.0, 10_000.0),
    })
    senales = {
        "SPY": _senal("SPY", "core_fijo", ZONA_CORE_FIJO, 1.0),
        "PLTR": _senal("PLTR", "smart_tilt", ZONA_GANGA, 2.0, rsi=25.0, dd=-25.0),
        "TSLA": _senal("TSLA", "smart_tilt", ZONA_NEUTRAL, 1.0, rsi=50.0, dd=-5.0),
    }

    res = calcular_smart_dca(
        holdings,
        config,
        monto=50.0,  # 50 USD * 1000 = 50.000 ARS
        moneda_entrada="USD",
        dolar_ccl=1000.0,
        senales=senales,
        anti_drift=True,
        anti_drift_pp=5.0,
        modo_unidades="enteras",
        reasignar_vuelto=True,
    )
    df = res.ordenes.set_index("Ticker")
    assert res.monto_ars == pytest.approx(50_000.0, abs=0.01)
    assert bool(df.loc["PLTR", "Anti-Drift"]) is True
    assert df.loc["PLTR", "Multiplicador"] == pytest.approx(1.0)
    assert res.costo_total_estimado <= res.monto_ars + 0.01
    # Con reasignar_vuelto=True y precio 1000 ARS + 0.6% comision, practicamente no debe quedar vuelto (> 1006 ARS)
    assert res.vuelto_total < 1_006.0


def test_analizar_ohlcv_pocas_velas_no_crashea():
    idx = pd.bdate_range("2026-11-20", periods=5)
    df = pd.DataFrame(
        {"Open": [10.0] * 5, "High": [11.0] * 5, "Low": [9.5] * 5, "Close": [10.0] * 5, "Volume": [100] * 5},
        index=idx,
    )
    s = analizar_ohlcv_activo("SPCX", "SPCX", "smart_tilt", df, get_smart_dca_params({}))
    assert s.zona == ZONA_NEUTRAL
    assert s.multiplicador == 1.0
    assert s.rsi_14 is None
    assert s.dd_60d_pct is None
    assert s.advertencia is not None


def test_subyacentes_resolucion_y_cache_en_disco(tmp_path, monkeypatch):
    cfg = {
        "activos": {
            "SPY": {"ticker_yfinance": "SPY.BA"},
            "IBIT": {"ticker_yfinance": "IBIT.BA"},
            "SPCX": {"ticker_yfinance": "SPCX.BA"},
            "BRKB": {"ticker_yfinance": "BRKB.BA"},
            "CUSTOM": {"ticker_yfinance": "XYZ.BA", "ticker_subyacente": "ABC"},
            "DESACT": {"ticker_yfinance": "ZZZ.BA", "ticker_subyacente": "NONE"},
        }
    }
    assert resolver_subyacente_usd("SPY", cfg) == "SPY"
    assert resolver_subyacente_usd("IBIT", cfg) == "IBIT"
    assert resolver_subyacente_usd("SPCX", cfg) == "SPCX"
    assert resolver_subyacente_usd("BRKB", cfg) == "BRK-B"
    assert resolver_subyacente_usd("CUSTOM", cfg) == "ABC"
    assert resolver_subyacente_usd("DESACT", cfg) is None
    assert resolver_subyacente_usd("CASH", cfg) is None

    idx = pd.bdate_range("2026-01-01", periods=15)
    cols = pd.MultiIndex.from_product([["SPY"], ["Open", "High", "Low", "Close", "Volume"]])
    falso = pd.DataFrame(np.ones((15, 5)) * 500.0, index=idx, columns=cols)

    llamadas = {"n": 0}

    def fake_download(*args, **kwargs):
        llamadas["n"] += 1
        return falso

    import core.subyacentes as sub_mod

    monkeypatch.setattr(sub_mod.yf, "download", fake_download)
    monkeypatch.setattr(sub_mod, "en_cooldown_rate_limit", lambda: False)

    out1, adv1 = descargar_ohlcv_usd(["SPY"], cache_dir=tmp_path, ttl_seg=3600)
    assert "SPY" in out1 and len(out1["SPY"]) == 15 and not adv1
    assert llamadas["n"] == 1
    assert (tmp_path / "SPY.csv").exists()

    # Segunda llamada dentro del TTL: debe leer de disco sin llamar a yf.download
    out2, adv2 = descargar_ohlcv_usd(["SPY"], cache_dir=tmp_path, ttl_seg=3600)
    assert "SPY" in out2 and len(out2["SPY"]) == 15 and not adv2
    assert llamadas["n"] == 1
