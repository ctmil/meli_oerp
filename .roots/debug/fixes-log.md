# meli_oerp - Fixes Log

> Historial de correcciones implementadas.

## 26.747 (24-dic-2026) — el 410 Gone de ML no apagaba el multiget
- **Síntoma:** WARNING «multiget sin lista» y un pedido perdido por cada lote de 20 publicaciones.
- **Causa:** `_meli_items_is_deprecated` sólo buscaba `ResourceDeprecated`; ML ahora responde 410 con HTML de nginx (str sin SDK, dict
  con status 410 con SDK).
- **Fix:** 410 (dict) o título/encabezado «410 Gone» (str) = deprecado. **Prueba:** test_26747_items_get_410, incluye el cliente real sin SDK.

## 22 dic 2026 — 26.674: venta con nota de crédito en borrador, saldo perdido al anular una devolución y filtro distinto del cartel `[16.0]`
**Causa:** (1) `', '.join(drafts.mapped('name'))` con `name` vacío (False en 18+, «/» en 16/17); (2) el estado `cancelled` se evaluaba antes
que el saldo y no contaba como pendiente; (3) el indicador guardado no contaba la venta sin cancelar, el cartel sí; (4) `account.move` y
`mercadolibre.shipment` leídos sin sudo desde un perfil de depósito.
**Fix:** `_meli_cancel_return_report`, `_meli_cancel_is_pending`, `_meli_cancel_open_outs`, cartel con `compute_sudo`.
**Prueba:** test_26674_cancel_pendientes (13). Un caso nuevo de cartel se prueba siempre leyendo el cartel, no sólo el indicador.

---

## 26.641 (9-dic-2026) — GC de notificaciones: la query de candidatos no terminaba (cuadrática)
- **Síntoma:** autovacuum `_gc_meli_notifications` cortado a los 66 s en la query de candidatos (2 ERROR + worker kill -9 esperándola).
- **Causa:** `NOT EXISTS` correlacionado `s.resource = n.resource AND s.id <> n.id AND <vivo>` + `ORDER BY id LIMIT` ⇒ nested loop
  anti join con Index Scan por resource: con un resource ×22.308 visita 22k hermanas por cada fila. El índice de resource YA existía.
- **Fix:** `NOT EXISTS (SELECT 1 FROM (SELECT DISTINCT resource … vivos, resource NOT NULL) live WHERE live.resource = n.resource)` ⇒
  Hash Anti Join. Equivalencia: n candidato nunca es vivo ⇒ `s.id <> n.id` redundante; NOT EXISTS (no NOT IN) por resource NULL.
- **Mitigación si no se puede actualizar:** ICP `meli_oerp.notification_days = 0` desactiva el GC.

## 26.483 (4-dic-2026) — Shipping Seller Cost en 0 cuando el cobro MP no trae el cargo de envío
- **Síntoma:** margen de ventas ML sin el flete; `meli_shipping_seller_cost` = 0 con «Costo por envío −74.50» en ML.
- **Causa:** el seller cost salía sólo de `charges_details` del cobro MP. ML a veces no informa ahí el cargo, pero sí en
  `/shipments/{id}/costs` → `senders[].cost` (que `fetch_shipment` ya bajaba y no usaba). Medido en un cliente: cross_docking y
  Full; donde están los dos, coinciden.
- **Fix:** fallback a `senders[].cost` del vendedor si ninguna orden del envío trae cargo en el cobro; sin red nueva; no suma,
  no pisa > 0. Caso testigo (pack cross_docking, cobro sin cargo) ⇒ 74.50.
- **Reparación de datos:** re-sincronizar la venta con el mecanismo del módulo (orders_update_order → fetch_shipment), un
  caso verificado antes del lote.

## 26.479 (27-nov-2026) — multiget `GET /items?ids=` deprecado por ML
- **Síntoma:** un caso: el reporte diario y las lecturas por lote fallaban con `{'error': 'ResourceDeprecated', 'message':
  'Resource deprecated - client no longer allowed to consume this resource'}` (403). Medido: multiget 8/32 = 403, la misma
  publicación alterna 200/403, con y sin `attributes`; `GET /items/<id>` suelto 32/32 = 200.
- **Causa:** ML está dando de baja el multiget. Cada llamador hacía su propio `/items?ids=` y ante una respuesta que no era
  lista perdía el lote entero sin log por id (`get_all_items_from_ML` además hacía `extend()` del dict de error).
- **Fix:** `meli_items_get(meli, ids, attributes, extra, multiget)` en `models/meli_util.py` + `meli.util`.meli_items_get
  (lee `meli_oerp.items_multiget`; getter tolerante a Odoo 20 `get_str`). Multiget primero; lote no-lista o entrada con
  code≠200 (salvo 404) ⇒ `GET /items/<id>` con 2 reintentos ante 0/429/5xx; `ResourceDeprecated` ⇒ sin multiget 6 h en el
  proceso. Devuelve `[{code, body}]` alineada con los ids pedidos; ilegible ⇒ `{code, body:{error,message,status}}` + WARNING
  con el id. Path sin query y params en dict nuevo por llamada (el cliente SDK concatena `?` y borra el token del dict).
- **Tests:** `meli_26479` (7): deprecado devuelve todo en orden y 1 solo multiget; entrada con error se relee y 404 no;
  429 se reintenta e ilegible queda explícito; parámetro apaga multiget; ids repetidos/vacíos alineados; diagnóstico de
  stock y `filter_meli_ids` con multiget deprecado. Fakes de `meli_26341`/K01 aceptan `/items` + params. Bancos 16–20 verdes
  (17.0 suite completa meli_oerp+multiple 827/827); control 20.0 = sólo los 7 nuevos en rojo.

## 26.453 (25-nov-2026) — aviso «Orden cancelada por MercadoLibre» repetido en cada sync
- **Síntoma:** un caso (Odoo 19): el chatter de una venta cancelada en ML acumulaba el mismo «Orden cancelada por
  MercadoLibre. Motivo: …» en cada pasada de la sincronización.
- **Causa:** `confirm_ml` (y los crons de resync) llaman a `meli_cancel_with_detail` con meli_status='cancelled' sin
  mirar si la venta YA está en 'cancel'; `_meli_cancel_finish` paso 5 hacía `message_post(cancel_msg)` siempre que la
  venta quedara cancelada, sin marca. El paso 4 («No se pudo cancelar la orden automáticamente: <e>») igual, con el
  cron reintentando mientras la venta no cancele.
- **Fix:** paso 5 — si la venta se canceló EN ESTA PASADA se escribe (con marca `cancel-done-<id>`); si ya estaba
  cancelada, sólo si no está la marca ni el mismo texto sin marca (guarda de legado: ventas anteriores no reciben
  uno más). Paso 4 — marca `cancel-fail-<id>-<hash del error>` + guarda de legado. Sigue `message_post` directo con
  `order_message_type` (no pasa por notification_mode: visibilidad sin cambios).
- **Tests:** `meli_26453` (`tests/test_26453_cancelada_aviso_una_vez.py`, 6 tests: 3 syncs por `confirm_ml`, finish ×2,
  transición, legado sin marca, cancelada a mano, fallo ×2). Bancos 16–20: fix verde; control (origin + sólo el
  test) 5 de 6 en rojo (sin fix: 3 syncs ⇒ 3 avisos).

## 26.445 (24-nov-2026) — family_name 'None' en el título de ML
- **Síntoma:** un caso (Odoo 13): publicación nueva salió con título «None Celeste 3» y ML la pausó por infracción
  («El título y/o las fotos no coinciden con el producto»). En esa base, 416 plantillas / 426 variantes con 'None'.
- **Causa:** `product_meli_get_product` importaba `'meli_family_name': str(rjson['family_name'])` ⇒ un null de ML
  quedaba como el TEXTO 'None'. `_product_post` sólo rellenaba si era False/'' y el body lo mandaba tal cual; ML arma
  el título user_product = family_name + atributos.
- **Fix:** helper de módulo `meli_family_name_clean()` ('None'/'False'/vacío ⇒ False) en la importación, la
  preparación de la plantilla y todos los `body["family_name"|"title"]`. Migración `post-migrate` 16.0.26.445:
  `UPDATE ... SET meli_family_name = NULL WHERE btrim(meli_family_name) IN ('None','False')` en product_template y
  product_product (sólo valores exactos; idempotente; no llama a ML; ítems existentes no cambian — ML no acepta
  family_name en un PUT). Extra: `except:` sin nombre que hacía `_logger.info(e)` en el precio de la importación
  ⇒ UnboundLocalError abortaba toda la importación; ahora `except Exception as e`.
- **Tests:** `meli_26445` (`tests/test_26445_family_name_none.py`: helper, importación con fake ML, migración) en bancos
  16–20; 13.0 sin core local: `python3 tests/test_26445_family_name_none_sin_odoo.py` (sin Odoo).
- **No cubierto (14.0/15.0 congeladas):** mismo `str(rjson['family_name'])`. En 16–20 `_meli_set_product_price` lee
  `product_template.lst_price` (campo de variante) en la rama sin lista de precios: falla y deja el precio en 0.

## 26.444 (24-nov-2026) — MLM: factura al «Contacto de Facturación Predeterminado» aunque el comprador tenga RFC
- **Síntoma:** un caso (Odoo 19, MLM, cuenta con predeterminado MERCADO LIBRE FULL / XAXX010101000): compradores que cargaron
  RFC propio en ML quedaban facturados a XAXX/616 con el uso del comprador (G03/G01) ⇒ el PAC rechaza (CFDI40161).
- **Causa:** `partner_invoice_id = mercadolibre_invoice_partner_id or partner_invoice_id` (orders.py y pack en shipment.py)
  pisaba SIEMPRE el contacto fiscal que el import ya había armado; `_meli_mx_apply_cfdi` corría después sobre el predeterminado
  (bloqueado ⇒ no-op) y el comprador quedaba con 601 de default; el uso de ML sí entraba a la venta.
- **Fix:** `_meli_mx_invoice_partner` (MLM + RFC no genérico con forma SAT + venta sin facturas no canceladas ⇒ contacto del
  comprador; opción `mercadolibre_mx_invoice_partner_by_rfc`, default True, campo ausente = True); CFDI de ML al contacto del
  comprador; guarda `_meli_mx_public_usage_vals` (RFC genérico ⇒ uso S01, sin tocar cfdi_to_public); pack: mismo helper +
  `_meli_mx_pack_usage_vals`. Sólo `partner_invoice_id` (pagos de accounting usan `partner_invoice_id`).
- **Tests:** `tests/test_26444_cfdi_partner_rfc.py` (10, camino real por simulación + receptor CFDI de l10n_mx_edi): fix 0F en
  16/17/18/19 (enterprise l10n_mx_edi[_sale]) y 20 (community); control = receptor ('XAXX010101000','616','G03').
- **Pase:** columna nueva ⇒ `-u meli_oerp,meli_oerp_multiple`. Contactos viejos con 601: `mercadolibre_mx_cfdi_override_default`.

## 26.412 (16-nov-2026) — venta cancelada en ML: la variante volvía a la venta sin mercadería
- **Síntoma:** un caso (Odoo 13, multi-cuenta): una compradora canceló (`buyer_cancel_express`) y la variación volvió a
  estar a la venta con 1 unidad que no existía. ML repone sola la unidad al cancelar; Odoo no publicaba nada y el cron
  de stock tarda en volver a ese binding.
- **Causa:** la cancelación sólo cancelaba la venta. En 16-20 el `_action_cancel` de los movimientos sella y re-encola
  (cron), pero no hay forma de que el cliente diga «no la vuelvas a ofrecer hasta que la revise».
- **Fix:** `mercadolibre_cancel_stock_mode` (compañía y cuenta): `republish` (default) publica el stock de Odoo en un
  callback post-commit (cursor propio, tope 20; `models/meli_cancel_stock.py`); `hold` marca `product.product.meli_stock_hold`
  ⇒ `_meli_available_quantity` = 0 (también el override de meli_oerp_stock, que no llama super) hasta «Habilitar stock en
  ML». Disparo: paso 6 de `_meli_cancel_finish`, sólo en la transición. FULL y ventas >30 días no retienen. Nunca pausa.
  No usa `meli_update_stock_blocked`: bloquear deja en ML la unidad repuesta (no 0).
- **Tests:** `tests/test_26412_cancelada_stock.py` 6/6 en bancos Odoo 16/17/18/19 (19: -u sobre base con el suite);
  control con el orders.py de origin ⇒ 3 FAIL. 20.0: sin core local, diff idéntico a 19.0. 13.0: banco Odoo 13 6/6.
- **Pase:** campos nuevos ⇒ `-u meli_oerp,meli_oerp_stock,meli_oerp_multiple`.

## 26.403 (13-nov-2026) — modo de notificaciones de la compañía ignorado con multi-cuenta
- **Síntoma:** un caso (Odoo 19, meli_oerp 26.394 + meli_oerp_multiple): compañía en `mercadolibre_notification_mode =
  'important'` y en las 24 h siguientes las 1318 ventas ML nuevas siguieron recibiendo los 3 avisos de RUTINA (Monto
  correcto / Companias Coinciden OK / ML(stock): Almacen), uno por venta. Medido en la base: el modo estaba guardado.
- **Causa:** `meli_message_post` arrancaba con `mode='notification'` y sólo leía el modo si `config` tenía el campo.
  Con multiple, `_get_config` devuelve `connection_account.configuration` (`mercadolibre.configuration`), que NO lo
  tiene (vive sólo en res.company) ⇒ el modo de la compañía se ignoraba en silencio. Los tests de 26.394 pasaban
  `config=company` y no lo vieron.
- **Fix:** `models/versions.py:meli_notification_mode(record, config)` resuelve config (si tiene el campo) →
  `config.company_id` → `record.company_id` → `env.company`; `meli_message_post` lo usa. Es el único lector del modo
  en el suite (meli_oerp_stock delega en `meli_message_post`).
- **Test:** `tests/test_26403_modo_config_sin_campo.py` (tag `meli_26403`, 5; config = `mercadolibre.configuration.new`
  de la compañía, o un registro sin el campo si multiple no está). Control sin el fix: 3 FAIL (las 3 de rutina,
  incluido el camino real `_update_sale_order_shipping_info`).

## 26.402 (13-nov-2026) — con posición fiscal, el total de la venta no cuadraba con ML
- **Síntoma:** venta simulada en odoo19mint (Taza, 143.999 ARS): pedido 125.216,52 con «0% Exports»; chatter
  «Condition not met: meli_paid_amount and amount_total doesn't match … diff=18782.48» ⇒ queda en presupuesto.
- **Causa:** `ml_product_price_conversion` neteaba el unitario por los impuestos del PRODUCTO (15 %) y la línea
  quedaba con los MAPEADOS por la posición fiscal de la venta («Foreign Trade»: 15 % → 0 %). Mismo camino en el flete.
  Disparador en la demo: compañía con partner AR y país fiscal US (plan genérico) ⇒ todo comprador AR es «extranjero».
- **Fix:** `models/versions.py:meli_predict_line_taxes` reproduce el impuesto final de la línea (map de la FP +
  regla de `_meli_sync_line_taxes`: IVA de la publicación gana, mapeo vacío ⇒ vuelven los del producto; envío = sólo
  map) y `ml_product_price_conversion(taxes=…)` netea por ése. Llamadores: `_set_product_unit_price(sale_order,
  iva_name)` en orders.py y pack de shipment.py; flete en shipment.py. Sin posición fiscal: idéntico.
- **Test:** `tests/test_26402_neteo_posicion_fiscal.py` (tag `meli_26402_neteo_fp`, 6). Control con los llamadores
  viejos: «1000.0 != 1150.0». Verificado en odoo19mint 19.1.26.402: «ML 9000000000001101» total 143.999.

---

## 22 dic 2026 — 26.672: cancelación ML — devolución real en el cartel, seguimiento con la venta cancelada, salidas no hechas frenadas, devolución sin validar que sobrevive `[16.0]`
**Síntoma:** (1) el cartel pedía «Crear devolución» aunque existiera (miraba `origin_returned_move_id` sobre la salida); (2) al
cancelarse la venta el cartel desaparecía con mercadería o factura sin resolver; (3) con factura publicada la venta no se cancela
y sus salidas no hechas seguían reservadas y despachables; (4) con «Crear sin validar» la cascada del core cancelaba la devolución.
**Fix:** `_meli_cancel_return_report` / `_meli_cancel_invoice_report` / `meli_cancel_followup` + filtro; `_meli_cancel_stop_open_pickings`
en la rama «factura publicada sin resolver»; `meli_keep_pending_returns` en `_meli_action_cancel` + `stock_picking_keep_returns.py`.
**Prueba:** tests/test_26672_cancel_seguimiento.py (7) verdes en 16–20; control (origin + tests) 7/7 rojos. Instrumento de saldos
FULL antes/después: workspace `.roots/scripts/meli-p6/` (6/6).

---

## 13 nov 2026 — 26.400: modo SIMULACIÓN de ventas de ML (demo/test/soporte) `[16.0–20.0]`
**Pedido:** FCA vía MINT (e-learning video 06 «Importar una venta»): simular ventas con JSON de ventas reales, manejado por OCAPI. Plan: `.roots/tasks/PLAN-2026-11-13-meli-modo-simulacion-ordenes.md` (workspace).
**Diseño:** `models/meli_sim_client.py` — `MeliSimClient` (interfaz de MeliApiNoSDK: GET desde el bundle, POST/PUT/DELETE/upload ⇒ no salen, 403 «meli_simulation» + `blocked`; ruta faltante ⇒ `{}` + `missing`; `fallback_real_reads` sólo GET). Activo en un **thread-local** ⇒ `meli.util.get_new_instance` (base y multiple) devuelve el simulado (el import crea clientes nuevos en ~200 lugares). Guarda perezosa en `requests.adapters.HTTPAdapter.send` y `urllib3 HTTPConnectionPool.urlopen`, sólo en el hilo que simula y sólo hosts ML/MP: MercadoPago (`requests.get` directo) sale del bundle. `models/meli_sim.py`: interruptor `res.company.meli_simulation_enabled` (default False, group_system), `mercadolibre.orders.meli_simulated/meli_sim_bundle/meli_sim_log`, `sale.order.meli_simulated`, entrada `meli_simulate_order(bundle, config)`, re-sync de simuladas desde su bundle (`orders_update_order`, `update_order_status`, dominio de `orders_resync_status`), asistente `mercadolibre.orders.simulate`. Rehúsa: interruptor apagado, no-admin, `order_id` de una orden REAL.
**Prueba:** `tests/test_meli_simulacion.py` (tag `meli_simulacion`, 7) + multiple 3: «sin red» medido con patch de `socket`. Banco 16/17/18/19/20 10/10; suite completa 19 fix vs ctl: mismo único error preexistente (k02 test_03, ruta de migración del banco).
**Ojo tests Odoo 17+:** el framework bloquea `requests.Session.send` ARRIBA de la guarda ⇒ los tests redefinen `_request_handler` para bajar al adapter.

---

## 10 nov 2026 — 26.394: avisos de envío repetidos en el chatter (#696, 535) `[16.0]`
**Síntoma:** cada sincronización de la venta dejaba «Sin servicio de envio o carrier.» en el chatter; «Companias Coinciden OK…» iba por `message_post` directo (ignoraba `mercadolibre_notification_mode`), salía aunque las compañías no coincidieran y su guarda recorría el chatter entero.
**Fix:** ambos por `meli_message_post(once_key=…, legacy_text=…)`. Nuevo kwarg `legacy_text` + helper `meli_message_text_posted` (versions.py): ventas viejas con el texto sin marca no reabren la ronda. El «Monto correcto…» ya era una-vez desde 26.171.
**Medido en prod 535 (10-nov, 7 días):** ahí los avisos YA salían una vez por venta (max 1/venta); el problema es el VOLUMEN (~3 de rutina por venta + 2 por orden ML) con modo `notification`, y `none` apagaría también los «⚠️ ACCIÓN REQUERIDA». ⇒ modo nuevo **`important`**: `meli_message_post(routine=True)` ⇒ log; lo demás ⇒ nota interna. Rutina: Coinciden OK, Monto correcto, Pack Order dont create, Sale order created / (pack), ML(stock) Almacen. Default sin cambio.
**Prueba:** tests/test_26394_chatter_once.py (camino real `_update_sale_order_shipping_info` ×3 ⇒ 1 aviso; modo none ⇒ 0; legado; modo important ⇒ rutina 0 y lo accionable como nota). Control sin fix (19.0): 1F+3E (antes de agregar los 3 de important).

---

## 10 nov 2026 — 26.393: niveles ML en inglés en es_AR/es_* `[16.0]`
**Síntoma:** «MercadoLibre Sale Reader» / «MercadoLibre Sale Manager» sin traducción en `es_AR.po` y sin `es.po` ⇒ el selector mezclaba inglés y castellano.
**Fix:** Entradas en `es_AR.po` + `es.po` mínimo nuevo: «Lector de MercadoLibre» / «Encargado de MercadoLibre».
**Prueba:** test_03 de meli_oerp_multiple/tests/test_26393_token_enmascarado.py (es_AR y es_MX).

---

## 10 nov 2026 — 26.392: grupos ML con categoría/privilegio propio, Tax Included visible, Redirect sugerida https `[16.0]`
**Síntoma:** (pedido MINT e-learning) los grupos `group_mercadolibre_reader` / `group_mercadolibre_manager` estaban en `base.module_category_sales_sales` sin cadena de implied ⇒ el core 16-18 (`get_groups_by_application.linearize`) pasaba TODA la categoría Ventas a casillas, que van en el bloque `groups=base.group_no_one` del form de usuario: Ventas y ML sólo en modo dev. `mercadolibre_tax_included` con `groups=base.group_no_one` en `views/company_view.xml`. `_meli_suggested_redirect_uri` devolvía `http://…/meli_login` si `web.base.url` es http (ML exige https).
**Fix:** categoría `module_category_mercadolibre` «Mercado Libre» (parent `base.module_category_sales`) ⇒ selector. Lector < Encargado (`group_mercadolibre_manager` implica reader); multiple agrega el nivel Administrador. Tax Included → `base.group_system`. Helper `_meli_https_url` (http + host no local ⇒ https; no toca `web.base.url`).
**Prueba:** `tests/test_26392_grupos_categoria.py` (meli_26392). Banco 16–20 control (origin 26.391) rojo, fix verde; upgrade origin→rama con usuarios existentes: asignaciones conservadas, sólo se suman los implicados.

## 10 nov 2026 — 26.391: orden ML pagada con unit_price / total_amount / paid_amount nulos `[16.0]`
**Síntoma:** ML devolvió una orden PAGADA con `total_amount`, `paid_amount` y `order_items[0].unit_price` = null (el pago en `payments[]` sí traía `transaction_amount` aprobado). `_set_product_unit_price` hacía `float(Item['unit_price'])` ⇒ `TypeError` ⇒ `orders_query_iterate > Error actualizando ORDEN` ⇒ venta draft, total 0, sin líneas; cada reimport repetía. El motivo de `meli_confirm_ready` decía "producto no encontrado (SKU sin vincular)" aunque el SKU matcheaba.
**Fix:** `mercadolibre.orders._meli_fill_missing_amounts` (antes de `prepare_ml_order_vals`): un solo ítem sin precio + pago aprobado de ESA orden ⇒ unit_price = Σtransaction_amount / qty (sin volver a restar el descuento del vendedor: el pago ya es neto); varios ítems sin precio ⇒ NO se reparte, marca `_meli_unit_price_missing` ⇒ línea a 0 + aviso `once_key` en el chatter; total/paid nulos ⇒ desde ítems/pagos. `_set_product_unit_price` tolera None (precio 0, nunca negativo). `sale.order._meli_items_without_price` / `_meli_no_lines_reason`: `meli_confirm_ready` distingue "ML no informó el precio" / "SKU sin vincular" / "ML no informó los ítems", y no confirma con líneas sin precio de ML.
**Prueba:** `tests/test_26391_unit_price_nulo.py` (meli_26391), sin red. Control en origin sin el fix: 1F+6E/7 (5 E = el mismo `TypeError float(None)` de producción); con el fix 0/7.

## 9 nov 2026 — 26.389: match por barcode GTIN normalizado + reintento de órdenes sin items (deuda 515 Natural Dry, #442) `[16.0]`
**Síntoma:** (1) SKU de ML `07502300970043` (GTIN-14) y barcode en Odoo `7502300970043` (EAN-13) ⇒ línea sin producto (515: 191 líneas medidas el 21-ago). El respaldo SKU→barcode de 2022 era igualdad exacta, y con `meli_oerp_multiple` ni corría (redefine `search_meli_product` sin barcode, `#TODO: 3RD attempt using barcode`). (2) `mercadolibre.orders` sin `order_items` no las reintentaba nadie (515: 257 de 270 con write_date = create_date).
**Fix:** `models/gtin.py` (puro: `meli_gtin_keys`, `meli_item_gtins`, `meli_gtin_same`) + `models/meli_gtin.py`: `product.product._meli_search_by_barcode_gtin` (único o nada); `search_meli_product` base: fallback normalizado tras el exacto; `orders_update_order_json`: 3er intento = SKU como barcode y GTIN del aviso (variación vendida o aviso). Campo `mercadolibre.orders.meli_items_retry_count` + `_meli_retry_orders_without_items` (5 por corrida, tope 5 intentos, commit por orden, rollback sólo de la que falla), enganchado en `res.company.cron_meli_orders` y en el cron por cuenta de multiple (paso 2b).
**Prueba:** `tests/test_26389_515_barcode_gtin_y_reintento.py` (meli_26389_515), sin red. Control en origin sin el fix: 2F+4E/7 (stack) en 16–20; con el fix 0/7.

## 9 nov 2026 — 26.387: la regla % de la tarifa no rebaja la línea de ML (#525 ROEN, SO 8152/7578) `[16.0]`
**Síntoma:** tarifa de ML con regla `percentage 15` para un producto ⇒ `_compute_discount` volcaba 15 % a la línea creada con el precio de ML ⇒ venta 15 % por debajo de lo cobrado (700,11 vs 823,65) ⇒ "Condition not met" ⇒ venta en presupuesto. Re-sincronizar no lo corregía.
**Fix:** `sale.order.line._meli_ml_line_create_vals` (create de la línea ML en `orders.py` y del pack en `shipment.py`): `discount 0.0` si no viene en los vals; el cupón de ML (modo product_discount) lo imputa después su bloque. `_meli_write_ml_line`: si el write (product/qty/uom) recomputó `discount` desde la tarifa, se restituye el previo (0, cupón o manual).
**Prueba:** `tests/test_26387_525_ml_line_discount.py` (meli_26387_525), sin red. Control en origin sin el fix: 3F/5 (test_1 nace con 15, test_2 re-sync, test_4 manual) en 16–20; con el fix 0F/0E.

## 9 nov 2026 — 26.386: #595 línea de carrito + tope del descuento al cupón (opt-in) — port de prod Shoppy 502 `[16.0]`
**Síntoma:** prod 502 (26.239) tiene 3fb82c5a (F5b + #595) y el source no: instalar el source se lo sacaba. Guard viejo del carrito `amount_total < paid - (descuento or cupón)` dejaba afuera, sin aviso, el último ítem más barato que el cupón (ML 2000014963729457).
**Fix:** `models/meli_prorate.py` (puro): `pack_line_fits` (la línea entra si cabe en lo PAGADO; sub-orden cancelada por ML no suma línea; si no entra, chatter con once_key) y `bounded_order_discount`. Tope al cupón = parámetro opt-in `meli_oerp.seller_discount_cap_coupon[.company_<id>]` aplicado en `_meli_apply_seller_coupon_mode` (donde se escribe `discount_seller_amount`: línea, pack y venta usan el mismo valor). El prorrateo de 3fb82c5a NO se trae: lo cubren 26.229/26.249/26.318.
**Prueba:** `tests/test_26386_carrito_595.py` (meli_f5b, meli_26386). Odoo 16: control origin 1E (setUpClass) / fix 0F. Suites 26367/26354/26278/26306/f5b/524/K15 verdes en 16–19; 20: 1E preexistente de test_26278 (`ICP.set_param` no existe en Odoo 20, también en origin).

## 9 nov 2026 — 26.385: credenciales ML visibles sin modo desarrollador + Vendedor Id desde el login `[16.0]`

**Archivos:** `views/company_view.xml`, `models/company.py` (`mercadolibre_redirect_uri_suggested`,
`_meli_suggested_redirect_uri`, `_meli_store_login`, `meli_login`), `controllers/main.py` (`/meli_login`),
`models/meli_util.py` (`get_url_meli_login`).
**Origen:** @MINT (video de capacitación 02 «instalar y conectar»), medido en pantalla en odoo19mint como admin sin
modo dev: la pestaña MercadoLibre de la compañía mostraba la Clave Secreta pero no App Id / Redirect Uri / Vendedor Id
(`groups="base.group_no_one"`). Y el login de la versión Base **nunca completaba `mercadolibre_seller_id`**: con él
vacío `get_new_instance` queda en «necesita login» ⇒ sin modo dev no se podía quedar conectado.
**Fix:** los 3 campos pasan a `base.group_system` (como la Clave Secreta). «Redirect Uri sugerida» no almacenada
(`<url base de la compañía>/meli_login`, visible sólo si la Redirect Uri está vacía); `meli_login` la completa si está
vacía (nunca pisa). El controller guarda vía `_meli_store_login`: Vendedor Id = `user_id` de `/oauth/token` (o sufijo
numérico del token) **sólo si está vacío**; si difiere, warning y no se pisa. `get_url_meli_login`: `company` sin
definir (UnboundLocalError latente, 0 callers). `res_config_settings.xml` sigue comentado (no se reactiva).
**Tests:** `tests/test_26385_credenciales_visibles.py` (tag `meli_26385`) — rojo sobre origin 26.384, verde en 26.385.

---

## 5 nov 2026 — 26.379: tope de espera del envío desconocido 6 h → 1 h por default `[16.0]`

**Archivos:** `models/orders.py` (`MELI_WAIT_SHIPMENT_DEFAULT_HOURS`).
**Origen:** 420 #707 — el cliente pidió bajar el tope: 6 h en presupuesto atrasan la entrega y afectan la reputación.
**Fix:** default 6.0 → 1.0. El ICP `meli_oerp.confirm_wait_shipment_hours` manda si existe (get_param con default).
**Tests:** meli_oerp_sale_order_type `tests/test_420_707_tope_1h.py` (L 90 min confirma · M 30 min espera · N ICP=6 manda).

---

## 5 nov 2026 — 26.377: confirm_ml espera el envío cuando su tipo logístico es desconocido `[16.0]`

**Archivos:** `models/orders.py` (`meli_confirm_wait_shipment`, llamada en `confirm_ml` después de `meli_confirm_ready`).
**Origen:** 420 #707 (duda del dev del cliente): con `meli_shipping_id` y `meli_shipment_logistic_type` vacío (falló
fetch_shipment en el alta; un envío leído siempre deja `logistic_type or mode`) `is_meli_order_fulfillment()` daba False
⇒ confirmación con la regla NO FULL ⇒ una FULL reservaba stock propio y `_meli_sot_fix_provisional_type`
(meli_oerp_sale_order_type) ya no podía corregir el tipo porque la venta estaba confirmada.
**Fix:** draft/sent + shipping.id + sin tipo ⇒ `{'error'}` + nota única (once_key `wait-shipment-<id>`); tope
`meli_oerp.confirm_wait_shipment_hours` (default 6 h desde create_date; 0 = sin espera) ⇒ confirma NO FULL + aviso
(once_key `wait-shipment-limit-<id>`). Sin llamadas de red nuevas (Shoppy 502: nada de red dentro de la transacción).
**Re-intento:** lo hace la próxima actualización de la orden (notificación de ML / cron de órdenes), que vuelve a leer el envío.
**Tests:** meli_oerp_sale_order_type `tests/test_420_707_guarda_envio.py` (A-F, camino real con meli_oerp_multiple y cuenta enlazada).

