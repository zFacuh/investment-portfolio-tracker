"""
tests/test_holdings_fifo.py

Fija el comportamiento del motor de lotes FIFO en core/holdings.py:
  - Compras simples -> costo promedio ponderado exacto
  - Venta parcial -> consume primero el lote mas antiguo, conserva el costo
    del lote nuevo y calcula P&L Realizado ARS exacto
  - Venta total y recompra -> no arrastra costo viejo
  - Dividendo en especie -> lote a costo $0
  - Tenencia manual mezclada -> no distorsiona Precio Promedio ni P&L BYMA
"""

import pandas as pd
import pytest

from core.holdings import calcular_costos_fifo_byma, calcular_tenencia_actual
from core.market_data import Cotizacion


def _movs(filas):
    cols = ["fechaEjecucion", "nroTicket", "tipo_operacion_norm", "ticker", "cantidad", "precio", "total"]
    return pd.DataFrame(filas, columns=cols)


def test_fifo_venta_parcial_consume_lote_viejo_y_calcula_realizado():
    movimientos = _movs([
        (pd.Timestamp("2025-01-10"), 1, "COMPRA", "SPY", 10.0, 100.0, -1000.0),
        (pd.Timestamp("2025-02-10"), 2, "COMPRA", "SPY", 10.0, 200.0, -2000.0),
        # Vende 12 a $250 = +3000 neto: consume 10 del lote 1 ($1000) + 2 del lote 2 ($400) = $1400 costo
        (pd.Timestamp("2025-03-10"), 3, "VENTA", "SPY", -12.0, 250.0, 3000.0),
    ])
    fifo = calcular_costos_fifo_byma(movimientos)
    r = fifo["SPY"]
    assert r.cantidad_abierta == pytest.approx(8.0)
    assert r.costo_base_ars == pytest.approx(1600.0)
    assert r.precio_promedio_ars == pytest.approx(200.0)
    assert r.pnl_realizado_ars == pytest.approx(1600.0)


def test_fifo_venta_total_y_recompra_no_arrastra_costo_viejo():
    movimientos = _movs([
        (pd.Timestamp("2025-01-01"), 1, "COMPRA", "QQQ", 5.0, 100.0, -500.0),
        (pd.Timestamp("2025-02-01"), 2, "VENTA", "QQQ", -5.0, 150.0, 750.0),
        (pd.Timestamp("2025-03-01"), 3, "COMPRA", "QQQ", 4.0, 220.0, -880.0),
    ])
    r = calcular_costos_fifo_byma(movimientos)["QQQ"]
    assert r.cantidad_abierta == pytest.approx(4.0)
    assert r.costo_base_ars == pytest.approx(880.0)
    assert r.precio_promedio_ars == pytest.approx(220.0)
    assert r.pnl_realizado_ars == pytest.approx(250.0)


def test_fifo_dividendo_especie_entra_a_costo_cero():
    movimientos = _movs([
        (pd.Timestamp("2025-01-01"), 1, "COMPRA", "AAA", 10.0, 100.0, -1000.0),
        (pd.Timestamp("2025-02-01"), 2, "DIVIDENDO_ESPECIE", "AAA", 10.0, 0.0, -5.0),
    ])
    r = calcular_costos_fifo_byma(movimientos)["AAA"]
    assert r.cantidad_abierta == pytest.approx(20.0)
    assert r.costo_base_ars == pytest.approx(1000.0)
    assert r.precio_promedio_ars == pytest.approx(50.0)


def test_tenencia_actual_con_manual_y_fifo_no_distorsiona_promedio():
    config = {
        "categorias": {"Core": {"objetivo_pct": 100.0}},
        "activos": {
            "SPY": {
                "nombre": "SPY",
                "categoria": "Core",
                "tipo": "CEDEAR",
                "objetivo_pct_categoria": 100.0,
                "fuente_datos": "yfinance",
                "ticker_yfinance": "SPY.BA",
            }
        },
    }
    movimientos = _movs([
        (pd.Timestamp("2025-01-01"), 1, "COMPRA", "SPY", 10.0, 100.0, -1000.0),
        (pd.Timestamp("2025-02-01"), 2, "COMPRA", "SPY", 10.0, 200.0, -2000.0),
        (pd.Timestamp("2025-03-01"), 3, "VENTA", "SPY", -10.0, 150.0, 1500.0),
    ])
    cotizaciones = {
        "SPY": Cotizacion(ticker="SPY.BA", precio=250.0, moneda="ARS", precio_ars=250.0, fuente="yfinance", timestamp=0.0)
    }
    # 10 nominales BYMA (lote 2 @ 200) + 10 nominales manuales sin costo = 20 totales
    tenencia = calcular_tenencia_actual(
        config=config,
        movimientos=movimientos,
        cotizaciones=cotizaciones,
        tenencias_manuales=[{"ticker": "SPY", "cantidad": 10.0, "categoria": "Core"}],
    ).set_index("Ticker")

    fila = tenencia.loc["SPY"]
    assert fila["Cantidad"] == pytest.approx(20.0)
    assert fila["Valor ARS"] == pytest.approx(5000.0)
    assert fila["Costo Neto ARS"] == pytest.approx(2000.0)
    # Promedio y P&L siguen midiendo los 10 nominales BYMA (no dividen por 20)
    assert fila["Precio Promedio Compra ARS"] == pytest.approx(200.0)
    assert fila["P&L ARS"] == pytest.approx(500.0)
    assert fila["P&L %"] == pytest.approx(25.0)
    assert fila["P&L Realizado ARS"] == pytest.approx(500.0)
