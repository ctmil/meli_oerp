# -*- coding: utf-8 -*-
"""26.673 - `meli_sku` de los envíos existentes, por SQL y ANTES de cargar el modelo.

Si la columna no existiera, Odoo calcularía el campo envío por envío para toda la tabla (hay bases con
cientos de miles). Con la columna ya creada y llena no recalcula nada. Mismo criterio que
shipment_labels.item_sku / join_skus. Idempotente: sólo completa los vacíos. No llama a ML.
"""
import logging
import time

_logger = logging.getLogger(__name__)

SHIP_TABLES = ('mercadolibre_shipment', 'mercadolibre_bind_shipment')


def _columns(cr, table):
    cr.execute("SELECT column_name FROM information_schema.columns "
               "WHERE table_schema = current_schema AND table_name = %s", (table,))
    return {r[0] for r in cr.fetchall()}


def migrate(cr, version):
    if not version:
        return
    for table in SHIP_TABLES:
        if _columns(cr, table):
            cr.execute('ALTER TABLE "%s" ADD COLUMN IF NOT EXISTS meli_sku varchar' % table)
    start = time.time()
    rel = _columns(cr, 'mercadolibre_orders_mercadolibre_shipment_rel')
    by_pack = """
            UNION
            SELECT r.mercadolibre_shipment_id, r.mercadolibre_orders_id
              FROM mercadolibre_orders_mercadolibre_shipment_rel r
    """ if rel else ""
    cr.execute("""
        WITH ship_order AS (
            SELECT s.id AS ship_id, s."order" AS order_id
              FROM mercadolibre_shipment s WHERE s."order" IS NOT NULL
            """ + by_pack + """
        ), item AS (
            SELECT DISTINCT so.ship_id,
                   COALESCE(NULLIF(btrim(p.default_code), ''), NULLIF(btrim(i.seller_sku), ''),
                            NULLIF(btrim(i.seller_custom_field), ''),
                            NULLIF(btrim(i.order_item_id), '') ||
                            CASE WHEN COALESCE(btrim(i.order_item_variation_id), '') IN ('', 'None') THEN ''
                                 ELSE '-' || btrim(i.order_item_variation_id) END) AS sku
              FROM ship_order so
              JOIN mercadolibre_order_items i ON i.order_id = so.order_id
              LEFT JOIN product_product p ON p.id = i.product_id
        ), agg AS (
            SELECT ship_id, string_agg(sku, ', ' ORDER BY sku COLLATE "C") AS skus
              FROM item WHERE sku IS NOT NULL GROUP BY ship_id
        )
        UPDATE mercadolibre_shipment s SET meli_sku = agg.skus
          FROM agg WHERE agg.ship_id = s.id AND s.meli_sku IS NULL
    """)
    _logger.info("meli_oerp 26.673: SKU completado en %s envíos (%.1fs)", cr.rowcount, time.time() - start)
