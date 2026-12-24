# meli_oerp - Changelog

## 18.0.26.747 — 24-dic-2026 · Mercado Libre apagó la consulta de publicaciones en lote (410 Gone)
- `GET /items?ids=` pasó de un 403 parcial a **410 Gone** con una página HTML. Las publicaciones ya se leían de a una, pero el
  lote se seguía intentando: un pedido perdido y un aviso en el log cada 20. Ahora el 410 cuenta como apagado y no se insiste por 6 h.
- Un 502/503 no lo apaga. Sin migración. Tests `meli_26747` (5).

## 18.0.26.674 — 22-dic-2026 · Cancelaciones de ML: nota de crédito en borrador, saldo de devoluciones anuladas y filtro igual al cartel (pedido de un cliente)
- **Nota de crédito en borrador sin número:** la venta no abría (el cartel concatenaba su nombre, vacío). Ahora enlaza la nota existente con su
  importe, pide completarla y no crear otra; muestra facturado, regularizado y saldo, y avisa si la factura registra cobros.
- **Saldo de la devolución:** manda lo entregado menos lo devuelto hecho. Anular una devolución ya no da el caso por resuelto.
- **Una sola condición** (`_meli_cancel_is_pending`) para el cartel y para «ML: cancelaciones con pendientes»: la venta sin cancelar
  en Odoo y la salida todavía abierta también cuentan. `meli_cancel_covered` sigue sin seguimiento. Migración que recalcula lo guardado.
- **Permisos:** el cartel se calcula con sudo; un perfil sin acceso a facturación o envíos ya no recibe error al abrir la venta.
- **Freno de despacho que falla:** paso «NO despachar» en el cartel, aviso y una tarea. No confunde el guardado de una devolución con una salida.
- **FULL entregado con la salida anulada:** se muestra la contradicción en lugar de «salidas frenadas».
- Menú MercadoLibre → **Cancelaciones con pendientes** (vigentes y canceladas).
- Tests: `tests/test_26674_cancel_pendientes.py` (13).

## 18.0.26.673 — 22-dic-2026 · Envíos: qué etiquetas faltan imprimir, SKU del paquete y etiquetas combinadas por SKU (pedido de un cliente)
- **Filtros «Etiqueta pendiente de imprimir» y «Etiqueta impresa»** en Envíos, columna «Etiqueta» y campo `meli_label_state`
  (calculado y buscable, sin columna: No lleva · Sin habilitar por ML · Pendiente · Impresa). Criterio en `models/shipment_labels.py`.
  - **Pendiente:** me2, no FULL, `ready_to_ship`, que nadie abrió desde Odoo y que ML tiene en `ready_to_print`; **o** que sigue en
    el depósito (printed, in_packing_list, ready_for_pickup…) y la única que la bajó fue Odoo (`meli_label_downloaded_date`).
    Motivo: para ML, bajarla por API ya es «impresa»; con la descarga automática prendida el estado de ML no dice si está en papel.
  - **Impresa:** ML la registró impresa y no la bajó Odoo, o una persona abrió el combinado / la marcó (`meli_label_opened_date`).
  - Es según el último dato del envío en Odoo: lo refrescan el cron de etiquetas, la re-importación o «Actualizar datos de envío».
- Acciones masivas «Marcar etiqueta de ML como impresa» y «Volver etiqueta de ML a pendiente».
- **`meli_sku`** (Char, stored, index): columna, búsqueda, agrupación y orden. Lista ordenada y sin repetir de los SKU del paquete
  (SKU de Odoo → SKU de la publicación → código de la publicación): el mismo producto comparte valor exacto y el carrito mixto
  queda en su grupo. Renombrar el SKU de un producto no recalcula el histórico. Sólo escribe si cambió.
- **Combinado de «Imprimir Guías»:** ordenado por SKU y sin envíos repetidos. ML acepta 50 envíos por llamada (más ⇒ 400): el link
  pide en tandas y entrega UN archivo (hasta 200). Quedan afuera, informados, los que harían rechazar la tanda entera (FULL, fuera de
  me2, sin habilitar). Si una tanda falla se informa el error: nunca un archivo incompleto.
  - ZPL: los bloques se reordenan en Odoo por número de envío; si alguno no se reconoce, queda como lo mandó ML.
  - PDF: se piden en ese orden; ML arma la hoja y su documentación no garantiza que lo respete (sin confirmar).
  - Modo «ZPL (txt)»: el combinado baja como `.zpl` plano (antes, el zip). La descarga individual toma el archivo con `^XA`,
    no el primero del zip.
- Migración pre: `meli_sku` por SQL. Tests `meli_26673` (13).

## 18.0.26.672 — 22-dic-2026 · Cancelación de ML: el cartel lee el estado real de la devolución, sigue con la venta cancelada y frena lo que no salió
- **Bug:** el cartel «Cancelada en MercadoLibre — pendiente en Odoo» decidía «devolución ya creada» mirando
  `origin_returned_move_id` **sobre la salida** (siempre vacío: el vínculo vive en la entrada) ⇒ pedía «Crear devolución»
  aunque existiera. Ahora `_meli_cancel_return_report` lee `returned_move_ids` de cada salida hecha y da el paso concreto:
  falta (crear por el saldo) · existe sin validar (completarla: validar sólo lo recibido) · parcial (saldo) · hecha (✓) ·
  anulada (verificar; no se regenera). Con link al documento. Facturas: falta NC por el importe que resta (`_meli_cancel_invoice_report`).
- **Seguimiento con la venta ya cancelada:** campo nuevo `sale.order.meli_cancel_followup` («ML: cancelación con pendientes»,
  stored, index): ML cancelada y queda una salida hecha sin devolución resuelta o una factura publicada sin NC por el total
  (no cuenta «venta cubierta por ML»). El cartel sigue visible mientras haya pendientes aunque la venta esté cancelada en Odoo.
  Filtro «ML: cancelaciones con pendientes (incluye canceladas)» en Órdenes y Cotizaciones (las canceladas se ven en
  Cotizaciones: la acción de Órdenes las excluye) + columna opcional (oculta).
- **Frenar lo que no salió:** ML cancela y la factura publicada impide cancelar la venta (modo legacy) ⇒
  `_meli_cancel_stop_open_pickings` cancela los albaranes NO hechos (salida y pick/pack previos) y libera sus reservas; no
  toca lo hecho ni las devoluciones. Aviso único en la venta.
- **La devolución sin validar sobrevive a la cancelación automática:** la cascada del core (`sale_stock._action_cancel`)
  cancelaba también las devoluciones pendientes de la venta ⇒ con «Crear sin validar» la devolución moría en el mismo
  segundo y el reingreso real no quedaba para registrar. `_meli_action_cancel` pasa `meli_keep_pending_returns` y
  `stock.picking.action_cancel` las excluye (models/stock_picking_keep_returns.py). Cancelar a mano desde Odoo no cambia.
  Ayuda de «Devolucion de mercaderia al cancelar pedido» actualizada (y su gemelo en meli_oerp_multiple).
- Sin migración: el `-u` calcula `meli_cancel_followup` sobre todas las ventas (cortocircuito para las no canceladas en ML).
- Tests `meli_26672` (7 en meli_oerp + 6 en meli_oerp_stock).

## 18.0.26.671 — 21-dic-2026 · Opción «Usar el contacto fiscal como cliente del pedido» + referencia de entrega sin «0,0» (pedido de un cliente)
- **Mejora:** con «Importar clientes» la venta quedaba a nombre del **perfil de Mercado Libre** y sólo la factura iba al
  contacto fiscal (DNI/CUIT, Modo 3). Opción nueva `mercadolibre_order_partner_fiscal` (compañía; en multi-cuenta, la
  configuración de la cuenta), **apagada por defecto**: el cliente de la venta pasa a ser el contacto fiscal. La entrega
  (destinatario, hijo del perfil) y el depósito no cambian; la factura sigue yendo al contacto fiscal (A/B según su
  condición de IVA); el perfil queda vinculado (`meli_buyer_partner_id`) y el nickname en la venta.
- **Reglas** (pura `address_lock.order_customer_id`): pegajosa — una venta ya a nombre del fiscal no vuelve al perfil
  (re-importación, opción apagada después); una venta existente pasa al fiscal sólo en presupuesto y sin facturas; no
  actúa con «Contacto predeterminado» / «Contacto de facturación predeterminado» ni con la factura cambiada a mano (K03).
  Sin entrega de ML: la del perfil (nunca la dirección fiscal). Hook en `orders.py` y en el camino de packs (`shipment.py`).
- **Referencia de entrega:** ML completa `receiver_address.comment` con «0,0 Referencia: 0,0 Entre: …»; `street2` se
  escribe sin los tramos de sólo ceros (`address_lock.clean_address_comment`; si no hay relleno, el texto queda intacto).
- **Nombre repetido:** la entrega que se llama igual que el perfil de ML se muestra «Juan Pérez», no «Juan Pérez, Juan Pérez».
- **Migración** `18.0.26.671/post-migrate.py`: recalcula el nombre completo de esas entregas y limpia el «0,0» de las
  referencias ya guardadas (no toca direcciones editadas a mano; re-registra la huella K03).
- Tests `meli_26671` (21): reglas puras, importación con/sin opción (Consumidor Final y Responsable Inscripto; y sin localización),
  re-importación, venta confirmada, predeterminado, nombre de entrega, migración.

## 18.0.26.670 — 21-dic-2026 · /meli_login ya no dice «CONECTADO» si Mercado Libre no entregó el token
- **Bug:** el callback `/meli_login` mostraba «CONECTADO A MERCADOLIBRE» aunque `/oauth/token` respondiera error (p.ej.
  app del DevCenter con PKCE activado: 400 «code_verifier is a required parameter») y además escribía en la compañía
  el token de la instancia (el anterior, o vacío). La cuenta quedaba desconectada sin ningún aviso.
- **Fix:** si la respuesta no trae `access_token`, no se toca la compañía y la página muestra el mensaje de ML
  (escapado; sólo message/error/status/cause, nunca code ni tokens) con un enlace para reintentar. Helpers
  `meli_login_access_token` / `meli_login_error_text` / `meli_login_error_html` en `models/meli_util.py`.
- Test `meli_26670` (5): helpers + callback HttpCase con cliente ML simulado (sin token ⇒ error y tokens intactos;
  con token ⇒ conecta como siempre). Sin migración. PKCE en sí: opción para el release de enero-2027.

## 18.0.26.666 — 19-dic-2026 · Venta cancelada: el stock se publica sólo en las cuentas con «Publicar Stock» prendido (pedido de un cliente)
- **Hueco que dejaba 26.664:** la guarda mira la cuenta **de la venta**, pero publicar el stock de un producto
  (`product.product_post_stock()` sin config, en meli_oerp_multiple) recorre **todas** sus vinculaciones, una por cuenta.
  Con varias cuentas y la publicación de stock apagada en algunas (el stock lo maneja otro sistema), una cancelación en
  una cuenta prendida escribía stock también en las publicaciones de las cuentas apagadas.
- **Fix:** `meli_stock_post_now` publica cada producto por `_meli_cancel_post_product`: si el producto tiene
  `mercadolibre_bindings`, se filtran por `_meli_binding_post_stock_on` (`connection_account.configuration` ›
  compañía de la cuenta, campo `mercadolibre_cron_post_update_stock`; sin cuenta o sin campo ⇒ se publica, como antes).
  - todas prendidas (o meli_oerp sin multiple) ⇒ `product.product_post_stock()`, **mismo camino de siempre**;
  - ninguna ⇒ no publica (el producto no cuenta como publicado);
  - mixto ⇒ `product_post_stock()` sólo sobre las vinculaciones prendidas.
  - Log info `meli_cancel_stock: se omite republicar stock en ML de <producto> en N vinculación(es) de cuenta(s) con
    «Publicar Stock» apagado (<cuentas>); se publica en M`.
- Tests `meli_26666_cancel_stock_por_cuenta` (6): todas prendidas ⇒ camino de siempre; todas apagadas ⇒ 0; mixto ⇒ sólo
  la prendida; sin cuenta/campo ⇒ sin cambio; por `meli_stock_post_now`: flag False ⇒ 0 llamadas a `product_post_stock`,
  True ⇒ 1.
- Port 1:1 en 16.0–20.0 (archivo idéntico en las 5 series). Sin migración ni cambio de datos.

## 18.0.26.665 — 19-dic-2026 · Contactos genéricos de la config: sin write redundante de meli_update_forbidden (bug de flota)
- **Bug** (reportado por el dev de un cliente): al importar cada pedido, `shipment.py` y `orders.py` asignaban
  `meli_update_forbidden = True` a los contactos genéricos de la config (`mercadolibre_contact_partner`,
  `_invoice_partner`, `_shipping_partner`) **aunque ya valiera True**. El ORM escribe igual (`write_date`/`write_uid`), así
  que dos importaciones concurrentes se disputaban la misma fila de `res.partner` ⇒ `could not serialize access`.
- **Fix:** se asigna sólo si todavía no está marcado (`if p and not p.meli_update_forbidden`). Sin cambio funcional: el
  contacto queda marcado igual la primera vez. En esta serie: `models/shipment.py:1983/1988/1993`, `models/orders.py:7393/7398/7403`.
- Sin migración ni cambio de datos.

## 18.0.26.664 — 18-dic-2026 · La venta cancelada ya no escribe stock en ML si no corresponde (bug de flota)
- **Bug:** al importar (o actualizar) una orden que en ML está cancelada, la venta se cancela en Odoo y
  `_meli_cancel_stock_followup` (26.412) publicaba después del commit el stock de Odoo de sus productos
  (`meli_stock_post_after_commit` → `product_post_stock`), en `republish` y también en `hold` (publicaba 0), **sin mirar
  «Publicar Stock» ni si la base está neutralizada**. Un cliente con la publicación de stock apagada recibía escrituras
  de stock en ML con cada cancelada importada, y un staging conectado a la cuenta real le pisaba el stock real.
- **Fix:** `sale.order._meli_cancel_stock_post_skip_reason(config)` decide antes de encolar la publicación:
  - base neutralizada ⇒ **nunca** (el opt-in 26.663 vale sólo para el token, no habilita escrituras);
  - «Publicar Stock» (`mercadolibre_cron_post_update_stock`) apagado ⇒ no. Manda la primera fuente que tiene el campo:
    config del flujo (la de la cuenta con meli_oerp_multiple) › su compañía › la de la venta › la del entorno. Es la
    misma llave que respeta el push de stock por cron; **no** es `publish_stock` («Publicar Stock Avanzado», el modo
    por ubicaciones), que apagado sólo significa «calcular sin ubicaciones».
  - Log `meli_cancel_stock: se omite republicar stock en ML de la venta <id> (<SO>): <motivo>`.
  - Segunda guarda en `meli_stock_post_now`: en base neutralizada no publica nada (cualquier llamador).
  - Con `hold` la retención local (`meli_stock_hold`) se marca igual: es dato de Odoo, sin red.
- Tests `meli_26664_cancel_stock_gate` (8): «Publicar Stock» apagado ⇒ 0 llamadas (republish y hold); la config de la
  cuenta manda sobre la compañía; neutralizada ⇒ 0 aun con el opt-in del token, y 0 en `meli_stock_post_now`; prendido +
  base normal ⇒ comportamiento de siempre. `test_26412` fija la precondición (Publicar Stock prendido, base normal).

## 18.0.26.663 — 18-dic-2026 · Opt-in para renovar el token en base de prueba (base neutralizada)
- Helper `meli.util._meli_refresh_blocked_neutralized(account=None)`: True sólo si la base está neutralizada y no hay
  opt-in. Con cuenta (meli_oerp_multiple) decide el campo `meli_allow_refresh_neutralized`; sin cuenta (mono-cuenta,
  credenciales en la compañía) decide el `ir.config_parameter` **`meli_oerp.allow_refresh_neutralized`** (True/1).
- La guarda de `get_new_instance` (compañía) y la del cron «Get Meli State» (`res.company.get_meli_state`) usan el helper:
  sin opt-in el comportamiento es el de siempre.
- `data/neutralize.sql`: borra el parámetro en cada neutralización (un duplicado nuevo nunca lo hereda).

## 18.0.26.662 — 18-dic-2026 · Índices en mercadolibre.orders y menos lecturas del reintento sin items
- **Índices:** `mercadolibre.orders.sale_order` y `.shipping_id` pasan a `index='btree_not_null'`. Las búsquedas por venta
  (`_meli_sale_ml_orders`, en cada cancelación/confirmación) y por envío + compañía (costo de envío del vendedor) leían la
  tabla entera en cada llamada. `shipping_id` es casi único: el índice simple alcanza, no hace falta uno compuesto con
  `company_id`. El `-u` crea los dos índices (CREATE INDEX normal; en tablas de decenas de miles de filas, segundos).
- **Reintento de órdenes sin items:** la búsqueda no es indexable (NOT EXISTS sobre los items) y recorre las órdenes de la
  cuenta. Si da vacía, el cron no la repite para esa cuenta/compañía durante 30 min (por proceso; sólo con `commit=True`,
  el camino del cron). Con resultados se busca siempre.
- Sin cambios de vistas ni de datos XML. Tests `meli_p26662` (en meli_oerp_multiple).

## 18.0.26.661 — 17-dic-2026 · Importación sin reproceso, guarda de confirm_ml, auditoría de devoluciones, menos ruido
- **Cron de pedidos sin reproceso:** `mercadolibre.orders.meli_last_updated` (nuevo, Datetime) guarda el `last_updated` de ML.
  `orders_query_iterate` (paso «consulta» del cron de pedidos, `date_desc` + `mercadolibre_cron_orders_limit`) saltea las
  órdenes que ya existen CON venta y que ML no cambió (`_meli_order_json_unchanged`); antes re-escribía las N más nuevas en
  cada corrida (líneas, facturación, confirm_ml, /sla). Sin dato guardado, sin venta o sin registro ⇒ se procesa como
  siempre; contexto `meli_force_reprocess=True` fuerza. Con límite explícito ahora **pagina con offset** mientras la página
  entera sea nueva/cambiada, hasta `_MELI_QUERY_MAX_PAGES = 5`; el aviso de «ventana TRUNCADA» pasa a INFO.
- **confirm_ml sin transacción envenenada:** los 3 llamadores usan `sale.order._meli_confirm_ml_guarded`. No es un
  savepoint alrededor a propósito (confirm_ml de accounting hace `cr.commit()` tras postear una factura electrónica y eso
  destruye los savepoints). Si confirm_ml levanta Serialization/Deadlock/InFailedSqlTransaction se deja constancia y se
  propaga (el llamador hace rollback y reintenta la orden completa en transacción nueva); si VUELVE con la transacción
  abortada (error de base tragado adentro) levanta `MeliConfirmAborted` (subclase de SerializationFailure) en vez de seguir
  escribiendo: eso era la cascada de «current transaction is aborted» (chatter, cancelación, sello).
- **Devoluciones faltantes:** `sale.order.meli_audit_missing_returns(days, limit, repair=False)` (para odoo shell) lista
  ventas ML canceladas con salida hecha sin devolución, con el mismo criterio que la cancelación, separando FULL / modo
  `none` / salteadas por motivo; `repair=True` corre el paso de mercadería de la cancelación en savepoint por venta.
- **Ruido:** «Warning adding sale.order. Normally a pack order.» a DEBUG (flujo normal de los packs). El 403 de
  `GET /shipments/<id>/sla` se recuerda 24 h por envío (por proceso) y no se vuelve a pedir en cada corrida.
- Sin cambios de vistas ni de datos XML. Tests `meli_p26661` (en meli_oerp_multiple).

## 18.0.26.660 — 17-dic-2026 · Re-sync de estados por partes: corte por tiempo entre pedidos
- `mercadolibre.orders.orders_resync_status` acepta por **contexto** (no por firma: un override con la firma vieja sigue
  andando) `meli_cron_deadline` (`time.monotonic()` límite) y `meli_resync_pass_start` (inicio de la pasada de la cuenta).
  Con deadline se mira **antes de cada pedido**; al vencer corta, no arranca el re-decidir de «esperando retorno» (va a la
  red), sella lo revisado y devuelve `cut=True`. Lo no revisado queda al frente de la rotación (`meli_status_checked_at`).
- Con `meli_resync_pass_start` excluye los pedidos ya revisados en esa pasada y los descuenta del límite: una pasada cortada
  en varias vueltas revisa lo mismo que una entera. `limit` agotado ⇒ recordset vacío (no `search(limit=0)` = sin límite).
- **Sin esas claves el barrido es idéntico al anterior.** Lo usa el dispatcher multi-cuenta de meli_oerp_multiple 26.660.
  Tests `meli_p660` (en meli_oerp_multiple).

## 18.0.26.654 — 12-dic-2026 · Con GTIN no se manda «Motivo de GTIN vacío» (EMPTY_GTIN_REASON)
- Con el fallback de 26.653 una variante puede tener GTIN (código padre / componente del kit) y a la vez la línea de atributo
  «Motivo de GTIN vacío» cargada como rodeo: el camino clásico mandaba los dos y ML puede rechazar el par.
