# -*- coding: utf-8 -*-
"""[26.673] Etiquetas de envío de ML: qué falta imprimir, SKU del envío y archivo combinado por SKU.

Qué es «impresa»
----------------
ML marca `ready_to_ship/printed` (y `date_first_printed`) apenas ALGUIEN baja la etiqueta, y bajarla por
API cuenta: si Odoo la baja solo (autoimpresión al confirmar, cron de reintento), ML dice «printed» sin
que nadie la haya puesto en papel. Por eso se guardan dos marcas propias:

* `meli_label_downloaded_date`: la bajó Odoo cuando ML todavía la tenía sin imprimir;
* `meli_label_opened_date`: una persona abrió el archivo para imprimir, o la marcó a mano.

Pendiente = me2 que despacha el vendedor (no FULL), en `ready_to_ship`, que nadie abrió desde Odoo y que
ML tiene en `ready_to_print`; o que sigue en el depósito del vendedor y la única que la bajó fue Odoo.

Las funciones de este archivo son puras (sin red ni ORM).
"""
import io
import re
import zipfile

# Máximo de shipment_ids por GET a /shipment_labels (doc de ML, «Imprimir etiquetas de envío»): más => 400.
LABELS_MAX_PER_CALL = 50

# Sub-estados de ready_to_ship en los que ML todavía no entrega la etiqueta (los mismos del cron de reintento).
LABEL_NOT_YET = ('buffered', 'pending', 'creating_route', 'invoice_pending',
                 'waiting_for_label_generation', 'regenerating')
# Sub-estados de ready_to_ship posteriores a la impresión con el paquete todavía en manos del vendedor.
LABEL_AT_SELLER = ('printed', 'in_pickup_list', 'ready_for_pkl_creation', 'ready_for_pickup',
                   'ready_for_dropoff', 'in_packing_list', 'ready_to_pack')
LABEL_BEFORE_READY = ('pending', 'handling')
LABEL_AFTER_READY = ('shipped', 'delivered', 'not_delivered')

LABEL_STATES = [
    ('none', 'No lleva'),
    ('waiting', 'Sin habilitar por ML'),
    ('pending', 'Pendiente'),
    ('printed', 'Impresa'),
]


# ---------------------------------------------------------------------------- estado de la etiqueta
def label_state(status, substatus, logistic_type, mode, first_printed, downloaded, opened):
    """Estado de la etiqueta de un envío. `label_state_domain` es el mismo criterio en dominio."""
    if logistic_type == 'fulfillment' or (mode and mode != 'me2'):
        return 'none'
    if status in LABEL_BEFORE_READY:
        return 'waiting'
    if status in LABEL_AFTER_READY:
        return 'printed' if (opened or first_printed) else 'none'
    if status != 'ready_to_ship':
        return 'none'
    if opened:
        return 'printed'
    if substatus == 'ready_to_print' or (downloaded and substatus in LABEL_AT_SELLER):
        return 'pending'
    if substatus in LABEL_NOT_YET:
        return 'waiting'
    if first_printed or substatus in LABEL_AT_SELLER:
        return 'printed'
    return 'waiting'


def dom_and(*parts):
    """AND de dominios ya normalizados (cada uno es UNA expresión)."""
    return ['&'] * (len(parts) - 1) + [leaf for part in parts for leaf in part]


def dom_or(*parts):
    return ['|'] * (len(parts) - 1) + [leaf for part in parts for leaf in part]


_NEGATION = {'&': '|', '|': '&', '=': '!=', '!=': '=', 'in': 'not in', 'not in': 'in'}


def dom_not(domain):
    """Negación repartida en las hojas: 16.0 no reparte un '!' devuelto por `search=` y ahí se pierden los
    vacíos (NOT de un NULL). Sirve para los operadores que usa `label_state_domain`."""
    return [_NEGATION[t] if isinstance(t, str) else (t[0], _NEGATION[t[1]], t[2]) for t in domain]


def label_state_domain(state):
    """Dominio de mercadolibre.shipment equivalente a `label_state(...) == state` (sin columna propia)."""
    seller = dom_and([('logistic_type', '!=', 'fulfillment')],
                     dom_or([('mode', '=', False)], [('mode', 'in', ('me2', ''))]))
    ready = [('status', '=', 'ready_to_ship')]
    unopened = [('meli_label_opened_date', '=', False)]
    opened = [('meli_label_opened_date', '!=', False)]
    first = [('date_first_printed', '!=', False)]
    not_first = [('date_first_printed', '=', False)]
    downloaded = [('meli_label_downloaded_date', '!=', False)]
    not_downloaded = [('meli_label_downloaded_date', '=', False)]
    at_seller = [('substatus', 'in', LABEL_AT_SELLER)]
    if state == 'pending':
        return dom_and(seller, ready, unopened,
                       dom_or([('substatus', '=', 'ready_to_print')], dom_and(downloaded, at_seller)))
    if state == 'waiting':
        others = dom_or([('substatus', '=', False)],
                        [('substatus', 'not in', LABEL_AT_SELLER + LABEL_NOT_YET + ('ready_to_print',))])
        return dom_and(seller, dom_or(
            [('status', 'in', LABEL_BEFORE_READY)],
            dom_and(ready, unopened, dom_or([('substatus', 'in', LABEL_NOT_YET)], dom_and(not_first, others)))))
    if state == 'printed':
        by_ml = dom_or(
            dom_and(at_seller, not_downloaded),
            dom_and(first, dom_or([('substatus', '=', False)],
                                  [('substatus', 'not in',
                                    LABEL_AT_SELLER + LABEL_NOT_YET + ('ready_to_print',))])))
        return dom_and(seller, dom_or(
            dom_and([('status', 'in', LABEL_AFTER_READY)], dom_or(opened, first)),
            dom_and(ready, dom_or(opened, by_ml))))
    if state == 'none':
        return dom_not(dom_or(*[label_state_domain(s) for s in ('waiting', 'pending', 'printed')]))
    return [('id', '=', 0)]


