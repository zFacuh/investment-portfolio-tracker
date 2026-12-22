import { useState } from "react";
import type { Fila, Panel, SenalTecnica, Senales } from "../../api";
import { claseZona } from "../../components/Orden";
import { Card, Categoria, Segmento, Signo, Tabla, Ticker, type Columna } from "../../components/ui";
import { ars, cantidad, fecha, num, pct, usd } from "../../format";
import { t } from "../../i18n";
import { useColoresTicker } from "../../theme/tema";

export function Tenencia({ p, senales }: { p: Panel; senales: Senales | null }) {
  const colores = useColoresTicker(p.orden_tickers);
  const [vista, setVista] = useState<"valuacion" | "semaforo">("valuacion");
  const obj = new Map(p.objetivo.map((o) => [o.ticker, o.pct]));
  const senalPorTicker = senales?.por_ticker ?? {};
  const n = (f: Fila, k: string) => f[k] as number | null;

  const columnasValuacion: Columna<Fila>[] = [
    { id: "t", nombre: "Activo", render: (f) => <Ticker t={f.Ticker as string} color={colores[f.Ticker as string]} />, orden: (f) => f.Ticker as string },
    { id: "cat", nombre: "Categoría", render: (f) => <Categoria c={f.Categoria as string} />, orden: (f) => f.Categoria as string },
    { id: "cant", nombre: "Cantidad", render: (f) => cantidad(n(f, "Cantidad")), orden: (f) => n(f, "Cantidad"), der: true },
    { id: "prom", nombre: "Precio prom.", render: (f) => (n(f, "Precio Promedio Compra ARS") != null ? ars(n(f, "Precio Promedio Compra ARS")) : "—"), orden: (f) => n(f, "Precio Promedio Compra ARS"), der: true },
    { id: "precio", nombre: "Precio ARS", render: (f) => ars(n(f, "Precio ARS")), orden: (f) => n(f, "Precio ARS"), der: true },
    { id: "valor", nombre: "Valor ARS", render: (f) => ars(n(f, "Valor ARS")), orden: (f) => n(f, "Valor ARS"), der: true },
    { id: "real", nombre: "% Real", render: (f) => pct(n(f, "% Real")), orden: (f) => n(f, "% Real"), der: true },
    { id: "obj", nombre: "% Obj.", render: (f) => (obj.get(f.Ticker as string) ? pct(obj.get(f.Ticker as string)) : "—"), orden: (f) => obj.get(f.Ticker as string) ?? 0, der: true },
    {
      id: "zona",
      nombre: "Zona",
      render: (f) => {
        const s = senalPorTicker[f.Ticker as string];
        if (!s) return <span className="faint">—</span>;
        return (
          <span
            className={`badge ${claseZona(s.zona)}`}
            title={s.rsi_14 != null ? `RSI ${num(s.rsi_14, 1)} · DD ${pct(s.dd_60d_pct, 1)}` : undefined}
          >
            {t(s.zona)}
            {s.zona !== "Core fijo" ? ` ×${num(s.multiplicador, 1)}` : ""}
          </span>
        );
      },
      orden: (f) => senalPorTicker[f.Ticker as string]?.multiplicador ?? 0,
    },
    {
      id: "pnlu",
      nombre: "P&L USD",
      render: (f) => {
        const real = n(f, "P&L Realizado USD");
        const tip = real != null ? t("P&L realizado acumulado (FIFO): {v}", { v: usd(real) }) : undefined;
        return (
          <span title={tip}>
            <Signo v={n(f, "P&L USD")} txt={n(f, "P&L USD") != null ? usd(n(f, "P&L USD")) : "—"} />
          </span>
        );
      },
      orden: (f) => n(f, "P&L USD"),
      der: true,
    },
    { id: "pnlup", nombre: "% USD", render: (f) => <Signo v={n(f, "P&L % USD")} txt={n(f, "P&L % USD") != null ? pct(n(f, "P&L % USD"), 1, true) : "—"} />, orden: (f) => n(f, "P&L % USD"), der: true },
    {
      id: "pnl",
      nombre: "P&L ARS",
      render: (f) => {
        const real = n(f, "P&L Realizado ARS");
        const tip = real != null ? t("P&L realizado acumulado (FIFO): {v}", { v: ars(real) }) : undefined;
        return (
          <span title={tip}>
            <Signo v={n(f, "P&L ARS")} txt={ars(n(f, "P&L ARS"))} />
          </span>
        );
      },
      orden: (f) => n(f, "P&L ARS"),
      der: true,
    },
    { id: "pnlp", nombre: "% ARS", render: (f) => <Signo v={n(f, "P&L %")} txt={pct(n(f, "P&L %"), 1, true)} />, orden: (f) => n(f, "P&L %"), der: true },
  ];

  const columnasSemaforo: Columna<SenalTecnica>[] = [
    { id: "t", nombre: "Activo", render: (s) => <Ticker t={s.ticker} color={colores[s.ticker]} />, orden: (s) => s.ticker },
    { id: "modo", nombre: "Modo DCA", render: (s) => <span className="faint">{s.modo_dca === "core_fijo" ? t("Core fijo") : t("Smart tilt")}</span>, orden: (s) => s.modo_dca },
    { id: "sub", nombre: "Subyacente", render: (s) => <span className="num">{s.subyacente ?? "—"}</span> },
    { id: "px", nombre: "Precio USD", render: (s) => (s.precio_usd != null ? usd(s.precio_usd, 2) : "—"), orden: (s) => s.precio_usd, der: true },
    { id: "rsi", nombre: "RSI(14)", render: (s) => (s.rsi_14 != null ? num(s.rsi_14, 1) : "—"), orden: (s) => s.rsi_14, der: true },
    { id: "dd", nombre: "DD 60d", render: (s) => (s.dd_60d_pct != null ? <Signo v={s.dd_60d_pct} txt={pct(s.dd_60d_pct, 1)} /> : "—"), orden: (s) => s.dd_60d_pct, der: true },
    { id: "sma50", nombre: "vs. SMA50", render: (s) => (s.dist_sma_50_pct != null ? <Signo v={s.dist_sma_50_pct} txt={pct(s.dist_sma_50_pct, 1, true)} /> : "—"), orden: (s) => s.dist_sma_50_pct, der: true },
    { id: "sma200", nombre: "vs. SMA200", render: (s) => (s.dist_sma_200_pct != null ? <Signo v={s.dist_sma_200_pct} txt={pct(s.dist_sma_200_pct, 1, true)} /> : "—"), orden: (s) => s.dist_sma_200_pct, der: true },
    {
      id: "div",
      nombre: "Últ. Div. Alcista",
      render: (s) =>
        s.div_alcista_activa ? (
          <span className="badge zona-ganga" title={s.ultima_div_fecha ?? undefined}>
            {t("Activa")} ({s.ultima_div_fecha ? fecha(s.ultima_div_fecha) : "—"})
          </span>
        ) : (
          <span className="faint">{s.ultima_div_fecha ? fecha(s.ultima_div_fecha) : "—"}</span>
        ),
    },
    {
      id: "zona",
      nombre: "Zona",
      render: (s) => (
        <span className={`badge ${claseZona(s.zona)}`}>
          {t(s.zona)} {s.zona !== "Core fijo" ? `×${num(s.multiplicador, 1)}` : ""}
        </span>
      ),
      orden: (s) => s.multiplicador,
    },
  ];

  const haySemaforo = (senales?.lista.length ?? 0) > 0;

  return (
    <Card
      titulo="Tenencia actual"
      sub={
        vista === "semaforo"
          ? t("Semáforo técnico sobre velas diarias USD · {n} activos", { n: senales?.lista.length ?? 0 })
          : t("{n} posiciones · clic en una columna para ordenar", { n: p.tenencia.length })
      }
      acciones={
        haySemaforo ? (
          <Segmento
            valor={vista}
            onChange={setVista}
            opciones={[
              { id: "valuacion", nombre: "Valuación" },
              { id: "semaforo", nombre: "Semáforo técnico" },
            ]}
          />
        ) : undefined
      }
    >
      {vista === "semaforo" && senales ? (
        <Tabla columnas={columnasSemaforo} filas={senales.lista} clave={(s) => s.ticker} ordenInicial={{ id: "zona", asc: false }} />
      ) : (
        <>
          <div className="tenencia-val">
            <Tabla columnas={columnasValuacion} filas={p.tenencia} clave={(f) => f.Ticker as string} ordenInicial={{ id: "valor", asc: false }} />
          </div>
          {p.tenencia.some((f) => n(f, "P&L Realizado ARS") != null) && (
            <div className="cfg-nota faint">
              {t("El precio promedio y el P&L se calculan por lotes FIFO sobre tus operaciones de Cocos Capital (pasá el mouse sobre el P&L para ver el realizado acumulado). En USD, cada compra se pasa a dólares al CCL de su día.")}
            </div>
          )}
        </>
      )}
    </Card>
  );
}