- Nuevos helpers de módulo `meli_drop_empty_gtin_reason(attributes)` y `meli_body_drop_empty_gtin_reason(body)`: si el bloque
  trae un GTIN **válido**, EMPTY_GTIN_REASON sale (item y cada variación; el del item también si todas las variaciones traen
  GTIN). Sin GTIN válido el body queda **idéntico**. Se aplican en `_update_sku_attribute` y antes de cada POST/PUT de
  `/items` del alta/actualización (incluye el PUT de variaciones). Sólo se omite: no se manda borrado explícito del atributo.
  Tests `meli_26654`.

## 18.0.26.653 — 12-dic-2026 · GTIN con fallback: código padre de la plantilla y componente del kit
- Nuevo `product.product._meli_gtin_code()`: el GTIN que se manda es (a) el código de barras de la variante si es un GTIN
  válido; (b) si no, el código padre de la plantilla (`template_barcode`) **sólo si la base tiene ese campo** (no es del
  suite) y es válido — varias variaciones pueden compartirlo; (c) si no, en un kit (BoM phantom) sin código propio, el del
  componente principal (único, o el primero por secuencia, con log). (c) se gobierna con `ir.config_parameter`
  `meli_oerp.gtin_kit_component_fallback` ('1'/'0'); sin el parámetro, prendido sólo si existe `template_barcode`.
  **En una base sin `template_barcode` ni parámetro, el GTIN que se manda no cambia.**
- Lo usan `_update_sku_attribute` (variaciones) y el alta sin variantes. El matching de publicaciones por barcode NO cambia.
  Tests `meli_26653`.

## 18.0.26.652 — 9-dic-2026 · Release de flota 26.652 (saneo anti-fuga)
- Código publicado sin nombres de clientes, números de cuenta ni tickets (comentarios, docstrings, logs, tests y
  nombres de archivo); sin cambio de comportamiento. Suite alineado en 26.652 (incluye autofacturacion y campaign).

## 18.0.26.641 — 9-dic-2026 · GC de notificaciones: query de candidatos lineal
- **El autovacuum `_gc_meli_notifications` no terminaba en bases con muchas notificaciones** (un cliente, staging: 158.641 filas,
  un mismo `resource` repetido 22.308 veces — internal jobs `meli_update_remote_stock #0/0`): el `NOT EXISTS` correlacionado por
  resource hacía nested loop sobre el índice y visitaba todas las hermanas por cada fila (cuadrático) ⇒ backend cortado a los 66 s.
- Ahora se arma UNA vez el conjunto de resources con trabajo vivo (RECEIVED/PROCESSING o FAILED orders_v2 reintentable) y se excluye
  con anti-join por hash. Se quita `s.id <> n.id` (redundante: el candidato nunca es "vivo"); resource NULL sigue siendo candidato.
- Medido en banco PG16 (158.641 filas, misma distribución): candidatos 58.031 ms → 101,9 ms (serial); lote de re-chequeo
  FOR UPDATE 1.022 ms → 47 ms; método real (Odoo 17, 20 lotes) 10.000 borradas en 1,0 s. Mismo conjunto de ids que la query
  anterior (49.127 = 49.127, EXCEPT 0/0) + test `meli_26641`. Sin índice nuevo, sin migración.

## 18.0.26.639 — 9-dic-2026 · Odoo 20 get_param + ancla «Envío ML» + financiación
- **Factura impresa: «Envío ML» ya no rompe el `-u` si falta `div#informations`** (un cliente): el template
  `report_invoice_document_meli_shipping` se anclaba SÓLO en `div#informations`; un módulo de reporte propio que lo
  reemplaza hacía morir la actualización con *ParseError … cannot be located in parent view*. Ancla con fallback
  `//div[@id='informations'] | //div[hasclass('page')]/*[last()]` (Odoo toma el primer nodo en orden de documento:
  informations si existe; si no, al pie de `div.page`). Medido: `(a | b)[1]` en libxml2 devuelve otro nodo ⇒ sin paréntesis.
  Test `meli_26450` test_5 (vista que le saca el id al div); control con el XML anterior = el mismo ValidationError.

## 18.0.26.632 — 8-dic-2026 · Estrategia B: una venta nueva no reescribe el contacto con OTRO documento
- **Facturas que cambiaban de receptor** (un cliente AR): con `mercadolibre_billing_force_on_main` (Estrategia B, default) el
  import mantenía UN contacto por comprador y en cada venta le escribía nombre + documento + condición IVA de esa facturación.
  Si el comprador facturaba una vez a un CUIT (Factura A) y después a su DNI, la factura A ya emitida —con CAE al CUIT— pasaba
  a mostrar el DNI. Ahora los datos fiscales van al principal **sólo si no tiene documento o es el mismo**
  (`_meli_doc_key`: alfanumérico, mayúsculas); si difiere ⇒ **contacto fiscal Modo 3** (type=invoice por documento,
  `meli_buyer_partner_id` = principal) y la venta factura a ése. Vale también para `skip_same_name`.
- **Guarda:** principal SIN documento pero con facturas de cliente posteadas ⇒ tampoco se le escribe uno (Modo 3).
  VATs genéricos (XAXX… MX) conservan el comportamiento previo. Regla pura: `_meli_fiscal_on_main_decision`.
- Comprador que factura siempre al mismo documento: sin cambios (sigue en el principal, sin contacto extra).
- Test `meli_26632` (11: regla pura, integración MLA con l10n_ar, genérico por `fix_locals`). Control `origin` sin el fix
  falla el caso CUIT→DNI. En Odoo 20 core (sin `l10n_latam_base`) la parte AR se saltea: ese bloque no escribe el documento.

## 18.0.26.630 — 8-dic-2026 · Release de flota 26.630: mapeo de transportistas en uso + instrumento sólo-envío
- **Mapeo de transportistas: muestra el transportista que se usa** (un cliente): el mapeo indica el `delivery.carrier` que
  efectivamente se aplica (el asignado manda y no se pisa; vacío con carrier homónimo de la compañía ⇒ se muestra ese; archivado
  cae al nombre; otra compañía no cuenta; vacío sin carrier = pendiente). Test `meli_mapeo_en_uso` (5).
- **Instrumento sólo-envío para reparar el Shipping Seller Cost** (un cliente, ex-26.628):
  `mercadolibre.orders.meli_resync_seller_cost_only(dry_run=True, …)` baja SÓLO `/shipments/{id}` + `/costs` y escribe el
  costo en orden ML, envío, venta y `purchase_price` de la línea de envío. **No re-sincroniza la orden** (orders_update_order
  re-procesa cobros y re-crea los que el cliente canceló). Verificación post: ningún `account.payment` nuevo, estado/total/
  facturas de la venta y estado de la orden iguales; si no, CORTE (se deshace y para el lote). Test `meli_26628_seller_cost_only` (9).
- Test portable: el estado del pago cancelado se exige por versión (`cancel` en 16/17, `canceled` en 18+). Bancos 16–20: 14/14;
  suite completa de los 5 módulos rel vs control sin regresiones (16 con `l10n_generic_coa`: los tests de cobro necesitan diario).

## 18.0.26.627 — 8-dic-2026 · Diario de facturación: resolvedor único (base del diario por categoría de producto)
- **Resolvedor único del diario de facturación** `sale.order._meli_invoice_journal_for(config, full=False)`: base = diario de la
  cuenta/compañía (común, o Full con `full=True`). `orders_update_order` lo usa para asignar `sale.order.journal_id`.
  meli_oerp_multiple 26.627 lo extiende con **reglas de diario por categoría de producto** por cuenta. Sin reglas = igual que antes.
- Test `meli_26623_diario_categoria` (2).

## 18.0.26.626 — 8-dic-2026 · Release de flota 26.626
- Sin cambios propios en este módulo: acompaña la versión 26.626 del suite (meli_oerp_accounting: el cobro del envío
  que ML cobra aparte se registra en ventas de un solo pago · no duplicar el cobro de ML si la factura ya está cobrada).

---

## 18.0.26.483 — 4-dic-2026 · Shipping Seller Cost también desde /shipments/{id}/costs (un cliente)
- **El coste de envío del vendedor quedaba en 0 en ciertas ventas ML** (margen sin el flete): `shipping_seller_cost`
  salía SÓLO de los cargos de envío del cobro MP (`charges_details` type=shipping / shp_fulfillment / shp_cross_docking),
  y en esas ventas ML no pone el cargo en el cobro (ni guardado ni consultado en vivo) pero sí en
  `/shipments/{id}/costs` → `senders[].cost`. Payment-only desde 25.31 (47cae7f).
- Ahora, si ninguna orden ML del envío trae cargo de envío en el cobro, se toma `senders[].cost` del vendedor
  (`receiver_cost.sender_seller_cost`, envío compartido = sólo la parte del vendedor) y se escribe en la orden ML, el
  envío (si estaba en 0) y la venta (si estaba en 0) — `mercadolibre.shipment._meli_fill_seller_cost_from_senders`,
  llamado en `fetch_shipment` antes de `_update_sale_order_shipping_info`. **Sin llamada de red nueva:** usa el
  `/costs` que `fetch_shipment` ya baja. Cuando están los dos (cobro y /costs) coinciden y **manda el cobro, nunca se
  suman**; nunca pisa valores > 0. `purchase_price` de la línea de envío sigue respetando
  `mercadolibre_shipping_cost_as_purchase_price` (26.350).
- ⚠️ Con `mercadolibre_process_payments_supplier_shipment` activo (meli_oerp_accounting), una venta que pasa de 0 a
  seller cost > 0 genera en la próxima sincronización el pago de envío a proveedor, igual que las que ya traían el
  cargo en el cobro.
- Tests: `meli_26483_seller_cost` (5 casos con registros: testigo 74.50, control positivo 451.5 sin sumar, pack con el
  cargo en otra orden, comprador paga = 0, envío con valor no se pisa) + 6 puros en `test_receiver_cost_pure.py`.

---

## 18.0.26.480 — 27-nov-2026 · Release de flota 26.480
- Sin cambios propios en este módulo: acompaña la versión 26.480 del suite (meli_oerp_multiple: «error de consulta» en Traer precio de ML e Importar sin pisar la referencia de otro producto).

---

## 18.0.26.479 — 27-nov-2026 · Las lecturas de publicaciones resisten el multiget deprecado por ML
- **ML deprecó el multiget `GET /items?ids=`:** desde ~26-nov-2026 Mercado Libre responde 403 `ResourceDeprecated` a una
  parte al azar de esas consultas (y se espera que pase a todas). Las lecturas de varias publicaciones ya no pierden el lote:
  nuevo helper `meli_items_get` (`models/meli_util.py`, y `meli.util`.meli_items_get) que intenta el multiget y relee de a
  una (`GET /items/<id>`, con reintento corto ante 429/5xx) lo que ML no devuelve; al primer `ResourceDeprecated` deja de
  intentar el multiget por 6 h. Parámetro `meli_oerp.items_multiget = 0` = siempre de a una. Lo usan `filter_meli_ids`,
  `get_all_items_from_existing_sku`, `get_all_items_from_ML` y el diagnóstico de stock (`_meli_diag_multiget`).
- Test `meli_26479` (7 casos). Release de flota 26.479 (meli_oerp_multiple con cambios; stock, accounting,
  autofacturacion y campaign sin cambios propios).

---

## 18.0.26.453 — 25-nov-2026 · el aviso de venta cancelada por ML se escribe UNA vez
- «Orden cancelada por MercadoLibre. Motivo: …» se escribía en el chatter en CADA sincronización de una venta que ya
  estaba cancelada. Ahora se escribe cuando la venta se cancela y, si la venta ya estaba cancelada, sólo si el aviso
  todavía no está. Las ventas viejas que ya lo tienen no reciben uno más. Lo mismo para «No se pudo cancelar la orden
  automáticamente…» (una vez por venta y por error). Release de flota 26.453 en el resto del suite.

---

## 18.0.26.450 — 25-nov-2026 · «Envío ML» en la factura impresa
- La factura impresa muestra «Envío ML: <número>» debajo del bloque de información cuando viene de una venta de
  Mercado Libre con envío (Mercado Libre imprime en la etiqueta el número de ENVÍO, no el de venta: así se cruzan a
  simple vista). Sobrevive a localizaciones que reemplazan ese bloque (l10n_ar). Facturas sin envío ML: sin cambios.
  Origen: pedido de un cliente, probado en su base; template `report/report_invoice_meli_shipping.xml`.
- Acompaña meli_oerp_multiple 26.450 (seguridad: `/ocapi/mercadolibre/status` por lista cerrada de campos, nunca
  tokens ni claves).

---

## 18.0.26.449 — 25-nov-2026 · Release de flota 26.449
- Sin cambios propios en este módulo: acompaña la versión 26.449 del suite (meli_oerp_multiple: con «User Product Seller» prendido, «Actualizar» una publicación que ya tiene variaciones en Mercado Libre ya no corta con `KeyError: 'title'`; la actualización de las variaciones va con el título).

---

## 18.0.26.447 — 25-nov-2026 · Release de flota 26.447
- Sin cambios propios en este módulo: acompaña la versión 26.447 del suite (meli_oerp_stock: nuevo «Tope de cantidad publicada» por producto y por variante — con N > 0 Odoo publica en Mercado Libre como máximo N unidades aunque haya más; 0 = sin tope, igual que antes. Reemplaza en la práctica a «Max Compra», que Mercado Libre dejó de aplicar el 30-oct-2026.)

---

## 18.0.26.445 — 24-nov-2026 · Nombre de familia «None» en publicaciones nuevas
- Al importar una publicación que en Mercado Libre no tiene nombre de familia, Odoo guardaba el texto «None». Al publicar después un producto con ese dato, Mercado Libre armaba el título «None <Color> <Talle>» y pausaba la publicación por infracción. Ahora un nombre de familia vacío (o con el texto «None» / «False») se trata como vacío: al publicar se usa el título o el nombre del producto. La actualización limpia esos textos en productos y variantes. Las publicaciones ya creadas en Mercado Libre no cambian (ML no deja modificar el nombre de familia de un ítem existente).
- La importación de una publicación ya no se corta entera si falla el cálculo del precio (queda en 0 y sigue).

---

## 18.0.26.444 — 24-nov-2026 · MLM: factura al comprador con RFC propio
- Mercado Libre México: cuando el comprador cargó en Mercado Libre un RFC propio, la venta y la factura van a su contacto fiscal (razón social, RFC, código postal, régimen y uso de CFDI informados por ML) aunque la cuenta tenga un «Contacto de Facturación Predeterminado» (p. ej. MERCADO LIBRE FULL); con RFC genérico (XAXX010101000 / XEXX010101000) o sin RFC se usa el predeterminado como siempre y el uso de CFDI queda en S01 (nunca XAXX con G03/G01, que el PAC rechaza con CFDI40161). Vale también para los carritos (pack). Ventas ya facturadas no cambian de contacto. Opción «México: facturar al comprador con RFC propio», prendida por defecto; apagada = comportamiento anterior. El régimen y uso de ML se escriben en el contacto fiscal del comprador también cuando la factura queda en el predeterminado (antes se intentaba sobre el predeterminado, bloqueado, y no se escribía nada).

---

## 18.0.26.440 — 23-nov-2026 · Release de flota 26.440
- Sin cambios propios en este módulo: acompaña la versión 26.440 del suite (meli_oerp_stock: en modo de stock *Planificado* una entrega confirmada sin reserva se descuenta del stock que se publica — ya no se publica como libre una unidad vendida cuando se libera la reserva de otra venta).

---

## 18.0.26.434 — 20-nov-2026 · Release de flota 26.434
- Sin cambios propios en este módulo: acompaña la versión 26.434 del suite (meli_oerp_multiple: la limpieza de vinculaciones reconoce el código de publicación mal escrito —minúscula, sin prefijo del sitio, referencia interna—: lo consulta por su forma correcta o marca la línea como duplicada/código inválido para que la limpieza la elimine).

---

## 18.0.26.432 — 20-nov-2026 · Release de flota 26.432
- Sin cambios propios en este módulo: acompaña la versión 26.432 del suite (meli_oerp_multiple: limpieza de vinculaciones de plantilla —«Analizar estado real en ML» y «Desvincular …» con previsualización— y limpieza automática opcional de vinculaciones cuya publicación está cerrada, eliminada o ya no existe en Mercado Libre, apagada por defecto).

---

## 18.0.26.422 — 19-nov-2026 · Release de flota 26.422
- Sin cambios propios en este módulo: acompaña la versión 26.422 del suite (meli_oerp_multiple: los crons de stock y precio ya no reintentan publicaciones cerradas, eliminadas o inexistentes en Mercado Libre; «Analizar estado real en ML» actualiza el SKU de la vinculación con el de ML; las acciones «Desvincular …» permiten previsualizar antes de eliminar, sin tocar el producto).

---

## 18.0.26.421 — 19-nov-2026 · Release de flota 26.421
- Sin cambios propios en este módulo: acompaña la versión 26.421 del suite (meli_oerp_accounting: las facturas de servicios de Mercado Libre México —CFDI— entran solas por la API de facturación de Mercado Libre, con el mismo proceso del importador manual; se activa en la pestaña Mercado Libre de la compañía).

---

## 18.0.26.419 — 18-nov-2026 · Release de flota 26.419
- Sin cambios propios en este módulo: acompaña la versión 26.419 del suite (meli_oerp_accounting: importación de las facturas de servicios de Mercado Libre México —CFDI XML/ZIP— a Cuentas por Pagar, sin duplicados, con cuenta por clave SAT y conciliación con los pagos a Mercado Libre por venta).

---

## 18.0.26.417 — 18-nov-2026 · Release de flota 26.417
- Sin cambios propios en este módulo: acompaña la versión 26.417 del suite (meli_oerp_accounting: pedidos partidos protegidos antes de anular, reintegros parciales por fecha del reintegro y pago de financiación separado opcional, apagado por defecto).

---

## 18.0.26.416 — 17-nov-2026 · Release de flota 26.416
- Sin cambios propios en este módulo: acompaña la versión 26.416 del suite (meli_oerp_accounting: en un pack partido por Mercado Libre, la comisión y el envío del pago original ya no quedan vigentes junto a los del pedido nuevo).

---

> Historial de versiones y cambios orientado al cliente.

---

## 18.0.26.415 — 17-nov-2026 · Release de flota 26.415
- Sin cambios propios en este módulo: acompaña la versión 26.415 del suite (meli_oerp_accounting: reintegros parciales con el pago aprobado y desglose de comisión y financiación en cuotas, ambos opcionales y apagados por defecto).

---

## 18.0.26.414 — 17-nov-2026 · Release de flota 26.414
- Sin cambios propios en este módulo: acompaña la versión 26.414 del suite (meli_oerp_multiple: el import de ventas usa la vinculación existente antes de crear un producto, análisis de estado en ML de a 20, estado de las variantes desde las vinculaciones y acción de precio ML → Odoo).

---

## 18.0.26.412 — 16-nov-2026 · Al cancelarse una venta en ML: republicar el stock o retenerlo en 0
- Cuando una venta se **cancela**, Mercado Libre **repone sola** la unidad en la publicación. Odoo cancelaba la venta y no publicaba nada: la variante podía quedar a la venta sin mercadería hasta que el cron de stock volviera a pasar por ella.
- Nueva opción en la configuración de Mercado Libre (compañía y cuenta): **«Al cancelarse una venta en ML»**.
  - **Volver a publicar el stock de Odoo** (por defecto): apenas Odoo registra la cancelación, publica el stock que tiene Odoo para esos productos.
  - **Dejar la variante en 0 hasta habilitarla**: cada variante de la venta queda **«Stock retenido en ML»** y se publica 0 en todas sus publicaciones (la publicación **no** se pausa: las demás variantes siguen a la venta). Se vuelve a publicar cuando alguien aprieta **«Habilitar stock en ML»** en la variante, en el producto (habilita todas sus variantes retenidas) o en la vinculación. Filtro «MercadoLibre, Stock retenido» en Variantes.
- No aplica a envíos FULL ni a ventas de más de 30 días. La publicación sale **después** de guardar la cancelación (sin alargar el procesamiento de la venta).

---

## 18.0.26.404 — 13-nov-2026 · Release de flota 26.404
- Sin cambios propios en este módulo: acompaña la versión 26.404 del suite (con varias cuentas, el «Iniciar sesión» de la compañía ya no aparece: la sesión se inicia desde cada cuenta; el cambio está en meli_oerp_multiple).

---

## 18.0.26.403 — 13-nov-2026 · El modo de notificaciones de la compañía se respeta también con varias cuentas
- Con **varias cuentas de Mercado Libre** (meli_oerp_multiple), el **Modo de notificaciones** elegido en la compañía (Ajustes de Mercado Libre) se ignoraba: los avisos usaban la configuración de la cuenta, que no tiene ese ajuste, y quedaban siempre en «Notificación». Con «Sólo lo que requiere atención» los avisos de rutina (Monto correcto, Compañías coinciden, Almacén asignado) seguían apareciendo en cada venta. Ahora el modo se toma de la compañía de esa configuración (o de la venta). Con una sola cuenta, nada cambia.

---

