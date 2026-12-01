"""
Dashboard de ShopFast (Streamlit).

Consume SOLO la API REST (no toca el modelo ni la base directamente), igual
que lo haría cualquier otra aplicación de la empresa.
"""
import os
import time

import altair as alt
import pandas as pd
import requests
import streamlit as st

API_URL = os.getenv("API_URL", "http://localhost:8000").rstrip("/")
API_KEY = os.getenv("DASHBOARD_API_KEY", "")
H = {"X-API-Key": API_KEY}

st.set_page_config(page_title="ShopFast · Recomendaciones IA", page_icon="🛒", layout="wide")


@st.cache_data(ttl=300)
def get(path, **params):
    r = requests.get(f"{API_URL}{path}", headers=H, params=params, timeout=15)
    r.raise_for_status()
    return r.json()


def get_fresco(path, **params):
    r = requests.get(f"{API_URL}{path}", headers=H, params=params, timeout=15)
    r.raise_for_status()
    return r.json()


# ----------------------------------------------------------------------------- acceso
CLAVE = os.getenv("DASHBOARD_PASSWORD", "")
if CLAVE and not st.session_state.get("ok"):
    st.title("🛒 ShopFast · Acceso")
    if st.text_input("Contraseña", type="password") == CLAVE:
        st.session_state["ok"] = True
        st.rerun()
    st.stop()

# ----------------------------------------------------------------------------- encabezado
st.title("🛒 ShopFast · Recomendaciones personalizadas")
try:
    salud = requests.get(f"{API_URL}/health", timeout=5).json()
    c1, c2, c3, c4 = st.columns(4)
    origen = {"sagemaker": "SageMaker", "tfserving": "TF Serving local", "local": "Local"}
    tipo, _, detalle = salud["modelo"].partition(":")
    c1.metric("API", salud["status"].upper(), help=f"Versión {salud['version']}")
    c2.metric("Modelo servido desde", origen.get(tipo, tipo), help=detalle)
    c3.metric("Productos en catálogo", f"{salud['productos_catalogo']:,}".replace(",", "."))
    c4.metric("RabbitMQ", salud["rabbitmq"].capitalize())
except Exception as e:
    st.error(f"No se pudo conectar con la API en {API_URL}: {e}")
    st.stop()

meta = get("/v1/usuarios/ejemplo", n=50)

