"""
tests/test_backtest_dca.py

Tests unitarios offline para core/backtest_dca.py:
  - Causalidad estricta (zero look-ahead) en senales y divergencias
  - Comparacion DCA Fijo vs. Smart Tilt sobre caida y recuperacion de satelite
  - Tope Anti-Drift y renormalizacion ante activo listado a mitad de historia
"""

import numpy as np
import pandas as pd
import pytest

from core.backtest_dca import (
    _estado_causal_en_fecha,
    _precomputar_senales_causales,
    simular_backtest_smart_dca,
)
from core.config_manager import get_smart_dca_params
from tests._helpers import build_config


def _ohlcv_desde_close(idx: pd.DatetimeIndex, close_vals: np.ndarray, low_vals: np.ndarray = None, high_vals: np.ndarray = None) -> pd.DataFrame:
    c = np.asarray(close_vals, dtype=float)
    lo = c.copy() if low_vals is None else np.asarray(low_vals, dtype=float)
    hi = c.copy() if high_vals is None else np.asarray(high_vals, dtype=float)
    return pd.DataFrame({"Open": c, "High": hi, "Low": lo, "Close": c, "Volume": 1000.0}, index=idx)


def test_backtest_zero_lookahead_en_divergencia():
    idx = pd.bdate_range("2025-01-01", periods=35)
    close_vals = np.array([
        100, 99, 98, 97, 96, 95, 93, 91, 89, 86, 84, 82, 80, 84, 88, 91, 93, 94, 92, 90,
        87, 84, 81, 77, 75, 79, 83, 86, 88, 90, 91, 92, 93, 94, 95,
    ], dtype=float)
    low_vals = close_vals.copy()
    low_vals[12] = 80.0
    low_vals[24] = 72.0

    # Usamos un RSI sintetico inyectando precios? Mejor verificamos con la serie real del precomp:
    df = _ohlcv_desde_close(idx, close_vals, low_vals=low_vals)
    params = get_smart_dca_params({})
    pre = _precomputar_senales_causales(df, params)
    # Forzamos divergencia confirmada exactamente en pos=29 (no antes)
    pre["divergencias"] = [(29, 72.0)]

    st_antes = _estado_causal_en_fecha(pre, idx[28])
    assert st_antes["div_activa"] is False

    st_exacto = _estado_causal_en_fecha(pre, idx[29])
    assert st_exacto["div_activa"] is True

    st_despues = _estado_causal_en_fecha(pre, idx[34])
    assert st_despues["div_activa"] is True


def test_backtest_caida_y_recuperacion_mejora_costo_y_valor_final():
    # 120 dias habiles: SPY estable en 100; TSLA cae fuerte a 60 (DD -40%, Ganga 2.0x)
    # en los aportes del medio y luego recupera a 120; PLTR se mantiene caro en 100->120.
    idx = pd.bdate_range("2025-01-02", periods=120)
    spy_c = np.linspace(100.0, 110.0, 120)
    pltr_c = np.linspace(100.0, 130.0, 120)  # tendencia alcista constante (RSI alto)
    tsla_c = np.concatenate([
        np.full(30, 100.0),
        np.linspace(100.0, 60.0, 30),   # cae -40% hacia dia 60
        np.linspace(60.0, 120.0, 60),   # recupera fuerte hacia el final
    ])

    ohlcv = {
        "SPY": _ohlcv_desde_close(idx, spy_c),
        "PLTR": _ohlcv_desde_close(idx, pltr_c),
        "TSLA": _ohlcv_desde_close(idx, tsla_c),
    }

    config = build_config(
        categorias={"Core": 50.0, "Satelite": 50.0},
        activos={
            "SPY": ("Core", 100.0),
            "PLTR": ("Satelite", 50.0),
            "TSLA": ("Satelite", 50.0),
        },
    )
    config["activos"]["SPY"]["modo_dca"] = "core_fijo"
    config["activos"]["PLTR"]["modo_dca"] = "smart_tilt"
    config["activos"]["TSLA"]["modo_dca"] = "smart_tilt"

    # Aportes mensuales en pesos con CCL constante = 1000
    fechas_aporte = [idx[35], idx[55], idx[75], idx[95]]
    movimientos = pd.DataFrame([
        {"fechaEjecucion": f, "tipo_operacion_norm": "COMPRA", "ticker": "SPY", "cantidad": 1.0, "precio": 100_000.0, "total": -1_000_000.0}
        for f in fechas_aporte
    ])
    ccl = pd.Series(1000.0, index=idx)

    res = simular_backtest_smart_dca(
        movimientos=movimientos,
        config=config,
        ccl_hist=ccl,
        ohlcv_por_simbolo=ohlcv,
        anti_drift=False,
    )

    assert res.fijo.capital_aportado_usd == pytest.approx(4000.0)
    assert res.smart.capital_aportado_usd == pytest.approx(4000.0)

    por_t = {r["ticker"]: r for r in res.por_activo}
    # SPY es Core fijo: exactamente mismo aporte
    assert por_t["SPY"]["aportado_smart_usd"] == pytest.approx(por_t["SPY"]["aportado_fijo_usd"], abs=0.01)
    # TSLA en Ganga recibio mas plata y bajo su precio promedio vs DCA fijo
    assert por_t["TSLA"]["veces_ganga"] >= 1
    assert por_t["TSLA"]["aportado_smart_usd"] > por_t["TSLA"]["aportado_fijo_usd"]
    assert por_t["TSLA"]["mejora_costo_pct"] < 0
    assert res.ventaja_usd > 0


