# meli_oerp - Migrations

> Registro de migraciones de datos, campos y esquemas.

---

### 18.0.26.674 — post-migrate (22-dic-2026, cancelaciones con pendientes)
- Recalcula `sale.order.meli_cancel_followup` en las ventas con `meli_status = 'cancelled'`: cambiar el compute de un campo guardado no
  toca las filas existentes. Escribe por SQL sólo las que cambian; idempotente; un error en una venta se registra y sigue.
  Rollback por código: el valor queda, inocuo.

---

### 18.0.26.673 — `pre-migrate.py`: `mercadolibre_shipment.meli_sku` por SQL (22-dic-2026)
- Crea y llena la columna ANTES de cargar el modelo ⇒ Odoo no calcula el campo fila por fila. Medido en 18.0 con 300.000 envíos:
  5–8 s. Idempotente (sólo vacíos). También crea la columna en `mercadolibre_bind_shipment`, sin llenarla.
- `meli_label_downloaded_date` / `meli_label_opened_date` nacen vacías: para lo ya existente manda el estado de ML.
- Rollback por código: columnas huérfanas, inocuas.

---

### 18.0.26.672 — sin script de migración (22-dic-2026, seguimiento de cancelaciones ML)
- Campo nuevo `sale.order.meli_cancel_followup` (Boolean, stored, index, compute): el `-u` crea la columna y la CALCULA sobre
  todas las ventas (cortocircuito: no canceladas en ML ⇒ False sin leer albaranes). En bases grandes medir el tiempo del `-u`.
  Rollback por código: columna huérfana, inocua.
- `models/stock_picking_keep_returns.py` (override de `stock.picking.action_cancel` sólo con el contexto
  `meli_keep_pending_returns`): sin datos. Las devoluciones ya canceladas por la cascada antes de 26.672 NO se reabren.

---

### 18.0.26.671 — post-migrate (21-dic-2026, pedido de un cliente: cliente fiscal / referencia «0,0»)
- Campo nuevo `res.company.mercadolibre_order_partner_fiscal` (Boolean, default False): el `-u` lo crea apagado ⇒ nada cambia
  hasta que alguien lo prende. Rollback por código: campo huérfano, inocuo.
- `migrations/18.0.26.671/post-migrate.py` (sólo contactos `type=delivery` hijos de un perfil ML con `meli_buyer_id`):
  (1) recalcula el nombre completo guardado de las entregas que se llaman igual que el perfil («X, X» ⇒ «X»); el `name` no se toca;
  (2) limpia el relleno «0,0 / Referencia: 0,0» de `street2` con `address_lock.clean_address_comment`, **salvo** direcciones
  editadas a mano (huella K03 distinta) y re-registra la huella si la tenía. Idempotente, sin llamadas a ML, loguea cantidades.
  Probado en `meli_26671` `TestEntregaNombreYReferencia.test_4_migracion`.

### 18.0.26.352 — sin script de migración (2-nov-2026, 462 C datos automáticos)
- Campo nuevo `mercadolibre_manufacturer_source` (selection, default `supplier`) en res.company: el ORM crea la columna y completa las filas existentes con el default. Rollback por código: el campo queda huérfano en la base, inocuo.

### 18.0.26.282 — sin script de migración (20-oct-2026, #513 direcciones manuales)
- Campos nuevos, vacíos tras el `-u`: `sale.order.meli_partner_invoice_auto_id`, `sale.order.meli_partner_shipping_auto_id`
  (Many2one res.partner, copy=False, ondelete set null) y `res.partner.meli_address_sync_hash` (Char). Sin backfill: los
  pedidos viejos usan la regla de legado (sólo el valor por defecto se considera del conector) y adoptan el registro en la
  primera sincronización en que coinciden con ML.
### 18.0.26.221 — sin script de migración (13-oct-2026, #638 motivos)
- Campo nuevo `sale.order.meli_cancel_return_skipped` (Boolean, index, default False): lo crea el `-u`. **No se
  rellena hacia atrás**: las ventas canceladas sin devolución antes de 26.221 no quedan marcadas.
- Parámetro `meli_oerp.cancel_return_reasons` = `buyer_cancel_express,fraud` en `data/parameters_data.xml`
  (`noupdate=1`): se crea en el `-u` si no existe; si el cliente lo cambió, se respeta. Verificado en 19 borrando
  param + xmlid y corriendo `-u meli_oerp`.
