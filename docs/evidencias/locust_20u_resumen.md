| Endpoint                      |   Solicitudes |   Throughput (req/s) |   p50 (ms) |   p95 (ms) |   p99 (ms) |   Máx (ms) |   Tasa error (%) |
|:------------------------------|--------------:|---------------------:|-----------:|-----------:|-----------:|-----------:|-----------------:|
| /v1/eventos                   |           285 |                  2.4 |         10 |         56 |         91 |    122.377 |                0 |
| /v1/predicciones              |           238 |                  2   |         61 |        210 |        410 |    497.305 |                0 |
| /v1/recomendaciones/{user_id} |          1257 |                 10.5 |         12 |        280 |        580 |   1072.53  |                0 |
| /v1/usuarios/ejemplo          |            20 |                  0.2 |         33 |        270 |        270 |    267.783 |                0 |
| Aggregated                    |          1800 |                 15.1 |         20 |        260 |        520 |   1072.53  |                0 |

Total: 1800 solicitudes · 15.1 req/s · p95 = 260 ms · p99 = 520 ms · errores = 0
¿Cumple p95 < 500 ms? SÍ