## 18.0.26.402 — 13-nov-2026 · El total de la venta coincide con Mercado Libre aunque la venta tenga posición fiscal
- Cuando la venta lleva una **posición fiscal que cambia el IVA del producto** (exento, exportación, zona franca, «Foreign Trade» → «0% Exports»), el precio de Mercado Libre se netea ahora por el impuesto que la línea **lleva de verdad**. Antes se descontaba el IVA del producto y se aplicaba el de la posición fiscal: el pedido quedaba por debajo de lo cobrado (ej. 125.216,52 contra 143.999) y no se confirmaba («Condition not met»). Vale para la línea del producto y para la del envío. Sin posición fiscal, nada cambia.

---

## 18.0.26.401 — 13-nov-2026 · Un rechazo de Mercado Libre ya no se lee como «publicado»
- Cuando Mercado Libre rechaza una escritura (precio, stock, publicación) con un código de error que **no** trae el campo `error` —por ejemplo el token vencido: `401 invalid access token`—, ahora se trata como **error**. Antes ese rechazo se contaba como publicado y los contadores de los crons decían «OK».

---

## 18.0.26.400 — 13-nov-2026 · Simular ventas de Mercado Libre (bases de demostración y de prueba)
- Nuevo **modo simulación**: en una base de demo o de prueba se puede importar una venta de Mercado Libre a partir de un JSON, sin que la venta exista en Mercado Libre. Entra por el mismo camino que una venta real (cliente, pedido, pagos, envío) y queda marcada **«SIMULADA»** (cinta en la venta y en la orden ML, filtro «Simuladas»).
- Mercado Libre **no recibe ninguna escritura** desde una venta simulada: ni mensajes, ni factura, ni cambios de publicación. «Actualizar» una simulada vuelve a leer su JSON, nunca a Mercado Libre.
- Se habilita por compañía en **Compañía › MercadoLibre › Simulación de ventas** (sólo administradores, **apagado** por defecto). Con el interruptor encendido aparece el botón **«Simular venta»**.

---

## 18.0.26.394 — 10-nov-2026 · Menos avisos repetidos de sincronización en el chatter de la venta
- «Companias Coinciden OK…» y «Sin servicio de envio o carrier.» se anotan **una sola vez por venta** (antes, el segundo en cada sincronización) y respetan el ajuste **Modo de notificación** de Mercado Libre (con «Ninguno» van sólo al registro del servidor).
- «Companias Coinciden OK» ya no se anota cuando las compañías no coinciden.
- Nuevo valor del **Modo de notificación** de Mercado Libre: **«Sólo lo que requiere atención»**. Los avisos de rutina de cada sincronización (venta creada, almacén asignado, monto correcto, compañías coinciden) van sólo al registro del servidor; los que piden una acción (p. ej. «ACCIÓN REQUERIDA» en cancelaciones) siguen en la venta como nota interna. El valor por defecto no cambia.

---

## 18.0.26.393 — 10-nov-2026 · Niveles de acceso de Mercado Libre en castellano
- Los niveles del selector «Mercado Libre» del usuario se ven como **«Lector de MercadoLibre»** y **«Encargado de MercadoLibre»** (antes en inglés junto a «Administrador de MercadoLibre»).

---

## 18.0.26.392 — 10-nov-2026 · Permisos de Mercado Libre asignables sin modo desarrollador
- En **Ajustes > Usuarios > (usuario) > Permisos**, sección Ventas, aparece el selector **«Mercado Libre»**: *MercadoLibre Sale Reader* (lector, sólo consulta) < *MercadoLibre Sale Manager* (encargado) < *MercadoLibre Manager* (administrador, con Mercado Libre Multiple). Antes estos permisos sólo se podían asignar con el modo desarrollador (y como iban dentro de la categoría Ventas, también dejaban los permisos de Ventas sólo en modo desarrollador).
- Los usuarios que ya tenían algún permiso de Mercado Libre lo conservan; el encargado ahora incluye al lector.
- **«Tax Included»** (si la lista de precios incluye impuestos) visible para el administrador sin modo desarrollador, en Compañía > pestaña MercadoLibre.
- La **«Redirect Uri sugerida»** sale con **https** cuando la dirección de Odoo está configurada con http (Mercado Libre no acepta redirect sin https).

---

## 18.0.26.391 — 10-nov-2026 · Una venta pagada sin precio informado por Mercado Libre ya no queda vacía
- Si Mercado Libre informa una venta pagada **sin el precio del producto** (ni el total), la venta igual se importa: con un solo producto, el precio se toma del **pago aprobado**. Antes la venta quedaba en presupuesto, en $0 y sin líneas, y volver a importarla repetía el error.
- Si la venta tiene **varios productos sin precio**, no se reparte el pago a ciegas: las líneas se crean en $0, se deja un aviso en la venta («ML no informó el precio del ítem») y la venta no se confirma sola hasta que se revise el precio.
- El motivo de «venta incompleta» ahora distingue **«ML no informó el precio del ítem»** de **«producto no encontrado (SKU sin vincular)»**: antes decía SKU sin vincular aunque el producto sí estuviera vinculado.

---

## 18.0.26.389 — 9-nov-2026 · Ventas que entran por código de barras · reintento de órdenes sin productos
- Si el SKU de la publicación es un código de barras (o la publicación no tiene SKU pero declara su GTIN), la venta encuentra el producto por su **código de barras**, aunque esté cargado con otro largo (por ejemplo `07502300970043` en Mercado Libre y `7502300970043` en Odoo). Solo se vincula si hay **un único** producto con ese código.
- Las órdenes de Mercado Libre que quedaron **sin productos** se vuelven a importar solas: unas pocas por corrida del cron de órdenes, hasta 5 intentos cada una.

---

## 18.0.26.387 — 9-nov-2026 · Las ventas de Mercado Libre no toman el descuento de la tarifa
- Si la tarifa de Mercado Libre tiene una regla de descuento en % para un producto, la línea de la venta ya no hereda ese descuento: el precio es el que cobró Mercado Libre y la venta cuadra con lo pagado (antes quedaba en presupuesto). Re-sincronizar tampoco lo reintroduce, y los descuentos cargados a mano se conservan.

---

## 18.0.26.386 — 9-nov-2026 · Carrito: no se pierde el último ítem barato · tope opcional del descuento al cupón
- En un carrito con cupón, el último producto más barato que el cupón ya no queda afuera de la venta: la línea entra si cabe en lo pagado. Si no entra, se avisa en la venta. Las sub-órdenes canceladas por Mercado Libre no agregan línea.
- Nuevo parámetro opcional `meli_oerp.seller_discount_cap_coupon` (por compañía con `.company_<id>`): acota el descuento del vendedor al cupón de la orden. Apagado por defecto (sin cambios para quien no lo active).

---

## 18.0.26.384 — 8-nov-2026 · Release de flota 26.384 (acompaña los cambios de meli_oerp_multiple: re-vincular mantiene la lista «Bindings» (26.382) y una publicación bloqueada no se reactiva por el stock de su hermana (26.384); y de 26.383: validar entregas con KIT; sin cambios propios en 26.384)

---

## 18.0.26.383 — 7-nov-2026 · Validar una entrega con un producto KIT ya no da error (543)
- Al validar una entrega con un KIT, Odoo reemplaza el kit por sus componentes; la validación ya no se corta con un error de «registro inexistente» por ese reemplazo.

---

## 18.0.26.381 — 6-nov-2026 · Release de flota 26.381 (acompaña el cambio de meli_oerp_stock: el cierre automático de entregas ML re-reserva con lote las salidas que quedaron reservadas sin lote; sin cambios propios)

---

## 18.0.26.380 — 6-nov-2026 · Release de flota 26.380 (acompaña el cambio de meli_oerp_multiple: precio del binding por variación en publicaciones multivariante; sin cambios propios)

---

## 18.0.26.379 — 5-nov-2026 · Tope de espera del envío desconocido: 6 h → 1 h por default (420)
- Una venta con envío todavía desconocido espera como máximo **1 h** (antes 6 h) antes de confirmarse con la regla no FULL. El parámetro `meli_oerp.confirm_wait_shipment_hours` sigue mandando si existe en la base.

---

## 18.0.26.378 — 5-nov-2026 · Las ventas «acordar la entrega» se confirman al instante; una venta cuyo envío todavía no existe espera (420 #707)

Mercado Libre marca las ventas sin envío («acordar la entrega» con el comprador) con `shipping.id` nulo y la etiqueta `no_shipping`: esas se confirman en el alta con la regla no FULL, sin esperar. Una venta **sin `shipping.id` y sin esa etiqueta** (el envío todavía no fue creado y podría ser FULL) ahora espera en presupuesto como la venta con envío sin leer, con el mismo tope (`meli_oerp.confirm_wait_shipment_hours`, 6 h); antes se confirmaba al instante como no FULL.

---

## 18.0.26.377 — 5-nov-2026 · Una venta de Mercado Libre con envío de tipo desconocido espera en presupuesto antes de confirmarse (420 #707)
- Si la venta tiene envío pero su tipo logístico todavía no se conoce (falló la consulta del envío al entrar), **ya no se confirma**: queda en presupuesto con una nota en el chatter. La siguiente actualización de la orden lee el envío y recién ahí confirma con la regla FULL o no FULL que corresponda. Antes una venta FULL se confirmaba con la regla no FULL y reservaba stock del depósito propio.
- **Tope:** parámetro de sistema `meli_oerp.confirm_wait_shipment_hours` (default **6 h** desde que la venta se creó en Odoo; `0` = sin espera, como antes). Vencido el tope se confirma con la regla no FULL y se avisa en el chatter para revisar tipo de pedido y depósito.
- Ventas sin envío de ML (acordar con el comprador) no esperan. Sin llamadas de red nuevas. Requiere `-u meli_oerp`.

## 18.0.26.373 — 4-nov-2026 · Release de flota (mismo contenido que 26.371 en este módulo)
- Sin cambios funcionales respecto de 26.371 en 18.0: el número sube para alinear el suite en 16–20 (lo de Matices 462 ya entró en 26.371).

## 18.0.26.371 — 4-nov-2026 · Ventas de ML: el precio de la línea ya no se recalcula a la tarifa; diagnóstico de stock más robusto; KIT de ML (462)
- El precio de una línea de venta que viene de Mercado Libre queda fijo: cambiar la cantidad o el producto de la línea ya no lo recalcula con la lista de precios (Odoo 17.2+/18). Tampoco se reescribe la lista de precios de la venta cuando es la misma.
- El diagnóstico de stock ya no pierde la corrida entera si choca con el cron de stock al guardar el estado de una publicación.
- Publicaciones KIT de Mercado Libre (stock calculado por ML con sus componentes): el diagnóstico ya no intenta reactivarlas.

## 18.0.26.361 — 2-nov-2026 · Corrección: la comisión de Mercado Libre de cada pago se toma también del nuevo formato de cargos de MercadoPago (antes podía quedar en 0,00).

## 18.0.26.358 — 2-nov-2026 · Opción para que el flete de Mercado Libre no descuente del margen
- Nueva opción en la configuración de la cuenta (con el multi-cuenta): **«Imputar el flete como coste del envío»**. Activada (default) todo sigue igual: la línea de envío lleva como coste el flete que Mercado Libre le cobra al vendedor. Desactivada, la línea de envío se crea y se factura igual pero sin coste, y el margen del pedido no descuenta el flete — también en las ventas ya confirmadas, donde el flete suele llegar después, y limpiando el coste que hubiera quedado cuando la venta se vuelve a procesar.
- Requiere actualizar los módulos (`-u meli_oerp_multiple,meli_oerp`).

## 18.0.26.358 — 2-nov-2026 · Corrección: en bases con varias compañías, una venta de Mercado Libre ya no se pierde por tomar el transportista de otra compañía
- **meli_oerp (envío, multiempresa):** el transportista de la venta se busca entre los de la compañía del pedido y los compartidos (sin compañía); si no hay ninguno con ese nombre, se crea en la compañía del pedido. Antes se podía tomar el de otra compañía y Odoo rechazaba la venta ("company inconsistencies"), que no llegaba a importarse. Lo mismo vale para la tabla de mapeo de transportistas y para el producto de envío que sale del transportista.

## 18.0.26.352 — 2-nov-2026 · Mejora: datos que se completan solos al publicar en Mercado Libre
- **IVA:** si el producto no tiene «IVA [meli]», se envía el IVA de su impuesto de venta de Odoo (21 %, 10.5 %, 0 %, 27 % o Exento), en el formato que pide Mercado Libre. Antes el asistente ponía 21 % a todos. Si el producto no tiene impuesto de IVA, se usa 21 % (Argentina).
- **Impuesto interno:** si está vacío, se envía 0 % (Argentina), también al publicar fuera del asistente.
- **Marca:** si «Marca [meli]» está vacía, se usa la marca del producto (campo Marca del módulo de marcas, si está instalado).
- **Fabricante:** si no está cargado, se envía el proveedor principal del producto (sin S.A., S.R.L., etc.) o la Marca, según la nueva opción «Fabricante desde» de la configuración de la cuenta (por defecto: proveedor principal; sin proveedor, la Marca).
- Nada de esto pisa un valor cargado a mano o importado de Mercado Libre.

## 18.0.26.349 — 2-nov-2026 · Mejora: el botón «Publicar» de la pestaña MercadoLibre abre directo el asistente (sin la confirmación previa: el asistente ES la confirmación) y el asistente abre en un diálogo amplio.

## 18.0.26.344 — 30-oct-2026 · Release de flota 26.344 (acompaña la corrección de meli_oerp_campaign: el asistente «Publicar/Actualizar en ML» vuelve a abrir cuando trae la lista de precios precargada; sin cambios propios)

## 18.0.26.342 — 30-oct-2026 · Corrección del envío cobrado y opción para el cupón del vendedor
- **meli_oerp (envío):** la línea de envío de una venta lleva sólo el flete que efectivamente pagó el comprador y cobró el vendedor. Un pago de envío de Mercado Pago en el que el vendedor es quien paga (o que cobra otro) ya no se suma a la venta.
- **meli_oerp (cupón del vendedor):** nuevo parámetro del sistema `meli_oerp.seller_coupon_mode`. Con `discount` (valor por defecto, igual que hasta ahora) la venta queda en el precio de los artículos menos el cupón que financia el vendedor; con `collected` queda en lo cobrado por Mercado Pago y el cupón no se resta. Se puede fijar por compañía con `meli_oerp.seller_coupon_mode.company_<id>`.

## 18.0.26.339 — 29-oct-2026 · Mejora: el asistente «Publicar/Actualizar en Mercado Libre» pide menos clics — cuenta preseleccionada si hay una sola, «Marcar para publicar» y «Activación» tildados, lista de precios de la configuración de la cuenta, IVA 21 % / impuesto interno 0 % (Argentina) sólo donde falten, «Fabricante» completado con la Marca, categoría sugerida si falta, y la lista de TODO lo que falta por producto visible al abrir (no un error por intento).