### 18.0.26.171 — sin script (1-oct-2026, 431 E1-E4)
Campos nuevos: `mercadolibre_cancel_auto_from` (Datetime, vacío) en `res.company` (y gemelo en `mercadolibre.configuration`,
meli_oerp_multiple); `sale.order.meli_cancel_date` (Datetime) y `sale.order.meli_cancel_held` (Boolean). El ORM crea las
columnas vacías ⇒ comportamiento idéntico al anterior hasta cargar la fecha de corte. Sin backfill: para las ventas viejas la
fecha de cancelación se lee del texto de `meli_status_detail`.

### 18.0.26.170 — sin script (30-sep-2026, #645)
`mercadolibre_order_confirm_no_stock_mode` (Selection, default `confirm`) en `res.company` (meli_oerp) y en
`mercadolibre.configuration` (meli_oerp_multiple). El ORM crea la columna con el default ⇒ comportamiento idéntico al anterior.
## 5 oct 2026 — `sale.order.meli_handling_limit` almacenado (v18.0.26.188) [#431]

- El related `meli_shipment.estimated_handling_limit` pasa a `store=True, index=True`.
- `migrations/18.0.26.188/pre-migrate.py`: crea la columna (`ADD COLUMN IF NOT EXISTS`) y la llena por SQL desde
  `mercadolibre_shipment` **antes** de cargar el modelo ⇒ Odoo no recomputa pedido por pedido.
- Los envíos viejos siguen sin fecha hasta que se re-sincronicen (sólo se consulta `/sla` para envíos por despachar).


