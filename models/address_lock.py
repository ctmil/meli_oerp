# -*- coding: utf-8 -*-
"""[#caso-K03 cliente A, 26.282] Respetar direcciones cambiadas a mano en ventas de ML — lógica PURA.

Sin Odoo: se prueba con `python3 meli_oerp/tests/test_address_lock_pure.py`.

Problema: cada re-sincronización de la orden (cron o notificación) comparaba la dirección de
factura / entrega del pedido con la que resolvía desde ML y, si difería, la reescribía. Un cambio
manual del usuario volvía a la dirección original en la siguiente vuelta. Lo mismo con la calle,
ciudad y teléfono del CONTACTO de entrega.

Regla:
- El pedido guarda el último contacto que puso el CONECTOR (`meli_partner_*_auto_id`).
- En un pedido existente, el conector cambia el contacto sólo si el campo está vacío o si el
  valor actual sigue siendo el que puso él. Si es otro, lo cambió alguien a mano: se respeta.
- Pedidos anteriores al cambio (sin registro): se toma como "del conector" sólo el valor por
  defecto (el propio cliente del pedido); cualquier otro se respeta.
- Contacto de entrega: guarda la huella de la dirección que escribió el conector. Si la dirección
  actual no coincide con la huella, la editó alguien a mano y no se pisa. Sin huella (contactos
  anteriores) se mantiene el comportamiento previo y se registra la huella.
"""
import hashlib
import re
import unicodedata

ADDRESS_FIELDS = ('street', 'street2', 'city', 'zip', 'state_id', 'country_id', 'phone')

WRITE = 'write'      # el conector pone el contacto de ML
SAME = 'same'        # ya coincide: no se escribe, sólo se registra como del conector
MANUAL = 'manual'    # cambio manual: se respeta
NONE = 'none'        # ML no trajo contacto: no se toca


def _norm(value):
    if value is None or value is False:
        return ''
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ''
    return ' '.join(str(value).split()).lower()


def address_fingerprint(values):
    """Huella estable de una dirección (dict campo -> valor; los many2one van como id)."""
    values = values or {}
    raw = '\x1f'.join(_norm(values.get(f)) for f in ADDRESS_FIELDS)
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()[:16]


def address_manually_edited(stored_fingerprint, current_values):
    """True si hay huella registrada y la dirección actual ya no coincide."""
    if not stored_fingerprint:
        return False
    return stored_fingerprint != address_fingerprint(current_values)


def order_contact_locked(current_id, auto_id, partner_id, current_edited=False):
    """True si el contacto actual del pedido fue fijado a mano y el conector no debe tocarlo."""
    if not current_id:
        return False
    if current_edited:
        return True
    if auto_id:
        return current_id != auto_id
    # pedido anterior al registro: sólo el valor por defecto se considera del conector
    return current_id != partner_id


def decide_order_contact(is_new, current_id, auto_id, partner_id, ml_id, current_edited=False):
    """Qué hacer con partner_invoice_id / partner_shipping_id de un pedido.

    is_new: el pedido se está creando. current_id/auto_id/partner_id/ml_id: ids (o False).
    current_edited: el contacto actual tiene la dirección editada a mano (sólo entrega).
    """
    if not ml_id:
        return NONE
    if is_new or not current_id:
        return WRITE
    if current_id == ml_id:
        return SAME
    if order_contact_locked(current_id, auto_id, partner_id, current_edited):
        return MANUAL
    return WRITE


# ---------------------------------------------------------------------------------------------
# [26.671, un cliente] Cliente del pedido = contacto fiscal (opción «Usar el contacto fiscal como cliente
# del pedido», apagada por defecto). Lógica PURA, probada en tests/test_26671_cliente_fiscal.py.
# ---------------------------------------------------------------------------------------------
def order_customer_id(option, profile_id, fiscal_id, current_id=False, can_change=True,
                      fixed_default=False, invoice_locked=False):
    """Id del contacto que va como CLIENTE (partner_id) de la venta de ML.

    option: la opción está prendida en la configuración.
    profile_id: perfil de ML del comprador (o el «Contacto predeterminado»): el cliente de siempre.
    fiscal_id: contacto de facturación que resolvió ML (entidad fiscal con DNI/CUIT).
    current_id: cliente actual del pedido (False si se está creando).
    can_change: el pedido existente todavía se puede pasar al contacto fiscal (borrador y sin facturas).
    fixed_default: hay «Contacto predeterminado» o «Contacto de facturación predeterminado» en uso.
    invoice_locked: la factura del pedido se cambió a mano (#caso-K03): no se usa la de ML.

    Pegajosa: si el pedido ya está a nombre del contacto fiscal se queda así (una re-importación, o
    apagar la opción después, no lo devuelve al perfil de ML: sus facturas ya salieron a ese nombre).
    """
    if current_id and fiscal_id and current_id == fiscal_id:
        return fiscal_id
    if (not option or not fiscal_id or fiscal_id == profile_id or fixed_default or invoice_locked):
        return profile_id
    if current_id and not can_change:
        return current_id
    return fiscal_id


_ZERO_ONLY = re.compile(r'^[\s0,.;:/\\\-]*$')


def _is_placeholder(text):
    """True si el texto es sólo ceros y separadores ('0', '0,0', '0 - 0', '', ...): relleno de ML."""
    return bool(_ZERO_ONLY.match(text or ''))


def clean_address_comment(comment):
    """Referencia de la entrega sin el relleno de ML.

    ML arma `receiver_address.comment` como «<piso>,<depto> Referencia: <ref> Entre: <calles>» y
    completa con «0» lo que el comprador no cargó: «0,0 Referencia: 0,0 Entre: Calle A y Calle B».
    Se quitan los tramos que son sólo ceros (con su rótulo); lo demás queda tal cual.
    Devuelve False si no queda nada.
    """
    if not comment or not isinstance(comment, str):
        return comment or False
    parts = re.split(r'(?i)\b(Referencia|Entre)\s*:', comment)
    out = []
    dropped = False
    head = parts[0].strip()
    if head and not _is_placeholder(head):
        out.append(head)
    elif head:
        dropped = True
    for i in range(1, len(parts) - 1, 2):
        label, value = parts[i], parts[i + 1].strip()
        if value and not _is_placeholder(value):
            out.append("%s: %s" % (label, value))
        else:
            dropped = True
    if not dropped:
        return comment  # nada de relleno: el texto de ML queda intacto
    res = ' '.join(out).strip()
    return res or False


def _norm_name(value):
    s = ' '.join(str(value or '').split()).lower()
    s = unicodedata.normalize('NFD', s)
    return ''.join(c for c in s if unicodedata.category(c) != 'Mn')


def strip_repeated_parent_name(display, parent_name, name):
    """«Juan Pérez, Juan Pérez» -> «Juan Pérez»: la entrega se llama igual que su contacto padre.

    Sólo se toca el prefijo «<padre>, » que agrega Odoo; si los nombres difieren, queda igual.
    """
    if not display or not parent_name or not name:
        return display
    if _norm_name(parent_name) != _norm_name(name):
        return display
    prefix = "%s, " % parent_name
    if display.startswith(prefix):
        return display[len(prefix):]
    return display