---

## 4 nov 2026 — venta cancelada en ML que sigue en sale/done: la reparación de entregas le re-creaba el albarán [157 Hito Fusion, Smarttrack #5121] (v16.0.26.374)
**Síntoma (reportado por Hito, partner, con módulo puente propio `meli_cancel_guard`):** órdenes que ML canceló vuelven a tener albarán listo para despachar.
**Causa:** cuando la cancelación de ML no se puede aplicar en Odoo (`_meli_action_cancel` "NO quedó cancelada"; banner `meli_cancel_pending_banner`), la venta queda `state=sale` con `meli_status=cancelled` y, si la entrega se canceló/borró, con `stock.move` huérfanos (`picking_id` NULL). `meli_repair_missing_pickings` sólo salteaba por `state` de Odoo y la auto-reparación de `meli_oerp_update` (`state in sale/done and not picking_ids`) la disparaba en cada actualización ⇒ `_assign_picking()` re-creaba el albarán. (`confirm_ml` ya cortaba antes para canceladas.)
**Fix:** guarda `so.meli_status == 'cancelled'` DENTRO de los dos métodos del source (no override): repair saltea con log y aviso "La venta está cancelada en MercadoLibre: no se re-crea la entrega. Procesá la cancelación."; la auto-reparación no corre. Pack con órdenes canceladas sólo en parte: `meli_status` no pasa a `cancelled` ⇒ se repara como antes. `pending_cancel` no se incluye (sin uso operativo en el source). La pieza 3 de Hito (`cron_batch_update_marked_orders` en `sale.order`) NO se trae: el cron vive en `mercadolibre.orders` (multiple) y filtrar canceladas impediría sincronizar la cancelación.
**Prueba:** `tests/test_157_cancel_guard_repair.py` (tag `meli_157_cancel_guard`, 5: repair, auto-repair de `meli_oerp_update`, lote mixto + 2 controles con venta pagada). Banco 16/17/18/19/20: control origin 3 rojos/5 (los 3 del caso), fix 5/5; suite completa `meli_oerp` fix vs origin: mismo conjunto de fallas preexistentes (campos de accounting ausentes en el banco), 0 regresiones.
**Para Hito:** al próximo sync pueden desinstalar `meli_cancel_guard` (su override de `meli_oerp_update` reemplaza sin `super()` y taparía cambios futuros del método).

## 4 nov 2026 — armonización Matices 462 en 16.0 (B2, port de 18.0) (v16.0.26.373)
**Qué:** lo que corría sólo en Matices (`ctmil/olpagroup` main `f6156db`) entra al source 18.0. ESTUDIO `.roots/docs/ESTUDIO-2026-11-04-matices-publicar-campaign.md` (P1–P3).
- P1 (`30de2f8`): `_set_product_unit_price` agrega `technical_price_unit = -1` si el campo existe (Odoo 18 lo usa para decidir si recalcula `price_unit` en writes de product_id/qty/uom; SO 6212 de Olpa 133.881→183.912). `orders_update_order` y el pack de `shipment` no reescriben `pricelist_id` con el MISMO valor (un compute con `@api.depends('order_id.pricelist_id')` recalculaba las líneas).
- P2 (`b53781b`): los 2 UPDATE del diagnóstico de stock (`meli_last_status`, `meli_available_quantity`) en `cr.savepoint(flush=False)`: un 40001 contra el cron de stock abortaba la transacción y `cron_meli_stock_diagnostic` descartaba la corrida (Olpa 2-nov: 3 de 5).
- P3 (`5c6394e`, parte meli_oerp): pausada con tag `bundle` ⇒ skip de la reactivación.
**Prueba:** `tests/test_26371_462_matices.py` (tag `meli_b462`): T4 precio, T5 savepoint. origin/18.0 + test: ROJO 2/2; rama: verde. Suites 3 módulos banco 18: 661/661.
**Port 16.0:** banco 16 rojo 7/10 (T4 skip, T10×2 verdes), suites 622/0/0 (control 556/0/0).
**16.0:** sin `technical_price_unit` en el core ⇒ esa parte de P1 no actúa (guarda `_fields`) y T4 se salta; el no-reescribir `pricelist_id` sí aplica.

## 2 nov 2026 — comisión del pago en 0 cuando MP informa `meli_fee` [430 Aztec Medic, OFF 720] (v16.0.26.361)
**Causa:** bloque payments de la ingesta: con charges_details se pone fee_amount=0 y sólo se suman cargos fee con nombre meli_percentage_fee/flat_fee/financing_add_on_fee; MP informa ahora `meli_fee` (deferred-charges/fees-api) ⇒ comisión 0 aunque fee_details application_fee=300.3.
**Fix:** si ningún cargo de nombre conocido aportó comisión, `meli_payment_commission_from_json` (versions.py): fee_details application_fee collector; si no, cargos type=fee from collector sin financing_fee. Con nombres conocidos no cambia nada. Test en meli_oerp_accounting (TestComisionDesdeJson26361).

## 2 nov 2026 — cancelación de ML con factura publicada: actividad SIEMPRE [153 BA Vending, pack_splitted] (v16.0.26.354)
**Síntoma:** ML canceló 3 órdenes con `internal / pack_splitted / meli` y las re-creó (mismo comprador, ítem MLA2512253164, 68.890): 2000019270134014→2000019281411680, 2000019276075288→2000019289037380, 2000019281735806→2000019289046854. Las originales tenían factura publicada (CAE); la venta original quedó abierta (por diseño, 26.171) con aviso SÓLO en el chatter y la gemela se facturó encima.
**Causa:** `_meli_cancel_pack_splitted_legacy` creaba la actividad sólo con `meli_oerp.cancel_reason_policy=by_reason` (BA no lo tiene). Lo mismo en el legacy genérico (factura que no vuelve a borrador) y en `por_estado_ml` (INV_MANUAL / paso 5): sólo chatter.
**Fix:** `_meli_cancel_review_posted_invoices`: con factura publicada sin revertir ⇒ actividad 'Revisar cancelación de MercadoLibre' (una por venta, nombra factura y gemela), independiente de la política. pack_splitted: texto "NC sobre esta factura y facturar la gemela, o conservarla y no facturar la gemela". Nunca NC automática. Sin factura ni salida: se cancela como antes. Si la venta está marcada `meli_cancel_fiscal_review` (MX) no se duplica la actividad. La guarda que impide facturar la gemela está en meli_oerp_accounting 26.354.
**No cubre (sólo chatter, sin factura en juego o retención deliberada):** `_meli_cancel_hold_by_cutoff`, `_meli_cancel_hold_partial_pack`, `_meli_cancel_hold_delivered_or_paid`.
**Prueba:** `tests/test_26354_cancel_actividad_factura.py` (tag meli_26354, 3; los 3 casos reales sin política). Banco 16/17/18/19/20 verde (+ regresión TestCancelPorMotivo); control sin fix (19): 2/3 rojos. 20.0: `test_26278...test_politica_apagada_mediacion_cubierta_queda_retenida_26335` falla por `ICP.set_param` inexistente en Odoo 20 (preexistente, ajeno).