def label_state_search(operator, value):
    """`search=` del campo: '=', '!=', 'in', 'not in'."""
    values = [value] if isinstance(value, (str, bool)) or value is None else list(value)
    if operator not in ('=', '!=', 'in', 'not in'):
        raise ValueError("Operador no soportado para el estado de la etiqueta: %s" % operator)
    parts = [label_state_domain(v) for v in values if v]
    dom = dom_or(*parts) if parts else [('id', '=', 0)]
    return dom_not(dom) if operator in ('!=', 'not in') else dom


# ------------------------------------------------------------------------------------ SKU del envío
def item_sku(default_code, seller_sku, seller_custom_field, item_id, variation_id):
    """SKU de un ítem: el de Odoo; si no hay, el de la publicación; si no, el código de la publicación
    (así un paquete con un ítem sin SKU no se mezcla con los que llevan sólo el otro producto)."""
    for value in (default_code, seller_sku, seller_custom_field):
        value = (value or '').strip()
        if value:
            return value
    item_id = (item_id or '').strip()
    variation_id = (variation_id or '').strip()
    return item_id + ('-' + variation_id if item_id and variation_id and variation_id != 'None' else '')


def join_skus(skus):
    """Lista ordenada y sin repetir: los pedidos del mismo producto comparten el valor exacto y un paquete
    con varios productos queda en su propio grupo."""
    return ', '.join(sorted({s for s in skus if s})) or False


# --------------------------------------------------------------------------------- archivo combinado
def chunks(seq, size=LABELS_MAX_PER_CALL):
    return [seq[i:i + size] for i in range(0, len(seq), size)]


def zpl_member(zf):
    """Archivo con las etiquetas ZPL adentro del zip de ML (puede traer además un PDF de control)."""
    names = [n for n in zf.namelist() if not n.endswith('/')]
    for name in names:
        if b'^XA' in zf.read(name):
            return name
    return next((n for n in names if n.lower().endswith(('.txt', '.zpl'))), None)


def zpl_sort(data, shipping_ids):
    """Ordena los bloques ^XA…^XZ según `shipping_ids`.

    Un bloque sin número de envío (encabezado, calibración, segunda hoja) queda pegado al anterior. Si
    no se reconocen TODOS los envíos pedidos, se devuelve tal cual: nunca se pierde ni se repite nada.
    """
    ids = [str(i) for i in shipping_ids]
    parts = re.split(rb'(?<=\^XZ)', data)
    head, groups, current = b'', {}, None
    for part in parts:
        found = [i for i in ids if re.search(rb'(?<!\d)' + i.encode() + rb'(?!\d)', part)]
        if len(found) > 1:
            return data
        if found:
            current = found[0]
        if current is None:
            head += part
        else:
            groups[current] = groups.get(current, b'') + part
    if set(groups) != set(ids):
        return data
    return head + b''.join(groups[i] for i in ids)


def combine_zpl(parts, plain=False):
    """Une las respuestas zpl2 de ML. `parts` = [(contenido, shipping_ids)], en orden.

    Devuelve (contenido, extensión): un .zpl plano si `plain`, o un zip con UN archivo de etiquetas.
    """
    labels, extras, member_name = [], [], None
    for data, shipping_ids in parts:
        if data[:2] == b'PK':
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                member = zpl_member(zf)
                if not member:
                    raise ValueError("El archivo de ML no trae etiquetas ZPL")
                member_name = member_name or member
                labels.append(zpl_sort(zf.read(member), shipping_ids))
                extras += [(n, zf.read(n)) for n in zf.namelist() if n != member and not n.endswith('/')]
        elif b'^XA' in data:
            labels.append(zpl_sort(data, shipping_ids))
        else:
            raise ValueError("La respuesta de ML no trae etiquetas ZPL")
    text = b''.join(label if label.endswith(b'\n') else label + b'\n' for label in labels)
    if plain:
        return text, 'zpl'
    out, used = io.BytesIO(), set()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zf:
        for name, content in [(member_name or 'Etiquetas.txt', text)] + extras:
            base, count = name, 1
            while name in used:
                count += 1
                name = '%s_%s' % (count, base)
            used.add(name)
            zf.writestr(name, content)
    return out.getvalue(), 'zip'
