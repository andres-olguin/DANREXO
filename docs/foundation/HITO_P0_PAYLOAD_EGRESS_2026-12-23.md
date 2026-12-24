# DANREXO — Hito técnico: construcción conservadora de payload pre-egress (LAB)

**Fecha:** 23/12/2026  
**Alcance:** experimento de ingeniería en `backend/dlp/egress_payload.py`, pruebas `tests/test_egress_payload.py`.  
**Estado verificado:** integrado en `main` mediante [PR #72](https://github.com/andres-olguin/DANREXO/pull/72) (merge `4b65ba5018ee5d5951e68512b7a400c0723df8e1`); **no** es control de seguridad productivo y no modifica los endpoints.  
**Issues:** [#9 — DLP pre-egress](https://github.com/andres-olguin/DANREXO/issues/9), [#7 — identidad y tenant](https://github.com/andres-olguin/DANREXO/issues/7), [#8 — auditoría minimizada](https://github.com/andres-olguin/DANREXO/issues/8), [#55 — pruebas sandbox de Benjamín](https://github.com/andres-olguin/DANREXO/issues/55).

## Problema abordado

El detector `redact()` existe, pero el endpoint `/proxy/v1/chat` permanece intencionalmente bloqueado con HTTP 503. El PR #68, aún independiente, comprueba el egreso de datos mediante un flujo de prueba definido en `tests/qa_egress`. Este cambio añade un **componente de código real pero exclusivamente offline** que produce los bytes exactos de un cuerpo JSON limitado, después de enmascarar los mensajes. No añade rutas ni llama a proveedores.

**Propiedad buscada en este paso:** evitar que un consumidor use `request.model_dump()` como cuerpo saliente y arrastre campos arbitrarios o contenido no sanitizado. El generador utiliza lista blanca y serializa el resultado una sola vez a `bytes` inmutables.

## Contrato y controles del laboratorio

`build_synthetic_outbound_payload(request: ChatRequest) -> SyntheticOutboundPayload`:

- Requiere `ChatRequest` y un ID de modelo breve con caracteres restringidos.
- Acepta de 1 a 32 mensajes, roles `system`, `user`, `assistant`, hasta 20.000 caracteres por mensaje y 100.000 en total.
- Rechaza el rol `tool`, streaming, cualquier `extra` (incluido `{}`) y un presupuesto `max_tokens` mayor que 4.096. Estos límites son **convenciones de laboratorio**, no reglas productivas universales.
- Para cada contenido aplica `backend.dlp.pii.redact`; si el detector falla o entrega una salida inesperada, se **rechaza** la construcción. Los errores no incluyen texto suministrado por el usuario.
- Genera únicamente `model`, `messages`, `stream: false` y, cuando fueron indicados, `temperature` y `max_tokens`; no reenvía credenciales, `extra` ni campos desconocidos.
- Devuelve `json_bytes` inmutables, número de mensajes y cantidad de hallazgos, **no** las coincidencias o los valores originales. No genera logs ni persiste prompts.

## Pruebas añadidas

```bash
python -m pip install -r requirements-test.txt
python -m pytest -q tests/test_egress_payload.py
python -m pytest -q tests/
python -m tools.foundation_doctor --require-production-ready
```

El último comando **debe continuar denegando** una autorización de producción. El CI está configurado para ejecutar `tests/` en Python 3.11, 3.13 y 3.14.4 en PR contra main.

Los casos de prueba cubren enmascaramiento de correo, RUT y teléfono ficticios, preservación de texto inocuo, orden y roles permitidos, integridad del request original, rechazo de campos opcionales no soportados, rol tool, streaming, límites de tamaño, identificadores de modelo inválidos, fallos del detector con errores genéricos, contenido exacto observado por `httpx.MockTransport`, **cero invocaciones simuladas cuando se rechaza la solicitud**, y permanencia del HTTP 503 del endpoint público.

**Evidencia ejecutada:** [CI del PR #72](https://github.com/andres-olguin/DANREXO/actions/runs/51496704291) y [CI de `main` posterior al merge](https://github.com/andres-olguin/DANREXO/actions/runs/51496869564) terminaron correctamente en Python 3.11, 3.13 y 3.14.4; la suite reportó **635 pruebas aprobadas por versión**. El [control Foundation del merge](https://github.com/andres-olguin/DANREXO/actions/runs/51496869588) también pasó. Son resultados de pruebas de laboratorio, no certificación ni autorización para producción.

## Lo que este hito NO resuelve

- **No** autentica ni autoriza al llamante o a su tenant; no hace binding de identidad ni separación entre compañías.
- **No** activa o protege `/proxy/v1/chat` ni el helper `services/proxy.py`. Ambos permanecen fail-closed.
- **No** cubre todas las rutas o formatos de proveedor; se rechazan streaming y llamadas a herramientas.
- **No** garantiza detectar todos los datos personales: `redact()` es heurístico, limitado a formatos regionales, con falsos negativos posibles, codificaciones alternativas y ataques de representación aún no probados.
- **No** proporciona auditoría persistente, gestión de secretos, aprobación, idempotencia, readback externo, transporte autenticado ni resistencia a modificaciones por código posterior.
- Una demostración con `httpx.MockTransport` **no es** un ensayo con proveedores reales, una prueba de no-bypass ni autorización para procesar datos de clientes.
- Los 8 controles SEC-001…SEC-008 del [manifest de readiness](readiness-controls.json) permanecen **OPEN** hasta aceptación con evidencia independiente.

## Próximo cambio de ingeniería verificable

Integrar gradualmente esta preparación de payload **solo después** de contar con un principal autenticado, policy binding a tenant, motor de decisión por acción, políticas que resuelvan false negatives según sensibilidad y un adaptador de proveedor que **acepte exclusivamente el resultado autorizado**. Un test E2E debe demostrar que caminos alternativos no pueden omitir el guard, que DENY produce cero solicitudes y que los logs/DB nunca contienen el valor crudo.

La integración será un PR distinto, coordinado con el trabajo de Codex (#63) y el PR de Benjamín (#68). **No** fusionar una reactivación del proxy basada únicamente en este módulo.
