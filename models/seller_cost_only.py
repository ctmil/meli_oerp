# -*- coding: utf-8 -*-
"""[26.628, un cliente, 8-dic-2026] Re-bajar SOLO el costo de envio del vendedor (seller cost).

Para reparar ventas viejas a las que les falta el Shipping Seller Cost (ver 26.483) SIN re-sincronizar
la orden: orders_update_order / fetch_shipment re-procesan cobros (y RE-CREAN los cobros que el
cliente ya habia CANCELADO a mano), re-escriben la venta, el pack, el partner, el transportista y
las lineas. Esto hace UNA cosa:

  red (2 GET, sin escribir nada):  /shipments/{id}  +  /shipments/{id}/costs  -> senders[].cost
  escritura (sin red):             mercadolibre.orders.shipping_seller_cost
                                   mercadolibre.shipment.shipping_seller_cost (si esta en 0)
                                   sale.order.meli_shipping_seller_cost       (si esta en 0)
                                   purchase_price de la linea de envio        (margen)
  verificacion post:               ningun account.payment nuevo, estado/total/facturas de la venta
                                   y estado de la orden ML iguales -> si no, CORTE (se deshace).

Mismas reglas que 26.483 (seller_cost_from_senders): el cobro manda, nunca se suman, nunca se pisa
un valor > 0, ventas con meli_update_forbidden no se tocan.

Este archivo NO define modelos (solo funciones con imports absolutos) a proposito: se puede pasar
tal cual por stdin a `odoo shell` en una base que ya tenga 26.483, sin deploy. El metodo del modelo
(mercadolibre.orders.meli_resync_seller_cost_only) es un envoltorio fino en orders_seller_cost_only.py.
"""
import logging

from odoo.addons.meli_oerp.models.receiver_cost import sender_seller_cost, seller_cost_from_senders
from odoo.addons.meli_oerp.models.versions import get_delivery_line, meli_shipping_cost_as_purchase_price

_scologger = logging.getLogger("meli_oerp.seller_cost_only")

SCO_TOL = 0.01


class SellerCostOnlyCut(Exception):
    """La verificacion post encontro un efecto colateral: se deshace la orden y se corta el lote."""


def sco_context(order):
    """(meli, config, seller_id) para la orden. Sin escrituras propias (get_new_instance puede
    refrescar el token, como cualquier cron)."""
    env = order.env
    company = order.company_id or env.company
    account = ('connection_account' in order._fields and order.connection_account) or None
    if account:
        company = account.company_id or company
        config = ('configuration' in account._fields and account.configuration) or company
        meli = env['meli.util'].get_new_instance(company, account)
        seller = ('seller_id' in account._fields and account.seller_id) or None
    else:
        config = company
        meli = env['meli.util'].get_new_instance(company)
        seller = None
    if not seller and config and 'mercadolibre_seller_id' in config._fields:
        seller = config.mercadolibre_seller_id or None
    return meli, config, seller


def _sco_json(resp):
    if not resp:
        return None
    try:
        data = resp.json()
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def sco_fetch(order, meli, seller_id=None):
    """RED, cero escrituras: GET /shipments/{id} y /shipments/{id}/costs."""
    ship_id = order.shipping_id
    if not ship_id:
        return {'error': 'sin shipping_id'}
    # UN DICT NUEVO POR LLAMADA: MeliApiSDK.get (meli_util) hace `del params["access_token"]` del dict
    # que recibe; reusarlo hacia salir /costs SIN token => 403 PA_UNAUTHORIZED_RESULT_FROM_POLICIES.
    ship = _sco_json(meli.get("/shipments/%s" % ship_id, {'access_token': meli.access_token}))
    if not ship or ship.get('error'):
        return {'error': 'GET /shipments/%s: %s' % (ship_id, (ship or {}).get('message') or (ship or {}).get('error') or 'sin respuesta')}
    costs = _sco_json(meli.get("/shipments/%s/costs" % ship_id, {'access_token': meli.access_token}))
    if not costs or costs.get('error') or 'senders' not in costs:
        return {'error': 'GET /shipments/%s/costs: %s' % (ship_id, (costs or {}).get('message') or (costs or {}).get('error') or (costs or {}).get('code') or 'sin senders')}
    seller = ship.get('sender_id') or seller_id
    return {'shipping_id': ship_id, 'sender_id': seller, 'costs': costs,
            'senders_cost': sender_seller_cost(costs, seller_id=seller)}