### 18.0.26.164 — `migrations/18.0.26.164/post-migrate.py` (29-sep-2026, ola de cancelaciones integrada)
La siembra OLA3 (antes `18.0.26.149` → `18.0.26.162`) se renombra otra vez a **`18.0.26.164`**, el build de la ola integrada
(cancel-v2 26.162 + #585 26.163). Odoo corre las carpetas con `instalada < carpeta <= nueva`: con 26.164 corre desde una base
en 26.159 (origin) **y** desde una que ya haya quedado en 26.162/26.163 por un ensayo de las ramas sueltas. Idempotente.
#585 (26.163) no trae migración: sólo métodos y una `ir.actions.server` (la crea el `-u`).

### 18.0.26.162 — `migrations/18.0.26.162/post-migrate.py` (29-sep-2026)
Es la siembra OLA3 de `meli_cancel_reason_code` que estaba en `18.0.26.149`, **renombrada**: origin/18.0 ya estaba en 26.159, así que
una base en 26.150–26.159 nunca habría corrido una carpeta 26.149. Idempotente (sólo escribe filas vacías). Campos nuevos de 26.162
(`mercadolibre_cancel_mode`, `meli_cancel_waiting_return`, `meli_cancel_decision`) los crea el ORM con default; sin migración.


## 24 sep 2026 - motivo de cancelacion estructurado (v18.0.26.142) [#607 PetMarkt]

- **Campo NUEVO stored+index -> requiere `-u meli_oerp`** (el bump a 26.142 lo dispara):
  `sale.order.meli_cancel_reason_code` (Char, index) = el `cancel_detail.code` que informa ML.
- **Campo de configuracion nuevo (sin migracion de datos):**
  `res.company.mercadolibre_return_mode` (Selection `none`/`draft`/`done`, default **`done`**).
  Su GEMELO `mercadolibre.configuration.mercadolibre_return_mode` vive en `meli_oerp_multiple`
  con el MISMO default: si los defaults difieren, en multi-cuenta la opcion queda apagada sin
  que se note (bug del #453 / #587).
  ⚠️ **Cambia el comportamiento por defecto:** hasta 26.138 la devolucion se creaba y quedaba
  `assigned` (y la cancelacion de la orden la cancelaba). Desde 26.142 se crea Y SE VALIDA. Quien
  quiera el comportamiento viejo tiene que poner el modo en `draft` **explicitamente**.
- **Migracion `migrations/18.0.26.142/post-migrate.py` (post, idempotente):** siembra
  `meli_cancel_reason_code` parseando el texto de `meli_status_detail`, donde el codigo venia
  concatenado con el formato `" | <code>: <desc> (solicitado por: <x>, fecha: <y>)"`. Toma el
  ULTIMO `" | "` (el texto se appendea al final) y valida el token contra
  `^[A-Za-z0-9_.\-]{2,64}:\s`. Si `cancel_detail` venia sin `code`, no escribe nada.
  **Solo toca filas con el campo NULL o vacio; no toca `meli_status_detail`.**

---

## 28 jul 2026 - sello de movimientos de stock: create_date -> GREATEST(date, write_date, create_date) (v18.0.26.88) [OrgVit 475]

- **Sin migracion de datos ni de esquema.** Codigo puro en `models/product.py` y `models/company.py`.
  No crea columnas. El bump dispara `-u meli_oerp`.
- **Cambio de SEMANTICA de un campo YA existente (leer antes de deployar):**
  `product_product.meli_stock_moves_update` pasa a calcularse con
  `GREATEST(date si state='done', write_date, create_date)` y a ser **monotono**.
  - Los valores viejos **no se reescriben**: no hay backfill. Se van corrigiendo solos a medida que
    cada producto pasa por `process_meli_stock_moves_update()`.
  - **Efecto esperado en el primer ciclo post-deploy:** en instalaciones con drift acumulado, muchos
    bindings van a pasar de `updated` a `update` de golpe (el sello nuevo es >= al viejo y ademas entra
    la red de seguridad por antiguedad de `meli_oerp_multiple`). **Es el comportamiento buscado**, pero
    hay que vigilar el tamano de la primera tanda: con `meli_cron_stock_top_commit` bajo (25 en OrgVit)
    y el cron cada 10 min, drena solo pero puede tardar horas en catalogos grandes.
    Si hace falta escalonarlo, subir `mercadolibre_stock_resync_days` los primeros dias y bajarlo despues.
- **Sin cambios de vistas** en este modulo.

## 19 jul 2026 — comprador + zona del receiver buscables en sale.order (v18.0.26.83) [#404 Deco/KPI]

- **Campos nuevos stored/related → requieren `-u meli_oerp`** (el bump 26.83 lo dispara en Odoo.sh):
  - `sale.order.meli_buyer_nickname` / `meli_buyer_id` (Char, computed+store+index desde `meli_buyer`):
    se **recomputan** en el upgrade a partir del comprador ya vinculado (retroactivos, sin script).
  - `sale.order.meli_receiver_state/city/neighborhood/zip_code` (Char, related+store+index desde
    `meli_shipment`): **backfillean** en el upgrade desde el envío existente. Provincia/Localidad/CP
    quedan pobladas para el histórico; el **Barrio** (receiver_neighborhood) solo aparece en envíos
    **re-fetcheados** post-deploy (los históricos no lo tenían guardado → vacíos hasta re-consultar el envío).
  - `mercadolibre.shipment.receiver_neighborhood` / `receiver_municipality` (Char): columnas nuevas,
    sin backfill (se llenan al re-consultar/procesar cada envío desde `receiver_address.neighborhood/municipality`).
- **Sin script de migración** (el backfill lo hace el recompute/related del upgrade). Convergencia byte-idéntica 16/17/18/19.
## 20 jul 2026 — savepoints anti-`InFailedSqlTransaction` (v18.0.26.83) [#410 SOLSUN]

- **Sin migración de datos ni de esquema.** Cambio de código puro en `models/category.py` y
  `models/product.py` (savepoints ORM alrededor de llamadas frágiles). El bump 26.83 sólo dispara
  `-u meli_oerp`; no crea columnas ni requiere backfill. Convergencia byte-idéntica 16/17/18/19.

## 10 jul 2026 — humanización de errores de publicación (v18.0.26.71) [#532]

- **Sin migración de datos ni de esquema.** Cambio de código puro en `models/warning.py`
  (patrones regex + presentación del wizard `meli.warning`, que es TransientModel). No crea columnas,
  no requiere backfill, no toca vistas. Convergencia byte-idéntica 16/17/18/19.

## 9 jul 2026 — BUG-009 `date_order` + BUG-007 cancelación en `update_order_status` (v18.0.26.68)

- **Sin migración de datos ni de esquema.** Cambio de código puro en `models/orders.py`: `date_order`
  y `meli_status` son campos **ya existentes** de `sale.order` → el bump 26.68 no crea columnas ni
  requiere backfill. Los pedidos ya importados conservan su `date_order` histórico; el nuevo valor
  (fecha real de ML) aplica a las órdenes procesadas de aquí en más.
- **Convergencia:** inserción byte-idéntica en 16/17/18/19 (anchors `prepare_sale_order_vals` y
  `update_order_status` convergidos). Promoción desde el cliente Dannok (`0eff11d`).

## 8 jul 2026 — Feature surtido multi-almacén (captura depósito ML) + fixes de migración (v18.0.26.66)

- **Feature (16≡17≡18≡19, byte-idéntico):** 2 campos Char nuevos en `mercadolibre.order_items`
  (`meli_stock_node_id`, `meli_stock_store_id`, `index=True`) + captura en `orders.py`
  (armado de `order_item_fields`, guardado condicionado a que los `_fields` existan). Sin migración
  de datos: el ORM crea las columnas en el `-u` del bump 18.0.26.66. Anchors idénticos en las 4 versiones.
- **Adaptación v18.0:** `type='tree'`→`list` en `views/claims_view.xml` (Odoo 18/19 removió `tree`); quitado `numbercall` de `data/claims_cron.xml` (Odoo 17 removió el campo de `ir.cron`).

## 2026-06-15 — Promoción http_proxy (Deco→source) + sources-align 16/17/18/19 (v26.46)

- Feature `mercadolibre_http_proxy` desarrollado en 19.0 (merge atento sobre el source) y **forward-port/backport idéntico** a 16/17/18 (los anchors de `get_new_instance`, `company.py` y `res_config_settings.*` estaban convergidos entre versiones → edición byte-idéntica). Sin diferencias de sintaxis por versión (`groups=`/`<setting>` válidos en 16-19; no toca grupos de `res.users`).
- **Schema:** columna `mercadolibre_http_proxy` en `res_company`, la añade el ORM al upgradear (bump 26.46, sin migración manual). Campo vacío por default → comportamiento idéntico al previo.
- `sources-align.sh meli` → CONVERGIDO en las 4 versiones tras la promoción.

---

## 2026-06-10 — Forward-port tanda fixes meli jun-2026 (16.0 → 18.0)

Origen: shoppy `ctmil/main` (Odoo 16.0), rango `2e5289a..fa5eb40`. Bump 18.0.26.31 → **18.0.26.39**.

Portado tal cual (Python, version-agnóstico):
- `versions.py` `ml_datetime`: guard año<1970 → `None` (descarta placeholders de ML que rompían el write).
- `orders.py` `_ensure_payment_shipping_amounts` (re-consulta MP de pagos aprobados con shipping_amount=0) + chequeo final en `shipment._update_sale_order_shipping_info` con `invalidate_recordset`.
- `orders.py` `meli_fix_team`: respeta team/vendedor manuales; asigna seller_team sin compañía (`company.id in user_id.company_ids.ids`).
- `shipment.py` carrier mapeado: no sobreescribe `product_id`; usa el producto efectivo del carrier.
- `shipment.py` modos etiqueta PDF / ZPL (zip) / ZPL (txt: extrae el zip con `io`+`zipfile`) + `response_type=zpl2`.
- `shipment.py`/`orders.py` campos de fecha de `shipping_option` (estimated_buffering_date, estimated_schedule_limit, estimated_pay_before, pickup_promise_from/to, desired_promised_delivery); `handling_limit_status` usa `estimated_buffering_date` como fallback.
- `orders.py` gate `mercadolibre_set_fiscal_position` (campo vive en meli_oerp_multiple).

Adaptaciones de versión 18:
- Modifiers: el commit `28b86e3` (python→attrs) **NO se portó** — en 18 `attrs` está eliminado y python es la sintaxis nativa. Las vistas tocadas en este módulo ya estaban en python.
- `filename="..."` en campos binarios: form de orders_view, list+form de shipment_view.
- Inserción de campos en shipment_view: la vista de lista del destino ya usa **`<list>`** (no `<tree>`); campos agregados respetando `<list>`.

Notas:
- `versions.py` y `orders_view.xml` ya eran pure-LF en el destino 18.0; se preservó su convención (resto del módulo es CRLF).

---
