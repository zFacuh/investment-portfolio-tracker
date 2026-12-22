"""
core/subyacentes.py

Resolucion unificada de simbolos subyacentes en USD (EE.UU./mercado de origen)
y descarga cacheada en disco de velas diarias OHLCV (auto_adjust=True) via
yfinance.

Reutiliza la sesion curl_cffi, timeouts y el circuit breaker global de
core/market_data.py.
"""

from __future__ import annotations

import contextlib
import io
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import pandas as pd
import yfinance as yf
from yfinance.exceptions import YFRateLimitError

from core.market_data import (
    HTTP_TIMEOUT,
    RATE_LIMIT_COOLDOWN_SEG,
    activar_cooldown_rate_limit,
    con_reintento_rate_limit,
    en_cooldown_rate_limit,
    get_yf_session,
)
from core.rutas import CACHE_DIR

# Mapeo compartido CEDEAR / ticker local -> simbolo en mercado de origen (EE.UU.)
# cuando difiere de quitar simplemente el sufijo ".BA".
SUBYACENTE_ESPECIAL: Dict[str, str] = {
    "BRKB": "BRK-B",
    "BRKA": "BRK-A",
    "YPFD": "YPF",
    "PAMP": "PAM",
}

CACHE_OHLCV_DIR = CACHE_DIR / "ohlcv_usd"
OHLCV_TTL_SEG = 1800  # 30 minutos
OHLCV_COLUMNAS = ["Open", "High", "Low", "Close", "Volume"]


def resolver_subyacente_usd(
    ticker: str,
    config: Optional[dict] = None,
    overrides: Optional[Dict[str, Optional[str]]] = None,
) -> Optional[str]:
    """
    Resuelve el simbolo de yfinance en USD para un ticker interno del portfolio.

    Prioridad:
      1. `CASH` o vacio -> None.
      2. `overrides[t]` si esta presente (permite reglas especificas, ej. stress test).
      3. `config["activos"][t]["ticker_subyacente"]` si fue configurado explicitamente
         ("NONE" o "-" desactiva el subyacente y devuelve None).
      4. `SUBYACENTE_ESPECIAL` (ej. BRKB -> BRK-B).
      5. Quitar ".BA" de `ticker_yfinance` en `config`.
      6. Fallback: el mismo ticker normalizado.
    """
    t = str(ticker or "").strip().upper()
    if not t or t == "CASH":
        return None

    if overrides and t in overrides:
        return overrides[t]

    datos = (config or {}).get("activos", {}).get(t, {}) or {}
    sub_cfg = datos.get("ticker_subyacente")
    if sub_cfg is not None:
        s = str(sub_cfg).strip().upper()
        if s in ("NONE", "-"):
            return None
        if s:
            return s

    if t in SUBYACENTE_ESPECIAL:
        return SUBYACENTE_ESPECIAL[t]

    tyf = str(datos.get("ticker_yfinance") or "").strip().upper()
    if tyf.endswith(".BA"):
        return tyf[:-3]

    return t


def _ruta_cache_ohlcv(simbolo: str, cache_dir: Path, periodo: str = "18mo") -> Path:
    seguro = simbolo.replace("/", "_").replace(":", "_")
    if periodo == "18mo":
        return cache_dir / f"{seguro}.csv"
    per = str(periodo).strip().lower().replace("/", "_")
    return cache_dir / f"{seguro}_{per}.csv"


def _normalizar_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """Normaliza OHLCV a indice DatetimeIndex naive ordenado y columnas limpias."""
    if df is None or df.empty:
        return pd.DataFrame(columns=OHLCV_COLUMNAS)

    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):
        out.columns = out.columns.get_level_values(0)

    faltan = [c for c in ("High", "Low", "Close") if c not in out.columns]
    if faltan:
        return pd.DataFrame(columns=OHLCV_COLUMNAS)

    for col in OHLCV_COLUMNAS:
        if col not in out.columns:
            out[col] = 0.0 if col == "Volume" else out["Close"]

    out = out[OHLCV_COLUMNAS].copy()
    for col in OHLCV_COLUMNAS:
        out[col] = pd.to_numeric(out[col], errors="coerce")

    idx = pd.to_datetime(out.index, errors="coerce")
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    out.index = idx
    out = out[out.index.notna()]
    out = out.dropna(subset=["High", "Low", "Close"])
    out = out[(out["Close"] > 0) & (out["High"] > 0) & (out["Low"] > 0)]
    out = out[~out.index.duplicated(keep="last")].sort_index()
    return out


