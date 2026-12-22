import { useEffect, useState } from "react";
import { getSenales, type Curva, type Fila, type Panel, type Rebalanceo, type Senales, type SmartDCA } from "../../api";
import { claseZona } from "../../components/Orden";
import { Avisos, Card, Signo, Tabla, Ticker, type Columna } from "../../components/ui";
import { ars, cantidad, num, pct, usd } from "../../format";
import { t } from "../../i18n";
import { useColoresTicker } from "../../theme/tema";
import { Banda } from "./Banda";
import { Calculadora, type ModoCalculadora } from "./Calculadora";
import { Distribucion } from "./Distribucion";
import { Evolucion } from "./Evolucion";
import { BarraMeta, Kpis } from "./Kpis";
import { Tenencia } from "./Tenencia";
import "./panel.css";

export function PanelTab({ panel, curva }: { panel: Panel; curva: Curva | null }) {
  const [modoCalc, setModoCalc] = useState<ModoCalculadora>("smart");
  const [reb, setReb] = useState<Rebalanceo | null>(null);
  const [smart, setSmart] = useState<SmartDCA | null>(null);
  const [senales, setSenales] = useState<Senales | null>(null);

  // Datos nuevos (refresco o config guardada): los calculos anteriores quedan desactualizados.
  useEffect(() => {
    setReb(null);
    setSmart(null);
    let vivo = true;
    getSenales()
      .then((s) => {
        if (vivo) setSenales(s);
      })
      .catch(() => {
        if (vivo) setSenales(null);
      });
    return () => {
      vivo = false;
    };
  }, [panel]);

  const proyeccion = modoCalc === "smart" ? (smart?.proyeccion ?? null) : (reb?.proyeccion ?? null);

  return (
    <>
      <Avisos avisos={panel.avisos} />
      <Kpis p={panel} />
      {panel.meta && <BarraMeta meta={panel.meta} />}
      <div className="grid-2">
        <Distribucion p={panel} proyeccion={proyeccion} />
        <Calculadora
          p={panel}
          modo={modoCalc}
          onModo={setModoCalc}
          reb={reb}
          smart={smart}
          onResultadoReb={setReb}
          onResultadoSmart={setSmart}
        />
      </div>
      {modoCalc === "smart" && smart && <ComparativaSmart p={panel} smart={smart} />}
      <Banda p={panel} />
      <Evolucion curva={curva} />
      <Tenencia p={panel} senales={senales} />
    </>
  );
}

function ComparativaSmart({ p, smart }: { p: Panel; smart: SmartDCA }) {
  const colores = useColoresTicker(p.orden_tickers);
  const n = (f: Fila, k: string) => f[k] as number | null;
  const enUsd = smart.moneda_entrada === "USD" && smart.ccl != null;

  const columnas: Columna<Fila>[] = [
    { id: "tk", nombre: "Activo", render: (f) => <Ticker t={f.Ticker as string} color={colores[f.Ticker as string]} />, orden: (f) => f.Ticker as string },
    { id: "modo", nombre: "Bloque", render: (f) => <span className="faint">{f["Modo DCA"] === "core_fijo" ? t("Core fijo") : t("Smart tilt")}</span> },
    { id: "obj", nombre: "% Obj.", render: (f) => pct(n(f, "% Objetivo")), orden: (f) => n(f, "% Objetivo"), der: true },
    { id: "px", nombre: "Precio ARS", render: (f) => ars(n(f, "Precio ARS"), 2), orden: (f) => n(f, "Precio ARS"), der: true },
    { id: "rsi", nombre: "RSI(14)", render: (f) => (n(f, "RSI 14") != null ? num(n(f, "RSI 14"), 1) : "—"), orden: (f) => n(f, "RSI 14"), der: true },
    { id: "dd", nombre: "DD 60d", render: (f) => (n(f, "DD 60d") != null ? <Signo v={n(f, "DD 60d")} txt={pct(n(f, "DD 60d"), 1)} /> : "—"), orden: (f) => n(f, "DD 60d"), der: true },
    { id: "div", nombre: "Div. Alcista", render: (f) => (f["Div Alcista"] ? <span className="badge zona-ganga">{t("Activa")}</span> : <span className="faint">{(f["Ultima Div"] as string) ?? "—"}</span>) },
    {
      id: "zona",
      nombre: "Zona",
      render: (f) => (
        <span className={`badge ${claseZona(f.Zona as string)}`}>
          {t(String(f.Zona))} {f.Zona !== "Core fijo" ? `×${num(n(f, "Multiplicador"), 1)}` : ""}
        </span>
      ),
      orden: (f) => n(f, "Multiplicador"),
    },
    {
      id: "fijo",
      nombre: enUsd ? "DCA Fijo (USD)" : "DCA Fijo",
      render: (f) => (enUsd ? usd(n(f, "DCA Fijo USD"), 2) : ars(n(f, "DCA Fijo ARS"))),
      orden: (f) => n(f, "DCA Fijo ARS"),
      der: true,
    },
    {
      id: "smart",
      nombre: enUsd ? "Smart DCA (USD)" : "Smart DCA",
      render: (f) => <b>{enUsd ? usd(n(f, "Asignacion USD"), 2) : ars(n(f, "Asignacion ARS"))}</b>,
      orden: (f) => n(f, "Asignacion ARS"),
      der: true,
    },
    {
      id: "diff",
      nombre: enUsd ? "Diferencia (USD)" : "Diferencia",
      render: (f) => <Signo v={n(f, "Diferencia ARS")} txt={enUsd ? usd(n(f, "Diferencia USD"), 2) : ars(n(f, "Diferencia ARS"))} />,
      orden: (f) => n(f, "Diferencia ARS"),
      der: true,
    },
    {
      id: "nom",
      nombre: smart.modo_unidades === "fracciones" ? "Unidades" : "Nominales",
      render: (f) => cantidad(n(f, "Nominales a Comprar")),
      orden: (f) => n(f, "Nominales a Comprar"),
      der: true,
    },
  ];

  return (
    <Card
      titulo="Comparativa Smart DCA vs. DCA Fijo"
      sub={t("Comparación por activo del aporte de {m}", { m: enUsd && smart.monto_usd != null ? usd(smart.monto_usd, 2) : ars(smart.monto_ars) })}
    >
      <Tabla columnas={columnas} filas={smart.ordenes} clave={(f) => f.Ticker as string} ordenInicial={{ id: "smart", asc: false }} />
    </Card>
  );
}