## 18.0.26.338 — 29-oct-2026 · Corrección: la limpieza automática de notificaciones de MercadoLibre ya no puede trabar ni demorar la importación de ventas
- **meli_oerp (#696, limpieza):** la tarea diaria que borra notificaciones viejas trabaja por tandas cortas y saltea las que otro proceso está usando en ese momento (las toma la vuelta siguiente), en vez de esperarlas o hacer fallar al proceso de ventas. Tampoco borra las que el proceso de órdenes todavía puede reintentar (con error y menos de 24 intentos), las de una venta con avisos pendientes, ni las modificadas en las últimas 24 horas.

## 18.0.26.337 — 29-oct-2026 · Release de flota 26.337 (acompaña la corrección de meli_oerp_multiple: la actualización de stock publica cada variante en UNA sola variación de Mercado Libre; sin cambios propios)

## 18.0.26.335 — 29-oct-2026 · Release de flota 26.335 (acompaña la novedad de meli_oerp_accounting: retenciones de MercadoPago registradas en el cobro del cliente, opcional por compañía)
- **meli_oerp (#696):** las notificaciones de MercadoLibre ya procesadas (correctas o con error) se borran solas pasados 90 días — parámetro del sistema `meli_oerp.notification_days` (0 = no borrar nunca); las pendientes no se tocan. El registro del servidor deja de anotar en cada venta importada el JSON completo y el detalle de contactos/facturación (pasa a nivel DEBUG).
- **meli_oerp (#696, contactos):** volver a importar una venta sin cambios ya no reescribe los contactos del comprador: el contacto de entrega dejaba de alternar el código postal en cada actualización (se borraba y se volvía a escribir, y cada cambio quedaba como mensaje de seguimiento en el contacto); un dato que no viene en la actualización ya no borra el guardado, y la lista de precios del comprador sólo se escribe si cambia.
- **meli_oerp (dirección de facturación):** el contacto de facturación del comprador toma toda la dirección (calle, ciudad, código postal, país y estado/provincia) de los datos de facturación de Mercado Libre. Antes podía quedar con la calle y el código postal de facturación y el estado de la dirección de envío, un domicilio fiscal inexistente en la factura (CFDI en México, provincia en Argentina). Si Mercado Libre no informa el estado de facturación, se deduce del código postal o la ciudad, o queda vacío; nunca se toma el del envío.

## 18.0.26.334 — 28-oct-2026 · Corrección: una lista de precios elegida al publicar gana sobre la de la configuración de la cuenta; el aviso genérico de atributos faltantes indica dónde se carga cada uno (acompaña a meli_oerp_multiple 26.334)
## 18.0.26.333 — 28-oct-2026 · Release de flota 26.333 (alinea el suite en 16–20: lleva a 20.0 los cambios de producto de Mercado Libre de 26.332; sin cambios propios en 18.0)
## 18.0.26.332 — 28-oct-2026 · Nuevo: cambios de producto de Mercado Libre. La venta de reemplazo queda ligada a la venta original (aviso en las dos) y, cuando la devolución llega, se registra el reingreso del artículo según la configuración de devoluciones (FULL incluido). Se activa con la tarea programada «MELI: cambios de producto».
## 18.0.26.330 — 28-oct-2026 · Corrección: la venta de un carrito (pack) con cupón del vendedor entra con el monto que cobró Mercado Libre (el cupón se reparte entre las líneas del carrito)
## 18.0.26.329 — 28-oct-2026 · Seguridad: los errores de MercadoLibre guardados en el producto y en las notificaciones ya no conservan el token de acceso; y la sincronización de reclamos ya no trae los reclamos donde la cuenta es la compradora

## 18.0.26.328 — 28-oct-2026 · Corrección: sin cuenta de MercadoLibre conectada, abrir productos, la compañía o los formularios de ML ya no llena el registro de avisos «GET /sites 403»; y se corrigen caminos que podían cortar con error (importación con tienda oficial, re-login del listado de publicaciones, sincronización por SKU, precio fijo menor a 1, enlace de categoría del sitio)

## 18.0.26.327 — 28-oct-2026 · Release de flota 26.327 (acompaña la corrección de meli_oerp_multiple: una venta que se reintentaba por un conflicto de concurrencia ya no se pierde; sin cambios propios)

## 18.0.26.326 — 28-oct-2026 · Corrección: la línea de producto de un pack nuevo ya no queda sin IVA (y el sincronizado siguiente ya no falla), regresión de 26.316

## 18.0.26.325 — 27-oct-2026 · Release de flota 26.325 (acompaña el enmascarado de tokens en los registros de estado de meli_oerp_multiple y odoo_connector_api, sin cambios propios)

## 18.0.26.324 — 27-oct-2026 · Release de flota 26.324 (acompaña el enmascarado de tokens en los registros del conector de odoo_connector_api y meli_oerp_multiple, sin cambios propios)

## 18.0.26.321 — 27-oct-2026 · Release de flota 26.321 (acompaña la corrección de seguridad del estado del conector en odoo_connector_api, sin cambios propios)

## 18.0.26.320 — 27-oct-2026 · Release de flota 26.320 (acompaña la corrección del GTIN en publicaciones con variantes de meli_oerp_multiple, sin cambios propios)

## 18.0.26.319 — 27-oct-2026 · Envío de ventas en carrito: se factura el flete que cobró el vendedor
- En ventas de carrito (pack), la línea de envío vuelve a llevar el flete cuando el comprador lo pagó y lo cobró el vendedor. El dato sale del pago del envío en MercadoPago, no del detalle de costos del envío (que nombra al vendedor también cuando paga el comprador).
- Si el envío lo cobra MercadoLibre y no el vendedor (por ejemplo, Full Súper), la línea queda en 0 como hasta ahora.
- Si la consulta a MercadoPago falla, no se cambia el valor que ya tenía el envío.
- Release de flota 26.319: mismo número en 16, 17, 18, 19 y 20 para los 7 módulos del suite.

## 18.0.26.318 — 27-oct-2026 · Carrito con cupón del vendedor: la venta queda en lo que cobró MercadoLibre
- En una compra de carrito (varias publicaciones en un mismo pago) con un cupón que paga el vendedor, la venta ya no queda a precio lleno: el descuento del carrito se reparte entre sus productos según el importe de cada uno, y la venta queda en lo que cobró MercadoLibre.
- Un descuento del carrito nunca se resta entero en cada línea, y si no es coherente con el importe del carrito no se aplica (la venta queda a precio lleno, con aviso en el registro).
- Aplica a ventas en presupuesto; las confirmadas no se tocan.
- Release de flota 26.318: mismo número en 16, 17, 18 y 19 para los 7 módulos del suite.

## 18.0.26.316 — 27-oct-2026 · El precio de la venta de MercadoLibre no lo cambia una personalización
- Si la base tiene una personalización (por ejemplo, un campo de Studio en la línea de venta) que escribe el precio de la línea cuando cambia el producto, la sincronización con MercadoLibre ya no la dispara en cada actualización: sólo se escribe lo que cambió.
- Si aun así el precio de la línea queda distinto del de MercadoLibre, se restituye el precio de MercadoLibre y queda un aviso en la venta (una vez). Aplica a ventas en presupuesto; las confirmadas no se tocan.
- Release de flota 26.316: mismo número en 16, 17, 18, 19 y 20 para los 7 módulos del suite.

## 18.0.26.315 — 27-oct-2026 · Release de flota 26.315 (acompaña la corrección del diario de factura de otra compañía en meli_oerp_accounting, sin cambios propios)

## 18.0.26.314 — 26-oct-2026 · Release de flota 26.314
- Sin cambios en este módulo.
- Release de flota 26.314: mismo número en 16, 17, 18, 19 y 20 para los 7 módulos del suite.

## 18.0.26.313 — 26-oct-2026 · Reserva de stock compatible con módulos de terceros
- La reserva de stock (`stock.move._action_assign`) ya no falla cuando hay instalado otro módulo que también la personaliza sin el parámetro `force_qty` (p. ej. conectores Shopify o Producteca): el parámetro sólo se pasa cuando trae un valor. Con Fabricación (mrp) sigue funcionando como en 26.302.
- Release de flota 26.313: mismo número en 16, 17, 18, 19 y 20 para meli_oerp, meli_oerp_stock, meli_oerp_accounting, meli_oerp_multiple y meli_oerp_autofacturacion.

## 18.0.26.312 — 26-oct-2026 · Brasil: revisión de la traducción portuguesa
- Traducción pt_BR corregida: textos que en la traducción anterior seguían en castellano (p. ej. «Importar Masivamente», «Agrupar por Barcode», «Estado ML», campos de actividades) y nombres de los módulos en Apps en portugués.
- Release de flota 26.312: mismo número en 16, 17, 18, 19 y 20 para los 7 módulos del suite.

## 18.0.26.310 — 26-oct-2026 · Brasil: interfaz completa en portugués y sitio Mercado Livre por país
- Traducción pt_BR completa de todos los textos del módulo (menús, campos, ayudas, vistas, mensajes): ya no quedan textos en castellano con el idioma Português (BR).
- Una empresa de Brasil que todavía no eligió la «Moneda predeterminada» de MercadoLibre usa el sitio Mercado Livre (MLB): el inicio de sesión va a auth.mercadolivre.com.br y los links a mercadolivre.com.br. Antes caía en el sitio de Argentina. Con la moneda elegida no cambia nada.
- Probado: ventas de Mercado Livre Brasil con ID de pago alfanumérico se importan con el ID tal cual y un re-sync no duplica el pago.
- Release de flota 26.310: mismo número en 16, 17, 18, 19 y 20 para meli_oerp, meli_oerp_stock, meli_oerp_accounting, meli_oerp_multiple, meli_oerp_campaign, odoo_connector_api y meli_oerp_autofacturacion.

## 18.0.26.309 — 25-oct-2026 · Ventas marcadas «No actualizar desde ML»: sin errores repetidos en el registro
- Una venta con «No actualizar desde ML» sigue sin tocarse, pero ya no deja un error en el registro cada vez que llega una novedad de MercadoLibre: se avisa una vez y la notificación se da por procesada.

## 18.0.26.308 — 25-oct-2026 · Etiquetas de la venta en español y limpieza de código compartida con Odoo 20
- Pestaña MercadoLibre de la venta y lista de órdenes ML con etiquetas en español: monto del cupón (se corrigió el error de tipeo «Coupont amount»), descuento a cargo del vendedor, provincia/localidad/barrio/código postal del comprador, orden, id de envío, producto, SKU, IVA e ids de ML del producto; también monto de envío, detalle del estado y archivo PDF de la etiqueta.
- Consultas a la base con datos de MercadoLibre como parámetros (no armadas como texto) y 17 índices nuevos en relaciones muy usadas. ⚠️ Al actualizar se crean esos índices: en bases grandes conviene hacerlo fuera del horario de ventas.
- Crear una categoría ML nueva desde «Categorías» ya no da error.
- Se eliminó código que nunca se ejecutaba y los tests no salen a internet. En esta versión se quitaron además dos métodos que Odoo ya no llamaba (sin cambio visible).
- Release de armonización: mismo número 26.308 en 16, 17, 18, 19 y 20 para meli_oerp, meli_oerp_stock, meli_oerp_accounting, meli_oerp_multiple, meli_oerp_autofacturacion, meli_oerp_campaign y odoo_connector_api.

## 18.0.26.307 — 25-oct-2026 · La línea de envío en $0 de una venta ya facturada ya no queda «A facturar» [158]
- Cuando MercadoLibre informa un costo de envío sobre una venta que ya tiene factura emitida, el envío no se modifica (protección de venta facturada) y ahora tampoco se marca para facturar: la venta sigue «Facturada». Antes la línea de envío en $0 quedaba «A facturar» y un «Crear factura» manual armaba una factura con sólo el envío en $0.
- Al actualizar, se recalcula el estado de las líneas de envío de ventas ML en $0 que hubieran quedado así. Las líneas de envío con precio no se tocan.

## 18.0.26.306 — 25-oct-2026 · Devolución automática de envíos FULL con el parámetro `meli_oerp.cancel_return_full` [#607]
- Con el parámetro del sistema `meli_oerp.cancel_return_full = 1`, cuando MercadoLibre cancela una venta FULL con la salida ya hecha, la devolución se crea (y se valida si «Devoluciones» está en «Crear y validar») hacia la ubicación de origen de la salida. Antes sólo funcionaba junto con la política por motivo (`meli_oerp.cancel_reason_policy = by_reason`); ahora vale solo.
- Sin el parámetro en 1 no cambia nada: las ventas FULL siguen sin devolución automática.
- Siguen aplicando los motivos de `meli_oerp.cancel_return_reasons`, el pack dividido (`pack_splitted`, nunca devuelve solo en el modo de siempre) y el control de «ya devuelta» (no se duplica).

## 18.0.26.305 — 25-oct-2026 · Release de flota 26.305 (acompaña el cobro automático de meli_oerp_accounting)
- Test de regresión: re-sincronizar una venta ya facturada no cambia la línea de envío.

## 18.0.26.302 — 24-oct-2026 · Reserva de stock con Fabricación y dependencias
- Reserva de stock compatible con Fabricación (mrp): `stock.move._action_assign` acepta y pasa `force_qty` como el core (antes, con mrp instalado, la reserva podía fallar con TypeError).
- `requirements.txt` sin `Pillow>=12.0.0`: Odoo ya fija su versión de Pillow; forzar otra hacía que Odoo.sh reinstalara una librería del core.
- Build único 26.302 en 16/17/18/19/20 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.300 — 24-oct-2026 · Contacto de facturación del 2do pack con el DNI + teléfono también en «Móvil» [#682]
- Venta de un pack (carrito) de un comprador que ya tenía otro pack: la venta ahora toma el contacto de facturación con su DNI/CUIT (buscado por el documento de facturación del comprador) en vez del contacto principal, que no lleva DNI. Antes sólo se buscaba por el número del pack y el contacto de facturación conservaba el del primer pack.
- El teléfono que manda MercadoLibre se escribe en «Teléfono» y también en «Móvil» (contacto del comprador y contacto de entrega), para que WhatsApp/SMS lo encuentren. Un móvil cargado a mano (distinto del teléfono) no se pisa.
- No corrige las ventas ya creadas. Test `meli_682_dni_movil` (sin red).
- Build único 26.300 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.299 — 23-oct-2026 · acompaña release de flota (fix #650 en meli_oerp_accounting)
- Sin cambios funcionales en este módulo (acompaña).
- Build único 26.299 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.298 — 23-oct-2026 · Importar publicaciones con oferta activa trae el precio de lista [#452]
- Al importar o actualizar desde MercadoLibre una publicación con una oferta/campaña activa, la lista de precios de ML de Odoo ahora recibe el **precio de lista** (`original_price`) y no el precio con descuento (`price`). Si la publicación no tiene oferta, nada cambia.
- El "Precio de venta" de ML del producto/vinculación (`meli_price`) sigue siendo el precio publicado hoy (`price`): publicar el de lista sobre una publicación con campaña podría levantar la promoción.
- Aplica a todos los caminos de importación (asistente masivo, cron, vinculación, actualización desde la plantilla): todos pasan por `product_meli_get_product`. El neteo de IVA (configuración "impuestos excluidos") se aplica igual que antes, sobre el precio de lista.
- Build único 18.0.26.298 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion (26.297 se saltea: lo usan ramas provisorias).

## 18.0.26.296 — 23-oct-2026 · Vincular variante: el aviso refleja si la vinculación quedó (meli_oerp_multiple)
- Sin cambios funcionales en este módulo (acompaña).
- Build único 18.0.26.296 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.295 — 23-oct-2026 · un usuario interno sin grupos de conectores ya puede abrir y editar Contactos [#583]
- Sin cambios funcionales en este módulo (acompaña).
- Build único 18.0.26.295 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting, meli_oerp_autofacturacion y odoo_connector_api.

## 18.0.26.294 — 23-oct-2026 · México: opción para corregir el régimen fiscal por defecto (601) con el dato de MercadoLibre
- **Nueva opción, apagada por defecto**: *México: corregir régimen/uso CFDI por defecto (601/G03) con el dato de ML* (`mercadolibre_mx_cfdi_override_default`), en la pestaña de configuración de MercadoLibre de la compañía (y en la configuración de cada cuenta con meli_oerp_multiple).
- Odoo crea los contactos mexicanos con régimen 601 por defecto: personas físicas (612) o público en general (616) ya cargados quedaban con un régimen que no es el suyo y 26.292 no los corregía. Con la opción prendida, si el contacto tiene 601 y ML informa otro código válido, se escribe el de ML (log `MX_CFDI override 601→612`). Uso de CFDI (G03 → p. ej. S01) con la misma regla.
- Nunca se pisa un valor distinto del default (carga manual) ni un contacto bloqueado para MercadoLibre. Apagada: igual que 26.292 (sólo completa vacíos). Sin `l10n_mx_edi`: sin cambios.
- Build único 18.0.26.294 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.292 — 23-oct-2026 · México: régimen fiscal y uso de CFDI del comprador se toman de MercadoLibre
- **MLM con `l10n_mx_edi`**: el régimen fiscal (`l10n_mx_edi_fiscal_regime`, p. ej. 601/612/616) y el uso de CFDI (`l10n_mx_edi_usage`, p. ej. G01/G03/S01) que ML informa en los datos de facturación del comprador ahora se cargan en el contacto de facturación. Antes había que cargarlos a mano.
- Contacto creado por la importación: toma el dato de ML. Contacto existente: sólo se completan los campos **vacíos**; un valor cargado a mano **no se pisa** (queda en el log `MX_CFDI`). Contactos fijos de la configuración (bloqueados) no se tocan.
- Uso de CFDI en la venta (17.0+ con `l10n_mx_edi_sale`, que lo pasa a la factura): venta nueva, o venta sin facturas con el uso vacío o en el default G03. En 16.0 el uso no vive en el contacto ni en la venta: sólo se carga el régimen.
- Sin `l10n_mx_edi` instalado (otros países): sin cambios.
- Build único 18.0.26.292 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.291 — 23-oct-2026 · el servicio de envío archivado o con la referencia cambiada ya no se duplica en cada venta [#452]
- **Producto de servicio de envío** [#452]: al importar una venta, el módulo buscaba el producto de envío sólo entre los **activos** y, si no lo encontraba, creaba uno nuevo **antes** de mirar el producto del transportista. Con el servicio archivado (p. ej. para sacarlo de otra tienda) o con la referencia interna cambiada por una secuencia automática (`product_sequence`), se creaba un «ME1 - zip» nuevo en cada pasada del cron — y ni siquiera se usaba en la línea. Ahora se busca: activos (por referencia y por nombre) → producto del transportista → archivados; sólo se crea si no existe ninguno.
- Productos duplicados ya creados no se borran solos: se eliminan a mano si no tienen ventas ni asientos.
- Build único 18.0.26.291 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.289 — 22-oct-2026 · una venta de MercadoLibre que falla a mitad del lote del cron de órdenes se reintenta en la corrida siguiente [#543]
- Sin cambios funcionales en este módulo (acompaña).
- Build único 18.0.26.289 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.288 — 22-oct-2026 · cancelaciones por motivo: pack dividido devuelve si la venta gemela ya tiene su salida [#624]
- **Pack dividido (`pack_splitted`) con la política `meli_oerp.cancel_reason_policy = by_reason`** [#624]: si la venta gemela (mismo comprador y producto, creada por ML al dividir el paquete) está en Odoo y tiene **su propia salida hecha**, la venta cancelada se cancela y **se devuelve su salida** (como A/B), con una nota que nombra la gemela y las dos salidas: sin esto quedaban dos salidas por un solo envío. Si la gemela no tiene salida propia o no está en Odoo: como antes, nota + actividad, sin devolución.
- FULL: la devolución respeta `meli_oerp.cancel_return_full`. Sin la política activa, `pack_splitted` sigue como siempre.
- Build único 18.0.26.288 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.287 — 22-oct-2026 — landeo #529 26.245 + 26.249 (build de flota 26.287)
- Landeo en origin de `claude/529-cupon-facturada-18.0` (26.245) y `claude/529-descuento-vendedor-iva-18.0` (26.249), renumerados a 26.287.
- Merge con 26.229 (cupón del vendedor prorrateado con `items_total` + guarda de precio negativo): se conserva el prorrateo de 26.229; de 26.249 queda el salto de los detalles `type=discount` (oferta ya en `unit_price`), la guarda de venta confirmada, el IVA de una sola compañía y el 401.
- 26.245 combinado con 26.229: la guarda de factura posteada va ANTES del reparto del cupón.
- `rjson.get("error")` en el refresh: con el 401 sin clave `error` el `rjson["error"]` daba KeyError.

## 18.0.26.249 — 19-oct-2026 · descuento del vendedor restado dos veces, IVA de una sola compañía, 401 de ML [#529 #543]
- **Descuento del vendedor:** una **oferta de precio** de ML (`/discounts` tipo `discount`) ya viene dentro del precio unitario; el importador la volvía a restar. Ej.: un producto con precio de lista 1.000 y oferta de 100 se vende a 900, pero entraba a 800 y la venta quedaba por debajo de lo cobrado. Ahora sólo se resta lo que no está en el precio (p. ej. el cupón financiado por el vendedor), y el importe a controlar/facturar usa el mismo valor.
- **#529** El descuento del vendedor, que es de la **orden**, se **prorratea** entre sus ítems (antes se restaba entero en cada línea).
- **#529** Una venta ya **confirmada** no recibe un descuento del vendedor nuevo al re-sincronizar: sus líneas no se reescriben, y cambiarlo dejaba el control de importe desalineado.
- **#543 Multicompañía:** al importar precios de ML (y al publicarlos con «impuestos excluidos») se usa sólo el IVA de la compañía de la configuración. Un producto con el IVA de dos compañías dividía por 1,42 en vez de 1,21.
- **«Tax Included = Configuración del sistema» (`auto`):** queda explícito que en Odoo 17+ equivale a «impuestos incluidos» (el grupo que consultaba existe sólo hasta 16). **No cambia ningún precio publicado.** Las ventas importadas ya se netean siempre desde 26.185 (#486).
- **#529** Un **401 de token vencido** de ML (que viene sin `error`) ahora dispara el refresh del token.
- Build único 26.249 en 16/17/18/19 (con meli_oerp_multiple 26.249).
## 18.0.26.245 — 19-oct-2026 · el cupón de ML ya no cambia una venta facturada [#529]
- **#529** Si la venta ya tiene una factura de cliente **publicada**, la actualización de la orden de ML ya no reescribe el descuento del cupón en sus líneas: venta y factura quedan con el mismo importe. Las ventas sin factura o con factura en borrador siguen recibiendo el cupón como antes.
## 18.0.26.284 — 22-oct-2026 · una venta de MercadoLibre ya no se crea dos veces [#431]
- **Venta duplicada:** cuando dos procesos traían la misma venta de MercadoLibre al mismo tiempo (las notificaciones y el repaso periódico de ventas), se creaban dos ventas, dos envíos y el contacto dos veces. Ahora cada venta (o carrito) la importa un solo proceso: el otro la saltea y la venta queda una sola vez.
- Requiere actualizar (`-u meli_oerp,meli_oerp_multiple`); sin campos nuevos. Build único 26.284 en 16/17/18/19.

## 18.0.26.283 — 22-oct-2026 · cancelaciones ML por motivo (opt-in) [#624] + botón Publicar Plazo [#609]
- **Cancelaciones de MercadoLibre según el motivo** [#624] (opt-in, modo de cancelación `legacy`): con el parámetro del sistema `meli_oerp.cancel_reason_policy = by_reason`:
  - cancelada por el comprador (`buyer_cancel_express`) y paquete cancelado por ML (`shipment_not_delivered` con el pago reintegrado): se cancela la venta y se devuelve la salida hecha;
  - mediación/devolución (`mediations` con el pago reintegrado): se cancela la venta y la devolución queda **sin validar**, con una actividad «Revisar cancelación de MercadoLibre» para decidirla con la resolución del reclamo;
  - ML **cubrió la venta** (pago `bpp_covered`: «Te dimos el dinero…», «Paquete no entregado. Te reembolsamos…»): **venta concretada**, no se cancela ni se devuelve; nueva marca «ML Cancelada con venta cubierta por ML», nuevo filtro, y sale del filtro «Canceladas pendientes en Odoo» y del banner;
  - pack dividido (`pack_splitted`): sin devolución automática; la nota nombra la **venta gemela** y su salida, y se agenda una actividad;
  - motivo ambiguo sin dato de pago: no se acciona, actividad de revisión. El dato de pago sale del `order_json` o de la foto fresca de ML (GET con timeout antes de escribir).
- `meli_oerp.cancel_return_full = 1`: con la política activa, las devoluciones de envíos **FULL** se crean (para quien lleva el stock del depósito FULL en Odoo).
- Sin los parámetros, el comportamiento es el de siempre.
- Build único 18.0.26.283 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.282 — 22-oct-2026 · las direcciones de entrega y factura cambiadas a mano ya no vuelven a la original al sincronizar [#513]
- Si en un pedido de ML se cambia a mano el contacto de entrega o de factura, o la calle/ciudad/teléfono del contacto de entrega, la re-sincronización desde ML (cron, notificación o «Actualizar») lo respeta. Si nadie lo tocó, un cambio de dirección hecho en ML sigue entrando.
- Pestaña MercadoLibre del pedido: «Factura puesta por ML» / «Entrega puesta por ML» (sólo lectura).
- Pedidos anteriores a esta versión cuya entrega/factura no es el propio cliente se consideran fijados (no se re-sincroniza su dirección).
- Sólo meli_oerp en este build; el resto del suite se alinea en el próximo build de flota.

## 18.0.26.280 — 22-oct-2026 · la actualización de stock de una entrada grande ya no se pierde en silencio [#475]
- Sin cambios funcionales en este módulo (acompaña).
- Build único 18.0.26.280 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.279 — 22-oct-2026 · panel CRONs: «Ejecutar ahora» con lock y contador de la corrida de precios [#427]
- Sin cambios funcionales en este módulo (acompaña).
- Build único 18.0.26.279 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.273 — 22-oct-2026 · número de la retención del pago = ID de operación de MercadoPago [#484]
- Sin cambios funcionales en este módulo (acompaña).
- Build único 18.0.26.273 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.272 — 22-oct-2026 · reintento de etiquetas de envíos buffered: cola y ventana desde la liberación [#158]
- Sin cambios funcionales en este módulo (acompaña).
- Build único 18.0.26.272 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.271 — 22-oct-2026 · ventas ML: adopción de línea sin vínculo, carrito de una orden y carrito parcial [#431]
- **Ventas ML sin líneas duplicadas** [#431]: al sincronizar, si la venta tiene una línea del mismo producto sin vínculo ML (p. ej. la que deja cancelar y reconfirmar a mano) se la **adopta** escribiéndole los ids de ML en vez de crear otra; en una venta confirmada sin candidata no crea y deja **una** nota de control por ítem. Igual en las líneas de un pack.
- **Carrito de una orden**: una venta de carrito con una sola orden toma el estado cancelado de ML.
- **Carrito parcial**: si ML cancela una sola orden de un carrito, la venta no se cancela entera mientras quede alguna orden vigente (nota única); la última cancelación sigue el camino de siempre.
- Build único 18.0.26.271 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.270 — 22-oct-2026 · pagos salientes ML con línea de método explícita + aviso de dinero sin registrar siempre visible
- Avisos de **dinero sin registrar** (cobro o pago de ML que no se pudo crear) quedan **siempre** en el chatter: con el modo de notificaciones «Desactivadas» van como nota interna (sin inbox), una vez por pago. Nuevo `meli_money_block_post` y parámetro `force_chatter` en `meli_message_post`; el help del modo lo documenta.
- Build único 18.0.26.270 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.269 — 22-oct-2026 · cobros ML con línea de método explícita + lectura de mercadolibre.client [#526 #630 #542]
- Nuevo helper `meli_payment_method_line_for(journal, tipo, partner)` en `models/versions.py`: elige la línea de método de pago del diario que tenga «Cuenta de pagos pendientes» (o el default que la versión de Odoo aplique). Lo usan los cobros de meli_oerp_accounting y meli_oerp_multiple.
- Build único 18.0.26.269 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.268 — 22-oct-2026 · release de flota: integración 462 (224–231) + aviso Publicar Stock [#462 #452]
- **Filtros de Ventas ML** (ex 26.230): Sin confirmar, A facturar, Nada para facturar, Totalmente facturadas, Sin factura publicada, Factura en borrador, Con factura publicada, Con nota de crédito, Full / Flex / Colecta / Punto de entrega, reclamos y devoluciones.
- **Línea de envío** (ex 26.231): se factura con el pago y no con la entrega; con envío $0 no deja el pedido en «Nada para facturar»; nunca se factura sola. La migración `migrations/18.0.26.268` recalcula el estado de facturación de las ventas ya confirmadas (renumerada desde 26.231 para que corra también en bases que ya están en 26.267).
- Aviso «lo cobrado no coincide»: nombra el ítem sin producto y se publica una sola vez (ex 26.231).
- Cupón a cargo del vendedor, prorrateado por ítem y sin llevar nunca un precio a cero; envío pagado por el comprador tomado de los pagos; cupón + descuento sin restar dos veces; venta de un pack cancelado entero toma el estado; la sincronización no agrega líneas a una venta confirmada (ex 26.229).
- Import de órdenes: el contacto de facturación sólo se escribe si algo cambió (ex 26.228). Textos neutros (ex 26.227).
- Guarda del pre-migrate 26.222 cuando la base viene de un build anterior a 26.16 (ex 26.226). URLs de la API armadas con el host configurado y sin SDK (ex 26.225). Etiquetas: descarga separada de su escritura (ex 26.224).
- Build único 18.0.26.268 en 16/17/18/19 para meli_oerp, meli_oerp_stock, meli_oerp_multiple, meli_oerp_accounting y meli_oerp_autofacturacion = 26.267 + integración 224–231 (nunca landeada hasta hoy) + #452.

## 18.0.26.267 — 22-oct-2026 · release de flota [#525 #539 #526]
- 267 = release flota: 265 #525 + 266 #539 + 267 #526. Sin cambios funcionales nuevos en este módulo en este build (acompaña).
- Build único 26.267 en 16/17/18/19 para meli_oerp, meli_oerp_multiple, meli_oerp_stock, meli_oerp_accounting y meli_oerp_autofacturacion.

## 18.0.26.265 — 22-oct-2026 · integración del pase de ROEN [#525]
- incluye #611 (diagnóstico de stock no reactiva sin stock publicable; REACTIVADA sólo verificada, ex 26.257) y #615 (enlace del reclamo a la mediación, ex 26.259).
- Build único 26.265 en 16/17/18/19 para meli_oerp, meli_oerp_multiple, meli_oerp_stock y meli_oerp_accounting.

## 18.0.26.257 — 21-oct-2026 · el diagnóstico de stock ya no «reactiva» lo que no puede publicar [#611]
- **#611** El control automático **Meli Stock Diagnostic** ya no intenta reactivar una publicación pausada cuando la existencia que ve está en ubicaciones de las que esa publicación **no publica** (p.ej. sólo en Full): calcula la cantidad con la misma regla que el envío de stock.
- Sólo anota **«REACTIVADA»** si Mercado Libre la muestra activa después; si sigue pausada lo dice (**«NO QUEDÓ ACTIVA»**, con el motivo que informa ML).
- Build único 26.257 en 16/17/18/19 (junto con meli_oerp_multiple 26.257).
## 18.0.26.259 — 21-oct-2026 · el enlace del reclamo abre la mediación en el panel del vendedor [#615]
- **#615** En una **mediación**, «Claim Link» abre ahora la mediación en el panel del vendedor: `https://vendedores.<dominio>/ventas/nueva/mensajeria/<pack o, si no hay, orden>/mediacion/<reclamo>`. Antes abría `www.<dominio>/reclamos/<reclamo>`, que Mercado Libre redirige a la venta.
- Devoluciones y cancelaciones conservan el enlace anterior: el formato del panel para esos tipos no está confirmado.
## 18.0.26.231 — 15-oct-2026 · estado de facturación correcto con la línea de envío, aviso de ítem sin producto [#462]
- **Línea de envío de una venta ML:** se factura con el pago, no con la entrega. Con precio, entra en la factura junto al producto (antes podía quedar afuera y la factura salía por menos de lo cobrado); a $0 no tiene nada que facturar. Nunca se factura sola, sin el producto.
- **Estado de facturación:** una venta ML facturada ya no muestra «Nada para facturar» ni «A facturar» por culpa de la línea de envío. Al actualizar, el estado de las ventas existentes se recalcula solo (sólo el estado: no se tocan facturas, importes ni entregas).
- **Aviso «lo cobrado no coincide»:** ahora nombra el ítem de ML que no tiene producto en Odoo (ítem, SKU, título, cantidad, precio) y se publica una sola vez por motivo, no en cada sincronización.
- Requiere actualizar el módulo (`-u meli_oerp`); migración 18.0.26.231 (recalcula el estado de facturación de ventas ML confirmadas).
- Build único 26.231 en 16/17/18/19 para los 5 módulos del suite (integra 26.224–26.230).
## 18.0.26.224 — 14-oct-2026 · etiquetas: la descarga se separa del guardado [#158]
- **#158** La descarga de la etiqueta de Mercado Libre se separa de su guardado (nuevo `_meli_label_fetch_vals`), para que el reintento automático de meli_oerp_multiple pueda guardarla en una transacción corta. La impresión manual y el asistente funcionan igual que antes.
- Build único 26.224 en 16/17/18/19.
## 18.0.26.229 — 15-oct-2026 · cupón del vendedor en la venta, envío del comprador, cancelación de packs, sin líneas nuevas en ventas confirmadas
- **Cupón a cargo del vendedor:** si MercadoLibre informa que el cupón lo paga el vendedor (`/orders/{id}/discounts`, `amounts.seller`), la venta **nace con el descuento** (precio de la línea = precio de ML − descuento del vendedor) y la factura sale por lo que pagó el comprador. Antes la venta nueva se creaba a precio lleno. El descuento se reparte entre los ítems si la orden trae más de uno. También se consulta cuando el cupón viene sólo en el pago. En los modos «cupón como descuento» / «cupón en línea aparte» se imputa sólo la parte que financia ML (sin descontarlo dos veces). Órdenes de un pack: sin cambios (el cupón es del pack). Resguardo: un descuento nunca deja el precio de un ítem en cero o negativo; si lo haría, se factura a precio pleno.
- **Envío pagado por el comprador:** si el pago trae el envío y la venta no lo tenía registrado (`meli_shipping_amount` en 0, visto en cross_docking), se toma del pago: la venta cuadra y deja de figurar «Incompleta».
- **Cupón + descuento del vendedor:** cuando la venta ya tiene el descuento en el precio, el importe a facturar ya no lo vuelve a restar del pago. Sólo en ese caso y sólo si el cálculo anterior no cuadraba; el resto queda igual.
- **Cancelación de packs:** si MercadoLibre cancela **todas** las órdenes de un pack, la venta pasa a cancelada por el camino de siempre (fecha de corte, pack dividido y devoluciones sin cambios).
- **Sin líneas nuevas en ventas confirmadas:** la sincronización ya no agrega líneas a una venta confirmada o bloqueada (p. ej. después de cancelarla y reconfirmarla a mano).
- Requiere actualizar el módulo (`-u meli_oerp`): campo nuevo `discount_seller_coupon_amount` en órdenes ML (se crea solo, sin migración de datos).
- Build único 26.229 en 16/17/18/19.
## 18.0.26.230 — 15-oct-2026 · filtros de facturación, logística y reclamos en Ventas [#462]
- **Nuevo «ML Factura»** en las ventas: *Sin factura / Factura en borrador / Facturada / Con nota de crédito*. Dice qué facturas **tiene** la venta; el «Estado de facturación» nativo dice si **queda algo por facturar** (por eso una venta ya facturada, o con la entrega sin validar, muestra «Nada para facturar»).
- **Filtros nuevos** en Pedidos y en Cotizaciones (todos «ML · …»): Sin confirmar, A facturar, Nada para facturar, Totalmente facturadas, Sin factura publicada, Factura en borrador, Con factura publicada, Con nota de crédito, Full, Flex, Colecta, Punto de entrega, Con reclamo abierto y Con devolución (reclamo de ML) — estos dos, para usuarios con permiso de MercadoLibre.
- **Agrupar por** «ML · Estado de facturación» (ambas) y «ML · Tipo de logística» (Pedidos).
- Sin columnas nuevas ni migración: requiere actualizar el módulo (`-u meli_oerp`).
- Build único 26.230 en 16/17/18/19.

## 18.0.26.223 — 13-oct-2026 · stock de seguridad en el diagnóstico, fecha de la venta al confirmar, devoluciones canceladas, aviso de seguridad [#529 #640 #641]
- **#529** El diagnóstico de stock descuenta el stock de seguridad **por SKU según las Reglas de SKU tipo «Stock Rule»** (columna «Quantity Stock»; el SKU exacto gana sobre `*`), igual que el envío de stock: ya no reactiva ni «corrige» publicaciones que el resguardo deja en 0 a propósito. Sin reglas, igual que antes.
- **#640** Al confirmar una venta de MercadoLibre se conserva la **fecha de la venta de ML** (antes se pisaba con la hora de confirmación). Reemplazar un producto después ya no genera una devolución y dos transferencias internas pendientes.
- **#641** Si se cancela a mano la devolución automática de una cancelación de ML, queda como decisión tomada: el conector **ya no la vuelve a crear** en cada ciclo.
- **Seguridad:** nuevo `SECURITY.md` con el aviso de la ruta `/download/saveas` (eliminada desde 26.206/26.207) y el **crédito a kta1kri**, que la reportó de forma responsable.
- Build único 26.223 en 16/17/18/19.

## 18.0.26.222 — 13-oct-2026 · cancelaciones (pack dividido, fecha de corte), límite de despacho, línea de envío ME1 [#431 #158]
- **Pack dividido por MercadoLibre (`pack_splitted`) en el modo de cancelación `legacy`:** si la venta ya tiene la salida hecha o una factura publicada, **ya no se cancela**: queda abierta, sin devolución ni nota de crédito, con un aviso para buscar la venta gemela (la misma regla que el modo `por_estado_ml`). Antes la venta entregada se cancelaba. Sin salida ni factura, se cancela como siempre.
- **«Cancelaciones automáticas desde»** (compañía y cuenta): lo que ML canceló antes de esa fecha queda **retenido** (marcado y en el filtro «Cancelaciones retenidas») en vez de procesarse solo. Vacío = como hasta ahora.
- **«Venta sin existencia al confirmar»** (cuenta): confirmar como siempre / confirmar con la salida en espera / no confirmar hasta que haya existencia. Envíos FULL: nunca se crea devolución automática al almacén propio.
- **Límite despacho ML:** se toma de `/shipments/{id}/sla` cuando ML no lo manda en el envío; columna opcional en pedidos y presupuestos. La migración llena la columna por SQL.
- **#158** En ventas ME1 donde el pago trae el envío aparte, el importe a facturar incluye el flete: la línea de envío y lo cobrable coinciden y la línea deja de ir y venir.
- El parámetro `meli_oerp.cancel_return_reasons` (26.221) sigue decidiendo qué motivos devuelven stock; el pack dividido entregado ya no llega a ese paso.
- Build único 26.222 en 16/17/18/19.

## 18.0.26.221 — 13-oct-2026 · cancelaciones de ML: qué motivos devuelven el stock solos
- **Nuevo parámetro del sistema `meli_oerp.cancel_return_reasons`** (Ajustes › Técnico › Parámetros del sistema):
  motivos de cancelación de MercadoLibre (`cancel_detail.code`, separados por coma) con los que la mercadería ya
  entregada se **devuelve automáticamente**. Por defecto **`buyer_cancel_express,fraud`**. `*` = todos los motivos
  (el comportamiento anterior).
- Con cualquier otro motivo (p. ej. `pack_splitted`, `shipment_not_delivered`, `mediations`, o sin motivo) la venta
  se cancela igual que antes, pero **no se crea la devolución**: queda marcada «ML Cancelada sin devolución de
  stock», con un aviso en el chatter, y se lista con el filtro **«ML: cancelada sin devolución de stock»** de Ventas.
- Aplica a todas las cancelaciones automáticas de ML (barrido de estados, importación) y a los dos modos de
  cancelación (`legacy` / `por_estado_ml`). Pedido de The 3 Letters (#638).
- Sigue acompañando a meli_oerp_multiple 26.221 (sello de stock). Build único 26.221 en 16/17/18/19.

## 18.0.26.221 — 12-oct-2026 · build de flota (sin cambios funcionales en este módulo)
- Acompaña a meli_oerp_multiple 26.221: el sello de stock ya no deja abortada la operación que lo llama (validar devoluciones, botones y crons de otros módulos). Build único 26.221 en 16/17/18/19.

## 18.0.26.220 — 12-oct-2026 · build de flota (sin cambios funcionales en este módulo)
- Acompaña a meli_oerp_multiple 19.0.26.220: el ajuste de redondeo del total usaba `tax_id` en Odoo 19 (`tax_ids`) y fallaba en silencio. Build único 26.220 en 16/17/18/19.

## 18.0.26.219 — 10-oct-2026 · build de flota (sin cambios funcionales en este módulo)
- Acompaña a meli_oerp_accounting 26.219 (#361 Score): no se concilia una factura global desde la notificación de una venta. Build único 26.219 en 16/17/18/19.

## 18.0.26.218 — 10-oct-2026 · ventas de MercadoLibre: cancelaciones, estado de envío, línea de envío e IVA (#638 #618 #620 #486)
- **#638** El re-chequeo de estado de órdenes recorre de forma rotativa todas las ventas abiertas (no sólo las últimas): una venta cancelada en ML se cancela en Odoo y, si ya tenía la salida de stock hecha, se genera su devolución.
- **#618** El mismo re-chequeo refresca el estado de los envíos no terminales (p. ej. `ready_to_ship` → `delivered`).
- **#620** La línea de envío de la venta refleja lo que **paga el comprador** según ML: si el flete lo cubre el vendedor (envío gratis/subsidiado, `cost_details`), la línea queda en 0 y no se suma al total.
- **#486** La importación de órdenes toma el precio de ML siempre como IVA incluido, sin depender del flag de publicación.
- Sin migración de datos nueva. Build 26.218 en 16/17/18/19 (paralelo a 26.217; al integrarse ambos en la rama de la serie se renumera).
## Versión 18.0.26.217 — La venta ya no se llena de mensajes «Línea adicional» [#462 Olpa]
10 oct 2026

**Cambios:**

1. **El problema:** en algunas ventas Full el historial sumaba un mensaje *«Línea adicional con [MEL Distribution]»*
   (o del envío Flex) en cada actualización desde Mercado Libre: cientos por venta. El conector ponía el envío en 0
   (porque la venta superaba lo cobrado) y en la pasada siguiente lo volvía a poner, y cada vez borraba y recreaba la línea.
2. **La solución:** el precio del envío sólo se repone si producto + envío no supera lo cobrado. La venta queda
   estable igual a lo cobrado y no se recrea la línea.

Además: `.gitignore` deja afuera el bytecode también dentro de `.roots/`. Build único de flota 26.217.

---

## 18.0.26.216 — 10-oct-2026 · build de flota (sin cambios funcionales en este módulo)
- Acompaña a meli_oerp_accounting 26.216 (#462 Olpa): los «Grupos de pago» de las ventas de MercadoLibre se confirman también con módulos cuyo botón Confirmar es `action_post` (p. ej. `account_payment_group_pro`). Integra además 26.214 (#486) y 26.215 (#661/542). Build único de flota 26.216 en 16/17/18/19.

---

## 18.0.26.215 — 10-oct-2026 · seguridad (#661, caso 542): sin dependencias externas desde git
- `requirements.txt` ya no instala el SDK de Mercado Libre desde `git+https://github.com/ctmil/python-sdk-2025.git` (no estaba fijado a una versión). El módulo habla con la API de ML con `requests` directo (`MeliApiNoSDK`), como ya hacía cuando el SDK no estaba instalado.
- Se elimina la carpeta `melisdk/` (SDK viejo 1.0.0 vendorizado, sin uso: todos sus imports estaban comentados).
- Si una instancia ya tiene el paquete `meli` instalado, sigue funcionando igual (se usa si está; ya no se exige). Sin migración de datos. Build único de flota 26.215 en 16/17/18/19.
## 18.0.26.213 — 9-oct-2026 · seguridad (#661, caso 542): el token de Mercado Libre ya no queda en links ni campos
- **Link Api** de la publicación, botón **Abrir API** y links **Descargar PDF/ZPL** de etiquetas: ahora los sirve Odoo (`/meli/item_api`, `/meli/shipment_labels`, sólo usuarios internos); el token viaja en el encabezado del servidor y ya no aparece en pantalla, historial del navegador ni logs.
- El link del pago de Mercado Pago se guarda sin token; la sugerencia de categoría y la subida de imágenes legacy mandan el token por encabezado.
- Al actualizar (migración 26.213) se limpian los tokens que ya estaban guardados (pagos, links de etiquetas, avisos). Requiere `-u meli_oerp`. Build único de flota 26.213 en 16/17/18/19.
## 18.0.26.210 — 9-oct-2026 · seguridad (#661, caso 542): Nivel de seguridad en todas las versiones + URL de la API única
- **Nivel de seguridad** (Predeterminado/Bajo/Alto, en la compañía): disponible también en 16/17/18 (antes sólo 19). Login de ML sin mostrar tokens; fuera las páginas /meli/, /meli_authorize/, /meli_logout/, /meli/image y /download/saveas.
- **URL de la API de Mercado Libre**: un único campo validado en la compañía (por defecto la oficial). Reemplaza al "Host API ML (rescate)" de la compañía y de cada cuenta; al actualizar se copia solo, nada cambia para quien no usa proxy.
- **Registro de uso**: si la URL no es la oficial, cada llamada queda en *Ventas › MercadoLibre › Registro de uso de la URL de la API* (sólo Administrador; sin tokens) y en el log `meli_oerp.proxy_audit`. Con Nivel **Alto** la URL alternativa se ignora y se usa la oficial.
## 18.0.26.198 — 8-oct-2026 · release de flota: #601 (P1/P3/P6/P7), seguridad #661, contacto del albarán #643
- **Envío gratis (#601 P1):** una orden con envío gratis ya no se pierde al importarse.
- **Etiquetas (#601 P3):** el link de la etiqueta ya no lleva el token de ML; descarga con timeout y con modo vacío.
- **Cron de stock/precio (#601 P6):** savepoint por ítem — un ítem que falla ya no aborta el resto del lote.
- **Diagnóstico de stock (#601 P7):** nueva opción *Sólo las pausadas por falta de stock*: deja de reactivar pausas manuales.
- **Seguridad (#661):** `/download/saveas` exige usuario y lista blanca (vacía: sin usos internos); `get_meli_state`
  asigna el compute en bases neutralizadas (antes rompía la edición de la empresa).
- **Contacto del albarán (#643):** si el conector cambia la dirección de entrega de una venta ML ya confirmada, se
  propaga al grupo de abastecimiento y a los albaranes abiertos que llevaban la anterior (uno cargado a mano no se pisa).
- Requiere `-u meli_oerp` (migración 26.172 incluida). Build único de flota 26.198 en 16/17/18/19.

---
## 18.0.26.179 — 3-oct-2026 · El estado del envío se mantiene al día [#618]
- Las ventas de MercadoLibre ya no quedan en "Listo para enviar" para siempre: el barrido periódico de estados
  vuelve a consultar también el **envío** (enviado, entregado, no entregado) de las órdenes abiertas, por turnos.
- Se puede desactivar con el parámetro del sistema `meli_oerp.resync_shipment_status = 0`.
## 18.0.26.194 — 7-oct-2026 · La línea de envío deja de ir y venir [#158]
- En ventas donde MercadoLibre informa el envío en el pago pero no en el total pagado, el importe a facturar ahora
  incluye ese envío. La línea de envío y lo que se factura usan el mismo monto: la línea ya no pasa de $0 al
  envío y vuelta en cada actualización, y la factura sale con el envío.
- Incluye el cambio #620 (26.180).

## 18.0.26.180 — 3-oct-2026 · La línea de envío lleva lo que pagó el comprador [#620]
- La línea de envío de la venta toma el costo que MercadoLibre informa como pagado por el comprador. Ya no queda en
  $0 en unas ventas y con monto en otras, y el importe a facturar incluye ese envío.
- Si el envío es gratis para el comprador (lo cubre el vendedor), la línea queda en 0 y no se factura.
- El ajuste "Usar Monto de envío de Pagos" de la cuenta se sigue respetando.

## 18.0.26.185 — 5-oct-2026 · las ventas de ML entran siempre por lo cobrado, publiques con o sin IVA [#486]
- **El problema:** el campo *Impuestos incluidos* de la configuración decidía dos cosas a la vez: cómo se
  PUBLICA la lista de precios y cómo se IMPORTAN las ventas. Con *impuestos incluidos* (lista con IVA) y un
  IVA de venta no incluido en el producto, cada venta importada sumaba el impuesto encima del precio ya
  final de ML (total x1,16) y quedaba en presupuesto por diferencia de montos.
- **Ahora** la importación toma siempre el precio de ML como final con impuestos y lo netea por los
  impuestos de venta no incluidos del producto: el total de la venta en Odoo es lo cobrado en ML.
- **Sin cambios** en la publicación de precios, ni para quien tiene *impuestos excluidos* o impuestos
  con precio incluido.
## 18.0.26.171 — 1-oct-2026 · casos especiales de confirmación y cancelación [Tus Refacciones 431]
- **"Venta sin existencia al confirmar = Confirmar siempre" ahora también funciona con la ruta "Obtener bajo
  pedido (MTO)" estándar de Odoo** (antes sólo con la variante "Tomar del stock, si no disponible, ordenar"). La
  venta se confirma y la salida queda en espera aunque la compra no se pueda generar.
- **Nueva opción "Cancelaciones automáticas desde"** (cuenta de MercadoLibre y compañía): lo que MercadoLibre
  canceló antes de esa fecha no se procesa solo — queda marcado ("ML Cancelación retenida") y en el filtro
  *MercadoLibre Cancelaciones retenidas (anteriores al corte)* para revisarlo a mano, o procesarlo con la acción
  *MercadoLibre: procesar cancelación ignorando la fecha de corte*. Vacía = como hasta ahora.
- **Envíos FULL:** al cancelarse, ya no se crea una devolución al almacén propio (el stock lo maneja
  MercadoLibre).
- **Pack dividido por MercadoLibre (pack_splitted):** no se crea devolución ni nota de crédito; si la venta ya
  tenía la salida hecha o una factura publicada, queda abierta con un aviso para revisar la venta gemela.
- El aviso *"Monto correcto, listo para confirmar venta."* se publica una sola vez por venta.

---
## 18.0.26.159 — 29-sep-2026 · descuento de vendedor y envío se deciden juntos [#504 / #520]
- **El problema:** con la opción *Tope del descuento de vendedor = nunca por debajo del total*, el importe a
  facturar decidía el descuento de vendedor y el envío **por separado**, y cada decisión rompía a la otra.
  Una venta pagada por *total + envío* con un descuento que ya estaba en el precio quedaba con el envío
  sumado de más, y no confirmaba.
- **Ahora** se prueban juntas las interpretaciones posibles del pago — descuento ya reflejado en el precio o
  no, envío pagado por el comprador o no (este último sólo con *incluir costo de envío = nunca*) — y se usa la
  que deja el importe igual al total de la venta (diferencia menor a 1). Si ninguna coincide, el cálculo es el
  de antes y la venta queda marcada para revisión, como siempre: no se fuerza al total.
- **Sin cambios para quien no usa la opción:** con el tope en su valor por defecto el cálculo es idéntico.
- Tests: `tests/test_discount_shipping_joint.py` (7 casos).
- Requiere actualizar el módulo (`-u meli_oerp`); no agrega campos ni migraciones.

---
## 18.0.26.158 — 29-sep-2026 · el tope del descuento de vendedor se lee también con cuentas de conexión [#504 / #520 Dannok]
- **El problema:** la opción *Tope del descuento de vendedor* (26.104) se configura en la **compañía**, pero en
  las instancias con cuentas de conexión (`meli_oerp_multiple`) el cálculo del importe a facturar recibe la
  configuración **de la cuenta**, que no tiene esa opción. El conector la daba por no configurada y usaba
  siempre el tope por cupón: la opción estaba puesta y no cambiaba nada, y la venta seguía quedando en
  presupuesto con *"Condition not met"*.
- **Ahora** el ajuste se busca en este orden: configuración de la cuenta → compañía de esa configuración →
  compañía de la venta → compañía activa. Mismo criterio que el pago de comisión de `meli_oerp_accounting` 26.141.
- **Sin cambios para quien no la usa:** con la opción en su valor por defecto el cálculo es idéntico.
- Tests: `tests/test_cap_mode_fallback.py` (6 casos).
- Requiere actualizar el módulo (`-u meli_oerp`); no agrega campos ni migraciones.

---
## 18.0.26.138 — 24-sep-2026 · build de flota: alineación local↔origin
- Integra en la rama de deploy lo que estaba sólo en local: video_id vacío (26.127), guard de devoluciones
  `scrapped`/`scrap_id` resuelto contra `_fields` (26.129), ports del #494.
- Sin cambios de datos ni vistas: el salto de build es para que las cuatro series designen el mismo release.

## Versión 18.0.26.142 — El precio publicado respeta los decimales de la moneda
24 sep 2026

**Cambios:**

1. **El precio publicado respeta los decimales de la moneda.** Un producto de **495,69** se publicaba
   en **496**: al preparar el precio para MercadoLibre se redondeaba hacia arriba al entero más
   cercano. Pasaba con toda moneda distinta de peso mexicano, dólar y peso chileno, y sobre todo
   **cuando el producto no tenía la moneda cargada**. Ahora la cantidad de decimales sale de la
   moneda configurada en Odoo. Las monedas que no usan decimales siguen publicando enteros.
2. **El precio fijo también se truncaba.** Con precio fijo para MercadoLibre se guardaba sin
   decimales (495,69 quedaba en 495).
3. **Los módulos propios vuelven a poder ajustar el indicador de conexión.** El campo *Desconectado*
   de la empresa se calculaba de una forma que **ignoraba cualquier adaptación hecha en un módulo
   propio del cliente**: el ajuste quedaba escrito pero nunca se ejecutaba, sin dar error.

Reportado por R&D Metabolismo (tickets 601 y 514).

Requiere actualizar el módulo (`-u meli_oerp`).

---

## Versión 18.0.26.134 — Los reclamos de MercadoLibre vuelven a verse en Odoo, y el link de mensajes lleva al país de la cuenta
23 sep 2026

**Cambios:**

1. **Los reclamos de MercadoLibre vuelven a aparecer en Odoo [#615].** La pantalla de reclamos
   quedaba **vacía y sin ningún aviso**: MercadoLibre informa tipos de reclamo que el conector no
   tenía previstos (`returns`, `mediations`, `cancel_purchase`, `cancel_sale`) y la sincronización
   se cortaba en silencio, empresa por empresa. Ahora esos tipos están contemplados y, si en el
   futuro aparece uno nuevo, el reclamo **igual se guarda**: queda sin tipo, con un aviso en el
   registro técnico y el dato original completo. Verificado sobre una base real: los **17** reclamos
   abiertos entraron, los **17** con su venta asociada.

2. **El link para ver los mensajes lleva al sitio del país de la cuenta [#615].** Antes apuntaba
   siempre a `mercadolibre.com.ar` y al lado del **comprador**, así que desde una cuenta de México,
   Colombia, Chile, Perú, Uruguay o Brasil no llevaba a ninguna parte útil. Ahora abre el centro de
   mensajes **del vendedor**, en el dominio que le corresponde a la cuenta.

3. **Devoluciones automáticas: el control que decide si hay algo para devolver se unificó [#409].**
   En esta versión de Odoo **no había falla** — el campo que se leía existe y funcionaba. El cambio
   es preventivo y de alineación: ese mismo control **sí rompía en Odoo 19**, donde el campo
   desapareció, y dejaba la tarea programada reintentando para siempre. Ahora el código es idéntico
   en las cuatro versiones y resuelve solo qué campo usar, así que no puede volver a divergir.

4. **Qué versión mirar.** Este build es **26.134** y es el mismo número en las cuatro versiones de
   Odoo (16, 17, 18 y 19): nombrarlo alcanza para saber qué trae, sin aclarar de cuál.

Requiere actualizar el módulo (`-u meli_oerp`).

---
## Versión 18.0.26.127 — Las publicaciones sin video vuelven a subir a MercadoLibre [#492 / #577]
21 sep 2026

**Cambios:**

1. **El problema:** al publicar un producto que **no tiene un video cargado**, MercadoLibre
   rechazaba la publicación con el mensaje *"The field video_id must have at least 3 characters"*
   (*el campo video_id debe tener al menos 3 caracteres*). El producto no llegaba a publicarse.
2. **La causa:** el conector enviaba **siempre** el campo del video, incluso cuando estaba vacío.
   Hasta hace poco MercadoLibre **descartaba** ese campo vacío con un simple aviso
   (`item.video_id.dropped`) y la publicación seguía adelante; **ahora lo rechaza**. El envío del
   campo vacío existe desde 2018: lo que cambió fue la validación de MercadoLibre, no el conector.
3. **La corrección:** el campo del video **ya no se envía cuando está vacío**. Sólo viaja si el
   producto tiene un video cargado. Aplica tanto al **alta** de una publicación como a su
   **actualización**.
4. **Efecto lateral que conviene conocer:** al actualizar una publicación, el conector **ya no pisa
   el video** que se haya cargado directamente desde el panel de MercadoLibre. Antes lo intentaba
   borrar en cada actualización.
5. **Qué hay que hacer:** nada. No requiere cargar ningún video ni tocar los productos.

---
## Versión 18.0.26.124 — Las cancelaciones de MercadoLibre ahora se aplican de verdad [#494]
20 sep 2026

**Cambios:**

1. **El problema:** cuando MercadoLibre cancelaba un pedido **ya confirmado**, el conector
   **no cancelaba la venta en Odoo** — y aun así dejaba escrito en el seguimiento
   *"Orden cancelada por MercadoLibre"*. La venta quedaba **figurando cancelada y viva al mismo
   tiempo**: podía facturarse o despacharse. No aparecía ningún error ni quedaba nada en el
   registro. Activo desde noviembre de 2025.
2. **La causa:** la cancelación de una venta en Odoo abre un formulario de confirmación cuando el
   pedido no está en borrador. Desde un proceso automático **nadie abre ese formulario**, así que
   la cancelación no llegaba a ejecutarse y el conector la daba por hecha igual.
3. **La corrección:** la cancelación se pide siempre saltando ese formulario y, sobre todo,
   **se verifica el estado de la venta después de pedirla**. Si la venta no quedó cancelada, el
   conector **no lo informa como cancelada** y lo deja registrado para poder revisarlo.
4. **Para encontrar las que quedaron mal:** en Ventas hay dos filtros —*MercadoLibre Canceladas* y
   *MercadoLibre Canceladas pendientes en Odoo*—; el segundo es la lista de las que hay que
   revisar a mano.

---

## Versión 18.0.26.104 — El descuento de vendedor puede tener un tope que no dependa del cupón [#504 / #520 Dannok]
17 sep 2026

**Cambios:**

1. **El problema:** cuando MercadoLibre informa un descuento de vendedor, el conector se lo resta al
   importe a facturar. Ese descuento tiene un tope —el importe del cupón— **pero el tope sólo se
   aplica si el cupón quedó registrado en la orden de venta**. Y hay pedidos donde no queda: el
   cupón llega por los **cargos del cobro** y no en el pedido, y ahí se guarda en un campo distinto
   del que mira el tope. En esos pedidos el descuento se resta **sin límite** y el importe a
   facturar queda por debajo de lo que el comprador pagó, así que la venta **no se confirma ni se
   factura sola** y hay que completarla a mano. *Medido en un cliente AR: total de la venta
   60.793,78, importe a facturar 56.697,56, diferencia 4.096,22 — exactamente el descuento.*
2. **Y el importe del cupón tampoco es el tope correcto.** Cuando el comprador pagó el total de la
   venta, la deducción que deja el número en su lugar es **cero**, no el cupón.
3. **Nuevo campo `meli_seller_discount_cap_mode`** (en la compañía): *Tope = importe del cupón*
   —**por defecto, el comportamiento de siempre**— o *Nunca por debajo del total de la venta*, que
   resta el descuento **sólo hasta** dejar el importe a facturar igual al total de la orden.
4. **Alcance acotado, y medible:** la opción sólo puede actuar sobre pedidos donde hoy el importe a
   facturar queda **por debajo** del total de la venta. Un pedido que hoy cierra bien no cambia, y
   con la opción por defecto el cálculo es **idéntico** al anterior, línea por línea.
## Versión 18.0.26.96 — La cancelación automática vuelve a cancelar de verdad
23 ago 2026

**Cambios:**

1. **El problema, y es grave:** desde noviembre de 2025 el conector **no cancelaba ninguna venta ya
   confirmada** cuando MercadoLibre cancelaba el pedido. No daba error, no dejaba nada en el log —
   y encima escribía en el historial de la venta *"Orden cancelada por MercadoLibre"*. O sea:
   **parecía que había funcionado**. Sólo se cancelaban las ventas que todavía estaban en presupuesto.
2. **Por qué pasaba:** una opción interna quedó invertida y, con ese valor, la orden de cancelar
   abría —internamente— la ventana de confirmación que Odoo le muestra a un usuario. Como del otro
   lado no hay nadie (es un proceso automático), la ventana no se abría nunca y la venta quedaba
   igual que antes.
3. **Ahora la cancelación se verifica.** El conector ya no da por cancelada una venta: **comprueba
   que haya quedado en estado Cancelado**. Si por cualquier motivo no lo consigue, lo dice: deja el
   aviso explícito en el historial de la venta y un error en el log del servidor.
4. **El historial deja de mentir.** El mensaje *"Orden cancelada por MercadoLibre"* se escribe
   **sólo si la venta quedó realmente cancelada**. Si no, lo que queda escrito es el pedido de
   gestión manual.
5. Alcanza también a la acción manual **"Desbloquear y Cancelar"** del menú de MercadoLibre, que
   tenía exactamente el mismo problema.

Requiere actualizar el módulo (`-u meli_oerp`).

---

## Versión 18.0.26.103 — El código universal de producto (GTIN) ya no genera variantes
17 sep 2026

**Cambios:**

1. **El problema:** Mercado Libre declara el **GTIN** (código universal de producto) como atributo
   "de variación", porque del lado de ML cada variación puede llevar su propio código. El conector
   le hacía caso y marcaba ese atributo en Odoo como generador de variantes. Pero en Odoo el GTIN es
   el **código de barras de la variante**, no una característica del producto: el resultado era
   **una variante nueva por cada código**, justo lo contrario de para lo que se usan las variantes.
2. **Ahora** el GTIN y el SKU del vendedor (`SELLER_SKU`) **nunca** quedan marcados como generadores
   de variantes, aunque Mercado Libre los declare así. Vale tanto al traer los atributos de una
   categoría como al usar el botón *Fix attribute*.

3. **El camino inverso todavía no está en esta versión.** Reparar un catálogo donde el GTIN ya quedó
   cargado como característica se hace hoy sólo en 19.0, y está en período de prueba.

**A quién le importa esto:** a cualquier cuenta que publique en categorías donde ML declara el GTIN
de variación. Un caso medido: la categoría de **Cables Eléctricos** (`MLA455454`) declara de
variación exactamente dos atributos, y el GTIN es uno de ellos.

---

## Versión 18.0.26.101 — El envío ya no se resta cuando lo pagás vos
9 sep 2026

**Cambios:**

1. **El aviso de "los montos no coinciden" deja de aparecer en las ventas con envío gratis.** Cuando
   la configuración de total está en *Paid Amount* con el envío en *Nunca*, el conector le restaba el
   importe del envío a **todas** las ventas. Eso es correcto sólo si el envío **lo pagó el comprador**:
   si el envío lo absorbés vos, lo que pagó el comprador nunca lo incluyó, así que restarlo dejaba el
   monto a facturar **corto por exactamente el importe del envío** — y con envíos caros sobre productos
   baratos, en **negativo**. Ahora la decisión se toma **venta por venta**, mirando el propio pago que
   informa MercadoLibre: se resta el envío sólo si el pago lo incluye.

**Qué esperar:** las ventas con envío que antes quedaban con el aviso de diferencia ahora cuadran.
Las que ya cuadraban **siguen igual**: la corrección no cambia ninguna venta que estuviera bien.

**Medido antes de publicarlo,** sobre 13.456 ventas reales de una tienda con este caso (julio a
septiembre de 2026): corrige **104** ventas de agosto y **43** de septiembre, y **no rompe ninguna**
de las que ya cuadraban. En septiembre las ventas con diferencia bajan de 47 a 4.

**Lo que NO cubre:** las diferencias de julio (112) no se mueven, porque en ese mes casi no había
ventas con envío — ese resto responde a **otra causa** y se sigue por separado.

---

## Versión 18.0.26.97 — Filtros para encontrar las ventas canceladas en ML que siguen vivas en Odoo
10 sep 2026

**Cambios:**

1. **Nuevo filtro "MercadoLibre Canceladas pendientes en Odoo".** Lista exactamente las ventas
   que muestran el banner naranja *"Cancelada en MercadoLibre - pendiente en Odoo"* (ACCION
   REQUERIDA): en Odoo siguen vivas y pueden facturarse o despacharse, mientras en MercadoLibre ya
   no existen. Hasta ahora ese aviso **solo se veia abriendo la orden de a una**; con el filtro se
   ven todas juntas. Las que ya estan canceladas de los dos lados quedan fuera: el filtro es una
   **lista de tareas**, no un informe.
   *Medido en un cliente al agregarlo: **7 ventas** por **$4.352,91**, y **5 de ellas esperando
   facturacion**. Ninguna facturada todavia.*

2. **Nuevo filtro "MercadoLibre Canceladas"**, con el panorama completo. Incluye los **tres**
   estados que en la practica significan que la venta no va: cancelada, pendiente de cancelar
   (MercadoLibre ya la cancelo pero queda una accion) e invalida (compra maliciosa). Filtrar solo
   por "cancelada" deja afuera las otras dos y da un conteo optimista.

3. **Los filtros estan en las DOS pantallas: Cotizaciones y Ordenes de venta.** Hacen falta en
   ambas, y sobre todo en Ordenes de venta: una orden confirmada es justamente la que puede
   facturarse o despacharse aunque MercadoLibre ya la haya cancelado.

4. **Nuevo agrupado "Estado de Odoo".** Junto con el de "MercadoLibre Status" que ya existia,
   permite cruzar los dos estados y ver de un vistazo los desalineados.
## Versión 18.0.26.96 — El número de rastreo ahora llega a la entrega, aunque el pedido esté bloqueado
8 sep 2026

**Cambios:**

1. **El número de seguimiento de MercadoLibre ya se copia al "Número de rastreo" de la entrega.**
   Antes se copiaba sólo mientras el pedido seguía editable. Como MercadoLibre asigna el
   seguimiento **después** de confirmar el pedido —y al confirmarlo suele quedar bloqueado—, en la
   práctica casi nunca llegaba: en un cliente medimos **118 de 120 pedidos** con la entrega sin
   número de rastreo, mientras el dato **sí estaba** en la pantalla del envío. Las 2 que lo tenían
   eran justamente las 2 que no estaban bloqueadas.
   Efecto visible: la columna **"Número de rastreo"** del listado de pedidos deja de salir vacía.

2. **Las entregas se buscan por su tipo de operación, no por el nombre.** Antes se buscaban los
   albaranes cuyo nombre contuviera `OUT`. Con secuencias renombradas, traducidas o con almacenes
   propios, esa búsqueda no encontraba nada **y no daba ningún error**: simplemente no se escribía
   el rastreo. Ahora se filtra por tipo de operación *salida*, que no depende del nombre.

---
## Versión 18.0.26.95 — Los pedidos ya facturados quedan protegidos de punta a punta (y ahora avisan)
21 ago 2026

**Cambios:**

1. **Se completa lo de la versión anterior.** Además de no poner el envío en cero, el conector **no
   reescribe ninguna línea ni monto** de un pedido que ya tiene factura emitida — por **ninguno** de los
   caminos posibles, incluido el borrado de la línea de envío. Cuando MercadoLibre informa un cambio
   sobre un pedido ya facturado, el pedido **se deja como está** y queda **un aviso en su historial**
   (una sola vez, no en cada reintento) explicando qué cambio no se aplicó y con qué factura choca, para
   que se resuelva desde la factura (nota de crédito o ajuste) y no por debajo de ella.
2. **Es configurable:** *No modificar pedidos ya facturados*, en la configuración de MercadoLibre de la
   compañía. Viene **activado**; desactivarlo restaura el comportamiento anterior.

*Esta protección ya existía en la versión 16 desde julio (caso Shoppy); esta versión la trae a Odoo 18.*

Requiere actualizar el módulo (`-u meli_oerp`).

## Versión 18.0.26.94 — El envío ya facturado deja de quedar en cero en la orden
21 ago 2026

**Cambios:**

1. **El problema:** una venta de MercadoLibre entraba con su costo de envío, se facturaba con el envío
   incluido, y una actualización posterior de MercadoLibre **dejaba el envío en 0 en la orden**. La
   factura ya emitida quedaba con el flete y la orden sin él: orden y factura descuadradas, y el flete
   había que rehacerlo a mano. Ahora, si la línea de envío ya fue facturada, el conector **no la toca** y
   deja constancia en el registro del servidor. En órdenes todavía no facturadas nada cambia.
   *Medido en un cliente AR: 61 de 347 facturas de MercadoLibre con flete quedaron descuadradas en siete
   semanas, por $1.673.959,97.*
## Versión 18.0.26.95 — El diagnóstico de stock ya no puede decir "todo bien" cuando no revisó nada [#535 Score]
19 ago 2026

**Cambios:**

1. **Cuando MercadoLibre rechaza una consulta, ahora se ve.** El diagnóstico de stock le pregunta a MercadoLibre por cada publicación sospechosa. Si ML respondía con un rechazo (por ejemplo *403: la publicación pertenece a otro vendedor*), esa respuesta **se leía como si fuera una publicación normal sin nada para corregir** y quedaba anotada como *"sin acción"*. Con varias cuentas de ML en la misma base eso significaba que **todas** las publicaciones de una cuenta podían ser rechazadas y la revisión terminaba informando **cero problemas**. Ahora cada rechazo se cuenta, se registra con su motivo y aparece en el resumen del historial de la cuenta.
2. **Una revisión que no revisó nada deja de figurar como exitosa.** El resultado del diagnóstico ahora informa cuántas publicaciones se consultaron de verdad, cuántas rechazó MercadoLibre y con qué código, para que la página de **CRONs** de la cuenta pueda mostrarla como *advertencia* con el motivo escrito, en lugar de un tilde verde con 0 ítems procesados. *(La corrección que usa este dato para marcar la ejecución viaja en el módulo `meli_oerp_multiple`.)*

*Medido en un cliente MX con dos cuentas de ML en la misma base: 134 publicaciones de la segunda cuenta se consultaban con el token de la primera y devolvían 403; el proceso terminaba en verde con 0 ítems procesados, así que el problema estuvo semanas a la vista sin verse.*

Requiere actualizar el módulo (`-u meli_oerp`).

## Versión 18.0.26.91 — Queda constancia cuando la importación de pedidos corta por el tope configurado
3 ago 2026

**Cambios:**

1. El proceso de importación de pedidos toma las ventas **de la más nueva a la más vieja** y, cuando
   está configurado el *Límite de órdenes por cron*, procesa sólo esa cantidad y **no sigue** con el
   resto. Eso es intencional —el parámetro está para acotar el trabajo por ciclo y no reventar los
   límites de la API de MercadoLibre—, pero hasta ahora **no dejaba ningún rastro**: si una venta
   quedaba fuera de esa ventana, nadie se enteraba. Ahora, cada vez que la ventana se corta, queda un
   **aviso en el registro del servidor** con cuántas ventas informa MercadoLibre, cuántas se
   procesaron, y el recordatorio de que las que quedan afuera dependen del proceso
   *MELI: reintentar facturas que quedaron sin emitir*.
2. **El comportamiento del proceso no cambia**: se documentó la decisión y se agregó la constancia.
   La red de seguridad para las ventas que quedan afuera (y cuya factura falló) es el nuevo reintento
   de facturación de `meli_oerp_accounting`.

**Detalle técnico:** `mercadolibre.orders.orders_query_iterate` — cuando hay `orders_limit`,
`offset_next` sigue en 0 (tope deliberado: paginar ahí invertiría el sentido del campo y haría que un
seller con miles de órdenes recorriera todo su historial en páginas del tamaño del límite en cada
ciclo). Se agrega un `_logger.warning` de truncamiento.

---

## Versión 18.0.26.90 — La devolución automática de ventas canceladas por ML vuelve a funcionar (y deja de llenar el historial de avisos repetidos)
30 jul 2026

**Cambios:**

1. **El problema principal:** cuando MercadoLibre cancelaba una venta que ya se había facturado y despachado, el conector intentaba generar la devolución del remito y **fallaba siempre** con *"Especifique al menos una cantidad diferente a cero"*. En Odoo 16 la ventana de devolución se abría **sin líneas** (el conector la creaba por código y las líneas sólo se completan al abrirla a mano), así que no había nada que devolver. Es decir: **en Odoo 16 la devolución automática nunca funcionó**. Ahora las líneas se completan también por código y la devolución se crea sola.
2. **El proceso automático dejaba de reintentar nunca:** como la devolución fallaba, el proceso volvía a intentarlo **cada 5 minutos, para siempre**, por cada venta cancelada en esa situación. Se agregó el mismo control de "no hay nada que devolver" que ya existía en las otras variantes, así que las entregas sin cantidades reales (típico de las ventas FULL, cuyo stock vive en el depósito de ML) se saltean limpio en vez de reintentarse eternamente.
3. **Se terminó el historial inundado de avisos repetidos:** los avisos *"No se pudo devolver el albarán…"* y *"Cancelación de ML pendiente: factura publicada sin resolver"* se volvían a escribir en el historial de la venta en **cada** reintento. Ahora se escriben **una sola vez**; si la situación cambia (otra factura, otro remito), se vuelve a avisar. *Medido en un cliente AR: 2.047 mensajes repetidos en el historial de dos ventas y 514 errores por día en el registro del servidor.*

Requiere actualizar el módulo (`-u meli_oerp`).

## Versión 18.0.26.88 — El stock vuelve a sincronizarse solo (se arregló una cola que se congelaba)
28 jul 2026

**Cambios:**

1. **El problema:** una publicación podía quedar con el stock de MercadoLibre desactualizado **para siempre**, sin ningún aviso. El conector decide qué publicaciones re-enviar mirando la fecha del último movimiento de stock del producto; esa fecha se tomaba de *cuándo se creó* el movimiento y no de *cuándo cambió el stock*. Resultado: si el stock cambiaba sin crear un movimiento nuevo — validar un remito creado días antes, reservar o liberar mercadería, cancelar una entrega —, el conector no se enteraba. Peor: una vez enviado ese stock una primera vez, la publicación salía de la cola y **ningún proceso automático la volvía a mirar nunca**. Ahora la fecha considera la validación y las modificaciones posteriores del movimiento, y nunca puede "retroceder".
2. **Red de seguridad nueva:** toda publicación cuyo último envío de stock a MercadoLibre supere los **7 días** vuelve a la cola por sí sola, haya habido movimientos o no. Es configurable en la cuenta (*Resincronización de stock*); poner 0 la desactiva. Así, si alguna vez se pierde un aviso, el desfase dura días y no meses.
3. **Los kits (listas de materiales) entran en la cuenta:** un producto tipo kit no tiene movimientos propios — su stock sale de los componentes. Ahora los movimientos de los componentes también reactivan la publicación del kit.
4. **Se detecta cuando MercadoLibre acepta el envío pero no aplica el stock.** Hasta ahora, si ML respondía "OK" y dejaba la cantidad vieja, el conector lo daba por publicado y la publicación quedaba desactualizada en silencio. Ahora se compara la cantidad enviada contra la que responde ML y, si no coinciden, la publicación queda marcada como **"ML aceptó el envío pero NO aplicó el stock"** y se reintenta.
5. **Errores que se perdían:** si fallaba algo al publicar el stock, el error quedaba anotado pero la operación se informaba como exitosa. Ahora el fallo se propaga y la publicación no se marca como actualizada.
6. El diagnóstico de stock ahora **guarda el estado real** que le responde MercadoLibre (activa/pausada). Antes lo consultaba y lo descartaba, así que el estado guardado quedaba viejo por meses y generaba avisos falsos de "publicación pausada con stock" sobre publicaciones que en realidad estaban activas.

*Detectado en una cuenta MX con 3.700 publicaciones: 209 movimientos validados con demora en 60 días quedaban fuera de la sincronización, y publicaciones con la fecha congelada desde hacía semanas.*

Requiere actualizar el módulo (`-u meli_oerp`).

## Versión 18.0.26.87 — El costo de envío ya no se pierde de la orden [Elvimarta #508]
27 jul 2026

**Cambios:** al recalcular el flete, el conector reescribía la línea de envío con el mecanismo de Odoo, que primero **borra** la línea y recién después la vuelve a crear. Si en ese momento la venta no tenía transportista asignado, o la recreación fallaba (compañía incompatible, orden ya facturada, impuestos), el borrado quedaba hecho y la venta se quedaba **sin flete y sin transportista**: el costo de envío no llegaba nunca a la factura, y el error se descartaba en silencio. Ahora, sin transportista válido no se toca la línea (solo se actualiza su precio) y la reescritura va dentro de un punto de guardado, de modo que si algo falla se deshace el borrado y la línea original sobrevive; los fallos quedan registrados en el log con la venta involucrada. *Detectado en un cliente AR: 47 órdenes sin flete en 7 semanas, 20 de ellas facturadas por debajo de lo cobrado al comprador.*
## Versión 18.0.26.86 — Se elimina la foto fantasma que se agregaba en cada publicación
23 jul 2026

**Cambios:**

1. Se corrige un problema por el cual el conector agregaba una **imagen extra inválida** en cada publicación de MercadoLibre (una segunda foto "basura"), lo que en algunos casos impedía activar la publicación. Ahora la imagen de logo sólo se agrega si realmente está configurada.

## Versión 18.0.26.85 — Aviso de mensajes del comprador sin leer en las órdenes de ML [#499 Deco/KPI]
22 jul 2026

**Cambios (backport de 19.0):** contador de mensajes del comprador sin responder (post-venta) en las órdenes ML + filtro "Con mensajes del comprador sin leer" + enlace a la conversación en ML + botón "Refrescar mensajes" en la cuenta + proceso automático cada 10 min.

## Versión 18.0.26.84 — "Traer medidas" completa TODAS las variantes, no solo la primera [#424 Deco/KPI]
21 jul 2026

**Cambios (backport de 19.0):** al traer medidas e impuestos de una publicación (con "Traer medidas" o al importar), los datos ahora se escriben en **todas las variantes** de esa publicación, no solo en la primera.

## Versión 18.0.26.82 — Comprador (nickname/ID) y zona del receiver buscables en el pedido de venta [#404 Deco/KPI]
19 jul 2026

**Cambios:**

1. En el **pedido de venta** (sale.order) ahora se puede **buscar y filtrar** por datos del comprador y del destinatario de MercadoLibre:
   - **Nickname** e **ID** del comprador ML.
   - **Provincia**, **Localidad**, **Barrio** y **Código Postal** del receiver del envío.
   Aparecen en el buscador (filtros) y en la pestaña MercadoLibre del formulario del pedido.
2. El objeto **Envío** (mercadolibre.shipment) ahora guarda además el **Barrio** y el **Municipio** del destinatario, parseados de la dirección que envía MercadoLibre.

Feature genérica, promovida desde el cliente Deco/KPI (cuenta 526). Requiere actualizar el módulo (-u meli_oerp).
## Versión 18.0.26.83 — Savepoints anti-`InFailedSqlTransaction` al importar categorías y productos [#410 SOLSUN]
20 jul 2026

**Cambios:**

1. La importación de categorías y de productos ya no puede dejar la transacción de base de datos
   "abortada" cuando falla un paso frágil (carga de atributos de categoría, filtros de búsqueda o
   asignación de categoría a un ítem): cada paso queda **aislado** con un punto de guardado
   (savepoint), así un fallo puntual **no interrumpe el resto de la sincronización** con el error en
   cascada `InFailedSqlTransaction`.
2. Cierra además la **causa raíz** del error de clave foránea de categoría (`meli_category`) que
   aparecía al importar (#410): la categoría recién creada ya no se pierde en un rollback silencioso.

## Versión 18.0.26.80 — Dimensiones e impuestos del producto: import + publish [#424/#474 Deco/KPI]
## Versión 18.0.26.82 — El diagnóstico de stock reactiva de forma EXPLÍCITA las publicaciones pausadas con stock
17 jul 2026

**Cambios:**

1. Cuando el diagnóstico de stock (la red de seguridad que corre al terminar el cron de stock) detecta —consultando el estado **en vivo** a MercadoLibre— una publicación **pausada** que **sí tiene stock** en Odoo, ahora la **reactiva de forma explícita** (la pone "activa") además de reenviarle el stock.
2. Antes se dependía de un estado guardado localmente que a veces quedaba **desactualizado** (Odoo la creía "activa" cuando MercadoLibre ya la había pausado por falta de stock): en ese caso el stock se reenviaba pero la publicación **seguía pausada**. Ahora, al confirmar el estado real contra MercadoLibre, se garantiza que vuelva a quedar activa.
3. Sigue respetando el **bloqueo manual** de stock (productos marcados como "no actualizar stock" no se tocan) y es **idempotente**: si la publicación ya estaba activa, no genera ningún cambio.

## Versión %s.%s — Dimensiones e impuestos del producto: import + publish [#424/#474 Deco/KPI]
16 jul 2026

**Cambios (backport de 19.0):**

1. Nuevos campos en el producto (plantilla y variante): **Ancho/Alto/Largo del producto** (número + unidad) e **IVA/Impuesto interno**, que se completan al importar desde la ficha técnica de MercadoLibre.
2. Al **publicar**, esos mismos datos se envían a MercadoLibre como los atributos correspondientes (WIDTH/HEIGHT/LENGTH, VALUE_ADDED_TAX, IMPORT_DUTY). Enviar los impuestos —obligatorios— evita el error de publicación por atributo faltante.

## Versión 18.0.26.79 — "Traer medidas" ahora avisa qué hizo (antes parecía no hacer nada) [#485 Deco/KPI]
15 jul 2026

**Cambios:**

1. La acción **"Traer medidas"** (botón del producto y acción masiva desde la vista Lista) ahora **muestra un aviso en pantalla al terminar**, con el resultado: cuántos productos se actualizaron, cuántos se omitieron por no tener publicación vinculada, y cuántos no se pudieron leer de MercadoLibre. Antes terminaba en silencio: el proceso corría varios minutos sobre miles de productos y no informaba nada, así que desde la pantalla era **indistinguible de que no hiciera nada**.
2. Se corrigió la **acción masiva de la vista Lista**, que además descartaba el resultado: aunque el proceso corriera bien, nunca llegaba ningún aviso al usuario.
3. Si no hay ninguna cuenta de MercadoLibre conectada, o si ninguno de los productos seleccionados está vinculado a una publicación, ahora lo dice explícitamente en vez de terminar en silencio.

**Nota:** "Traer medidas" trae las medidas **del paquete de envío** (Mercado Envíos: alto/ancho/largo/peso), marca, modelo y género. No trae medidas propias del producto (por ejemplo el ancho y el largo de una cortina).


## Versión 18.0.26.73 — Errores de publicación: se muestra el NOMBRE del atributo faltante [#521 Koreautos]
11 jul 2026

**Cambios:**

1. Cuando MercadoLibre rechaza una publicación por atributos faltantes, el mensaje ahora
   muestra el **nombre real en español** del atributo además de su código técnico. Antes se
   veía "atributo obligatorio 'PART_NUMBER'"; ahora "atributo obligatorio Número de pieza
   [PART_NUMBER]". Si faltan varios (ej. Marca y Tipo de vehículo) se listan todos con su
   nombre. El nombre sale del catálogo de atributos de MercadoLibre ya importado en el sistema.

---

## Versión 18.0.26.72 — "Sugerir Categoría" mucho más rápido [#532]
10 jul 2026

**Cambios:**

1. El botón **"Sugerir Categoría"** (pestaña MercadoLibre del producto) ahora responde en 1-2s
   en vez de ~10s. Antes, al sugerir, se importaba cada categoría candidata con TODOS sus
   atributos y su árbol completo (decenas de llamadas a la API de MercadoLibre). Ahora la
   sugerencia trae sólo lo necesario para elegir (identificador + nombre) de las 3 primeras
   opciones; si la categoría ya existe en el sistema, no vuelve a consultar a ML.
2. Los **atributos completos** de la categoría se cargan al **SELECCIONARLA** (no al sugerir),
   por lo que la publicación sigue validando y enviando todo igual que antes (el pre-flight de
   atributos obligatorios no cambia).


## Versión 18.0.26.71 — Errores al publicar: ahora legibles, en español y accionables [#532]
10 jul 2026

**Cambios:**

1. Cuando MercadoLibre rechaza una publicación, el aviso que ve el usuario ahora traduce a
   **español claro y accionable** varios errores que antes salían crudos en inglés:
   - "attributes are required" / build-title → *"Faltan atributos obligatorios de la categoría.
     Completá la ficha técnica del producto (marca, modelo, código universal, etc.)…"*.
   - `[family_name]` faltante → *"Falta el Nombre de la familia (Family Name)…"*.
   - GTIN/EAN requerido o faltante → *"Debe definir el código de barras (GTIN/EAN)…"*.
   - SKU del vendedor, categoría inválida/requerida, y otras propiedades del catálogo.
2. Se mejoró la **presentación**: cuando el error llega como un único mensaje (no como lista de
   causas) —el caso típico de build-title— ahora se muestra con el mismo recuadro estilado
   (rojo si bloquea la publicación, amarillo si es advertencia), con ícono y un título claro,
   igual que la lista de causas. Antes ese caso se veía pobre y en amarillo fijo.
3. Comportamiento **defensivo**: si un mensaje no coincide con ningún patrón conocido, se
   conserva el texto original de MercadoLibre (nunca se pierde información).


## Versión 18.0.26.70 — Cancelaciones de días anteriores: el barrido ahora cubre TODA la ventana [#475]
10 jul 2026

**Cambios:**

1. El barrido que detecta y cancela solas las ventas que MercadoLibre canceló días atrás
   (sin abrir el pedido) ahora se concentra en las órdenes **en tránsito / no entregadas**,
   que son las únicas que un comprador puede cancelar. Las ya **entregadas** se excluyen
   (no son cancelables por esa vía), lo que reduce muchísimo el volumen a revisar y permite
   que el barrido cubra **toda la ventana de días** configurada, en lugar de solo un puñado
   de las más recientes (que el proceso normal ya cubría).
2. El barrido ahora recorre primero las órdenes **más viejas** de la ventana — que son
   justamente las de mayor riesgo de haber sido canceladas sin que Odoo se enterara — y deja
   para el final las más nuevas (ya cubiertas por el proceso normal).
3. Se ampliaron los valores por defecto de la ventana (15 días) y del tope por ciclo (500);
   en la práctica se ajustan por configuración según el volumen de cada cuenta.


## Versión 18.0.26.69 — "Actualizar Título": empujar solo el título de la publicación a Mercado Libre
10 jul 2026

**Cambios:**

1. **Nueva opción "Actualizar Título" en el wizard de Publicar.** Al publicar/actualizar productos en
   Mercado Libre ahora hay una casilla **Actualizar Título** (junto a Actualizar Stock / Actualizar
   Precio). Marcada, empuja **solo el título** de la/s publicación/es (`PUT /items/{id}` con
   `{ "title": ... }`), sin re-publicar el producto completo. Disponible en el wizard de producto y
   en el de plantilla. El título enviado sale del campo **ML Title** (`meli_title`) del producto; si
   está vacío se usa el nombre del producto.
2. **Reporte de error en pantalla.** Si Mercado Libre rechaza el cambio de título (p. ej. título
   > 60 caracteres, publicación con catálogo/moderación o no modificable), el wizard muestra el
   detalle del error devuelto por ML en un aviso, en lugar de fallar en silencio.

> Motivado por el cliente RPM Motos (#532), que necesitaba actualizar títulos de publicaciones desde
> Odoo. El título es un dato a nivel item (no por variación): el PUT se hace siempre contra el item padre.

## Versión 18.0.26.68 — La fecha de la orden refleja la fecha real de MercadoLibre + cancelación explícita al re-chequear estado
9 jul 2026

**Cambios:**

1. **BUG-009 — Fecha de la orden = fecha real de MercadoLibre.** Al crear/actualizar la orden de
   venta desde una orden de MercadoLibre, la **Fecha de la orden** (`date_order`) ahora toma la
   fecha de cierre de la operación en ML (o la fecha de creación como respaldo), en lugar del
   momento en que Odoo importó la orden. Las ventas dejan de "entrar con delay" con una fecha que
   no coincide con la de MercadoLibre.
2. **BUG-007 — Cancelación explícita al re-chequear estado.** El re-chequeo puntual de estado de un
   pedido (`update_order_status`), cuando MercadoLibre reporta la orden como **cancelada**, ahora
   marca la orden de venta como cancelada y dispara la cancelación con detalle (albaranes/facturas)
   en lugar de reconfirmarla. Antes reconfirmaba de forma incondicional y las sub-órdenes de un pack
   podían quedar sin cancelar.

> Corrige una regresión de sincronización: ambos arreglos vivían solo en un cliente (Dannok) y no
> estaban en el código base; ahora quedan en el source para las 4 versiones (16/17/18/19).

## Versión 18.0.26.66 — Surtido multi-almacén: se captura el depósito de origen de MercadoLibre
8 jul 2026

**Cambios:**

1. Cada línea de la orden de MercadoLibre ahora guarda el **depósito logístico de origen** que ML
   asigna al surtir (el nodo de red y la tienda que ML manda en `Item.stock` de la orden), en dos
   campos nuevos de la línea de orden: **"ML Stock Node ID"** y **"ML Stock Store ID"**. Es la base
   del **surtido multi-almacén**: permite rutear la venta al almacén/ubicación de Odoo que
   corresponde al depósito desde el que ML surte esa línea (la resolución vive en el módulo Stock,
   ver meli_oerp_stock). Sin mapeo cargado el comportamiento es idéntico al anterior (inerte).

## Versión 18.0.26.65 — Re-sync de cancelaciones ahora soporta multi-cuenta [#475]
8 jul 2026

**Cambios:**

1. El barrido que re-consulta a MercadoLibre el estado de los pedidos abiertos de días
   anteriores (para cancelarlos solos sin abrirlos uno por uno — ver 26.62) ahora puede
   trabajar **por cuenta de MercadoLibre**. El método `orders_resync_status` acepta un
   parámetro opcional de cuenta: cuando se le indica, limita el barrido a los pedidos de
   esa cuenta y usa la compañía de su configuración. Sin ese parámetro, el comportamiento
   es idéntico al anterior (mono-cuenta). Esto habilita que en instalaciones con varias
   cuentas/tiendas de MercadoLibre en un mismo Odoo, TODAS las cuentas queden cubiertas
   (el dispatcher vive en el módulo Multi-cuenta).


## Versión 18.0.26.63 — Medidas del paquete: se corrigen valores viejos equivocados al traer de MercadoLibre [#424]
8 jul 2026

**Cambios:**

1. Al importar/actualizar un producto desde MercadoLibre (y con la acción **"Traer medidas"**), las **dimensiones del paquete del vendedor** (Alto/Ancho/Largo/Peso del paquete — Mercado Envíos) ahora se **corrigen con el valor de MercadoLibre**, que es la fuente autoritativa del paquete. Antes, si un proceso viejo había dejado en esos campos la medida del *producto* en lugar de la del *paquete* (por ejemplo "100 cm", el ancho del producto, en vez de "10 cm", el del paquete), ese valor viejo equivocado se conservaba. Ahora MercadoLibre lo pisa.
2. Si MercadoLibre no informa la medida del paquete, no se borra lo cargado (no se pisa con vacío). Marca/Modelo/Género siguen respetando la carga manual (sólo se completan si están vacíos).


## Versión 18.0.26.62 — Cancelaciones de MercadoLibre que no se reflejaban solas en Odoo [#475]
8 jul 2026

**Cambios:**

1. **Las cancelaciones (y cambios de estado) de pedidos hechas en MercadoLibre ahora se reflejan solas en Odoo, aunque el pedido sea más viejo que las últimas ~50 órdenes.** Antes, el cron horario de importación sólo repasaba las órdenes más nuevas por fecha de creación; si un pedido de días atrás se cancelaba en ML, la cancelación no bajaba a Odoo hasta abrir la orden a mano. Ahora un cron dedicado ("Cron Meli Orders Status Resync", cada 30 min) re-consulta los pedidos abiertos recientes y refleja la cancelación automáticamente (con su devolución/NC según la política contable ya configurada).

2. Nuevos parámetros por compañía (Configuración ML → Automatización ML a Odoo): activar/desactivar el re-sync de estado, ventana en días hacia atrás (default 7) y tope de pedidos por ciclo (default 100) para acotar el uso de la API.


## Versión 18.0.26.61 — Stock multiwarehouse: se corrige un caso que impedía publicar stock [#425]
5 jul 2026

**Cambios:**

1. Se corrigió un error por el cual, en publicaciones con variaciones, el identificador de "producto de
   usuario" (user_product_id) se guardaba con un formato inválido y la actualización de stock por
   user-products no llegaba a intentarse. Ahora se guarda correctamente cuando es inequívoco.


## Versión 18.0.26.60 — backfill "Traer medidas": resolución de cuentas overridable (multi-cuenta real) [#424 Deco/KPI]
3 jul 2026

**Cambios:**

1. **El relleno de medidas ("Traer medidas") ahora funciona también en instalaciones con varias cuentas de
   MercadoLibre.** La resolución de "de qué cuenta leer cada publicación" se hizo **extensible**: la versión
   base sigue funcionando con una cuenta por compañía, y el módulo multi-cuenta (meli_oerp_multiple) la
   completa para recorrer las cuentas reales. Sin este cambio, en instalaciones multi-cuenta el relleno no
   encontraba credenciales y no completaba nada.


## Versión 18.0.26.59 — fix del backfill "Traer medidas": corrige el error al ejecutarlo y soporta multi-cuenta [#424 Deco/KPI]
3 jul 2026

**Cambios:**

1. **El botón "Traer medidas" / acción de lista ya no da error y funciona con varias cuentas de MercadoLibre.**
   La acción de relleno (agregada en 26.58) fallaba al ejecutarse y, en cuentas con varios vendedores de ML
   en la misma base (p. ej. 3 cuentas), intentaba leer cada publicación con el token de una sola cuenta →
   error de permisos (403). Ahora cada publicación se lee con el token de **la cuenta que realmente la
   posee** (se agrupan por cuenta para no repetir conexiones), y se completa correctamente. Sin cambios en
   el mapeo de campos (que ya estaba OK).


## Versión 18.0.26.57 — el IMPORT ML→Odoo trae las medidas del paquete y demás campos de la pestaña "MELI Plantilla" [#424 Deco/KPI]
3 jul 2026

**Cambios:**

1. **Al importar un producto desde MercadoLibre ya se completan los campos de la pestaña "MercadoLibre / Plantilla".**
   Antes, al traer un item de ML, la sección **"Dimensiones del paquete (Vendedor – Mercado Envíos)"**
   (Alto/Ancho/Largo/Peso del paquete) y los campos **Marca**, **Modelo** y **Género** quedaban vacíos —
   había que cargarlos a mano para poder **re-publicar** (Mercado Envíos exige las medidas del paquete).
   Ahora el import lee esos datos del propio item de ML y los rellena automáticamente. Si ML no informa un
   dato, **no se pisa** lo que hayas cargado a mano (es idempotente).
2. **Nuevo botón "Traer medidas" y acción masiva** para los productos **ya importados** sin estos datos:
   en la ficha del producto (pestaña MELI Plantilla) y como acción sobre la lista de productos, relee el
   item de ML de cada producto con publicación y completa los campos faltantes. Procesa de a lotes de forma
   segura: si un producto falla, el resto continúa.


## Versión 18.0.26.56 — no rotar el token de MercadoLibre en bases de prueba (neutralizadas)
1 jul 2026

**Cambios:**

1. **Las copias de prueba (staging/duplicados en Odoo.sh) ya no desconectan a producción.** Al duplicar
   la base para un entorno de test, Odoo la marca como *neutralizada*. Hasta ahora el conector seguía
   intentando **renovar el token** de MercadoLibre desde esa copia; como el token de renovación es rotativo
   (un solo uso), cada renovación desde el test **invalidaba la sesión de producción** (y viceversa),
   causando cortes intermitentes de conexión (401). Ahora una base neutralizada **nunca renueva el token**:
   el entorno de prueba sigue leyendo con el token vigente hasta que expira y luego queda desconectado
   (esperado en test), sin afectar a producción. _(Producción sin cambios de comportamiento.)_

## Versión 26.55 — cupón ML: respeta la preferencia de facturación (modo de cupón configurable) [#433]
30 jun 2026

**Cambios:**

1. **El cupón de MercadoLibre vuelve a respetar la configuración del cliente.** Una corrección previa
   (#399) forzaba el descuento del cupón sobre el producto cuando el comprador pagaba el envío completo,
   incluso con la opción de facturar-con-descuento **desactivada** — pisando la preferencia del vendedor
   (regresión #433). Ahora el tratamiento del cupón depende **solo** del modo declarado en la cuenta.

2. **Modo de facturación del cupón (tri-estado).** La antigua casilla pasa a un selector con tres modos:
   - **Precio pleno** (por defecto, equivale a la casilla desactivada): la factura se emite por el precio
     completo. Correcto cuando MercadoLibre reembolsa el cupón al vendedor (el ingreso gravado es el precio
     pleno). *Ni el producto ni el envío llevan el descuento del cupón.*
   - **Descuento en producto** (equivale a la casilla activada): el cupón se refleja como % de descuento
     sobre las líneas de producto.
   - **Línea de descuento separada** (opcional, avanzado): el cupón se imputa como línea(s) de descuento
     aparte, una por grupo de impuesto, sin tocar producto ni envío. *Requiere validación fiscal previa.*

   En todos los modos el total facturado sigue cuadrando con lo que corresponde cobrar. La migración deja a
   cada cuenta en el modo equivalente a su configuración anterior (desactivada → Precio pleno; activada →
   Descuento en producto).

---

## Versión 26.54 — alta automática de productos inexistentes al importar órdenes (sin frenar por permisos)
30 jun 2026

**Cambios:**

1. **Productos nuevos al importar una orden:** cuando llega una orden de MercadoLibre cuyo producto aún no
   existe en Odoo y la cuenta tiene activada *"Crear producto desde la orden"*, el sistema lo da de alta
   automáticamente. Si el cron operaba a nombre del *Vendedor ML* (sin permiso para crear productos), esa
   alta fallaba con un error de acceso y la orden quedaba sin importar. Ahora la creación y el vínculo del
   producto corren con **privilegios de sistema** (es parte de la integración automática), de modo que la
   orden se importa completa. Con la opción **desactivada** el comportamiento no cambia: el producto no se
   crea y la incidencia se registra en el log sin abortar el resto de la importación.

---

## Versión 26.46
15 jun 2026

**Cambios:**

1. **Host API ML de rescate (reverse proxy):** Nuevo campo de configuración (solo administrador técnico) **"Host API ML (rescate)"** que permite rutear las llamadas a MercadoLibre — y el OAuth — por un reverse proxy externo cuando la IP del servidor está bloqueada por ML. Vacío = directo a `api.mercadolibre.com` (comportamiento por defecto, sin cambios). Pensado para incidentes de IP bloqueada.

---

## Versión 26.41
11 jun 2026

**Cambios:**

1. **Devoluciones — Sin duplicar al cancelar:** Corregido el chequeo de devoluciones ya existentes (busca por `origin_returned_move_id` sobre los movimientos del picking, no al revés) y eliminada una doble llamada interna en la cancelación, que generaban pickings de devolución (IN) duplicados por cada ciclo de cron.

2. **AFIP — Códigos de responsabilidad ampliados:** El mapeo de tipo de contribuyente de ML reconoce más variantes (`RESPONSABLE INSCRIPTO`, `IVA EXENTO`, `EXENTO`, `SUJETO EXENTO`).

3. **Envíos — Línea de envío con costo en factura:** Cuando el envío tiene costo real, se restaura `qty_to_invoice` en la línea para que aparezca en la factura (el conector factura al pago, no a la entrega).

---

## Versión 26.40
10 jun 2026

**Cambios:**

1. **Envíos — Flete del comprador en órdenes pack/ME2:** En ventas tipo pack (varios ítems en un carrito), el costo de envío a cargo del comprador no viene en el pago (`payment.shipping_amount=0`) ni en la orden — vive en el envío (`/shipments/{id}/costs → receiver.cost`). Ahora el conector lo captura (`mercadolibre.shipment.shipping_receiver_cost`) y lo usa como precio de la línea de envío cuando el pago no lo trae, de modo que la factura cierra con lo que pagó el comprador (producto + envío).

---

## Versión 26.39
10 jun 2026

**Cambios (tanda fixes meli jun-2026):**

1. **Mapeo de transportistas — respeta el producto del carrier:** La línea de envío del pedido ahora usa el producto del transportista mapeado en su tabla de mapeo (antes lo pisaba con un servicio de envío autogenerado). `shipment.py _update_sale_order_shipping_info`.
2. **Etiqueta de envío — modos PDF / ZPL (zip) / ZPL (txt):** Nuevo modo `zpl_txt` que extrae el contenido ZPL del zip que entrega ML y lo guarda como `.zpl` plano (listo para impresora). Además **fix del nombre de descarga**: los binarios de etiqueta ahora llevan `filename=`, así la descarga muestra `Shipment_<id>.pdf/.zpl` en vez del tamaño (`"1.10 Kb"`).
3. **Equipo / vendedor:** `meli_fix_team` ya no resetea el equipo ni el vendedor cuando fueron seteados a mano; asigna `seller_team` aunque la cuenta no tenga compañía (guard company-less).
4. **Posición fiscal configurable:** El sistema respeta el flag `mercadolibre_set_fiscal_position` (default True). En False deja en blanco la posición fiscal de la venta. `orders.py`.
5. **Fechas placeholder de ML descartadas:** `ml_datetime` descarta las fechas placeholder de ML (año < 1970) que rompían el `write` del envío con `ValueError '1-01-01 00:00:00'`. `versions.py`.
6. **Costo de envío en la primera importación:** `_ensure_payment_shipping_amounts` completa el `shipping_amount` del pago antes de calcular la línea de envío, evitando que el envío quede en 0 en la primera importación de la orden. `orders.py`.
7. **Fechas del envío desde `shipping_option`:** Se incorporan buffering_date, schedule_limit, pay_before, pickup_promise (from/to) y desired_promised_delivery a la ficha del envío.

---

## Versión 26.29
2026-05-13

**Cambios:**

1. **Stock — Priorización por movimiento de stock:** Cuando ocurre un movimiento de stock para un producto publicado en ML, `meli_update_boms()` ahora resetea `meli_stock_update = NULL` vía SQL directo. El cron ordena por `meli_stock_update ASC NULLS FIRST` — con NULL, el producto sube al frente del queue en el primer ciclo siguiente (5-10 min). Antes, un producto synced con qty=0 quedaba al fondo de la cola y podía tardar 30+ minutos en reactivarse.

2. **Stock — `meli_stock_diagnostic()` como red de seguridad:** Nueva función que corre al final de cada ciclo de `meli_update_remote_stock`. Detecta y corrige automáticamente:
   - Items `status=paused` en ML con `virtual_available > 0` → reactiva vía `product_post_stock()`
   - Items `status=active` con `available_quantity=0` pero Odoo tiene stock → push corrección
   - `meli_available_quantity` stale cuando ML tiene qty>0 → sincroniza desde ML (SQL directo)
   - Drift de cantidades (Odoo ≠ ML) → log WARNING `MELI_STOCK_DIAG`

3. **Stock — Skip fulfillment en cron:** Productos con `meli_shipping_logistic_type='fulfillment'` ya no generan llamadas a ML API innecesarias en el cron de stock (ML no permite modificar stock de almacenes fulfillment vía API). El cron ahora hace `continue` directamente con `meli_stock_error="fulfillment"`.

4. **Órdenes — Fix `seller_discount` sobreestimado con cupón:** `amounts.seller` del endpoint `/orders/{id}/discounts` contiene el descuento total de precio de lista (precio original − precio de venta), no la contribución real del vendedor al cupón. Para evitar que `meli_amount_to_invoice` devuelva un valor menor al correcto, el descuento del vendedor se capea al `coupon_amount` cuando `(paid - seller_discount) < amount_total`.

5. **Webhooks ML — CSRF desactivado en `/meli_notify`:** Los endpoints de webhook de ML (`/meli_notify`, `/meli_notify/<login_id>`) ahora tienen `csrf=False` en el decorator. Sin este flag, Odoo rechazaba los POST de ML con 400 "No CSRF validation token provided".

6. **Billing info — Migración a API v2:** El endpoint legacy `/orders/{order_id}/billing_info` fue deprecado por ML en Q1 2026. Migrado al nuevo endpoint `/orders/billing-info/{SITE_ID}/{BILLING_INFO_ID}` con header `x-version: 2`. Incluye normalizador de formato para el nuevo schema anidado (antes UPPERCASE flat, ahora `identification.type`, `name`, `address.street_name`).

7. **Compatibilidad Odoo 19 — `_sql_constraints` obsoletos eliminados:** 23 warnings de startup eliminados. Odoo 19 emite `DeprecationWarning` por cada clase con `_sql_constraints`. Todos los modelos ya tenían `UniqueIndex`/`Constraint` como atributos de clase — el atributo era redundante.

---

## Versión 26.28
2026-05-08

**Cambios:**

1. **Cupón ML — control de descuento en factura:** El campo `coupon_amount` de MercadoLibre es un costo que ML financia al comprador — el vendedor cobra el precio completo. La lógica anterior aplicaba ese monto como descuento en las líneas del SO siempre, y calculaba el porcentaje sobre el precio base sin IVA (incorrecto). Cambios:
   - Nuevo campo de configuración `meli_coupon_discount_on_invoice` (Boolean, default=False):
     - **Desactivado (default):** factura por precio de venta completo. Si hubo descuentos incorrectos previos, se limpian automáticamente al reimportar la orden.
     - **Activado:** aplica el cupón como descuento porcentual usando el precio bruto **con IVA** como denominador (corrección del bug de cálculo).

2. **Reparar entrega — notificación de resultado (UX):** El método `meli_repair_missing_pickings()` ahora retorna una notificación Odoo con el resultado (`success` si reparó, `warning` si no encontró movimientos huérfanos).

3. **Advertencias ML — renderizado de causas anidadas:** Los errores de la API ML que devuelven `causes` como lista ahora se renderizan como alertas HTML individuales en el chatter, mostrando el detalle de cada causa aunque el mensaje principal sea un string simple.

4. **Compatibilidad Odoo 19 — `qty_done` → `quantity`:** En Odoo 19 el campo `qty_done` de `stock.move.line` fue renombrado a `quantity`. La detección ahora es automática via `hasattr`, sin hardcodear el nombre del campo.

5. **Compatibilidad Odoo 19 — view_mode f-string:** Fix en `cron_execution.py`: la variable `view_mode_tree` no se expandía en el string de la acción de ventana de CRONs.

---

## Versión 26.27
2026-05-07

**Cambios:**

1. **Protección de billing child en `_commercial_sync_from_company`:** Los contactos hijos de tipo `invoice` (billing child) cuyo padre tiene órdenes ML (`meli_buyer` o `meli_order_id`) ahora están protegidos de la sincronización fiscal automática de Odoo. Sin esta protección, Odoo sobreescribía los datos fiscales del hijo con los del padre comercial, eliminando el CUIT y tipo de responsabilidad AFIP.

2. **Propagación de `partner_invoice_id` en sub-órdenes pack:** Al confirmar una orden con sub-órdenes (packs ML), si el billing child resuelto es diferente del partner padre del buyer, se propaga `partner_invoice_id` a todas las sub-órdenes para que facturen al mismo billing child.

3. **Context flags en `_assign_picking()`:** Al llamar `_assign_picking()` durante la confirmación de la orden, se activan los flags `tracking_disable=True`, `mail_notrack=True` y `meli_skip_stock_update=True` para evitar triggers innecesarios de notificaciones y actualizaciones de stock en cada asignación individual.

---

## Versión 26.26
2026-05-05

**Cambios:**

1. **Descuento de vendedor con cupones (fix):** Cuando ML reporta un `seller_discount` grande (precio de lista vs. precio pagado) y hay un cupón, el descuento se capea al monto del cupón solo si la diferencia produciría un monto por debajo del total del SO. Resuelve el error "amount doesn't match" en órdenes con descuentos de lista + cupón.

2. **Reparación de pickings huérfanos:** Nuevo método `meli_repair_missing_pickings()`. Detecta stock moves en órdenes confirmadas sin picking asignado y los asigna a un picking existente (o crea uno). Se llama automáticamente si `confirm_ml()` produce una orden sin picking. También disponible como acción en el wizard de operaciones.

3. **API billing_info v2:** Migración al endpoint `/orders/billing-info/{SITE_ID}/{BILLING_INFO_ID}` con `x-version: 2`. La respuesta v2 se normaliza al formato legacy (claves UPPERCASE) para transparencia. Fallback automático al endpoint viejo.

4. **CSRF webhooks (fix crítico):** Los endpoints `/meli_notify` ahora tienen `csrf=False`. Sin este fix todas las notificaciones ML eran rechazadas con HTTP 400.

---

## Versión 16.0.26.25
2026-05-02 · `[16.0.shoppy]`

**Cambios:**

1. **Nombre de venta con info de envío:** El nombre del pedido de venta ahora muestra el número de seguimiento o ID de envío junto al número de orden ML, facilitando la identificación rápida.

2. **Tabla de mapeo de transportistas:** Nueva pantalla en MercadoLibre > Mapeo de Transportistas donde se pueden asignar los métodos de envío de ML a transportistas existentes en Odoo, evitando la creación de duplicados.

3. **Descuentos de cupón aplicados correctamente:** Los cupones y descuentos de MercadoLibre ahora se reflejan como descuento porcentual en las líneas del pedido de venta, asegurando que la factura refleje el monto real pagado por el cliente.

4. **Fechas de envío detalladas:** Se incorporaron las fechas reales de cada etapa del envío (preparación, despacho, entrega, etc.) además de las fechas estimadas, visibles en la ficha del envío.

5. **Etiqueta de envío visible en albarán:** La etiqueta PDF y su vista previa ahora se muestran directamente en el albarán (stock.picking).

6. **Nombre de impresora en configuración:** Se puede indicar el nombre de la impresora destino para etiquetas ZPL en la configuración de la cuenta ML.

---

## Versión 19.0.26.22
2026-04-30 · `[19.0.tecnolosys]`

**Cambios:**

1. **Publicación de productos:** Permalink API ahora incluye access_token para acceso directo desde el backend de Odoo.

---