## 30 oct 2026 — flete del envío: sólo lo que COBRA el vendedor · descuento del vendedor configurable por cliente [caso-K22 535 / caso-K02 158 / caso-K13 431] (v16.0.26.342)
**Síntoma (caso-K22, tras el pase a 26.335):** SO 181677 = 188 + 53 de envío con la orden ML cobrada en 188 (pago con shipping 0); SO 181678 y 181690
quedaron por debajo de lo cobrado por MercadoPago (436,99 → 403,59; 589,27 → 550,97) por el cupón del vendedor restado (26.330). caso-K02: packs con
flete cobrado sin línea de envío (corre 26.313).
**Causa flete:** con `use_payment_shipping_amount=True` el flete sale de `shipping_receiver_cost`, cuyo único escritor es `_meli_pack_receiver_cost`
(26.319): suma los pagos MP `marketplace_shipment` del envío que devuelve `/v1/payments/search` con el token del vendedor. Ese search trae los pagos
en los que el usuario PARTICIPA, y el filtro no miraba quién pagaba ni quién cobraba. `cost_details` del vendedor NO discrimina (medido 27-oct:
aparece también con el flete dentro del pago) — no se usa.
**Fix flete:** `seller_collected_shipping(search, ship_id, seller_id)` cuenta sólo los pagos COBRADOS por el vendedor: descarta `payer.id == vendedor`
y `collector_id != vendedor` (cuando vienen). Vendedor = `sender_id` del envío (o `mercadolibre_seller_id`). Sin vendedor, el criterio de 26.319.
Criterio único para 535 y 158: la línea de envío va sólo si el comprador pagó el flete (en el pago de la orden o en un pago aparte cobrado por el
vendedor) y por ese monto. caso-K02 ya lo tiene desde 26.319 (le falta el pase).
**Causa cupón:** en un carrito ML manda `coupon: null` y `payments[].coupon_amount: 0` en caso-K13 Y en caso-K22: el pago trae los ítems enteros. No
hay dato que separe los dos; es cómo concilia cada cliente (caso-K13 #547: ítems − cupón; caso-K22: lo cobrado por MP).
**Fix cupón:** parámetro de sistema `meli_oerp.seller_coupon_mode` (toda la base) / `meli_oerp.seller_coupon_mode.company_<id>` (por compañía):
`discount` (default = 26.229..26.341, sin cambios para nadie) | `collected` (el descuento del vendedor no se resta: venta = cobrado). Se aplica tras
`_fetch_order_discounts` (`_meli_apply_seller_coupon_mode`) y en `_meli_pack_seller_discount` (aunque haya quedado guardado). Una venta confirmada no
se reescribe (guarda #caso-K11 de siempre): las ya entradas se reparan con resync tras setear el parámetro, un caso primero.
**Prueba:** `tests/test_receiver_cost_pure.py::TestFleteCobradoPorElVendedor` (6; /costs real de 181677, pagos sintéticos etiquetados para las dos
lecturas; pagos reales caso-K02/K21 siguen contando; A/B caso-K02 26.313=0 vs 26.319+=102.089). Control origin 26.341: 3 rojos (53 != 0); fix verde.
`tests/test_26342_cupon_modo.py` (tag meli_26342, 6; payloads reales 181678/181690 en los dos modos + resolución del parámetro).
**Activar en un cliente que concilia contra lo cobrado:** Ajustes › Técnico › Parámetros del sistema: `meli_oerp.seller_coupon_mode` = `collected`.

## 29 oct 2026 — Meli Stock Diagnostic con presupuesto por corrida (26.190 re-portado sobre #caso-K12) + venta ML sin producto visible [#598 OrgVit 475] (v16.0.26.341)
**Síntoma:** el cron "Meli Stock Diagnostic" (reactiva pausadas con stock) terminaba "Interrumpido" 144 veces por día desde el
12-ago y Odoo lo desactivó solo el 30-ago (475). Las pausadas con stock no volvían solas. Las ventas ML sin producto quedaban en
presupuesto con un aviso en el chatter que nadie veía.
**Causa:** `meli_stock_diagnostic` hacía un GET a ML por candidato, sin límite, todo en UNA transacción (`MeliCommit` sólo hace
flush): al morir el worker se perdía todo, incluido lo que F3 persiste, y la corrida siguiente volvía a morir.
**Fix (26.190 de oct-6, que nunca se landeó, re-escrito SOBRE el código actual — no revierte #caso-K12/26.257):**
multiget `/items?ids=` de a 20 (`_meli_diag_multiget`, pide también `sub_status` y `variations`, que usan la verificación de stock
publicable y la relectura post-activación de K12), tope de ítems `meli_stock_diag_max_items` (def 100) y de segundos
`meli_stock_diag_time_budget` (def 45), cursor `meli_stock_diag_cursor.<company>.<seller>` que retoma y da la vuelta, commit por
lote con `commit_batches=True` (lo pasa el cron dedicado de meli_oerp_multiple; en tests nunca: `thread.testing` en 16-18,
`odoo.modules.module.current_test` en 19+). Devuelve `items_processed`/`items_deferred`; el chatter muestra "Pendientes para la
próxima corrida". Venta ML sin producto: actividad "Por hacer" al vendedor ML (una por ítem, mismo dedupe que el chatter) + filtro
"ML: producto no encontrado" en Presupuestos. Sin campos nuevos ni migración (sólo vista: requiere `-u`).
**Prueba:** `tests/test_26341_stock_diag_presupuesto.py` (tag meli_26341): tope 20 ⇒ 1 multiget/0 GET sueltos, cursor y retoma,
vuelta al principio, corrida completa limpia cursor, rechazo por ítem = api_error, tope de segundos, commit por lote [1,2,3,3] y
0 commits sin commit_batches, actividad única + filtro. Control origin (26.339) 8 rojos; fix verde. `test_k01_stock_diag_full`
(K12) adaptado a multiget y verde en ambos.
**Activar en un cliente:** el cron es `noupdate`: si Odoo lo desactivó, reactivarlo a mano después del `-u`.

## 29 oct 2026 — el GC de notificaciones (#696) chocaba con el cron de órdenes: SerializationFailure en el DELETE [staging 393 PetMarkt 19.0] (v16.0.26.338)
**Síntoma:** staging 393 (19.0, 20c563b9) 11:59:01Z: `SerializationFailure` en `_gc_meli_notifications` (autovacuum) mientras el cron 177 «Meli Process Order Notifications» (meli_oerp_multiple `cron_order_notifications`) marcaba `older_notis.state='SUCCESS'`. En prod el que pierde (o espera) puede ser el cron de ventas.
**Causa:** el GC de 26.335 hacía `search()` ORM sin tope + `unlink()` por lotes de 1000: el DELETE espera cualquier fila tomada `FOR UPDATE` por otro proceso (sin timeout) y, en REPEATABLE READ, revienta con una fila actualizada después de su snapshot. Además borraba FAILED orders_v2 que el cron todavía reintenta (<24 intentos).
**Fix:** candidatos por SQL plano con tope (`_GC_MAX_BATCHES × _GC_BATCH_SIZE` = 20×500); `_gc_meli_delete_chunk`: `SELECT … FOR UPDATE OF n SKIP LOCKED` re-chequeando las condiciones + `DELETE` en savepoint propio; si el lote choca (`LockNotAvailable`/`SerializationFailure`/`DeadlockDetected`) se reintenta fila a fila y lo que choca se saltea; `set_config('lock_timeout','2s', local)` restaurado al final; `log_exceptions=False` (no ensucia el log). Excluye el working set del cron 177: FAILED orders_v2 con `attempts < 24`, resource con hermanas RECEIVED/PROCESSING/FAILED reintentable, y `write_date` < 24 h. Sin commits (los hace el autovacuum). Firma: `_gc_meli_notifications(batch_size=None, max_batches=None)`.
**Prueba:** `tests/test_gc_notificaciones_lock.py` (tag `meli_gc_lock`, conexiones reales aparte): B tiene una fila `FOR UPDATE`, D commitea un UPDATE post-snapshot, el GC corre en C con `statement_timeout` 8 s. Control origin 26.337: «canceling statement due to statement timeout» (esperó 8 s) + working set borrado ⇒ ROJO; fix: termina en ms, saltea las 2 y borra el resto ⇒ VERDE 16·17·18·19·20. `test_696_retencion_notificaciones` adaptado (write_date viejo; FAILED reintentable se conserva).
**Corte operativo hasta tener 26.338 instalado:** `meli_oerp.notification_days=0` apaga el GC.

## 29 oct 2026 — el contacto de facturación mezclaba la dirección: estado del ENVÍO + calle/ciudad/CP de FACTURACIÓN [hallazgo de 535 #696] (v16.0.26.335)
**Síntoma:** contacto de facturación (y el principal cuando hace de facturación: estrategia B / sin hijo) con calle, ciudad y CP de `billing_info` y el estado de la dirección de envío ⇒ domicilio fiscal inexistente (CFDI MX, provincia AR).
**Causa:** `models/orders.py::state()` devuelve el estado del `Receiver` apenas matchea su código, sin mirar `billing_info.STATE_NAME`; `street()`/`city()`/`zip_code()` sí priorizan billing. Usado así en `meli_buyer_fields` (alta del principal), BILLING_SPLIT (dirección del hijo de facturación) y `parent_update`. Además `STATE_NAME=''` (v2 normalizado) hacía `name ilike ''` ⇒ primer estado del país.
**Fix:** `_meli_billing_address_vals` (todo de billing_info; estado por código/nombre de billing → `res.city` por CP → mismo CP que el envío → letra del CPA (AR) → `res.city` por ciudad con estado único → vacío; sin claves vacías: un dato ausente no borra lo guardado) y `_meli_partner_address_vals` (billing entero, o envío entero si billing no trae dirección). `_meli_state_by_code_or_name`: código exacto (`MX-YUC`/`YUC`/`CMX`), nunca con valor vacío.
**Prueba:** `tests/test_billing_address_misma_fuente.py` (tag `meli_billing_addr`, forma real de billing-info v2 MLM de 535): billing completo (Modo 3 y forzado al principal), billing sin estado (CP distinto ⇒ vacío; mismo CP ⇒ estado deducido), sin dirección de facturación ⇒ envío entero. Fix 6/6 verde 16-20; control origin 3 FAIL + 1 ERROR.
**Nota:** un contacto de facturación YA existente con un estado mal tomado sólo se corrige si billing trae (o permite deducir) el estado; si no, no se vacía (criterio #696). `fix_locals` (BR `city_id` / CO `cities`) no se tocó.

## 29 oct 2026 — el import de ventas reescribía el contacto de entrega en cada resync (CP vacío ↔ CP del JSON) [#696 T3LC 535] (v16.0.26.335)
**Síntoma:** 535: 62.022 trackings `res.partner` `contact_address_inline` en oct-2026 (chatter de contactos).
**Causa:** `models/orders.py::orders_update_order_json` armaba el `Receiver` desde el `mercadolibre.shipment` guardado SIN `zip_code` ⇒ `models/shipment.py::partner_delivery_id` escribía el contacto de entrega con CP vacío; en la misma vuelta el camino de packs (`fetch_shipment`) lo reescribía con el CP del JSON. Con `MeliCommit` entre ambos, cada alternancia = 1 tracking. Además `partner_delivery_id` comparaba `!=` crudo (ids vs records) y `property_product_pricelist` se asignaba en cada import.
**Fix:** `_meli_receiver_from_shipment` (lleva `zip_code`, street_name/number); `shipment._meli_delivery_vals_to_write`: sólo lo que difiere (`_meli_partner_vals_changed`, de 26.228) y un vacío no pisa lo guardado; pricelist sólo si cambia.
**Prueba:** `tests/test_696_contacto_sin_writes_redundantes.py` (tag `meli_696_partner`): 2º import idéntico = 0 writes y 0 `mail.tracking.value`. Control sobre origin: 8 writes en 2 vueltas + trackings, CP borrado.

## 28 oct 2026 — cambios de producto de ML (orden con tag `change`): el devuelto nunca reingresaba [525 #701] (v26.332)
**Síntoma:** ROEN (MLM): de 10 órdenes `change`, la venta de reemplazo entraba como otra venta y la original se cancelaba con su salida hecha y sin devolución (FULL); el artículo devuelto no reingresaba.
**Modelo de ML (medido, GET read-only):** el cambio cuelga de un reclamo (`/post-purchase/v1/claims/{id}/changes`: `type` replace|change, `new_orders_ids`, `return.id`, `status`). ML crea una ORDEN NUEVA (tag `change`, pack/shipment nuevos) sin referencia al original (`related_orders`=None) + un return (`/v2/claims/{id}/returns`). Plata: cambio exitoso ⇒ ML cancela y reembolsa la ORIGINAL y cobra la nueva; vencido ⇒ al revés. Por eso la orden `change` se sigue importando con precio (no hay duplicado de plata).
**Fix:** `models/change.py`: vínculo comprador → `claims/search?player_role=complainant&player_user_id=` → `/changes`; estado `meli_change_*` en `mercadolibre.orders` y `sale.order.meli_change_origin_sale_id`; avisos once en las dos ventas; return ENTREGADO ⇒ `_meli_return_done_pickings` sobre la venta ORIGINAL (respeta FULL/`cancel_return_full`, `return_mode`, "ya devuelta"); parcial/carrito ⇒ aviso manual; return ilegible (429) ⇒ reintenta. Fase 1 sólo GET sin escribir, fase 2 escrituras cortas con savepoint. Cron inactivo `ir_cron_meli_change_sync`.
**Prueba:** tests/test_26332_cambios_producto.py (11) con los 10 payloads reales recortados (tests/data/meli_change_roen.json): caso 5582489788 (2000018593964050→2000018619790226, vencido), FULL entregado con/sin parámetro, re-sync idempotente, 429. Banco 16/17/18/19: 11/11; suite /meli_oerp,/meli_oerp_multiple,/meli_oerp_stock,/meli_oerp_accounting 439/422/391/378, 0 failed.
**No cubre:** cambios PARCIALES de un carrito (aviso manual); órdenes previas al filtro de fecha de importación (no están en Odoo). FULL sin `meli_oerp.cancel_return_full=1` sigue sin reingreso (política vigente).

## 28 oct 2026 — carrito (pack) con cupón del vendedor seguía a precio lleno con 26.318 [#431 B] (v26.330)
**Síntoma:** 431 (prod 18.0.26.250.2, que trae 26.318): desde el pase, 51 de 51 carritos con cupón entraron sin el descuento (ej. pack 2000015746467903: 942.00 vs 894.90 cobrado); las ventas simples con cupón, bien.
**Causa (medida en prod, RO):** en la orden miembro de un pack ML manda `coupon: null` y `payments[].coupon_amount: 0`; el cupón sólo está en `/orders/{id}/discounts`. La guarda de `orders_update_order_json` (`order.coupon_amount > 0 or _payments_coupon > 0`) daba False ⇒ `_fetch_order_discounts` nunca corría para los miembros (0 líneas `MELI discounts` en el log) ⇒ `discount_seller_amount` 0 ⇒ el prorrateo de 26.318 en `mercadolibre.shipment` no tenía nada que repartir. El test de 26.318 suponía el cupón en los pagos.
**Fix:** la guarda también entra con `pack_id` + tag `order_has_discount` (la única señal en la orden). Una consulta por orden miembro, la misma que ya hace la venta simple; la venta simple no cambia. El reparto sigue siendo el de 26.318 (por bruto de cada ítem, nunca el importe del pack en una línea).
**Prueba:** tests/test_431_cupon_pack.py +5 con el payload real (miembros 2000019213687240/2000019213698218: 18.25+28.85; armado 894.90; controles: pack sin tag no consulta, simple sólo-tag sin cambio, simple real 2000019211761592 = 1880.05). Control origin 26.328: 1 failed (el del payload real) en 16/17/18/19; fix 0 failed; suite /meli_oerp,/meli_oerp_multiple 18: 0 de 262.
**No cubre:** ventas ya confirmadas (el sync no reescribe líneas de una venta confirmada): se reparan con meli-reparar-montos.py.

## 28 oct 2026 — sin cuenta ML, la UI dejaba 12 `GET /sites: Auth error status=403` por recorrido + C-1 NameError latentes (v26.328)
**Síntoma:** smoke de UI (Odoo.sh 20, builds 40520031/40547250, y banco 20) sin cuenta ML: 12 WARNING `meli_util GET /sites 403` (preexistente en 16–19).
**Causa:** `res.company._get_ML_sites` consultaba `/sites` aunque el token estuviera vacío; lo llama `meli.util.get_new_instance` (vía `get_ML_AUTH_URL`) en cada instancia, y `get_ML_LINK_URL`; las instancias salen de computes de producto/categoría/preguntas/posting/compañía.
**Fix:** sin access_token (o `PASIVA`) no se consulta `/sites`: se usa el mapa local (lo mismo que quedaba tras el 403). Con token: igual que antes.
**C-1 (pylint undefined-variable 10 ⇒ 0; `get_ref_view` era falso positivo):** `_get_ML_currencies` `ML`⇒`ML_currencies`; `fetch_list_meli_ids` `account.write(tokens='')`⇒ se devuelve el login SIN borrar tokens; `product_meli_get_products` `rjson`⇒`rjson3` (tienda oficial); `get_all_items_from_existing_sku` `RATE_LIMIT` inexistente ⇒ `MELI_SKU_RATE_LIMIT=0.5`; `meli_pause_all` `ioff` inicializado; `meli_get_category` `cat_fields`⇒ `ml_cat.write(public_category…)`; `set_meli_price` `product_tmpl_id`⇒`product_tmpl`; `stock_inventory_action_done` `_stock`⇒`stock`, apply sobre el quant (no el producto), depósito de la compañía, create en inventory_mode.
**Prueba:** tests/test_26328_sin_cuenta_y_c1.py (tag meli_26328). Banco 20: smoke ANTES 12/1/1 ⇒ DESPUÉS 0/0/0 (mismo recorrido); control origin 3 failed + 6 error de 11.
**Abierto:** `create_ecommerce_category` hace `if not www_cats` sobre recordset vacío ⇒ nunca crea/enlaza categorías del sitio (decisión aparte).

## 28 oct 2026 — la línea de producto de un PACK NUEVO quedaba sin IVA; el sync siguiente fallaba con UnboundLocalError 'tid' [#526] (v26.326, regresión de 26.316)
**Síntoma (526 Deco, fork 19.0.26.86.3 = source 26.316, 28-oct 06:53Z):** SO 13275 (pack nuevo de DELTA) con la línea de producto sin impuestos (total 62.190,08 vs 75.250 cobrado = ×1,21); cada re-sync: `cannot access local variable 'tid'`. 0 casos los 8 días previos.
**Causa (reproducida en seco en prod 3/3):** en `fetch_shipment` el bloque de impuestos comparaba `tid.company_id != sorder.company_id`, y en un pack NUEVO `sorder` es el recordset vacío ⇒ quitaba el IVA correcto y no agregaba ninguno. Bug latente: hasta 26.315 lo tapaba el write completo de la línea (reescribir `product_id` recomputa los impuestos); 26.316 (`_meli_write_ml_line`, sólo lo que cambió) lo destapó. En el sync siguiente el `for tid` no itera y `if (tax_iva_id!=tid)` lee `tid` sin asignar (shipment.py; orders.py ya tenía `tid = None`).
**Fix (port del fork d3b7b4a):** `sale.order.line._meli_sync_line_taxes(product, sale_order, tax_field)` reemplaza los dos bloques (orders.py con `sorder`; shipment.py con **`sorder_pack`**): impuestos = los del producto de la compañía de la venta (fallback: compañía de la línea); el IVA de ML elige entre ellos; si la línea queda sin impuestos y el producto los tiene ⇒ se ponen; sin `tid`; no escribe si no cambia.
**Prueba:** tests/test_26326_pack_iva.py (tag meli_26326_pack_iva) — control = copia literal del bloque de origin: pack nuevo ⇒ línea sin IVA + sync siguiente UnboundLocalError (5/5 series); fix 8/8 en 16/17/18/19/20; suite /meli_oerp idéntica fix vs control salvo los 6 tests nuevos (0 regresiones). **Clientes con ≥ 26.316 y packs: re-sincronizar las ventas pack creadas desde su pase que tengan la línea sin impuestos.**

## 27 oct 2026 — línea de envío en 0 en packs con flete pagado por el comprador: cost_details no dice quién cobró [#158/#462/#535] (release de flota de este fix)
**Síntoma (158 International Home, prod 17.0.26.294, desde el 25-oct):** ventas pack con el flete pagado por el comprador entran sin línea de envío o con la línea en 0 (5 ventas: ML 2000015698286111, 2000015698503023, 2000015701836497, 2000015701836495, 2000015701959325). Olpa 462 (18.0.26.270): 10 packs desde el 1-oct con flete cobrado y sin línea (8 facturados sin el flete).
**Causa:** `receiver_buyer_cost` (48028c4a, 26.166/172) restaba de receiver.cost todo `cost_details` a nombre del vendedor como si fuera subsidio. Medido con el token de cada vendedor: ML lo pone por el monto entero en TODOS los casos, incluso en un no-pack con el flete dentro del pago (158 ML 2000019163457792, 200.640). En packs el pago de la orden trae shipping_amount 0 y el flete sólo llegaba por ese fallback ⇒ 0. La premisa "envío gratis" de Olpa (SO 6146) era una inferencia del pago sin envío, no un dato.
**Discriminador (medido 27-oct, leaves/2026-10-27-flete-pack-verif):** si el vendedor cobra el flete, MercadoPago le acredita un pago aparte `description=marketplace_shipment`, `external_reference=<envío>` (158: 102.089 y 8.692; Olpa: 1.299,8 y 4.999). En 535 (Full Súper MLM) el flete lo cobra ML: 0 pagos para el vendedor ⇒ 0, como antes.
**Fix:** `receiver_cost.seller_collected_shipping` / `pack_receiver_cost` / `receiver_gross_cost` (puros) + `mercadolibre.shipment._meli_pack_receiver_cost`: UN GET a `/v1/payments/search?external_reference=<envío>` (token en header, timeout 10 s) sólo si receiver.cost > 0, antes de escribir el envío. Si falla: no se asume (queda el valor guardado; envío nuevo = criterio anterior) + log.
**Prueba:** tests/test_receiver_cost_pure.py `TestFletePackCobrado`: 7 casos reales (158 ×2 cobrado, Olpa ×2 cobrado, 535 ×2 no cobrado, control no-pack 158) + consulta fallida + envío gratis real 431. 20/20 en 16-20. **Sin test de integración Odoo** (el GET va directo a MP; el criterio está entero en las funciones puras).
**Datos existentes NO se migran:** el valor guardado cambia cuando se re-lee el envío. Reparación de ventas ya facturadas = decisión operativa por cliente (no automática).

## 27 oct 2026 — carrito (pack) con cupón del vendedor quedaba a precio lleno; el armado del pack aplicaba el descuento de UNA orden a todas las líneas [#431] (v16.0.26.318)
**Síntoma (431 Tus Refacciones, prod 18.0.26.250.1, medido 27-oct con meli-montos-vs-ml.py):** 206 ventas pack 22..27-oct POR ARRIBA de lo cobrado en exactamente el cupón del vendedor. Ej. pack 2000015663400143: 3259.99 vs ML 3096.99 (cupón 163.00).
**Causa:** (a) orders.py `orders_update_order_json`: guarda de 26.229 `_payments_coupon > 0 and not order.pack_id` ⇒ la orden miembro no consultaba /orders/{id}/discounts cuando el cupón venía sólo en los pagos (`coupon_amount` se escribe TARDE desde los cargos) ⇒ discount_seller_amount 0. (b) shipment.py (armado del pack) llamaba `order._set_product_unit_price(..., mOrder.order_items[0])`: el descuento de la orden que disparó el sync, ENTERO, en cada línea (mecanismo 26.131, latente con `coupon.amount` en la orden). (c) la venta del pack no recibía meli_discount_seller_amount. (d) la guarda por línea hacía `Item.get(...)` sobre un record ⇒ AttributeError.
**Fix:** el miembro del pack busca SU descuento (ML lo informa por orden: medido en 431, la suma de los miembros = cupón del carrito, no se repite). `mercadolibre.orders._meli_pack_seller_discount(all_orders)` = (Σ descuentos de los miembros, Σ bruto); shipment prorratea ese total por el bruto de cada ítem (`_set_product_unit_price(items_total=bruto, seller_discount=total)`) y lo escribe en la venta (draft). Guardas: total ≥ bruto ⇒ 0 (precio pleno + warning); por línea igual que 26.229. `_meli_item_ref` para el log.
**Prueba:** tests/test_431_cupon_pack.py (tag meli_431_cupon_pack, 11): import del miembro (ML simulado), oferta en el precio (26.249), caso A real 2000019126011950 (2033.95, oferta 238.99), prorrateo repartido = concentrado, armado REAL por fetch_shipment modo PASIVA (sin red): 3 órdenes 3929/196.45 ⇒ 3732.55 (control origin 26.316: **3634.25** = 3929 − 3×98.25), pack real de una orden ⇒ 3096.99, control sin cupón, guardas. test_import_cupon_linea: el test que codificaba la guarda vieja ahora exige la consulta. Suite /meli_oerp,/meli_oerp_multiple 16/17/18/19: fix vs control difiere SOLO en esos tests (16: 3 errores preexistentes de test_meli_cancel en ambos).
**Reparación de ventas existentes:** las confirmadas no se re-escriben con el sync: script `.roots/partners/scripts/meli-reparar-montos.py` (en seco por defecto, una venta antes del lote).

## 27 oct 2026 — línea ML en $0 / precio de fórmula: una personalización pisaba el precio DENTRO del write del conector [#526] (v16.0.26.316)
**Síntoma (526 Deco, prod 19.0.26.86.2, SO 13151 del 27-oct y 34 ventas más desde el 19-oct):** línea de producto de la venta ML en pu 0, o con un precio de fórmula que no es lo cobrado; `technical_price_unit` = precio ML correcto. El re-sync volvía a pisar el precio que corregía el operador (12529). No era el descuento del vendedor (orders `_set_product_unit_price`): `discount_seller_amount` = 0 en los 18 casos.
**Causa (traza en seco sobre 13151, con rollback):** campo Studio del cliente `x_studio_precio_por_medida` (sale.order.line, depends product_id/ancho/largo) termina su compute con `record['price_unit'] = precio_final`. orders.py (no-pack) y shipment.py (pack) escribían `product_id` en cada write de la línea ⇒ el compute corría dentro de ese write y dejaba 0 / precio de fórmula.
**Fix:** `sale.order.line._meli_write_ml_line` (escribe sólo lo que cambió) + `_meli_enforce_ml_price` (si el precio no es el de ML tras el write, lo restituye escribiendo sólo price_unit y avisa una vez: once_key `precio-ml-pisado-<línea>`). Sólo ventas no confirmadas/bloqueadas, mismo alcance del write previo.
**Prueba:** tests/test_526_precio_linea_ml.py (tag meli_526_precio_linea): import real `orders_update_order_json` con create/write parcheados como el compute Studio. Control origin 26.315: 3 FAIL (`0.0 != 27500.0`) + 2 ERROR; fix 6/6 en 16-20; suites sin regresión (mismos errores preexistentes que origin).

## 26 oct 2026 — _action_assign pasaba force_qty SIEMPRE a super(): TypeError con overrides ajenos [158] (v16.0.26.313)
**Causa:** models/stock_move.py:188-190 (desde 26.302) llamaba `super()._action_assign(force_qty=force_qty)` aunque force_qty fuera False. Un override de terceros con firma `_action_assign(self)` debajo en el MRO (158 Elvimarta: meli_oerp_multiple → shopify_ept → meli_oerp → mrp → stock, medido en prod) ⇒ TypeError en cada reserva ⇒ ventas ML sin confirmar. Mismo riesgo con odoo_connector_api_producteca (Grupo Alfie, Justdistribution).
**Fix:** `assign_kwargs = {'force_qty': force_qty} if force_qty else {}` y `super()._action_assign(**assign_kwargs)`; la firma sigue igual al core (mrp/lint de 20.0 OK).
**Prueba:** tests/test_26313_action_assign_compat.py (tag meli_26313): override ajeno sin force_qty parcheado debajo en el MRO; control origin 26.312 ⇒ TypeError; fix verde 16-20. Con valor, force_qty se sigue reenviando.

## 26 oct 2026 — empresa BR sin moneda ML caía en el sitio MLA (Brasil A) (v16.0.26.310)
**Síntoma:** empresa con país Brasil y «Moneda predeterminada» ML vacía ⇒ login a auth.mercadolibre.com.ar, links .com.ar, categorías del sitio AR.
**Causa:** models/company.py `_get_ML_sites`: resolvía por país UY/VE/MX/CL/CO, después por moneda, y si no `return "MLA"`.
**Fix:** antes del `return "MLA"`, fallback por `MELI_COUNTRY_SITE` (ya tenía BR→MLB). Con moneda configurada no cambia.
**Prueba:** tests/test_26310_mlb_site.py (tag meli_26310). Además tests/test_26310_mlb_ids_alfanumericos.py: import real (sin red) con payment_id/order_id alfanuméricos. Verde 16-20.

## 25 oct 2026 — venta bloqueada (meli_update_forbidden): WARNING una vez + marca en el retorno [158] (v16.0.26.309)
**Síntoma (158, prod 17.0.26.294):** `Forbidden to upate by meli_oerp` 60-99/h antes del pase, 131-238/h después; eco igual en meli_oerp_multiple connection_notification.
**Causa:** models/orders.py `orders_update_order_json` (guard `sorder.meli_update_forbidden`): `_logger.error` en cada llamada y un `{'error'}` indistinguible de un fallo ⇒ la notificación queda FAILED y el cron la retoma siempre (ver meli_oerp_multiple). Ídem shipment.py (2 guards "Forbidden to update sale order").
**Fix:** versions.py `meli_log_update_forbidden` (WARNING 1ra vez por venta y proceso, luego DEBUG) + `meli_is_update_forbidden_error`; retorno con `meli_update_forbidden: True`; notification.py (cuenta única) cierra esa noti como SUCCESS. El freno no cambia: la venta sigue sin tocarse.
**Prueba:** tests/test_26309_venta_bloqueada.py (tag meli_26309, camino real orders_update_order_json). Fix verde 16-19; control origin rojo.

## 25 oct 2026 — línea de envío ML en $0 «A facturar» en venta ya facturada [158] (v16.0.26.307)
**Síntoma (158, SO ML 2000019153738674):** factura del producto posteada; línea de envío «ME1 - zip» $0 con qty_to_invoice=1 / «to invoice» (escrita por el sistema 25-oct 13:53Z); el compute (26.268) evaluado en memoria da 0 / invoiced. Chatter: «ML quiso modificar… ya facturada. Cambio no aplicado: envío 0.0 -> 51222.31».
**Causa:** models/shipment.py, rama `elif delivery_price > 0.0` (17/18/19 L1175-1188; 16 L1216-1237): escribía `qty_to_invoice = pedida - facturada` DIRECTO sobre el campo calculado aunque el guard de venta facturada (`_meli_guard_delivery_write`, versions.py) hubiera frenado el precio ⇒ línea $0 a facturar. En 16.0 la rama ya tenía guard (no reproducía por ese camino). Un «Crear factura» manual (sale_order.py `_get_invoiceable_lines`, no mira `_can_be_invoiced_alone`) armaba factura con una sola línea de envío $0.
**Fix:** `sale.order.line._meli_refresh_shipping_invoice_qty` (orders.py): envío ML ⇒ no se escribe, se pide recompute (línea + pedido); otro envío ⇒ comportamiento previo sólo con precio > 0. migrations/16.0.26.307/post-migrate.py: recompute de envíos ML $0 con qty_to_invoice != 0 (envíos con precio NO se tocan).
**Prueba:** tests/test_158_envio_a_facturar.py (tag meli_158_envio): refresh, re-sync real `_update_sale_order_shipping_info` sobre venta facturada, migración acotada. Fix verde 16-19; control origin 26.306 rojo en 17/18/19 (`1.0 != 0.0`).

## 25 oct 2026 — test de regresión: envío de una venta facturada no se baja a 0 [#526] (v16.0.26.305)
**Causa (fork Deco 19.0.26.86, NO el source):** re-sync de la venta ML 2000018616975582 (FA-B pagada 46.308,31) llevó el envío 3.353,98 → 0: residual "envío con cupón" < 0 + `delivery_line.price_unit = 0.0` sin guard. El source tiene `_meli_guard_delivery_write` (versions.py) desde 26.94.
**Fix:** sin cambio de código; `tests/test_526_envio_facturada.py` (tag `meli_526_envio`) fija el guard (set_delivery_line no baja el envío con factura posteada). Verde en 16/17/18/19 (fix y origin).

## 24 oct 2026 — release 26.302: _action_assign(force_qty) / Pillow (v16.0.26.302)
**Causa:** override `_action_assign(self)` sin `force_qty`; el core stock 16–19 es `_action_assign(self, force_qty=False)` y mrp llama `super()._action_assign(force_qty=...)` ⇒ TypeError si mrp queda encima en el MRO. **Fix:** firma y super con `force_qty` (port de 20.0, lint test_override_signatures).

## 24 oct 2026 — 2do pack del mismo comprador facturaba al contacto sin DNI + teléfono sólo en «Teléfono» [#682 158 IHSA] (v16.0.26.300)
**Síntoma:** ventas de carritos con `partner_invoice_id` = contacto principal (sin DNI) aunque existía el contacto `invoice` con el DNI; el WhatsApp de coordinación del cliente lee `partner_shipping_id.mobile` y el conector sólo escribía `phone`.
**Causa:** orders.py reutiliza el contacto de facturación por VAT entre packs (un CUIT = un contacto) y le deja el `meli_order_id` del primer pack; shipment.py buscaba el del pack sólo por `meli_order_id == pack_id` y caía al principal. La corrección posterior de orders.py no corre si la venta tiene `meli_update_forbidden`.
**Fix:** `mercadolibre.shipment._meli_pack_invoice_partner` (pack_id → VAT == `mercadolibre.buyers.billing_info_doc_number`, type=invoice, compañía o sin compañía → principal). `mercadolibre.orders._meli_phone_mobile_vals`: phone + mobile (si el campo existe y el mobile está vacío o es copia del phone) en contacto principal (create/update) y de entrega (create/update).
**Prueba:** tests/test_682_dni_movil.py (tag meli_682_dni_movil, 8 casos). Fix 8/8 en 16-19; control origin 26.299: 7/8 rojo en 16-18, 5/8 en 19 (sin campo mobile). Suite meli_oerp completa sin fallas nuevas.
**No cubre:** las ventas ya creadas (diagnóstico: partners/Argentina/elvimarta/.roots/reports/682-dni-movil-2026-10-23.md).

## 23 oct 2026 — servicio de envío archivado se recreaba por venta [#452 Global Value] (v16.0.26.291)
**Síntoma:** productos «ME1 - zip» de servicio a $1 con referencias 001304..001322, ~uno por pasada del cron (21/22-oct).
**Causa (combinada):** el cliente archivó los servicios de envío de los transportistas (ENVIO-ME1, MEL Distribution, Places Pickup) para sacarlos de TiendaNube; `_update_sale_order_shipping_info` buscaba sólo activos y creaba uno nuevo antes de mirar `carrier.product_id`; con `product_sequence` (OCA) la ref nueva no era ENVIO-ME1 y la búsqueda (sólo por default_code) nunca lo volvía a encontrar. El producto creado no iba a la línea.
**Fix:** `mercadolibre.shipment._meli_find_shipping_product`: activos (ref y nombre) → producto del transportista (mapeo o delivery.carrier) → archivados; sólo crea si no hay ninguno. Ex rama claude/452-envio-archivado-<v> (26.274), rebaseada sobre 26.290.
**Prueba:** tests/test_452_envio_archivado.py (tag meli_452, 8 casos; 2 de flujo real sobre _update_sale_order_shipping_info). Control origin 26.290: archivado ⇒ 2 productos, ref pisada 2 pasadas ⇒ 3 (uno por pasada). Fix 8/8 en 16-19.
**No cubre:** los duplicados ya creados (se borran a mano si no tienen ventas/asientos).

## 22 oct 2026 — pack_splitted devuelve si la gemela tiene salida propia [#624] (v16.0.26.288)
#624 ROEN, medido: las gemelas de C tienen su PROPIA salida done (MLF/OUT/02339 cancelada + 02347 gemela; 02560 + 02561) ⇒ no devolver la de la cancelada deja doble salida. `_meli_cancel_by_reason` (REASON_PACK_SPLIT): salida propia done + gemela con salida done ⇒ ctx `meli_cancel_return_any_reason` + `meli_cancel_pack_split_return` (el legacy no corta en pack_splitted) y nota once `cancel-packsplit-twin-<id>`; si no ⇒ `_meli_cancel_pack_splitted_legacy` (nota + actividad). Tests `test_26278_cancel_por_motivo.py`: gemela con salida ⇒ devuelve (control origin 26.283 ROJO en 16-19), gemela sin salida / sin gemela ⇒ no devuelve (guardas). Fix 19/19 verde en 16-19.

## 19 oct 2026 — #529 / #543: descuento del vendedor doble, IVA de todas las compañías, 401 (v16.0.26.249)
**Síntoma (529):** orden 2000019046887762 (precio ML 54.312,50 = lista 55.000 − oferta del vendedor 687,50; cupón 2.062,50 100 % ML;
pagó 52.250) entraba en 51.560,44: 689,56 por debajo de lo cobrado.
**Causa:** `amounts.seller` de `/orders/{id}/discounts` suma también los detalles `type: "discount"` (oferta de PRECIO, ya
descontada del `unit_price`); `_set_product_unit_price` la restaba otra vez, y además restaba el total de la ORDEN en cada
ítem (`seller/qty`, sin prorratear). `meli_amount_to_invoice` resta el mismo valor ⇒ los dos errores se compensaban
(venta 51.560,44 ≈ control 51.562,50): corregir sólo la línea dejaba la venta en «Condition not met».
**Fix:** se excluye `type == 'discount'` al calcular `discount_seller_amount` (fuente única: lo heredan la línea y el control);
prorrateo por subtotal del ítem; venta en sale/done no recibe un `meli_discount_seller_amount` nuevo. Validado contra 184
detalles reales de `/discounts` (431 MX): `discount` 124 (siempre `funding_mode: seller`, total = unit_price), `coupon` 54, `cashback` 6.
**#543:** `_meli_price_converted`, `_meli_set_product_price` y `set_meli_price` sumaban `taxes_id` de todas las compañías ⇒
helper `ml_sale_tax_rates(taxes, company)`. **`auto`:** grupo `account.group_show_line_subtotals_tax_excluded` sólo existe ≤16;
se deja explícito (17+ ⇒ False) SIN cambiar el significado: atarlo a `account_price_include` (default tax_excluded) subía ×1,21
lo publicado de todo cliente 17+ con `auto` (`price_list_apply_tax=True`). El +21 % de órdenes de #529 ya lo resolvía 26.185.
**401:** helper `meli_is_auth_error()`; `get_new_instance` entra al refresh con `{"code":"unauthorized"}`.
**Prueba:** tests/shell_529_descuento_vendedor_iva.py, banco Postgres 16/17/18/19 (11 checks). Control con origin: reproduce 53.625 y 85,21.
**No cubre:** ventas ya importadas con el descuento doble (no se re-precian: corrección manual o re-importar en borrador).
## 19 oct 2026 — #529 UniversoPets: el cupón re-descontaba ventas ya facturadas (v16.0.26.245)
**Síntoma:** SO 19396 (ML 2000019028383918) facturada FA-B 00003-00000065 por 54.312,35; seis minutos después OdooBot
bajó la venta a 54.009,56 ⇒ venta ≠ factura.
**Causa:** el bloque del cupón de `orders_update_order_json` (modos product_discount / separate_line / full) sólo
excluía SO `done`/`locked`; en `sale` con factura posteada recalculaba `line.discount` sobre el `price_unit` vigente.
**Fix:** `_so_editable = False` si la SO tiene una `out_invoice` **posteada**. No se usa `qty_invoiced` porque cuenta
borradores y el borrador sí debe seguir el cupón (`meli_sync_draft_invoice_discounts`, sólo 19.0).
**Prueba:** banco local, texto literal del bloque sobre SO real: control (origin) reproduce 54.312,35 → 52.248,48 con
factura 54.312,35; con fix venta == factura. Rama `claude/529-cupon-facturada-16.0`.
## 22 oct 2026 — #431 venta ML doble por importación en paralelo (v16.0.26.284)
Barrido `CRON_UNPROCESSED_ORDERS` (Cron Meli Orders) + `Meli Process Order Notifications` importaban la misma orden a la
vez: buscar-y-crear sin lock (el lock existente es por NOTIFICACIÓN) ⇒ 2 mercadolibre.orders + 2 shipments + contacto
doble + 2 sale.order (prod 431: 7 ventas en octubre). Fix `models/import_lock.py`: `pg_try_advisory_xact_lock` por
pack_id y order_id (try, sin espera) + chequeo de snapshot vencido (REPEATABLE READ; cursor nuevo) ⇒ skip
`MELI_IMPORT_PARALLEL`; guard en `orders_update_order_json` y `fetch_shipment`; create de la orden en savepoint
(UniqueViolation ⇒ skip). Tests: `test_431_import_lock` (meli_431_lock) + `shell_import_race_same_order.py`.

## 22 oct 2026 — cancelaciones ML por motivo A-F [#624] (v16.0.26.283)
#624 ROEN: `cancel_detail.code` no separa B/F ni D/E; los separa `payments[].status_detail` (bpp_covered = ML pagó la venta), medido sobre 16 cancelaciones reales etiquetadas por la clienta. `cancel_decision.classify_cancel_reason` (pura) + `sale.order._meli_cancel_by_reason` (opt-in `meli_oerp.cancel_reason_policy=by_reason`, sólo legacy); `meli_cancel_covered`, `meli_cancel_review_scheduled`; mediación: devolución sin validar DESPUÉS de cancelar (`_meli_cancel_after_legacy`, `meli_return_mode_force`); FULL con `meli_oerp.cancel_return_full=1`; pack_splitted nombra la gemela (`_meli_pack_splitted_twins`). Tests `tests/test_26278_cancel_por_motivo.py` (tag meli_26278) + tabla pura: fix verde en 16-19, control origin rojo. Regresión 19: 0 nuevas (4 FAIL preexistentes en accounting TestCancelPorEstadoML p01/p02/p10/p14).

## 20 oct 2026 — #513 TYL: la sincronización devolvía a la original la dirección cambiada a mano (v16.0.26.282)
**Síntoma:** el usuario cambia a mano la dirección de FACTURA o de ENTREGA de un pedido de ML y la siguiente
sincronización de la orden (cron o notificación) la vuelve a la original. Igual con la calle / ciudad / teléfono del
CONTACTO de entrega editado a mano. Único escape: `sale.order.meli_update_forbidden`, que corta TODO lo que viene de ML.
**Causa:** `orders_update_order_json` y el bloque de packs de `shipment.py` comparaban el contacto del pedido con el
resuelto desde ML y lo reescribían si difería, sin distinguir quién lo había puesto. `_update_sale_order_shipping_info`
pisaba street/street2/city/phone del contacto de entrega; `partner_delivery_id` hacía `write` si difería. Además en 15+
partner_invoice_id / partner_shipping_id son compute sobre partner_id: si el conector escribía partner_id, Odoo los recalculaba.
**Fix:** el pedido guarda el último contacto que puso el CONECTOR (`meli_partner_invoice_auto_id`,
`meli_partner_shipping_auto_id`; se registran al crear). En un pedido existente el conector cambia el contacto sólo si
está vacío o si sigue siendo el que puso él; si es otro, se respeta (log `MELI #513`), y si el conector escribe partner_id se
re-manda el valor actual. Pedidos anteriores (sin registro): sólo el valor por defecto (el propio cliente) se toma como del
conector. Contacto de entrega (type=delivery): `res.partner.meli_address_sync_hash` = huella de la última dirección que escribió
el conector; si no coincide, se editó a mano y no se pisa (sin huella = comportamiento previo, y se registra). Con la entrega
fijada a mano tampoco se busca / crea contacto de entrega nuevo. La posición fiscal sale de la factura que queda en el pedido.
Lógica pura: `models/address_lock.py`. Sin opción de configuración: un cambio de dirección hecho en ML sigue entrando si nadie
tocó el pedido; `meli_update_forbidden` sigue igual.
**Prueba:** `tests/test_address_lock_pure.py` 20/20; harness (ast) sobre `_meli_merge_ml_addresses` / `_meli_address_locked`
con registros simulados, 11 casos (nuevo, 513 entrega y factura manual, manual + partner_id, cambio en ML, legado, contacto
editado, vacío) en 16/17/18/19. **No probado en un Odoo real ni contra un pedido de ML** — pendiente antes del pase.
**No cubre:** cambios manuales hechos ANTES de instalar 26.282 en un pedido que todavía tiene la dirección por defecto, ni
contactos de entrega editados antes de 26.282 (sin huella): la primera sincronización posterior todavía los pisa.

## 22 oct 2026 — ventas ML: adopción de línea sin vínculo, carrito de una orden y carrito parcial [#431] (v16.0.26.271)
#431 duplicados: `orders.py`/`shipment.py` adoptan la línea sin `meli_order_item_id` del mismo producto antes de crear; `_meli_pack_sync_cancelled` acepta carrito de 1 orden; `meli_cancel_with_detail` retiene mientras quede orden vigente. Tests `tests/test_adopcion_linea.py` (tag meli_26250): fix 9/9 en 16-19, control origin 26.270 5F+2E. Origen: ramas claude/431-adopcion-linea-<v> (26.250).

## 22 oct 2026 — release de flota 26.267 (v16.0.26.267)
267 = release flota: 265 #525 + 266 #539 + 267 #526. meli_oerp no cambia código respecto de 26.265 (los fixes de 266/267 viven en
meli_oerp_multiple y meli_oerp_accounting); se sube el build para que el suite quede en un único número.

## 22 oct 2026 — #542 SteelTigers API 661 / portal #662: 3 correcciones genéricas de contactos (v16.0.26.264)
**Origen:** ZIP de IAV Tech (Pablo) con lógica de SteelTigers metida en `orders.py`/`shipment.py`. Se tomó SÓLO lo genérico,
reescrito; lo de SteelTigers vive en su módulo `steeltiger_meli_contacts` (herencia, sin hook en el core).
**Fix (`orders_update_order_json`):**
1. Orden NUEVA: el `mercadolibre.buyers` se crea antes que la orden y el `if order and buyer_id` no la vinculaba ⇒
   `buyer_id` se inicializa siempre y se escribe `order.buyer` tras crear la orden.
2. Re-fetch de la orden (llega sin datos del comprador): `data['order_json'] = order_json`, para que los módulos que
   post-procesan después de `super()` lean el JSON que usó la importación.
3. `'CONSUMIDOR FINAL': 5` en el mapa AFIP: CF informado por ML pasa a ser dato fiscal EXPLÍCITO (corrige una condición
   previa del contacto; antes caía al default 5 como implícito y FISCAL_PROTECT no lo escribía).
**Prueba:** `tests/test_542_661_generico.py` (tag `meli_542_661`). Banco 19 y 17: fix 3/3, control origin 3 FAIL.
16/18: py_compile, mismo delta.
## 21 oct 2026 — #611 ROEN 525: «REACTIVADA» cada 30 min sobre publicaciones que seguían pausadas (v16.0.26.257)
**Síntoma:** >290 «✅ REACTIVADA» en 7 días sobre las mismas (PMG9378 MLM903579818, PMG8009 MLM857540231, PMG5630_10 MLM2472247546), todas con existencia sólo en MLF (Full) y 0 en WH.
**Causa:** `meli_stock_diagnostic` suma por SQL `stock_quant` de TODAS las ubicaciones internas (Full incluida); el push publica `_meli_available_quantity` de las ubicaciones de la configuración ⇒ publica 0, ML la deja pausada; y «REACTIVADA» se anotaba sin releer el estado (`product_meli_status_active` devuelve {} siempre).
**Fix:** `_meli_diag_publishable_qty` (misma función que el push, config de la cuenta del binding, tipo logístico de la respuesta ya leída vía `meli_logistic_type_hint`): si es 0 ⇒ no reactiva (queda en el detalle). `_meli_diag_status_after_activate`: GET de verificación; «REACTIVADA» sólo si `active`, si no «NO QUEDÓ ACTIVA» (warning) o «ACTIVACIÓN SIN VERIFICAR».
**Prueba:** `tests/test_525_stock_diag_full.py` (tag meli_525, 3 casos). Banco 19 y 17: fix 3/3; control origin 2 FAIL + el control positivo OK.
**Costo:** +1 GET por reactivación intentada (las inútiles ya no se intentan).
## 21 oct 2026 — #615 ROEN: el enlace del reclamo no abría la mediación (v16.0.26.259)
**Síntoma:** desde el reclamo, el enlace llevaba a la venta y no a la mediación; la cliente pasó el formato correcto (`vendedores.…/ventas/nueva/mensajeria/<pack>/mediacion/<claim>`).
**Causa:** `mercadolibre.claim.compute_claim_link` armaba `www.<dominio>/reclamos/<claim_id>`. El fix de 26.133 (dc6f4b47) sólo había corregido el link de mensajería de la orden.
**Fix:** `_meli_claim_ref` (pack de la orden > orden > `resource_id` si `resource='order'`) y, **sólo para `type='mediations'`**, el link del panel del vendedor. Otros tipos o sin referencia ⇒ link anterior (no hay formato confirmado para returns/cancel_*). Dominio con la compañía del reclamo.
**Prueba:** `tests/test_525_claim_link.py` (tag `meli_525`), caso real claim 5597226476 / pack 2000015578976049: banco 17 y 19 con fix 4/4; control origin 3 FAIL + 1 OK (control: tipos no mediación sin cambio). 16/18 py_compile.
### 5 nov 2026 — «acordar entrega» (no_shipping) vs envío todavía no creado [420 #707] (v16.0.26.378)

`meli_order_no_shipping()` (tag `no_shipping` en todos los `meli_orders`) y `meli_confirm_wait_shipment`: sin shipping.id + no_shipping ⇒ no espera; sin shipping.id y sin la marca ⇒ espera con el mismo tope. Verificado en prod Dannok (GET /orders RO): 31006/31896 = `{"id": null}` + `no_shipping`; 32221 = `{"id": null}` sin la marca; `context.flows` no discrimina. Antes (26.377) toda venta sin shipping.id confirmaba al instante como no FULL. sale_order_type marca el tipo como provisorio en ese caso. Banco 18 (cliente): control 4 FAIL (I,J,K,F), fix 27/27, suite 48/48.

### 6 oct 2026 — Precisión "Product Price" a 6 dígitos ahora es opcional [#542 SteelTiger / #659] (v19.0.26.193)

`__init__.py` `post_init_hook`: forzaba 'Product Price' a 6 dígitos al instalar. Ahora lee el parámetro de sistema
`meli_oerp.product_price_digits`: ausente/vacío ⇒ 6 (como antes); `0`/`false`/`no`/`off`/`keep` ⇒ no toca; entero
1..10 ⇒ sube hasta ese valor. Nunca BAJA una precisión ya configurada. El hook corre sólo al INSTALAR (no en `-u`),
así que las instalaciones existentes no cambian; un cliente que ya tiene 6 y quiere 2 la baja a mano en
Ajustes > Técnico > Precisión decimal (nada del módulo la vuelve a subir). Mismo hook en 16/17/18: port pendiente.
Rama `claude/542-get-meli-state-multicompania`, SIN merge/deploy.

### 30 sep 2026 — Build de flota 26.166 (v19.0.26.166)
## 16.0.26.225 — 14-oct-2026 · #662 SteelTigers (542)
- **URLs por `meli_api_url`:** el token (`oauth/token`, `authorize`/`get_refresh_token`), las etiquetas (`shipment._meli_label_url`/`_meli_label_fetch_vals` y `/meli/shipment_labels`) salen por el host efectivo de la instancia y por su sesión (rastro del host alternativo). Helpers nuevos en `meli_util`: `meli_instance_api_host`, `meli_instance_url`, `meli_instance_session`. `TOKEN_URL` fijo reemplazado por `TOKEN_PATH`.
- **`USE_MELI_SDK` / `MELI_SDK_AVAILABLE` fijos en False** y sin `import meli` (`versions.py`).
- **Landeo de 26.193** (rama `claude/542-get-meli-state-multicompania`, cherry-pick): `post_init_hook` de `Product Price` opcional por `meli_oerp.product_price_digits`.
## 15 oct 2026 — ventas ML: cupón del vendedor, envío del comprador, cupón+descuento, pack cancelado, línea en venta confirmada (v16.0.26.229)
**1. Cupón a cargo del vendedor.** Síntoma: venta a precio lleno, factura sin el descuento. Causa: `orders_update_order_json`
preciaba la línea con `self._set_product_unit_price` y en el import de una orden NUEVA `self` es el recordset vacío
(⇒ `discount_seller_amount`=0); el re-sync sí descontaba pero la venta ya estaba confirmada. Fix: `order._set_product_unit_price`
con prorrateo por ítem (`items_total`); `/discounts` también si `payments[].coupon_amount`>0; campo
`mercadolibre.orders.discount_seller_coupon_amount` (type=coupon) y los modos product_discount/separate_line usan sólo la parte ML.
En 16.0 la parte cupón sólo se toma cuando `/discounts` responde por la ORDEN (helper #603); la guarda ampliada
no aplica a órdenes con `pack_id` (incidente 26.131).
**2. Envío del comprador.** `sale.order.meli_shipping_amount` sólo lo escribía `fetch_shipment` en un camino. Fix: fallback
`payments[].shipping_cost`; red final en el import (venta de una orden); lectura `_meli_so_buyer_shipping()` (venta o pagos).
**3. Cupón + descuento del vendedor.** `meli_amount_to_invoice` restaba del pago un descuento ya restado en la línea (topado por
el cupón). Fix: wrapper sobre `_meli_amount_to_invoice_legacy`; si la venta prueba el descuento en la línea
(`amount_total == meli_total_amount − desc`) y el legacy no cuadra ⇒ interpretación exacta sin descuento (pagado − s,
s ∈ {0, envío del comprador}, tolerancia 1,0; autocontenido: esta serie no tiene el modo `never_below_total` de #504).
**4. Pack cancelado.** `_meli_pack_sync_cancelled()` antes de `confirm_ml`: todas las órdenes canceladas ⇒ `meli_status`
cancelled + motivo/fecha.
**5. Línea en venta confirmada.** Guard de estado (sale/done/locked) antes de crear líneas en orders.py y shipment.py (packs);
respaldo de búsqueda por ítem sin variación.
**Tests:** `tests/test_ventas_ml_cupon_envio.py`, `tests/test_import_cupon_linea.py` (tag meli_26229); el control sobre el código
anterior se midió en 18.0 (falla en los 5 frentes).

## 13 oct 2026 — #638 T3LC: la cancelación automática devolvía stock con CUALQUIER motivo (v16.0.26.221)
**Síntoma:** el barrido rotativo de estados (#638, 26.218) cancelaba y **devolvía** (IN validado) las ventas canceladas
en ML de los últimos 15 días sin mirar el motivo: `pack_splitted` (los ítems salen en las órdenes nuevas del split),
`shipment_not_delivered` (paquete posiblemente perdido) y `mediations` (reclamo abierto) subían un stock que no estaba
en el depósito. En T3LC salieron así, p. ej., MLWH/IN/00628 e IN/00644 (`pack_splitted`).
**Causa:** `meli_cancel_with_detail` (legacy, paso 1) y `_meli_cancel_por_estado_ml` (paso 3) llamaban
`_meli_return_done_pickings` incondicionalmente; el motivo (`meli_cancel_reason_code`, OLA 3) sólo se guardaba.
**Fix:** paso de MERCADERÍA único `_meli_cancel_goods_return` con filtro por motivo. Función pura
`cancel_decision.cancel_return_allowed(code, raw)`; parámetro `meli_oerp.cancel_return_reasons` (default
`buyer_cancel_express,fraud`, `*` = todos, motivo vacío ⇒ no devuelve). Fuera de lista y con salida hecha sin devolver:
NO devolución, la venta se cancela igual (facturas: misma política), `sale.order.meli_cancel_return_skipped=True`,
chatter `once_key=cancel-return-skip-<id>`, log WARNING `MELI_CANCEL_RETURN_SKIP`. `return_mode='none'` no marca.
Escape (reparación/decisión humana): context `meli_cancel_return_any_reason=True` ⇒ devuelve y apaga la marca.
**Por qué en el paso compartido y no sólo en el barrido:** import y `confirm_ml` llaman al mismo método; con el filtro
sólo en el barrido, la misma venta devolvería o no según qué cron la viera primero.
**Prueba:** Postgres real, Odoo 16/17/18/19 (tests/shell_cancel_return_reasons.py): 17/17 por serie —
legacy por motivo, sin motivo, reproceso, escape, `*`, lista custom, `return_mode none`, `orders_resync_status` con
`meli` simulado (sin red), `por_estado_ml`. Test puro: tests/test_cancel_decision_pure.py (TestCancelReturnReasons).
**No cubre:** ventas canceladas ANTES de 26.221 sin devolución (no se marcan retroactivamente).

## 10 oct 2026 — #462 Olpa: chatter con cientos de «Línea adicional con …» (v16.0.26.217)

**Síntoma:** SO 6545/6546/6547 (Full) ~320 mensajes c/u y SO 6554 (Flex) 363: una «Línea adicional con [MEL Distribution]» por ciclo de actualización, y «Condition not met: paid vs total» cada dos ciclos.

**Causa:** `models/shipment.py::_update_sale_order_shipping_info` tiene dos reglas que se deshacían mutuamente cuando el producto solo ya iguala o supera lo cobrado (envío Full a cargo del vendedor): `shipment_amount_cond_fix` (total > cobrado ⇒ envío 0) y «UPDATE PRICE» (línea ≠ precio de envío ⇒ lo repone). Cada cambio pasa por `set_delivery_line` ⇒ core `_remove_delivery_line` + `_create_delivery_line`, y en una venta confirmada `sale.order.line.create` postea «Extra line with %s».

**Fix:** «UPDATE PRICE» sólo repone si `(amount_total - envío actual) + del_price - cobrado <= 1.0` (mismo umbral que la regla A).

**Prueba:** Odoo 18 local, A/B con el método real (registros locales, sin red), números de SO 6545: origin ⇒ 32.135,51↔30.982 y 1 mensaje por pasada; 26.217 ⇒ estable desde la 2.ª pasada, 0 mensajes después. 6554 (Flex): mismo patrón en el chatter, no medido su amount_to_invoice.

---

### 9 oct 2026 — Build de flota 26.214 (v16.0.26.214)

Sin cambios de codigo en meli_oerp. El build 26.214 es el fix de meli_oerp_autofacturacion (#486 Enerpoint: el portal
de autofactura daba 500 al ingresar el RFC — timbrado con account.move.send abstracto + savepoint roto por el commit de
l10n_mx_edi). Sube por la regla del build unico de flota.

---

### 9 oct 2026 — feat(seguridad): meli_api_url único + rastro del host alternativo [#661 fase 3, 542] (v16.0.26.210)

**Archivos:** models/meli_util.py (meli_normalize_api_url, meli_proxy_audit, _meli_audit_wrap_request, _meli_resolve_api_host, get_new_instance, _nosdk_para_escritura), models/company.py, models/meli_proxy_audit.py, views/meli_proxy_audit_view.xml, migrations/16.0.26.210.

**Decisiones:** fila del rastro en cursor PROPIO, sin FKs y con lock_timeout (no puede esperar un lock del llamador); 'blocked' con throttle 1/h; path decodificado y sin query (el SDK manda la query percent-encoded dentro del path: visto en odoo19mint). Search view: en 19 el <group> va sin expand/string.

### 8 oct 2026 — Albaran sin Contacto al agregar una linea a un pedido ML confirmado [#643 Shoppy 502] (v16.0.26.197)

**Sintoma.** Despachos ML con el campo Contacto vacio (18 de 18 desde 15-ago tenian una linea agregada a mano; ej. OUT/145611, venta ML 2000018696043976).

**Causa raiz.** El conector no crea moves ni grupo de abastecimiento (Odoo estandar: move.partner = group.partner = partner_shipping_id al confirmar, stock_rule.py:306/339). Pero escribe `partner_shipping_id` DESPUES de confirmar (orders.py `partner_shipping_id` ~4714-4719 y shipment.py ~1843-1849, cuando llega la direccion del shipment), y Odoo 16 no propaga ese cambio al grupo ni a los albaranes abiertos (sale_stock/sale_order.py:105 solo agenda una actividad). El albaran queda con el comprador (N) y la venta con el contacto de entrega (N+1). Al agregar una linea, el grupo pasa a N+1 (sale_order_line.py:340), el move nuevo nace con N+1, `stock_move._assign_picking` (:1223) ve contactos distintos y vacia picking.partner_id, y `stock_picking.write` (:837) propaga el False a todos los moves (por eso los originales aparecen sin partner). Medido en prod: 841 OUT abiertos desde 25-sep con picking=comprador y venta=entrega.

**Fix.** `sale_order.write` (orders.py) + `_meli_sync_shipping_partner_to_stock`: si cambia `partner_shipping_id` en una venta ML, se sincroniza grupo, albaranes abiertos y moves abiertos sin albaran que aun llevaban el valor viejo (no pisa contactos manuales ni albaranes hechos/cancelados). Savepoint, nunca rompe la sync.

**No cubre** los albaranes que YA estan desfasados (841): se sanean con un script de datos (picking.partner_id = venta.partner_shipping_id en OUT abiertos desfasados), un caso verificado antes del lote.
### 3 oct 2026 — #618 T3LC: el estado del ENVIO se vuelve a consultar en el barrido rotativo (v16.0.26.179)

Sobre #638 (26.176, `orders_resync_status` rotativo). Medido en T3LC (1-oct): de 25.659 ordenes abiertas en 15 d,
25.273 seguian `ready_to_ship` y 16 `delivered` — `mercadolibre.shipment.status` solo se escribia en
`fetch_shipment`, que corre al importar o cuando la ORDEN cambia; una orden `paid` que avanza en el envio no cambia.
- `orders_resync_status`: para cada orden revisada SIN cambio de estado cuyo envio no es terminal
  (`delivered`/`cancelled`, o `not_delivered` con substatus de devolucion cerrada) hace 1 GET `/shipments/<id>`
  (1 por envio y por ciclo, aunque el carrito tenga varias ordenes). Misma rotacion por `meli_status_checked_at`.
- `mercadolibre.shipment._meli_resync_status_vals`: solo la parte de ESTADO de fetch_shipment (status, substatus,
  name, last_updated, tracking si faltaba, fechas de status_history). No toca costos, items, direccion ni la venta.
- `_meli_apply_shipment_refresh`: escribe en un cursor corto aparte, `FOR UPDATE SKIP LOCKED` + `lock_timeout 5s`
  (nunca espera a la txn del cron ni al import; lo tomado se reintenta en la proxima vuelta).
- Apagable sin -u: `ir.config_parameter` `meli_oerp.resync_shipment_status = 0`. Log: `orders_resync_status #618:
  ... envios consultados= cambiados= aplicados=`.
- Efecto aguas abajo: `meli_status_brief` de la venta y el cron #328 de meli_oerp_stock (`meli_shipment.status =
  delivered`) pasan a ver los envios entregados.
### 7 oct 2026 — #158 Elvimarta: vaiven de la linea de envio ENVIO-ME1 — mismo flete en la linea y en lo cobrable (v16.0.26.194)

Apilado sobre #620 (26.180). Medido en 158 (IHSA, config total=paid_amount): la linea ENVIO-ME1 oscilaba
(ML 2000015003762179: 72 cambios de total 12-15 sep) y la factura automatica del cliente salia en un minuto
con el envio en 0 (5 casos 2..7-oct). Mecanismo en origin/16-19 (26.166): `shipment_amount_cond_fix` comparaba
`amount_total` (que INCLUYE la linea actual) contra `meli_amount_to_invoice` (= paid_amount, SIN envio en ME1)
=> con linea = flete bajaba a 0; con linea = 0 el "UPDATE PRICE" reponia el flete. Cada pasada invertia.
- #620 ya saca la valvula (solo loguea). Pero `_meli_shipping_missing_in_paid` devolvia 0 si el pago trae
  `shipping_amount` — justo el caso 158: total == paid == 3.138.200 y el pago trae 205.570 de envio.
  Sin esto, lo cobrable quedaba sin el flete que la linea si lleva ("Condition not met" en confirmacion/factura).
- Criterio unico y puro: `receiver_cost.shipping_missing_in_paid` (test en tests/test_receiver_cost_pure.py).
  Con pago CON envio suma el flete solo si `|paid - total + cupon| <= 1` y la venta tiene UNA orden ML
  (pack: no se mezcla el flete de una orden con paid/total del pack). Nunca suma dos veces. Sin red.
- shipment.py sin cambios. No repara ventas ya facturadas (guard #493/#508 sigue).
- Riesgo residual sin caso medido: el tope de descuento del vendedor en meli_amount_to_invoice compara contra
  amount_total con la linea incluida.

### 3 oct 2026 — #620 T3LC: la linea de envio lleva lo que paga el COMPRADOR, no se infiere contra paid_amount (v16.0.26.180)

Medido en T3LC (config: total=paid_amount, incluir envio=always, use_payment_shipping_amount=True, cupon=full),
ventas 15-16 sep con envio a cargo del comprador (343): 138 con la linea de envio en $0, 154 cobradas, 51 cobradas
pero con `meli_paid_amount` sin el envio (conflicto al facturar). Causa: `_update_sale_order_shipping_info` ponia la
linea en 0 cuando `amount_total - meli_amount_to_invoice > 1` (`shipment_amount_cond_fix`); en ordenes ME2 cuyo pago
no trae `shipping_amount`, ML informa `paid_amount` SIN el envio (solo el camino de carrito le sumaba receiver.cost).
- Incluye el fix Olpa 462 (cherry-pick de `claude/fix-envio-receiver-subsidiado-16.0`): `receiver_cost` = receiver.cost
  menos lo que cubre el vendedor (`cost_details`) => envio gratis subsidiado = 0 para el comprador.
- `mercadolibre.shipment._meli_buyer_shipping_amount(order, config)`: UNICO origen del flete del comprador.
  `mercadolibre_use_payment_shipping_amount` (meli_oerp_multiple, default True) se respeta igual que antes:
  True = shipping_amount de los pagos aprobados; False = shipping_option.cost; en ambos, si da 0, receiver cost neto.
- `_update_sale_order_shipping_info`: la valvula ya NO baja la linea a 0 (solo loguea `MELI #620`).
- `sale.order._meli_shipping_missing_in_paid` + `meli_amount_to_invoice` (modos paid_amount/transaction_amount,
  incluir envio != never): suma el flete del comprador si no esta en paid_amount (0 si el pago trae shipping_amount,
  o si `paid - total + cupon >= flete` — carrito ya ajustado —, o si el comprador no paga envio). Nunca suma dos veces.
- No repara ventas existentes bloqueadas/facturadas (el guard #493 sigue). Las abiertas se corrigen en el proximo resync.

### 5 oct 2026 — Las ordenes ML se importan siempre como precio final IVA incluido [#486 Enerpoint] (v16.0.26.185)

**Sintoma.** Enerpoint (MX): desde el 23-sep 22:2xZ cada orden ML importada (o re-procesada en borrador) quedaba con
total Odoo = total ML x 1,16 y el control de montos de `confirm_ml` la dejaba en presupuesto (no-FULL sin confirmar).
**Causa.** `ml_product_price_conversion()` (versions.py) sólo neteaba el impuesto si `ml_tax_excluded(config)`, es decir
si `mercadolibre_tax_included='tax_excluded'`. Ese campo es el de la PUBLICACION (lista con o sin IVA): el cliente lo pasó
a `tax_included` (su lista 43 ya trae IVA, para publicarla tal cual) y con eso la importación dejó de netear; su IVA 16 %
no es `price_include` ⇒ se sumaba encima. Un campo, dos responsabilidades.
**Fix.** La conversión ya no consulta el flag: el importe de ML se netea siempre por los impuestos de venta NO incluidos
del producto (company de la conf). Con impuestos `price_include` no cambia nada; con `tax_excluded` tampoco (era la misma
rama). Sólo cambia `tax_included`/`auto` + impuesto no incluido, que era justo el caso roto (total != cobrado).
La publicación (`ml_tax_excluded` en product.py / connection_binding.py) queda igual.
**Prueba.** Datos reales de 326292 (`ML 2000015321357013`, ML 800, tax 65 16 %): price_unit 689,655, total 800,00.
Pre-corte 322799 (ML 1000) y 323269 (ML 554,40) dan lo mismo que antes. Sin migración (no toca datos).
### 1 oct 2026 — Casos especiales de confirmación y cancelación ML: E1-E4 [Tus Refacciones 431] (v16.0.26.171)

**Pedido.** FCA (1-oct, tras el pase de 431 a 26.170): "hacé los fixes necesarios para los casos especiales agregando las
opciones necesarias". Casos vistos en PROD/demo el 30-sep. Plan: `.roots/tasks/PLAN-2026-09-28-431-test-y-revision-mapeo-cancelaciones-18.md` (workspace).
- **E1 — "Confirmar siempre" (`waiting`) con ruta MTO PURA.** El hook de `stock.move.create`/`_prepare_procurement_qty`
  (contexto `meli_force_mts_product_ids`) sólo forzaba make_to_stock en reglas `mts_else_mto`; con `make_to_order` puro (la ruta
  MTO estándar de Odoo) la venta volvía a cotización. Ahora `_MELI_FORCEABLE_PROCURE = ('mts_else_mto', 'make_to_order')`.
  Y si no hay productos sin existencia/sin proveedor (MTO puro CON existencia y sin proveedor: compra igual y falla),
  `_meli_storable_products_without_seller` da los que se fuerzan (aviso: "la salida se abastece de la existencia del almacén").
  Sin opción nueva. Límite: en almacenes de varios pasos (pick+ship) la salida forzada espera existencia en Salida.
- **E2 — "Cancelaciones automáticas desde"** (`mercadolibre_cancel_auto_from`, Datetime, `res.company` + GEMELO en
  `mercadolibre.configuration`, default vacío = como antes). `meli_cancel_with_detail` llama primero a
  `_meli_cancel_hold_by_cutoff` (antes de los dos modos y de cualquier red): si ML canceló antes de la fecha ⇒ NO devolución,
  NO factura, NO cancelación; `meli_cancel_held=True` + aviso once (`cancel-held-<so>-<corte>`). Fecha comparada:
  `meli_cancel_date` nuevo (= `cancel_detail.date`, se escribe donde ya se escribía `meli_cancel_reason_code` y desde el
  `order_json` fresco) → la "fecha:" que `meli_status_detail` trae en el texto → fecha de la venta en ML
  (`meli_date_closed`/`meli_date_created`) → `date_order` (que `action_confirm` reescribe: último recurso). Respaldo conservador:
  la cancelación nunca es anterior a la venta. Filtro nuevo "MercadoLibre Cancelaciones retenidas (anteriores al corte)" (las
  retenidas también salen en "Canceladas pendientes en Odoo"). Acción de servidor "MercadoLibre: procesar cancelación ignorando
  la fecha de corte" (`action_meli_cancel_process_held`, contexto `meli_cancel_ignore_cutoff`).
- **E3 — excepciones por motivo en el modo `legacy`.** La ola 26.164 ya las cubría SÓLO en `por_estado_ml` (FULL ⇒ no mueve stock;
  pago acreditado sin reintegro, típico `pack_splitted` ⇒ sin devolución ni NC, retiene). En `legacy` (default) no: FULL validaba
  la devolución (en 18/19 el guard "sin cantidades" mira la cantidad ENTREGADA, > 0) y `pack_splitted` devolvía + NC. Corrección
  por default (sin opción): FULL ⇒ `_meli_return_done_pickings` no crea devolución (aviso once `ret-full-<so>`), en los dos modos;
  `pack_splitted` (código o texto) en legacy ⇒ `_meli_cancel_pack_splitted_legacy`: sin devolución ni NC; cancela sólo si no hay
  salida hecha ni factura publicada, si no queda abierta con aviso "ACCIÓN REQUERIDA … buscar la venta gemela" (once).
- **E4 — "Monto correcto, listo para confirmar venta."** se posteaba en cada reintento del cron (prod 431: 4 veces en 25 min).
  Ahora once (`confirm-ready-<so>`) y no se repite si la venta ya tiene el texto viejo sin marca.
**Test (Odoo 18 local, bases t18_431ce = 26.171 / t18_431ce_ctl = 26.170, mismo script).** E1 MTO puro waiting sin stock/sin prov
⇒ sale + OUT confirmed + 0 compras + 1 aviso (ctl: cotización) · con stock/sin prov ⇒ OUT assigned (ctl: cotización) · con prov,
confirm default y mts_else_mto = ctl. E4 4 pasadas ⇒ 1 aviso (ctl 4). E2 corte 30-sep 22:06Z: cancelada 10-sep (texto, order_json
o venta) ⇒ retenida, 0 devoluciones, 1 aviso en 2 pasadas; por_estado_ml retenida sin red; cancelada 1-oct y sin corte = ctl;
acción manual ⇒ cancela + devolución; cuenta vacía + compañía con corte ⇒ retenida. E3 FULL ⇒ 0 devoluciones (ctl 1);
pack_splitted salida hecha ⇒ abierta, 0 devoluciones (ctl devolución + cancela); con factura ⇒ 0 NC (ctl 1); sin salida y
buyer_cancel_express = ctl.
**Port.** Mismo delta que 18.0 (md5 idéntico del diff de models/ y views/). py_compile + XML OK. NO corrido en Odoo 16.0: 18.0 sí (ver fixes-log 18.0). Odoo 17 local no instala desde cero ni en el control 26.170 (wizard_sales.xml de meli_oerp_multiple: campo 'name' inexistente en mercadolibre.orders.import, preexistente).

### 30 sep 2026 — Venta ML sin existencia: opción por cuenta "Venta sin existencia al confirmar" [#645 Tus Refacciones 431] (v16.0.26.170)

**Pedido.** Mario (431), tras la call del 30-sep: la venta ML sin existencia NO debe quedar en cotización (lo que hacía
26.163/#585 cuando la compra fallaba): quiere lo estándar — venta confirmada y salida "En espera" aunque la compra no se pueda
generar (sin precio de proveedor, regla `mts_else_mto` de SC_NL).
**Qué.** Selection `mercadolibre_order_confirm_no_stock_mode` en `res.company` y GEMELO en `mercadolibre.configuration`
(meli_oerp_multiple), mismo default `confirm` (bug #453). Leída con `_meli_cancel_setting` (la cuenta manda).
- `confirm` (default): camino 26.165 sin cambios (control origin 26.166 = mismos conteos).
- `waiting`: si `action_confirm` falla, `_meli_confirm_waiting_retry` reintenta en savepoint con contexto
  `meli_force_mts_product_ids` (productos sin proveedor, o sin stock si no hay sin proveedor): `stock_move.py` hace que los moves
  de reglas `mts_else_mto` de esos productos queden make_to_stock (16/17: `create` corrige el `make_to_order` de `_run_pull`;
  18/19: `_prepare_procurement_qty` devuelve 0 y `procurement.group` lo saltea). Venta `sale` + OUT confirmado/en espera + aviso
  once (`confirm-waiting-<so>-<hash>`). Si el reintento deja moves draft sin albarán o falla ⇒ vuelve al camino #585 (cotización).
  Los productos con proveedor siguen comprando (venta mixta: compra sólo del que tiene proveedor).
- `quotation`: `_meli_confirm_block_no_stock` antes de `action_confirm`: faltantes de `free_qty` en el almacén de la venta
  (UdM del producto, líneas agregadas por producto) ⇒ no confirma, `{'error': ...}`, aviso once (`confirm-nostock-<so>-<hash>`)
  con producto, pedido, disponible y faltante. La próxima pasada confirma sola si ya hay existencia.
**Decisiones.** No se consideran: servicios, consumibles no almacenables (`is_storable`/`type=='product'` según `_fields`),
triangulación (referencia `DSTR_` o ruta con regla destino cliente `buy`/origen proveedor = dropship). Kits (BoM phantom): se
miran los COMPONENTES (`_bom_find` + `explode`); si no se puede explotar, el kit se mide como producto.
**Test (Odoo 18 local, base t18_645).** confirm A/B/D = control origin · waiting W1 sin stock/sin prov ⇒ sale + OUT confirmed + 1
aviso + 0 compras (3 pasadas = 1 aviso) · W2 con prov ⇒ sale + OUT + 1 compra · W3 con stock ⇒ OUT assigned · quotation Q1 ⇒ draft
+ 1 aviso (2 pasadas), llega stock ⇒ sale · dropship/DSTR_ ⇒ sale · UoM docena ⇒ faltan 2 · kit ⇒ faltante del componente.
16/17/19: mismo código (py_compile), no corridos en Odoo.
### 5 oct 2026 — FIX fecha límite de despacho vacía: `/shipments/{id}/sla` (v16.0.26.188) [#431 Tus Refacciones]
**Archivos:** `models/shipment.py` (`fetch_shipment`), `models/orders.py`, `views/orders_view.xml`, `migrations/16.0.26.188/pre-migrate.py`

- **Bug (medido en prod 431, 5-oct):** `estimated_handling_limit` vacío en 0/725 envíos de 3 días ⇒ `sale.order.meli_handling_limit`
  ("Límite despacho ML") y su badge de estado no mostraban nada. ML dejó de mandar `estimated_handling_limit` en `/shipments/{id}`
  (ni `lead_time` ni `shipping_option`, tampoco con `x-format-new` ni en `/lead_time`).
- **Fix:** en `fetch_shipment`, si la fecha no vino y el envío está por despachar (`pending`/`handling`/`ready_to_ship`),
  `GET /shipments/{id}/sla` (timeout 5 s) → `expected_date` (→ UTC naive con `ml_datetime`). 404/sin fecha ⇒ log info;
  excepción/timeout ⇒ warning; en ambos casos el campo queda como estaba y el fetch sigue.
- `sale.order.meli_handling_limit` pasa a **almacenado + índice** y se agrega como columna **opcional oculta** en la lista de
  pedidos/presupuestos (17+: `sale.sale_order_tree`; 16: `sale.view_order_tree` y `sale.view_quotation_tree`).
- **Probado** (Odoo 18 local): JSON real del envío 48177776750 ⇒ `2026-10-07 00:00:00` UTC (= 6-oct 18:00 -06:00, lo que ve el vendedor en ML).


### 30 sep 2026 — Build de flota 26.166 (v16.0.26.166)

Sin cambios de codigo en meli_oerp. El build 26.166 es el fix de meli_oerp_multiple `_process_notification_order`
(la notificacion reasignada a su cuenta duena se procesaba con la compania/config de OTRA cuenta => "You must set a
warehouse on your sale order to proceed"; Score 361). Sube por la regla del build unico de flota.

### 29 sep 2026 — Build de flota 26.165 (v16.0.26.165)

Sin cambios de codigo en meli_oerp. El build 26.165 es el fix de la migracion `19.0.26.111` de meli_oerp_multiple
(relleno `conn_id` chocaba con los UNIQUE de bindings, Score 361). Sube por la regla del build unico de flota.

### 29 sep 2026 — Ola de cancelaciones integrada: cancel-v2 + #585 en una sola rama [#431 TusRefacciones] (v16.0.26.164)

**Qué.** `claude/ola-cancelaciones-16.0` = `origin/16.0` + merge de `claude/mapeo-cancelaciones-v2-16.0` (26.162) + merge de
`claude/585-confirm-savepoint-16.0` (26.163). Build único de la ola **26.164** (max del suite 26.163 + 1) en meli_oerp,
meli_oerp_accounting y meli_oerp_multiple × 16/17/18/19. `models/orders.py` se unió sin conflicto de texto; verificado que el
resultado = v2 + exactamente el delta del #585 (y viceversa), sin métodos duplicados, y que `confirm_ml` conserva el tramo de
cancelación de v2 con los cortes `{'error'}` del #585 después de cada `meli_confirm_order`. Conflictos sólo en manifest y en este
archivo (unión). Migración OLA3 renombrada a `16.0.26.164` (ver migrations.md).

### 29 sep 2026 — La confirmación ML ya no deja ventas confirmadas sin entrega [#585 Tus Refacciones 431] (v16.0.26.163)

**Síntoma.** Ventas ML en `sale` con el `stock.move` en `draft` y sin albarán, sin aviso (431: 271 ventas en 21 días).

**Causa.** `action_confirm()` escribe `state='sale'` y después lanza el abastecimiento. Con la regla `mts_else_mto` sin
existencia pasa a COMPRAR; sin precio de proveedor válido la compra lanza `UserError` ("No existe un precio de proveedor
coincidente…"). `confirm_ml` la atrapaba en su `except Exception` **sin savepoint** ⇒ quedaba la mitad escrita. El post-check
"confirmada sin albarán" filtraba `state not in ('cancel','draft')` ⇒ tampoco avisaba.

**Fix.** `meli_confirm_order` → `_meli_action_confirm_safe`: `action_confirm()` dentro de `with self.env.cr.savepoint():`.
Si falla: la venta vuelve a cotización, aviso UNA vez en el chatter (`meli_message_post` once_key
`confirm-fail-<so>-<hash del error>`) nombrando el/los producto(s) sin existencia y sin proveedor seleccionable
(`free_qty` del almacén + `_select_seller`), y se devuelve `{'error': <motivo>}`; `confirm_ml` corta ahí (no entrega ni
factura). Errores de concurrencia (40001/40P01/55P03) sin aviso: el cron reintenta. Compatible con `MeliCommit`
(= `flush_all`, no commitea) y `Autocommit` (no-op); sin red dentro del savepoint. Post-check: moves `draft` sin albarán
⇒ aviso once (`confirm-draft-moves-<so>`), sin autorreparar (relanzar puede generar una compra).
Nueva acción de servidor **"MELI: Relanzar abastecimiento"** (`action_meli_relaunch_procurement`): por venta, en savepoint,
`_action_confirm()` + `_action_assign()` de los moves draft sin albarán; resultado en el chatter. No se corrió en ningún cliente.

**Tests.** Odoo 18 local (base propia, `purchase_stock`, ruta `mts_else_mto` + Comprar), llamando `confirm_ml` como el cron. ANTES (origin/18.0 26.159): venta sin stock y sin proveedor ⇒ `ret={'error': ...}`, `state=sale`, 1 move `draft`, 0 albaranes, 0 avisos; 2ª pasada `ret={}` y sigue sin aviso. DESPUÉS: `state=draft`, 0 moves, 0 albaranes, 1 aviso (2ª pasada: sigue 1). Con stock ⇒ `sale` + 1 albarán `assigned` (igual que antes). Sin stock CON proveedor ⇒ `sale` + 1 albarán + 1 compra. Venta ya rota: post-check 1 aviso en 2 pasadas; relanzar sin stock ⇒ queda igual + aviso; con stock ⇒ 1 albarán, 0 draft. En 16.0: el diff es idéntico al de 18.0 (mismo md5) y compila; **no corrido en un Odoo 16**.

**Ojo al deployar.** El post-check avisa una vez en cada venta ya afectada que vuelva a pasar por `confirm_ml`.

### 29 sep 2026 — Cancelaciones decididas con la FOTO FRESCA de ML (opt-in `por_estado_ml`) + parte 2 [#431 TusRefacciones] (v16.0.26.162)

**Pedido.** FCA, 29-sep 11:16Z: *"basar el mapeo de cada tipo de cancelación a parámetros fundamentales, consultando los
status actualizados de la orden y pagos y envíos de meli ANTES de accionar"*. Decisiones del mismo día: a) NC por lo
REINTEGRADO; b) en tránsito ESPERAR el retorno; c) v1 sin claims. Plan: `.roots/tasks/PLAN-2026-09-28-431-test-y-revision-mapeo-cancelaciones-18.md` (workspace).

**Opt-in.** `mercadolibre_cancel_mode` = `legacy` (default, comportamiento histórico) | `por_estado_ml`, en `res.company` y GEMELO
en `mercadolibre.configuration` (meli_oerp_multiple, bug #453): con cuenta de conexión manda el de la CUENTA.

**Diseño.** `models/cancel_decision.py` es PURO (sin Odoo, sin red): `build_cancel_context()` normaliza GET /orders (una por orden
del pack) + GET /shipments; `meli_cancel_decide(ctx, odoo_state, config)` devuelve mercadería / factura / monto NC / venta / texto.
`sale.order._meli_cancel_context()` hace la red ANTES de escribir (timeout 10 s, reusa el `order_json` fresco del llamador, caché
60 s en `cr.cache` porque confirm_ml + import llaman 2 veces por pasada). **Foto incompleta ⇒ no se acciona** (aviso once_key).
Filas: envío nunca salió/volvió ⇒ devolución si el OUT está done · en tránsito ⇒ ESPERAR (`meli_cancel_waiting_return`, filtro
"Cancelación esperando retorno"; `orders_resync_status` las re-decide) · entregado/FULL ⇒ sin stock · sin envío o desconocido ⇒
config · pago reintegrado ⇒ NC total si reintegro ≥ facturado − 1, **parcial ⇒ a mano** (el core sólo revierte la factura entera) ·
aprobado sin reintegro (pack_splitted) ⇒ manual + aviso, venta abierta si hay entrega/factura · nunca acreditado ⇒ cancelar
borrador / NC · pago no reconocido ⇒ `mercadolibre_invoice_cancel_mode` · ML ya no dice `cancelled` ⇒ no se acciona.
Chatter: la foto y la fila, una vez por decisión distinta; `meli_cancel_decision` guarda la última.

**Parte 2 (los DOS modos).** `_meli_unresolved_posted_invoices()` excluye la factura ya revertida por NC publicada ⇒ la venta pasa a
`cancel` en vez de quedar eterna con un aviso falso. Refactor sin cambio: pasos 3-5 → `_meli_cancel_finish()`.

**Migración.** La siembra OLA3 se renombra `16.0.26.149` → `16.0.26.162`: bases ya en 26.150–26.159 (origin) nunca la habrían corrido. Idempotente.

**Tests.** `tests/test_cancel_decision_pure.py` (20 filas + 4, sin Odoo) · integración en meli_oerp_accounting (14 casos, red mockeada).
Odoo 18 local: 14/14 + 13/13 existentes, 27/27 con multiple instalado; control mutante (en tránsito→devolver) ⇒ FAIL como debe;
11 casos legacy: 8 idénticos a 26.149, d/e/k cambian sólo por NC idempotente (3→1) + parte 2 (sale→cancel). Odoo 17 local: 14/14 y
los 11 legacy iguales a 18. 16.0 y 19.0: sólo py_compile + tabla pura (sin core local usable).
**Sólo 16.0.** El redrain local #494 (`_orders_redrain_pending_cancels`, "0 llamadas a la API") llama con
`meli_cancel_offline=True`: con `por_estado_ml` la venta no se decide ahí (sin foto no hay decisión); con `legacy`, igual que antes.

### 24 sep 2026 — Mapeo de cancelaciones: la devolucion sobrevive a la cancelacion + el motivo se vuelve un dato [#607 PetMarkt, #530 R&D] (v16.0.26.142)

**Pedido.** FCA, 24-sep: *"cerremos la implementacion nueva de Mapeo de cancelaciones a acciones"*.
Diseno: `.roots/tasks/PLAN-2026-09-15-meli-cancelaciones-mapeo-casos-vs-acciones.md` (3 olas).

**OLA 1.2 — EL ORDEN ERA EL BUG.** `meli_cancel_with_detail()` creaba la devolucion en el paso 1 y
llamaba a `_meli_action_cancel()` en el paso 4. El `action_cancel()` del core
(`sale_stock/models/sale_order.py`) cancela `picking_ids.filtered(lambda p: p.state != 'done')`
⇒ **la devolucion nacia y moria en el mismo segundo**, y el chatter le decia al cliente
*"Devolucion creada automaticamente"* sobre stock que nunca se movio. De 4 devoluciones automaticas
observadas sobrevivio **una** (`MLF/IN/00973`), y solo porque su orden **no** se cancelo: no habia
ningun camino en el que las dos cosas salieran bien.
**El fix es validarla DENTRO del paso 1**, antes del paso 4. Validar despues no sirve: la cascada la
agarra igual. El estado destino lo zanjo el cliente (PetMarkt 393, ticket #607): *"que pasen
automaticamente a estado Hecho al momento de procesarse la cancelacion"*.

**OLA 2 — `mercadolibre_return_mode`, el eje MERCADERIA como politica.** Espejo del patron de
`mercadolibre_invoice_cancel_mode` (que cubria el eje CONTABLE y era **el unico eje modelado**):
`none` (no crear) · `draft` (crear sin validar = el comportamiento historico) · `done` (crear y
validar) — **default `done`**, para no repetir el defecto actual.
⚠️ **Declarado en los DOS modelos**: `res.company` (aca) y `mercadolibre.configuration`
(`meli_oerp_multiple`), con el MISMO default. Cuando hay cuenta de conexion, `_get_config()` devuelve
la `mercadolibre.configuration`, y un campo que solo vive en `res.company` cae al
`in config._fields` → False y **la opcion queda apagada en silencio**. Es el bug del #453, y el
mismo que se volvio a medir el 24-sep en Dannok (#587).

**OLA 3 (mitad estructural) — `meli_cancel_reason_code`.** El `cancel_detail.code` de ML se
concatenaba como TEXTO dentro de `meli_status_detail` (un `fields.Text`), asi que el motivo de la
cancelacion **no se podia filtrar, ni agrupar, ni usar en una regla**. Ahora hay un `Char` indexado
poblado en los 3 sitios que escriben `meli_status_detail` desde un `cancel_detail`
(`prepare_sale_order_vals`, `update_order_status`, `orders_resync_status`), + agrupado y campo de
busqueda en las dos search views de Ventas. **`meli_status_detail` se sigue escribiendo igual**: el
campo es ADITIVO.
⛔ **La MATRIZ motivo x tipo logistico x estado de factura → accion NO se implemento**: cambia el
comportamiento por defecto de toda la flota y la decide FCA. Va propuesta en
`.roots/tasks/PLAN-2026-09-24-meli-keeper-cerrar-mapeo-cancelaciones.md`.

**Refactor sin cambio de comportamiento.** El bloque de validacion de pickings salio de
`meli_deliver()` a `_meli_validate_picking()` **verbatim** (incluye los wizards
`stock.immediate.transfer` y `stock.backorder.confirmation`), para que la entrega automatica y la
validacion de la devolucion usen **un solo** camino probado.

**Numeracion.** 26.142 = max(todo el suite) + 1. Medido contra `origin` el 24-sep: `meli_oerp`
**26.138** en las 4 series, `meli_oerp_multiple` **26.140** en las 4, y ya habia `origin/claude/*`
declarando **26.141** (`olpa-462-import-vincula-clones-*`, `factura-al-confirmar-19.0`). Mismo numero
en `meli_oerp` y `meli_oerp_multiple` por ser release de flota.

**Migracion SI.** `migrations/16.0.26.142/post-migrate.py` siembra `meli_cancel_reason_code` sobre el
historico parseandolo del texto de `meli_status_detail`. Sin esa siembra el agrupado nuevo arrancaria
casi todo en "None" y se leeria como que el dato no existe — el mismo modo de falla documentado en la
migracion 26.95 del #494. Idempotente, no toca `meli_status_detail`.

**Lo que NO entro y por que.** La OLA 1.1 (`m.scrapped`) **ya estaba landeada desde el 22-sep**
(26.129, #409 Mocoroa) y resuelta mejor de lo que pedia el plan: el guard se resuelve contra
`_fields` (`scrapped` en 16/17/18, `scrap_id` en 19) en vez de renombrar. El fix #494
(`_meli_action_cancel`) **ya estaba en `origin`** en las 4 series. Los dos figuraban como pendientes
en la medicion del 23-sep porque se buscaron por una cadena que ya no era el objeto.

---

### 23 sep 2026 — Landing de la tanda 26.127 + 26.129 sobre 26.133 [#492/#577, #409, #615] (v16.0.26.134)

**Qué entró.** Tres fixes que estaban listos en ramas `claude/*` sin mergear, más el #615 que ya
estaba en `origin/16.0`:

| build de origen | qué | ticket |
|---|---|---|
| 26.127 | `video_id` vacío ya no viaja en el body del alta ni del update: ML pasó a rechazarlo (*"The field video_id must have at least 3 characters"*) | #492 Enerpoint / #577 ROEN |
| 26.129 | el guard de devoluciones resolvía `stock.move.scrapped` por nombre fijo; ahora lo resuelve contra `_fields` (`scrapped` en 16/17/18, `scrap_id` en 19) | #409 Mocoroa |
| 26.133 | reclamos ML no sincronizaban (selection con valores supuestos) + `_compute_meli_messages_link` con `.com.ar` fijo | #615 ROEN |

**Numeración.** 26.134 = max(todas las series de todos los módulos `meli_oerp*`, ramas locales y
`origin/*`) + 1. El máximo medido era **26.133** (`meli_oerp origin/{16,17,18,19}.0` y las cuatro
`claude/615-reclamos-links-*`); el segundo, `meli_oerp_multiple origin/19.0` en 26.132. Mismo número
en las cuatro series por ser release de flota. Los conflictos de `__manifest__.py` de cada merge se
resolvieron **conservando el más alto** y el número final lo pone este commit: bajarlo habría dejado
el `-u` sin correr, sin error y sin log.

**Duplicado resuelto.** `claude/535-scrapped-19.0` (26.118) arreglaba el MISMO bug que
`claude/409-return-scrap-id-*` (26.129), reemplazando `m.scrapped` por `m.scrap_id` a pelo. Se
descartó: sirve a 19.0 y sólo a 19.0 — en 16.0 `scrap_id` no existe, así que forward-portarla
rompía. La rama no se borró.

**No se mergeó `claude/video-id-omitir-vacio-19.0`** (48b236d8): es el mismo parche que 23d39322,
que ya venía en `origin/19.0`. Verificado comparando los dos diffs sobre `models/product.py`.

**Sin migración.** Ninguno de los tres fixes toca esquema ni datos persistidos: son cambios de
código y un `Selection` que amplía valores. No hace falta script en `migrations/`.

---

### 23 sep 2026 — CORRECCIÓN del anterior: la llamada no ocurría, la función no fallaba [acct 502] (v16.0.26.131)

**Qué pasó.** La 26.130 se deployó a producción de 502 y **no arregló el caso**. Medido tras el
reinicio: de 13 órdenes nuevas, las **5** que eran pack con cupón quedaron en
`discount_seller_amount = 0`; las simples resolvieron bien (3.415 a 88.494). Y las de pack **no
dejaron ni una línea en el log** — ni la de éxito ni la del fix nuevo.

**La causa del error de diagnóstico.** La 26.130 arregló el **interior** de
`_fetch_order_discounts()` suponiendo que ML respondía sin `details` para los miembros de pack. Eso
era **inferido del corte perfecto 2.937/0, no leído de la API** — y era falso. La verdad es que a
los packs **nunca se les llamaba la función**: el call-site está guardado por
`if order and order.coupon_amount > 0`, y para un miembro de pack ML **no manda `coupon` en el JSON
de la orden**: llega como **fee del pago** y se escribe ~600 líneas más abajo. Al pasar por el
guard, `coupon_amount` valía 0.

🔑 **La lección: un patrón perfecto en los datos prueba que HAY un mecanismo, no CUÁL es.**

**El fix.** El guard pasa a admitir el pack aunque el cupón siga en 0:
`if order and (order.coupon_amount > 0 or (order.pack_id and not order.discount_seller_amount))`.
Tiene que ser **ahí y no después**: `_set_product_unit_price()` arma el precio de la línea más abajo
pero **antes** de que el bucle de pagos cargue el cupón, así que resolverlo al final deja el pedido
a precio pleno en esa pasada. Se agrega además una **red de seguridad** en el bloque del cupón: si el
importe se conoció recién en el bucle de pagos y el descuento quedó en 0, se resuelve con los cargos
ya escritos, para que la siguiente sincronización lo aplique.

**Lo que la 26.130 sí dejó bien** (se conserva): el fallback ya no multiplica el descuento por la
cantidad de órdenes del pack, y hay red si ML deja de mandar `details`.

---

### 22 sep 2026 — El descuento de cupón del vendedor nunca se registraba en packs [acct 502 Shoppy] (v16.0.26.130)

**Origen:** ticket **#603** de Shoppy (502), 14-sep: *"se aplican cupones en la transacción que no
impactan en el detalle del pedido, generando una discrepancia entre lo facturado y lo cobrado"*.
Cuatro de los cinco pedidos de ejemplo que dio el cliente eran **packs**.

**La causa:** `_fetch_order_discounts()` (`models/orders.py`) pedía
`/orders/<order_id>/discounts` y, si la respuesta no traía `details`, hacía **`return` en
silencio** — sin llamar al fallback, que sólo corría dentro del `except`. Para una orden que es
**miembro de un pack**, ML no publica el detalle en el endpoint de la orden: lo publica a nivel del
**pack**. Resultado: `discount_seller_amount` quedaba en `0`, `_set_product_unit_price()` no
restaba nada, y el pedido salía a precio pleno aunque el vendedor hubiera financiado el cupón.
El call-site (`orders.py`, `if order and order.coupon_amount > 0`) **no** tiene guarda de pack:
entra igual para las dos formas, así que la diferencia estaba en la respuesta de ML.

**Medido en producción de 502 ANTES del fix** (XMLRPC read-only):

| | en PACK | orden simple |
|---|---|---|
| `discount_seller_amount = 0` | **2.937** | 116 |
| `discount_seller_amount > 0` | **0** | **1.771** |

Corte perfecto: **ninguna** orden de pack registraba el descuento y **ninguna** orden simple
fallaba por esta vía. Universo: 30.813 órdenes, 4.204 con cupón, 4.867 cargos
`coupon`/`account_from=collector` (el vendedor financia) contra 5.722 `account_from=ml`.

**El fix:**
1. `_seller_discount_from_discounts_endpoint()` nuevo — aísla la lectura del endpoint y devuelve
   **`None`** cuando ML responde sin `details`. `None` ≠ `0.0`: uno es *"no hay dato acá"* y el otro
   *"lo financia ML entero"*. Confundirlos era el bug.
2. `_fetch_order_discounts()` resuelve en cascada, de la fuente más fuerte a la más débil:
   endpoint de la **orden** → endpoint del **pack** (si `pack_id`) → **cargos guardados en la base**.
3. `_estimate_seller_discount_from_charges()` pasa a recorrer `self.payments` (los pagos de **esta**
   orden) en vez de `self.sale_order.meli_orders`. La versión anterior sumaba los cargos de **todas**
   las órdenes del pedido y asignaba el total a cada una: en un pack de 2, `_set_product_unit_price`
   lo restaba dos veces. También deja de exigir `sale_order`, que no hace falta: el cargo cuelga del
   pago de la orden.

**Verificación previa al deploy** (simulación contra los datos reales de 502, sin escribir nada):
sobre 300 órdenes de pack con el descuento en `0`, el camino nuevo calcula un monto **> 0 en las
300**. En los ejemplos revisados el monto coincide exactamente con `coupon_amount` (el vendedor
financia el cupón entero). Y dos órdenes del mismo pack `2000013939596479` dan **317,49** y
**711,39** por separado — con el fallback viejo cada una se habría quedado con **1.028,88**.

**Lo que NO cambia:** el tri-estado `meli_coupon_invoice_mode` (`full` / `product_discount` /
`separate_line`) sigue gobernando **sólo** la parte del cupón que financia ML, y no se toca. Los
cupones financiados por ML siguen sin afectar el precio, que es lo correcto (vendedor *made-whole*,
caso #433 Elvimarta).

**Alcance:** el defecto está en el source de las cuatro versiones. Se escribe primero en **16.0**
(la versión de quien lo reportó) y el port a 17/18/19 va **después** de verificarlo en producción.

---

### 17 sep 2026 — GTIN/SELLER_SKU nunca generan variantes [acct 409 Home I Cuadrado] (v16.0.26.102)

**Origen:** consulta del cliente 409 sobre variantes (ticket #599), trabajada en vivo con FCA el
16-sep. Su categoría de cables **`MLA455454`** declara de variación **exactamente dos** atributos:
`CABLE_JACKET_COLOR` y **`GTIN`**. Esa instancia tenía **197 plantillas** con el GTIN como línea de
atributo.

**La causa:** `meli_default_create_variant()` (`models/product_attribute.py`) decide con la regla de
ML — `not hidden and variation_attribute`. ML manda el GTIN con `variation_attribute=True` y
`hidden=False`, así que el módulo lo promovía a `create_variant='always'`. **En Odoo el GTIN es el
`barcode` de la VARIANTE**, no una característica: cada código distinto abre una variante.

`SELLER_SKU` se salvaba **de casualidad**: ML lo manda `hidden=true`. Si ML cambiara ese flag rompe
igual, así que entra a la lista y no se deja librado al flag.

**Qué se hizo:**
- `meli_attributes_never_variant = ("GTIN","SELLER_SKU")` + `meli_attribute_is_never_variant()` en
  `models/versions.py` — **una sola definición compartida**.
- Se aplica en **los DOS lugares** donde vivía la misma regla: `meli_default_create_variant()` (el
  importador) y `fix_attribute_create_variant()` (`models/category.py`, el botón). Parchar uno solo
  hace que el botón vuelva a promover lo que el importador ya dejó bien.
- El caller de `category.py` pasa ahora el `att_id` de ML **explícito**: `attrs_field` sólo lo trae
  en la rama de `create`, y sin él la lista negra no puede decidir.

**La rama inversa del botón NO está en esta rama.** Vive sólo en 19.0 y está en prueba; se
backportea cuando tenga uno o dos días de uso real (regla de FCA, 17-sep). Se trae con un
cherry-pick del commit de 19.0.

⚠️ **AL ACTUALIZAR UN CLIENTE, MIRAR ESTO:** el fix evita que el problema se **cree**, pero **no
cambia solo** los atributos que ya quedaron en modo variante. Para saber si una instancia está
afectada:
```sql
select pa.id, pa.name, pa.create_variant, mca.att_id
  from product_attribute pa
  join mercadolibre_category_attribute mca on mca.id = pa.meli_default_id_attribute
 where mca.att_id in ('GTIN','SELLER_SKU') and pa.create_variant = 'always';
```
Si aparece algo, **no se toca sin hablarlo con el cliente**: cambiar una línea de atributo **borra y
recrea las variantes** de esas plantillas.

---

### 23 ago 2026 — `disable_cancel_warning_enabled = False`: la cancelacion FINGIA cancelar — v26.97 `[#494 Shoppy 502]`

**El defecto.** `models/versions.py` traia `disable_cancel_warning_enabled = False` y los cuatro call
sites hacian `with_context(disable_cancel_warning=disable_cancel_warning_enabled).action_cancel()`.
En el core de Odoo **16/17/18**:

```python
def _show_cancel_wizard(self):
    if self.env.context.get('disable_cancel_warning'):
        return False
    return any(so.state != 'draft' for so in self)
```

Con la clave en `False` el guard **no corta** ⇒ `action_cancel()` **devuelve el dict de la accion de
ventana del wizard `sale.order.cancel`** y **no cancela**. Desde un cron nadie abre esa ventana.
**Ninguna venta confirmada se cancelaba.** Solo las de borrador, que no pasan por el wizard — por eso
`test_cancel_draft_order` era el unico de su familia que pasaba.

**Y es peor que un error, porque no lo parece:** no lanza excepcion, no loguea nada, y el paso 5 de
`meli_cancel_with_detail()` posteaba el motivo en el chatter **pasara lo que pasara**. Quedaba escrito
*"Orden cancelada por MercadoLibre"* sobre una venta viva. Un rastro de haber hecho el trabajo es lo
que hace que un defecto sobreviva meses. Es **independiente** de
`mercadolibre_invoice_cancel_mode='manual'`: ocurre con cero facturas de por medio.

**Por que estaba en `False` — averiguado, no supuesto.** Nacio en **`True`** en `3995cfe3` *"Up 25.20
cancel with disable_cancel_warning"* (18-sep-2025). Lo invirtio `d96e0d27` *"Upgraded 18.0.25.29"*
(7-nov-2025, y sus gemelos por rama `0e985d4a` en 16.0, `c143ba0d`, `d0eaffe6`, `7f39ceb2`, `63c6eda0`):
un commit grande que en el **mismo movimiento** (a) reemplazo los `disable_cancel_warning=True`
literales de los 4 call sites por la constante y (b) puso la constante en `False`, junto con
`price_list_apply_tax = True`. O sea: **no fue una decision de comportamiento, fue un default puesto
al reves en un refactor mecanico**, y el nombre lo habilito — `disable_cancel_warning_enabled` es un
doble negativo que se lee natural como *"¿esta activo el aviso de cancelacion?"*, y `False` suena a
"no avisar" cuando significa exactamente lo contrario.
La prueba independiente: **`meli_oerp_multiple` nunca paso por ese refactor** y sigue con
`disable_cancel_warning=True` literal (`wizard/wizard_orders_actions.py:724` y `:727`). La intencion
original esta a la vista.

**El fix.**
- *`versions.py`*: la constante vuelve a `True`, **documentada** con el doble negativo, la historia y
  el efecto de cada valor. Se conserva el nombre porque `versions` se importa con `*`.
- *`sale.order._meli_action_cancel()`* (nuevo): fuerza `disable_cancel_warning=True` **siempre**, sin
  leer la constante — la correccion no puede depender de un global que cualquiera vuelve a apagar —,
  **distingue dict de bool**, y si vuelve un dict cae al camino interno `_action_cancel()` (el mismo
  que ejecuta el boton del wizard) y **verifica `state == 'cancel'`**. Devuelve bool.
- *`meli_cancel_with_detail()`*: usa el helper, **devuelve bool**, y postea el `cancel_msg` **solo si
  la venta quedo cancelada**. Si no, deja un aviso explicito con `once_key`. El camino de factura
  publicada sin resolver ahora devuelve `False` en vez de `None`.
- *`sale.order.cancel.wiz.meli.cancel_order()`* (la accion manual "Desbloquear y Cancelar"): tenia el
  mismo defecto y tampoco cancelaba nada; pasa por el helper.

**Alcance por version.** 16.0 / 17.0 / 18.0: **bug activo**, mismo core. **19.0**: el core **elimino**
el wizard y la clave (`action_cancel()` llama siempre a `_action_cancel()`), asi que ahi **no hay bug**;
igual se alinea la constante y el helper, que en 19 es correcto y deja las 4 versiones identicas.

**Tests.** `tests/test_meli_cancel.py` pasa de **5/10** a **14 tests**. Se arreglaron los **3 errores de
fixture** que morian en `invoice.action_post()` con *"El diario requiere un tipo de documento"*: la
localizacion AR exige `l10n_latam_document_type_id` y el test no lo seteaba, asi que **ni siquiera
llegaban al codigo del #494** y su ERROR se leia como si el #494 estuviera roto. Helper `_post_invoice()`
(resuelve el tipo de documento si l10n_latam esta instalado; en instancias sin la localizacion es un
`action_post()` normal) + responsabilidad AFIP en el partner del fixture. Se agrego el **control
negativo** que reproduce el defecto contra el core (`action_cancel()` sin contexto devuelve dict y la
venta NO queda cancelada) y el test de que **el chatter no afirma una cancelacion que no ocurrio**.

---

### 23 ago 2026 — la cancelacion de ML que no se podia aplicar salia de la cola PARA SIEMPRE — v26.95 `[#494 Shoppy]`

`orders_resync_status` (el cron de re-sync de estado del #475) escribe `order.status = 'cancelled'` en
cuanto ML lo informa, y **su propio dominio de barrido excluye** `("status","not in",("cancelled","invalid"))`.
Si en esa misma pasada `meli_cancel_with_detail()` abortaba — el caso normal cuando ya hay factura
publicada sin resolver, que en Shoppy es el **100%** de los casos — la venta quedaba viva y el pedido
ML **no volvia a entrar al barrido nunca**. Mismo patron que
[[meli-estado-de-error-saca-la-publicacion-de-la-cola-para-siempre]].

El unico rastro eran (a) un aviso en el chatter con `once_key`, o sea **una sola vez**, y (b) el banner
del formulario, que exige abrir las ventas **de a una**. Con 96 ventas en esa situacion, eso no es
observabilidad.

- *Fix 1 (el limbo):* `mercadolibre.orders._orders_redrain_pending_cancels()`, segunda pasada **local**
  al final de cada ciclo del cron: busca en la base los pedidos ML `status='cancelled'` cuya venta sigue
  en `draft/sent/sale/done` y los vuelve a pasar por `meli_cancel_with_detail()`. **Cero llamadas a la
  API.** Idempotente: si la factura sigue publicada el helper vuelve a abortar sin efectos (los avisos
  ya estan protegidos por `once_key`). Ventana `mercadolibre_cron_orders_redrain_days` (default 90,
  `0` = off). El backlog que sigue trabado se emite como **WARNING**, no como info — que es exactamente
  el defecto que le costo meses a este mismo cliente en el #521.
- *Fix 2 (paridad de estado):* `update_order_status()` escribia `sorder.meli_status = 'cancelled'`;
  `orders_resync_status()` **no**. Como `meli_status` es stored y solo se refresca via el compute no
  almacenado `_meli_status_brief` (o sea al abrir el registro), el banner
  `meli_cancel_pending_banner` y cualquier filtro por `meli_status` **mentian** hasta que un humano
  entrara a la venta. Ahora las dos rutas lo escriben.
- *Fix 3 (que el cliente pueda auditarlo el):* campo `sale.order.meli_cancel_pending`
  (compute+store+index) + filtro **"Cancelado en ML, vivo en Odoo"** en las dos vistas de busqueda de
  ventas. Hasta ahora ese listado se armaba a mano en CSV (10/8, 19/8, 21/8) y **el numero cambiaba con
  el criterio de quien lo armaba** (72 -> 80 -> 96). Con el campo, el criterio es uno solo y esta en el
  codigo.
- ⚠️ *Lo que este fix NO hace, a proposito:* **no** cambia el default de
  `mercadolibre_invoice_cancel_mode` (sigue en `manual`) y **no** toca ninguna factura publicada. Que el
  numero deje de **crecer** depende de esa configuracion, que es una decision fiscal del cliente. Ver
  `.roots/tasks/PLAN-2026-08-23-494-cancelar-venta-al-cancelar-ml.md`.
- 🔎 *Punto ciego conocido, NO corregido (falta medirlo):* el dominio de `orders_resync_status` excluye
  `shipment_status = 'delivered'` con el argumento de que *"la cancelacion por el comprador es SIEMPRE
  pre-entrega"*. Eso **no vale para mediaciones**: en Shoppy hay 9 canceladas por `mediations` que
  pueden caer ahi y no ser re-consultadas nunca. Requiere medir en la instancia antes de tocar el
  dominio (costo de API).
- *Tests:* `tests/test_meli_cancel.py` (TransactionCase, tag `meli_cancel`) cubre los 5 bordes
  (borrador / confirmada / entregada / facturada / con pago conciliado) + el re-drain.
  ⚠️ **Escritos pero NO ejecutados** en esta sesion: no habia entorno Odoo 16 con base para correrlos.
### 19 ago 2026 - fix(stock-diag): una respuesta de ERROR de ML se leia como "sin accion" -> corrida VERDE que no reviso nada (16.0.26.95) [#535 Score 361/499]

**Sintoma** (prod Score MX, Odoo 19, 2 cuentas ML + 3 companias en la misma base): el cron
`ir_cron_meli_stock_diagnostic` terminaba `state=success` con `items_processed=0` corrida tras
corrida, mientras 134 publicaciones de la cuenta WodPro seguian desactualizadas.

**Causa raiz** (leida en el codigo, no inferida del changelog):
1. `cron_meli_stock_diagnostic` (meli_oerp_multiple) itera cuenta por cuenta pero llamaba
   `company.meli_stock_diagnostic()` **sin `meli=`** -> `meli_stock_diagnostic` caia a
   `get_new_instance(company)`, y en multi-cuenta esa funcion **descarta la company** cuando no
   recibe `account`: recorre `env.user.company_ids` y se queda con la **ultima** conectada (el
   bucle no tiene `break`). Los items de una cuenta se consultan con el token de OTRA -> **403**.
2. El 403 era **invisible**: `meli.get()` devuelve `self` (el objeto API), siempre truthy, asi que
   el guard `if not response: continue` no se dispara nunca. El body de error de ML llega como
   un dict con `error='forbidden'` y `status=403`, y `ml_status = rjson.get('status')` valia
   **403 (int)**, que no matchea ninguna rama (`'paused'`/`'active'`) -> caia en el `else` final y
   se anotaba `"sin accion (status=403)"`. Cero acciones, cero errores, `success`.

**Fixes (este modulo):**
- **F1** deteccion explicita del body de error de ML **antes** del arbol de `ml_status`: si `status`
  es un `int` >= 400 o viene `error`, se cuenta en `api_errors` / `api_errors_by_status`, se loguea
  `WARNING` con el motivo y se anota en el detalle del chatter con el codigo real. En una respuesta
  buena `status` es un **string** (`active`/`paused`/`closed`/...), nunca numerico, por eso alcanza
  con distinguir el tipo. Se normaliza tambien el caso en que ML manda el status como **string de
  digitos** (`"403"`), que es lo que ya contemplaba `connection_binding` con `int(fetch_status)`.
  **Verificado con la condicion real** contra 12 respuestas de ML (403 forbidden, 403
  PA_UNAUTHORIZED sin clave `error`, 401, 404, 500, 429 con body vacio, y 5 respuestas sanas):
  12/12, sin falsos positivos sobre items sanos.
- **F2** `meli_stock_diagnostic` devuelve claves nuevas (aditivas, no rompen llamadores viejos):
  `items_to_check`, `items_checked_ok`, `api_errors`, `api_errors_by_status`, `diag_state`
  ('success'|'warning') y `diag_message` con el texto del motivo. El cron de `meli_oerp_multiple`
  las usa para marcar la ejecucion.
- **F3** comentario en el fallback `get_new_instance(company)` documentando la trampa multi-cuenta:
  los llamadores multi-cuenta **deben** pasar `meli=` ya resuelto para SU cuenta.

**Lo que este fix NO hace:** no toca el wizard de publicacion masiva (`mercadolibre.product.post`),
que tiene el mismo defecto de familia por otro camino, ni desvara las publicaciones que ya quedaron
en un estado de error.

**Regla que aplica:** [[cero-resultados-no-distingue-falla-de-nada-que-hacer]] — un "0 procesados"
tiene que decir **por que** es 0.

**Numeracion:** las 4 versiones quedan en `.26.95` (convergencia horizontal, [[sources-align]]:
el manifest toma el numero mas alto). Venian desalineadas: 16.0 en .94, 18.0 en .93, 17.0/19.0 en .92.

**Archivos:** `models/company.py` (`meli_stock_diagnostic`).
**Companero obligatorio:** `meli_oerp_multiple` (el cron que pasa la cuenta correcta y consume el reporte).

---

### 10 ago 2026 — el guard de venta facturada tenia TRES bypass (y el aviso del chatter mentia) — v26.93 `[#493 Shoppy]`

El fix `de715a23` (26.89) puso el guard **dentro de `set_delivery_line`**, con un comentario que
afirmaba que ese era *"el unico lugar por el que pasan TODAS las reescrituras de la linea de envio"*.
**No era cierto.** Medido en prod de Shoppy: 51/51 ventas con el aviso tenian la linea en 0.00, y 32
quedaron por debajo de su factura por **$196.318,54** entre el 31/7 y el 6/8.

Los tres caminos que lo esquivaban:
1. `models/shipment.py` — tras llamar a `set_delivery_line()` (donde el guard aborta), el **mismo
   bloque** escribia `delivery_line.price_unit = 0.0` y `qty_to_invoice = 0` **directo sobre la linea**.
   Este era el culpable vivo.
2. `models/shipment.py` — `sorder._remove_delivery_line()` con `including_shipping_cost == "never"`:
   borra la linea entera, la reescritura mas destructiva, y era la unica sin guard.
3. `meli_oerp_multiple/models/versions.py` — copia de `set_delivery_line` sin guard (ver su fixes-log).

- *Fix:* el guard se extrajo a `versions.py::_meli_guard_delivery_write(sorder, line, price)` y lo
  consultan **los tres** caminos antes de escribir. No levanta: ante error deja pasar la escritura
  (comportamiento previo) y loguea.
- ⚠️ *Ojo con el `import *`:* `shipment.py` hace `from .versions import *`, que **no trae nombres con
  guion bajo** — el guard se importa explicito.
- *Por que importa el aviso falso:* mientras el bypass existia, el chatter decia "Cambio no aplicado"
  sobre un cambio que si se aplico. Es lo que el cliente nos marco el 5/8.
### 3 ago 2026 — `orders_query_iterate`: el truncamiento de la ventana deja rastro (decisión sobre `offset_next`) — v16.0.26.91 `[#427]`

`models/orders.py` (`mercadolibre.orders.orders_query_iterate`).

- *Contexto:* con `mercadolibre_cron_orders_limit` seteado, `offset_next = 0` ⇒ **no se pagina** y sólo
  se procesan las N ventas más nuevas (`sort=date_desc`). Con `limit=10` y 25-35 ventas/día la ventana
  efectiva es de ~6-10 h; lo que cae afuera **no se vuelve a mirar nunca**. Es lo que dejaba sin
  reintento a las ventas cuya factura falló (#427 Legión Extranjera).
- *Decisión — NO se cambia:* el campo está declarado como *"cantidad máxima de órdenes a procesar por
  ejecución del cron"*, o sea un **tope deliberado**. Paginar ahí invertiría el sentido del campo:
  un seller con miles de órdenes recorrería su historial completo en páginas del tamaño del límite en
  **cada ciclo** (con `limit=10` y 5.000 órdenes: 500 llamadas por corrida), reventando el rate-limit
  y el tiempo del cron. Se eligió la **red de seguridad acotada** (reintento de N ventas concretas,
  `meli_oerp_accounting` v26.45) antes que una paginación no acotada.
- *Lo que sí cambia:* `_logger.warning` cuando la ventana se trunca (total que informa ML, cuántas se
  procesan y de qué depende el rescate de las que quedan afuera). Antes el truncamiento era
  **completamente invisible** en el log.

---

### 30 jul 2026 - fix(orders): Odoo 16/17 nunca ejecutaban el guard de devolucion -> bucle infinito en ventas ML canceladas (v16.0.26.90) [Just 148]

**Sintoma** (prod Just, cuenta 148, Odoo 16.0): desde que una orden ML se cancela DESPUES de facturada
y despachada, cada ciclo del cron (~5 min, 2 veces por ciclo) loguea
`ERROR ... Error creating return for picking MELI/OUT/00548: Por favor, especifique al menos una
cantidad que no sea cero` + `WARNING meli_cancel_with_detail: orden ML ... NO cancelada - factura
publicada sin resolver`. Medido: **1 picking el 28-jul -> 2 el 29-jul**, **199 -> 514 ERROR/dia**,
**407 -> 2047 mensajes** de spam en el chatter de 2 sale.order. Crece con cada cancelacion nueva.

**Causa raiz** (contrastada contra `addons/stock/wizard/stock_picking_return.py` de los 4 cores):
`_meli_return_done_pickings` bifurca por `hasattr` sobre `stock.return.picking`:

| Core | `action_create_returns_all` | `action_create_returns` | `create_returns` | Rama real | Guard 0-qty |
|------|------|------|------|------|------|
| 16.0 | no | no | si (184) | **3a** | **NO** |
| 17.0 | no | no | si (183) | **3a** | **NO** |
| 18.0 | si (186) | si (174) | no | 1a | si |
| 19.0 | si (221) | si (209) | no | 1a | si |

- La 2a rama (`action_create_returns` sin `_all`) es **codigo muerto en las 4 versiones**, y es
  justo donde vivia el guard de cantidad-cero del 13-jun-2026. **16.0/17.0 nunca lo ejecutaban.**
- Ademas, en el core **16.0** `product_return_moves` se llena en `@api.onchange('picking_id')`, y los
  onchange **no corren en `create()`** -> `ReturnWiz.create({})` deja el wizard VACIO -> `_create_returns()`
  tira UserError siempre. En **17.0** el mismo campo es `compute=..., store=True` (depends `picking_id`),
  o sea si se puebla. => **en 16.0 la devolucion automatica nunca funciono**; en 17.0 funcionaba pero sin guard.
- El `except` posteaba al chatter en CADA reintento, y `meli_cancel_with_detail` volvia a postear el aviso
  de "factura publicada sin resolver" en cada pasada. Como la orden nunca llega a cancelarse (la factura
  posted corta el flujo con un `return`), el cron reentra por siempre: 2 mensajes por ciclo.

**Fixes:**
- **F1** poblar las lineas cuando el wizard nace vacio y existe el onchange (`wiz._onchange_picking_id()`).
  No-op en 17.0+ (ya vienen por compute).
- **F2** mismo guard de cantidad-cero en la rama `create_returns` (la que toman 16.0/17.0). La rama muerta
  queda documentada como tal, sin cambiarle el comportamiento.
- **F3** avisos idempotentes: `meli_message_post(..., once_key=...)` nuevo en `models/versions.py`. Marca el
  body con un comentario HTML invisible `<!-- meli-once:<key> -->` y no repostea si ya esta en el chatter.
  Ojo con el escape por version: 16.0 **no** escapa el body en `message_post`; 17.0/18.0/19.0 hacen
  `escape(body)` salvo `Markup` -> el helper devuelve `markup_escape(body) + Markup(marker)`, asi el texto se
  ve igual en las 4 y la marca queda invisible. `html_sanitize` **conserva** los comentarios
  (`'comments': False` en el Cleaner, verificado en los 4 cores).

**Alcance:** bug del source, no del cliente — pega a **todo cliente 16.0/17.0** con una venta ML cancelada
despues del despacho. Caso de prueba real: picking `MELI/OUT/00548` (id 46749) y `MELI/OUT/00553` (id 47038),
SOs `ML 2000014232660469` / `ML 2000014243455389`.

### 28 jul 2026 - fix(stock): el sello de movimientos se congelaba, drift permanente e invisible (v16.0.26.88) [OrgVit 475]

**Causa raiz** (analisis completo en `.roots/debug/2026-07-28-stock-queue-invariant-y-kits.md`):
`_meli_stock_moves_update()` calculaba el campo con `MAX(stock_move.create_date)`. `create_date` es
cuando se creo la FILA, no cuando cambio el stock, y el maximo **se congela** en cuanto deja de crearse
movimientos nuevos. Como `stock_update` se sella en cada push, la condicion de cola
(`meli_stock_moves_update > stock_update`, en `mercadolibre.product._meli_stock_status`) deja de
cumplirse **para siempre**: el binding queda `updated`, fuera de la cola, sin error y sin log. Quedaban
invisibles todos los cambios que no crean fila nueva: validar un move creado dias antes (**209 en 60
dias** en una sola cuenta), reservar/desreservar, cancelar, editar cantidad.

**Fixes (F1 + F3 + H1):**
- **F1a** el sello ahora es `GREATEST(date si state='done', write_date, create_date)`. `date` solo en
  los `done` porque en los demas es una fecha PREVISTA (futura) y adelantaria el sello a un evento que
  no ocurrio. `write_date` es lo que capta validar/reservar/cancelar sobre movimientos ya existentes.
- **F1b** el campo es **monotono** (`_meli_write_moves_stamp`): nunca retrocede. Sin esto, un recomputo
  pisaba hacia atras el `NOW()` que escriben por SQL los hooks de cancel/unreserve
  (`meli_oerp_multiple/models/stock_move.py`) y **anulaba una entrada de cola pendiente**.
- **F1c** mismo criterio en los caminos batch (`_process_stock_update_orm_batch`) y
  `GREATEST(actual, NOW())` en `_process_stock_update_sql_only`. Nuevo helper
  `_meli_move_stamps_by_product()`: una sola query agregada en vez de iterar `stock_move_ids` en Python
  (en productos con miles de movimientos era carisimo).
- **F3** `meli_stock_diagnostic` **persiste** el `status` que ML acaba de devolver
  (`_meli_diag_persist_ml_status`). Antes lo leia, lo logueaba y lo tiraba: `meli_last_status` solo se
  refrescaba en el push, y las publicaciones que nunca entran a la cola nunca se pushean, con lo cual el
  campo quedaba congelado meses (**994 marcadas `paused` que en ML estaban activas** en una cuenta real),
  ensuciando el propio diagnostico con falsos "pausada con stock = perdida de ventas" y quemando ~100
  llamadas API cada 30 min. Costo: **0 llamadas extra**, la respuesta ya estaba en la mano.
- **H1** `product_post_stock` devolvia un dict vacio (= exito) **despues de tragarse la excepcion**: el
  llamador marcaba el binding como publicado. Ahora el error viaja en el `return`.

**Archivos:** `models/product.py`, `models/company.py`, `__manifest__.py`.
**Verificacion:** `ast.parse` OK en las 4 versiones. Convergencia 16=17=18=19 (16.0 conserva su
`_sql_constraints` propio; el resto byte-identico). Branch `claude/stock-queue-invariant-2687-<ver>`.
**Merge a la rama de deploy y deploy a clientes: NO - lo confirma FCA aparte.**
### 24 jul 2026 — fix(tz): `estimated_buffering_date` Datetime→Date, self-service deadline mostraba día anterior (v16.0.26.92 — escrito el 24-jul, landeado el 10-ago) `[#420 Shoppy]`

Diagnóstico en vivo (XMLRPC prod Shoppy): `estimated_buffering_date` era `fields.Datetime` poblado con
`ml_datetime(shipping_option.buffering.date)`. ML manda el buffering como **día-calendario a medianoche-UTC**
(`YYYY-MM-DD 00:00:00Z`) → se guardaba el timestamp y renderizaba **21:00 del día anterior** en AR (-03).
Semánticamente es un DÍA (deadline de despacho self_service), no un instante → el campo pasa a `fields.Date`.

**Cambios:**
- `models/versions.py`: nuevo helper `ml_date(datestr)` (hermano de `ml_datetime`, devuelve `'%Y-%m-%d'`).
- `models/shipment.py`: field `estimated_buffering_date` `fields.Datetime`→`fields.Date`; asignación del import
  `ml_datetime(so_buf["date"])`→`ml_date(...)`; compute `_compute_handling_limit_status` compara el buffering
  al **fin del día** (`datetime.combine(date, time.max)`) para no romper el `<` contra `now`.
- `models/orders.py::_compute_so_handling_limit_status` y
  `meli_oerp_stock/models/stock_location.py::_compute_picking_handling_limit_status`: misma corrección
  fin-de-día (en stock_location se amplió el import a `datetime, time`).
- Mirror `mercadolibre.bind_shipment` (meli_oerp_multiple): hereda el field de `mercadolibre.shipment`
  (herencia por prototipo) → pasa a Date automáticamente; **no** hay override propio que tocar.
- `views/shipment_view.xml`: `widget="date"` explícito (2 ocurrencias).
- **Migraciones de datos** (arreglan el histórico sin re-pull, cast timestamp→date vía `::date`):
  `meli_oerp/migrations/16.0.26.86/pre-migrate.py` (tabla `mercadolibre_shipment`) y
  `meli_oerp_multiple/migrations/16.0.26.82/pre-migrate.py` (tabla espejo `mercadolibre_bind_shipment`).

**Archivos:** `models/versions.py`, `models/shipment.py`, `models/orders.py`, `views/shipment_view.xml`,
`migrations/16.0.26.86/pre-migrate.py`, `__manifest__.py` (+ `meli_oerp_stock`, `meli_oerp_multiple`).
**Verificación:** `py_compile` + XML parse OK. Branch `claude/fix-buffering-date` (16.0, los 3 módulos).
Merge a deploy + promoción al 17/18/19 + deploy a prod: **NO** (pendiente, ver meli-promotions-pending).
### 23 jul 2026 — fix(publicación): foto fantasma `{'source':'None'}` en cada item ML (v16.0.26.86) `[flota/Koreautos]`

El campo `meli_imagen_logo` tenía `default='None'` (el **string** `'None'`, truthy), así que la
guarda `if product.meli_imagen_logo:` daba True y agregaba `{'source': 'None'}` como foto extra en
**cada** publicación (verificado en Koreautos: 19.502 product.product con `meli_imagen_logo='None'` →
2da foto basura "O-ES.jpg" que trababa la activación). Fix: (1) guarda ampliada
`if product.meli_imagen_logo and product.meli_imagen_logo not in ('None','False',False,''):`; (2)
`default=False` para que los registros nuevos no nazcan con `'None'` truthy. Sin migración obligatoria
(la guarda neutraliza los `'None'` existentes al publicar; opción de limpiar `'None'→NULL` en post-init).

**Archivos:** `models/product.py`. **Verificación:** py_compile OK. Convergencia 16≡17≡18≡19.
Branch `claude/fix-meli-logo-extra-image-16.0` (push automático). Merge a deploy + prod: NO (a confirmar).

### 19 jul 2026 — feat(promoción cliente→source): comprador + zona del receiver buscables en sale.order (v16.0.26.83) [#404 Deco]

Promoción cliente→source (grove meli) del feature implementado en Deco/KPI (cuenta 526, commit cliente
`09723b1`). Genérico, sin nada Deco-específico. `sale.order`: `meli_buyer_nickname`/`meli_buyer_id`
(computed+store+index desde `meli_buyer`) y `meli_receiver_state/city/neighborhood/zip_code`
(related+store+index desde `meli_shipment`); `mercadolibre.shipment` gana `receiver_neighborhood`/
`receiver_municipality` + parse; vistas search+form. Ver changelog 26.83 y migrations.

**Archivos:** `models/orders.py`, `models/shipment.py`, `views/orders_view.xml`, `__manifest__.py`.
**Verificación:** py_compile + xmllint OK. Convergencia 16≡17≡18≡19 (inserción byte-idéntica).
Branch `claude/meli-deco-receiver-fields-16.0` (push automático). Merge a deploy + push a prod: NO (a confirmar con el usuario).
### 20 jul 2026 — savepoints anti-`InFailedSqlTransaction` en import de categorías/productos (v16.0.26.83) `[#410 SOLSUN]`

Promoción cliente→source (SOLSUN 381, rama `claude/fix-odoo-server-error-VVNHH`, marcadores `# [solsun-local]`).
El source **no los tenía** (verificado leyendo el código pinneado en las 4 versiones). Patrón: `except`
desnudos atrapaban la excepción Python pero dejaban la transacción PG abortada → el SQL siguiente moría
con `InFailedSqlTransaction` en cascada; el savepoint aísla el fallo.

**Archivos:** `models/category.py`, `models/product.py`.

**Cambios:**
1. `category.py · import_category`: savepoints alrededor de `_get_attributes` y `get_search_chart_filters`
   en **ambos** call-sites (camino create **y** camino write; el fix original del cliente sólo cubría el
   create). Cierra la causa raíz del FK violation `meli_category` (#410 BUG 3) — complementario al fix de
   síntoma ya presente en el source (`eb68d899`).
2. `product.py`: savepoint alrededor de `_meli_set_category` (un fallo suyo tumbaba el resto de la sync).

**Convergencia:** inserción byte-idéntica 16≡17≡18≡19 (anchors idénticos). py_compile OK ×4.
Rama `claude/meli-solsun-savepoints-16.0`. Push del `claude/*` hecho; SIN merge a deploy.

---
### 17 jul 2026 — hardening(stock): meli_stock_diagnostic reactiva pausadas-con-stock con status=active explícito [MEJORA #2]

**Contexto:** en la rama `ml_status == 'paused' and odoo_qty > 0` de `meli_stock_diagnostic` (que ya
confirmó `paused` por API VIVA) se llamaba sólo a `product.product_post_stock(meli=meli)`. La
reactivación dentro de `product_post_stock` está condicionada al campo LOCAL `meli_status`
(product.py ~L4908: `... _ml_status_now=="paused" ...`), que puede quedar **stale='active'** cuando ML
auto-pausó por `out_of_stock` → el stock se surtía pero la publicación **quedaba pausada**.

**Fix:** `meli_oerp/models/company.py` (v16.0.26.82), branch paused del diagnóstico:
1. Se mantiene el push de stock (`product_post_stock`) — no deja de surtir.
2. Se agrega llamada **explícita** `product.product_meli_status_active(meli=meli)` tras el push,
   apoyándose en el estado VIVO de ML (paused, confirmado arriba) en vez del gate de campo local.
3. Respeta `meli_update_stock_blocked` (ya chequeado en el `if` previo) y **NO** desbloquea
   (`product_meli_unblock`). Idempotente: PUT status=active sobre item ya activo es inocuo.
4. `except` acotado: re-propaga errores de serialización (`pgcode` 40001/40P01) al handler del cron;
   cualquier otro error de activación se loguea y el stock igual quedó surtido (acción "parcial").

**Verificación:** `python3 -m py_compile` OK en las 4 versiones. Sin merge/deploy.

### 14 jul 2026 — hardening(meli_util): forward-port firma extra_headers/**kwargs consistente en get/post/put/delete `[ERROR-008]`

**Propaga a 16.0** el hardening ya aplicado en 17.0 (26.78, ver su fixes-log). Convergencia horizontal del grove.

**Archivos:** `meli_oerp/models/meli_util.py` (v16.0.26.78)

**Cambios (idénticos a 17.0):**
1. `MeliApiNoSDK` y `MeliApiSDK`: TODAS las variantes (`get`, `get_mini`, `post`, `post_mini`, `put`,
   `put_mini`, `delete`) ahora aceptan `extra_headers=None` con misma firma/semántica (merge en headers
   finales, o delegación a `*_mini` en el caso SDK sin hook de headers por-llamada).
2. `**kwargs` agregado a todas esas variantes (ambas clases) como red de seguridad anti-`TypeError` por firma.
3. Fix real: `get_mini`/`post_mini`/`put_mini` de NoSDK no propagaban `extra_headers` al delegar; ahora sí.

**Verificación:** `python3 -m py_compile` OK. Sin deploy. Push lo confirma el usuario.

---

### 12 jul 2026 — BUG-018 (PROPUESTO, sin deploy): `KeyError('attributes')` en `fetchIVA`/`fetchImpuestoInterno` — item ML 404 sin `attributes` `[justdistribution]`

**Reportado:** prod JustDistribution — `meli_oerp_multiple.models.connection_notification: _process_notification_order >> 'attributes'` repetido ~637 veces/día, siempre precedido de `meli_oerp.models.orders: Warning adding sale.order. Normally a pack order.`
**Estado:** Diagnosticado + fix escrito en el source, **pendiente de validación del usuario antes de deploy**
**Archivo:** `models/orders.py` (`fetchIVA` línea ~2203, `fetchImpuestoInterno` línea ~2233)

**Causa raíz:** al procesar los `order_items` de una orden pack (`orders_update_order_json`), por cada
ítem se pide el detalle a `/items/{id}` con `include_attributes=all` y se llama `fetchIVA(rjson=rjson3)`,
que hace `for att in rjson['attributes']:` sin guardia. Confirmado en vivo (llamada read-only a la API
ML desde prod) que para el ítem `MLA1428496705` (variación de una orden pack real del log de hoy) la
API devuelve **404**: `{'error': 'get error', 'status': 404, 'cause': 'Not Found', 'message': '...Item
with id MLA1428496705 not found...'}` — un dict NO vacío (pasa el check `if rjson:`) pero sin key
`attributes` → `KeyError`. La excepción no está capturada en `orders_update_order_json`, sube sin
trap hasta el `except Exception` de `_process_notification_order` en `meli_oerp_multiple`, que marca
la notificación `FAILED` y la reintenta en el próximo ciclo del cron (~45s) — loop infinito para
notificaciones que referencian publicaciones eliminadas/vencidas de MercadoLibre. No bloquea ventas
(la SO/factura sigue su curso normal; el error es solo en el enriquecimiento de IVA/impuesto interno
del ítem para el log).

**Fix propuesto:** `rjson.get('attributes') or []` en ambas funciones (`fetchIVA` y
`fetchImpuestoInterno`, mismo patrón, la segunda no tiene caller activo hoy pero comparte el bug).
Sin cambio de comportamiento para el caso normal (ítem con attributes) — cuando faltan, el loop
simplemente no encuentra IVA/impuesto interno (igual que el `else` ya contemplado) en vez de crashear.

**Pendiente:**
- Validar con el usuario antes de deployar.
- Portar el mismo fix a `meli_oerp/17.0`, `18.0`, `19.0` (mismo código, mismas líneas).

---

### 12 jul 2026 — [C] backport meli_confirm_ready (BUG-015 visibilidad) + BUG-011 dedup nombre contacto
- **[C] BUG-015** (backport 19.0 `c04bddd2`): helper read-only `meli_confirm_ready` en `sale.order` y
  `mercadolibre.orders` (comparte la matemática de `confirm_ml`) para LISTAR ventas ML trabadas/incompletas.
  Alimenta la pestaña "Ventas incompletas" del wizard (meli_oerp_multiple). `models/orders.py`.
- **BUG-011** (dedup nombre): helper module-level `_meli_norm_name`; `buyer_full_name` y `billing_full_name`
  ya NO concatenan el apellido si ML lo manda == nombre (razón social repetida en compradores empresa sin
  persona de contacto). `models/orders.py`.

### 12 jul 2026 — align(horizontal 16≡17≡18≡19): backport returns-guard #339 + meli_util retries-noSDK + default billing_force_on_main (v16.0.26.75)

Convergencia horizontal (sesión flota, SIN push). Tres cambios que faltaban en esta versión:
- **[A] returns-guard `action_create_returns_all` (#339 D VIGI)** — backport del fix 18.0 `b2e9ab02` (2026-07-09).
  El guard cantidad-cero quedaba ciego en Odoo 18+ (`product_return_moves.quantity` nace en 0); el bloque es
  hasattr-safe (rama `action_create_returns_all` para 18+, `elif action_create_returns` para ≤17) → en 16.0 usa
  el `elif` como siempre. `models/orders.py`. Bump 26.73 → 26.74.
- **[B] meli_util `retries=False` en path noSDK con proxy** — backport del fix 19.0 `879c0fa5` (2026-06-18):
  completa el scoping ya decidido (retries=False SOLO con host de rescate activo; inerte sin proxy).
  `models/meli_util.py`. Bump 26.74 → 26.75.
- **default `mercadolibre_billing_force_on_main=True`** (Estrategia B unificada por defecto; informe Dannok
  BUG-012/013) — `models/company.py`. Solo afecta companies NUEVAS; clientes existentes conservan su valor.

### 11 jul 2026 — feat: IDs de atributo ML en errores de publicación resueltos a NOMBRE ES (v16.0.26.73) [#521 Koreautos]

**Archivos/funciones:** `models/warning.py::warning._meli_resolve_attribute_ids` (nuevo),
`models/warning.py::warning._format_meli_error`, `models/warning.py::MELI_PUBLISH_ERROR_PATTERNS`

Los errores de publicación de ML citan atributos por su ID crudo entre corchetes (`[PART_NUMBER]`,
`[BRAND,VEHICLE_TYPE]`), ilegible para el vendedor. Nuevo método `_meli_resolve_attribute_ids(text, cat_id=None)`
(100% defensivo, try/except → texto original) que, con regex `\[([A-Z0-9_]+(?:\s*,\s*[A-Z0-9_]+)*)\]`,
detecta esos códigos y les antepone el nombre real en español tomado de `mercadolibre.category.attribute`
(att_id → name, ES por locale). Scopea por `cat_id` si viene y hace fallback global. Listas `[A,B]` se
expanden legible ("Marca [BRAND], Tipo de vehículo [VEHICLE_TYPE]"). Código no resuelto → se deja crudo.
Se llama sobre el texto ya humanizado (`_hmess`/`ecodemess`) en las 3 ramas de `_format_meli_error`
(dict-cause, string, rcause).

**Acople:** las plantillas genéricas de atributos en `MELI_PUBLISH_ERROR_PATTERNS`
("atributo … ignored" / "attributes … required") ahora emiten el código ENTRE CORCHETES (antes comillas)
para que el resolver lo detecte tras la humanización.

**cat_id:** el flujo de publicación (`product.py ~4468/4471`) entrega al wizard sólo `context={"rjson": rjson}`
con el cuerpo de error de ML (error/message/status/cause), SIN `category_id` → la resolución es global en la
práctica (suficiente: BRAND→"Marca", PART_NUMBER→"Número de pieza" son estables entre categorías). Se dejó
el hook por si a futuro se pasa la categoría del producto.

Antes: `…atributo(s) obligatorio(s) 'PART_NUMBER'…`
Después: `…atributo(s) obligatorio(s) Número de pieza [PART_NUMBER]…`

---

### 10 jul 2026 — feat: humanización de errores de publicación ML + presentación amarillo/rojo pareja (v16.0.26.71) [#532 RPM Motos]

**Archivos/funciones:** `models/warning.py::MELI_PUBLISH_ERROR_PATTERNS`,
`models/warning.py::_meli_humanize_publish_message`, `models/warning.py::warning._format_meli_error`

**GAP 1 (traducción):** el framework de humanización (regex→español) existía pero le faltaban patrones
para errores que le salían a RPM Motos. Agregados a `MELI_PUBLISH_ERROR_PATTERNS`:
- `attributes are required` / `/decorations/build-title` → "Faltan atributos obligatorios de la
  categoría. Completá la ficha técnica del producto (marca, modelo, código universal, etc.)…".
- `body does not contains ... [family_name]` → "Falta el Nombre de la familia (Family Name)…"
  (+ variante genérica que lista la/s propiedad/es faltante/s).
- GTIN/EAN/UPC/código universal **requerido/faltante** (distinto del ya existente "invalid format").
- SELLER_SKU requerido; categoría inválida/requerida.
Orden verificado: los patrones específicos ganan sobre los genéricos (GTIN invalid-format antes que
GTIN-required; build-title antes que el genérico "attributes [X] are required").

**GAP 2 (presentación):** la rama `type(rmessage)==str` de `_format_meli_error` volcaba el string
CRUDO en inglés con ícono `fa-warning` amarillo fijo, sin respetar severidad. El error de build-title
llega justamente como `message` string (no lista `cause`) → se veía pobre. Ahora esa rama:
(1) humaniza el string vía `_meli_humanize_publish_message`, (2) elige severidad/ícono según el status
(`alert-danger`+`times-circle` rojo si error/400; `alert-warning`+`warning` amarillo si advertencia),
(3) agrega un título accionable en `<strong>` y (4) refleja el texto humanizado también en el `message`
plano del wizard. Queda parejo con la rama `cause`.

**Defensivo:** si ningún patrón matchea, se conserva el texto original de ML (nunca se pierde info).
`py_compile` OK. Convergido 16/17/18/19.

---

### 9 jul 2026 — fix: BUG-009 fecha real de ML en `date_order` + BUG-007 cancelación explícita en `update_order_status` (v16.0.26.68) — promoción Dannok `0eff11d`

**Archivos/funciones:** `models/orders.py::mercadolibre_orders.prepare_sale_order_vals`,
`models/orders.py::mercadolibre_orders.update_order_status`

**Origen:** ambos arreglos vivían solo en el repo del cliente Dannok/Delbre (commit `0eff11d`,
07-may) y el re-sync del grove 18.0 (26.27→26.44) los **sobreescribió** al reemplazar `orders.py`
entero (el diff de sync los reportó como "0 custom divergente" porque no eran customizaciones
marcadas). Re-aplicados en el cliente como 26.44.2 y **promovidos ahora al source** para las 4
versiones (16/17/18/19), de modo que un próximo re-sync ya no los pise.

**BUG-009 (`prepare_sale_order_vals`):** `meli_order_fields` ahora setea
`'date_order': ml_datetime(order_json["date_closed"]) or ml_datetime(order_json["date_created"])`
→ la SO refleja la fecha real de la operación en MercadoLibre, no el timestamp de importación en
Odoo. Corrige el síntoma "ventas entrando con delay / fecha que no coincide con ML".

**BUG-007 (`update_order_status`):** se reemplazó la llamada incondicional
`order.sale_order.confirm_ml(...)` por manejo explícito: si `order_json["status"] == "cancelled"` y
la SO no está cancelada → setea `meli_status='cancelled'` y llama `meli_cancel_with_detail(cancel_msg)`
(motivo desde `status_detail`); en cualquier otro estado → `confirm_ml(...)` como antes. Asegura que
las sub-órdenes de un pack disparen la cancelación aunque el path de update no llegue al chequeo. (El
método más nuevo `orders_resync_status` #475 ya tenía este manejo; este arreglo lo lleva también al
re-chequeo puntual `update_order_status`.)

**Verificación:** inserción byte-idéntica en las 4 versiones (anchors convergidos); `py_compile` OK.
Sin migración de datos (`date_order`/`meli_status` ya existen en `sale.order`).

### 8 jul 2026 — perf(backfill): resolucion de cuenta por FETCH DIRECTO por item — funciona en cuentas GRANDES (v16.0.26.64) [#424 Deco/KPI 526]

**Archivos/funciones:** `models/product.py`
- `product.template._meli_backfill_fetch_item(meli, meli_id)` (NUEVO helper, proxy-safe)
- `product.template.action_meli_backfill_template_fields` (reescrito: pre-scan → fetch directo)
- `product.template._meli_backfill_list_ids` (docstring: ahora fallback opcional, ya no lo usa el backfill)

**Problema (verificado prod Deco 526):** el backfill resolvía la cuenta ML dueña de cada ítem
**pre-escaneando la lista completa de ítems de cada cuenta** (`_meli_backfill_list_ids` →
`fetch_list_meli_ids` → `/users/<seller>/items/search` paginado) para armar el mapa
`meli_id→cuenta`. En cuentas GRANDES (DECO tiene **20.834 ítems**) ese pre-scan NO cubre todos los
ítems → muchos productos quedaban SIN resolver dueño → el botón "Traer medidas" no los corregía.
Confirmado: `MLA1685903163` no lo tocaba el backfill, pero un fetch DIRECTO del ítem sí lo corrige.

**Fix:** se eliminó el pre-scan. Ahora, por cada `product.template` a backfillear, se obtiene su
`meli_id` (de la variante vía `_meli_template_variant`) y se hace **fetch directo**
`GET /items/<meli_id>?include_attributes=all` **probando el token de cada cuenta ML logueada**
(las cuentas siguen viniendo del hook `_meli_backfill_get_accounts` — base=res.company,
meli_oerp_multiple=mercadolibre.account) hasta que una devuelve **HTTP 200** = la cuenta dueña (con
token ajeno da 403 access_denied y se prueba la siguiente). Es exactamente la corrección masiva que
se corrió a mano y funcionó. La cuenta que respondió OK se recuerda y se prueba primero (los ítems
de un mismo seller vienen en rachas); luego la compañía del propio producto. El fetch usa
`meli.get()` de la instancia `meli.util` del hook → **proxy-safe** (en clientes con el rescate proxy
rutea por su http_proxy; NO urllib crudo). `_meli_backfill_fetch_item` detecta éxito por
`status_code==200` + rjson dict con `id` y sin `error`.

**Se mantiene:** savepoint por producto (un ítem que falla no corta el lote), log de progreso cada 50,
y la semántica de overwrite del 26.63 (`_meli_import_template_attributes`: SELLER_PACKAGE_* pisa,
brand/model/gender fill-empty) INTACTA — se construye encima. Sin cambio de schema (sin migración).

**Alcance:** solo el backfill (helper nuevo + método). `meli_oerp_multiple` NO cambia: su override de
`_meli_backfill_get_accounts` sólo aporta la lista de cuentas, que el fetch directo consume igual.
`py_compile` OK + bloque byte-idéntico en 16/17/18/19.

---

### 8 jul 2026 — fix(backfill/import): dims del paquete pisan con ML SELLER_PACKAGE_* (v16.0.26.63) [#424 Deco/KPI 526, verificado prod Deco]

**Archivos/funciones:** `models/product.py::product.product._meli_import_template_attributes`

**BUG D (KPI vía WhatsApp, ej. `MLA1685903163` "Cortina 100x200"):** ML trae
`SELLER_PACKAGE_WIDTH='10 cm'` (paquete) y `WIDTH='1 m'` (producto), pero Odoo mostraba
`meli_seller_package_width='100 cm'` = el WIDTH del producto (1 m→100 cm), un valor **legacy** que un
proceso viejo metió en el campo del paquete. El import idempotente lo **preservaba** en vez de
corregirlo.

**Fix:** se dividió la semántica de escritura con `_MELI_IMPORT_OVERWRITE_FIELDS` (= las 4 dims del
paquete): dims del paquete → **OVERWRITE** con `SELLER_PACKAGE_*` siempre que ML traiga valor no-vacío
(ML es autoritativo del paquete); `PACKAGE_*` catalog sigue como fallback SOLO si no hay
`SELLER_PACKAGE_*`; ML vacío NUNCA borra; brand/model/gender siguen **fill-empty**. El backfill usa el
mismo helper → al re-correrlo corrige los ya importados. Sin cambio de schema.

**Commits:** 16 `f8b74fe2` · 17 `fe9ed470` · 18 `0347cf7e` · 19 `a56142de`. Deployado a Deco (patch
quirúrgico, prod `9340ed9`).

---

### 8 jul 2026 — feat(orders): cron dedicado de re-sync de estado para cancelaciones fuera de ventana (v16.0.26.62) [#475 ScoreMX]

**Archivos/funciones:**
- `models/orders.py::mercadolibre_orders.orders_resync_status` (NUEVO)
- `models/company.py::res_company.cron_meli_orders_status` (NUEVO) + campos `mercadolibre_cron_get_orders_status` (bool, default True), `mercadolibre_cron_orders_status_days` (int, default 7), `mercadolibre_cron_orders_status_limit` (int, default 100)
- `data/cron_jobs.xml`: `ir_cron_module_cron_meli_orders_status` (cada 30 min, activo)
- `views/company_view.xml`: los 3 campos en el grupo "Automatización ML a Odoo"

**Problema (#475, suite-wide 16/17/18/19):** el cron horario `cron_meli_orders → meli_query_orders → orders_query_recent → orders_query_iterate` consulta `/orders/search?seller=…&sort=date_desc` (orden por fecha de CREACIÓN). Sin `mercadolibre_filter_order_datetime` la paginación se desactiva (`orders_query_iterate`: `if orders_limit or not order_date_filter: offset_next = 0`) → sólo re-procesa las ~50 órdenes más nuevas por creación. Una orden vieja cancelada días después queda fuera de esa ventana → nunca se re-consulta → la cancelación no baja a Odoo hasta abrir la orden a mano (refresh puntual por ID). El banner `_compute_meli_cancel_pending_banner` ya detectaba el gap pero ningún cron lo resolvía.

**Fix:** cron dedicado que barre `mercadolibre.orders` con `sale_order` NO cancelada, `date_created` en los últimos N días y `status not in (cancelled, invalid)`, ordenado por fecha desc y **acotado por `limit`**. Por pedido hace **UN** `GET /orders/<id>`; si el estado NO cambió, no toca nada (idempotente, barato). Si cambió a `cancelled`, reusa `sale.order.meli_cancel_with_detail` (misma lógica del banner: devolución de albaranes, política de facturas, cancelación de la SO); otros cambios delegan a `orders_update_order` (resync por ID). **Rate-limit:** sólo candidatos recientes+abiertos, tope configurable (default 100), 1 GET por pedido salvo cambio real; respeta el retry/backoff de `meli.get`. Alineado 16≡17≡18≡19 (único delta entre versiones = estilo de `data/cron_jobs.xml` y line-endings preexistentes). Sin push.


### 5 jul 2026 — fix(stock): _fetch_meli_user_product_id devolvía la lista-string str(upids) (v16.0.26.61) [#425 Elvimarta/158] (A2)

**Archivos/funciones:** `models/product.py::product.product._fetch_meli_user_product_id`
- Cuando NO se pedía una variación específica y la publicación tenía variaciones, el método devolvía
  `str(upids)` (p.ej. `"['MLMU123']"`), que se persistía tal cual en `meli_user_product_id`. Eso rompía el
  push de stock por user-products (degradaba a modo standard → `not_modifiable` → estacionado (N1)); es la
  firma de los ~34 `no posted stock try` del reporte.
- Ahora devuelve el `user_product_id` sólo si es **inequívoco** (un único upid distinto entre las variaciones);
  si hay 0 o >1, cae al upid a nivel de item (si existe) o `None` — nunca fabrica un valor. La variación exacta
  (cuando se pide `meli_id_variation`) devuelve su propio upid como antes. Sin push.


### 3 jul 2026 — refactor(backfill): resolución de cuentas a hooks overridables (v16.0.26.60) [#424 Deco/KPI 526]

**Archivos:** `models/product.py` (`product.template`: nuevos hooks `_meli_backfill_get_accounts` + `_meli_backfill_list_ids`; `action_meli_backfill_template_fields` reescrito para usarlos).

- **Contexto:** el backfill 26.59 enumeraba credenciales desde `res.company`
  (`search([('mercadolibre_seller_id','!=',False)])`). En setups multi-cuenta (meli_oerp_multiple) las
  compañías tienen `mercadolibre_seller_id`/token = False (los tokens viven en `mercadolibre.account`), así
  que `meli_by_company` quedaba vacío → `return True` sin poblar nada (verificado en prod Deco: la query daba 0).
- **Fix (base):** se extrajo la parte "enumerar cuentas ML logueadas" y "listar los meli_ids de cada cuenta"
  a dos hooks overridables — `_meli_backfill_get_accounts()` (devuelve dicts `key`/`meli`/`company`/`source`)
  y `_meli_backfill_list_ids(account)` (usa `source.fetch_list_meli_ids`, misma firma en res.company y en
  mercadolibre.account). El loop (mapa `meli_id→cuenta`, fetch con el token correcto,
  `_meli_import_template_attributes`, savepoint por producto) quedó igual y reusable. La base conserva el
  comportamiento single-account (res.company) intacto.
- **Override multi-cuenta:** en `meli_oerp_multiple` (26.60). Ver su fixes-log.


### 3 jul 2026 — fix(backfill): action_meli_backfill_template_fields — meli_id en la variante + multi-cuenta (v16.0.26.59) [#424 Deco/KPI 526, verificado en prod Deco]

**Archivos:** `models/product.py` (`product.template.action_meli_backfill_template_fields` reescrito; helper `product.template._meli_template_variant`), `views/product_view.xml` (filtro del `ir.actions.server`).

- **BUG A — `meli_id` no existe en product.template (está en product.product/variante).** El backfill 26.58
  hacía `self.filtered(lambda t: t.meli_id)`, `self.search([('meli_id','!=',False)])` y `template.meli_id`
  sobre product.template → `ValueError: Invalid field product.template.meli_id`. El filtro del server action
  (`records.filtered(lambda t: t.meli_id)`) rompía igual. **Fix:** resolver la variante con la publicación
  vía `_meli_template_variant()` (`product_variant_ids.filtered("meli_id")[:1]`); el search sin `self` filtra
  por `[('product_variant_ids.meli_id','!=',False)]`; el filtro del server action pasó a
  `any(v.meli_id for v in t.product_variant_ids)`.
- **BUG B — multi-cuenta: usaba un solo token (`env.user.company_id`).** En Deco hay 3 cuentas ML
  (DECO/ECOMMARKET/DELTA), cada ítem pertenece a un seller distinto; leer `/items/<id>` con el token
  equivocado da **403 access_denied** (verificado; con el token del seller dueño devuelve 200 y trae los
  SELLER_PACKAGE_*). **Fix:** el token/cuenta se vive en `res.company` (`mercadolibre_seller_id` + tokens).
  El backfill ahora: (1) arma un `meli.util` por cada compañía ML-configurada logueada
  (`search([('mercadolibre_seller_id','!=',False)])`), (2) resuelve la compañía **dueña de cada ítem** con
  un mapa `meli_id→company` construido perezosamente por cuenta vía `company.fetch_list_meli_ids(meli=...)`
  (lista los items del propio seller — nunca pega a `/items` con el token ajeno), prefiriendo el
  `template.company_id` del producto, y (3) hace el fetch con el token de esa cuenta. Se agrupa por cuenta
  para no re-instanciar por ítem. Savepoint por producto + log de progreso se mantienen.
- **Alcance:** solo el backfill (método + filtro del server action). El mapeo `_meli_import_template_attributes`
  (import ML→Odoo) quedó intacto — verificado OK en prod Deco.
- **Deploy:** re-deploy a Deco (kpi-mas/Deco produccion) lo hace el coordinador.


### 3 jul 2026 — feat(import): ML→Odoo puebla los campos de la pestaña "MELI Plantilla" + backfill (v16.0.26.57) [#424 Deco/KPI 526, suite-wide]

**Archivos:** `models/product.py` (product.product: `_MELI_IMPORT_ATTR_MAP` / `_MELI_IMPORT_ATTR_FALLBACK`, `_meli_attr_value`, `_meli_import_template_attributes`; llamada en `product_meli_get_product` tras escribir meli_fields/tmpl_fields; product.template: `action_meli_backfill_template_fields`), `views/product_view.xml` (botón "Traer medidas" en la pestaña MELI Plantilla + `ir.actions.server` `action_meli_backfill_template_fields_server` como acción de lista).

- **Síntoma (Deco/KPI 526, #424):** al importar un item de ML los campos de la pestaña "MercadoLibre / Plantilla"
  del product.template quedaban vacíos — en particular `meli_seller_package_height/width/length/weight` (Char),
  y también `meli_brand`/`meli_model`/`meli_gender`. Solo se llenaban Categoría y Dominio. Dificultaba la re-publicación
  (Mercado Envíos exige las dimensiones del paquete).
- **Causa raíz:** existía el mapeo Odoo→ML (publish, construye atributos `SELLER_PACKAGE_*` y remapea catalog
  `PACKAGE_*`→`SELLER_PACKAGE_*`), pero **faltaba el inverso** ML→Odoo en el import. Solo había un fragmento parcial
  en la rama "sin variantes con SKU" de `product_meli_get_product`.
- **Fix:** helper `_meli_import_template_attributes(product_template, rjson)` que recorre `rjson['attributes']` y mapea
  `SELLER_PACKAGE_*`→`meli_seller_package_*` (con fallback a los catalog `PACKAGE_*`, misma relación que el publish, en
  sentido inverso), y `BRAND`/`MODEL`/`GENDER`→`meli_brand`/`meli_model`/`meli_gender`. Value extraído de forma robusta
  (`value_name` / `values[0].name` / `value_id`). Escribe en template y variante según exista el campo en cada uno
  (`meli_gender` solo en template). **Idempotente:** solo escribe si ML trae valor no-vacío (no pisa carga manual).
  Se llama en `product_meli_get_product` (cubre CREAR y ACTUALIZAR, ya que `product_template_update` delega ahí).
  Se eliminó el fragmento parcial duplicado.
- **Backfill:** `action_meli_backfill_template_fields` (product.template) relee cada item ML de los productos con
  `meli_id` y completa los faltantes; **savepoint por producto** (un item que falla no aborta el lote) + log de progreso.
  Expuesto como botón en el form y como `ir.actions.server` (acción de lista) sobre product.template.
- **Alcance:** solo los Char (`meli_seller_package_*` + brand/model/gender) + backfill. Las dimensiones estructuradas
  (value Float + uom por dimensión, para MRP) quedan para una FASE 2 aparte.
- **Deploy:** pendiente a Deco (kpi-mas/Deco produccion). El cambio es en `product.py`/`product_view.xml`, NO en los 8
  archivos del rescate proxy → port directo.


### 1 jul 2026 — fix(token): DB neutralizada no rota el refresh_token de ML (v16.0.26.56) [Deco/KPI 526, suite-wide]

**Archivos:** `models/meli_util.py` (`meli.util`: helpers `_meli_is_neutralized` + `_meli_log_neutralized_skip`; guard en `get_new_instance`), `models/company.py` (`res.company.get_meli_state` early no-op).

- **Síntoma (prod Deco 526, verificado):** cuentas ML flapean entre conectado/401. Staging (copia de la DB
  de prod en Odoo.sh) y prod se pelean por el mismo refresh_token de ML, que es rotativo (un solo uso): cada
  refresh del cron de staging invalida el access_token de prod, y viceversa.
- **Causa raíz:** el suite no distinguía la DB neutralizada. El cron "Get Meli State" (cada 10 min) y las
  refrescadas lazy pasan por `meli.util.get_new_instance`, que ante token vencido hace el POST
  `grant_type=refresh_token`. Ese POST **rota el token server-side en ML aunque no se persista** → le roba
  la sesión a producción.
- **Fix:** `_meli_is_neutralized()` lee `ir.config_parameter 'database.is_neutralized'` (parseo robusto
  '1'/'true'/'t'/'yes'; prod = False). En `get_new_instance` el disparador del refresh pasó a `elif` detrás
  de un `if self._meli_is_neutralized()` que NO hace el POST ni el write (needlogin_state queda True; el test
  sigue leyendo con el token vigente hasta que expire). El cron `res.company.get_meli_state` sale temprano
  (no-op) si is_neutralized. INFO una sola vez por proceso (flag de módulo, sin spam). NO se toca el OAuth
  inicial (authorize/callback). Prod (is_neutralized=False) idéntico al comportamiento actual.

### 30 jun 2026 — fix(perms): la creación on-the-fly de producto al importar una orden corre con sudo (v16.0.26.54) [Deco/KPI 526, suite-wide]

**Archivos:** `models/orders.py (`orders_update_order_json`)`

- **Síntoma (2º eslabón tras 26.53):** con el dispatcher ya en su=True, las órdenes con producto EXISTENTE
  importaban OK, pero las de producto INEXISTENTE seguían fallando: `Access Denied by ACLs: create, uid
  <vendedor>, model: product.template/product.product` →
  `productcreated = self.env['product.product'].create(prod_fields)`. La orden quedaba sin la línea
  (shipment: *"product not found in database"*) → cron `Imported N, failed M`.
- **Causa raíz:** `search_meli_product` (y el path equivalente en el base) ya hacían `.sudo()` en sus
  **lecturas** privilegiadas (`product_obj.sudo().search(...)` gated por `mercadolibre_update_product_company`),
  evidencia de que el método se diseñó para correr como el usuario-cron y auto-elevar sus ops privilegiadas;
  pero la **creación** del `product.product` y el **write** de binding (`meli_id`/`meli_pub`) quedaron SIN
  sudo. El su=True del dispatcher cubre la cadena vía el env del recordset, pero el chokepoint de creación de
  producto quedaba expuesto a los grupos del Vendedor ML (que NO incluyen creación de productos). El sudo
  parcial preexistente es el smoking gun: faltaba sudo-ear el create + el bind-write.
- **Fix (suite-wide, chokepoint puntual, NO sudo ciego):**
  - `product.product.create(...)` → `.sudo().create(...)` (alta on-the-fly = integración de sistema).
  - `product_related.write(prod_fields)` (bind meli_id) → `.sudo().write(...)`.
  - El gate de negocio sigue siendo `config.mercadolibre_create_product_from_order`: con la opción OFF NO se
    crea nada; el create-on-order es **opt-in por cuenta**. La atribución (salesperson/team) la fija
    `meli_fix_team()`. Constraints/computes NO se saltan (sudo sólo afecta ACL/reglas).
- **Diseño (creación on-the-fly):** se mantiene config-driven. Recomendación para clientes en fase de
  relevamiento de maestra (p.ej. Deco): considerar DESACTIVAR `mercadolibre_create_product_from_order` para
  no poblar el catálogo con productos sin SKU/costo; el fix garantiza que, con la opción en cualquiera de los
  dos estados, el cron no aborta la importación.

---

### 27 jun 2026 — fix(chatter): idempotencia en message_post anti-spam — PRODUCTO NO ENCONTRADO + Condition not met (v16.0.26.50) [#415 NipSkin/Inity 520]

**Archivos:** `models/orders.py`

- **Síntoma:** el chatter de ciertas órdenes se llenaba de mensajes repetidos en cada ciclo del cron. Dos
  casos: (1) "PRODUCTO NO ENCONTRADO" re-posteado por cada corrida cuando la publicación ML no tenía
  producto en Odoo; (2) "Condition not met: meli_paid_amount and amount_total doesn't match" re-posteado en
  cada intento de confirmación (típico en órdenes con amount_total=0 / sin líneas).
- **Causa:** los `meli_message_post(...)` no tenían guard de idempotencia; el cron reintenta la misma orden
  indefinidamente → un mensaje nuevo por ciclo.
- **Fix:** antes de postear se consulta un slice acotado de `message_ids` (performance):
  - PRODUCTO NO ENCONTRADO: postea sólo si no existe ya un mensaje con "PRODUCTO NO ENCONTRADO" **para ese
    ítem ML** (`_item_meli_id` en el body) en los últimos 50 mensajes.
  - Condition not met (paid_amount): postea sólo si no hay ya un "Condition not met" en los últimos ~5
    mensajes. La validación y el `return {'error': serror}` NO cambian (no se altera el control de flujo).
- **Versiones:** 16/17/18/19. El guard PRODUCTO es byte-idéntico en las 4. El guard "Condition not met"
  difiere por estructura: en 19.0 el serror viene de `meli_confirm_ready()` (refactor) y el guard va en
  `confirm_ml`; en 16/17/18 el serror se arma inline en `confirm_ml` (mismo guard, distinto anchor).
- Solo código Python, sin migración. Reportado por NipSkin/Inity (account 520, Odoo 19), tickets #414/#415.

---
### 25 jun 2026 — fix(category): cache RAM de meli_get_category devolvia ids huerfanos → FK violation meli_category (v26.48) [#410 Solsun]

**Archivos:** `models/category.py` (`meli_get_category`), `models/product.py` (`_meli_set_category`)

- **Síntoma:** al sincronizar/actualizar productos: `insert or update on table mercadolibre_product_template
  violates foreign key constraint ... Key (meli_category)=(1) is not present in table mercadolibre_category`,
  seguido de `InFailedSqlTransaction` en los productos siguientes de la misma corrida.
- **Causa:** `_CATEGORY_CACHE` (cache en RAM por `(db, category_id)`) guarda el **id de DB** de la
  `mercadolibre.category`. Si la transaccion que creo la categoria (via `import_category`) hace **rollback**,
  el id cacheado queda **huerfano** (nunca se committeo). La siguiente llamada para la misma categoria
  devolvia ese id desde RAM sin revalidar → `product.write({'meli_category': <id inexistente>})` → FK violation
  que aborta la transaccion de toda la sync. El `id=1` es consistente con la primera categoria creada en un
  worker que luego rollbackeo.
- **Fix (2 capas):**
  1. *Cache hit:* antes de devolver el id cacheado se valida con `.browse(id).exists()`; si no existe se
     descarta la entrada (`del`) y se recomputa. Ademas se **cachea solo lookups exitosos** (`if mlcatid:`) —
     un `mlcatid` vacio (login pendiente / categoria inexistente / fallo transitorio) ya no envenena llamadas
     posteriores.
  2. *Defensa-en-profundidad:* `_meli_set_category` solo escribe el FK si el id existe de verdad
     (`mlcatid and ...browse(mlcatid).exists()`).
- **Versiones:** 16/17/18/19 (bloque byte-identico, edicion identica). Solo codigo Python, sin migracion.

---

### 17 jun 2026 — fix(report): o.type → o.move_type en report_invoice_shipment (v26.47)

**Archivo:** `report/report_invoice_shipment_view.xml` (línea 36, activa — la línea 23 está comentada)

- **Síntoma:** QWebException al renderizar el reporte de factura+envío en Odoo 16+.
- **Causa:** `account.move` usa `move_type` desde Odoo 16 (el campo `type` no existe). El template activo `report_invoice_shipment` comparaba `o.type in ('in_invoice', 'in_refund')` → AttributeError / QWebException en render.
- **Fix:** `o.type` → `o.move_type` en la línea 36 del template activo. La línea 23 (mismo patrón) está dentro de un bloque XML comentado `<!--template...-->` — no se tocó.
- **Versiones:** roto y corregido en 16/17/18/19 (Odoo 16 también usa move_type, no type).
- **Validación:** xmllint OK en las 4 versiones.
- **Commits:** 16.0→36b45828 / 17.0→52ee5b06 / 18.0→0b930d0b / 19.0→be80600f

---

### 15 jun 2026 — feat(meli_util): host API de rescate (reverse proxy) — PROMOVIDO desde cliente Deco (v26.46)

**Archivos:** `models/company.py`, `models/meli_util.py`, `models/res_config_settings.py`, `views/res_config_settings.xml`

- **Qué:** campo `mercadolibre_http_proxy` (Char 512, `base.group_system`) en `res.company`; `get_new_instance()` ahora rutea `api_host = company.mercadolibre_http_proxy or "https://api.mercadolibre.com"` y construye config por-host cuando hay proxy (SDK: `_meli_sdk.Configuration(host=...)`; noSDK: `MeliConfiguration(host=...)`). El OAuth ya va por `_abs_url("/oauth/token")`, así que tambien se rutea. Vacío = directo (sin cambio de comportamiento).
- **Origen:** feature nacido en el cliente Deco (incidente de IP de Odoo.sh bloqueada por ML). Promovido al source para no re-conflictuar en cada sync.
- **Merge atento (no copia):** el source ya había divergido en la zona OAuth/noSDK (tiene `_abs_url`, authorize/refresh por `_abs_url`). Solo se injertó el ruteo de host en `get_new_instance`; el resto del source se preservó.
- **Sanitización:** el dominio real del proxy del cliente (`proxy.moldeointeractive.com`) NO entra al source — reemplazado por `proxy.example.com` ficticio en help/placeholder. Campo vacío por default.
- **Retry (DECISIÓN PENDIENTE, no resuelta acá):** Deco usa `requests.Session()` sin auto-retry (`retries=False`, rationale "los 429 agravan el rate-limit") mientras el source usa `LoggingRetry` (backoff 413/429/503). Se **preservó el `LoggingRetry` del source** para el path por defecto (cambio de amplio alcance); cuando el proxy ESTÁ activo se usa `retries=False` (scoped, conservador). La unificación global queda a decisión del usuario (Deco `7c676f0` 2026-05-20 es posterior al `LoggingRetry` del source `a71004cb` 2026-02-25).

---

### 13 jun 2026 — fix(orders/returns): guard cantidad-cero en devolución FULL — evita bucle de error del cron (v26.45)

**Archivos:** `meli_oerp/models/orders.py` (`_meli_return_done_pickings`)

- **Síntoma:** en órdenes **FULL** canceladas por MeLi, el cron logueaba en bucle (~cada 5 min) `Error creating return for picking FULL/OUT/NNNN: Especifique al menos una cantidad diferente a cero` y posteaba el aviso repetido en el chatter de la orden.
- **Causa:** el wizard `stock.return.picking` calcula `quantity=0` en `product_return_moves` (el stock FULL vive en el fulfillment de ML); `action_create_returns()` lanza UserError y, sin guard, el cron reintenta indefinidamente.
- **Fix:** antes de `action_create_returns()`, si `sum(product_return_moves.quantity)==0` → omitir la devolución con `_logger.info` y `continue` (no-fatal). Detectado por smoke-test en prod (Dannok).

---


### 11 jun 2026 — fix(payment_term): no forzar el término de pago (respetar el del tercero) (v40)

**Archivos:** `meli_oerp/models/orders.py`, `meli_oerp/models/shipment.py`

- **Síntoma:** órdenes importadas de MeLi quedaban en *Pago inmediato* al confirmar, pisando el término del tercero (p.ej. **crédito**) → rompía el despacho sin validar pago (caso TYL Colombia).
- **Causa:** `payment_term_id` de la orden y `property_payment_term_id` del comprador se seteaban siempre desde `mercadolibre_payment_term`; vacío escribía `False`, borrando el término propio.
- **Fix:** sólo setear el término si está configurado; si no, **no sobrescribir**. Acompaña `meli_oerp_multiple` (campo opcional).

---

### 10 jun 2026 — Tanda fixes meli jun-2026 (v26.39)

**Archivos:** `meli_oerp/models/shipment.py`, `meli_oerp/models/orders.py`, `meli_oerp/models/versions.py`, `meli_oerp/views/orders_view.xml`, `meli_oerp/views/shipment_view.xml`

1. **Carrier mapeado pisado por servicio autogenerado** — *Síntoma:* la línea de envío del SO usaba un producto de servicio creado al vuelo aunque el transportista estuviera mapeado. *Causa:* `_update_sale_order_shipping_info` sobreescribía `product_id` con el autogenerado. *Fix:* usa el producto efectivo del carrier mapeado; solo asigna producto si el carrier no tiene uno. `shipment.py`.

2. **Nombre de descarga de la etiqueta = tamaño ("1.10 Kb")** — *Síntoma:* al descargar la guía, el navegador mostraba el tamaño en vez de un nombre. *Causa:* los campos binarios de etiqueta no declaraban `filename=`. *Fix:* `filename="pdf_filename"` (PDF/ZPL) y el del preview en `orders_view.xml` y `shipment_view.xml`. Además nuevo modo `zpl_txt` (extrae el ZPL plano del zip de ML con `io`+`zipfile`, response_type `zpl2`). `shipment.py`.

3. **`meli_fix_team` reseteaba equipo/vendedor manuales** — *Síntoma:* equipo y vendedor seteados a mano se perdían al re-procesar. *Causa:* el método los reasignaba siempre y exigía compañía para `seller_team`. *Fix:* respeta team/seller seteados a mano; asigna `seller_team` aunque la cuenta no tenga compañía; user válido si `company in user.company_ids`. `orders.py`.

4. **Posición fiscal forzada siempre** — *Síntoma:* no se podía dejar la venta sin posición fiscal. *Causa:* `fiscal_position_id` se seteaba incondicionalmente. *Fix:* gate `mercadolibre_set_fiscal_position` (default True; en False → `fiscal_position_id=False`). El campo vive en `meli_oerp_multiple`. `orders.py`.

5. **`ValueError '1-01-01 00:00:00'` al escribir el shipment** — *Síntoma:* el `write` del envío reventaba con fechas año 0001. *Causa:* ML manda fechas placeholder (año < 1970) en algunos campos. *Fix:* `ml_datetime` descarta año < 1970 → devuelve `None`. `versions.py`.

6. **Envío en 0 en la primera importación** — *Síntoma:* la línea de envío quedaba en 0 al importar la orden por primera vez. *Causa:* el `shipping_amount` del pago aún no estaba completo al calcular la línea. *Fix:* `_ensure_payment_shipping_amounts` re-consulta MP los pagos aprobados con `shipping_amount=0` y completa el monto antes de calcular la línea (chequeo final + `invalidate_recordset`). `orders.py`.

7. **Fechas del envío incompletas** — *Fix (feature):* se parsean desde `shipping_option` los campos buffering_date, schedule_limit, pay_before, pickup_promise (from/to) y desired_promised_delivery. `shipment.py`/`orders.py`.

---

### 12 Mayo 2026 - fix(stock): reset meli_stock_update en moves para priorización en cron

**Commit:** `77ef170`
**Resuelve:** ERROR-005
**Archivos:** `meli_oerp/models/stock_move.py`

Cuando ocurre un stock move, `meli_update_boms()` (Step 3b) resetea `meli_stock_update = NULL`
para todos los productos ML afectados via SQL directo:

```python
self.env.cr.execute(
    "UPDATE product_product SET meli_stock_update = NULL WHERE id = ANY(%s)",
    (list(products_to_update),)
)
self.env['product.product'].invalidate_model(['meli_stock_update'])
```

Con `meli_stock_update = NULL`, el cron (ORDER BY `meli_stock_update ASC NULLS FIRST`)
procesa esos productos en el primer ciclo siguiente (5-10 min). Si ML tiene `status=paused`,
`product_post_stock()` llama `product_meli_status_active()` para reactivar.

---

### 12 Mayo 2026 - feat(stock): meli_stock_diagnostic() — red de seguridad post-cron

**Commit:** `6c7a8e2`
**Archivos:** `meli_oerp/models/company.py`

Nueva función que corre al final de cada ciclo de `meli_update_remote_stock`. Detecta:
- `status=paused` en ML + `virtual_available > 0` → `product_post_stock()` (reactiva)
- `status=active` + `ml_qty=0` pero Odoo tiene stock → push corrección
- `meli_available_quantity=0` + `ml_qty>0` + `status=active` → SQL update (sincroniza meli_qty desde ML)

Respeta `meli_update_stock_blocked`. Protegida con try/except para no romper el cron.

---

### 12 Mayo 2026 - fix(stock): fulfillment skip en cron de stock

**Commit:** `c3ec111`
**Archivos:** `meli_oerp/models/company.py`

Productos con `meli_shipping_logistic_type` conteniendo `'fulfillment'` ya no generan
API calls a ML (ML rechaza stock updates en almacenes fulfillment). Guard antes del loop:
`meli_stock_error="fulfillment"`, `continue`. Aplica en `meli_update_remote_stock` y
`meli_update_remote_stock_rt`.

---

### 10 Abril 2026 - fix(webhook): csrf=False en endpoints /meli_notify

**Resuelve:** ERROR-007
**Archivos:** `meli_oerp/controllers/main.py`, `meli_oerp_multiple/controllers/main.py`

Agregado `csrf=False` a los decorators de route de `/meli_notify` y `/meli_notify/<string:meli_login_id>`.

---

### 10 Abril 2026 - fix(billing_info): migración a endpoint v2 con normalizador de formato

**Resuelve:** ERROR-006
**Archivos:** `meli_oerp/models/orders.py`

Migrado de `/orders/{id}/billing_info` a `/orders/billing-info/{SITE_ID}/{BILLING_INFO_ID}`
con header `x-version: 2`. Agregado normalizador de claves para mapear el nuevo schema
anidado al formato esperado por el código consumidor.

---

### 05 Mayo 2026 - fix(orders): cap seller_discount condicional en meli_amount_to_invoice

**Resuelve:** ERROR-004
**Archivos:** `meli_oerp/models/orders.py`

`amounts.seller` de `/orders/{id}/discounts` tiene dos semánticas. El cap solo se aplica
cuando `(paid - seller_discount) < amount_total`:

```python
if _coupon_cap > 0 and self.amount_total > 0:
    _uncapped = (self.meli_paid_amount or 0.0) - seller_discount
    if _uncapped < self.amount_total:
        seller_discount = min(seller_discount, _coupon_cap)
```

---

### 05 Mayo 2026 - fix(odoo19): eliminar _sql_constraints obsoletos (23 warnings)

**Resuelve:** ERROR-003
**Archivos:** 8 modelos en meli_oerp, meli_oerp_multiple, meli_oerp_stock, odoo_connector_api

Eliminados `_sql_constraints = versions.sql_constraints_if_no_unique_index(...)` de 14 modelos.
Todos ya tenían `UniqueIndex`/`Constraint` como atributos de clase.

---

### 2026-05-08 — FIX-011: Odoo 19 — orders_view xpath `locked` eliminado `[19.0.scoremx]`

**Commit:** `400f4f2`
**Resuelve:** ERROR-006
**Archivos:** `meli_oerp/views/orders_view.xml`

El xpath `//field[@name='locked']` fallaba porque `locked` no existe en Odoo 19.
`<field name="picking_ids" invisible="1"/>` se movió directamente dentro del primer `button_box` xpath, eliminando el xpath separado que dependía del campo eliminado.

**Patrón:** Antes de usar xpath por nombre de campo, verificar que el campo sigue existiendo en la vista base de la versión de Odoo objetivo.

---

### 2026-05-08 — FIX-010: Cupón ML — denominador correcto (con IVA) + control `meli_coupon_discount_on_invoice` `[17.0.elvimarta]`

**Commit:** (v26.28)
**Resuelve:** ERROR-005
**Archivos:** `meli_oerp/models/orders.py`, `meli_oerp_accounting/models/company.py`

**Fix:**
1. El cálculo del % de descuento ahora usa el precio bruto con IVA como denominador:
   ```python
   tax_pct = sum(t.amount for t in line.tax_id if t.amount_type == 'percent' and not t.price_include)
   total_gross += line.price_unit * line.product_uom_qty * (1.0 + tax_pct / 100.0)
   discount_pct = round(coupon_amount / total_gross * 100.0, 6)
   ```
2. El descuento solo se aplica si `config.meli_coupon_discount_on_invoice = True` (campo nuevo en `res.company`).
3. Cuando `meli_coupon_discount_on_invoice = False` (default): si la orden tenía descuentos incorrectos del bug anterior, se detectan y limpian (compara contra `pct_bug` y `pct_ok` con tolerancia 0.01).

---

### 2026-05-05 — FIX-009: CSRF fix en /meli_notify `[19.0.keleb]`

**Commit:** pending
**Resuelve:** ERROR-002
**Archivos:** `meli_oerp/controllers/main.py`, `meli_oerp_multiple/controllers/main.py`

Agregado `csrf=False` y `methods=['POST']` a ambas rutas de notificación ML. Sin este fix Odoo 17 rechazaba todos los POST externos con 400.
El módulo multiple también valida `application_id` vs `client_id` y `user_id` contra los vendedores autorizados de la cuenta.

---

### 2026-05-05 — FIX-008: Migración a billing_info v2 `[19.0.keleb]`

**Commit:** pending
**Resuelve:** ERROR-003
**Archivos:** `meli_oerp/models/orders.py`

Nuevo endpoint `/orders/billing-info/{SITE_ID}/{BILLING_INFO_ID}` con header `x-version: 2`.
La respuesta v2 tiene estructura nested distinta a v1. Se implementó un normalizador que convierte el response v2 al formato legacy UPPERCASE flat, transparente para el código existente.
El método `_get_billing_info_extra_headers()` agrega el header `x-version: 2` al SDK.
Fallback automático al endpoint legacy si el v2 falla.
Mapeo de `INVOICE_TYPE` para MLA derivado del `doc_type` cuando el campo no viene en v2 (CUIT → Factura A, DNI → Factura B).

---

### 2026-05-05 — FIX-007: Seller discount capping para cupones `[19.0.keleb]`

**Commit:** `bf2931f`, refinado en `c73eb35`
**Resuelve:** ERROR-004
**Archivos:** `meli_oerp/models/orders.py`

Lógica: cap el `seller_discount` al monto del cupón **solo si** `(paid_amount - seller_discount) < amount_total`.
Si la condición es falsa, el descuento es legítimo (no es un descuento de lista) y no se capea.
Ejemplo: paid=$57,960, discount=$24,038, total=$54,725 → `(57,960 - 24,038) = $33,922 < $54,725` → cap a coupon=$5,288 → invoice=$55,289 ≈ total ✓

---

### 2026-05-05 — FIX-006b: meli_repair_missing_pickings `[cross-client]`

**Commit:** (parte de 26.26)
**Archivos:** `meli_oerp/models/orders.py`

Nuevo método `meli_repair_missing_pickings()`. Detecta stock moves en `state in ('confirmed','assigned','partially_available')` sin `picking_id`. Los asigna a un picking existente vía `_assign_picking()` o crea uno nuevo. Retorna `{repaired: N, skipped: M}`.
Llamado automáticamente si `confirm_ml()` detecta que la orden confirmada tiene 0 pickings.

---

### 2026-05-02 — FIX-004: Fix upgrade error action_create_mercadolibre_account `[16.0.shoppy]`

**Commit:** `af33b78`
**Origen:** 16.0.shoppy
**Archivos:** meli_oerp_multiple/models/company.py

El método fue eliminado por merge upstream pero la BD aún tenía una vista que lo referenciaba como botón `type="object"`. Se restauró el método.

---

### 2026-05-02 — FIX-003: Fix coupon_amount no capturado desde charges_details `[16.0.shoppy]`

**Commit:** `4568192`, re-activado en `f46ebc4`
**Origen:** 16.0.shoppy
**Archivos:** orders.py

El `order.coupon_amount` quedaba en 0 porque el order JSON de ML no incluía el campo `coupon`. La info del cupón solo llegaba en `charges_details` del pago (type=coupon, name=coupon_rebate). Se activó la actualización de `order.coupon_amount` desde charges_details y se aplica `line.discount` proporcional a las líneas de venta.

---

### 2026-05-02 — FIX-002: Fix doble descuento de cupón `[16.0.shoppy]`

**Commit:** `97adc37`
**Origen:** 16.0.shoppy
**Archivos:** orders.py

`_set_product_unit_price` restaba el cupón del unit_price, y luego el código nuevo también aplicaba `line.discount`. Resultado: doble descuento. Se eliminó la resta de cupón de `_set_product_unit_price` — el descuento se aplica solo vía `line.discount` (proporcional, correcto).

---

### 2026-05-02 — FIX-001: Fix AttributeError meli_shipment en mercadolibre.orders `[16.0.shoppy]`

**Commit:** `322fa4e`
**Origen:** 16.0.shoppy
**Archivos:** orders.py

El código de tracking number en nombre de venta usaba `order.meli_shipment` pero el campo en `mercadolibre.orders` se llama `shipment` (Many2one). El campo `meli_shipment` es de `sale.order`. Corregido a `order.shipment`.

---

### 2026-04-30 — FIX-001: Permalink API con access_token `[19.0.tecnolosys]`

**Commit:** `e0d262a`
**Resuelve:** ERROR-001
**Origen:** 19.0.tecnolosys
**Archivos:** models/product.py

Se agregó `access_token` a la URL del permalink API. Ahora la URL se construye como:
`https://api.mercadolibre.com/items/{meli_id}?include_attributes=all&access_token={token}`
El token se obtiene directamente de `meli.access_token`.

---

### 24 jul 2026 — Backport: `sale.order.meli_unread_messages` no se materializaba, `-u meli_oerp` abortaba con ParseError (v16.0.26.86) [#499 Deco/KPI]

**Backport idéntico del fix verificado en 19.0** (commits `2b9e9ca9` + `8f175a74`). El bug es
byte-idéntico en 16/17/18/19: mismo `models/orders.py` (líneas 116-117: `meli_order_id` Char +
`meli_orders` Many2many) y mismo `models/sale_order.py` huérfano con los `related` rotos.

**Causa raíz:** `models/sale_order.py` (que define `class SaleOrder(models.Model): _inherit = "sale.order"`
con `meli_unread_messages`/`meli_messages_link` como `related`) **nunca fue importado** desde
`models/__init__.py` (no hay `from . import sale_order`) — código muerto desde el port inicial a 13.0.
La extensión de `sale.order` que Odoo **sí** carga es la clase `sale_order` de `models/orders.py`, donde
`meli_order_id` es `Char` (no `Many2one`) y el vínculo real a `mercadolibre.orders` es el Many2many
`meli_orders` — por eso el `related` nunca podía funcionar (un related no atraviesa un x2many). La vista
`orders_view.xml` (filtro `meli_unread_msgs`, domain `[('meli_unread_messages','>',0)]`) fallaba con
`ParseError: Unknown field "sale.order.meli_unread_messages"`.

**Fix:** en `models/orders.py` (clase activa) se agregaron los dos campos como **compute** (mismo patrón que
el `_meli_status_brief` ya existente: `morder = order.meli_orders and order.meli_orders[0]`):
`meli_unread_messages` (Integer, `store=True`, `_compute_meli_unread_messages`, depends
`meli_orders.meli_unread_messages`) y `meli_messages_link` (Char, sin store, `_compute_meli_messages_link`,
depends `meli_orders.meli_messages_link`). **Dos computes separados** (no uno compartido) porque difieren en
`store` — evita el warning "inconsistent store". Los campos destino `meli_unread_messages`/`meli_messages_link`
ya existen en `mercadolibre.orders` (misma `orders.py`, ~línea 5089). En `models/sale_order.py` (archivo muerto)
se quitaron las 2 líneas `related` rotas y se dejó una nota de por qué el archivo es inerte — **NO** se reactivó
el import (refactor fuera de alcance).

**Archivos:** `models/orders.py`, `models/sale_order.py`, `__manifest__.py` (.85 → .86).
**Verificación:** `py_compile` OK de los .py tocados. Instalación en instancia real: a cargo del usuario.
Branch `claude/fix-sale-order-meli-unread-16.0` (push automático). Merge a `16.0` / promoción a deploy: a
confirmar con el usuario.

---

## 16.0.26.213 — 9-oct-2026 — #661 (542) access_token de ML en URLs/campos
- **Síntoma:** el token de ML quedaba en `mercadolibre.payments.mercadopago_url` (guardado), en `meli_permalink_api` (pantalla), en los links del wizard de etiquetas y en `full_links` (JSON con el token como CLAVE), y `domain_discovery` lo logueaba con `_logger.info(url)`.
- **Fix:** controller `controllers/token_views.py` (`/meli/item_api/<id>`, `/meli/shipment_labels`, auth=user + internos, ids validados, check de lectura) que pone el token en `Authorization: Bearer`; hooks `meli.util._meli_view_instance` y `mercadolibre.shipment._meli_label_instance` (multiple los pisa por cuenta); agrupación por `sha256(token)[:12]`.
- **Migración 16.0.26.213:** limpia mercadopago_url, pdf_link, meli_warning.message(_html) y vacía full_links. Probada en PG16 y en odoo19mint (rollback).

## 16.0.26.222 — 13-oct-2026 · migración SLA renombrada (26.188 → 26.222)
- La migración de #431 (llenar `meli_handling_limit` almacenado por SQL) vivía en `migrations/16.0.26.188/`: ninguna base por encima de 26.188 la habría corrido y Odoo recalcularía el related registro por registro. Se movió a `16.0.26.222/`; es idempotente (`ADD COLUMN IF NOT EXISTS` + `UPDATE`). Probado: instalado 26.221 → `-u` 26.222 en 16/17/18/19, la migración corre (banco Postgres, 13-oct).

## 26.306 (25-oct-2026) — #607 PetMarkt 393: `cancel_return_full=1` sin `by_reason`
**Causa:** `models/orders.py` `_meli_return_done_pickings`, guard FULL (26.171/26.278): sólo se levantaba con el
context `meli_cancel_return_full`, que arma únicamente `_meli_cancel_by_reason` (política by_reason). En el modo
legacy el parámetro no tenía efecto ⇒ FULL nunca devolvía. Medido en la 393 (pase 26.294): 129 de 131 salidas
de ventas canceladas son FULL.
**Fix:** el guard se levanta con el context **o** con el parámetro (`_meli_cancel_return_full_on()`). Sin el
parámetro: idéntico. Motivos, pack_splitted legacy y anti-duplicado siguen igual.
**Tests:** `tests/test_26306_full_return_legacy.py` (tag meli_26306, 7 casos: FULL legacy sin/con param,
no duplica, motivo fuera de lista, pack_splitted, by_reason+param = 1 devolución, no-FULL sin cambios).
Fix 7/7 en 16-19; control origin 26.305 rojo en 02/03. Suites /meli_oerp,/accounting,/multiple,/stock: 0
regresiones (preexistentes idénticas fix/ctl). Accounting: `tests/test_26306_sign_invoice.py` (regresión de
meli_sign_invoice, fix de 26.302): 4/4; control accounting pre-302 ⇒ NameError: name 'config' is not defined.

## 26.334 (28-oct-2026) — «Nueva Lista de Precios» ignorada al publicar + aviso de atributos faltantes
**Causa:** `meli_oerp_multiple` `_product_post` llamaba a `set_meli_price(config)` sin la lista; en `meli_oerp`
`set_meli_price` un `plist` explícito iba ÚLTIMO (`pl_usd or config.mercadolibre_pricelist or plist`) ⇒ nunca
se usaba. `force_meli_new_pricelist` sólo llegaba al binding (`update_price`): en modo familia / sin binding
(cuenta user_product_seller) el body salía con la lista de la cuenta y el binding mostraba la de la regla.
Medido en un cliente: lista elegida ⇒ body 64.040 (lista de la cuenta) vs 70.436,52 (regla costo×2,2 + IVA).
**Fix:** `set_meli_price`: `pl = plist or pl_usd or config.mercadolibre_pricelist` (nadie pasaba `plist`: sin
cambio para el resto); `_product_post` pasa `plist=_meli_resolve_new_pricelist(force_meli_new_pricelist)`
(record o id). Aviso del pre-flight: `_meli_missing_attributes_where` separa campo de la pestaña ML
(BRAND/MODEL/SELLER_PACKAGE_*), Código de barras (GTIN) y línea en «Atributos y variantes» (resto).
**Tests:** `meli_oerp_multiple/tests/test_26334_lista_ml_y_aviso_atributos.py` (tag meli_26334, 5 casos).
Fix 5/5 en 16-19; control origin 26.333 en 18: 5 FAIL de 5. Suites /meli_oerp,/meli_oerp_multiple: 18 0/293,
17 0/329, 19 0/280; 16 0F+3E/333 (test_meli_cancel: base sin plan contable, ajeno).

## 26.348 (2-nov-2026) — #543 transportista de OTRA compañía en venta ML multiempresa
- **Síntoma:** cía 2 recibe venta con envío "Estándar"; el único carrier con ese nombre es de la cía 1 ⇒ `sorder.carrier_id = …` levanta UserError "company inconsistencies" ⇒ se revierte la importación entera (ni `mercadolibre.orders`).
- **Causa:** `_update_sale_order_shipping_info` 2º fallback `delivery.carrier.search([name])` SIN filtro de compañía (`order company_id asc` ⇒ gana la 1); mismo patrón en `_meli_find_shipping_product` (paso 2); `resolve_carrier` devolvía el carrier de un mapeo compartido aunque fuera de otra cía; el create usaba `self.company_id` (recordset).
- **Fix:** helpers `meli_carrier_by_name` (cía del pedido ⇒ compartido, nunca otra) y `meli_carrier_company_ok`; la compañía es la del PEDIDO (`sorder.company_id`); el carrier nuevo se crea en esa compañía.
- **Test:** `tests/test_26348_carrier_compania.py` (7). Sin el fix reproduce el UserError de producción.

## 26.367 (3-nov-2026) — pack_splitted legacy: gemela despachada ⇒ devolver el duplicado y cancelar [502]
- Síntoma (502 Shoppy, FULL, cancel_mode legacy): ML divide el carrito, cancela la original y crea la gemela; las dos
  MLF/OUT quedan done al importar. E3 26.171 dejaba la original abierta por "salida hecha" ⇒ venta doble, factura
  manual doble, stock FULL descontado dos veces. El remedio (#624, 26.288) existía sólo con cancel_reason_policy=by_reason.
- Fix: `_meli_cancel_pack_split_twin_ctx` en `meli_cancel_with_detail`: salida propia done + sin factura publicada +
  gemela con salida done ⇒ devolución (FULL incluida, ignora guarda 26.335) y cancelación. Opt-out
  `meli_oerp.cancel_pack_split_twin_return=0`. Con factura publicada: igual que antes (aviso + actividad 26.354).
- Tests: tests/test_26367_pack_split_gemela_legacy.py (tag meli_26367, 6). Control origin 26.363: 2F/6.
- Relacionado: en 16.0 prod 502 corría 26.239 SIN 26.229 `_meli_pack_sync_cancelled` (carrito de ≥2 órdenes canceladas
  quedaba meli_status=paid ⇒ sin camino de cancelación ni guarda de factura #148). Ya está en origin desde 26.229.

## 26.401 (13-nov-2026) — un 4xx/5xx sin clave «error» se leía como éxito
- **Síntoma:** en una instancia nuestra (cuenta con token muerto) cientos de `PUT /items … 401 invalid access token`
  en una semana y el cron de precio reportando cada corrida «success» con N publicaciones OK.
- **Causa:** ML manda el 401 como `{"code": "unauthorized", "message": "invalid access token"}`, sin `error`.
  Todos los llamadores deciden con `"error" in rjson` ⇒ el rechazo pasaba como publicado.
- **Fix:** `models/meli_util.py:MeliApiNoSDK._parse_response` — todo dict de un status >= 400 sale con
  `error` (el `code` de ML o `http_<status>`) y `status`. El caso «body vacío» (4-ago) queda igual.
- **Test:** `tests/test_put_rechazado_no_es_exito.py` (tag `meli_put_rechazado`).

## 26.673 (22-dic-2026) — «Imprimir Guías» con más de 50 envíos o con uno no imprimible fallaba entero
- **Causa:** `/meli/shipment_labels` mandaba todos los ids en una llamada (tope de ML: 50) e incluía FULL / sin habilitar ⇒ 400.
- **Fix:** tandas de 50 unidas (`shipment_labels.combine_zpl`, `merge_pdf`) y `_meli_label_printable()` en el asistente.
- **Deuda (previa, sin tocar):** `mercadolibre.shipment.company_id` es related NO guardado y la regla multi-compañía filtra por él:
  con 300.000 envíos y `work_mem` de 4 MB la lista de Envíos SIN filtros pasa los 25 s (0,2 s con 64 MB). Salida: guardarlo,
  con llenado por SQL.