# ----------------------------------------------------------------------------- barra lateral
with st.sidebar:
    st.header("Cliente")
    sel = st.selectbox("Clientes con más historial", meta["usuarios"])
    manual = st.text_input("…u otro ID (ej. USR_00001)", "")
    user_id = manual.strip() or sel
    st.header("Filtros de negocio")
    top_n = st.slider("Cantidad de recomendaciones", 5, 30, 10)
    categoria = st.selectbox("Categoría", ["(todas)"] + meta["categorias"])
    precio_max = st.number_input("Precio máximo (USD, 0 = sin límite)", min_value=0.0, value=0.0, step=50.0)
    orden = st.radio("Ordenar por", ["relevancia", "valor_esperado"],
                     format_func=lambda x: "Relevancia (afinidad + compra)" if x == "relevancia" else "Valor esperado (USD)")
    diversificar = st.checkbox("Diversificar (máx. 3 por categoría)", value=False)
    st.header("Contexto")
    hora = st.slider("Hora del día", 0, 23, 20)
    dia = st.selectbox("Día", list(range(7)), index=4,
                       format_func=lambda d: ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"][d])

tab1, tab2, tab3, tab4 = st.tabs(["🎯 Recomendaciones", "📊 Calidad del modelo", "⚙️ Operación", "📨 Simular evento"])

# ----------------------------------------------------------------------------- 1. recomendaciones
with tab1:
    params = {"top_n": top_n, "orden": orden, "hora_dia": hora, "dia_semana": dia}
    if categoria != "(todas)":
        params["categoria"] = categoria
    if precio_max > 0:
        params["precio_max"] = precio_max
    if diversificar:
        params["max_por_categoria"] = 3
    try:
        res = get_fresco(f"/v1/recomendaciones/{user_id}", **params)
    except requests.HTTPError as e:
        st.error(f"Error de la API: {e.response.status_code} {e.response.text}")
        st.stop()

    recs = pd.DataFrame(res["recomendaciones"])
    st.subheader(f"Top {len(recs)} para {res['user_id']}")
    st.caption(("Cliente con historial" if res["usuario_conocido"] else "Cliente nuevo (cold start): se usa popularidad y calidad")
               + f" · {res['candidatos_evaluados']:,} productos evaluados en {res['latencia_ms']:.0f} ms"
               + (" · desde caché" if res["cache"] else " · inferencia en el endpoint"))
    if recs.empty:
        st.warning("Ningún producto cumple los filtros.")
    else:
        k1, k2, k3 = st.columns(3)
        k1.metric("Prob. de compra promedio (Top)", f"{recs.prob_conversion.mean():.1%}")
        k2.metric("Afinidad promedio (Top)", f"{recs.prob_alta_afinidad.mean():.1%}")
        k3.metric("Valor esperado de la vitrina", f"USD {recs.valor_esperado.sum():,.0f}")

        graf = alt.Chart(recs).mark_bar().encode(
            x=alt.X("relevance_score:Q", title="Puntaje de relevancia"),
            y=alt.Y("product_id:N", sort="-x", title=None),
            color=alt.Color("categoria:N", title="Categoría"),
            tooltip=["product_id", "categoria", "precio", "prob_alta_afinidad", "prob_conversion", "decision"],
        ).properties(height=30 * len(recs) + 40)
        st.altair_chart(graf, use_container_width=True)

        tabla = recs.assign(motivos=recs.motivos.apply(lambda m: " · ".join(m)))
        st.dataframe(
            tabla[["posicion", "product_id", "categoria", "precio", "prob_alta_afinidad", "prob_conversion",
                   "relevance_score", "valor_esperado", "decision", "motivos"]],
            hide_index=True, use_container_width=True,
            column_config={
                "prob_alta_afinidad": st.column_config.ProgressColumn("P(afinidad)", min_value=0, max_value=1, format="%.2f"),
                "prob_conversion": st.column_config.ProgressColumn("P(compra)", min_value=0, max_value=1, format="%.2f"),
                "precio": st.column_config.NumberColumn("Precio", format="$%.2f"),
                "valor_esperado": st.column_config.NumberColumn("Valor esp.", format="$%.2f"),
                "motivos": st.column_config.TextColumn("¿Por qué?", width="large"),
            },
        )
        with st.expander("Cómo leer esta tabla"):
            st.markdown(
                "- **P(afinidad)**: probabilidad de que el cliente valore el producto con 4 o más.\n"
                "- **P(compra)**: probabilidad de que lo agregue al carro o lo compre.\n"
                "- **Relevancia** = 0,6·afinidad + 0,4·compra. **Valor esperado** = P(compra) × precio.\n"
                "- **Decisión** usa los umbrales calibrados en validación: *Priorizar en portada* si supera ambos.\n"
                "- **¿Por qué?** traduce las variables que más pesan en el modelo a lenguaje de negocio.")

# ----------------------------------------------------------------------------- 2. calidad
with tab2:
    info = get("/v1/modelo")
    m = info["metricas"]
    if not m:
        st.info("Sin métricas (falta metrics.json en los artefactos).")
    else:
        st.subheader("Métricas en test (datos no vistos)")
        met = pd.DataFrame(m["metricas_test"])
        st.dataframe(met.style.format({c: "{:.3f}" for c in ["accuracy", "precision", "recall", "f1", "auc", "lift@10%"]}),
                     hide_index=True, use_container_width=True)
        st.caption(f"Umbrales calibrados en validación: {info['umbrales']}. "
                   f"Entrenado {m['fecha_entrenamiento']} con {m['split']['train']:,} filas · TensorFlow {m['tensorflow']}.")
        c1, c2 = st.columns(2)
        with c1:
            st.subheader("Comparación con líneas base (AUC)")
            base = pd.DataFrame(m["lineas_base"])
            st.altair_chart(alt.Chart(base).mark_bar(clip=True).encode(
                x=alt.X("auc:Q", title="AUC en test (0,5 = azar)", scale=alt.Scale(domain=[0.5, 0.7])),
                y=alt.Y("modelo:N", title=None, axis=alt.Axis(labelLimit=260)),
                color=alt.Color("etiqueta:N", title="Etiqueta"),
                yOffset="etiqueta:N",
                tooltip=["modelo", "etiqueta", alt.Tooltip("auc:Q", format=".3f")]).properties(height=260),
                use_container_width=True)
            st.caption("Si un Gradient Boosting con las mismas variables no supera a la red, "
                       "el límite está en la señal del dataset y no en la arquitectura.")
        with c2:
            st.subheader("Importancia de variables")
            imp = pd.DataFrame(m["importancia_variables"]).melt(id_vars="variable", var_name="etiqueta", value_name="caida_auc")
            st.altair_chart(alt.Chart(imp).mark_bar().encode(
                x=alt.X("caida_auc:Q", title="Caída de AUC al permutar"), y=alt.Y("variable:N", sort="-x", title=None, axis=alt.Axis(labelLimit=220)),
                color="etiqueta:N", yOffset="etiqueta:N",
                tooltip=["variable", "etiqueta", alt.Tooltip("caida_auc:Q", format=".4f")]).properties(height=420),
                use_container_width=True)
        st.json(m["hiperparametros"], expanded=False)

# ----------------------------------------------------------------------------- 3. operación
with tab3:
    if st.button("🔄 Actualizar"):
        st.rerun()
    est = get_fresco("/v1/estadisticas")
    a = est["api"]
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Solicitudes a la API", f"{a['solicitudes']:,}")
    c2.metric("Latencia p50", f"{a['latencia_ms']['p50']} ms")
    c3.metric("Latencia p95", f"{a['latencia_ms']['p95']} ms")
    c4.metric("Latencia p99", f"{a['latencia_ms']['p99']} ms")
    c5.metric("Errores 5xx", f"{a['tasa_error_5xx']:.2%}")
    cache = est["cache"]
    tot = cache["aciertos"] + cache["fallos"]
    st.caption(f"Caché de recomendaciones: {cache['aciertos']}/{tot} aciertos "
               f"({(cache['aciertos'] / tot if tot else 0):.0%}) · uptime {a['uptime_s'] // 60} min")

    if "predicciones_servidas" in est:
        p = est["predicciones_servidas"]
        st.subheader("Procesado por el worker (RabbitMQ → SQLite)")
        d1, d2, d3 = st.columns(3)
        d1.metric("Recomendaciones registradas", f"{p['total']:,}")
        d2.metric("Latencia media registrada", f"{p['latencia_media_ms']} ms")
        d3.metric("Servidas desde caché", f"{p['tasa_cache']:.0%}")
        if est.get("predicciones_por_minuto"):
            ppm = pd.DataFrame(est["predicciones_por_minuto"])
            st.altair_chart(alt.Chart(ppm).mark_line(point=True).encode(
                x=alt.X("minuto:T", title="Minuto (UTC)"), y=alt.Y("n:Q", title="Recomendaciones")),
                use_container_width=True)
        e1, e2 = st.columns([1, 2])
        with e1:
            st.markdown("**Eventos por tipo**")
            st.bar_chart(pd.Series(est.get("eventos_por_tipo", {}), name="eventos"))
        with e2:
            st.markdown("**Últimos eventos recibidos**")
            st.dataframe(pd.DataFrame(est.get("ultimos_eventos", [])), hide_index=True, use_container_width=True)
    else:
        st.info(est.get("worker", "Worker sin datos todavía."))

# ----------------------------------------------------------------------------- 4. evento
with tab4:
    st.markdown("Envía una interacción como lo haría la tienda. La API la publica en **RabbitMQ** (`evento.interaccion`), "
                "responde **202** de inmediato y el **worker** la guarda; aparece en la pestaña Operación.")
    with st.form("evento"):
        e_user = st.text_input("user_id", user_id)
        e_prod = st.text_input("product_id", recs.product_id.iloc[0] if not recs.empty else "PROD_0001")
        e_tipo = st.selectbox("interaction_type", ["view", "click", "add_to_cart", "purchase"], index=3)
        enviar = st.form_submit_button("Enviar evento")
    if enviar:
        t0 = time.perf_counter()
        r = requests.post(f"{API_URL}/v1/eventos", headers=H, timeout=10,
                          json={"user_id": e_user, "product_id": e_prod, "interaction_type": e_tipo})
        st.write(f"HTTP {r.status_code} en {(time.perf_counter() - t0) * 1000:.0f} ms")
        st.json(r.json())