def _sco_records(order):
    env = order.env
    ship_id = order.shipping_id
    dom = [('shipping_id', '=', ship_id)] if ship_id else [('id', '=', order.id)]
    if order.company_id:
        dom.append(('company_id', '=', order.company_id.id))
    pack = env['mercadolibre.orders'].search(dom) | order
    sdom = [('shipping_id', '=', ship_id)]
    if order.company_id:
        sdom.append(('company_id', 'in', [order.company_id.id, False]))
    ships = env['mercadolibre.shipment'].search(sdom) if ship_id else env['mercadolibre.shipment']
    sorder = (ships.mapped('sale_order')[:1]) or order.sale_order
    return pack, ships, sorder


def _sco_snapshot(order, ships, sorder):
    dline = get_delivery_line(sorder) if sorder else None
    return {
        'order_cost': order.shipping_seller_cost,
        'ship_cost': {s.id: s.shipping_seller_cost for s in ships},
        'so_cost': sorder.meli_shipping_seller_cost if sorder else None,
        'dline': dline.id if dline else None,
        'dline_pp': (dline.purchase_price if dline and 'purchase_price' in dline._fields else None),
        'so_state': sorder.state if sorder else None,
        'so_total': sorder.amount_total if sorder else None,
        'so_invoices': sorted(sorder.invoice_ids.ids) if sorder and 'invoice_ids' in sorder._fields else [],
        'order_status': order.status if 'status' in order._fields else None,
    }


def sco_plan(order, senders_cost, config=None):
    """SIN red y SIN escrituras: lo que habria que escribir. status: change | ok | forbidden | skip."""
    pack, ships, sorder = _sco_records(order)
    before = _sco_snapshot(order, ships, sorder)
    plan = {'order': order.id, 'ml_order': order.order_id, 'shipping_id': order.shipping_id,
            'sale': sorder.name if sorder else None, 'senders_cost': senders_cost,
            'before': before, 'writes': []}
    if sorder and 'meli_update_forbidden' in sorder._fields and sorder.meli_update_forbidden:
        plan['status'] = 'forbidden'
        return plan
    pay_cost = sum(pack.mapped('shipping_seller_cost'))
    value = seller_cost_from_senders(pay_cost, senders_cost)
    # costo de referencia del ENVIO: el de /costs si el cobro no lo trae; si no, el que ya trae el pack
    ref = value if value is not None else max(pack.mapped('shipping_seller_cost') or [0.0])
    after = dict(before, ship_cost=dict(before['ship_cost']))
    if value is not None and abs((order.shipping_seller_cost or 0.0) - value) > SCO_TOL:
        plan['writes'].append(('mercadolibre.orders', order.id, 'shipping_seller_cost', value))
        after['order_cost'] = value
    ship_eff = 0.0
    for s in ships:
        cur = s.shipping_seller_cost or 0.0
        if not cur and ref:
            plan['writes'].append(('mercadolibre.shipment', s.id, 'shipping_seller_cost', ref))
            after['ship_cost'][s.id] = ref
            cur = ref
        ship_eff = ship_eff or cur
    ship_eff = ship_eff or ref
    if sorder:
        so_eff = sorder.meli_shipping_seller_cost or 0.0
        if not so_eff and ship_eff:
            plan['writes'].append(('sale.order', sorder.id, 'meli_shipping_seller_cost', ship_eff))
            after['so_cost'] = ship_eff
            so_eff = ship_eff
        cost_pp = ship_eff or so_eff
        dline = get_delivery_line(sorder)
        if cost_pp and dline and 'purchase_price' in dline._fields and meli_shipping_cost_as_purchase_price(config):
            new_pp = sorder._ml_get_purchase_price_from_amount(
                product=dline.product_id, amount=cost_pp, amount_type="tax_included", quantity=1.0)
            if abs((dline.purchase_price or 0.0) - (new_pp or 0.0)) > SCO_TOL:
                plan['writes'].append(('sale.order.line', dline.id, 'purchase_price', new_pp))
                after['dline_pp'] = new_pp
    plan['after'] = after
    plan['status'] = 'change' if plan['writes'] else ('ok' if (senders_cost or pay_cost) else 'skip')
    return plan