def test_backtest_antidrift_y_activo_listado_tarde():
    idx = pd.bdate_range("2025-01-02", periods=90)
    spy_c = np.linspace(100.0, 105.0, 90)
    tsla_c = np.concatenate([np.full(30, 100.0), np.linspace(100.0, 70.0, 30), np.full(30, 70.0)])
    # NUEVO recien empieza en el dia 50
    nuevo_idx = idx[50:]
    nuevo_c = np.linspace(50.0, 55.0, len(nuevo_idx))

    ohlcv = {
        "SPY": _ohlcv_desde_close(idx, spy_c),
        "TSLA": _ohlcv_desde_close(idx, tsla_c),
        "NUEVO": _ohlcv_desde_close(nuevo_idx, nuevo_c),
    }

    config = build_config(
        categorias={"Core": 50.0, "Satelite": 50.0},
        activos={
            "SPY": ("Core", 100.0),
            "TSLA": ("Satelite", 50.0),
            "NUEVO": ("Satelite", 50.0),
        },
    )
    config["activos"]["SPY"]["modo_dca"] = "core_fijo"
    config["activos"]["TSLA"]["modo_dca"] = "smart_tilt"
    config["activos"]["NUEVO"]["modo_dca"] = "smart_tilt"

    movimientos = pd.DataFrame([
        {"fechaEjecucion": idx[20], "tipo_operacion_norm": "COMPRA", "ticker": "SPY", "cantidad": 1.0, "precio": 100.0, "total": -1_000_000.0},
        {"fechaEjecucion": idx[55], "tipo_operacion_norm": "COMPRA", "ticker": "SPY", "cantidad": 1.0, "precio": 100.0, "total": -1_000_000.0},
    ])
    ccl = pd.Series(1000.0, index=idx)

    res = simular_backtest_smart_dca(
        movimientos=movimientos,
        config=config,
        ccl_hist=ccl,
        ohlcv_por_simbolo=ohlcv,
        anti_drift=True,
        anti_drift_pp=1.0,
    )
    assert any("no cotizaban" in a for a in res.advertencias)
    assert res.smart.capital_aportado_usd == pytest.approx(2000.0)
    # Con Anti-Drift activo en +1pp, como TSLA ya pesaba 50% en el primer aporte (vs 25% objetivo),
    # en el segundo aporte no debe recibir boost (>1x) sobre su proporcion base
    por_t = {r["ticker"]: r for r in res.por_activo}
    assert por_t["NUEVO"]["aportado_smart_usd"] >= 249.0


def test_max_drawdown_del_backtest_es_un_porcentaje_posible():
    idx = pd.bdate_range("2025-01-02", periods=120)
    c = np.concatenate([np.full(40, 100.0), np.linspace(100, 60, 40), np.full(40, 60.0)])
    cfg = build_config({"Core": 100.0}, {"SPY": ("Core", 100.0)})
    cfg["activos"]["SPY"]["modo_dca"] = "core_fijo"
    movimientos = pd.DataFrame(
        [{"fechaEjecucion": idx[10], "tipo_operacion_norm": "COMPRA", "ticker": "SPY", "cantidad": 10.0, "precio": 10000.0, "total": -100000.0, "moneda": "ARS"}]
    )
    r = simular_backtest_smart_dca(
        movimientos=movimientos, config=cfg, ccl_hist=pd.Series(1000.0, index=idx), ohlcv_por_simbolo={"SPY": _ohlcv_desde_close(idx, c)}
    )
    assert r.fijo.max_drawdown == pytest.approx(-40.0, abs=0.5)
