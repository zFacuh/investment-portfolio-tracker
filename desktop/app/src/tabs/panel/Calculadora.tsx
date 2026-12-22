import { useEffect, useState } from "react";
import { deshacerCompraSmart, getPendientes, postRebalanceo, postSmartDCA, registrarCompraSmart, type Panel, type PendientesDCA, type Rebalanceo, type SmartDCA } from "../../api";
import { Orden } from "../../components/Orden";
import { Avisos, Card, MiniKpi, MontoInput, MontosRapidos, Segmento } from "../../components/ui";
import { ars, fecha, num, usd } from "../../format";
import { t, tm } from "../../i18n";

const RAPIDOS_ARS = [50_000, 100_000, 250_000, 500_000];
const RAPIDOS_USD = [200, 500, 1_000, 2_000];

export type ModoCalculadora = "smart" | "clasico";

export function Calculadora({
  p,
  modo,
  onModo,
  reb,
  smart,
  onResultadoReb,
  onResultadoSmart,
}: {
  p: Panel;
  modo: ModoCalculadora;
  onModo: (m: ModoCalculadora) => void;
  reb: Rebalanceo | null;
  smart: SmartDCA | null;
  onResultadoReb: (r: Rebalanceo | null) => void;
  onResultadoSmart: (r: SmartDCA | null) => void;
}) {
  const [montoArs, setMontoArs] = useState(100_000);
  const [montoUsd, setMontoUsd] = useState(500);
  const [moneda, setMoneda] = useState<"ARS" | "USD">("ARS");
  const [reasignarClasico, setReasignarClasico] = useState(true);
  const [usarDivergencia, setUsarDivergencia] = useState(true);
  const [antiDrift, setAntiDrift] = useState(false);
  const [antiDriftPp, setAntiDriftPp] = useState(5);
  const [modoUnidades, setModoUnidades] = useState<"enteras" | "fracciones">("enteras");
  const [reasignarSmart, setReasignarSmart] = useState(true);

  const [calculando, setCalculando] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pend, setPend] = useState<PendientesDCA | null>(null);

  useEffect(() => {
    getPendientes()
      .then(setPend)
      .catch((e) => setError((e as Error).message));
  }, []);

  // Guardar o deshacer cambia los pendientes: el calculo en pantalla deja de valer.
  const cambiarPendientes = async (accion: () => Promise<PendientesDCA>) => {
    setError(null);
    try {
      setPend(await accion());
      onResultadoSmart(null);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const montoActivo = modo === "smart" && moneda === "USD" ? montoUsd : montoArs;
  const setMontoActivo = (v: number) => {
    if (modo === "smart" && moneda === "USD") setMontoUsd(v);
    else setMontoArs(v);
  };

  const calcular = async () => {
    if (montoActivo <= 0) return;
    setCalculando(true);
    setError(null);
    try {
      if (modo === "smart") {
        onResultadoSmart(
          await postSmartDCA({
            monto: montoActivo,
            moneda,
            usar_divergencia: usarDivergencia,
            anti_drift: antiDrift,
            anti_drift_pp: antiDriftPp,
            modo_unidades: modoUnidades,
            reasignar_vuelto: reasignarSmart,
          }),
        );
      } else {
        onResultadoReb(await postRebalanceo(montoArs, reasignarClasico));
      }
    } catch (e) {
      if (modo === "smart") onResultadoSmart(null);
      else onResultadoReb(null);
      setError((e as Error).message);
    } finally {
      setCalculando(false);
    }
  };

  const cclOk = p.ccl != null && p.ccl > 0;

  return (
    <Card
      titulo="Calculadora DCA"
      sub={modo === "smart" ? "Smart RSI + Drawdown Tilt (0% cash drag)" : "Aporte nuevo, sin vender"}
      acciones={
        <Segmento
          valor={modo}
          onChange={onModo}
          opciones={[
            { id: "smart", nombre: "Smart Tilt" },
            { id: "clasico", nombre: "Rebalanceo DCA" },
          ]}
        />
      }
    >
      <div className="calc-fila-top">
        <label className="campo" style={{ flex: 1, minWidth: 180 }}>
          <span>{t("Monto a invertir este mes")}</span>
          <MontoInput
            valor={montoActivo}
            onChange={setMontoActivo}
            onEnter={calcular}
            prefijo={modo === "smart" && moneda === "USD" ? "US$" : "$"}
          />
        </label>
        {modo === "smart" && (
          <div className="campo">
            <span>{t("Moneda")}</span>
            <Segmento
              valor={moneda}
              onChange={(m) => {
                if (m === "USD" && !cclOk) return;
                setMoneda(m);
              }}
              opciones={[
                { id: "ARS", nombre: "ARS" },
                { id: "USD", nombre: "USD", deshabilitado: !cclOk, tooltip: !cclOk ? "Sin cotización de CCL" : undefined },
              ]}
            />
          </div>
        )}
      </div>

      {modo === "smart" && moneda === "USD" ? (
        <div className="rapidos">
          {RAPIDOS_USD.map((m) => (
            <button key={m} className={montoUsd === m ? "on" : ""} onClick={() => setMontoUsd(m)}>
              {usd(m, 0)}
            </button>
          ))}
        </div>
      ) : (
        <MontosRapidos montos={RAPIDOS_ARS} valor={montoArs} onChange={setMontoArs} />
      )}

      {modo === "smart" ? (
        <div className="smart-opciones">
          <Segmento
            valor={modoUnidades}
            onChange={setModoUnidades}
            opciones={[
              { id: "enteras", nombre: "CEDEARs enteros" },
              { id: "fracciones", nombre: "Fracciones" },
            ]}
          />
          <label className="smart-check" title={t("Aplica multiplicador 2.0x si hay divergencia alcista RSI confirmada en los últimos 10 días.")}>
            <input type="checkbox" checked={usarDivergencia} onChange={(e) => setUsarDivergencia(e.target.checked)} />
            <span>{t("Boost divergencia")}</span>
          </label>
          <label className="smart-check" title={t("Bloquea multiplicadores > 1.0x si el activo ya supera su peso objetivo en más de X pp.")}>
            <input type="checkbox" checked={antiDrift} onChange={(e) => setAntiDrift(e.target.checked)} />
            <span>{t("Anti-Drift")}</span>
            {antiDrift && (
              <>
                <input
                  type="number"
                  className="smart-pp"
                  min={0}
                  max={50}
                  step={0.5}
                  value={antiDriftPp}
                  onChange={(e) => setAntiDriftPp(Math.max(0, Number(e.target.value) || 0))}
                />
                <span>pp</span>
              </>
            )}
          </label>
          {modoUnidades === "enteras" && (
            <label className="smart-check" title={t("Usa el vuelto sobrante por redondeo para sumar nominales adicionales según prioridad.")}>
              <input type="checkbox" checked={reasignarSmart} onChange={(e) => setReasignarSmart(e.target.checked)} />
              <span>{t("Reasignar vuelto")}</span>
            </label>
          )}
        </div>
      ) : (
        <div className="smart-opciones">
          <label className="smart-check" title={t("Usa el vuelto sobrante por redondeo para sumar nominales adicionales en los activos con déficit.")}>
            <input type="checkbox" checked={reasignarClasico} onChange={(e) => setReasignarClasico(e.target.checked)} />
            <span>{t("Reasignar vuelto en nominales enteros")}</span>
          </label>
        </div>
      )}

      <button className="btn-primario" onClick={calcular} disabled={calculando || montoActivo <= 0}>
        {calculando ? t("Calculando…") : modo === "smart" ? t("Calcular Smart DCA") : t("Calcular rebalanceo")}
      </button>
      {error && <div className="alerta error">{tm(error)}</div>}
      {modo === "smart" && modoUnidades === "enteras" && pend != null && pend.compras > 0 && (
        <div className="pendientes">
          <span>
            {t("El cálculo compensa lo que quedó pendiente de tu compra del {fecha}.", { fecha: fecha(pend.fecha) })}
          </span>
          <button className="btn-link" onClick={() => cambiarPendientes(deshacerCompraSmart)}>
            {t("Deshacer")}
          </button>
        </div>
      )}

      {modo === "smart" ? (
        smart ? (
          <div className="resultado">
            <Avisos avisos={smart.advertencias} titulo={t("{n} aclaración(es) sobre este cálculo", { n: smart.advertencias.length })} />
            <div className="mini-kpis">
              <MiniKpi etq="Invertir" val={ars(smart.monto_ars)} />
              <MiniKpi etq="Asignado (neto)" val={ars(smart.asignado)} tooltip="Nominales × precio, sin comisión/IVA." />
              <MiniKpi etq={t("Comisión est. ({p}%)", { p: num(p.comision_pct, 1) })} val={ars(smart.comision)} />
              <MiniKpi etq="Costo total est." val={ars(smart.costo_total)} fuerte tooltip="Lo que realmente te va a debitar el broker." />
            </div>
            <div className="vuelto">
              {t("Vuelto sin asignar: {v}", { v: ars(smart.vuelto) })}
              {smart.monto_usd != null && <> · ≈ {usd(smart.monto_usd, 2)}</>}
            </div>
            {smart.ordenes_compra.length === 0 ? (
              <div className="vacio">{t("Con este monto no alcanza para comprar ni un nominal. Probá con un monto mayor.")}</div>
            ) : (
              <div className="ordenes">
                {smart.ordenes_compra.map((o) => (
                  <Orden key={o.Ticker as string} o={o} />
                ))}
              </div>
            )}
            <SinComprar smart={smart} />
            {smart.modo_unidades === "enteras" && smart.ccl != null && smart.ordenes_compra.length > 0 && (
              <button
                className="btn-secundario"
                title={t("Guarda cuánto le faltó o le sobró a cada activo por comprar CEDEARs enteros, y lo compensa en el próximo cálculo. No envía ninguna orden al broker.")}
                onClick={() =>
                  cambiarPendientes(() =>
                    registrarCompraSmart(smart.monto_ars, Object.fromEntries(smart.ordenes.map((o) => [o.Ticker as string, (o["Pendiente Nuevo USD"] as number | null) ?? 0]))),
                  )
                }
              >
                {t("Ya hice esta compra: arrastrar lo que faltó")}
              </button>
            )}
          </div>
        ) : (
          <div className="vacio">{t("Ingresá un monto y calculá para ver la distribución Smart Tilt.")}</div>
        )
      ) : reb ? (
        <div className="resultado">
          <div className="mini-kpis">
            <MiniKpi etq="Invertir" val={ars(reb.monto)} />
            <MiniKpi etq="Asignado (neto)" val={ars(reb.asignado)} tooltip="Nominales × precio, sin comisión/IVA." />
            <MiniKpi etq={t("Comisión est. ({p}%)", { p: num(p.comision_pct, 1) })} val={ars(reb.comision)} />
            <MiniKpi etq="Costo total est." val={ars(reb.costo_total)} fuerte tooltip="Lo que realmente te va a debitar el broker." />
          </div>
          <div className="vuelto">{t("Vuelto sin asignar: {v}", { v: ars(reb.vuelto) })}</div>
          {reb.ordenes.length === 0 ? (
            <div className="vacio">{t("Con este monto no alcanza para comprar ni un nominal. Probá con un monto mayor.")}</div>
          ) : (
            <div className="ordenes">
              {reb.ordenes.map((o) => (
                <Orden key={o.Ticker as string} o={o} />
              ))}
            </div>
          )}
        </div>
      ) : (
        <div className="vacio">{t("Ingresá un monto y calculá para ver las órdenes sugeridas. Enter también funciona.")}</div>
      )}
    </Card>
  );
}

/** Activos a los que les tocaba plata pero no alcanzo para un CEDEAR entero. */
function SinComprar({ smart }: { smart: SmartDCA }) {
  const filas = smart.ordenes.filter((o) => (o["Asignacion ARS"] as number) > 0 && !(o["Nominales a Comprar"] as number));
  if (!filas.length) return null;
  return (
    <div className="sin-comprar">
      <b>{t("Quedan en 0 este mes")}</b>
      {filas.map((o) => (
        <div key={o.Ticker as string}>
          {t("{tk}: le tocaban {a} y un CEDEAR vale {p}", { tk: o.Ticker, a: ars(o["Asignacion ARS"] as number), p: ars(o["Precio ARS"] as number) })}
        </div>
      ))}
    </div>
  );
}
