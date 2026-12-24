# Hito LAB — Política de egreso por tenant y verificación de credenciales ficticias

**Fecha de ejecución:** 24/12/2026. **Estado:** integrado a `main` mediante [PR #73](https://github.com/andres-olguin/DANREXO/pull/73), merge `0625a41acdc7a55ccb7812cb18fd56caa91a5959`; **solo laboratorio, no producción**.  
**Alcance:** `backend/dlp/lab_tenant_policy.py`, `tests/test_lab_tenant_policy.py`.  
**Dependencia integrada:** [constructor de payload del 23/12](HITO_P0_PAYLOAD_EGRESS_2026-12-23.md).  
**Issues relacionados:** [#7](https://github.com/andres-olguin/DANREXO/issues/7), [#9](https://github.com/andres-olguin/DANREXO/issues/9), [#55](https://github.com/andres-olguin/DANREXO/issues/55), [#63](https://github.com/andres-olguin/DANREXO/issues/63).

## Qué cambia realmente

Se añade el módulo **de laboratorio sin red ni estado persistente** `LabTenantAuthorizer`, que toma una configuración de políticas fija suministrada por un entorno de pruebas confiable. Con esa configuración:

1. Contrasta la huella SHA-256 de un **token sintético de prueba** mediante `hmac.compare_digest` frente a los hashes registrados. No compara directamente texto secreto ni incluye tokens en errores.
2. La credencial determina un solo `tenant_id`. El `tenant_hint` suministrado por un llamante **solo puede coincidir** con esa identidad, nunca escoger otra política.
3. Comprueba habilitación del tenant, modelos autorizados, presupuesto máximo de salida obligatorio y opciones admitidas.
4. Llama al constructor `build_synthetic_outbound_payload` del hito anterior. Este aplica `redact()`, rechaza parámetros desconocidos y produce bytes JSON sanitizados.
5. Permite que la política del laboratorio **rechace** solicitudes con hallazgos PII detectados, o deje continuar con el cuerpo enmascarado.
6. Devuelve `TenantBoundLabPayload` inmutable: tenant y versión de política para el **test harness**, JSON listo para inspección y contadores no sensibles. No contiene token ni prompt sin sanitizar.

Cualquier denegación devuelve un texto genérico (`Laboratory egress authorization denied`). No se llama a proveedores. Los supuestos de origen confiable de política y credenciales están en el harness, **no se demuestran por este módulo**.

## Ejemplo exclusivamente de laboratorio

```python
from backend.dlp.lab_tenant_policy import LabTenantAuthorizer, LabTenantPolicy, hash_lab_token
from models.chat import ChatMessage, ChatRequest

token = "synthetic-lab-only-credential-not-production"
policy = LabTenantPolicy(
    tenant_id="tenant-demo",
    token_sha256=hash_lab_token(token),
    allowed_models=frozenset({"lab-test"}),
    max_tokens=128,
    block_detected_pii=True,
)
lab = LabTenantAuthorizer([policy])
request = ChatRequest(
    model="lab-test",
    max_tokens=64,
    messages=[ChatMessage(role="user", content="Ticket ficticio 42")],
)
result = lab.prepare(request, lab_token=token, tenant_hint="tenant-demo")
print(result.message_count, result.policy_revision)  # No imprime prompts ni credenciales.
```

Los tokens de esta página son ejemplos **públicos, ficticios y prohibidos en ambientes reales**. SHA-256 simple de tokens **no es** un diseño suficiente de autenticación de clientes. Las claves reales requieren generación criptográfica, almacenamiento seguro, caducidad, rotación, revocación, rate limiting, tenant IAM, monitoreo y un mecanismo de autenticación de servidor revisado por terceros.

## Matriz de pruebas

```bash
python -m pip install -r requirements-test.txt
python -m pytest -q tests/test_lab_tenant_policy.py
python -m pytest -q tests/
python -m tools.foundation_doctor --require-production-ready
```

Las pruebas examinan dos tenants ficticios, tokens incorrectos o ausentes, hints de tenant cruzados, políticas deshabilitadas, restricciones por modelo y cuotas, denegación si hay PII detectada, rechazo de streaming/roles tool/extras, errores del detector, integridad de entrada, objetos congelados, configuración duplicada/incorrecta y envío **manual** de bytes sanitizados a un `httpx.MockTransport`. Se espera HTTP 503 permanente del proxy público.

**Resultados verificados:** [CI del PR #73](https://github.com/andres-olguin/DANREXO/actions/runs/51497546740): **677 pruebas aprobadas por versión** en Python 3.11, 3.13 y 3.14.4; [Foundation del PR](https://github.com/andres-olguin/DANREXO/actions/runs/51497546744) aprobado. [CI de `main` después del merge](https://github.com/andres-olguin/DANREXO/actions/runs/51497681118): **677 aprobadas por versión**; [Foundation de `main`](https://github.com/andres-olguin/DANREXO/actions/runs/51497681139) aprobado. No se efectuó un ensayo externo independiente, pentest ni validación productiva. Estos resultados prueban únicamente los escenarios cubiertos en laboratorio.

## Riesgos y límites que no cambian

- **No existe autenticación de producción.** Un token de laboratorio y una tabla local de hashes no prueban identidad empresarial, permisos, IAM, rate limiting o validez real de certificados/sesiones.
- **No es anti-bypass.** Otros consumidores del código pueden llamar directamente al constructor de payload sin pasar por `LabTenantAuthorizer`. No se introdujo un único punto obligado de ejecución ni se confirmó la seguridad de caminos alternativos.
- **No existe revocación durable:** se puede cambiar `enabled` en una nueva configuración del harness, pero no hay storage, invalidación de sesiones, distribución ni recuperación tras reinicio.
- **No se integró con `/proxy/v1/chat`, `/audit/` ni una pasarela HTTP externa.** Los endpoints siguen bloqueados (503). No tocar los trabajos del PR #68 de Benjamín.
- **No garantiza detección completa de PII.** Si una entidad no es reconocida por `redact()`, el módulo no la puede bloquear; la opción `block_detected_pii` se aplica solo a hallazgos del detector.
- **No hay observabilidad productiva, auditoría persistida, políticas firmadas, rotación de secretos, verificación por fuente de verdad, integraciones ni pruebas de concurrencia.**
- Los gates `SEC-001`…`SEC-008` siguen **OPEN** hasta auditoría y evidencia independiente.

## Siguiente cambio que sí reduce la brecha de producto

Construir en rama separada un **adaptador de transporte de prueba cuya única entrada sea un objeto autorizado por un guard confiable**, con análisis E2E de caminos alternativos (incluido `services/proxy.py`), registro sin payloads y verificación de denegaciones por una fuente de verdad separada. En paralelo, implementar la autenticación y el aislamiento real de tenants del issue #7 (no reutilizar SHA-256 plano ni tokens de este laboratorio), más el esquema durable de #8. El guard no debe poder omitirse con otro handler, helper o modelo.

**Decisión de release:** `main` sigue restringido a investigación y demostración sintética. Ningún componente de este hito concede autorización de producción o de uso de datos reales.