def _leer_cache_csv(ruta: Path) -> Optional[pd.DataFrame]:
    try:
        df = pd.read_csv(ruta, index_col=0, parse_dates=True)
        norm = _normalizar_ohlcv(df)
        return norm if not norm.empty else None
    except Exception:
        return None


def _guardar_cache_csv(ruta: Path, df: pd.DataFrame) -> None:
    try:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        tmp = ruta.with_suffix(".tmp")
        df.to_csv(tmp)
        tmp.replace(ruta)
    except OSError:
        pass


def _descargar_ohlcv_uno(simbolo: str, periodo: str) -> Optional[pd.DataFrame]:
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            hist = con_reintento_rate_limit(
                yf.Ticker(simbolo, session=get_yf_session()).history,
                period=periodo,
                interval="1d",
                auto_adjust=True,
                timeout=HTTP_TIMEOUT,
            )
        norm = _normalizar_ohlcv(hist)
        return norm if not norm.empty else None
    except YFRateLimitError:
        return None
    except Exception as e:
        print(f"[subyacentes] Error descargando OHLCV de {simbolo}: {e}")
        return None


def descargar_ohlcv_usd(
    simbolos: Iterable[str],
    periodo: str = "18mo",
    cache_dir: Optional[Path] = None,
    ttl_seg: int = OHLCV_TTL_SEG,
    forzar_refresh: bool = False,
) -> Tuple[Dict[str, pd.DataFrame], List[str]]:
    """
    Obtiene velas diarias ajustadas (`Open`, `High`, `Low`, `Close`, `Volume`)
    para los simbolos dados, usando cache en disco en `cache_dir` (por defecto
    `data/cache/ohlcv_usd/`).

    Si la red o Yahoo Finance fallan y hay una copia vencida en disco, la usa
    con una advertencia explicita en la lista devuelta.
    """
    cache_dir = cache_dir or CACHE_OHLCV_DIR
    lista = sorted({str(s).strip().upper() for s in simbolos if s and str(s).strip()})
    if not lista:
        return {}, []

    ahora = time.time()
    resultado: Dict[str, pd.DataFrame] = {}
    copias_vencidas: Dict[str, pd.DataFrame] = {}
    faltantes: List[str] = []
    advertencias: List[str] = []

    for s in lista:
        ruta = _ruta_cache_ohlcv(s, cache_dir, periodo)
        if ruta.exists():
            df_disk = _leer_cache_csv(ruta)
            if df_disk is not None:
                edad = ahora - ruta.stat().st_mtime
                if not forzar_refresh and edad < ttl_seg:
                    resultado[s] = df_disk
                    continue
                copias_vencidas[s] = df_disk
        faltantes.append(s)

    if not faltantes:
        return resultado, advertencias

    data_batch = None
    if not en_cooldown_rate_limit():
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                data_batch = yf.download(
                    faltantes,
                    period=periodo,
                    interval="1d",
                    auto_adjust=True,
                    progress=False,
                    group_by="ticker",
                    threads=True,
                    timeout=HTTP_TIMEOUT,
                    session=get_yf_session(),
                )
        except Exception as e:
            print(f"[subyacentes] Error descargando OHLCV en batch ({e}); reintento ticker por ticker.")
            data_batch = None

        if len(faltantes) >= 2 and data_batch is not None and data_batch.empty:
            ya_estaba = en_cooldown_rate_limit()
            activar_cooldown_rate_limit()
            if not ya_estaba:
                print(
                    f"[subyacentes] Los {len(faltantes)} simbolos volvieron vacios del batch "
                    f"(probable rate limit) -- pausa de {RATE_LIMIT_COOLDOWN_SEG}s."
                )

    usando_cache_vencido: List[str] = []
    for s in faltantes:
        df_sym = None
        if data_batch is not None and not data_batch.empty:
            try:
                sub = data_batch[s] if isinstance(data_batch.columns, pd.MultiIndex) else data_batch
                norm = _normalizar_ohlcv(sub)
                if not norm.empty:
                    df_sym = norm
            except Exception:
                df_sym = None

        if df_sym is None:
            df_sym = _descargar_ohlcv_uno(s, periodo)

        if df_sym is not None and not df_sym.empty:
            _guardar_cache_csv(_ruta_cache_ohlcv(s, cache_dir, periodo), df_sym)
            resultado[s] = df_sym
        elif s in copias_vencidas:
            resultado[s] = copias_vencidas[s]
            usando_cache_vencido.append(s)

    if usando_cache_vencido:
        advertencias.append(
            f"No se pudo actualizar OHLCV desde Yahoo Finance para {', '.join(usando_cache_vencido)}; "
            "se usa la ultima copia guardada en disco."
        )

    return resultado, advertencias
