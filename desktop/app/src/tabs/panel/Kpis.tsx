import type { Panel } from "../../api";
import { Kpi } from "../../components/ui";
import { ars, dinero, fecha, pct, usd } from "../../format";
import { t, tb } from "../../i18n";

export function Kpis({ p }: { p: Panel }) {
  const k = p.kpis;
  const v = k.variacion;
  const { usd: rUsd, ars: rArs } = k.resultado;
  const esHoy = v.fecha === new Date().toISOString().slice(0, 10);
  const aportaste = (m: string) => t("aportaste {m}", { m });
  return (
    <section className="kpis tres">
      <Kpi etiqueta="Valor total (USD CCL)" valor={usd(k.valor_usd)} sub={`CCL ${ars(p.ccl, 2)}`} />
      <Kpi
        etiqueta="Ganancia real (USD)"
        valor={dinero(rUsd?.ganancia, "usd", true)}
        delta={rUsd?.ganancia_pct}
        deltaTxt={pct(rUsd?.ganancia_pct, 1, true)}
        tono={(rUsd?.ganancia ?? 0) < 0 ? "neg" : undefined}
        sub={rUsd ? aportaste(usd(rUsd.aportado)) : undefined}
        tooltip="Lo que vale hoy en dólares menos lo que pusiste, con cada aporte al CCL de su día. Incluye lo vendido y los dividendos. No incluye intereses del FCI ni de cauciones."
      />
      <Kpi
        etiqueta="Peor brecha vs. capital (USD)"
        valor={pct(rUsd?.brecha_pct, 1)}
        tono={(rUsd?.brecha_pct ?? 0) < 0 ? "neg" : undefined}
        sub={rUsd?.brecha_fecha ? t("el {fecha}", { fecha: fecha(rUsd.brecha_fecha) }) : undefined}
        tooltip="Peor brecha entre el valor de mercado y el capital invertido. No es un drawdown pico-a-valle."
      />
      <Kpi etiqueta="Valor total (ARS)" valor={ars(k.valor_ars)} />
      <Kpi
        etiqueta="Ganancia (ARS)"
        valor={dinero(rArs?.ganancia, "ars", true)}
        delta={rArs?.ganancia_pct}
        deltaTxt={pct(rArs?.ganancia_pct, 1, true)}
        tono={(rArs?.ganancia ?? 0) < 0 ? "neg" : undefined}
        sub={rArs ? aportaste(ars(rArs.aportado)) : undefined}
        tooltip="En pesos nominales: parte de esta ganancia es solo suba del dólar e inflación. La ganancia real es la de dólares."
      />
      <Kpi
        etiqueta={esHoy ? "Hoy" : "Última rueda"}
        valor={v.ars == null ? t("N/D") : `${v.ars >= 0 ? "+" : "−"}${ars(Math.abs(v.ars))}`}
        delta={v.pct}
        deltaTxt={pct(v.pct, 2, true)}
        tooltip={
          v.suben.length
            ? t("Suben: {a}\nBajan: {b}", { a: v.suben.map((s) => `${s.ticker} ${pct(s.pct, 1, true)}`).join(", "), b: v.bajan.map((s) => `${s.ticker} ${pct(s.pct, 1, true)}`).join(", ") })
            : undefined
        }
      />
    </section>
  );
}

export function BarraMeta({ meta }: { meta: NonNullable<Panel["meta"]> }) {
  return (
    <div className="meta-barra">
      <div className="meta-barra-txt">
        <span>
          {tb("**{p}** de tu meta · te faltan {falta}", { p: pct(meta.pct, 1), falta: usd(meta.falta) })}
        </span>
        <span className="muted">
          {t("Meta {m}", { m: usd(meta.usd) })}
          {meta.fecha ? ` · ${fecha(meta.fecha).slice(3)}` : ""}
        </span>
      </div>
      <div className="track">
        <div className="fill" style={{ width: `${Math.min(meta.pct, 100)}%` }} />
      </div>
    </div>
  );
}
