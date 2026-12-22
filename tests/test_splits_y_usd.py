"""
tests/test_splits_y_usd.py

Rentabilidad real: ajuste por splits, ganancia en dolares y pendientes del DCA.
"""

import pandas as pd
import pytest

import core.dca_pendientes as pend
from core.holdings import agregar_pnl_usd, calcular_costos_fifo_byma, calcular_costos_fifo_usd
from core.smart_dca import calcular_smart_dca
from core.splits import ajustar_por_splits, descontar_manuales_de_split
from tests._helpers import build_config, build_holdings
from tests.test_smart_dca import _senal

SPLIT = {"YPFD": {"splits": [["2026-08-03", 10.0]], "cierres": {"2026-05-20": 7000.0, "2026-10-26": 8000.0}}}


def _movs(filas):
    cols = ["fechaEjecucion", "nroTicket", "tipo_operacion_norm", "ticker", "cantidad", "precio", "total"]
    df = pd.DataFrame(filas, columns=cols)
    df["fechaEjecucion"] = pd.to_datetime(df["fechaEjecucion"])
    return df


def test_split_ajusta_solo_operaciones_anteriores_y_no_cambia_la_plata():
    m = _movs([
        ("2026-05-20", 1, "COMPRA", "YPFD", 3, 70000.0, -210000.0),
        ("2026-10-26", 2, "COMPRA", "YPFD", 5, 8000.0, -40000.0),
        ("2026-05-20", 3, "COMPRA", "SPY", 5, 100.0, -500.0),
    ])
    out, agregados, avisos = ajustar_por_splits(m, SPLIT)
    assert out["cantidad"].tolist() == [30.0, 5.0, 5.0]
    assert out["precio"].tolist() == [7000.0, 8000.0, 100.0]
    assert out["total"].tolist() == m["total"].tolist()
    assert agregados == {"YPFD": 27.0} and len(avisos) == 1
    assert m["cantidad"].tolist() == [3, 5, 5]  # el original no se toca
    r = calcular_costos_fifo_byma(out)["YPFD"]
    assert r.cantidad_abierta == 35 and r.costo_base_ars == pytest.approx(250000.0)


def test_split_no_se_aplica_dos_veces_si_el_csv_ya_estaba_ajustado():
    m = _movs([("2026-05-20", 1, "COMPRA", "YPFD", 20, 7000.0, -140000.0)])
    out, agregados, avisos = ajustar_por_splits(m, SPLIT)
    assert out["cantidad"].tolist() == [20] and not agregados and not avisos


def test_carga_manual_igual_al_split_no_se_cuenta_doble():
    manuales = [{"ticker": "YPFD", "cantidad": 27}, {"ticker": "BTC", "cantidad": 1}]
    quedan, avisos = descontar_manuales_de_split(manuales, {"YPFD": 27.0})
    assert [x["ticker"] for x in quedan] == ["BTC"] and len(avisos) == 1
    # Otra cantidad: es una tenencia de verdad, se respeta.
    assert descontar_manuales_de_split([{"ticker": "YPFD", "cantidad": 5}], {"YPFD": 27.0}) == ([{"ticker": "YPFD", "cantidad": 5}], [])


def test_ganancia_en_dolares_usa_el_ccl_de_cada_dia():
    ccl = pd.Series([1000.0, 2000.0], index=pd.to_datetime(["2026-01-05", "2026-06-05"]))
    m = _movs([
        ("2026-01-05", 1, "COMPRA", "SPY", 10, 1000.0, -10000.0),  # US$ 10
        ("2026-06-05", 2, "VENTA", "SPY", -5, 1600.0, 8000.0),  # US$ 4 por algo que costo US$ 5
    ])
    r = calcular_costos_fifo_usd(m, ccl)["SPY"]
    assert r.costo_base_ars == pytest.approx(5.0) and r.pnl_realizado_ars == pytest.approx(-1.0)
    t = pd.DataFrame([{"Ticker": "SPY", "Precio ARS": 1600.0, "P&L ARS": 3000.0}])
    fila = agregar_pnl_usd(t, m, ccl, 2000.0).iloc[0]
    # En pesos gana 60%; en dolares pierde 20%.
    assert fila["P&L USD"] == pytest.approx(-1.0) and fila["P&L % USD"] == pytest.approx(-20.0)


def _smart(pendientes=None, monto=100000.0):
    cfg = build_config({"Core": 100.0}, {"SPY": ("Core", 80.0), "PLTR": ("Core", 20.0)})
    cfg["activos"]["SPY"]["modo_dca"] = "core_fijo"
    cfg["activos"]["PLTR"]["modo_dca"] = "smart_tilt"
    h = build_holdings({"SPY": ("Core", 5000.0, 0.0), "PLTR": ("Core", 60000.0, 0.0)})
    s = {"SPY": _senal("SPY", "core_fijo", "Core fijo", 1.0), "PLTR": _senal("PLTR", "smart_tilt", "Neutral", 1.0)}
    return calcular_smart_dca(h, cfg, monto, s, 1000.0, modo_unidades="enteras", pendientes_usd=pendientes).ordenes.set_index("Ticker")


def test_pendientes_terminan_comprando_el_activo_caro():
    saldos, comprados = {}, []
    for _ in range(12):
        o = _smart(saldos)
        assert o["Costo Total Estimado ARS"].sum() <= 100000.05
        assert o.loc["PLTR", "Asignacion ARS"] == pytest.approx(20000.0)  # la estrategia no cambia
        saldos = o["Pendiente Nuevo USD"].to_dict()
        assert sum(saldos.values()) == pytest.approx(0.0, abs=0.05)
        comprados.append(int(o.loc["PLTR", "Nominales a Comprar"]))
    # US$ 20 por mes y un CEDEAR de US$ 60: sin arrastre serian 0; con arrastre, 1 cada 3 meses.
    assert int(_smart().loc["PLTR", "Nominales a Comprar"]) == 0
    assert sum(comprados) in (3, 4)


def test_registro_de_pendientes_se_puede_deshacer(tmp_path, monkeypatch):
    monkeypatch.setattr(pend, "PENDIENTES_PATH", tmp_path / "p.json")
    assert pend.saldos_vigentes() == {}
    pend.registrar_compra(1000, {"PLTR": 20.0})
    pend.registrar_compra(1000, {"PLTR": 40.0})
    assert pend.saldos_vigentes() == {"PLTR": 40.0}
    pend.deshacer_ultima()
    assert pend.saldos_vigentes() == {"PLTR": 20.0}