def sco_apply(order, plan):
    """Escribe el plan (SIN red) y verifica. Llamar dentro de un savepoint: SellerCostOnlyCut lo deshace."""
    env = order.env
    pay_model = env['account.payment'].sudo() if 'account.payment' in env else None
    pay_max = (pay_model.search([], order='id desc', limit=1).id or 0) if pay_model is not None else 0
    for model, rid, fname, val in plan['writes']:
        env[model].browse(rid).write({fname: val})
    env.flush_all()
    pack, ships, sorder = _sco_records(order)
    sorder.invalidate_recordset() if sorder else None
    now = _sco_snapshot(order, ships, sorder)
    b = plan['before']
    problems = []
    if pay_model is not None:
        new_pays = pay_model.search([('id', '>', pay_max)])
        if new_pays:
            problems.append('account.payment nuevos: %s' % new_pays.ids)
    for k in ('so_state', 'so_invoices', 'order_status'):
        if now[k] != b[k]:
            problems.append('%s %r -> %r' % (k, b[k], now[k]))
    if b['so_total'] is not None and abs((now['so_total'] or 0.0) - (b['so_total'] or 0.0)) > SCO_TOL:
        problems.append('so_total %r -> %r' % (b['so_total'], now['so_total']))
    if problems:
        raise SellerCostOnlyCut('; '.join(problems))
    return now


def sco_run(orders, dry_run=True, commit=False, meli=None, config=None, seller_id=None, fetched=None, log=None):
    """Una orden por vez: red -> plan -> (savepoint) escribir + verificar -> commit.

    dry_run=True (default): sin escrituras, devuelve before/after por orden.
    commit=True (odoo shell): commit por orden, asi la red de la orden siguiente corre con la
    transaccion limpia; tambien commitea tras resolver la conexion (refresh de token, ver abajo),
    incluso en dry_run. CORTE ante cualquier efecto colateral (se deshace esa orden y se para)."""
    env = orders.env
    results = []
    ctx_cache = {}
    for order in orders:
        r = {'order': order.id, 'ml_order': order.order_id, 'shipping_id': order.shipping_id}
        try:
            if fetched is not None and order.id in fetched:
                data, cfg = fetched[order.id], config
            else:
                if meli is not None:
                    m, cfg, sel = meli, config, seller_id
                else:
                    key = ('connection_account' in order._fields and order.connection_account.id) or ('c', order.company_id.id)
                    if key not in ctx_cache:
                        ctx_cache[key] = sco_context(order)
                        if commit:
                            # TAMBIEN en dry_run: si el token estaba vencido, get_new_instance lo ROTO en ML
                            # y lo escribio aca; un rollback dejaria en la base un refresh_token que ML ya
                            # invalido (cuenta desconectada). Es la unica escritura posible en dry_run.
                            env.cr.commit()
                    m, cfg, sel = ctx_cache[key]
                data = sco_fetch(order, m, sel)
            if data.get('error'):
                r.update(status='error', error=data['error'])
                results.append(r)
                if log:
                    log(r)
                continue
            plan = sco_plan(order, data['senders_cost'], cfg)
            r.update(status=plan['status'], senders_cost=plan['senders_cost'], sale=plan['sale'],
                     before=plan['before'], after=plan.get('after', plan['before']), writes=plan['writes'])
            if plan['status'] == 'change' and not dry_run:
                try:
                    with env.cr.savepoint():
                        r['verified'] = sco_apply(order, plan)
                    r['status'] = 'written'
                    if commit:
                        env.cr.commit()
                except SellerCostOnlyCut as e:
                    r.update(status='CORTE', error=str(e))
                    results.append(r)
                    if log:
                        log(r)
                    break
        except SellerCostOnlyCut:
            raise
        except Exception as e:  # una orden que falla no frena el lote, pero queda escrita
            if commit and not dry_run:
                env.cr.rollback()
            r.update(status='error', error='%s: %s' % (type(e).__name__, e))
        results.append(r)
        if log:
            log(r)
    return results
