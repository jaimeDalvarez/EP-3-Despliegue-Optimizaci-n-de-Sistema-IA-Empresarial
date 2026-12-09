"""
ShopFast Recommendation API (FastAPI).

Capa de servicio entre la tienda / dashboard y el modelo desplegado en
SageMaker. Responsabilidades:
  * Autenticación por API Key y límite de tasa por cliente.
  * Ingeniería de características (mismo código que el entrenamiento).
  * Invocación del endpoint de SageMaker y armado del Top-N con explicación.
  * Publicación de eventos en RabbitMQ (comunicación asíncrona con el worker).
  * Documentación OpenAPI automática en /docs y /openapi.json.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import numpy as np
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Path as PathParam, Query, Request, Security
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field

from shopfast.messaging import NullPublisher, RabbitPublisher
from shopfast.observabilidad import MetricasCloudWatch
from shopfast.recommender import Recomendador

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format='{"t":"%(asctime)s","lvl":"%(levelname)s","msg":"%(message)s"}')
log = logging.getLogger("shopfast.api")

VERSION = os.getenv("APP_VERSION", "4.0.0")
TZ = ZoneInfo(os.getenv("TZ_NEGOCIO", "America/Santiago"))


# --------------------------------------------------------------------------- #
# Configuración y dependencias (inyectables para las pruebas)
# --------------------------------------------------------------------------- #
class Settings:
    def __init__(self):
        self.predictor = os.getenv("PREDICTOR", "sagemaker")            # sagemaker | tfserving | local
        self.endpoint = os.getenv("SAGEMAKER_ENDPOINT", "shopfast-endpoint")
        self.region = os.getenv("AWS_REGION", "us-east-1")
        self.tfserving_url = os.getenv("TFSERVING_URL", "http://tfserving:8501/v1/models/model:predict")
        self.artifacts_dir = os.getenv("ARTIFACTS_DIR", "/app/artifacts/serving")
        self.artifacts_s3 = os.getenv("ARTIFACTS_S3_URI", "")            # opcional: s3://bucket/prefijo/serving
        # API_KEYS="clave1,clave2:20000" → la segunda clave tiene su propio límite (ej. pruebas de carga)
        self.limites_por_clave: dict[str, int] = {}
        for item in os.getenv("API_KEYS", "").split(","):
            clave, _, lim = item.strip().partition(":")
            if clave:
                self.limites_por_clave[clave] = int(lim) if lim else 0
        self.api_keys = set(self.limites_por_clave)
        self.rate_limit = int(os.getenv("RATE_LIMIT_PER_MIN", "100"))
        self.rabbit_url = os.getenv("RABBITMQ_URL", "")
        self.events_db = os.getenv("EVENTS_DB", "/data/shopfast_events.db")
        self.cw_metrics = os.getenv("CW_METRICS", "0") == "1"           # publica métricas propias en CloudWatch
        self.fallback = os.getenv("FALLBACK_POPULARES", "1") == "1"     # vitrina de populares si el modelo falla


def descargar_artefactos_s3(uri: str, destino: str):
    import boto3

    bucket, _, prefijo = uri.replace("s3://", "").partition("/")
    s3 = boto3.client("s3")
    Path(destino).mkdir(parents=True, exist_ok=True)
    for obj in s3.list_objects_v2(Bucket=bucket, Prefix=prefijo).get("Contents", []):
        nombre = obj["Key"].rsplit("/", 1)[-1]
        if nombre:
            s3.download_file(bucket, obj["Key"], str(Path(destino) / nombre))


def crear_predictor(s: Settings):
    from shopfast import recommender as r

    if s.predictor == "sagemaker":
        return r.SageMakerPredictor(s.endpoint, s.region)
    if s.predictor == "tfserving":
        return r.TFServingPredictor(s.tfserving_url)
    if s.predictor == "local":
        return r.LocalPredictor(os.getenv("LOCAL_MODEL_DIR", "/app/artifacts/model/1"))
    raise ValueError(f"PREDICTOR desconocido: {s.predictor}")


class RateLimiter:
    """Token bucket en memoria por API Key (N solicitudes por minuto)."""

    def __init__(self, por_minuto: int, especiales: dict[str, int] | None = None):
        self.por_defecto = por_minuto
        self.especiales = {k: v for k, v in (especiales or {}).items() if v}
        self._b: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def permitir(self, clave: str) -> tuple[bool, float]:
        capacidad = self.especiales.get(clave, self.por_defecto)
        tasa = capacidad / 60.0
        ahora = time.monotonic()
        with self._lock:
            tokens, t = self._b.get(clave, (capacidad, ahora))
            tokens = min(capacidad, tokens + (ahora - t) * tasa)
            if tokens >= 1:
                self._b[clave] = (tokens - 1, ahora)
                return True, 0.0
            self._b[clave] = (tokens, ahora)
            return False, (1 - tokens) / tasa


class MetricasAPI:
    """Métricas operacionales en memoria (latencia y errores de las últimas solicitudes)."""

    def __init__(self, n: int = 2000):
        self.lat = deque(maxlen=n)
        self.por_ruta = defaultdict(int)
        self.estados = defaultdict(int)
        self.inicio = time.time()

    def registrar(self, ruta: str, estado: int, ms: float):
        self.lat.append(ms)
        self.por_ruta[ruta] += 1
        self.estados[str(estado)] += 1

    def resumen(self) -> dict:
        arr = np.array(self.lat) if self.lat else np.array([0.0])
        total = sum(self.estados.values())
        errores = sum(v for k, v in self.estados.items() if k.startswith("5"))
        return {
            "solicitudes": total,
            "uptime_s": round(time.time() - self.inicio),
            "latencia_ms": {p: round(float(np.percentile(arr, q)), 1) for p, q in (("p50", 50), ("p95", 95), ("p99", 99))},
            "tasa_error_5xx": round(errores / total, 4) if total else 0.0,
            "por_estado": dict(self.estados),
            "por_ruta": dict(self.por_ruta),
        }


class Estado:
    settings: Settings
    reco: Recomendador
    publisher: object
    limiter: RateLimiter
    metricas: MetricasAPI
    cloudwatch: MetricasCloudWatch | None = None


estado = Estado()


def inicializar(settings: Settings | None = None, reco: Recomendador | None = None, publisher=None):
    s = settings or Settings()
    estado.settings = s
    if reco is None:
        if s.artifacts_s3:
            descargar_artefactos_s3(s.artifacts_s3, s.artifacts_dir)
        reco = Recomendador(s.artifacts_dir, crear_predictor(s))
    estado.reco = reco
    estado.publisher = publisher or (RabbitPublisher(s.rabbit_url) if s.rabbit_url else NullPublisher())
    estado.limiter = RateLimiter(s.rate_limit, getattr(s, "limites_por_clave", {}))
    estado.metricas = MetricasAPI()
    if getattr(s, "cw_metrics", False) and estado.cloudwatch is None:
        estado.cloudwatch = MetricasCloudWatch(dimensiones={"Servicio": "api"}, region=s.region)
        estado.cloudwatch.iniciar()
    if not s.api_keys:
        log.warning("API_KEYS vacío: la API rechazará todas las solicitudes protegidas")
    log.info(f"API lista | predictor={reco.predictor.nombre} | productos={len(reco.catalogo)}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not getattr(estado, "reco", None):
        inicializar()
    yield


# --------------------------------------------------------------------------- #
# App, middleware y seguridad
# --------------------------------------------------------------------------- #
TAGS = [
    {"name": "Recomendaciones", "description": "Top-N personalizado y puntuación de pares cliente-producto."},
    {"name": "Eventos", "description": "Ingesta asíncrona de interacciones vía RabbitMQ."},
    {"name": "Modelo", "description": "Metadatos, métricas de calidad e importancia de variables."},
    {"name": "Operación", "description": "Salud del servicio y métricas operacionales."},
]
app = FastAPI(
    title="ShopFast Recommendation API",
    version=VERSION,
    description=(
        "API REST del sistema de recomendación de ShopFast (EFT · ITY1102).\n\n"
        "**Autenticación:** encabezado `X-API-Key`. **Límite:** 100 solicitudes/min por clave (HTTP 429 al exceder).\n\n"
        "El modelo (red neuronal multietiqueta en TensorFlow) está desplegado en un endpoint de AWS SageMaker."
    ),
    openapi_tags=TAGS,
    lifespan=lifespan,
)

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False, description="Clave entregada al cliente de la API")


def autenticar(request: Request, api_key: str | None = Security(api_key_header)) -> str:
    if not api_key or api_key not in estado.settings.api_keys:
        raise HTTPException(status_code=401, detail="API Key inválida o ausente", headers={"WWW-Authenticate": "ApiKey"})
    ok, espera = estado.limiter.permitir(api_key)
    if not ok:
        raise HTTPException(status_code=429, detail="Límite de solicitudes excedido",
                            headers={"Retry-After": str(int(espera) + 1)})
    request.state.cliente = api_key[:4] + "***"
    return api_key


@app.middleware("http")
async def medir(request: Request, call_next):
    rid = request.headers.get("X-Request-ID", uuid.uuid4().hex[:12])
    t0 = time.perf_counter()
    try:
        resp = await call_next(request)
    except Exception:
        log.exception("Error no controlado")
        resp = JSONResponse({"detail": "Error interno"}, status_code=500)
    ms = (time.perf_counter() - t0) * 1000
    ruta = request.scope.get("route").path if request.scope.get("route") else request.url.path
    if hasattr(estado, "metricas"):
        estado.metricas.registrar(ruta, resp.status_code, ms)
    if estado.cloudwatch is not None and ruta != "/health":
        estado.cloudwatch.registrar(resp.status_code, ms)
    resp.headers["X-Request-ID"] = rid
    resp.headers["X-Response-Time-ms"] = f"{ms:.1f}"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    log.info(f"{request.method} {ruta} {resp.status_code} {ms:.1f}ms rid={rid}")
    return resp


# --------------------------------------------------------------------------- #
# Esquemas (aparecen en Swagger)
# --------------------------------------------------------------------------- #
class Recomendacion(BaseModel):
    posicion: int
    product_id: str
    categoria: str
    precio: float
    prob_alta_afinidad: float = Field(description="P(rating ≥ 4)")
    prob_conversion: float = Field(description="P(add_to_cart o purchase)")
    relevance_score: float = Field(description="0,6·afinidad + 0,4·conversión")
    valor_esperado: float = Field(description="prob_conversion × precio (USD)")
    decision: str
    motivos: list[str]


class RespuestaRecomendaciones(BaseModel):
    user_id: str
    usuario_conocido: bool
    candidatos_evaluados: int = 0
    orden: str = "relevance_score"
    cache: bool
    latencia_ms: float
    modelo: str
    recomendaciones: list[Recomendacion]


class ParItem(BaseModel):
    user_id: str = Field(examples=["USR_04235"])
    product_id: str = Field(examples=["PROD_0152"])
    hora_dia: int | None = Field(None, ge=0, le=23)
    dia_semana: int | None = Field(None, ge=0, le=6, description="0 = lunes")


class SolicitudPrediccion(BaseModel):
    items: list[ParItem] = Field(min_length=1, max_length=500)


class Evento(BaseModel):
    user_id: str = Field(examples=["USR_04235"], pattern=r"^USR_\d{3,6}$")
    product_id: str = Field(examples=["PROD_0152"], pattern=r"^PROD_\d{3,6}$")
    interaction_type: Literal["view", "click", "add_to_cart", "purchase"]
    rating: float | None = Field(None, ge=1, le=5)


def contexto_temporal(hora: int | None, dia: int | None) -> tuple[int, int]:
    ahora = datetime.now(TZ)
    return (ahora.hour if hora is None else hora, ahora.weekday() if dia is None else dia)


def registrar_prediccion(payload: dict):
    estado.publisher.publicar("prediccion.servida", payload)


# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #
@app.get("/health", tags=["Operación"], summary="Estado del servicio (sin autenticación)")
def health():
    return {
        "status": "ok",
        "version": VERSION,
        "modelo": estado.reco.predictor.nombre,
        "productos_catalogo": int(len(estado.reco.catalogo)),
        "usuarios_con_perfil": int(len(estado.reco.perfiles["user_stats"])),
        "rabbitmq": "conectado" if estado.publisher.disponible() else "no disponible",
    }


@app.get("/v1/recomendaciones/{user_id}", response_model=RespuestaRecomendaciones, tags=["Recomendaciones"],
         summary="Top-N de productos para un cliente")
def recomendaciones(
    background: BackgroundTasks,
    user_id: str = PathParam(..., pattern=r"^USR_\d{3,6}$", examples=["USR_04235"]),
    top_n: int = Query(10, ge=1, le=50),
    categoria: str | None = Query(None, description="Filtrar por categoría"),
    precio_max: float | None = Query(None, gt=0),
    orden: Literal["relevancia", "valor_esperado"] = Query("relevancia"),
    max_por_categoria: int | None = Query(None, ge=1, le=10, description="Diversifica la vitrina"),
    hora_dia: int | None = Query(None, ge=0, le=23, description="Por defecto, hora actual en Chile"),
    dia_semana: int | None = Query(None, ge=0, le=6),
    _: str = Depends(autenticar),
):
    hora, dia = contexto_temporal(hora_dia, dia_semana)
    t0 = time.perf_counter()
    try:
        res = estado.reco.recomendar(user_id, top_n=top_n, hora_dia=hora, dia_semana=dia, categoria=categoria,
                                     precio_max=precio_max, orden=orden, max_por_categoria=max_por_categoria)
    except Exception as e:
        log.error(f"Fallo del modelo: {e}")
        if not getattr(estado.settings, "fallback", True):
            raise HTTPException(status_code=503, detail="Modelo no disponible temporalmente") from e
        recs = estado.reco.populares(top_n, categoria, precio_max)
        return {"user_id": user_id, "usuario_conocido": estado.reco.usuario_conocido(user_id),
                "candidatos_evaluados": 0, "orden": "fallback", "cache": False,
                "latencia_ms": round((time.perf_counter() - t0) * 1000, 1), "modelo": "fallback:mas-populares",
                "recomendaciones": recs}
    ms = (time.perf_counter() - t0) * 1000
    recs = res["recomendaciones"]
    background.add_task(registrar_prediccion, {
        "user_id": user_id, "n": len(recs), "latencia_ms": round(ms, 1), "cache": res["cache"],
        "top1": recs[0]["product_id"] if recs else None,
        "prob_conversion_top1": recs[0]["prob_conversion"] if recs else None,
    })
    return {**res, "latencia_ms": round(ms, 1), "modelo": estado.reco.predictor.nombre}


@app.post("/v1/predicciones", tags=["Recomendaciones"], summary="Puntuar pares cliente-producto (lote)")
def predicciones(body: SolicitudPrediccion, _: str = Depends(autenticar)):
    desconocidos = [it.product_id for it in body.items if not estado.reco.producto_existe(it.product_id)]
    if desconocidos:
        raise HTTPException(status_code=404, detail=f"Productos no encontrados: {desconocidos[:5]}")
    hora, dia = contexto_temporal(None, None)
    t0 = time.perf_counter()
    try:
        res = estado.reco.puntuar_pares([it.model_dump(exclude_none=True) for it in body.items], hora, dia)
    except Exception as e:
        log.error(f"Fallo del modelo: {e}")
        raise HTTPException(status_code=503, detail="Modelo no disponible temporalmente") from e
    return {"resultados": res, "umbrales": estado.reco.umbrales,
            "latencia_ms": round((time.perf_counter() - t0) * 1000, 1)}


@app.post("/v1/eventos", status_code=202, tags=["Eventos"], summary="Registrar una interacción (asíncrono)")
def eventos(evento: Evento, _: str = Depends(autenticar)):
    if not estado.reco.producto_existe(evento.product_id):
        raise HTTPException(status_code=404, detail="Producto no encontrado")
    ok = estado.publisher.publicar("evento.interaccion", evento.model_dump())
    if not ok:
        raise HTTPException(status_code=503, detail="Cola de eventos no disponible; reintente")
    return {"estado": "encolado", "cola": "q.interacciones"}


@app.get("/v1/modelo", tags=["Modelo"], summary="Métricas, umbrales e importancia de variables")
def modelo(_: str = Depends(autenticar)):
    import json

    p = Path(estado.settings.artifacts_dir) / "metrics.json"
    metricas = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    return {"predictor": estado.reco.predictor.nombre, "umbrales": estado.reco.umbrales,
            "features": estado.reco.meta.get("feature_names"), "metricas": metricas}


@app.get("/v1/usuarios/ejemplo", tags=["Modelo"], summary="Clientes con más historial (para demos)")
def usuarios_ejemplo(n: int = Query(20, ge=1, le=100), _: str = Depends(autenticar)):
    return {"usuarios": estado.reco.usuarios_ejemplo(n),
            "categorias": sorted(estado.reco.catalogo["categoria"].unique().tolist())}


@app.get("/v1/estadisticas", tags=["Operación"], summary="Métricas de la API y de los eventos procesados por el worker")
def estadisticas(_: str = Depends(autenticar)):
    out = {"api": estado.metricas.resumen(),
           "cache": {"aciertos": estado.reco.cache.hits, "fallos": estado.reco.cache.misses}}
    db = Path(estado.settings.events_db)
    if db.exists():
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            out["eventos_por_tipo"] = dict(con.execute(
                "SELECT interaction_type, COUNT(*) FROM eventos GROUP BY interaction_type").fetchall())
            out["ultimos_eventos"] = [dict(zip(("recibido_en", "user_id", "product_id", "interaction_type"), r, strict=True))
                                      for r in con.execute("SELECT recibido_en, user_id, product_id, interaction_type "
                                                           "FROM eventos ORDER BY id DESC LIMIT 10")]
            fila = con.execute("SELECT COUNT(*), AVG(latencia_ms), AVG(cache) FROM predicciones").fetchone()
            out["predicciones_servidas"] = {"total": fila[0], "latencia_media_ms": round(fila[1] or 0, 1),
                                            "tasa_cache": round(fila[2] or 0, 3)}
            out["predicciones_por_minuto"] = [dict(zip(("minuto", "n"), r, strict=True)) for r in con.execute(
                "SELECT substr(recibido_en,1,16) m, COUNT(*) FROM predicciones GROUP BY m ORDER BY m DESC LIMIT 60")]
        except sqlite3.Error as e:
            out["worker"] = f"sin datos: {e}"
        finally:
            con.close()
    else:
        out["worker"] = "sin base de eventos (¿worker detenido?)"
    return out
